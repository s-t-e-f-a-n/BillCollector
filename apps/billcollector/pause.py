# -*- coding: utf-8 -*-
"""The runner's pause subsystem (M1 chunk C5): the intervention mechanism.

A stuck run (a step that failed 3x, a failed download, or an explicit
``wait_user`` step) does not abort: it builds a machine-readable pause
context, persists it on the Run row, flips the task to ``waiting``, pushes
an ntfy deep link, and serves the versioned control socket (see
:mod:`billcollector.control`) from the main thread until the operator
resumes, cancels, or the pause deadline is exceeded.

The context payload is the AI-integration contract (decision 20): it must
stay complete, stable and small. Protocol changes need a version bump in
:mod:`billcollector.control` and a doc update.
"""

import base64
import hashlib
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from . import config, login_recovery, notify, recipes
from .control import ControlServer
from .interrupt import RunInterrupted
from .locators import probe
from .pagestate import PageState
from .redaction import failure_record, sanitize_url

logger = logging.getLogger("billcollector.pause")

PAUSE_PAGE_TEXT_CAP = 20000   # visible page text cap for the context (~20 KB)
PAUSE_POLL_SECONDS = 0.5      # control-socket poll interval in the waiting loop
TS_FORMAT = "%Y-%m-%d %H:%M:%S"  # the timestamp format of db.now()


def parse_ts(value):
    """Parse a DB timestamp string (see :func:`billcollector.db.now`)."""
    return datetime.strptime(value, TS_FORMAT)


def deadline_after(seconds, reference=None):
    """Deadline timestamp string ``seconds`` after ``reference`` (default now)."""
    reference = reference or datetime.now()
    return (reference + timedelta(seconds=int(seconds))).strftime(TS_FORMAT)


def deadline_passed(deadline_at):
    """True when the current time is at or past the deadline string."""
    return datetime.now() >= parse_ts(deadline_at)


def control_sock_path(run_id):
    """Unix socket path of one run's control channel."""
    return config.RUN_DIR / f"run-{run_id}.sock"


def _number_elements(entries):
    """Add the overlay number ``n`` (1-based) to a raw pagestate scan."""
    numbered = []
    for n, entry in enumerate(entries or [], start=1):
        item = {
            "n": n,
            "role": entry.get("role"),
            "name": entry.get("name"),
            "rect": entry.get("rect"),
            "locator": entry.get("locator"),
            "actionTypes": entry.get("actionTypes"),
        }
        if entry.get("url"):
            item["url"] = entry["url"]
        if entry.get("id"):
            item["id"] = entry["id"]
        numbered.append(item)
    return numbered


def scan_elements(page):
    """A fresh interactive-element scan (role/name/rect/locator/actionTypes).

    Returns [] when the scan fails: a broken scan must not kill the pause.
    A shutdown signal (RunInterrupted) always propagates (C7.5).
    """
    try:
        state = PageState("", 0, page)
    except RunInterrupted:
        raise  # a shutdown signal is not a scan failure to degrade around
    except Exception as e:
        logger.warning("Element scan failed: %s", failure_record("scan_elements", e))
        return []
    return state.interactive_elements or []


