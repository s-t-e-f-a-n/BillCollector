# -*- coding: utf-8 -*-
"""Value-safe headed recorder for BillCollector protected-login recipes.

The ``-g`` path of the codegen helper (``BillCollectorCreateRecipe_pw.py``)
was the raw ``playwright codegen`` subprocess, which writes every fill value
(typed or pasted) to the output file on disk. This module replaces it with a
headed recorder in the daemon's value-safe capture style:

- a headed Playwright browser opens the login URL in a fresh (clean-cookie)
  context, using the same launch shape as the production run (channel,
  locale, timezone, and the anti-automation args);
- the daemon's ``_CAPTURE_INSTALLER_JS`` records click/change element
  metadata, main-frame navigations, and ``page.on("download")`` for the
  download trigger - never a field value;
- credentials are never read or written: the vault value is offered to the
  display clipboard (xclip, read-back verified) and the user pastes it,
  exactly like the manual session's clipboard assist;
- the recorded events (metadata only) are assembled by the shared deterministic
  trainer (``trainer.assemble_events``) into a validated recipe YAML, gated
  by ``recipes.validate_recipe`` before it is written.

The user's only manual input is the post-login success marker (an element
visible only in the authenticated state), prompted in the terminal. A
metadata-only trace sidecar is written to the gitignored ``.code`` area for
forensics. This module is a dev tool: it requires the BillCollector app
package (the daemon) to be importable and a display for the headed browser.
"""

import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time

from BillCollectorHelpers import (
    APP_DIR,
    RECIPES_PLAYWRIGHT_CODE_DIR,
    RECIPES_PLAYWRIGHT_DIR,
    RECIPES_PLAYWRIGHT_PREFIX,
)

logger = logging.getLogger(__name__)

# The recorder reuses the daemon's deterministic assembly core, the value-safe
# capture protocol, the success-marker contract, and the recipe gate. The
# daemon package lives in the app directory (APP_DIR); make it importable.
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

try:
    from playwright.sync_api import sync_playwright

    from billcollector import config
    from billcollector.capture import (
        _CAPTURE_CONSOLE_PREFIX,
        _CAPTURE_INSTALLER_JS,
    )
    from billcollector.login import validate_success
    from billcollector.redaction import sanitize_url
    from billcollector.trainer import (
        assemble_events,
        trace_has_login_section,
    )

    _RECORD_READY = True
except Exception:  # the daemon package (or Playwright) is not importable here
    _RECORD_READY = False

# The value-safe x11 clipboard setter and the manual-session vault resolvers
# live in the daemon's runner module. They are imported lazily (not at module
# load) so the helper stays importable - and the legacy -t path stays usable -
# even in an environment where the runner module cannot be imported: the
# recorder then runs without the clipboard assist (manual-copy fallback).
_CLIPBOARD = None
_CLIPBOARD_TRIED = False


def _clipboard():
    """The value-safe clipboard helpers from the daemon runner, or None.

    Returns ``(vault_preflight, manual_clipboard_value, x11_clipboard,
    Database)`` on success, or None when the runner module (or the DB class)
    is not importable. Imported once and cached; the values are the runner's
    module-namespace callables, so the runner's tests patch them as usual."""
    global _CLIPBOARD, _CLIPBOARD_TRIED
    if _CLIPBOARD_TRIED:
        return _CLIPBOARD
    _CLIPBOARD_TRIED = True
    try:
        from billcollector.db import Database
        from billcollector.runner import (
            _manual_clipboard_value,
            _vault_preflight,
            _x11_clipboard,
        )
        _CLIPBOARD = (_vault_preflight, _manual_clipboard_value,
                      _x11_clipboard, Database)
    except Exception:
        _CLIPBOARD = None
    return _CLIPBOARD


def _service_key(service):
    """The recipe service key, normalized like the recipe file names."""
    if not isinstance(service, str):
        return ""
    return service.strip().lower().replace(" ", "_")


def parse_success_marker(raw):
    """Parse the user's success-marker input into a login marker.

    ``raw`` is the terminal input. An empty value skips the protected login
    (returns ``(None, None)``). A ``role:<role>:<name>`` value yields a
    role + name marker; anything else is a CSS selector. The parsed marker is
    validated with ``login.validate_success`` before it is returned. Returns
    ``(login, error)``: ``login`` is the marker dict (``{"success": {...}}``)
    or None (skip), and ``error`` is a string when the input is non-empty but
    invalid.
    """
    raw = (raw or "").strip()
    if not raw:
        return None, None
    if raw.lower().startswith("role:"):
        parts = raw.split(":", 2)
        if len(parts) != 3 or not parts[1].strip() or not parts[2].strip():
            return None, "the role marker needs the form role:<role>:<name>"
        success = {"role": parts[1].strip(), "name": parts[2].strip()}
    else:
        success = {"selector": raw}
    try:
        validate_success(success)
    except ValueError as error:
        return None, str(error)
    return {"success": success}, None


