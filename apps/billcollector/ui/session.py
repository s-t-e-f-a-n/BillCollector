# -*- coding: utf-8 -*-
"""The session page (M3 chunks S1.1-S1.3).

``/runs/<run_id>`` is the operator's intervention page - the ntfy deep
link target (M3 decision 2); it replaces the M2 redirect to the task
detail. The page is a state machine (M3 decision 3) polled from the DB
at the same ~2 s regime as the other pages:

- ``waiting`` -> the pause banner (reason, prompt, deadline countdown)
  and the tabs (S1.3): the Copilot view (S1.2, active by default) with
  the live screenshot + numbered overlay (decision 5), the element
 select (``n · role · name``), the selected element's locator row (D4:
  a read-only ``n · locator`` label + a copy button), the action bar
  (click / fill / press / drag per the element's ``actionTypes``),
  **Resume** and **Cancel**
   (confirmation dialog -> the protocol ``cancel``), the initial
   screenshot/elements fetch on page load, the ~5 s poll and the
   immediate post-action refresh (decision 4), an empty ``elements``
   list rendering the noVNC hint (decision 1) - and the noVNC tab
   (decision 6)
- ``running`` -> read-only observation (S1.3): the run's step
  screenshots (the ``PageStatus`` DB pattern, the dashboard step strip;
  the strip fills in live as new rows land) and the noVNC tab
  (decision 6), the step strip active by default
- ``ended``   -> the result (``success`` / ``failure`` / ``interrupted``
  / ``cancelled`` / ``needs_attention``) and, when ``pause_context`` is
  set, the last pause context read-only (reason, prompt, screenshot,
  elements). No noVNC (the display stack is reaped)

A ``manual`` pause (manual task mode) renders the session view instead of
the pause view while waiting: the noVNC-first tabs (the operator works in
noVNC; the Copilot tab is disabled until the one-shot capture attach
starts, which then renders the normal Copilot view into the tab) plus the
session assist card - the ``status`` payload line (download count,
capture state, credential availability), the vault clipboard assist
(disabled for the whole session when the preflight found no
credentials), **Start capture**, **Finish session** (the protocol
``resume``) and **Cancel** (the shared confirmation dialog) - polled at
the ~2 s regime. A finished manual run whose capture trace held a
download event offers the **Review generated recipe** link (the trainer's
proposal preloaded in the recipe editor, ``?proposal=<run_id>``).
- an unknown run id -> the 404 label (the M2 behavior)

The **Repair recipe** link (M3 chunk S2.3, decision 7) is offered for a
``step_failed`` pause - while the run is waiting and after it has
ended (the pause columns survive the resume): it links to the recipe
editor with the run's failure context preloaded
(``/recipes/<service>?run=<run_id>``), where the candidate picker is
the primary repair path.

The noVNC tab (M3 decision 6, C6) is a full-size iframe whose ``src``
is a same-origin URL on the UI port -
``/vnc/<port>/vnc.html?autoconnect=true&path=vnc/<port>/websockify&resize=scale``
(C6: the daemon serves the noVNC client and tunnels the RFB WebSocket
under the UI session; no noVNC ports are published). The query string
is what the noVNC client needs to connect its WebSocket to the same
origin - the session cookie rides the upgrade automatically, so one
URL works for localhost, LAN, and phone operators alike.
``resize=scale`` is noVNC's "Local Scaling": the whole remote screen
is scaled to fit the iframe (aspect preserved), so the full width is
visible in the default view without fullscreen; the operator can still
change the mode in noVNC's settings panel. The iframe is full-width
with the virtual screen's aspect ratio, and the in-display browser
window (manual session and auto run) is launched to fill the screen
edge-to-edge - so the noVNC window shows exactly the browser window,
in height and width, without letterbox bars or X desktop margin. The
RFB password (the per-run random credential) is shown above the iframe on
the authenticated session page, never in the URL or a log.

The Run row's pause columns are not cleared when a pause resolves (a
resume keeps ``pause_reason`` / ``pause_context`` so the ended view can
still show the last pause), so the state of an open run is decided by
the control socket's liveness (see :func:`run_state`), not by
``pause_reason`` alone.

Every control-socket request opens a short-lived client (decision 4) and
runs in a worker thread - the blocking socket call must never sit on
the UI event loop; all element updates happen back on the loop.
"""

import asyncio
import base64
import html as html_mod
import json
import logging
import os
import re
import time

from fastapi import Request
from nicegui import ui

from .. import config, display
from ..control import ControlClient, ControlError
from ..db import Database
from ..locators import prepare_probe_candidate
from ..recipes import load_recipe, parse_steps
from ..runner import MANUAL_PROPOSAL_FILENAME
from .auth import require_auth
from .format import deadline_text
from .layout import build_layout
from .runfiles import runfile_url
from .theme import ACTION_ICONS, pause_surface, pause_text

# The ~2 s DB poll regime (the other pages' interval).
REFRESH_INTERVAL = 2.0

# The Copilot poll (M3 decision 4): while waiting, the live screenshot
# and the element list are re-fetched every ~5 s (the page changes
# after an action), plus an immediate refresh right after every action.
COPILOT_REFRESH_INTERVAL = 5.0

# The badge colors of the page states (the dashboard's status colors).
STATE_COLORS = {"waiting": "orange", "running": "blue", "ended": "grey"}

# The empty-elements hint (M3 decision 1): a pause whose scan found no
# interactive element (the drag CAPTCHA is the standing case) is a
# state, not an error - the operator uses the noVNC view instead.
EMPTY_ELEMENTS_HINT = (
    "No interactive elements were detected on this page. "
    "Use the noVNC view to operate the page directly.")

# The numbered overlay badges (M3 decision 5): plain elements (no slot
# template), positioned absolutely by percentage over the screenshot.
BADGE_CLASSES = (
    "absolute -translate-x-1/2 -translate-y-1/2 rounded-full bg-blue-600 "
    "text-white text-xs font-bold w-6 h-6 flex items-center justify-center "
    "cursor-pointer z-10")

def control_sock_alive(run) -> bool:
    """Whether the run's control socket is live: its file (bound while
    the waiting loop serves it, unlinked on resume, cancel, timeout, or
    shutdown) still exists. A ``control_sock`` left behind by a
    resolved pause reads as dead."""
    path = run["control_sock"]
    return bool(path) and os.path.exists(path)


def run_state(run, sock_alive: bool) -> str:
    """The session-page state of a Run row (M3 decision 3): ``unknown``
    (no row), ``ended`` (a result is set), ``waiting`` (an open run with
    an active pause), ``running`` (open, no active pause).

    ``sock_alive`` (see :func:`control_sock_alive`) distinguishes a
    live pause from a run executing after its pause was resolved - the
    pause columns survive the resume (the ended view still shows the
    last pause context)."""
    if run is None:
        return "unknown"
    if run["result"] is not None:
        return "ended"
    if run["pause_reason"] and sock_alive:
        return "waiting"
    return "running"


def png_dims(data) -> tuple[int, int] | None:
    """The width and height of a PNG in bytes, read from the first
    chunk: the 8-byte signature, the 4-byte chunk length, the ``IHDR``
    type, then the 4-byte big-endian width and height at bytes 16-24 -
    no dependency (M3 decision 5: the overlay only needs the size).
    None when the data is missing, truncated, not a PNG signature, or
    does not start with an IHDR chunk: a non-PNG/corrupt screenshot
    renders without an overlay (the screenshot and the element list
    stay usable)."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 24:
        return None
    if bytes(data[:8]) != b"\x89PNG\r\n\x1a\n":
        return None
    if bytes(data[12:16]) != b"IHDR":
        return None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0:
        return None
    return width, height


def overlay_pct(rect, img_w: int, img_h: int) -> tuple[float, float] | None:
    """The center of an element ``rect`` (``{x, y, w, h}`` viewport
    pixels) as a percentage of the screenshot's pixel size (M3
    decision 5): ``left = (x + w/2) / img_w``, ``top = (y + h/2) /
    img_h``, each times 100. None when the image size is unusable (the
    zero-size guard), the rect is missing, or its values are not
    numeric - one bad rect must not kill the overlay."""
    if img_w is None or img_h is None or img_w <= 0 or img_h <= 0:
        return None
    rect = rect or {}
    try:
        x = float(rect.get("x", 0))
        y = float(rect.get("y", 0))
        w = float(rect.get("w", 0))
        h = float(rect.get("h", 0))
    except (TypeError, ValueError):
        return None
    return (x + w / 2) / img_w * 100, (y + h / 2) / img_h * 100


def novnc_iframe_html(port: int) -> str:
    """The noVNC tab's iframe (M3 decision 6, C6): the noVNC web
    client served by the daemon at ``/vnc/<port>/`` on the UI port
    (the UI session gate - no noVNC ports are published). The query
    string is what the client needs to connect its WebSocket to the
    same origin (``autoconnect``, and the tunnel's ``path`` - no
    leading slash, the client prefixes it). ``resize=scale`` selects
    noVNC's "Local Scaling": the whole remote screen is scaled to fit
    the iframe (aspect preserved), so the full width is visible in
    the default view without fullscreen; the operator can still
    switch the mode in noVNC's settings panel. The per-run RFB password is
    shown as text above the iframe on the authenticated session page - never
    in the URL or a log - and is cleared when the run ends.

    The iframe is full-width with the remote screen's aspect ratio
    (``display.xvfb_default_size()``): since the in-display browser
    window fills the virtual screen edge-to-edge, Local Scaling fills
    the iframe exactly - the noVNC window is the browser window in
    height and width, with no letterbox bars or desktop margin."""
    w, h = display.xvfb_default_size()
    return (f"<iframe src='/vnc/{port}/vnc.html?autoconnect=true"
            f"&path=vnc/{port}/websockify&resize=scale"
            f"&reconnect=true&reconnect_delay=1000' class='w-full rounded' "
            f"style='aspect-ratio: {w} / {h}; border: 1px solid #cbd5e1; "
            f"background: #0f172a;'></iframe>")


def _locator_candidate_text(locator) -> str:
    """One element's candidate locator (``{"locatorType", "arguments"}``)
    as ``name(k=v, ...)`` - the Copilot locator row's copyable text
    (D4). The ``n ·`` prefix is display-only (the operator pastes the
    locator into a recipe, not the element number)."""
    if not isinstance(locator, dict):
        return ""
    name = locator.get("locatorType")
    if not name:
        return ""
    args = locator.get("arguments") or {}
    if isinstance(args, dict) and args:
        return f"{name}({', '.join(f'{k}={v}' for k, v in args.items())})"
    return str(name)


def _element_locator_label(element) -> str:
    """The Copilot locator row's display label for a selected element:
    ``n · <locator>``; empty when the element carries no candidate."""
    if not isinstance(element, dict):
        return ""
    text = _locator_candidate_text(element.get("locator"))
    if not text:
        return ""
    return f"{element.get('n')} · {text}"


async def copy_to_clipboard(text: str) -> bool:
    """Copy ``text`` to the browser's clipboard (D4): one awaited
    ``navigator.clipboard.writeText`` round trip, ``True`` when the
    browser accepted it. The text is JSON-escaped so any locator value
    survives the round trip."""
    code = (
        "(async () => { try { await navigator.clipboard.writeText("
        + json.dumps(text)
        + "); return true; } catch (e) { return false; } })()"
    )
    return bool(await ui.run_javascript(code, timeout=2.0))


def pause_context_summary(run) -> dict | None:
    """The ended view's last pause context (M3 decision 3), parsed from
    ``Run.pause_context``: ``reason``, ``prompt``, the screenshot's
    ``/runfiles`` URL, and the elements as ``n · role · name`` lines.
    None when the column is empty or the JSON is corrupt - a broken
    context must not kill the ended view (the card is just omitted)."""
    if not run["pause_context"]:
        return None
    try:
        context = json.loads(run["pause_context"])
    except (TypeError, ValueError):
        return None
    if not isinstance(context, dict):
        return None
    shot = context.get("screenshot")
    shot_path = shot.get("path") if isinstance(shot, dict) else None
    elements = []
    for el in context.get("elements") or []:
        if not isinstance(el, dict):
            continue
        elements.append(
            f"{el.get('n')} · {el.get('role')} · {el.get('name')}")
    return {
        "reason": context.get("reason"),
        "prompt": context.get("prompt"),
        "shot_url": runfile_url(shot_path),
        "elements": elements,
    }


def repair_recipe_url(run, task) -> str | None:
    """The session page's **Repair recipe** link (M3 S2.3, decision 7):
    for a ``step_failed`` pause (waiting or ended), the recipe editor
    with the run's failure context preloaded
    (``/recipes/<service>?run=<run_id>``). None for the other pause
    reasons (``wait_user``, ``download_failed`` - the YAML path) and
    for a run whose task row is missing."""
    if run["pause_reason"] != "step_failed" or task is None:
        return None
    return f"/recipes/{task['service']}?run={run['id']}"


REVIEW_EVIDENCE_FILENAME = "review_evidence.json"

_logger = logging.getLogger(__name__)


def format_method_chain(methods: list) -> str:
    """Format a candidate's ``methods`` list as copyable chain text."""
    parts = []
    for entry in methods or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("method") or ""
        args = entry.get("arguments") or []
        if not args:
            parts.append(name)
            continue
        arg_strs = []
        for item in args:
            if isinstance(item, dict):
                for k, v in item.items():
                    if isinstance(v, bool):
                        arg_strs.append(f"{k}={'true' if v else 'false'}")
                    elif isinstance(v, str):
                        arg_strs.append(f"{k}={json.dumps(v)}")
                    else:
                        arg_strs.append(f"{k}={v!r}")
            else:
                arg_strs.append(repr(item))
        parts.append(f"{name}({', '.join(arg_strs)})")
    return " |> ".join(parts)


