# -*- coding: utf-8 -*-
"""UI tests for the session page (M3 chunks S1.1-S1.4).

The session page (``/runs/<run_id>``, the ntfy deep-link target, M3
decision 2) is a state machine (M3 decision 3) polled at ~2 s:
``waiting`` (the pause banner + the Copilot / noVNC tabs), ``running``
(the step strip + noVNC), ``ended`` (the result + the last pause
context), and the 404 label for an unknown run id.

S1.4 adds the unit tests for the page's pure functions (``png_dims``,
``overlay_pct``, ``pause_context_summary``; the state mapping is the
S1.1 ``run_state`` test) and the Copilot / running / ended view tests.
The waiting view is driven against a **stubbed** control-socket client:
the session module's ``control_client`` factory is monkeypatched (the
D3.2 shared-module pattern - the test and the runpy'd main file share
the same ``billcollector.ui.session`` module), so no real socket is
needed. Asserted: the numbered overlay badges at their rect-center
percentages, the ``n · role · name`` element select, the badge-tap
selection, the per-action protocol arguments (``click n``, ``fill n +
text``, ``press key``, ``drag n + dx + dy``), the ``resume`` and
``cancel`` dispatch (the cancel requires the confirmation), the
 ControlError degrade (a notify, never a crash), the empty-elements
 noVNC hint (decision 1), and the noVNC iframe's same-origin
 ``/vnc/<port>/`` src (decision 6, C6). The ``running`` view is tested against a
real runfiles tree (the PageStatus step strip), the ``ended`` view with
a seeded ``pause_context``.

The ``waiting`` state needs a live control socket (the pause columns
survive a resume - see ``run_state``), so the waiting seeds bind a real
unix socket file at the Run row's ``control_sock`` path.

M3 chunk S2.4 (the committed S2.3 tests): the **Repair recipe** link
(``/recipes/<service>?run=<run_id>``) is offered for a ``step_failed``
pause - in the waiting view's pause banner and in the ended view (the
pause columns survive the resume) - and never for the other pause
reasons (``wait_user`` ...).

Manual task mode (5d): a waiting run whose ``pause_reason`` is
``manual`` renders the noVNC-first **session view** instead of the
Copilot-first pause view - the "Session" banner, the noVNC-active tabs,
the disabled Copilot tab + the enable hint, and the session assist card
(the live ``status`` line, the vault clipboard buttons enabled/disabled
per the ``credentials`` flag + the unavailable hint, **Start capture**,
**Finish session** = the protocol ``resume``, **Cancel** = the shared
confirmation dialog). The tests drive the ``status`` payload (the line +
the clipboard state), the ``capture_start`` dispatch (success disables the
button "Capturing" and a capture-on payload enables the Copilot tab +
renders the Copilot view; failure re-enables the button), the ``resume`` /
 ``cancel`` dispatch, and the ``status`` ControlError degrade (a notify,
never a crash). Plus the ``proposal_url`` unit cases (manual + the
proposal file -> the editor link; no file / non-manual / missing task ->
None). The ended view offers the **Review generated recipe** link (the
editor with the proposal preloaded) only for an ended ``manual`` run
whose run dir holds the proposal file - never for a non-manual pause
(even with the file present) and never without the file.
"""

import asyncio
import base64
import json
import os
import shutil
import socket
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config  # noqa: E402
from billcollector.control import ControlError  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.ui import auth, session  # noqa: E402
from billcollector.ui.session import run_state  # noqa: E402

GOOD_PASSWORD = "ui-test-pass-1"


# ---- run_state (the pure state mapping, M3 decision 3) -----------------

def test_run_state_maps_the_row_and_the_socket():
    """The state of a Run row: the result wins (ended), an open run is
    waiting only while its control socket is live (the pause columns
    survive a resume), and a missing row is unknown."""
    open_row = {"result": None, "pause_reason": None}
    assert run_state(None, False) == "unknown"
    assert run_state({**open_row, "result": "success"}, True) == "ended"
    # The stale case: a cancelled run keeps its pause columns (the
    # ended view shows the last pause context) - the result still wins.
    assert run_state({**open_row, "result": "cancelled",
                      "pause_reason": "step_failed"}, True) == "ended"
    assert run_state({**open_row, "pause_reason": "step_failed"},
                     True) == "waiting"
    # Resumed: the pause columns are set but the socket is dead.
    assert run_state({**open_row, "pause_reason": "step_failed"},
                     False) == "running"
    assert run_state(open_row, False) == "running"


# ---- png_dims (the overlay's PNG size parse, M3 decision 5) ------------

def _png_header(width: int, height: int) -> bytes:
    """A minimal PNG: the 8-byte signature, the 4-byte chunk length, the
    ``IHDR`` type and the big-endian width/height - the 24 bytes
    ``png_dims`` reads (no full image is needed)."""
    return (b"\x89PNG\r\n\x1a\n" + (0).to_bytes(4, "big") + b"IHDR"
            + width.to_bytes(4, "big") + height.to_bytes(4, "big"))


def test_png_dims_reads_the_ihdr_size():
    assert session.png_dims(_png_header(800, 600)) == (800, 600)
    # A decoded screenshot may arrive as bytes or bytearray.
    assert session.png_dims(bytearray(_png_header(12, 34))) == (12, 34)


def test_png_dims_rejects_missing_truncated_and_non_png():
    assert session.png_dims(None) is None
    assert session.png_dims(b"") is None
    assert session.png_dims(_png_header(10, 10)[:23]) is None  # truncated
    assert session.png_dims(b"GIF89a" + b"\x00" * 20) is None  # not a PNG
    bad_ihdr = (b"\x89PNG\r\n\x1a\n" + (0).to_bytes(4, "big")
                + b"IDAT" + b"\x00" * 8)
    assert session.png_dims(bad_ihdr) is None  # no IHDR chunk
    assert session.png_dims(_png_header(0, 10)) is None  # zero width


# ---- overlay_pct (the badge placement, M3 decision 5) -------------------

def test_overlay_pct_centers_the_rect():
    """left = (x + w/2) / img_w, top = (y + h/2) / img_h (percent):
    the rect {10, 20, 200, 40} in a 200x200 image centers at
    (55%, 20%); the 180x30 rect at y 80 centers at (50%, 47.5%)."""
    assert session.overlay_pct({"x": 10, "y": 20, "w": 200, "h": 40},
                               200, 200) == pytest.approx((55.0, 20.0))
    assert session.overlay_pct({"x": 10, "y": 80, "w": 180, "h": 30},
                               200, 200) == pytest.approx((50.0, 47.5))


def test_overlay_pct_guards_zero_size_and_non_numeric_rects():
    rect = {"x": 0, "y": 0, "w": 10, "h": 10}
    assert session.overlay_pct(rect, 0, 100) is None
    assert session.overlay_pct(rect, 100, 0) is None
    assert session.overlay_pct(rect, None, 100) is None
    assert session.overlay_pct({"x": "a", "y": 0, "w": 10, "h": 10},
                               100, 100) is None


# ---- pause_context_summary (the ended view's card) ----------------------

def test_pause_context_summary_parses_the_context():
    row = {"pause_context": json.dumps({
        "reason": "step_failed",
        "prompt": "Solve the captcha",
        "screenshot": {"path": str(config.RUN_DIR / "9999" / "pause_1.png")},
        "elements": [{"n": 1, "role": "button", "name": "Verify"}],
    })}
    summary = session.pause_context_summary(row)
    assert summary["reason"] == "step_failed"
    assert summary["prompt"] == "Solve the captcha"
    assert summary["shot_url"] == "/runfiles/9999/pause_1.png"
    assert summary["elements"] == ["1 · button · Verify"]