def _resolve_credentials(service, prompt):
    """The vault credentials for the clipboard assist (best-effort).

    Looks up the service's task row(s) in the dev DB, picks one (prompting
    when there are several users), and runs the production vault preflight.
    Returns ``(db, credentials)``; on any failure (no task, no vault, a
    locked vault, an import failure) returns ``(None, None)`` so the recorder
    proceeds with the manual-copy fallback. No credential value is ever part
    of a log or prompt message."""
    helpers = _clipboard()
    if helpers is None:
        logger.info(
            "vault clipboard assist unavailable (the daemon runner module is "
            "not importable here); copy credentials manually from your vault UI")
        return None, None
    vault_preflight, _clip_value, _x11, Database = helpers
    try:
        db = Database()
        tasks = [t for t in db.list_tasks()
                 if _service_key(t["service"]) == _service_key(service)]
    except Exception as error:
        logger.warning(
            "vault clipboard assist unavailable (%s); copy credentials "
            "manually", type(error).__name__)
        return None, None
    if not tasks:
        logger.info(
            "no task for service %r in the dev DB; the clipboard assist is "
            "off - copy credentials manually from your vault UI", service)
        return None, None
    if len(tasks) > 1:
        print(f"Multiple tasks for {service!r}:")
        for index, task in enumerate(tasks, start=1):
            print(f"  {index}) user {task['user']!r}")
        while True:
            choice = prompt("choose a task (number)> ").strip()
            if choice.isdigit() and 1 <= int(choice) <= len(tasks):
                break
            print("enter one of the numbers above")
        task = tasks[int(choice) - 1]
    else:
        task = tasks[0]
    try:
        credentials = vault_preflight(task, db)
    except Exception as error:
        logger.warning(
            "vault preflight failed (%s); the clipboard assist is off - copy "
            "credentials manually", type(error).__name__)
        return None, None
    logger.info("vault clipboard assist ready for %s", service)
    return db, credentials


def _copy_field(helpers, db, credentials, field):
    """Copy one credential field to the display clipboard (Ctrl+V to paste)."""
    if helpers is None or db is None or credentials is None:
        print("clipboard assist unavailable - copy it from your vault UI, "
              "then paste (Ctrl+V)")
        return
    _vault_preflight, clip_value, x11_clip, _Database = helpers
    try:
        value = clip_value(db, credentials, field)
        x11_clip(value)
    except Exception as error:
        print(f"could not put the {field} on the clipboard "
              f"({type(error).__name__}); copy it manually and paste (Ctrl+V)")
        return
    print(f"copied the {field} to the clipboard (Ctrl+V to paste)")


def _clear_clipboard(helpers):
    """Wipe the display clipboard the way the manual session does it."""
    if helpers is None:
        return
    _vault_preflight, _clip_value, x11_clip, _Database = helpers
    try:
        x11_clip(" ")
    except Exception:
        pass


def _capture_record(events, lock, record):
    with lock:
        events.append(record)


def _on_download(events, lock, download):
    """Record one download event (metadata only, no values).

    Shared by the first page and any new tab: the portal may open the document
    in a new tab, in which case the ``download`` event fires on that page, not
    the one the recorder attached to. Runs on the loop's greenlet, so it reads
    attributes only (no sync Playwright calls)."""
    try:
        url = str(download.url)
        name = str(download.suggested_filename)
    except Exception:
        return
    _capture_record(
        events, lock,
        {"type": "download", "url": url, "suggested_filename": name,
         "ts": time.time()})


def _attach_download_only(page, events, lock):
    """Attach only the download handler to a new tab.

    The context init script already installs the capture listener in every new
    page, so the only thing a new tab can contribute to the flow is the
    download (its clicks/changes/navigations are not part of the main flow and
    would only add noise)."""
    page.on("download", lambda download: _on_download(events, lock, download))