def build_pause_context(ctx, reason, prompt, step_action_json, error, deadline_at,
                        step_number=None, *, locator_probe=None,
                        candidates=None, elements=None):
    """Build the machine-readable pause payload (the intervention context).

    ``step_action_json`` is the failing step's locator-action JSON (the
    ``transform_step_to_json`` output), or None for pauses without a
    failing step (``wait_user``). ``step_number`` is the failing step's
    recipe number, carried as the additive ``step_number`` payload key
    (sibling of the parsed ``step`` key, M3 decision 8): it lets a
    consumer find the step in the recipe without parsing the prompt
    string; None for pauses without a step. ``locator_probe`` is the
    numeric/boolean probe of the failing locator; when present it is
    carried as the additive ``locator_probe`` key. Never raises for page
    errors: every page access is best-effort, a degraded context is
    still a context. A shutdown signal (RunInterrupted) always propagates
    (C7.5): it is the end of the run, not a page error to degrade around.
    """
    page = ctx.page
    url = None
    page_title = None
    page_text = None
    try:
        url = sanitize_url(page.url)
    except RunInterrupted:
        raise
    except Exception:
        pass
    try:
        page_title = page.title()
    except RunInterrupted:
        raise
    except Exception:
        pass
    try:
        page_text = page.inner_text("body")
        if len(page_text) > PAUSE_PAGE_TEXT_CAP:
            page_text = page_text[:PAUSE_PAGE_TEXT_CAP]
    except RunInterrupted:
        raise
    except Exception:
        pass

    screenshot_path = None
    screenshot_data = None
    try:
        target_dir = config.RUN_DIR / str(ctx.run_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"pause_{ctx.pause_count}.png"
        page.screenshot(path=str(path))
        screenshot_path = str(path)
        screenshot_data = base64.b64encode(path.read_bytes()).decode("ascii")
    except RunInterrupted:
        raise
    except Exception as e:
        logger.warning("Pause screenshot failed (run continues): %s", failure_record("screenshot", e))

    step = None
    if step_action_json:
        try:
            step = json.loads(step_action_json)
        except ValueError:
            step = {"raw": step_action_json}

    context = {
        "reason": reason,
        "prompt": prompt,
        "url": url,
        "page_title": page_title,
        "error": error,
        "step_number": step_number,
        "step": step,
        "screenshot": {"path": screenshot_path, "data": screenshot_data},
        "elements": _number_elements(elements if elements is not None else scan_elements(page)),
        "page_text": page_text,
        "deadline_at": deadline_at,
    }
    if locator_probe is not None:
        context["locator_probe"] = locator_probe
    if candidates is not None:
        context["candidates"] = candidates
    return context


def persist_pause(db, run_id, task_id, reason, prompt, context, deadline_at):
    """Write the Run pause columns, flip the run to waiting state, and mark
    the task ``waiting`` (the scheduler's row lock must not re-trigger it)."""
    db.update_run(
        run_id,
        pause_reason=reason,
        pause_prompt=prompt,
        pause_context=json.dumps(context),
        pause_deadline_at=deadline_at,
    )
    db.set_task_status(task_id, "waiting")


def _element_center(numbered, n):
    """Viewport coordinates of the center of element ``n`` of a numbered scan."""
    for entry in numbered:
        if entry.get("n") == n:
            rect = entry.get("rect") or {}
            x = float(rect.get("x", 0))
            y = float(rect.get("y", 0))
            w = float(rect.get("w", 0))
            h = float(rect.get("h", 0))
            return x + w / 2, y + h / 2
    raise ValueError(f"element {n} not found in the current page scan")


def _require_element_number(value, name="n"):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive element number")
    return value


def _verified_recipe(ctx, expected_recipe_sha256):
    if (not isinstance(expected_recipe_sha256, str)
            or len(expected_recipe_sha256) != 64
            or any(char not in "0123456789abcdef"
                   for char in expected_recipe_sha256)):
        raise ValueError("expected_recipe_sha256 must be 64 lowercase hex characters")
    path = config.resolve_recipe_path(
        login_recovery.task_value(ctx.task, "recipe_file"), ctx.task["service"])
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise ValueError("recipe reload failed") from None
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_recipe_sha256:
        raise ValueError("recipe hash mismatch")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("recipe is not valid UTF-8") from None
    ok, error, document = recipes.validate_recipe(text)
    if not ok:
        raise ValueError(f"recipe validation failed: {error}")
    return actual, document


def _verify_resume_target(ctx, document):
    reason = getattr(ctx, "_pause_reason", None)
    if reason not in {"step_failed", "download_failed"}:
        raise ValueError("verified resume is not available for this pause reason")
    service_name = getattr(ctx, "_pause_service_name", ctx.task["service"])
    step_number = getattr(ctx, "_pause_step_number", None)
    if isinstance(step_number, bool) or not isinstance(step_number, int):
        raise ValueError("verified resume requires a top-level step number")
    services = [service for service in document.get("services") or []
                if service.get("serviceName") == service_name]
    if len(services) != 1:
        raise ValueError("recipe service is missing or ambiguous")
    matches = [step for step in services[0].get("steps") or []
               if step.get("step") == step_number]
    if len(matches) != 1:
        raise ValueError("verified resume target is missing or ambiguous")
    step = matches[0]
    if reason == "step_failed":
        if recipes._locator_prefix_len(step) <= 0:
            raise ValueError("verified step target has no locator prefix")
        return
    methods = [entry.get("method") for entry in step.get("methods") or []
               if isinstance(entry, dict)]
    if "expect_download" not in methods:
        raise ValueError("verified download target lost its expect_download wrapper")
    children = [child for child in step.get("steps") or []
                if isinstance(child, dict)]
    if not any(recipes._locator_prefix_len(child) > 0 for child in children):
        raise ValueError("verified download target has no nested locator prefix")


def _verified_resume(ctx, expected_recipe_sha256, locators):
    ctx._verified_resume = None
    if not isinstance(locators, list) or not locators:
        raise ValueError("locators must be a non-empty list")
    actual, document = _verified_recipe(ctx, expected_recipe_sha256)
    _verify_resume_target(ctx, document)
    for index, candidate in enumerate(locators, start=1):
        result = probe(ctx.page, candidate)
        matches = result.get("matches")
        if type(matches) is not int or matches != 1 or result.get("visible") is not True:
            raise ValueError(
                f"locator probe {index} did not return exactly one visible match")
    try:
        ctx.db.update_run(ctx.run_id, recipe_sha256=actual)
    except Exception:
        raise ValueError("run evidence update failed") from None
    ctx._verified_resume = {
        "document": document,
        "recipe_sha256": actual,
    }
    return {"verified": True, "recipe_sha256": actual}


def make_action_handlers(ctx):
    """The control-socket handler map of one paused run (decision:
    coordinate-based - every element action resolves ``n`` from a fresh
    pagestate scan and acts on the element's rect center)."""
    page = ctx.page

    def screenshot():
        data = page.screenshot()
        return {"screenshot": base64.b64encode(data).decode("ascii")}

    def elements():
        return {"elements": _number_elements(scan_elements(page))}

    def context():
        return {"context": ctx.last_pause_context}

    def click(n):
        _require_element_number(n)
        cx, cy = _element_center(_number_elements(scan_elements(page)), n)
        page.mouse.click(cx, cy)
        return {"action": "click", "n": n}

    def fill(n, text=""):
        _require_element_number(n)
        cx, cy = _element_center(_number_elements(scan_elements(page)), n)
        page.mouse.click(cx, cy)
        page.keyboard.type(str(text))
        return {"action": "fill", "n": n}

    def press(key):
        page.keyboard.press(str(key))
        return {"action": "press", "key": str(key)}

    def drag(n, dx=0, dy=0):
        _require_element_number(n)
        cx, cy = _element_center(_number_elements(scan_elements(page)), n)
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx + float(dx), cy + float(dy), steps=10)
        page.mouse.up()
        return {"action": "drag", "n": n, "dx": float(dx), "dy": float(dy)}

    def locator_test(locator):
        return probe(page, locator)

    def resume_verified(expected_recipe_sha256, locators):
        return _verified_resume(ctx, expected_recipe_sha256, locators)

    def resume_login(expected_recipe_sha256, mode):
        return login_recovery.resume_login(ctx, expected_recipe_sha256, mode)

    return {
        "screenshot": screenshot,
        "elements": elements,
        "context": context,
        "click": click,
        "fill": fill,
        "press": press,
        "drag": drag,
        "locator_test": locator_test,
        "resume_verified": resume_verified,
        "resume_login": resume_login,
    }