def test_pause_context_summary_degrades_on_missing_or_corrupt():
    assert session.pause_context_summary({"pause_context": None}) is None
    assert session.pause_context_summary({"pause_context": ""}) is None
    assert session.pause_context_summary(
        {"pause_context": "{not json"}) is None
    assert session.pause_context_summary(
        {"pause_context": "[1, 2]"}) is None  # not a dict


# ---- fixtures and seeds --------------------------------------------------

@pytest.fixture
def testdb():
    """A direct connection to the same DB file the main file created."""
    db = Database(path=os.environ["BC_UI_TEST_DB"])
    yield db
    db.close()


async def _login(user, testdb) -> None:
    """Seed the password and authenticate the simulated session."""
    auth.set_password_hash(testdb, auth.hash_password(GOOD_PASSWORD))
    response = await user.http_client.post(
        "/login", data={"password": GOOD_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def _bind_socket(path) -> None:
    """Bind (and leave) a unix socket file at ``path``: its presence is
    what ``control_sock_alive`` sees (the ControlServer unlinks it in
    ``close``)."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.close()


def _seed_ended(db, result="success"):
    task = db.create_task("svc-e", "user1", enabled=False)
    run = db.create_run(task)
    db.update_run(run, result=result, ended_at="2026-10-11 08:00:00")
    return task, run


def _seed_ended_with_pause(db, tmp_path, result="cancelled",
                           pause_reason="step_failed"):
    """An ended run whose ``pause_context`` survived (the ended view's
    last-pause card): a screenshot in the runfiles tree + two elements.
    ``pause_reason`` is the Run column the **Repair recipe** link keys
    on (the context's own ``reason`` is the read-only summary's)."""
    task = db.create_task("svc-p", "user1", enabled=False)
    run = db.create_run(task)
    run_dir = config.RUN_DIR / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    shot = run_dir / "pause_1.png"
    shot.write_bytes(b"pause-shot")
    context = {
        "reason": pause_reason,
        "prompt": "The login button was not found",
        "screenshot": {"path": str(shot), "data": "aW1hZ2U="},
        "elements": [
            {"n": 1, "role": "button", "name": "Sign in",
             "rect": {"x": 0, "y": 0, "w": 10, "h": 10}},
            {"n": 2, "role": "textbox", "name": "Password",
             "rect": {"x": 0, "y": 20, "w": 10, "h": 10}},
        ],
    }
    db.update_run(run, result=result, ended_at="2026-10-11 08:00:00",
                  pause_reason=pause_reason,
                  pause_context=json.dumps(context),
                  notes="Paused at the login step")
    return task, run


def _isolate_run_dir(tmp_path, monkeypatch) -> Path:
    """Point the page's ``config.RUN_DIR`` at a per-test dir: every UI
    test gets a fresh DB (run ids restart at 1), so the session-shared
    ``RUN_DIR`` would leak a sibling test's runfiles into a
    missing-file assertion."""
    run_dir_root = tmp_path / "runs"
    monkeypatch.setattr(config, "RUN_DIR", run_dir_root)
    return run_dir_root


def _seed_ended_manual(db, tmp_path, monkeypatch, with_proposal: bool):
    """An ended **manual** run (the ``pause_reason='manual'`` column
    survives the finish): the task in ``mode='manual'``, the run result
    set; the trainer's proposal file lands in the isolated run's data
    dir only when ``with_proposal`` (a capture trace without a download
    event trains none)."""
    run_dir_root = _isolate_run_dir(tmp_path, monkeypatch)
    task = db.create_task("svc-g", "user1", enabled=False, mode="manual")
    run = db.create_run(task)
    if with_proposal:
        run_dir = run_dir_root / str(run)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / session.MANUAL_PROPOSAL_FILENAME).write_text(
            "steps: []\n", encoding="utf-8")
    db.update_run(run, result="success", ended_at="2026-10-11 08:00:00",
                  pause_reason="manual")
    return task, run


def _seed_running(db, novnc_port=None):
    task = db.create_task("svc-r", "user1", enabled=False)
    run = db.create_run(task, novnc_port=novnc_port)
    db.set_task_status(task, "running")
    return task, run


def _seed_waiting(db, tmp_path, novnc_port=None,
                  pause_reason="captcha expected"):
    task = db.create_task("svc-w", "user1", enabled=False)
    run = db.create_run(task, novnc_port=novnc_port)
    deadline = (datetime.now() + timedelta(seconds=600)).strftime(
        "%Y-%m-%d %H:%M:%S")
    sock_path = tmp_path / f"run-{run}.sock"
    _bind_socket(sock_path)
    db.update_run(run, pause_reason=pause_reason,
                  pause_prompt="Solve the captcha",
                  pause_deadline_at=deadline,
                  control_sock=str(sock_path))
    db.set_task_status(task, "waiting")
    return task, run, sock_path


def _seed_manual_waiting(db, tmp_path, novnc_port=None):
    """A waiting **manual** session (``pause_reason='manual'`` with the
    bound control socket alive, the task in ``mode='manual'``): the
    session page renders the noVNC-first session view instead of the
    Copilot-first pause view."""
    task = db.create_task("svc-m", "user1", enabled=False, mode="manual")
    run = db.create_run(task, novnc_port=novnc_port)
    deadline = (datetime.now() + timedelta(seconds=600)).strftime(
        "%Y-%m-%d %H:%M:%S")
    sock_path = tmp_path / f"run-{run}.sock"
    _bind_socket(sock_path)
    db.update_run(run, pause_reason="manual",
                  pause_prompt="Manual session: work in noVNC, then Finish",
                  pause_deadline_at=deadline,
                  control_sock=str(sock_path))
    db.set_task_status(task, "waiting")
    return task, run, sock_path


# ---- the stubbed control client (D3.2 shared-module pattern) ------------

class StubControlClient:
    """A recording stand-in for ``ControlClient``: the session module's
    client factory is patched to always return this instance, so every
    fetch/action in the page hits it instead of a real socket.
    ``fail_actions`` raise ``ControlError`` (the run-ended-mid-request
    degrade path, decision 4). ``status_payload`` is the manual-session
    ``status`` response (the assist line, the clipboard state, the capture
    flag); a ``capture_start`` flips its ``capture`` flag on (the server
    now records, so the next status reports capture-on)."""

    def __init__(self, sock_path, elements, shot_b64, fail_actions=(),
                 status_payload=None):
        self.sock_path = sock_path
        self.elements = elements
        self.shot_b64 = shot_b64
        self.fail_actions = set(fail_actions)
        self.status_payload = (dict(status_payload)
                               if status_payload is not None
                               else {"downloads": 0, "capture": False,
                                     "credentials": False})
        self.calls: list[tuple[str, dict]] = []

    def request(self, action, **args):
        self.calls.append((action, args))
        if action in self.fail_actions:
            raise ControlError(f"stub failure for {action}")
        if action == "screenshot":
            return {"screenshot": self.shot_b64}
        if action == "elements":
            return {"elements": self.elements}
        if action == "status":
            return dict(self.status_payload)
        if action == "capture_start":
            self.status_payload["capture"] = True
            return {"capture": True}
        if action == "locator_test":
            return {"matches": 1, "visible": True}
        return {}


def _stub_control(monkeypatch, elements, shot_b64, fail_actions=(),
                  status_payload=None):
    """Patch the session module's client factory to one shared stub and
    return it (the call record survives the per-request factory)."""
    client = StubControlClient("", elements, shot_b64, fail_actions,
                               status_payload=status_payload)
    monkeypatch.setattr(session, "control_client", lambda path: client)
    return client


# The 200x200 "screenshot" and the element list the waiting tests share
# (badge centers: n1 55.00/20.00, n2 50.00/47.50, n3 30.00/75.00).
SHOT_B64 = base64.b64encode(_png_header(200, 200)).decode()
ELEMENTS = [
    {"n": 1, "role": "button", "name": "I am not a robot",
     "rect": {"x": 10, "y": 20, "w": 200, "h": 40},
     "actionTypes": ["click"]},
    {"n": 2, "role": "textbox", "name": "verification code",
     "rect": {"x": 10, "y": 80, "w": 180, "h": 30},
     "actionTypes": ["fill"]},
    {"n": 3, "role": "button", "name": "Verify",
     "rect": {"x": 10, "y": 130, "w": 100, "h": 40},
     "actionTypes": ["click"]},
]

# D4: the same elements with their candidate locators (the locator row's
# ``n · locator`` label and the copy button's text).
ELEMENTS_WITH_LOCATORS = [
    {**ELEMENTS[0],
     "locator": {"locatorType": "get_by_role",
                 "arguments": {"role": "button",
                               "name": "I am not a robot",
                               "exact": True}}},
    {**ELEMENTS[1],
     "locator": {"locatorType": "locator",
                 "arguments": {"selector":
                               "input[placeholder='code']"}}},
    {**ELEMENTS[2],
     "locator": {"locatorType": "get_by_text",
                 "arguments": {"text": "Verify", "exact": True}}},
]


async def _wait(predicate, message: str, timeout: float = 2.0) -> None:
    """Poll until ``predicate()`` holds (the action handlers are async
    tasks on the simulation's loop)."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.01)


# ---- page tests ------------------------------------------------------------

async def test_unknown_run_id_shows_a_404(user, testdb):
    """An unknown run id renders the 404 label (the M2 behavior)."""
    await _login(user, testdb)
    await user.open("/runs/9999")
    await user.should_see("Unknown run id: 9999 (404)")


async def test_known_run_id_shows_the_session_page(user, testdb):
    """The M2 redirect is gone (M3 S1.1): a known run id renders the
    session page - the run header, the ended state badge, the result,
    and the task-detail link."""
    task, run = _seed_ended(testdb, "success")
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(f"Run {run}")
    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "ended"
    await user.should_see("Finished: success")
    # The task link navigates to the task detail page.
    user.find(marker="session-task-link").click()
    await user.should_see(f"Task {task}: svc-e / user1", retries=10)


async def test_running_run_shows_the_running_state(user, testdb):
    task, run = _seed_running(testdb)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "running"
    await user.should_see("Running")


async def test_waiting_run_shows_the_pause_banner(user, testdb, tmp_path):
    """While the pause is live (socket bound): the waiting badge and the
    banner (reason, prompt, deadline countdown)."""
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "waiting"
    (banner,) = user.find(marker="session-pause").elements
    assert "bg-amber-950/40" in banner.classes
    await user.should_see("Paused")
    await user.should_see("Reason: captcha expected")
    await user.should_see("Prompt: Solve the captcha")
    (deadline_label,) = user.find(marker="session-pause-deadline").elements
    assert "remaining" in deadline_label.text
    # A non-step_failed pause does not offer the candidate picker.
    await user.should_not_see(marker="session-repair")


async def test_waiting_view_offers_the_repair_recipe_link(user, testdb,
                                                          tmp_path,
                                                          monkeypatch):
    """A ``step_failed`` pause (M3 S2.3, decision 7): the pause banner
    offers the **Repair recipe** link to the editor with the run's
    failure context preloaded."""
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path,
                                     pause_reason="step_failed")
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "waiting"
    (link,) = user.find(marker="session-repair").elements
    assert link.text == "Repair recipe"
    assert link._props["href"] == f"/recipes/svc-w?run={run}"


async def test_state_flips_to_running_when_the_socket_closes(user, testdb,
                                                             tmp_path):
    """The pause columns survive a resume (the socket is unlinked, the
    row is not): the ~2 s poll re-evaluates the socket and flips the
    badge and the body from waiting to running."""
    task, run, sock_path = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")
    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "waiting"

    os.unlink(str(sock_path))
    await user.should_see("Running", retries=20)
    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "running"


# ---- the waiting view (Copilot, M3 decisions 1/4/5/6) ---------------------

async def test_waiting_view_renders_the_overlay_and_novnc(user, testdb,
                                                          tmp_path,
                                                          monkeypatch):
    """The Copilot view: the live screenshot with the numbered overlay
    (the badges at their rect-center percentages, decision 5), the
    ``n · role · name`` element select, and the noVNC iframe carrying
    the run's websockify port (decision 6). The initial fetch lands
    before the page is returned - the operator sees the page
    immediately, not on the first ~5 s tick."""
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path, novnc_port=6081)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "waiting"
    await user.should_see(marker="session-screenshot")
    for n, left, top in ((1, "55.00%", "20.00%"),
                         (2, "50.00%", "47.50%"),
                         (3, "30.00%", "75.00%")):
        (b,) = user.find(marker=f"session-badge-{n}").elements
        assert b.text == str(n)
        assert b.style["left"] == left
        assert b.style["top"] == top
    (sel,) = user.find(marker="session-elem-select").elements
    assert sel.options == {
        1: "1 · button · I am not a robot",
        2: "2 · textbox · verification code",
        3: "3 · button · Verify",
    }
    (html,) = user.find(marker="session-novnc").elements
    # C6: the iframe src is a same-origin URL on the UI port (the daemon
    # serves the client and tunnels the WebSocket under the UI session).
    # resize=scale: noVNC Local Scaling - the full screen fits the default
    # view, no fullscreen needed.
    assert ("src='/vnc/6081/vnc.html?autoconnect=true"
            "&path=vnc/6081/websockify&resize=scale"
            "&reconnect=true&reconnect_delay=1000'") in html.content
    # The initial fetch hit the stub (screenshot + elements).
    assert ("screenshot", {}) in client.calls
    assert ("elements", {}) in client.calls


async def test_waiting_view_no_novnc_port_shows_a_hint(user, testdb,
                                                       tmp_path,
                                                       monkeypatch):
    """A waiting run without an allocated display (novnc_port None)
    renders a hint instead of a dead iframe."""
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (hint,) = user.find(marker="session-novnc-unavailable").elements
    assert "not available" in hint.text
    await user.should_not_see(marker="session-novnc")


async def test_novnc_password_is_live_only_and_never_in_the_url(user, testdb):
    _task, run = _seed_running(testdb, novnc_port=6081)
    testdb.set_run_vnc_password(run, "random-secret")
    await _login(user, testdb)
    await user.open(f"/runs/{run}")
    (label,) = user.find(marker="session-vnc-password").elements
    assert label.text == "random-secret"
    (html,) = user.find(marker="session-novnc").elements
    assert "random-secret" not in html.content

    testdb.update_run(run, result="success")
    await user.open(f"/runs/{run}")
    await user.should_not_see(marker="session-vnc-password")
    assert testdb.get_run_vnc_password(run) is None


async def test_badge_tap_selects_the_element(user, testdb, tmp_path,
                                             monkeypatch):
    """Tapping a numbered badge selects the element into the action bar
    (mobile-first, decision 5): the select's value updates and the
    per-element actions re-sync (element 2 is fill-only: fill and drag
    enabled, click disabled)."""
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-badge-2")
    user.find(marker="session-badge-2").click()
    (sel,) = user.find(marker="session-elem-select").elements
    assert sel.value == 2
    (click,) = user.find(marker="session-click").elements
    (fill,) = user.find(marker="session-fill").elements
    (drag,) = user.find(marker="session-drag").elements
    assert not click.enabled
    assert fill.enabled
    assert drag.enabled


async def test_selected_element_shows_the_candidate_locator(user, testdb,
                                                            tmp_path,
                                                            monkeypatch):
    """D4: selecting an element reveals its candidate locator as a
    read-only ``n · locator`` label and enables the copy button."""
    _stub_control(monkeypatch, ELEMENTS_WITH_LOCATORS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_not_see(marker="session-locator-label")
    user.find(marker="session-badge-1").click()
    await user.should_see(marker="session-locator-label")
    (label,) = user.find(marker="session-locator-label").elements
    assert label.text == (
        "1 · get_by_role(role=button, name=I am not a robot, exact=True)")
    (copy,) = user.find(marker="session-copy-locator").elements
    assert copy.enabled


async def test_selected_element_without_a_locator_keeps_the_copy_disabled(
        user, testdb, tmp_path, monkeypatch):
    """An element without a candidate locator (the standing fixture)
    leaves the locator row hidden and the copy button disabled."""
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-badge-1").click()
    await user.should_see(marker="session-locator-row")
    await user.should_not_see(marker="session-locator-label")
    (copy,) = user.find(marker="session-copy-locator").elements
    assert not copy.enabled


async def test_copy_locator_copies_the_candidate_text(user, testdb,
                                                      tmp_path,
                                                      monkeypatch):
    """D4: the copy button copies the candidate locator text (without
    the element-number prefix) and reports success."""
    copied: list[str] = []

    async def fake_copy(text):
        copied.append(text)
        return True

    monkeypatch.setattr(session, "copy_to_clipboard", fake_copy)
    _stub_control(monkeypatch, ELEMENTS_WITH_LOCATORS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-badge-2").click()
    await user.should_see(marker="session-locator-label")
    user.find(marker="session-copy-locator").click()
    await _wait(lambda: copied, "the copy handler was not called")
    assert copied == ["locator(selector=input[placeholder='code'])"]
    assert user.notify.contains("Locator copied")


async def test_copy_locator_reports_a_clipboard_failure(user, testdb,
                                                        tmp_path,
                                                        monkeypatch):
    """D4: a failed clipboard write (the clipboard API is unavailable)
    degrades to a notify - the page never crashes."""
    async def fake_copy(text):
        return False

    monkeypatch.setattr(session, "copy_to_clipboard", fake_copy)
    _stub_control(monkeypatch, ELEMENTS_WITH_LOCATORS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-badge-1").click()
    await user.should_see(marker="session-locator-label")
    user.find(marker="session-copy-locator").click()
    await _wait(lambda: user.notify.contains("Copy failed"),
                "the clipboard failure was not reported")
    await user.should_see("Paused")


async def test_click_dispatches_the_element_number(user, testdb, tmp_path,
                                                    monkeypatch):
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (sel,) = user.find(marker="session-elem-select").elements
    sel.value = 1
    user.find(marker="session-click").click()
    await _wait(lambda: any(a == "click" for a, _ in client.calls),
                "the click action was not dispatched")
    assert ("click", {"n": 1}) in client.calls


async def test_fill_dispatches_the_element_and_the_text(user, testdb,
                                                        tmp_path, monkeypatch):
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (sel,) = user.find(marker="session-elem-select").elements
    sel.value = 2
    user.find(marker="session-fill-input").type("123456")
    user.find(marker="session-fill").click()
    await _wait(lambda: any(a == "fill" for a, _ in client.calls),
                "the fill action was not dispatched")
    assert ("fill", {"n": 2, "text": "123456"}) in client.calls


async def test_press_dispatches_the_key_without_a_selection(user, testdb,
                                                            tmp_path,
                                                            monkeypatch):
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-press-input").type("Enter")
    user.find(marker="session-press").click()
    await _wait(lambda: any(a == "press" for a, _ in client.calls),
                "the press action was not dispatched")
    assert ("press", {"key": "Enter"}) in client.calls


async def test_drag_dispatches_the_element_and_dx_dy(user, testdb, tmp_path,
                                                     monkeypatch):
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (sel,) = user.find(marker="session-elem-select").elements
    sel.value = 1
    (dx,) = user.find(marker="session-drag-dx").elements
    (dy,) = user.find(marker="session-drag-dy").elements
    dx.value = 250
    dy.value = -10
    user.find(marker="session-drag").click()
    await _wait(lambda: any(a == "drag" for a, _ in client.calls),
                "the drag action was not dispatched")
    assert ("drag", {"n": 1, "dx": 250.0, "dy": -10.0}) in client.calls


async def test_resume_dispatches_the_protocol_action(user, testdb, tmp_path,
                                                     monkeypatch):
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-resume").click()
    await _wait(lambda: any(a == "resume" for a, _ in client.calls),
                "the resume action was not dispatched")
    assert ("resume", {}) in client.calls


async def test_cancel_requires_confirmation_then_dispatches(user, testdb,
                                                            tmp_path,
                                                            monkeypatch):
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-cancel").click()
    await user.should_see("Cancel the run?")
    # Nothing is sent before the confirmation.
    assert not any(a == "cancel" for a, _ in client.calls)
    user.find(marker="session-cancel-confirm").click()
    await _wait(lambda: any(a == "cancel" for a, _ in client.calls),
                "the cancel action was not dispatched")
    assert ("cancel", {}) in client.calls


async def test_copilot_refresh_control_error_degrades_to_a_notify(user,
                                                                  testdb,
                                                                  tmp_path,
                                                                  monkeypatch):
    """A ControlError on the fetch (the run ended mid-request) degrades
    to a notify + the DB state refresh - the page never crashes
    (decision 4)."""
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64,
                  fail_actions=("screenshot",))
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    assert user.notify.contains("Session refresh failed")
    # The page is alive: the waiting banner is intact, no overlay.
    await user.should_see("Paused")
    await user.should_not_see(marker="session-badge-1")


async def test_action_control_error_degrades_to_a_notify(user, testdb,
                                                         tmp_path,
                                                         monkeypatch):
    """A ControlError on an action (the run ended mid-request) degrades
    to a notify + the DB state refresh - the page never crashes
    (decision 4)."""
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64, fail_actions=("click",))
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-badge-1")
    (sel,) = user.find(marker="session-elem-select").elements
    sel.value = 1
    user.find(marker="session-click").click()
    await _wait(lambda: user.notify.contains("click failed"),
                "the failed action was not reported")
    # The page is alive after the failed action.
    await user.should_see("Paused")


async def test_empty_elements_shows_the_novnc_hint(user, testdb, tmp_path,
                                                   monkeypatch):
    """An empty element list (the drag CAPTCHA pause) is a state, not an
    error: the noVNC hint shows and the select hides (decision 1)."""
    _stub_control(monkeypatch, [], SHOT_B64)
    task, run, _sock = _seed_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (hint,) = user.find(marker="session-novnc-hint").elements
    assert "noVNC" in hint.text
    await user.should_not_see(marker="session-elem-select")
    await user.should_not_see(marker="session-badge-1")


# ---- the manual session waiting view (manual task mode 5d) ---------------

def test_proposal_url_points_at_the_run_proposal():
    """A ``manual`` run whose run dir holds the proposal file links the
    recipe editor with the proposal preloaded (``?proposal=<run_id>``)."""
    run = {"id": 4242, "pause_reason": "manual"}
    task = {"service": "svc-m"}
    run_dir = config.RUN_DIR / "4242"
    run_dir.mkdir(parents=True, exist_ok=True)
    proposal = run_dir / session.MANUAL_PROPOSAL_FILENAME
    proposal.write_text("steps: []\n")
    try:
        assert (session.proposal_url(run, task)
                == "/recipes/svc-m?proposal=4242")
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def test_proposal_url_is_none_without_the_file():
    """No proposal file in the run dir (the trainer wrote none - the
    trace held no download) -> no link."""
    run = {"id": 4243, "pause_reason": "manual"}
    task = {"service": "svc-m"}
    assert session.proposal_url(run, task) is None


def test_proposal_url_is_none_for_a_non_manual_pause():
    """A non-manual pause (``step_failed``) never offers the proposal
    link, even if a file were present."""
    run = {"id": 4244, "pause_reason": "step_failed"}
    task = {"service": "svc-m"}
    assert session.proposal_url(run, task) is None


def test_proposal_url_is_none_for_a_missing_task():
    """A manual run whose task row is gone -> no link."""
    run = {"id": 4245, "pause_reason": "manual"}
    assert session.proposal_url(run, None) is None


async def test_manual_waiting_shows_the_session_view(user, testdb, tmp_path,
                                                     monkeypatch):
    """A ``manual`` pause renders the session view, not the pause view:
    the "Session" banner, the noVNC-first tabs (the noVNC panel active by
    default, carrying the run's port), the disabled Copilot tab + the
    enable hint, and the assist card. The initial load fetches
    ``status``; the Copilot view is not rendered yet."""
    client = _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 0, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6081)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "waiting"
    (banner,) = user.find(marker="session-pause").elements
    assert "bg-amber-950/40" in banner.classes
    (title,) = user.find(marker="session-manual-title").elements
    assert "text-amber-200" in title.classes
    assert title.text == "Session"
    await user.should_not_see("Paused")
    # noVNC-first: the noVNC panel is active and carries the run's port.
    (html,) = user.find(marker="session-novnc").elements
    assert ("src='/vnc/6081/vnc.html?autoconnect=true"
            "&path=vnc/6081/websockify&resize=scale"
            "&reconnect=true&reconnect_delay=1000'") in html.content
    # The Copilot tab is disabled until capture starts.
    (tab,) = user.find(marker="session-copilot-tab").elements
    assert not tab.enabled
    await user.should_see(marker="session-copilot-tooltip")
    # The assist card is present; the Copilot view is not rendered yet.
    await user.should_see(marker="session-assist")
    await user.should_see(marker="session-capture-start")
    await user.should_see(marker="session-finish")
    await user.should_see(marker="session-manual-cancel")
    await user.should_not_see(marker="session-elem-select")
    # The initial load fetched the status payload.
    assert ("status", {}) in client.calls


async def test_manual_status_line_reflects_the_payload(user, testdb, tmp_path,
                                                       monkeypatch):
    """The assist status line and the clipboard assist follow the
    ``status`` payload: with ``credentials`` false the clipboard buttons
    are disabled for the whole session and the unavailable hint shows."""
    _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 3, "capture": False,
                        "credentials": False})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (line,) = user.find(marker="session-assist-status").elements
    assert line.text == ("Downloads: 3 · Capture: off · "
                         "Credentials: unavailable")
    for marker in ("session-clipboard-username", "session-clipboard-password",
                   "session-clipboard-otp"):
        (btn,) = user.find(marker=marker).elements
        assert not btn.enabled
    await user.should_see(marker="session-assist-cred-hint")