def _attach_page(page, events, lock, nav_state):
    """Subscribe one page to the value-safe trace (main thread).

    click/change arrive over the prefixed console channel; main-frame
    navigations via ``framenavigated`` (ignored until the initial load is
    recorded, and deduplicated); downloads via ``page.on("download")``. The
    handlers make no sync Playwright calls (they run on the loop's greenlet) -
    they read attributes only."""
    def on_console(msg):
        try:
            if msg.type != "debug":
                return
            text = msg.text
        except Exception:
            return
        if not text.startswith(_CAPTURE_CONSOLE_PREFIX):
            return
        try:
            event = json.loads(text[len(_CAPTURE_CONSOLE_PREFIX):])
        except ValueError:
            return
        if not isinstance(event, dict) or not isinstance(event.get("el"), dict):
            return
        _capture_record(events, lock, event)

    def on_navigation(frame):
        if frame is not page.main_frame:
            return  # main frame only
        if not nav_state["ready"]:
            return  # ignore navigations during the initial load
        url = sanitize_url(frame.url or "")
        if not url:
            return
        if nav_state["last"] == url:
            return  # same destination (a redirect settled)
        nav_state["last"] = url
        _capture_record(
            events, lock,
            {"type": "navigation", "url": url, "title": None,
             "ts": time.time()})

    page.on("console", on_console)
    page.on("framenavigated", on_navigation)
    page.on("download", lambda download: _on_download(events, lock, download))
    # Install the capture listener in every already-open frame (future loads
    # are covered by the context init script); idempotent per document.
    try:
        frames = list(page.frames)
    except Exception:
        frames = []
    for frame in frames:
        try:
            frame.evaluate(_CAPTURE_INSTALLER_JS)
        except Exception:
            continue