def append_review_evidence(run_id, entry: dict) -> None:
    """Best-effort append of one evidence record to review_evidence.json."""
    path = config.RUN_DIR / str(run_id) / REVIEW_EVIDENCE_FILENAME
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                data = []
        else:
            data = []
        data.append(entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    except (OSError, ValueError) as e:
        _logger.warning("Review evidence write failed (run %s): %s", run_id, e)


def proposal_url(run, task) -> str | None:
    """The session page's **Review generated recipe** link (manual task
    mode 3f): for a ``manual`` or ``proposal_review`` pause (waiting or
    ended - the pause columns survive the finish), the recipe editor with
    the session's trained proposal preloaded
    (``/recipes/<service>?proposal=<run_id>``). None for the other pause
    reasons, for a run whose task row is missing, and - the standing
    case - when the proposal file does not exist in the run's data dir
    (the trainer writes it only when the capture trace holds a
    download event)."""
    if run["pause_reason"] not in ("manual", "proposal_review") or task is None:
        return None
    proposal = config.RUN_DIR / str(run["id"]) / MANUAL_PROPOSAL_FILENAME
    if not proposal.is_file():
        return None
    return f"/recipes/{task['service']}?proposal={run['id']}"


def no_proposal_reason(run) -> str | None:
    """Explanation for an ended manual/proposal_review run that produced no
    ``recipe_proposal.yaml`` (W1 / F4 residual)."""
    if run["pause_reason"] not in ("manual", "proposal_review"):
        return None
    if run["result"] == "cancelled":
        return None
    run_dir = config.RUN_DIR / str(run["id"])
    if (run_dir / MANUAL_PROPOSAL_FILENAME).is_file():
        return None
    trace_path = run_dir / "capture_trace.json"
    events: list = []
    if trace_path.is_file():
        try:
            raw = json.loads(trace_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                events = raw
            elif isinstance(raw, dict) and isinstance(raw.get("events"), list):
                events = raw["events"]
        except (OSError, ValueError):
            events = []
    if not events:
        return (
            "No recipe proposal was generated because capture was not started "
            "before finishing the session. Next time, click Start capture "
            "before navigating and downloading."
        )
    has_download = any(
        isinstance(ev, dict) and ev.get("type") == "download"
        for ev in events
    )
    if not has_download:
        return (
            "No recipe proposal was generated because no download was "
            "recorded during capture. Start capture before triggering the "
            "download so the trainer can build a recipe."
        )
    return (
        "No recipe proposal was generated because the captured steps could "
        "not be mapped to recipe actions. Start capture before clicking "
        "through the portal to the download."
    )


def control_client(sock_path: str) -> ControlClient:
    """One short-lived control-socket client (M3 decision 4): the UI
    opens a fresh client per request (the socket lives under
    ``BC_DATA_DIR``, shared with the runner). Module-level so the UI
    tests can stub it (the D3.2 shared-module pattern) without a real
    socket."""
    return ControlClient(sock_path)


def send_action(sock_path: str, action: str, **args) -> dict:
    """One control request (blocking; called from a worker thread, never
    the UI event loop). Returns the response payload, raises
    :class:`ControlError` on transport failure or an ``ok: false``
    response."""
    return control_client(sock_path).request(action, **args)


def fetch_copilot(sock_path: str) -> tuple[str, list]:
    """One Copilot fetch (blocking; called from a worker thread): the
    live screenshot (base64) and the numbered element list."""
    client = control_client(sock_path)
    shot = client.request("screenshot").get("screenshot", "")
    elements = client.request("elements").get("elements", [])
    return shot, elements


def _details_summary_text(run, deadline: str = "") -> str:
    parts = []
    if run["pause_reason"]:
        parts.append(f"Reason: {run['pause_reason']}")
    if deadline:
        parts.append(deadline)
    elif run["started_at"]:
        parts.append(f"Started: {run['started_at']}")
    return " · ".join(parts)


def _render_state(box, run, state, refs, renderers) -> None:
    """The state's content (M3 decision 3): ``renderers`` maps each
    state to the page's view renderer (waiting S1.2, running / ended
    S1.3); ``refs`` carries the per-poll update targets across
    re-renders (the deadline label, the Copilot timer, the step strip)."""
    refs["deadline"] = None
    refs["details_summary"] = None
    refs["copilot_timer"] = None
    refs["manual_timer"] = None
    refs["copilot_enabled"] = False
    refs["copilot_tooltip"] = None
    refs["steps_box"] = None
    refs["steps_sig"] = None
    with box:
        renderers[state](box, run, refs)


_STEP_HEADER_RE = re.compile(r"^(\s*)-\s+step:\s*(\d+)\s*$")


def _yaml_step_blocks(raw_yaml: str) -> list[tuple[int | None, str]]:
    """Split raw recipe YAML into ``(step_number_or_None, block_text)``
    chunks so the UI can highlight the entire YAML block (including all
    indented child lines) belonging to the active step."""
    lines = raw_yaml.splitlines()
    blocks: list[tuple[int | None, list[str]]] = []
    cur_step: int | None = None
    cur_indent: int | None = None
    cur_lines: list[str] = []

    for line in lines:
        m = _STEP_HEADER_RE.match(line)
        if m:
            indent = len(m.group(1))
            step_no = int(m.group(2))
            if cur_indent is None or indent <= cur_indent:
                if cur_lines:
                    blocks.append((cur_step, cur_lines))
                cur_step = step_no
                cur_indent = indent
                cur_lines = [line]
                continue
        elif cur_step is not None and line.strip():
            leading = len(line) - len(line.lstrip(" "))
            if cur_indent is not None and leading < cur_indent:
                if cur_lines:
                    blocks.append((cur_step, cur_lines))
                cur_step = None
                cur_indent = None
                cur_lines = [line]
                continue
        cur_lines.append(line)

    if cur_lines:
        blocks.append((cur_step, cur_lines))
    return [(st, "\n".join(ls)) for st, ls in blocks]


def _current_step_number(
    run_row,
    steps: list[dict],
    page_rows: list,
    *,
    is_waiting: bool = False,
) -> int | None:
    """Resolve the step currently being executed (or paused on):
    1. ``pause_context.step_number`` when the run is waiting (paused);
    2. Otherwise, the next step after the highest ``PageStatus.step_number``
       recorded so far (or the first step when none recorded yet)."""
    if is_waiting and run_row is not None and run_row["pause_context"]:
        try:
            pc = json.loads(run_row["pause_context"])
            if isinstance(pc, dict) and pc.get("step_number") is not None:
                return int(pc["step_number"])
        except (TypeError, ValueError):
            pass
    step_nos = [
        s.get("number") if s.get("number") is not None else s.get("step")
        for s in steps
        if isinstance(s.get("number") if s.get("number") is not None else s.get("step"), int)
    ]
    if not step_nos:
        return None
    done = [
        r["step_number"] for r in page_rows
        if r["step_number"] is not None
    ]
    if not done:
        return step_nos[0]
    max_done = max(done)
    for n in step_nos:
        if n > max_done:
            return n
    return step_nos[-1]


def _yaml_scroll_anchor(
    yaml_blocks: list[tuple[int | None, str]],
    curr: int | None,
) -> int | None:
    """Return the step number that should sit at the top of the YAML scroll
    container: the active step itself for the first step, and the preceding
    step from the second step onward so the step before and the step(s)
    below the highlighted step remain visible."""
    if curr is None:
        return None
    step_nos = [st_no for st_no, _ in yaml_blocks if st_no is not None]
    if curr not in step_nos:
        return None
    idx = step_nos.index(curr)
    return step_nos[0] if idx == 0 else step_nos[idx - 1]


def register_session(db: Database, orchestrator=None) -> None:
    """Register the session page (``/runs/<run_id>``; M3 decision 2 - the
    ntfy deep link target, replacing the M2 task-detail redirect)."""

    @ui.page("/runs/{run_id}")
    async def session_page(request: Request, run_id: int) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        build_layout(db=db)
        run = db.get_run(run_id)
        if run is None:
            ui.label(f"Unknown run id: {run_id} (404)").classes("text-rose-400")
            return

        task = db.get_task(run["task_id"])
        state = run_state(run, control_sock_alive(run))
        title_text = (f"Run {run_id} · {task['service']}"
                      if task is not None else f"Run {run_id}")

        # ---- State views (waiting S1.2, running / ended S1.3) ------------
        refs: dict = {}

        def selected_element() -> dict | None:
            """The element of the select's current value from the last
            fetched list (None when nothing is selected)."""
            value = refs["elem_select"].value
            if value is None:
                return None
            return next((e for e in refs["elements"]
                         if e.get("n") == value), None)

        def update_actionbar() -> None:
            """Enable the per-element actions per the selected
            element's ``actionTypes`` (click / fill) and the target
            requirement: click / fill / drag need a selection, press is
            a plain keyboard action and always works."""
            el = selected_element()
            types = (el or {}).get("actionTypes") or []
            refs["click_btn"].set_enabled(bool(el) and "click" in types)
            refs["fill_btn"].set_enabled(bool(el) and "fill" in types)
            refs["fill_input"].set_enabled(bool(el) and "fill" in types)
            refs["drag_btn"].set_enabled(el is not None)
            refs["drag_dx"].set_enabled(el is not None)
            refs["drag_dy"].set_enabled(el is not None)
            locator_label = _element_locator_label(el) if el else ""
            refs["locator_row"].set_visibility(bool(el))
            refs["locator_label"].set_text(locator_label)
            refs["locator_label"].set_visibility(bool(locator_label))
            refs["copy_locator_btn"].set_enabled(bool(locator_label))

        def on_badge_tap(_e, n: int) -> None:
            """Tapping a numbered badge selects that element into the
            action bar (mobile-first: the phone is a first-class
            intervention device, M3 decision 5)."""
            if any(el.get("n") == n for el in refs["elements"]):
                refs["elem_select"].value = n
                update_actionbar()

        def render_copilot(shot_b64: str, elements: list) -> None:
            """The Copilot render from one fetch (the ~5 s poll, the
            post-action refresh): the screenshot + overlay rebuilt -
            the badges are positioned by percentage over the image
            (M3 decision 5) - and the element select and the
            empty-elements hint (M3 decision 1). The action bar
            survives the refresh (its enabled state is re-synced, the
            inputs keep their text)."""
            refs["elements"] = elements
            shot_bytes = None
            try:
                shot_bytes = base64.b64decode(shot_b64 or "") or None
            except (TypeError, ValueError):
                shot_bytes = None
            dims = png_dims(shot_bytes)
            box = refs["shot_box"]
            box.clear()
            with box:
                with ui.column().classes("w-full relative") \
                        .mark("session-shot-wrap"):
                    if shot_bytes is not None:
                        ui.image(f"data:image/png;base64,{shot_b64}") \
                            .classes("w-full max-h-[40rem]") \
                            .mark("session-screenshot")
                    if dims is not None:
                        img_w, img_h = dims
                        for el in elements:
                            pos = overlay_pct(el.get("rect"), img_w, img_h)
                            if pos is None:
                                continue
                            left, top = pos
                            n = el.get("n")
                            badge = ui.label(str(n)).classes(BADGE_CLASSES) \
                                .style(f"left: {left:.2f}%; top: {top:.2f}%")
                            badge.mark(f"session-badge-{n}")
                            badge.on("click", lambda _e, n=n: on_badge_tap(_e, n))
            has_elements = bool(elements)
            refs["hint"].set_visibility(not has_elements)
            refs["elem_select"].set_visibility(has_elements)
            if has_elements:
                options = {
                    el.get("n"):
                        f"{el.get('n')} · {el.get('role')} · {el.get('name')}"
                    for el in elements
                }
                # set_options keeps the selection when the element is
                # still there, resets it to None otherwise.
                refs["elem_select"].set_options(options)
            update_actionbar()

        async def refresh_copilot() -> None:
            """The Copilot refresh (M3 decision 4): while waiting, one
            blocking fetch (screenshot + elements) in a worker thread,
            then the render on the event loop. A ControlError (the run
            ended mid-request, the socket is unlinked) degrades to a
            notify + the DB state refresh - never a page crash."""
            run_row = db.get_run(run_id)
            if run_row is None:
                refresh()
                return
            if run_state(run_row, control_sock_alive(run_row)) != "waiting":
                refresh()
                return
            try:
                shot, elements = await asyncio.to_thread(
                    fetch_copilot, run_row["control_sock"])
            except ControlError as e:
                ui.notify(f"Session refresh failed: {e}", type="warning")
                refresh()
                return
            # Re-check after the fetch: a resume/cancel that landed
            # while it ran must not render into a state body that is
            # gone (the page self-heals on the next poll).
            current = db.get_run(run_id)
            if current is None or run_state(current,
                                            control_sock_alive(current)) \
                    != "waiting":
                refresh()
                return
            render_copilot(shot, elements)

        async def copilot_poll() -> None:
            """The ~5 s Copilot poll (M3 decision 4); the timer is
            created in ``render_copilot_view`` and stopped in
            ``refresh`` when the run leaves the waiting state."""
            await refresh_copilot()

        async def refresh_manual_status() -> None:
            """The manual session status poll (~2 s, manual task mode 3f):
            one blocking ``status`` request in a worker thread, then the
            assist update on the event loop. A ControlError (the run
            ended mid-request, the socket is unlinked) degrades to a
            notify + the DB state refresh - never a page crash."""
            run_row = db.get_run(run_id)
            if run_row is None:
                refresh()
                return
            if run_state(run_row, control_sock_alive(run_row)) != "waiting":
                refresh()
                return
            try:
                payload = await asyncio.to_thread(
                    send_action, run_row["control_sock"], "status")
            except ControlError as e:
                ui.notify(f"Session status refresh failed: {e}",
                          type="warning")
                refresh()
                return
            # Re-check after the fetch: a finish/cancel that landed while
            # it ran must not update a view that is gone (the page
            # self-heals on the next poll).
            current = db.get_run(run_id)
            if current is None or run_state(
                    current, control_sock_alive(current)) != "waiting":
                refresh()
                return
            if apply_manual_status(payload):
                # Capture just came on: the operator gets the first live
                # screenshot immediately, not on the first ~5 s tick.
                await refresh_copilot()

        def apply_manual_status(payload: dict) -> bool:
            """Apply one ``status`` payload to the manual session view
            (the assist status line, the clipboard assist's enabled
            state, the capture button, the credentials hint). Returns
            True when this payload enabled the Copilot view for the
            first time (capture reports on) - the caller then triggers
            the initial Copilot fetch."""
            downloads = payload.get("downloads", 0)
            capture_on = bool(payload.get("capture"))
            credentials = bool(payload.get("credentials"))
            refs["assist_status"].set_text(
                f"Downloads: {downloads} · Capture: "
                f"{'on' if capture_on else 'off'} · Credentials: "
                f"{'available' if credentials else 'unavailable'}")
            for btn in (refs["clipboard_username"],
                        refs["clipboard_password"], refs["clipboard_otp"]):
                btn.set_enabled(credentials)
            refs["cred_hint"].set_visibility(not credentials)
            if refs.get("review_btn") is not None:
                refs["review_btn"].set_visibility(bool(payload.get("trainable")))
            if refs.get("capture_feed_box") is not None:
                raw_events = payload.get("events")
                events = raw_events if isinstance(raw_events, list) else []
                live_yaml = str(payload.get("live_yaml") or "")
                if refs.get("capture_feed_count") is not None:
                    refs["capture_feed_count"].set_text(str(len(events)))
                if refs.get("capture_feed_hint") is not None:
                    if not capture_on:
                        refs["capture_feed_hint"].set_text(
                            "Capture is off. Click Start capture to watch "
                            "the recipe YAML develop live."
                        )
                        refs["capture_feed_hint"].set_visibility(True)
                    elif not live_yaml:
                        refs["capture_feed_hint"].set_text(
                            "Capture is on — interact with the page to see "
                            "YAML steps develop here..."
                        )
                        refs["capture_feed_hint"].set_visibility(True)
                    else:
                        refs["capture_feed_hint"].set_visibility(False)
                if refs.get("capture_graceful_next") is not None:
                    g_next = bool(payload.get("graceful_next"))
                    refs["capture_graceful_next"].set_enabled(capture_on)
                    if (not refs.get("capture_graceful_inflight")
                            and bool(refs["capture_graceful_next"].value) != g_next):
                        refs["capture_graceful_syncing"] = True
                        try:
                            refs["capture_graceful_next"].value = g_next
                        finally:
                            refs["capture_graceful_syncing"] = False
                if refs.get("capture_graceful_last") is not None:
                    refs["capture_graceful_last"].set_enabled(
                        capture_on and bool(events))
                if refs.get("capture_yaml_box") is not None:
                    if live_yaml != refs.get("capture_yaml_sig"):
                        refs["capture_yaml_sig"] = live_yaml
                        refs["capture_yaml_box"].clear()
                        if live_yaml:
                            blocks = _yaml_step_blocks(live_yaml)
                            latest_step = None
                            for st_no, text in blocks:
                                if st_no is not None and "method: close" not in text:
                                    latest_step = st_no
                            parts = []
                            for st_no, text in blocks:
                                escaped = html_mod.escape(text)
                                step_attr = (
                                    f' data-live-yaml-step="{st_no}"'
                                    if st_no is not None else ""
                                )
                                if latest_step is not None and st_no == latest_step:
                                    parts.append(
                                        f'<div{step_attr} class="bg-amber-500/20 '
                                        'border-l-2 border-amber-400 px-2 py-1 '
                                        'rounded-r text-amber-100">'
                                        f"{escaped}</div>"
                                    )
                                else:
                                    parts.append(
                                        f'<div{step_attr} class="px-2 py-0.5 '
                                        f'text-slate-300">{escaped}</div>'
                                    )
                            with refs["capture_yaml_box"]:
                                ui.html(
                                    '<pre class="m-0 font-mono text-[11px] '
                                    'leading-relaxed whitespace-pre '
                                    'overflow-x-auto">'
                                    + "".join(parts)
                                    + "</pre>",
                                    sanitize=False,
                                ).classes("w-full").mark("session-capture-yaml")
                            if latest_step is not None:
                                ui.run_javascript(
                                    "(() => {"
                                    f"const el = document.querySelector('[data-live-yaml-step=\"{latest_step}\"]');"
                                    "if (!el) return;"
                                    "const scroller = el.closest('.overflow-y-auto');"
                                    "if (scroller) {"
                                    "const top = scroller.scrollTop + ("
                                    "el.getBoundingClientRect().top - scroller.getBoundingClientRect().top);"
                                    "scroller.scrollTo({top: Math.max(0, top - 24), behavior: 'smooth'});"
                                    "} else {"
                                    "el.scrollIntoView({block: 'nearest', behavior: 'smooth'});"
                                    "}"
                                    "})();"
                                )
                    refs["capture_yaml_box"].set_visibility(bool(live_yaml))
            just_enabled = False
            if capture_on:
                refs["capture_btn"].disable()
                refs["capture_btn"].set_text("Capturing")
                refs["capture_btn"].props("color=negative")
                refs["capture_btn"].classes("bc-pulse-rose")
                if not refs.get("copilot_enabled"):
                    refs["copilot_enabled"] = True
                    just_enabled = True
                    if refs.get("copilot_tooltip") is not None:
                        refs["copilot_tooltip"].set_visibility(False)
                    refs["copilot_tab"].enable()
                    with refs["copilot_panel"]:
                        render_copilot_view(run, refs)
            return just_enabled

        async def do_action(action: str, note: str, **args) -> bool:
            """Send one control action (M3 decision 4): the blocking
            socket request in a worker thread, then a ui.notify with
            ``note`` on the event loop. The action's protocol arguments
            travel in ``args`` (``text`` among them for ``fill``) - they
            must not collide with the signature's own names. A
            ControlError (the run ended mid-request) degrades to a
            notify + the DB state refresh - never a page crash. True
            when the action was sent."""
            run_row = db.get_run(run_id)
            if run_row is None or not run_row["control_sock"]:
                ui.notify(f"{action}: no live control channel",
                          type="warning")
                return False
            try:
                await asyncio.to_thread(
                    send_action, run_row["control_sock"], action, **args)
            except ControlError as e:
                ui.notify(f"{action} failed: {e}", type="negative")
                refresh()
                return False
            ui.notify(note)
            return True

        def refresh() -> None:
            """DB poll (~2 s): the state badge, the state body on a
            state change (the Copilot and the manual status timers stop
            when the run leaves the waiting state), the deadline
            countdown while waiting, and the step strip while running
            (new PageStatus rows)."""
            run_row = db.get_run(run_id)
            if run_row is None:
                return
            new_state = run_state(run_row, control_sock_alive(run_row))
            state_badge.set_text(new_state)
            state_badge.props(f"color={STATE_COLORS.get(new_state, 'grey')}")
            menu_cancel.set_visibility(new_state == "waiting")
            new_sig = (new_state, run_row["pause_reason"])
            if new_sig != state_sig["sig"]:
                state_sig["sig"] = new_sig
                if refs.get("copilot_timer") is not None:
                    refs["copilot_timer"].cancel()
                refs["copilot_timer"] = None
                if refs.get("manual_timer") is not None:
                    refs["manual_timer"].cancel()
                refs["manual_timer"] = None
                if new_state == "ended":
                    if (run_row["pause_reason"] in ("manual", "proposal_review")
                            and run_row["result"] != "cancelled"):
                        proposal_link = proposal_url(
                            run_row, db.get_task(run_row["task_id"]))
                        if proposal_link:
                            ui.navigate.to(proposal_link)
                            return
                    else:
                        ui.navigate.to("/")
                        return
                bar_tabs_box.clear()
                bar_row2_box.clear()
                content_box.clear()
                _render_state(content_box, run_row, new_state, refs,
                              renderers)
            if new_state == "waiting":
                dl = deadline_text(run_row["pause_deadline_at"])
                bar_deadline.set_text(dl)
                bar_deadline.set_visibility(bool(dl))
                if refs.get("deadline") is not None:
                    refs["deadline"].set_text(dl)
                if refs.get("details_summary") is not None:
                    refs["details_summary"].set_text(
                        _details_summary_text(run_row, dl))
            else:
                bar_deadline.set_text("")
                bar_deadline.set_visibility(False)
            if new_state in ("running", "waiting") and refs.get("ref_state") is not None:
                _refresh_recipe_reference(refs, run_row)

        # The cancel confirmation dialog is shared by the pause Copilot
        # view's **Cancel run** and the manual session assist's **Cancel**
        # (created on first use, so its markers stay unique on the page
        # either way - only one waiting view renders at a time).
        cancel = {"dialog": None}

        def ensure_cancel_dialog() -> None:
            if cancel["dialog"] is not None:
                return

            async def on_cancel_confirm(_e) -> None:
                cancel["dialog"].close()
                if await do_action("cancel", "Cancel sent; the run ends"):
                    refresh()

            with ui.dialog() as dialog, ui.card().classes("w-96"):
                ui.label("Cancel the run?").classes("text-h6")
                ui.label("The pause is aborted and the run ends as "
                         "cancelled.")
                with ui.row().classes(
                        "w-full justify-end items-center gap-2"):
                    go_back_btn = ui.button(icon="arrow_back",
                                            on_click=dialog.close) \
                        .props("flat").mark("session-cancel-go-back")
                    with go_back_btn:
                        ui.tooltip("Go back")
                    cancel_ok = ui.button("Cancel run") \
                        .mark("session-cancel-confirm") \
                        .props("color=negative")
                    cancel_ok.on("click", on_cancel_confirm)
            cancel["dialog"] = dialog

        def open_cancel_dialog() -> None:
            ensure_cancel_dialog()
            cancel["dialog"].open()

        def _refresh_recipe_reference(refs_dict: dict, run_row) -> None:
            """Re-render the side-by-side Recipe Reference Steps + YAML
            panels when the active step or PageStatus screenshots change."""
            rstate = refs_dict.get("ref_state")
            if rstate is None:
                return
            page_rows = db.list_page_status(run_id)
            cur_state = run_state(run_row, control_sock_alive(run_row))
            is_running = cur_state == "running"
            curr = _current_step_number(
                run_row, rstate["steps"], page_rows,
                is_waiting=(cur_state == "waiting"),
            )
            sig = (curr, tuple(r["id"] for r in page_rows), is_running)
            if sig == rstate.get("sig"):
                return
            rstate["sig"] = sig
            if curr != rstate.get("step_no"):
                rstate["step_no"] = curr
                rstate["step_started_at"] = time.monotonic()

            shots_by_step: dict[int, list[str]] = {}
            for r in page_rows:
                url = runfile_url(r["screenshot_path"])
                if url and r["step_number"] is not None:
                    shots_by_step.setdefault(r["step_number"], []).append(url)

            steps_box = rstate["steps_box"]
            steps_box.clear()
            with steps_box:
                for st in rstate["steps"]:
                    st_no = st.get("number") if st.get("number") is not None else st.get("step")
                    is_curr = curr is not None and st_no == curr
                    box_cls = (
                        "w-full rounded px-2 py-1.5 border "
                        + (
                            "bg-amber-500/15 border-amber-400/60"
                            if is_curr
                            else "bg-slate-950/60 border-slate-800/80"
                        )
                    )
                    with ui.column().classes(box_cls):
                        with ui.row().classes(
                                "w-full items-center justify-between gap-1"):
                            title = f"#{st_no}"
                            if st.get("description"):
                                title += f" — {st['description']}"
                            ui.label(title).classes(
                                "text-xs font-semibold "
                                + ("text-amber-300" if is_curr else "text-slate-200")
                            )
                            if is_curr:
                                ui.badge("Current step", color="amber") \
                                    .props("outline") \
                                    .mark("session-recipe-current-step")
                        for line in st.get("methods") or st.get("lines") or []:
                            ui.label(line).classes(
                                "text-[11px] font-mono text-slate-400 "
                                "break-all whitespace-pre-wrap"
                            )
                        for url in shots_by_step.get(st_no, []):
                            ui.image(url).classes(
                                "w-full max-h-36 object-contain cursor-pointer "
                                "rounded mt-1 border border-slate-700"
                            ).mark("session-step-thumb") \
                                .on("click", lambda _e, u=url: open_shot(u))

            yaml_box = rstate["yaml_box"]
            yaml_box.clear()
            with yaml_box:
                parts = []
                for st_no, text in rstate["yaml_blocks"]:
                    escaped = html_mod.escape(text)
                    step_attr = f' data-yaml-step="{st_no}"' if st_no is not None else ""
                    if curr is not None and st_no == curr:
                        countdown_html = ""
                        if is_running:
                            max_att = 1 if "graceful: true" in text.lower() else 3
                            total_s = max_att * 30
                            elapsed = time.monotonic() - rstate.get(
                                "step_started_at", time.monotonic())
                            rem_total = max(0, int(round(total_s - elapsed)))
                            if rem_total <= 0:
                                cd_text = "pausing…"
                            else:
                                att = min(max_att, ((total_s - rem_total) // 30) + 1)
                                rem_att = ((rem_total - 1) % 30) + 1
                                cd_text = (
                                    f"attempt {att}/{max_att} · {rem_att}s"
                                    if max_att > 1
                                    else f"timeout {rem_att}s"
                                )
                            countdown_html = (
                                '<span data-yaml-countdown="1" '
                                f'data-rem-total="{rem_total}" '
                                f'data-max-att="{max_att}" '
                                'class="float-right text-[10px] font-semibold '
                                'text-amber-200 bg-amber-950/90 border '
                                'border-amber-400/60 rounded px-1.5 py-0.5">'
                                f"{cd_text}</span>"
                            )
                        parts.append(
                            f'<div{step_attr} class="bg-amber-500/20 border-l-2 '
                            'border-amber-400 px-2 py-1 rounded-r '
                            'text-amber-100">'
                            f"{countdown_html}{escaped}</div>"
                        )
                    else:
                        parts.append(
                            f'<div{step_attr} class="px-2 py-0.5 text-slate-300">'
                            f"{escaped}</div>"
                        )
                ui.html(
                    '<pre class="m-0 font-mono text-[11px] leading-relaxed '
                    'whitespace-pre overflow-x-auto">'
                    + "".join(parts)
                    + "</pre>",
                    sanitize=False,
                ).classes("w-full").mark("session-recipe-yaml")
                if is_running and curr is not None:
                    ui.run_javascript(
                        "(() => {"
                        "if (window.__bcYamlCountdown) clearInterval(window.__bcYamlCountdown);"
                        "window.__bcYamlCountdown = setInterval(() => {"
                        "const el = document.querySelector('[data-yaml-countdown]');"
                        "if (!el || !el.isConnected) {"
                        "clearInterval(window.__bcYamlCountdown); return; }"
                        "const maxAtt = parseInt(el.dataset.maxAtt || '3', 10) || 3;"
                        "const total = maxAtt * 30;"
                        "const next = Math.max(0, (parseInt(el.dataset.remTotal || '0', 10) || 0) - 1);"
                        "el.dataset.remTotal = String(next);"
                        "if (next <= 0) { el.textContent = 'pausing…'; return; }"
                        "const att = Math.min(maxAtt, Math.floor((total - next) / 30) + 1);"
                        "const remAtt = ((next - 1) % 30) + 1;"
                        "el.textContent = maxAtt > 1 "
                        "? ('attempt ' + att + '/' + maxAtt + ' · ' + remAtt + 's') "
                        ": ('timeout ' + remAtt + 's');"
                        "}, 1000);"
                        "})();"
                    )
                anchor = _yaml_scroll_anchor(rstate["yaml_blocks"], curr)
                if anchor is not None:
                    ui.run_javascript(
                        "(() => {"
                        f"const el = document.querySelector('[data-yaml-step=\"{anchor}\"]');"
                        "if (!el) return;"
                        "const scroller = el.closest('.overflow-y-auto');"
                        "if (scroller) {"
                        "const top = scroller.scrollTop + ("
                        "el.getBoundingClientRect().top - scroller.getBoundingClientRect().top);"
                        "scroller.scrollTo({top: Math.max(0, top), behavior: 'smooth'});"
                        "} else {"
                        "el.scrollIntoView({block: 'start', behavior: 'smooth'});"
                        "}"
                        "})();"
                    )

        def _render_recipe_reference(run_row, refs_dict: dict | None = None) -> None:
            """Compact side-by-side recipe reference next to noVNC: shows
            Steps (with inline vertical step screenshots) and YAML (default,
            with the active step's entire YAML block highlighted in color)."""
            if task is None:
                return
            recipe_path = config.recipe_path_for(task["service"])
            if not recipe_path.exists():
                with ui.card().classes(
                        "w-full xl:w-[26rem] shrink-0 border border-slate-800 "
                        "bg-slate-900/90 p-3 gap-2") \
                        .mark("session-capture-feed-placeholder"):
                    ui.label("Live recipe YAML").classes(
                        "text-sm font-semibold text-slate-100")
                    ui.label("Starting browser session…").classes(
                        "text-xs text-slate-400")
                return
            try:
                raw_yaml = recipe_path.read_text(encoding="utf-8")
                _ok, _err, _txt, recipe_doc = load_recipe(
                    recipe_path, check_methods=False)
                steps = parse_steps(recipe_doc) if isinstance(recipe_doc, dict) else []
            except Exception:
                return

            with ui.card().classes(
                    "w-full xl:w-[26rem] shrink-0 border border-slate-800 "
                    "bg-slate-900/90 p-3 gap-2") \
                    .mark("session-recipe-ref"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"Recipe: {task['service']}") \
                        .classes("text-sm font-semibold text-slate-100")
                    ui.link("Open editor",
                            f"/recipes/{task['service']}?run={run_row['id']}") \
                        .classes("text-xs text-sky-400 hover:text-sky-300")
                with ui.tabs().props("dense no-caps align=left") \
                        .classes("w-full text-xs") as ref_tabs:
                    ui.tab("Steps").mark("session-ref-steps-tab")
                    ui.tab("YAML").mark("session-ref-yaml-tab")
                with ui.tab_panels(ref_tabs, value="YAML") \
                        .classes("w-full bg-transparent p-0"):
                    with ui.tab_panel("Steps").classes(
                            "p-0 pt-2 max-h-[68vh] overflow-y-auto"):
                        steps_box = ui.column().classes("w-full gap-1.5")
                    with ui.tab_panel("YAML").classes(
                            "p-0 pt-2 max-h-[68vh] overflow-y-auto"):
                        yaml_box = ui.column().classes("w-full gap-0")

            target_refs = refs_dict if refs_dict is not None else {}
            target_refs["ref_state"] = {
                "steps": steps,
                "yaml_blocks": _yaml_step_blocks(raw_yaml),
                "steps_box": steps_box,
                "yaml_box": yaml_box,
                "sig": None,
            }
            _refresh_recipe_reference(target_refs, run_row)

        def render_novnc(run, refs_dict: dict | None = None,
                         right_panel=None) -> None:
            """The noVNC view (M3 decision 6, C6): the same-origin
            iframe while the run is alive, paired side-by-side with either
            an explicit ``right_panel`` (manual training live capture feed)
            or the Recipe Reference panel (Steps | YAML, YAML default) when
            a recipe exists. No port on the row -> a hint instead of a
            dead iframe."""
            port = run["novnc_port"]
            password = db.get_run_vnc_password(run["id"])
            if password:
                ui.label("VNC password (this run only; cleared at run end):") \
                    .classes("text-xs text-slate-400")
                ui.label(password).classes(
                    "font-mono text-sm text-amber-200 select-all") \
                    .mark("session-vnc-password")
            if port is None:
                ui.label("noVNC is not available for this run.") \
                    .classes("text-slate-400").mark("session-novnc-unavailable")
            else:
                with ui.row().classes(
                        "w-full flex-col xl:flex-row items-start gap-3"):
                    with ui.column().classes("flex-1 min-w-0 w-full"):
                        ui.html(novnc_iframe_html(port), sanitize=False) \
                            .classes("w-full").mark("session-novnc")
                        ui.run_javascript(
                            "(() => {"
                            f"const iframe = document.querySelector('iframe[src^=\"/vnc/{port}/\"]');"
                            "if (!iframe) return;"
                            "let attempts = 0;"
                            "const timer = setInterval(() => {"
                            "attempts += 1;"
                            "if (!iframe.isConnected || attempts > 20) { clearInterval(timer); return; }"
                            "let doc;"
                            "try { doc = iframe.contentDocument; } catch (_) { return; }"
                            "if (!doc || !doc.documentElement) return;"
                            "const cls = doc.documentElement.classList;"
                            "if (cls.contains('noVNC_connected')) { clearInterval(timer); return; }"
                            "if (cls.contains('noVNC_connecting')) return;"
                            "const btn = doc.getElementById('noVNC_connect_button');"
                            "if (btn) btn.click();"
                            "}, 1000);"
                            "})();"
                        )
                    if right_panel is not None:
                        right_panel()
                    else:
                        _render_recipe_reference(run, refs_dict)

        def open_shot(url: str) -> None:
            """Step thumbnail click -> the full image in a dialog (the
            dashboard step-strip pattern)."""
            with ui.dialog() as dlg:
                dlg.open()
                ui.image(url).classes("max-h-[80vh]")

        def render_details_footer(run, refs, summary_text: str,
                                  build_body) -> None:
            with ui.column().classes(
                    "w-full rounded-lg border border-slate-800 "
                    "bg-slate-900/70 px-3 py-2 gap-2") \
                    .mark("session-details-footer"):
                with ui.row().classes(
                        "w-full items-center gap-2 cursor-pointer") \
                        .mark("session-details-bar"):
                    toggle_btn = ui.button(icon="chevron_right") \
                        .props("flat dense") \
                        .mark("session-details-toggle")
                    ui.label("Session details & log").classes(
                        "text-sm font-medium text-slate-200")
                    refs["details_summary"] = ui.label(summary_text).classes(
                        "text-xs text-slate-400 font-mono truncate") \
                        .mark("session-details-summary")
                details_body = ui.column().classes(
                    "w-full gap-2 hidden").mark("session-details-body")
                with details_body:
                    build_body()

                def on_toggle(_e) -> None:
                    if "hidden" in details_body.classes:
                        details_body.classes(remove="hidden")
                        toggle_btn.props("icon=expand_more")
                    else:
                        details_body.classes("hidden")
                        toggle_btn.props("icon=chevron_right")

                toggle_btn.on("click", on_toggle)

        def render_copilot_view(run, refs, controls_box=None,
                                repair_url: str | None = None) -> None:
            """The Copilot tab of the waiting view (S1.2, M3 decisions
            1/4/5): the live screenshot + overlay are rebuilt on every
            refresh; the element select and the action bar are stable
            across refreshes (the inputs keep their text, the enabled
            state is re-synced). Renders into the *current* slot (the
            Copilot tab panel, decision 3) - the caller must open the
            tab panel first. The ~5 s Copilot poll (decision 4) starts
            here and stops in ``refresh`` when the run leaves the
            waiting state."""
            refs["elements"] = []

            def build_controls() -> None:
                refs["elem_select"] = ui.select(
                    options={}, value=None, label="Element") \
                    .props("clearable dense outlined") \
                    .classes("w-64").mark("session-elem-select")
                refs["elem_select"].set_visibility(False)
                refs["elem_select"].on_value_change(
                    lambda _e: update_actionbar())
                refs["locator_row"] = ui.row().classes(
                    "items-center gap-1.5").mark("session-locator-row")
                with refs["locator_row"]:
                    refs["locator_label"] = ui.label("").classes(
                        "font-mono text-xs text-slate-300") \
                        .mark("session-locator-label")
                    refs["copy_locator_btn"] = ui.button(icon="content_copy") \
                        .props("no-caps dense flat") \
                        .mark("session-copy-locator")
                    with refs["copy_locator_btn"]:
                        ui.tooltip("Copy the selected element's locator")
                refs["locator_row"].set_visibility(False)
                if controls_box is not None:
                    ui.space()
                if repair_url:
                    with ui.link("Repair recipe", repair_url) \
                            .props("no-caps").classes(
                                "inline-flex items-center gap-1 text-sm "
                                "text-sky-400 hover:text-sky-300") \
                            .mark("session-repair"):
                        ui.icon("arrow_forward").classes("text-base")
                if controls_box is not None:
                    with ui.row().classes("items-center gap-2") \
                            .mark("session-controls"):
                        refs["resume_btn"] = ui.button(
                            "Resume", icon=ACTION_ICONS["resume"]) \
                            .props("no-caps dense color=primary") \
                            .mark("session-resume")
                        refs["cancel_btn"] = ui.button(
                            "Cancel run", icon="cancel") \
                            .props("no-caps dense color=negative") \
                            .mark("session-cancel")

            if controls_box is not None:
                with controls_box:
                    build_controls()
            else:
                with ui.row().classes(
                        "w-full items-center flex-wrap gap-2 mb-2"):
                    build_controls()

            with ui.row().classes(
                    "w-full flex-col lg:flex-row items-start gap-4"):
                refs["shot_box"] = ui.column().classes(
                    "flex-1 min-w-0 w-full").mark("session-shot-box")
                with refs["shot_box"]:
                    ui.label("Waiting for live screenshot…").classes(
                        "text-sm text-slate-500 p-4") \
                        .mark("session-shot-loading")
                with ui.column().classes(
                        "w-full lg:w-80 shrink-0 rounded-lg border "
                        "border-slate-800 bg-slate-900 p-3 gap-2"):
                    ui.label("Action on selected element").classes(
                        "text-xs font-semibold uppercase tracking-wider "
                        "text-slate-400")
                    refs["hint"] = ui.label(EMPTY_ELEMENTS_HINT) \
                        .classes("text-slate-400 text-sm") \
                        .mark("session-novnc-hint")
                    refs["hint"].set_visibility(False)
                    with ui.row().classes(
                            "w-full flex-wrap items-center gap-2") \
                            .mark("session-actionbar"):
                        refs["click_btn"] = ui.button(icon="touch_app") \
                            .props("no-caps").mark("session-click")
                        with refs["click_btn"]:
                            ui.tooltip("Click element")
                        refs["fill_input"] = ui.input("") \
                            .props("dense outlined").classes("w-40") \
                            .mark("session-fill-input")
                        refs["fill_btn"] = ui.button(icon="text_fields") \
                            .props("no-caps").mark("session-fill")
                        with refs["fill_btn"]:
                            ui.tooltip("Fill element")
                        refs["press_input"] = ui.input("") \
                            .props("dense outlined").classes("w-28") \
                            .mark("session-press-input")
                        refs["press_btn"] = ui.button(icon="keyboard") \
                            .props("no-caps").mark("session-press")
                        with refs["press_btn"]:
                            ui.tooltip("Press key")
                        refs["drag_dx"] = ui.number("dx", value=0,
                                                    format="%.0f") \
                            .props("dense outlined").classes("w-20") \
                            .mark("session-drag-dx")
                        refs["drag_dy"] = ui.number("dy", value=0,
                                                    format="%.0f") \
                            .props("dense outlined").classes("w-20") \
                            .mark("session-drag-dy")
                        refs["drag_btn"] = ui.button(icon="open_with") \
                            .props("no-caps").mark("session-drag")
                        with refs["drag_btn"]:
                            ui.tooltip("Drag element")

            async def on_click(_e) -> None:
                el = selected_element()
                if el is None:
                    return
                if await do_action("click", f"Click {el['n']} sent",
                                   n=el["n"]):
                    await refresh_copilot()

            async def on_fill(_e) -> None:
                el = selected_element()
                if el is None:
                    return
                if await do_action("fill", f"Fill {el['n']} sent",
                                   n=el["n"],
                                   text=str(refs["fill_input"].value
                                             or "")):
                    await refresh_copilot()

            async def on_press(_e) -> None:
                key = str(refs["press_input"].value or "").strip()
                if not key:
                    ui.notify("Enter a key to press", type="warning")
                    return
                if await do_action("press", f"Press {key} sent",
                                   key=key):
                    await refresh_copilot()

            async def on_drag(_e) -> None:
                el = selected_element()
                if el is None:
                    return

                def num(value) -> float:
                    try:
                        return float(value)
                    except (TypeError, ValueError):
                        return 0.0

                if await do_action(
                        "drag", f"Drag {el['n']} sent", n=el["n"],
                        dx=num(refs["drag_dx"].value),
                        dy=num(refs["drag_dy"].value)):
                    await refresh_copilot()

            async def on_copy_locator(_e) -> None:
                el = selected_element()
                if el is None:
                    return
                text = _locator_candidate_text(el.get("locator"))
                if not text:
                    ui.notify("No locator to copy", type="warning")
                    return
                try:
                    copied = await copy_to_clipboard(text)
                except Exception:
                    copied = False
                if copied:
                    ui.notify("Locator copied")
                else:
                    ui.notify("Copy failed: the browser clipboard is "
                               "unavailable", type="negative")

            async def on_resume(_e) -> None:
                if await do_action("resume",
                                   "Resume sent; the run continues"):
                    refresh()

            refs["click_btn"].on("click", on_click)
            refs["fill_btn"].on("click", on_fill)
            refs["press_btn"].on("click", on_press)
            refs["drag_btn"].on("click", on_drag)
            refs["copy_locator_btn"].on("click", on_copy_locator)
            if controls_box is not None:
                refs["resume_btn"].on("click", on_resume)
                refs["cancel_btn"].on("click", open_cancel_dialog)

            refs["copilot_timer"] = ui.timer(
                COPILOT_REFRESH_INTERVAL, copilot_poll)
            update_actionbar()

        def render_waiting(box, run, refs) -> None:
            """The waiting view (M3 decision 3, S1.2/S1.3): sticky top-bar
            tabs (Copilot active by default, noVNC tab), Row 2 element
            select / locator / Resume / Cancel, full-width viewport, and
            the pause details in the collapsible footer."""
            repair_url = repair_recipe_url(
                run, db.get_task(run["task_id"]))
            with bar_tabs_box:
                with ui.tabs().props("dense inline-label no-caps") as tabs:
                    ui.tab("Copilot").mark(
                        "session-copilot-tab session-bar-tab-copilot")
                    ui.tab("noVNC").mark(
                        "session-novnc-tab session-bar-tab-novnc")
            with box:
                with ui.tab_panels(tabs, value="Copilot") \
                        .classes("w-full"):
                    with ui.tab_panel("Copilot") \
                            .mark("session-copilot-panel"):
                        render_copilot_view(
                            run, refs, controls_box=bar_row2_box,
                            repair_url=repair_url)
                    with ui.tab_panel("noVNC") \
                            .mark("session-novnc-tab-panel"):
                        render_novnc(run)

                def build_pause_details() -> None:
                    with ui.card().classes(f"w-full {pause_surface()}") \
                            .mark("session-pause"):
                        ui.label("Paused").classes(f"{pause_text()} text-h6")
                        if run["pause_reason"]:
                            ui.label(f"Reason: {run['pause_reason']}") \
                                .mark("session-pause-reason")
                        if run["pause_prompt"]:
                            ui.label(f"Prompt: {run['pause_prompt']}") \
                                .mark("session-pause-prompt")
                        refs["deadline"] = ui.label("") \
                            .mark("session-pause-deadline")

                render_details_footer(
                    run, refs,
                    _details_summary_text(
                        run, deadline_text(run["pause_deadline_at"])),
                    build_pause_details)

        def render_manual_waiting(box, run, refs) -> None:
            """The manual session waiting view (manual task mode 3f, v1
            Option A): sticky top-bar tabs (noVNC-first, Copilot disabled
            with tooltip until capture attaches), Row 2 assist strip
            (clipboard copy, status, Start capture, Finish, Cancel),
            full-width noVNC viewport, and collapsible details footer."""
            with bar_tabs_box:
                with ui.tabs().props("dense inline-label no-caps") as tabs:
                    ui.tab("noVNC").mark(
                        "session-novnc-tab session-bar-tab-novnc")
                    with ui.tab("Copilot").mark(
                            "session-copilot-tab session-bar-tab-copilot") \
                            as copilot_tab:
                        refs["copilot_tooltip"] = ui.tooltip(
                            "Start capture to enable Copilot") \
                            .mark("session-copilot-tooltip")
                    copilot_tab.disable()
                    refs["copilot_tab"] = copilot_tab

            with bar_row2_box:
                with ui.row().classes(
                        "w-full items-center flex-wrap gap-2") \
                        .mark("session-assist"):
                    with ui.row().classes("items-center gap-1.5") \
                            .mark("session-clipboard"):
                        refs["clipboard_username"] = ui.button(
                            "Username", icon="content_paste") \
                            .props("no-caps dense outline") \
                            .mark("session-clipboard-username")
                        refs["clipboard_password"] = ui.button(
                            "Password", icon="content_paste") \
                            .props("no-caps dense outline") \
                            .mark("session-clipboard-password")
                        refs["clipboard_otp"] = ui.button(
                            "TOTP", icon="content_paste") \
                            .props("no-caps dense outline") \
                            .mark("session-clipboard-otp")
                        ui.label("Click field, then Ctrl+V") \
                            .classes("text-xs text-slate-400") \
                            .mark("session-clipboard-hint")
                    refs["assist_status"] = ui.label("") \
                        .classes("text-xs font-mono text-slate-300") \
                        .mark("session-assist-status")
                    refs["cred_hint"] = ui.label(
                        "No vault credentials for this session; "
                        "the clipboard assist is unavailable.") \
                        .classes("text-slate-400 text-xs") \
                        .mark("session-assist-cred-hint")
                    refs["cred_hint"].set_visibility(False)
                    ui.space()
                    refs["capture_btn"] = ui.button(
                        "Start capture", icon="fiber_manual_record") \
                        .props("no-caps dense color=primary") \
                        .mark("session-capture-start")
                    with refs["capture_btn"]:
                        ui.tooltip(
                            "Pass any login challenge first, then start "
                            "capture before navigating and downloading"
                        ).mark("session-capture-tooltip")
                    with ui.row().classes("items-center gap-1.5") \
                            .mark("session-manual-controls"):
                        refs["review_btn"] = ui.button(
                            "Review proposal", icon="fact_check") \
                            .props("no-caps dense color=secondary") \
                            .mark("session-review-proposal")
                        refs["review_btn"].set_visibility(False)
                        refs["finish_btn"] = ui.button(
                            "Finish session", icon="check") \
                            .props("no-caps dense color=primary") \
                            .mark("session-finish")
                        refs["cancel_btn"] = ui.button(
                            icon="cancel") \
                            .props("no-caps dense color=negative") \
                            .mark("session-manual-cancel")
                        with refs["cancel_btn"]:
                            ui.tooltip("Cancel run")

            def render_capture_feed() -> None:
                with ui.card().classes(
                        "w-full xl:w-[26rem] shrink-0 sticky top-2 "
                        "border border-slate-800 bg-slate-900/90 p-3 gap-2") \
                        .mark("session-capture-feed"):
                    with ui.row().classes(
                            "w-full items-center justify-between shrink-0"):
                        ui.label("Live recipe YAML") \
                            .classes("text-sm font-semibold text-slate-100")
                        refs["capture_feed_count"] = ui.badge(
                            "0", color="slate") \
                            .mark("session-capture-feed-count")
                    with ui.row().classes(
                            "w-full items-center justify-between gap-2 "
                            "border-b border-slate-800 pb-2 shrink-0"):
                        refs["capture_graceful_syncing"] = False

                        async def _on_graceful_next(e) -> None:
                            if refs.get("capture_graceful_syncing"):
                                return
                            enabled = bool(e.value)
                            refs["capture_graceful_inflight"] = True
                            try:
                                ok = await do_action(
                                    "capture_graceful_next",
                                    "Next click marked optional"
                                    if enabled else None,
                                    enabled=enabled,
                                )
                            finally:
                                refs["capture_graceful_inflight"] = False
                            if ok:
                                await refresh_manual_status()

                        async def _on_graceful_last(_e=None) -> None:
                            ok = await do_action(
                                "capture_graceful_last",
                                "Toggled optional on last step",
                            )
                            if ok:
                                await refresh_manual_status()

                        refs["capture_graceful_next"] = ui.switch(
                            "Optional next click", value=False,
                            on_change=_on_graceful_next,
                        ).props("dense").classes("text-xs text-slate-300") \
                            .mark("session-capture-graceful-next")
                        refs["capture_graceful_next"].set_enabled(False)
                        refs["capture_graceful_last"] = ui.button(
                            "Mark last optional",
                            on_click=_on_graceful_last,
                        ).props("no-caps dense flat size=sm") \
                            .mark("session-capture-graceful-last")
                        refs["capture_graceful_last"].set_enabled(False)
                    refs["capture_feed_hint"] = ui.label(
                        "Capture is off. Click Start capture to watch the "
                        "recipe YAML develop live."
                    ).classes("text-xs text-slate-400") \
                        .mark("session-capture-feed-hint")
                    refs["capture_feed_box"] = ui.column().classes(
                        "w-full gap-1 max-h-[68vh] overflow-y-auto") \
                        .mark("session-capture-feed-list")
                    with refs["capture_feed_box"]:
                        refs["capture_yaml_box"] = ui.column().classes(
                            "w-full bg-slate-950 p-2 rounded border "
                            "border-slate-800"
                        )
                        refs["capture_yaml_box"].set_visibility(False)
                    refs["capture_yaml_sig"] = ""

            with box:
                with ui.column().classes("w-full gap-2") \
                        .mark("session-manual"):
                    with ui.tab_panels(tabs, value="noVNC") \
                            .classes("w-full") \
                            .mark("session-manual-tabs"):
                        with ui.tab_panel("noVNC") \
                                .mark("session-novnc-tab-panel"):
                            render_novnc(run, right_panel=render_capture_feed)
                        with ui.tab_panel("Copilot") \
                                .mark("session-copilot-panel") \
                                as copilot_panel:
                            # Filled by apply_manual_status when
                            # capture starts (render_copilot_view).
                            pass
                        refs["copilot_panel"] = copilot_panel

                def build_manual_details() -> None:
                    with ui.card().classes(f"w-full {pause_surface()}") \
                            .mark("session-pause"):
                        ui.label("Session").classes(
                            f"{pause_text()} text-h6") \
                            .mark("session-manual-title")
                        if run["pause_reason"]:
                            ui.label(f"Reason: {run['pause_reason']}") \
                                .mark("session-pause-reason")
                        if run["pause_prompt"]:
                            ui.label(f"Prompt: {run['pause_prompt']}") \
                                .mark("session-pause-prompt")
                        refs["deadline"] = ui.label("") \
                            .mark("session-pause-deadline")

                render_details_footer(
                    run, refs,
                    _details_summary_text(
                        run, deadline_text(run["pause_deadline_at"])),
                    build_manual_details)

            async def on_clipboard(_e, field: str) -> None:
                """One clipboard assist (the vault value lands on the
                daemon display's X11 CLIPBOARD, the operator pastes
                with Ctrl+V in noVNC)."""
                notes = {
                    "username": "Username copied — click the target field and press Ctrl+V",
                    "password": "Password copied — click the target field and press Ctrl+V",
                    "otp": "TOTP copied — click the target field and press Ctrl+V",
                }
                if await do_action("clipboard", notes[field],
                                   field=field):
                    await refresh_manual_status()

            async def on_capture_start(_e) -> None:
                refs["capture_btn"].disable()
                if await do_action("capture_start", "Capture started"):
                    await refresh_manual_status()
                else:
                    refs["capture_btn"].enable()
                    refs["capture_btn"].set_text("Start capture")

            async def on_review(_e) -> None:
                refs["review_btn"].disable()
                if await do_action(
                        "review_proposal", "Entering proposal review…"):
                    refresh()
                else:
                    refs["review_btn"].enable()

            async def on_finish(_e) -> None:
                if await do_action(
                        "resume", "Session finished; the run ends"):
                    refresh()

            refs["clipboard_username"].on(
                "click", lambda _e: on_clipboard(_e, "username"))
            refs["clipboard_password"].on(
                "click", lambda _e: on_clipboard(_e, "password"))
            refs["clipboard_otp"].on(
                "click", lambda _e: on_clipboard(_e, "otp"))
            refs["capture_btn"].on("click", on_capture_start)
            refs["review_btn"].on("click", on_review)
            refs["finish_btn"].on("click", on_finish)
            refs["cancel_btn"].on("click", open_cancel_dialog)
            refs["manual_timer"] = ui.timer(
                REFRESH_INTERVAL, refresh_manual_status)

        def render_proposal_review(box, run, refs) -> None:
            """The opt-in proposal review hold (``pause_reason ==
            'proposal_review'``): noVNC embed + live-testable candidate rows
            from ``pause_context['candidates']`` + read-only trace elements."""
            try:
                ctx = json.loads(run["pause_context"] or "{}")
            except (TypeError, ValueError):
                ctx = {}
            if not isinstance(ctx, dict):
                ctx = {}
            candidates = ctx.get("candidates") or []
            trace_elements = ctx.get("elements") or []
            selected: dict[int, str] = {}

            grouped: dict[int, list[dict]] = {}
            for cand in candidates:
                if not isinstance(cand, dict):
                    continue
                step_num = cand.get("step")
                grouped.setdefault(step_num, []).append(cand)
            for step_num, rows in grouped.items():
                if rows:
                    selected[step_num] = str(rows[0].get("rung") or "")

            def record_selection(outcome_label: str) -> None:
                append_review_evidence(run_id, {
                    "type": "selection",
                    "outcome": outcome_label,
                    "selected": dict(selected),
                    "ts": time.time(),
                })

            async def on_review_finish(_e) -> None:
                record_selection("finish")
                if await do_action(
                        "resume", "Proposal review finished; the run ends"):
                    refresh()

            def on_review_cancel(_e) -> None:
                record_selection("cancel")
                open_cancel_dialog()

            bar_row2_box.clear()
            with bar_row2_box:
                proposal_link = proposal_url(run, task)
                if proposal_link:
                    ui.link("Open proposal in editor", proposal_link) \
                        .props("no-caps") \
                        .classes("text-sm text-sky-400 hover:text-sky-300") \
                        .mark("session-review-proposal-link")
                ui.space()
                with ui.row().classes("items-center gap-1.5") \
                        .mark("session-review-controls"):
                    refs["finish_btn"] = ui.button(
                        "Finish run", icon="check") \
                        .props("no-caps dense color=primary") \
                        .mark("session-review-finish")
                    refs["cancel_btn"] = ui.button(
                        "Cancel run", icon="cancel") \
                        .props("no-caps dense color=negative") \
                        .mark("session-review-cancel")
            refs["finish_btn"].on("click", on_review_finish)
            refs["cancel_btn"].on("click", on_review_cancel)

            with box:
                with ui.column().classes("w-full gap-3") \
                        .mark("session-proposal-review"):
                    render_novnc(run)
                    with ui.card().classes("w-full bg-slate-900 border border-slate-800") \
                            .mark("session-review-candidates"):
                        ui.label("Trained locator candidates").classes(
                            "text-h6 text-slate-100")
                        ui.label(
                            "Each step lists locator candidates from strongest "
                            "to fallback. Click Test to verify a candidate "
                            "against the live page; your selected candidate "
                            "is used in the saved recipe."
                        ).classes("text-sm text-slate-400") \
                            .mark("session-review-help")
                        if not grouped:
                            ui.label(
                                "Training failed — no candidates available. "
                                "You can finish or cancel the run."
                            ).classes("text-sm text-amber-400") \
                                .mark("session-review-empty")
                        else:
                            for step_num, rows in grouped.items():
                                el_meta = rows[0].get("el") or {}
                                el_parts = [
                                    f"{k}={el_meta[k]}"
                                    for k in ("tag", "role", "name", "label", "text")
                                    if el_meta.get(k)
                                ]
                                with ui.column().classes(
                                        "w-full gap-1.5 py-2 border-t border-slate-800") \
                                        .mark(f"session-review-step-{step_num}"):
                                    ui.label(
                                        f"Step {step_num}"
                                        + (f" · {', '.join(el_parts)}" if el_parts else "")
                                    ).classes("text-sm font-semibold text-slate-200")
                                    radio_opts = {
                                        str(r.get("rung") or i): str(r.get("rung") or i)
                                        for i, r in enumerate(rows)
                                    }
                                    radio = ui.radio(
                                        radio_opts,
                                        value=selected.get(step_num),
                                        on_change=lambda e, s=step_num: selected.__setitem__(
                                            s, str(e.value)),
                                    ).props("inline dense") \
                                        .mark(f"session-review-radio-{step_num}")
                                    _ = radio
                                    for idx, cand in enumerate(rows):
                                        rung_tag = str(cand.get("rung") or "")
                                        chain_text = format_method_chain(
                                            cand.get("methods") or [])
                                        with ui.row().classes(
                                                "w-full items-center gap-2 flex-wrap") \
                                                .mark(f"session-review-row-{step_num}-{idx}"):
                                            ui.badge(rung_tag, color="indigo") \
                                                .mark(f"session-review-rung-{step_num}-{idx}")
                                            ui.label(chain_text) \
                                                .classes("text-xs font-mono text-slate-300 break-all") \
                                                .mark(f"session-review-chain-{step_num}-{idx}")
                                            result_lbl = ui.label("") \
                                                .classes("text-xs font-mono text-slate-400") \
                                                .mark(f"session-review-result-{step_num}-{idx}")

                                            async def on_test(
                                                _e,
                                                c=cand,
                                                s=step_num,
                                                r=rung_tag,
                                                lbl=result_lbl,
                                            ) -> None:
                                                run_row = db.get_run(run_id)
                                                if run_row is None or not run_row["control_sock"]:
                                                    lbl.set_text("probe failed")
                                                    return
                                                try:
                                                    res = await asyncio.to_thread(
                                                        send_action,
                                                        run_row["control_sock"],
                                                        "locator_test",
                                                        locator=prepare_probe_candidate({"methods": c.get("methods") or []}),
                                                    )
                                                except (ControlError, ValueError):
                                                    lbl.set_text("probe failed")
                                                    append_review_evidence(run_id, {
                                                        "type": "test",
                                                        "step": s,
                                                        "rung": r,
                                                        "matches": None,
                                                        "visible": None,
                                                        "ts": time.time(),
                                                    })
                                                    return
                                                m = res.get("matches")
                                                v = res.get("visible")
                                                if m is None:
                                                    lbl.set_text("probe failed")
                                                else:
                                                    lbl.set_text(f"matches={m}, visible={v}")
                                                append_review_evidence(run_id, {
                                                    "type": "test",
                                                    "step": s,
                                                    "rung": r,
                                                    "matches": m,
                                                    "visible": v,
                                                    "ts": time.time(),
                                                })

                                            ui.button("Test", icon="play_arrow",
                                                      on_click=on_test) \
                                                .props("no-caps dense outline") \
                                                .mark(f"session-review-test-{step_num}-{idx}")

                    proposal_path = (
                        config.RUN_DIR / str(run["id"]) / MANUAL_PROPOSAL_FILENAME
                    )
                    if proposal_path.is_file():
                        try:
                            proposal_text = proposal_path.read_text(
                                encoding="utf-8")
                        except OSError:
                            proposal_text = ""
                        with ui.card().classes(
                                "w-full bg-slate-900 border border-slate-800") \
                                .mark("session-review-proposal-preview"):
                            ui.label("Generated recipe proposal").classes(
                                "text-h6 text-slate-100")
                            ui.label(
                                "Next step: click Finish run to end the "
                                "session and open this proposal in the recipe "
                                "editor, where you can review and save it."
                            ).classes("text-sm text-emerald-400") \
                                .mark("session-review-next-step")
                            if proposal_text:
                                ui.label(proposal_text).classes(
                                    "w-full text-xs font-mono text-slate-300 "
                                    "whitespace-pre-wrap overflow-x-auto "
                                    "max-h-96 overflow-y-auto bg-slate-950 "
                                    "p-3 rounded border border-slate-800"
                                ).mark("session-review-proposal-yaml")

                    if trace_elements:
                        with ui.expansion("Page at capture time").classes(
                                "w-full bg-slate-900 border border-slate-800") \
                                .mark("session-review-elements"):
                            for el in trace_elements:
                                if not isinstance(el, dict):
                                    continue
                                ui.label(
                                    f"{el.get('n')} · {el.get('role') or ''} · {el.get('name') or ''}"
                                ).classes("text-xs font-mono text-slate-400")

                def build_review_details() -> None:
                    with ui.card().classes(f"w-full {pause_surface()}") \
                            .mark("session-pause"):
                        ui.label("Proposal review").classes(
                            f"{pause_text()} text-h6")
                        if run["pause_reason"]:
                            ui.label(f"Reason: {run['pause_reason']}") \
                                .mark("session-pause-reason")
                        if run["pause_prompt"]:
                            ui.label(f"Prompt: {run['pause_prompt']}") \
                                .mark("session-pause-prompt")
                        refs["deadline"] = ui.label("") \
                            .mark("session-pause-deadline")

                render_details_footer(
                    run, refs,
                    _details_summary_text(
                        run, deadline_text(run["pause_deadline_at"])),
                    build_review_details)

        def render_running(box, run, refs) -> None:
            """The running view: direct noVNC + side-by-side Recipe
            Reference (Steps with inline vertical screenshots | YAML
            default with active step highlighted), plus Pause and Stop
            controls in Row 2."""
            with bar_row2_box:
                ui.label("Running").classes(
                    "text-sm font-medium text-sky-400") \
                    .mark("session-running")
                if orchestrator is not None and task is not None:
                    tid = task["id"]

                    def _on_pause(_e=None) -> None:
                        if orchestrator.pause_run(tid):
                            ui.notify(
                                "Pause requested (at next step boundary)",
                                type="info")
                        else:
                            ui.notify("Could not pause run", type="warning")
                        refresh()

                    async def _on_stop(_e=None) -> None:
                        if await orchestrator.stop_run(tid):
                            ui.notify("Stop requested", type="info")
                        else:
                            ui.notify("No live runner to stop", type="warning")
                        refresh()

                    ui.button("Pause", icon=ACTION_ICONS["pause"],
                              on_click=_on_pause) \
                        .props("no-caps dense outline") \
                        .mark("session-running-pause")
                    ui.button("Stop", icon=ACTION_ICONS["stop"],
                              on_click=_on_stop) \
                        .props("no-caps dense color=negative") \
                        .mark("session-running-stop")
            with box:
                render_novnc(run, refs)

                def build_running_details() -> None:
                    ui.label(f"Started: {run['started_at'] or '—'}").classes(
                        "text-xs text-slate-400 font-mono")
                    if run["notes"]:
                        ui.label(f"Notes: {run['notes']}").classes(
                            "text-xs text-slate-400")

                render_details_footer(
                    run, refs, _details_summary_text(run),
                    build_running_details)

        def render_ended(box, run, refs) -> None:
            """The ended view (M3 decision 3, S1.3): Row 2 result line +
            Review/Repair CTAs, and when ``pause_context`` is set, the
            last pause context read-only (reason, prompt, screenshot,
            elements). No noVNC - the display stack is reaped with the
            run."""
            repair_url = repair_recipe_url(
                run, db.get_task(run["task_id"]))
            proposal_link = proposal_url(
                run, db.get_task(run["task_id"]))
            with bar_row2_box:
                with ui.row().classes(
                        "w-full items-center flex-wrap gap-3") \
                        .mark("session-result"):
                    ui.label(f"Finished: {run['result']}") \
                        .classes("text-sm font-semibold text-slate-100") \
                        .mark("session-ended")
                    with ui.row().classes(
                            "items-center gap-3 text-xs text-slate-400 "
                            "font-mono").mark("session-result-times"):
                        ui.label(f"Started: {run['started_at'] or '—'}") \
                            .mark("session-result-started")
                        ui.label(f"Ended: {run['ended_at'] or '—'}") \
                            .mark("session-result-ended")
                    ui.space()
                    if proposal_link:
                        with ui.link("Review generated recipe",
                                     proposal_link) \
                                .props("no-caps").classes(
                                    "inline-flex items-center gap-1 text-sm "
                                    "font-medium text-emerald-400 "
                                    "hover:text-emerald-300") \
                                .mark("session-proposal"):
                            ui.icon("arrow_forward").classes("text-base")
                    if repair_url:
                        with ui.link("Repair recipe", repair_url) \
                                .props("no-caps").classes(
                                    "inline-flex items-center gap-1 text-sm "
                                    "font-medium bg-sky-600 hover:bg-sky-500 "
                                    "text-white px-3 py-1 rounded no-underline") \
                                .mark("session-repair"):
                            ui.icon("arrow_forward").classes("text-base")
            with box:
                if proposal_link is None:
                    reason = no_proposal_reason(run)
                    if reason:
                        with ui.card().classes(
                                "w-full border border-amber-800/60 bg-slate-900") \
                                .mark("session-no-proposal"):
                            ui.label("No recipe proposal generated") \
                                .classes("text-h6 text-amber-300") \
                                .mark("session-no-proposal-title")
                            ui.label(reason) \
                                .classes("text-sm text-slate-300") \
                                .mark("session-no-proposal-reason")
                summary = pause_context_summary(run)
                if summary is not None:
                    with ui.card().classes(
                            "w-full border border-slate-800 bg-slate-900") \
                            .mark("session-last-pause"):
                        ui.label("Last pause (read-only)").classes("text-h6") \
                            .mark("session-last-pause-title")
                        with ui.row().classes(
                                "w-full flex-col lg:flex-row items-start "
                                "gap-4"):
                            if summary["shot_url"]:
                                ui.image(summary["shot_url"]) \
                                    .classes("max-h-[24rem] flex-1 min-w-0") \
                                    .mark("session-last-pause-shot")
                            with ui.column().classes(
                                    "w-full lg:w-80 shrink-0 gap-1"):
                                if summary["reason"]:
                                    ui.label(f"Reason: {summary['reason']}") \
                                        .mark("session-last-pause-reason")
                                if summary["prompt"]:
                                    ui.label(f"Prompt: {summary['prompt']}") \
                                        .mark("session-last-pause-prompt")
                                if summary["elements"]:
                                    seen: set[str] = set()
                                    deduped: list[str] = []
                                    for line in summary["elements"]:
                                        parts = line.split(" · ", 1)
                                        key = parts[1].lower() if len(parts) > 1 else line.lower()
                                        if key not in seen:
                                            seen.add(key)
                                            deduped.append(line)
                                    ui.label(
                                        f"Elements at pause time ({len(deduped)} unique):"
                                    ).classes("text-slate-400 mt-2") \
                                        .mark("session-last-pause-elements-label")
                                    for line in deduped[:20]:
                                        ui.label(line).classes(
                                            "text-sm text-slate-400") \
                                            .mark("session-last-pause-element")
                if run["notes"]:
                    with ui.expansion(
                        "Technical log", icon="terminal", value=False
                    ).classes(
                        "w-full border border-slate-800 rounded-lg bg-slate-900/60"
                    ).mark("session-technical-log"):
                        ui.label(f"Notes: {run['notes']}") \
                            .classes("text-xs font-mono text-slate-400 whitespace-pre-wrap") \
                            .mark("session-notes")

        # ---- Sticky two-row top bar (v1 Option A) ------------------------
        with ui.column().classes(
                "sticky top-[52px] z-20 w-full bg-slate-950/95 backdrop-blur "
                "border border-slate-800 rounded-lg px-3 py-2 gap-2") \
                .mark("session-bar"):
            with ui.row().classes("w-full items-center gap-3 flex-nowrap"):
                if task is not None:
                    with ui.link("←", f"/tasks/{task['id']}") \
                            .classes("text-slate-300 hover:text-emerald-400 "
                                     "no-underline font-bold text-base px-1") \
                            .mark("session-task-link session-bar-back"):
                        ui.tooltip(
                            f"Task {task['id']}: {task['service']} / "
                            f"{task['user'] or '—'}")
                ui.label(title_text).classes(
                    "text-base font-semibold text-slate-100") \
                    .mark("session-title")
                state_badge = ui.badge(
                    state, color=STATE_COLORS.get(state, "grey")) \
                    .mark("session-state session-bar-status")
                bar_deadline = ui.label("").classes(
                    "text-xs font-mono text-amber-300") \
                    .mark("session-bar-deadline")
                bar_deadline.set_visibility(False)
                ui.space()
                bar_tabs_box = ui.row().classes("items-center") \
                    .mark("session-bar-tabs")
                with ui.button(icon="more_horiz") \
                        .props("flat dense round") \
                        .classes("text-slate-300").mark("session-bar-menu"):
                    with ui.menu():
                        if task is not None:
                            ui.menu_item(
                                "Task detail",
                                on_click=lambda: ui.navigate.to(
                                    f"/tasks/{task['id']}"),
                            ).mark("session-bar-menu-task")
                        menu_cancel = ui.menu_item(
                            "Cancel run",
                            on_click=open_cancel_dialog,
                        ).mark("session-bar-menu-cancel")
                menu_cancel.set_visibility(state == "waiting")
            bar_row2_box = ui.row().classes(
                "w-full items-center flex-wrap gap-2 pt-2 "
                "border-t border-slate-800/80").mark("session-bar-actions")

        # ---- State machine (M3 decision 3, the ~2 s poll) ---------------
        content_box = ui.column().classes("w-full gap-3") \
            .mark("session-content")
        state_sig = {"sig": (state, run["pause_reason"])}

        def render_waiting_dispatch(box, run, refs) -> None:
            """The waiting view's dispatcher (manual task mode 3f): a
            ``manual`` session gets the noVNC-first session view,
            ``proposal_review`` gets the live candidate review view, every
            other pause reason (``step_failed``, ``wait_user``,
            ``download_failed``) the Copilot-first pause view."""
            if run["pause_reason"] == "manual":
                render_manual_waiting(box, run, refs)
            elif run["pause_reason"] == "proposal_review":
                render_proposal_review(box, run, refs)
            else:
                render_waiting(box, run, refs)

        renderers = {
            "waiting": render_waiting_dispatch,
            "running": render_running,
            "ended": render_ended,
        }
        _render_state(content_box, run, state, refs, renderers)
        if state == "waiting":
            dl = deadline_text(run["pause_deadline_at"])
            bar_deadline.set_text(dl)
            bar_deadline.set_visibility(bool(dl))
            if refs.get("deadline") is not None:
                refs["deadline"].set_text(dl)
            if refs.get("details_summary") is not None:
                refs["details_summary"].set_text(
                    _details_summary_text(run, dl))
            if run["pause_reason"] == "manual":
                # The manual session has no trace-capture page yet (the
                # egress barrier is attached, but Copilot is off):
                # the first status poll fills the assist line and
                # enables the Copilot view when capture is already on.
                await refresh_manual_status()
            elif run["pause_reason"] == "proposal_review":
                pass
            else:
                # The initial Copilot fetch (M3 decision 4): the
                # operator gets the live screenshot and the element list
                # immediately (without it the first ~5 s tick would
                # leave the page empty); it degrades to a notify when
                # the socket is gone.
                await refresh_copilot()

        ui.timer(REFRESH_INTERVAL, refresh)
        refresh()