async def test_manual_clipboard_enabled_when_credentials_available(
        user, testdb, tmp_path, monkeypatch):
    """With ``credentials`` true (the preflight found the vault item) the
    clipboard buttons are enabled and the unavailable hint is hidden."""
    _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 1, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (line,) = user.find(marker="session-assist-status").elements
    assert line.text == ("Downloads: 1 · Capture: off · "
                         "Credentials: available")
    for marker in ("session-clipboard-username", "session-clipboard-password",
                   "session-clipboard-otp"):
        (btn,) = user.find(marker=marker).elements
        assert btn.enabled
    await user.should_not_see(marker="session-assist-cred-hint")


async def test_manual_capture_start_enables_the_copilot(user, testdb,
                                                        tmp_path,
                                                        monkeypatch):
    """Start capture records the ``capture_start`` action; on success the
    button is disabled ("Capturing") and the capture-on status payload
    enables the Copilot tab + renders the Copilot view (the initial fetch
    lands immediately, not on the first ~5 s tick)."""
    client = _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 0, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6081)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (capture,) = user.find(marker="session-capture-start").elements
    assert capture.text == "Start capture"
    (tab,) = user.find(marker="session-copilot-tab").elements
    assert not tab.enabled
    await user.should_not_see(marker="session-elem-select")

    user.find(marker="session-capture-start").click()
    await _wait(lambda: any(a == "capture_start" for a, _ in client.calls),
                "capture_start was not dispatched")
    assert ("capture_start", {}) in client.calls
    # The capture-on status payload enabled the Copilot view.
    await user.should_see(marker="session-screenshot", retries=20)
    (capture,) = user.find(marker="session-capture-start").elements
    assert not capture.enabled
    assert capture.text == "Capturing"
    assert capture._props.get("color") == "negative"
    # A box-shadow ring (not Tailwind's opacity animate-pulse, which the
    # Quasar disabled-button opacity!important rule would suppress).
    assert "bc-pulse-rose" in capture.classes
    assert "animate-pulse" not in capture.classes
    (tab,) = user.find(marker="session-copilot-tab").elements
    assert tab.enabled
    await user.should_see(marker="session-elem-select")
    await user.should_not_see(marker="session-copilot-hint")