def make_capture_action_handlers(capture):
    """The manual Copilot handler map of a manual session after the
    one-shot CDP attach (manual task mode 3d): the same coordinate-based
    actions as :func:`make_action_handlers`, but the page is resolved
    per request from the capture's newest not-closed attached page
    (``capture.primary_page()``) - a manual session has no single
    ``ctx.page`` (trace capture has not started, although the egress CDP
    barrier is attached), so there is no ``context``
    action and no pre-resolved page. When no page is open (the operator
    closed the tab), the action fails with a clean ``ok: false`` error
    the session page surfaces as a notify.
    """

    def _page():
        page = capture.primary_page()
        if page is None:
            raise RuntimeError(
                "no browser page is open in the session")
        return page

    def screenshot():
        data = _page().screenshot()
        return {"screenshot": base64.b64encode(data).decode("ascii")}

    def elements():
        return {"elements": _number_elements(scan_elements(_page()))}

    def click(n):
        _require_element_number(n)
        page = _page()
        cx, cy = _element_center(_number_elements(scan_elements(page)), n)
        page.mouse.click(cx, cy)
        return {"action": "click", "n": n}

    def fill(n, text=""):
        _require_element_number(n)
        page = _page()
        cx, cy = _element_center(_number_elements(scan_elements(page)), n)
        page.mouse.click(cx, cy)
        page.keyboard.type(str(text))
        return {"action": "fill", "n": n}

    def press(key):
        _page().keyboard.press(str(key))
        return {"action": "press", "key": str(key)}

    def drag(n, dx=0, dy=0):
        _require_element_number(n)
        page = _page()
        cx, cy = _element_center(_number_elements(scan_elements(page)), n)
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx + float(dx), cy + float(dy), steps=10)
        page.mouse.up()
        return {"action": "drag", "n": n, "dx": float(dx), "dy": float(dy)}

    def locator_test(locator):
        return probe(_page(), locator)

    return {
        "screenshot": screenshot,
        "elements": elements,
        "click": click,
        "fill": fill,
        "press": press,
        "drag": drag,
        "locator_test": locator_test,
    }