def _write_sidecar(key, url, events, started_at):
    """The metadata-only trace sidecar (no values) for forensics, in the
    gitignored ``.code`` area. Returns the written path, or None on failure."""
    payload = {
        "source": "recorder",
        "service": key,
        "url": sanitize_url(url),
        "captured": True,
        "started_at": started_at,
        "ended_at": time.time(),
        "events": events,
    }
    path = os.path.join(RECIPES_PLAYWRIGHT_CODE_DIR,
                        f"{key}_capture_trace.json")
    try:
        os.makedirs(RECIPES_PLAYWRIGHT_CODE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        return path
    except OSError as error:
        logger.warning("could not write the capture sidecar: %s", error)
        return None


def _prompt_success_marker(prompt):
    """The post-login success marker, prompted in the terminal.

    Returns the login marker dict (``{"success": {...}}``) or None (the user
    skipped it - the recipe keeps the manual wait_user login). A KeyboardInterrupt
    or EOF skips it (the recording still assembles without the protected
    login)."""
    print("\nA credential login was recorded. To make this a protected "
          "(C7) recipe, give a post-login success marker: an element that is "
          "visible ONLY when logged in (e.g. the account menu / profile "
          "link). It must be absent on the logged-out login page.")
    print("  a CSS selector (recommended), e.g.  #account-menu")
    print("  or role + name, e.g.                role:link:Mein Account")
    print("  or press Enter to skip (the recipe uses a manual wait_user login)")
    while True:
        try:
            raw = prompt("success marker> ")
        except (EOFError, KeyboardInterrupt):
            return None
        login, error = parse_success_marker(raw)
        if error is None:
            return login
        print(f"invalid marker: {error} - try again")


def record_recipe(url, service):
    """The value-safe headed recording + assembly for one service.

    Opens ``url`` in a headed browser, records the full flow (challenge,
    login, post-login navigation, download) as metadata-only events, offers
    the vault credentials via the display clipboard, prompts for the
    post-login success marker, and assembles a validated recipe YAML
    (``recipe-pw__<service>.yaml``) through the shared trainer and the
    ``validate_recipe`` gate. Returns True when a recipe was written.
    """
    if not _RECORD_READY:
        logger.error(
            "the value-safe recorder needs the BillCollector app package and "
            "Playwright, which are not importable here; -g is unavailable in "
            "this environment")
        return False
    key = _service_key(service)
    if not key:
        logger.error("no service name for the recorder")
        return False

    print(f"=== BillCollector value-safe recorder: {key} ===")
    print(f"opening {url}")
    print("This recorder never reads or writes field values. Record the full "
          "flow: pass any challenge, log in, navigate to the document, and "
          "trigger the download.")

    # Mirror the daemon CLI startup (cli.load_env): this is a standalone
    # process, so without it an env-only vault deployment (BW_API_URL in
    # apps/.env, no vault_api_url Settings row) has no vault API URL here
    # and the clipboard assist silently degrades to the manual copy.
    config.load_env()

    helpers = _clipboard()
    db, credentials = _resolve_credentials(key, input)

    events = []
    lock = threading.Lock()
    nav_state = {"ready": False, "last": None}
    closed = threading.Event()
    started_at = time.time()
    profile_dir = tempfile.mkdtemp(prefix="bc-record-")
    pw = None
    try:
        pw = sync_playwright().start()
        context = pw.chromium.launch_persistent_context(
            user_data_dir=profile_dir,
            headless=False,
            chromium_sandbox=True,
            channel=_browser_channel(),
            locale="de-DE",
            timezone_id="Europe/Berlin",
            args=_browser_args(),
        )
        context.add_init_script(_CAPTURE_INSTALLER_JS)
        context.on("close", lambda *_args: closed.set())
        # The document may open in a new tab; attach the download handler to
        # every page that appears (the capture listener is already installed
        # in each new page by the context init script).
        context.on("page",
                   lambda new_page: _attach_download_only(new_page, events, lock))
        page = context.pages[0] if context.pages else context.new_page()
        _attach_page(page, events, lock, nav_state)
        page.goto(url, wait_until="domcontentloaded")
        first_url = sanitize_url(page.url or "")
        with lock:
            events.append({"type": "navigation", "url": first_url,
                           "title": None, "ts": time.time()})
        nav_state["ready"] = True
        nav_state["last"] = first_url

        print("\nDrive the browser. At the prompt below (or by closing the "
              "browser window and pressing Enter here):")
        print("  u  copy the username to the clipboard")
        print("  p  copy the password to the clipboard")
        print("  o  copy the TOTP/OTP code to the clipboard")
        print("  c  clear the clipboard")
        print("  q  finish the recording")
        while True:
            if closed.is_set():
                break
            cmd = input("record> ").strip().lower()
            if cmd in ("q", "done", "finish"):
                try:
                    context.close()
                except Exception:
                    pass
                break
            elif cmd == "u":
                _copy_field(helpers, db, credentials, "username")
            elif cmd == "p":
                _copy_field(helpers, db, credentials, "password")
            elif cmd == "o":
                _copy_field(helpers, db, credentials, "otp")
            elif cmd == "c":
                _clear_clipboard(helpers)
                print("clipboard cleared")
            elif cmd == "":
                pass
            else:
                print("commands: u/p/o copy, c clear, q finish "
                      "(or close the browser window)")
    except KeyboardInterrupt:
        logger.info("interrupted - ending the recording with what was captured")
    except Exception as error:
        logger.error("the recording failed to start: %s", type(error).__name__)
        return False
    finally:
        # The credential session is over: wipe the display clipboard the way
        # the manual session does it, and tear down Playwright + the temp
        # profile. Runs on every exit path (including the failed-start
        # early return); both steps are idempotent.
        _clear_clipboard(helpers)
        _cleanup(profile_dir, pw)

    with lock:
        events = list(events)
    if not events:
        logger.error("no events were recorded")
        return False
    sidecar = _write_sidecar(key, url, events, started_at)

    if not any(isinstance(e, dict) and e.get("type") == "download"
               for e in events):
        logger.error(
            "the recording captured no download - a BillCollector recipe "
            "needs the download trigger. Re-run the recorder and trigger the "
            "document download.")
        if sidecar:
            logger.info("the metadata sidecar is saved at %s", sidecar)
        return False

    trace = {"service": key, "url": url, "events": events}
    if trace_has_login_section(trace, service):
        login = _prompt_success_marker(input)
    else:
        login = None
        print("no credential login was detected; the recipe will use a "
              "manual wait_user login")

    ok, error, text = assemble_events(
        events, service, start_url=url, login=login,
        description_base="Generated by the value-safe recorder")
    if not ok:
        logger.error("assembly failed: %s", error)
        if sidecar:
            logger.info("the metadata sidecar is saved at %s", sidecar)
        return False

    output_file = os.path.join(
        RECIPES_PLAYWRIGHT_DIR, f"{RECIPES_PLAYWRIGHT_PREFIX}{key}.yaml")
    try:
        os.makedirs(RECIPES_PLAYWRIGHT_DIR, exist_ok=True)
        with open(output_file, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as error:
        logger.error("could not write the recipe: %s", error)
        return False
    logger.info("recipe written to %s (validated)", output_file)
    logger.info("Review the YAML, then save it through the daemon's recipe "
                "gate to activate it.")
    return True


def _browser_channel():
    """The Playwright browser channel (BC_BROWSER_CHANNEL) or None."""
    try:
        from billcollector.config import browser_channel
        return browser_channel()
    except Exception:
        return None


def _browser_args():
    """The production launch args (locale, anti-automation, host workarounds)."""
    args = ["--lang=de-DE", "--disable-blink-features=AutomationControlled"]
    try:
        from billcollector.config import chromium_args
        args.extend(chromium_args())
    except Exception:
        pass
    return args


def _cleanup(profile_dir, pw):
    """Best-effort teardown: stop Playwright and remove the temp profile."""
    if pw is not None:
        try:
            pw.stop()
        except Exception:
            pass
    shutil.rmtree(profile_dir, ignore_errors=True)