async def test_manual_capture_start_failure_reenables_the_button(
        user, testdb, tmp_path, monkeypatch):
    """A ``capture_start`` that fails (ControlError - the run ended
    mid-request) re-enables the button ("Start capture") and leaves the
    Copilot tab disabled - the page never crashes."""
    _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64, fail_actions=("capture_start",),
        status_payload={"downloads": 0, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-capture-start").click()
    await _wait(lambda: user.notify.contains("capture_start failed"),
                "the failed capture_start was not reported")
    (capture,) = user.find(marker="session-capture-start").elements
    assert capture.enabled
    assert capture.text == "Start capture"
    (tab,) = user.find(marker="session-copilot-tab").elements
    assert not tab.enabled
    await user.should_not_see(marker="session-elem-select")
    # The page is alive after the failed action.
    await user.should_see(marker="session-manual-title")


async def test_manual_finish_session_sends_resume(user, testdb, tmp_path,
                                                  monkeypatch):
    """Finish session sends the protocol ``resume`` (the manual session's
    Finish path)."""
    client = _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 2, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-finish").click()
    await _wait(lambda: any(a == "resume" for a, _ in client.calls),
                "the resume action was not dispatched")
    assert ("resume", {}) in client.calls


async def test_manual_cancel_uses_the_shared_dialog_and_dispatches(
        user, testdb, tmp_path, monkeypatch):
    """Cancel opens the shared confirmation dialog (the same one the pause
    view's **Cancel run** uses); confirming it sends the protocol
    ``cancel``."""
    client = _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 0, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-manual-cancel").click()
    await user.should_see("Cancel the run?")
    # Nothing is sent before the confirmation.
    assert not any(a == "cancel" for a, _ in client.calls)
    user.find(marker="session-cancel-confirm").click()
    await _wait(lambda: any(a == "cancel" for a, _ in client.calls),
                "the cancel action was not dispatched")
    assert ("cancel", {}) in client.calls


async def test_manual_status_control_error_degrades_to_a_notify(user, testdb,
                                                                tmp_path,
                                                                monkeypatch):
    """A ControlError on the ``status`` poll (the run ended mid-request)
    degrades to a warning notify - the page never crashes and the assist
    card stays (the session view is intact)."""
    _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64, fail_actions=("status",),
        status_payload={"downloads": 0, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    assert user.notify.contains("Session status refresh failed")
    # The page is alive: the session view and the assist card are intact.
    await user.should_see(marker="session-manual-title")
    await user.should_see(marker="session-assist")


# ---- the running view (M3 decision 3, the PageStatus DB pattern) ---------

async def test_running_view_shows_step_screenshots_and_no_action_bar(
        user, testdb, tmp_path, monkeypatch):
    """The running view opens directly into noVNC + Pause/Stop controls and
    the side-by-side Recipe Reference (Steps with vertical PageStatus
    screenshots | YAML default) — no Copilot action bar."""
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    (recipe_dir / "recipe-pw__svc-r.yaml").write_text(
        "$schema: recipe-pw-schema.yaml\n"
        "services:\n"
        "- serviceName: svc-r\n"
        "  steps:\n"
        "  - step: 1\n"
        "    methods:\n"
        "    - method: goto\n"
        "      arguments:\n"
        "      - url: https://example.test\n"
        "  - step: 2\n"
        "    methods:\n"
        "    - method: close\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    task, run = _seed_running(testdb, novnc_port=6082)
    run_dir = config.RUN_DIR / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "step_1.png").write_bytes(b"step-1")
    testdb.insert_page_status(run, 1, screenshot_path=str(run_dir / "step_1.png"))
    (run_dir / "step_2.png").write_bytes(b"step-2")
    testdb.insert_page_status(run, 2, screenshot_path=str(run_dir / "step_2.png"))
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "running"
    assert len(user.find(marker="session-running-pause").elements) == 1
    assert len(user.find(marker="session-running-stop").elements) == 1
    assert len(user.find(marker="session-recipe-yaml").elements) == 1
    thumbs = user.find(marker="session-step-thumb").elements
    assert sorted(img.source for img in thumbs) == sorted(
        [f"/runfiles/{run}/step_1.png", f"/runfiles/{run}/step_2.png"])
    await user.should_not_see(marker="session-actionbar")
    await user.should_not_see(marker="session-elem-select")
    (html,) = user.find(marker="session-novnc").elements
    assert ("src='/vnc/6082/vnc.html?autoconnect=true"
            "&path=vnc/6082/websockify&resize=scale"
            "&reconnect=true&reconnect_delay=1000'") in html.content


# ---- the ended view (M3 decision 3, the last pause context) ---------------

async def test_ended_run_shows_result_and_last_pause_context(user, testdb,
                                                             tmp_path):
    """The ended view: the result summary and, when ``pause_context``
    survived, the last pause read-only (reason, prompt, the screenshot's
    /runfiles URL, the element lines). No noVNC - the display stack is
    reaped with the run."""
    task, run = _seed_ended_with_pause(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "ended"
    await user.should_see("Finished: cancelled")
    await user.should_see("Notes: Paused at the login step")
    await user.should_see("Reason: step_failed")
    await user.should_see("Prompt: The login button was not found")
    (img,) = user.find(marker="session-last-pause-shot").elements
    assert img.source == f"/runfiles/{run}/pause_1.png"
    await user.should_see("1 · button · Sign in")
    await user.should_see("2 · textbox · Password")
    await user.should_not_see(marker="session-novnc")


async def test_ended_step_failed_run_offers_the_repair_recipe_link(
        user, testdb, tmp_path):
    """The pause columns survive the resume (M3 S2.3): a ``step_failed``
    run that ended still offers the candidate picker on its last
    failure."""
    task, run = _seed_ended_with_pause(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "ended"
    (link,) = user.find(marker="session-repair").elements
    assert link.text == "Repair recipe"
    assert link._props["href"] == f"/recipes/svc-p?run={run}"


async def test_ended_wait_user_run_has_no_repair_recipe_link(user, testdb,
                                                              tmp_path):
    """A ``wait_user`` pause is not a step failure: the ended view offers
    no **Repair recipe** link (the YAML path)."""
    task, run = _seed_ended_with_pause(testdb, tmp_path,
                                       pause_reason="wait_user")
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "ended"
    await user.should_not_see(marker="session-repair")


# ---- the ended view: the Review generated recipe link (manual 5e) --------

async def test_ended_manual_run_offers_the_review_generated_recipe_link(
        user, testdb, tmp_path, monkeypatch):
    """The pause columns survive the finish: an ended ``manual`` run whose
    run dir holds the trainer's proposal offers the **Review generated
    recipe** link (the editor with the proposal preloaded)."""
    task, run = _seed_ended_manual(testdb, tmp_path, monkeypatch,
                                   with_proposal=True)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "ended"
    (link,) = user.find(marker="session-proposal").elements
    assert link.text == "Review generated recipe"
    assert link._props["href"] == f"/recipes/svc-g?proposal={run}"


async def test_ended_manual_run_without_the_proposal_has_no_review_link(
        user, testdb, tmp_path, monkeypatch):
    """An ended manual run whose capture trace held no download event (the
    trainer wrote no proposal file) offers no **Review generated recipe**
    link."""
    task, run = _seed_ended_manual(testdb, tmp_path, monkeypatch,
                                   with_proposal=False)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "ended"
    await user.should_not_see(marker="session-proposal")


async def test_ended_non_manual_run_has_no_review_link(user, testdb,
                                                       tmp_path,
                                                       monkeypatch):
    """A non-manual ended run (``step_failed``) never offers the proposal
    link, even with a proposal file present in its run dir; its pause
    offers the **Repair recipe** link instead."""
    task, run = _seed_ended_with_pause(testdb, tmp_path)
    run_dir_root = _isolate_run_dir(tmp_path, monkeypatch)
    run_dir = run_dir_root / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / session.MANUAL_PROPOSAL_FILENAME).write_text(
        "steps: []\n", encoding="utf-8")
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (badge,) = user.find(marker="session-state").elements
    assert badge.text == "ended"
    await user.should_not_see(marker="session-proposal")
    (link,) = user.find(marker="session-repair").elements
    assert link._props["href"] == f"/recipes/svc-p?run={run}"


async def test_session_bar_and_collapsible_footer_on_manual_waiting(
        user, testdb, tmp_path, monkeypatch):
    _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 0, "capture": False,
                        "credentials": True})
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6081)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-bar")
    await user.should_see(marker="session-bar-actions")
    (back,) = user.find(marker="session-bar-back").elements
    assert back._props["href"] == f"/tasks/{task}"
    (title,) = user.find(marker="session-title").elements
    assert title.text == f"Run {run} · svc-m"
    (status,) = user.find(marker="session-bar-status").elements
    assert status.text == "waiting"
    (bar_dl,) = user.find(marker="session-bar-deadline").elements
    assert "remaining" in bar_dl.text
    await user.should_see(marker="session-bar-tab-novnc")
    await user.should_see(marker="session-bar-tab-copilot")
    (tip,) = user.find(marker="session-copilot-tooltip").elements
    assert tip.text == "Start capture to enable Copilot"
    (menu_cancel,) = user.find(marker="session-bar-menu-cancel").elements
    assert menu_cancel.visible

    (summary,) = user.find(marker="session-details-summary").elements
    assert "Reason: manual" in summary.text
    assert "Deadline:" in summary.text
    (body,) = user.find(marker="session-details-body").elements
    assert "hidden" in body.classes
    (toggle,) = user.find(marker="session-details-toggle").elements
    assert toggle._props.get("icon") == "chevron_right"

    user.find(marker="session-details-toggle").click()
    assert "hidden" not in body.classes
    assert toggle._props.get("icon") == "expand_more"

    user.find(marker="session-details-toggle").click()
    assert "hidden" in body.classes
    assert toggle._props.get("icon") == "chevron_right"