def pause_loop(ctx, reason, prompt, step_action_json, error, step_number=None,
               *, deadline_setting="pause_deadline_seconds",
               deadline_default=1800, notify_fn=None, handlers=None,
               tick=None, locator_probe=None, candidates=None, elements=None,
               service_name=None, login_proof_factory=None,
               login_retry_executor=None):
    """One pause: persist the context, push ntfy, serve the control socket.

    ``step_number`` is the failing step's recipe number, forwarded to the
    pause context (M3 decision 8); None for pauses without a step.
    ``locator_probe`` is forwarded to the pause context as the additive
    ``locator_probe`` key when present. ``candidates`` and ``elements`` are
    forwarded to ``build_pause_context``. Blocks in the waiting loop (main
    thread, between steps, so sync Playwright calls from the action
    handlers are safe). Returns ``"resume"``, ``"cancel"``, ``"review"`` or
    ``"timeout"`` (or the terminal outcome string a ``tick`` callback
    returns).

    The keyword arguments let the manual session hold (manual task mode)
    reuse the loop with its own semantics: ``deadline_setting`` /
    ``deadline_default`` select the hold deadline (a manual session is a
    working session, not a stuck run), ``notify_fn`` replaces the ntfy
    push (the manual session announces "session is live", not "needs
    attention"), ``handlers`` replaces the Copilot action map (the manual
    session serves the protocol v3 manual actions), and ``tick`` is called
    once per waiting-loop iteration for the capture-event pump and the
    child-exit check and may return a terminal outcome string. ``service_name``
    identifies the current recipe service for verified-resume target checks.
    ``login_proof_factory`` supplies reloaded-block proof for resume_login.
    ``login_retry_executor`` supplies guarded preparation/submit execution for
    the Retry once state machine.
    """
    ctx._verified_resume = None
    ctx._verified_login_resume = None
    ctx._login_proof_factory = (login_proof_factory or
                                getattr(ctx, "_login_proof_factory", None))
    ctx._login_retry_executor = (login_retry_executor or
                                 getattr(ctx, "_login_retry_executor", None))
    ctx._pause_reason = reason
    ctx._pause_service_name = (service_name or
                               getattr(ctx, "_pause_service_name",
                                       ctx.task["service"]))
    ctx._pause_step_number = step_number
    db = ctx.db
    deadline_seconds = int(db.get_setting(deadline_setting) or deadline_default)
    deadline_at = deadline_after(deadline_seconds)
    ctx.pause_count += 1
    ctx.last_pause_deadline = parse_ts(deadline_at)

    context = build_pause_context(
        ctx, reason, prompt, step_action_json, error, deadline_at, step_number,
        locator_probe=locator_probe, candidates=candidates, elements=elements)
    ctx.last_pause_context = context
    persist_pause(db, ctx.run_id, ctx.task["id"], reason, prompt, context, deadline_at)
    (notify_fn or notify.notify_pause)(db, db.get_run(ctx.run_id), ctx.task)

    sock_path = control_sock_path(ctx.run_id)
    server = ControlServer(
        sock_path, handlers if handlers is not None else make_action_handlers(ctx))
    try:
        # server.start() binds the socket file; it is inside the try so a
        # shutdown signal (RunInterrupted) landing in the setup window
        # between the bind and the waiting loop still unlinks the file in
        # the finally (C7.5).
        server.start()
        db.update_run(ctx.run_id, control_sock=str(sock_path))
        logger.warning(f"Run {ctx.run_id} paused ({reason}): {prompt}")
        while True:
            server.poll(PAUSE_POLL_SECONDS)
            if server.abort_outcome is not None:
                return server.abort_outcome
            if server.resume_requested:
                # The resume continues the run from this step boundary:
                # restore the task status persist_pause flipped to
                # "waiting" (cancel/timeout end the run instead; the
                # finalization releases the task either way).
                db.set_task_status(ctx.task["id"], "running")
                return "resume"
            if server.cancel_requested:
                return "cancel"
            if server.review_requested:
                return "review"
            if tick is not None:
                outcome = tick()
                if outcome:
                    logger.error(f"Run {ctx.run_id} hold ended ({reason}): {outcome}")
                    return outcome
            if deadline_passed(deadline_at):
                logger.error(
                    f"Run {ctx.run_id} pause deadline ({deadline_at}) exceeded")
                return "timeout"
    finally:
        server.close()