async def test_session_bar_hides_deadline_and_cancel_when_ended(
        user, testdb, tmp_path):
    task, run = _seed_ended_with_pause(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    (title,) = user.find(marker="session-title").elements
    assert title.text == f"Run {run} · svc-p"
    (status,) = user.find(marker="session-bar-status").elements
    assert status.text == "ended"
    await user.should_not_see(marker="session-bar-deadline")
    await user.should_not_see(marker="session-bar-menu-cancel")


async def test_user_paused_run_opens_auto_waiting_view_and_never_sends_status(
        user, testdb, tmp_path, monkeypatch):
    """D3: a user-paused auto run (pause_reason='user_paused') mounts the
    auto-pause view (Resume/Cancel) and never polls the manual-only 'status'
    action on the control socket."""
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    task, run, _sock = _seed_waiting(
        testdb, tmp_path, pause_reason="user_paused")
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-resume")
    await user.should_not_see(marker="session-manual-finish")
    assert all(action != "status" for action, _ in client.calls)


async def test_running_pause_and_stop_buttons_call_orchestrator(
        user, testdb, tmp_path, monkeypatch):
    import asyncio
    from billcollector.orchestrator import Orchestrator

    paused = []
    stopped = []

    def fake_pause(self, tid):
        paused.append(tid)
        return True

    async def fake_stop(self, tid):
        stopped.append(tid)
        return True

    monkeypatch.setattr(Orchestrator, "pause_run", fake_pause)
    monkeypatch.setattr(Orchestrator, "stop_run", fake_stop)

    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    (recipe_dir / "recipe-pw__svc-r.yaml").write_text(
        "services:\n- serviceName: svc-r\n  steps:\n"
        "  - step: 1\n    methods:\n    - method: goto\n"
        "      arguments:\n      - url: https://example.test\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    task, run = _seed_running(testdb, novnc_port=6082)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    user.find(marker="session-running-pause").click()
    await asyncio.sleep(0.05)
    assert paused == [task]

    user.find(marker="session-running-stop").click()
    await asyncio.sleep(0.05)
    assert stopped == [task]


async def test_manual_view_shows_review_button_only_when_trainable(
        user, testdb, tmp_path, monkeypatch):
    client = _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64,
        status_payload={"downloads": 0, "capture": True,
                        "trainable": False, "credentials": False},
    )
    _task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6082)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await _wait(
        lambda: any(a == "status" for a, _ in client.calls),
        "initial status poll did not run",
    )
    await user.should_not_see(marker="session-review-proposal")

    client.status_payload["trainable"] = True
    await user.should_see(marker="session-review-proposal", retries=60)
    user.find(marker="session-review-proposal").click()
    await _wait(
        lambda: any(a == "review_proposal" for a, _ in client.calls),
        "clicking Review proposal did not send review_proposal",
    )


async def test_proposal_review_view_renders_tests_and_writes_evidence_sidecar(
        user, testdb, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    client = _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    cands = [
        {
            "step": 4,
            "rung": "structural_id",
            "source": "trainer",
            "methods": [{"method": "get_by_id", "arguments": [{"id": "dl-1"}]}],
            "el": {"tag": "a", "role": "link", "name": "PDF",
                   "label": None, "text": "Rechnung Juli"},
        },
        {
            "step": 4,
            "rung": "disambiguation",
            "source": "trainer",
            "methods": [
                {"method": "get_by_role",
                 "arguments": [{"role": "link"}, {"name": "PDF"}, {"exact": True}]},
                {"method": "filter", "arguments": [{"has_text": "Rechnung Juli"}]},
                {"method": "first"},
                {"method": "click"},
            ],
            "el": {"tag": "a", "role": "link", "name": "PDF",
                   "label": None, "text": "Rechnung Juli"},
        },
    ]
    ctx_payload = {
        "candidates": cands,
        "elements": [{"n": 1, "role": "link", "name": "PDF"}],
    }
    _task, run, _sock = _seed_waiting(
        testdb, tmp_path, novnc_port=6082, pause_reason="proposal_review",
    )
    testdb.update_run(run, pause_context=json.dumps(ctx_payload))

    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-proposal-review")
    (rung0,) = user.find(marker="session-review-rung-4-0").elements
    assert rung0.text == "structural_id"
    (chain1,) = user.find(marker="session-review-chain-4-1").elements
    assert "filter(" in chain1.text and "|>" in chain1.text
    await user.should_see("Step 4 · tag=a, role=link, name=PDF, text=Rechnung Juli")

    user.find(marker="session-review-test-4-1").click()
    await _wait(
        lambda: any(a == "locator_test" for a, _ in client.calls),
        "Test button did not send locator_test",
    )
    loc_calls = [args for a, args in client.calls if a == "locator_test"]
    assert loc_calls[0] == {"locator": {"methods": cands[1]["methods"][:-1]}}

    evidence_path = config.RUN_DIR / str(run) / session.REVIEW_EVIDENCE_FILENAME
    await _wait(
        lambda: evidence_path.exists(),
        "review_evidence.json was not written after Test",
    )
    entries = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert entries[-1]["type"] == "test"
    assert entries[-1]["rung"] == "disambiguation"
    assert entries[-1]["matches"] == 1

    # Best-effort sidecar: a failing write must not break Finish or the hold.
    monkeypatch.setattr(
        session, "append_review_evidence",
        lambda *_a, **_kw: None,
    )
    user.find(marker="session-review-finish").click()
    await _wait(
        lambda: any(a == "resume" for a, _ in client.calls),
        "Finish run did not send resume",
    )


async def test_waiting_reason_flip_manual_to_proposal_review_rerenders(
        user, testdb, tmp_path, monkeypatch):
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    _task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6082)
    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-finish")
    testdb.update_run(
        run,
        pause_reason="proposal_review",
        pause_context=json.dumps({"candidates": [], "elements": []}),
    )
    await user.should_see(marker="session-proposal-review", retries=60)


def test_append_review_evidence_swallows_write_error(tmp_path, monkeypatch, caplog):
    bad_root = tmp_path / "not_a_dir"
    bad_root.write_text("file", encoding="utf-8")
    monkeypatch.setattr(config, "RUN_DIR", bad_root)
    with caplog.at_level("WARNING"):
        session.append_review_evidence(99, {"type": "test", "step": 1})
    assert any("review_evidence" in rec.message or "evidence" in rec.message.lower()
               for rec in caplog.records)


def test_no_proposal_reason_distinguishes_no_capture_no_download_and_unmappable(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN_DIR", tmp_path)
    base = {"id": 501, "pause_reason": "manual", "result": "success"}

    assert session.no_proposal_reason({**base, "pause_reason": "step_failed"}) is None
    assert session.no_proposal_reason({**base, "result": "cancelled"}) is None

    reason_no_trace = session.no_proposal_reason(base)
    assert reason_no_trace is not None and "capture was not started" in reason_no_trace

    run_dir = tmp_path / "501"
    run_dir.mkdir(parents=True)
    trace = run_dir / "capture_trace.json"
    trace.write_text(json.dumps([{"type": "click"}]), encoding="utf-8")
    reason_no_dl = session.no_proposal_reason(base)
    assert reason_no_dl is not None and "no download was recorded" in reason_no_dl

    trace.write_text(
        json.dumps([{"type": "click"}, {"type": "download"}]),
        encoding="utf-8",
    )
    reason_unmappable = session.no_proposal_reason(base)
    assert reason_unmappable is not None and "could not be mapped" in reason_unmappable

    (run_dir / session.MANUAL_PROPOSAL_FILENAME).write_text("steps: []\n")
    assert session.no_proposal_reason(base) is None


async def test_manual_finish_with_proposal_auto_navigates_to_editor(
        user, testdb, tmp_path, monkeypatch):
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6082)
    run_dir = config.RUN_DIR / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / session.MANUAL_PROPOSAL_FILENAME).write_text("steps: []\n")

    nav_targets: list[str] = []
    monkeypatch.setattr(
        session.ui.navigate, "to",
        lambda target, **_kw: nav_targets.append(target),
    )

    await _login(user, testdb)
    await user.open(f"/runs/{run}")
    await user.should_see(marker="session-finish")

    testdb.update_run(
        run,
        result="success",
        ended_at="2026-12-26 23:35:00",
    )
    task_row = testdb.get_task(task)
    expected = f"/recipes/{task_row['service']}?proposal={run}"
    await _wait(
        lambda: expected in nav_targets,
        f"Expected auto-navigation to {expected}, got {nav_targets}",
    )


async def test_manual_finish_without_proposal_stays_on_ended_view_with_reason(
        user, testdb, tmp_path, monkeypatch):
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    _task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6082)

    await _login(user, testdb)
    await user.open(f"/runs/{run}")
    await user.should_see(marker="session-finish")

    testdb.update_run(
        run,
        result="success",
        ended_at="2026-12-26 23:35:00",
    )
    await user.should_see(marker="session-no-proposal", retries=60)
    await user.should_see(marker="session-no-proposal-reason")


async def test_proposal_review_shows_explanatory_copy_and_generated_proposal_preview(
        user, testdb, tmp_path, monkeypatch):
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64)
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    _task, run, _sock = _seed_waiting(
        testdb, tmp_path, novnc_port=6082, pause_reason="proposal_review",
    )
    testdb.update_run(
        run,
        pause_context=json.dumps({"candidates": [], "elements": []}),
    )
    run_dir = config.RUN_DIR / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / session.MANUAL_PROPOSAL_FILENAME).write_text(
        "service: svc-a\nsteps:\n  - action: goto\n",
        encoding="utf-8",
    )

    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-review-help")
    await user.should_see(marker="session-review-proposal-preview")
    await user.should_see(marker="session-review-next-step")
    (yaml_el,) = user.find(marker="session-review-proposal-yaml").elements
    assert "action: goto" in yaml_el.text


def test_manual_capture_recent_events_summarizes_and_bounds():
    from billcollector import runner
    cap = runner._ManualCapture(run_id=77, start_url="https://example.test")
    cap._events = [
        {"type": "navigate", "url": "https://example.test/login"},
        {"type": "click", "el": {"text": "Sign in", "tag": "button"}},
        {"type": "download", "filename": "invoice_2026.pdf"},
    ]
    all_ev = cap.recent_events(limit=50)
    assert all_ev == [
        {"type": "navigate", "summary": "https://example.test/login"},
        {"type": "click", "summary": "Sign in"},
        {"type": "download", "summary": "invoice_2026.pdf"},
    ]
    bounded = cap.recent_events(limit=2)
    assert len(bounded) == 2
    assert bounded[0]["type"] == "click"
    assert bounded[1]["type"] == "download"

    cap._pw = object()
    live = cap.live_yaml("suewag")
    assert "serviceName: suewag" in live
    assert "goto" in live


async def test_manual_waiting_renders_live_capture_feed_and_updates_from_status(
        user, testdb, tmp_path, monkeypatch):
    status_state = {
        "downloads": 0,
        "capture": False,
        "trainable": False,
        "credentials": True,
        "events": [],
    }
    client = _stub_control(
        monkeypatch, ELEMENTS, SHOT_B64, status_payload=status_state)
    _task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6082)

    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-capture-feed")
    await user.should_see(marker="session-capture-feed-hint")
    (count_el,) = user.find(marker="session-capture-feed-count").elements
    assert count_el.text == "0"

    client.status_payload["capture"] = True
    client.status_payload["events"] = [
        {"type": "navigate", "summary": "https://portal.example/invoices"},
        {"type": "click", "summary": "Download PDF"},
    ]
    client.status_payload["live_yaml"] = (
        "$schema: recipe-pw-schema.yaml\nservices:\n  - serviceName: svc-m\n"
        "    steps:\n      - step: 1\n"
    )
    await user.should_see(marker="session-capture-yaml", retries=60)
    (yaml_el,) = user.find(marker="session-capture-yaml").elements
    assert "serviceName: svc-m" in yaml_el.content
    assert "bg-amber-500/20" in yaml_el.content
    await user.should_see(marker="session-capture-graceful-next")
    await user.should_see(marker="session-capture-graceful-last")
    (count_el,) = user.find(marker="session-capture-feed-count").elements
    assert count_el.text == "2"


def test_reset_profile_dir_wipes_and_recreates_directory(tmp_path, monkeypatch):
    from billcollector import config, runner
    monkeypatch.setattr(config, "PROFILE_ROOT", tmp_path)
    prof = tmp_path / "profile_suewag"
    (prof / "Default").mkdir(parents=True)
    stale = prof / "Default" / "Cookies"
    stale.write_text("old-session", encoding="utf-8")

    runner._reset_profile_dir(prof)

    assert prof.is_dir()
    assert not stale.exists()


def test_reset_profile_dir_rejects_outside_root(tmp_path, monkeypatch):
    from billcollector import config, runner
    root = tmp_path / "profiles"
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "marker.txt"
    marker.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(config, "PROFILE_ROOT", root)
    with pytest.raises(ValueError, match="escapes"):
        runner._reset_profile_dir(outside)
    assert marker.exists()


def test_ensure_pdf_preference_disables_password_and_translate_bubbles(tmp_path):
    from billcollector import runner
    prof = tmp_path / "profile_suewag"
    (prof / "Default").mkdir(parents=True)
    prefs_file = prof / "Default" / "Preferences"
    prefs_file.write_text(
        json.dumps({"existing_key": "keep", "profile": {"name": "Task"}}),
        encoding="utf-8",
    )

    runner._ensure_pdf_preference(prof)

    data = json.loads(prefs_file.read_text(encoding="utf-8"))
    assert data["existing_key"] == "keep"
    assert data["profile"]["name"] == "Task"
    assert data["plugins"]["always_open_pdf_externally"] is True
    assert data["credentials_enable_service"] is False
    assert data["profile"]["password_manager_enabled"] is False
    assert data["profile"]["password_manager_leak_detection"] is False
    assert data["translate"]["enabled"] is False


async def test_manual_waiting_shows_single_capture_button_with_tooltip(
        user, testdb, tmp_path, monkeypatch):
    status_state = {
        "downloads": 0,
        "capture": False,
        "trainable": False,
        "credentials": True,
        "events": [],
    }
    _stub_control(monkeypatch, ELEMENTS, SHOT_B64, status_payload=status_state)
    _task, run, _sock = _seed_manual_waiting(testdb, tmp_path, novnc_port=6082)

    await _login(user, testdb)
    await user.open(f"/runs/{run}")

    await user.should_see(marker="session-capture-start")
    await user.should_see(marker="session-capture-tooltip")
    await user.should_not_see(marker="session-capture-banner")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
