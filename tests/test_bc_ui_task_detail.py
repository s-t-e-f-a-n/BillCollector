# -*- coding: utf-8 -*-
"""UI tests for the task detail page and the downloads page (M2 chunk
D4.4).

Uses ``nicegui.testing.User`` (no browser), the same pattern as the
dashboard tests: the main file (pytest.ini ``main_file``) builds the
production wiring against a fresh temp DB (``BC_UI_TEST_DB``). The
seeds create a real runfiles tree under ``config.RUN_DIR`` (the
session temp dir, see ``tests/conftest.py``), so the step screenshots
and the pause screenshot get their ``/runfiles`` URLs from a real
directory. The run actions route through the stubbed orchestrator
(D3.2 pattern), the profile reset through the confirmation dialog
(D3.4). The morphed Run button's waiting state (a manual pause) is
covered too: the click sends the paused run's control socket the
protocol ``resume`` through the session module's ``control_client``
factory (stubbed, the D3.2 shared-module pattern), with no
orchestrator start/stop/pause in between.

Manual task mode (5c): the header shows the teal **Manual** badge only
for ``mode='manual'`` tasks, and the pause card reads **Session** for
a manual hold (``pause_reason='manual'``), **Paused** for every other
pause.
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from nicegui import ui

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.orchestrator import Orchestrator  # noqa: E402
from billcollector.ui import auth  # noqa: E402
from billcollector.ui import session as ui_session  # noqa: E402
from billcollector.ui.downloads import build_download_rows  # noqa: E402

GOOD_PASSWORD = "ui-test-pass-1"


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


def _stub_orchestrator(monkeypatch, started: list, stopped: list,
                       paused: list = None) -> None:
    """Replace the orchestrator's run actions with recording stubs.

    The patch targets the class methods so it reaches the production
    orchestrator the main file wired in (the test and the runpy'd main
    file share the ``billcollector.orchestrator`` module). ``pause_run``
    is the sync manual-pause signal (the morphing Run/Pause button, N5)."""
    if paused is None:
        paused = []

    async def fake_start(self, task_id):
        started.append(task_id)
        return True

    async def fake_stop(self, task_id, timeout=None):
        stopped.append(task_id)
        return True

    def fake_pause(self, task_id):
        paused.append(task_id)
        return True

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)
    monkeypatch.setattr(Orchestrator, "stop_run", fake_stop)
    monkeypatch.setattr(Orchestrator, "pause_run", fake_pause)


async def _wait(predicate, message: str, timeout: float = 2.0) -> None:
    """Poll until ``predicate()`` holds (the action handlers are async)."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.01)


def _seed_detail(testdb, tmp_path) -> dict:
    """One task with a finished run (fixed started/ended so the
    duration cell is deterministic), a log file, two PageStatus rows
    with screenshots in a real runfiles tree, and two downloads (the
    second a duplicate of the first)."""
    task = testdb.create_task("svc-a", "user1", enabled=True, cron="0 0 1 * *")
    run = testdb.create_run(task)
    run_dir = config.RUN_DIR / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "step_1.png").write_bytes(b"png-one")
    (run_dir / "step_2.png").write_bytes(b"png-two")
    log = tmp_path / f"run-{run}.log"
    log.write_text("detail log line\n", encoding="utf-8")
    testdb.update_run(run, started_at="2026-10-11 08:00:00",
                      ended_at="2026-10-11 08:04:05", result="success",
                      log_path=str(log), notes="first line\nsecond line")
    testdb.insert_page_status(
        run, 1,
        locator_action='{"step": 1, "description": "open the portal"}',
        screenshot_path=str(run_dir / "step_1.png"))
    testdb.insert_page_status(
        run, 2,
        locator_action='{"step": 2, "description": "download"}',
        screenshot_path=str(run_dir / "step_2.png"),
        error="timed out waiting")
    dl1 = testdb.insert_download(run, task, "http://dl.example/a.pdf",
                                 "invoice-a.pdf", 1234, "0123456789abcdef",
                                 str(tmp_path / "a.pdf"))
    testdb.insert_download(run, task, "http://dl.example/a2.pdf",
                           "invoice-a.pdf", 1234, "0123456789abcdef",
                           str(tmp_path / "a2.pdf"), duplicate_of_id=dl1)
    return {"task": task, "run": run, "run_dir": run_dir, "dl1": dl1}


async def test_detail_page_shows_header_history_steps_and_downloads(
        user, testdb, tmp_path):
    """Header (status badge, schedule, recipe), the run history with the
    step rows and their screenshot URLs, the task downloads with the
    duplicate badge, and the log pane's content (D4.1b/D4.1c/D4.3)."""
    seed = _seed_detail(testdb, tmp_path)
    await _login(user, testdb)
    await user.open(f"/tasks/{seed['task']}")

    await user.should_see(f"Task {seed['task']}: svc-a / user1")
    (badge,) = user.find(marker="detail-status").elements
    assert badge.text == "idle"
    await user.should_see("Enabled: yes · Cron: 0 0 1 * *")
    await user.should_see("Recipe: recipe-pw__svc-a.yaml (missing)")

    # The history: one expansion per run; the header (the expansion's
    # label prop, readable server-side as ``text``) carries the result
    # and the duration. ``get_computed_prop`` is a client-side JS
    # round-trip the User simulation cannot answer.
    (exp,) = [e for e in user.find(kind=ui.expansion).elements
              if f"Run {seed['run']}" in e.text]
    header = exp.text
    assert f"Run {seed['run']}" in header
    assert "success · 4m 5s" in header
    (tech_log,) = user.find(marker="detail-technical-log").elements
    assert tech_log.value is False

    # Step rows: the screenshot URLs map into the real runfiles tree
    # (the tables are marked; ``find(kind=...).elements`` is an
    # unordered set).
    (steps_table,) = user.find(marker="detail-steps").elements
    rows = steps_table.rows
    assert [r["screenshot"] for r in rows] == [
        f"/runfiles/{seed['run']}/step_1.png",
        f"/runfiles/{seed['run']}/step_2.png"]
    assert rows[0]["step"] == 1
    assert rows[1]["error"].endswith("timed out waiting")

    # The task downloads: newest first, the duplicate badged.
    (downloads_table,) = user.find(marker="detail-downloads").elements
    drows = downloads_table.rows
    assert len(drows) == 2
    assert all(r["filename"] == "invoice-a.pdf" for r in drows)
    assert drows[0]["duplicate"] == f"duplicate of #{seed['dl1']}"
    assert drows[1]["duplicate"] == "—"

    # The log pane follows the (only) run: its log file content.
    await user.should_see("detail log line")


async def test_run_history_header_appends_the_collection_outcome(
        user, testdb, tmp_path):
    """The run history expansion appends the run's collection outcome
    (C4, A6); the NULL-outcome seed run is covered by the main test
    above, whose header keeps ``success · 4m 5s`` without a suffix."""
    seed = _seed_detail(testdb, tmp_path)
    testdb.update_run(seed["run"], collection_outcome="new_documents")
    await _login(user, testdb)
    await user.open(f"/tasks/{seed['task']}")

    (exp,) = [e for e in user.find(kind=ui.expansion).elements
              if f"Run {seed['run']}" in e.text]
    assert "success · 4m 5s · new_documents" in exp.text


async def test_action_buttons_follow_the_task_status(user, testdb, tmp_path):
    """While the task is running: the Run button morphs into the Pause
    button and stays enabled (N5: it only disables while login-blocked),
    Stop is enabled, Reset profile is disabled."""
    task = testdb.create_task("svc-r", "user1", enabled=True)
    testdb.create_run(task)
    testdb.set_task_status(task, "running")
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (badge,) = user.find(marker="detail-status").elements
    assert badge.text == "running"
    (run_btn,) = user.find(marker="detail-run").elements
    (stop_btn,) = user.find(marker="detail-stop").elements
    (reset_btn,) = user.find(marker="detail-reset").elements
    assert run_btn.enabled is True
    assert run_btn.icon == "pause"
    assert stop_btn.enabled is True
    assert reset_btn.enabled is False


async def test_detail_run_now_routes_to_start_run(user, testdb, tmp_path,
                                                  monkeypatch):
    """Detail-page Run now routes to ``orchestrator.start_run`` (D4.1)."""
    seed = _seed_detail(testdb, tmp_path)
    started, stopped = [], []
    _stub_orchestrator(monkeypatch, started, stopped)
    await _login(user, testdb)
    await user.open(f"/tasks/{seed['task']}")

    (run_btn,) = user.find(marker="detail-run").elements
    assert run_btn.enabled is True
    user.find(marker="detail-run").click()
    await _wait(lambda: seed["task"] in started,
                "detail Run now did not call start_run")
    assert started == [seed["task"]]
    assert stopped == []


async def test_detail_run_while_running_routes_to_pause_run(user, testdb,
                                                            tmp_path,
                                                            monkeypatch):
    """The morphed Run/Pause button: while the task is running the click
    sends the manual-pause signal (sync ``orchestrator.pause_run``) and
    never starts a run (N5)."""
    task = testdb.create_task("svc-pa", "user1", enabled=True)
    testdb.create_run(task)
    testdb.set_task_status(task, "running")
    started, stopped, paused = [], [], []
    _stub_orchestrator(monkeypatch, started, stopped, paused)
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (run_btn,) = user.find(marker="detail-run").elements
    assert run_btn.enabled is True
    user.find(marker="detail-run").click()
    await _wait(lambda: task in paused,
                "detail Run (running) did not call pause_run")
    assert paused == [task]
    assert started == []
    assert stopped == []


class _StubControlClient:
    """A recording stand-in for ``ControlClient``: the session module's
    ``control_client`` factory is patched to return this instance, so
    the morphed Resume hits it instead of a real socket (the D3.2
    shared-module pattern; ``send_action`` resolves ``control_client``
    in the session module at call time)."""

    def __init__(self, calls: list):
        self.calls = calls

    def request(self, action, **args):
        self.calls.append((action, args))
        return {}


async def test_action_buttons_follow_the_waiting_status(user, testdb,
                                                        tmp_path):
    """While the task is waiting (a manual pause): the Run button shows
    the play icon and stays enabled (the morphed Resume), Stop is
    enabled (the runner is still alive), Reset profile is disabled."""
    task = testdb.create_task("svc-ws", "user1", enabled=True)
    run = testdb.create_run(task)
    sock_path = tmp_path / f"run-{run}.sock"
    sock_path.touch()  # presence is what control_sock_alive checks
    testdb.update_run(run, pause_reason="manual",
                      control_sock=str(sock_path))
    testdb.set_task_status(task, "waiting")
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (badge,) = user.find(marker="detail-status").elements
    assert badge.text == "waiting"
    (run_btn,) = user.find(marker="detail-run").elements
    (stop_btn,) = user.find(marker="detail-stop").elements
    (reset_btn,) = user.find(marker="detail-reset").elements
    assert run_btn.enabled is True
    assert run_btn.icon == "play_arrow"
    assert stop_btn.enabled is True
    assert reset_btn.enabled is False


async def test_detail_run_while_waiting_routes_to_resume(user, testdb,
                                                         tmp_path,
                                                         monkeypatch):
    """The morphed Run/Pause/Resume button: while the task is waiting
    (a manual pause) the click sends the paused run's control socket
    the protocol ``resume`` (the session page's own path) and never
    starts, pauses, or stops a run (N5)."""
    task = testdb.create_task("svc-wr", "user1", enabled=True)
    run = testdb.create_run(task)
    sock_path = tmp_path / f"run-{run}.sock"
    sock_path.touch()
    testdb.update_run(run, pause_reason="manual",
                      control_sock=str(sock_path))
    testdb.set_task_status(task, "waiting")
    started, stopped, paused = [], [], []
    _stub_orchestrator(monkeypatch, started, stopped, paused)
    calls: list = []
    monkeypatch.setattr(ui_session, "control_client",
                        lambda path: _StubControlClient(calls))
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (run_btn,) = user.find(marker="detail-run").elements
    assert run_btn.enabled is True
    user.find(marker="detail-run").click()
    await _wait(lambda: ("resume", {}) in calls,
                "detail Run (waiting) did not reach the control socket")
    assert started == []
    assert stopped == []
    assert paused == []


async def test_resume_clears_the_pause_section(user, testdb, tmp_path,
                                               monkeypatch):
    """The pause section is keyed on the task status, not the run's
    pause columns: while the task is waiting (a manual pause) the
    section renders; after the resume flips the task back to running
    the ~2 s poll clears it even though the run's pause columns survive
    (the ended view still needs them, so the columns alone would keep
    the section on screen while the resumed run executes)."""
    task = testdb.create_task("svc-pu", "user1", enabled=True)
    run = testdb.create_run(task)
    sock_path = tmp_path / f"run-{run}.sock"
    sock_path.touch()
    testdb.update_run(run, pause_reason="manual",
                      control_sock=str(sock_path))
    testdb.set_task_status(task, "waiting")
    _stub_orchestrator(monkeypatch, [], [], [])
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    await user.should_see(marker="detail-pause")
    # The resume flips the task back to running (pause_loop's job,
    # stubbed out here) while the run's pause columns survive; the
    # ~2 s poll re-reads the status and clears the section.
    testdb.set_task_status(task, "running")
    await user.should_not_see(marker="detail-pause", retries=100)


async def test_run_history_renders_a_view_run_link_per_run(user, testdb,
                                                           tmp_path):
    """View run links are offered only for live runs (result is None),
    not for ended runs in history."""
    seed = _seed_detail(testdb, tmp_path)
    live_run = testdb.create_run(seed["task"])
    bare = testdb.create_task("svc-vr", "user1", enabled=True)
    await _login(user, testdb)
    await user.open(f"/tasks/{seed['task']}")

    await user.should_not_see(marker=f"detail-view-run-{seed['run']}")
    (link,) = user.find(marker=f"detail-view-run-{live_run}").elements
    assert link.props["href"] == f"/runs/{live_run}"
    assert "View run" in link.text

    await user.open(f"/tasks/{bare}")
    run_links = [e for e in user.find(kind=ui.link).elements
                 if str(e.props.get("href", "")).startswith("/runs/")]
    assert run_links == []


async def test_detail_stop_routes_to_stop_run(user, testdb, tmp_path,
                                              monkeypatch):
    """Detail-page Stop routes to ``orchestrator.stop_run`` (D4.1)."""
    task = testdb.create_task("svc-s", "user1", enabled=True)
    testdb.create_run(task)
    testdb.set_task_status(task, "running")
    started, stopped = [], []
    _stub_orchestrator(monkeypatch, started, stopped)
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (stop_btn,) = user.find(marker="detail-stop").elements
    assert stop_btn.enabled is True
    user.find(marker="detail-stop").click()
    await _wait(lambda: task in stopped,
                "detail Stop did not call stop_run")
    assert stopped == [task]
    assert started == []


async def test_reset_profile_confirms_then_resets(user, testdb, tmp_path, monkeypatch):
    """Reset profile: the confirmation dialog, then the profile dir is
    gone and ``profile_reset_at`` is recorded (D3.4/D4.1)."""
    monkeypatch.setattr(config, "PROFILE_ROOT", tmp_path)
    profile = tmp_path / "profile-svc-p"
    profile.mkdir()
    task = testdb.create_task("svc-p", "user1", profile_dir=str(profile))
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (reset_btn,) = user.find(marker="detail-reset").elements
    assert reset_btn.enabled is True
    user.find(marker="detail-reset").click()
    await user.should_see("Reset the profile?")
    user.find(marker="detail-reset-confirm").click()

    assert not profile.exists()
    assert testdb.get_task(task)["profile_reset_at"] is not None
    assert user.notify.contains("Profile reset")


async def test_login_clear_grants_one_attempt_and_preserves_configuration(user, testdb, tmp_path):
    profile = tmp_path / "login-profile"
    profile.mkdir()
    (profile / "cookie-proof").write_text("synthetic")
    task = testdb.create_task("svc-login", "user1", enabled=True,
                              cron="0 4 * * *", profile_dir=str(profile))
    testdb.update_task(task, login_failures=2, login_locked=1)
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")
    (run_btn,) = user.find(marker="detail-run").elements
    (clear_btn,) = user.find(marker="detail-login-clear").elements
    assert not run_btn.enabled
    assert clear_btn.enabled
    await user.should_see("Login: blocked")
    user.find(marker="detail-login-clear").click()
    await user.should_see("Allow one more login attempt?")
    user.find(marker="detail-login-confirm").click()
    row = testdb.get_task(task)
    assert row["login_locked"] == 0
    assert row["login_failures"] == 1
    assert row["enabled"] == 1 and row["cron"] == "0 4 * * *"
    assert (profile / "cookie-proof").read_text() == "synthetic"
    assert run_btn.enabled
    assert not clear_btn.enabled


async def test_login_clear_is_unavailable_while_task_is_active(user, testdb):
    task = testdb.create_task("svc-login-active", "user1")
    testdb.update_task(task, login_failures=2, login_locked=1, status="waiting")
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")
    (clear_btn,) = user.find(marker="detail-login-clear").elements
    assert not clear_btn.enabled


async def test_pause_section_shows_prompt_deadline_and_screenshot(
        user, testdb, tmp_path):
    """While the run is waiting: the pause card shows the reason, the
    prompt, the deadline countdown, and the pause screenshot's
    ``/runfiles`` URL (D4.1c; read-only in M2)."""
    task = testdb.create_task("svc-w", "user1", enabled=False)
    run = testdb.create_run(task)
    run_dir = config.RUN_DIR / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "pause_1.png").write_bytes(b"png-pause")
    deadline = (datetime.now() + timedelta(seconds=600)).strftime(
        "%Y-%m-%d %H:%M:%S")
    context = {"reason": "captcha",
               "screenshot": {"path": str(run_dir / "pause_1.png"),
                              "data": "xxx"}}
    testdb.update_run(run, pause_reason="captcha expected",
                      pause_prompt="Solve the captcha",
                      pause_context=json.dumps(context),
                      pause_deadline_at=deadline)
    testdb.set_task_status(task, "waiting")

    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (banner,) = user.find(marker="detail-pause").elements
    assert "bg-amber-950/40" in banner.classes
    await user.should_see("Paused")
    await user.should_see("Reason: captcha expected")
    await user.should_see("Prompt: Solve the captcha")
    (deadline_label,) = user.find(marker="detail-pause-deadline").elements
    assert "remaining" in deadline_label.text
    (shot,) = user.find(marker="detail-pause-shot").elements
    assert shot.source == f"/runfiles/{run}/pause_1.png"
    # M3 S1.1: the card links to the session page (the intervention
    # target, decision 2).
    user.find(marker="detail-pause-open").click()
    await user.should_see(f"Run {run}", retries=10)


async def test_downloads_page_lists_rows_with_the_duplicate_badge(
        user, testdb, tmp_path):
    """The downloads page lists every download, newest first, with the
    duplicate_of badge and the task filter (D4.3)."""
    _seed_detail(testdb, tmp_path)  # two downloads on svc-a
    task2 = testdb.create_task("svc-b", "user1", enabled=False)
    run2 = testdb.create_run(task2)
    testdb.insert_download(run2, task2, "http://dl.example/b.pdf",
                           "report-b.pdf", 999, "fedcba9876543210",
                           str(tmp_path / "b.pdf"))

    await _login(user, testdb)
    await user.open("/downloads")

    (table,) = user.find(kind=ui.table).elements
    rows = table.rows
    assert len(rows) == 3
    assert {r["filename"] for r in rows} == {"invoice-a.pdf", "report-b.pdf"}
    assert sum(1 for r in rows if r["duplicate"] != "—") == 1

    # The task filter narrows to one task's rows.
    (select,) = user.find(marker="downloads-filter").elements
    select.value = "svc-b / user1"
    rows = table.rows
    assert len(rows) == 1
    assert rows[0]["filename"] == "report-b.pdf"
    assert rows[0]["task"] == "svc-b / user1"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


async def test_login_pending_is_distinct_from_blocked(user, testdb):
    task = testdb.create_task("svc-login-pending", "user1")
    run = testdb.create_run(task)
    testdb.update_task(task, login_pending_run_id=run)
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")
    await user.should_see("Login: pending")
    (run_btn,) = user.find(marker="detail-run").elements
    (clear_btn,) = user.find(marker="detail-login-clear").elements
    assert not run_btn.enabled
    assert not clear_btn.enabled


async def test_detail_recovery_is_one_run_only(user, testdb, monkeypatch):
    """Manual recovery dispatches once and clears the form after acceptance."""
    task = testdb.create_task('synthetic-recovery', 'test')
    started = []

    async def start(self, task_id, *, date_from=None):
        started.append((task_id, date_from))
        return True

    monkeypatch.setattr(Orchestrator, 'start_run', start)
    await _login(user, testdb)
    await user.open(f'/tasks/{task}')
    (date_input,) = user.find(marker='detail-date-from').elements
    date_input.value = '2026-01-01'
    user.find(marker='detail-run').click()
    await _wait(lambda: len(started) == 1, 'recovery did not dispatch')
    assert started == [(task, '2026-01-01')]
    assert date_input.value == ''
    user.find(marker='detail-run').click()
    await _wait(lambda: len(started) == 2, 'normal run did not dispatch')
    assert started[-1] == (task, None)
    assert testdb.get_task(task)['date_window_days'] == 90


def test_download_rows_expose_the_delivery_states(testdb):
    """The row builder maps the four internal delivery states to the
    exposed labels (issue #24 C8), carries the attempt count on failed
    rows (``—`` when it was never attempted), and flags every
    non-``consumed``, non-duplicate row as retryable. Phase 4 item 2
    (FR-4.1): ``delivery_color`` / ``delivery_tip`` carry the badge's
    color and the raw-internal-state tooltip."""
    task = testdb.create_task("svc-dl", "user1")
    run = testdb.create_run(task)
    staged = testdb.insert_download(run, task, "http://dl.example/s.pdf",
                                    "s.pdf", 1, "0123456789aa",
                                    "/tmp/s.pdf", state="staged")
    published = testdb.insert_download(run, task, "http://dl.example/p.pdf",
                                       "p.pdf", 1, "0123456789bb",
                                       "/tmp/p.pdf", state="published")
    failed = testdb.insert_download(run, task, "http://dl.example/f.pdf",
                                    "f.pdf", 1, "0123456789cc",
                                    "/tmp/f.pdf", state="failed")
    dup = testdb.insert_download(run, task, "http://dl.example/f2.pdf",
                                 "f2.pdf", 1, "0123456789dd",
                                 "/tmp/f2.pdf", state="failed",
                                 duplicate_of_id=failed)
    rows = {r["id"]: r for r in build_download_rows(testdb, task_id=task)}
    assert rows[staged]["delivery"] == "downloaded"
    assert rows[published]["delivery"] == "pending delivery"
    assert rows[failed]["delivery"] == "failed delivery (—)"
    assert rows[dup]["delivery"] == "failed delivery (—)"
    assert rows[staged]["delivery_color"] == "blue"
    assert rows[staged]["delivery_tip"] == "internal state: staged"
    assert rows[published]["delivery_color"] == "orange"
    assert rows[published]["delivery_tip"] == "internal state: published"
    assert rows[failed]["delivery_color"] == "red"
    assert rows[failed]["delivery_tip"] == "internal state: failed"
    assert rows[dup]["delivery_color"] == "red"
    assert rows[dup]["delivery_tip"] == "internal state: failed"
    for rid in (staged, published, failed):
        assert rows[rid]["retryable"] is True
    assert rows[dup]["retryable"] is False

    testdb.increment_download_attempts(failed)
    rows = {r["id"]: r for r in build_download_rows(testdb, task_id=task)}
    assert rows[failed]["delivery"] == "failed delivery (1)"

    testdb.set_download_state(published, "consumed")
    rows = {r["id"]: r for r in build_download_rows(testdb, task_id=task)}
    assert rows[published]["delivery"] == "delivered"
    assert rows[published]["delivery_color"] == "green"
    assert rows[published]["delivery_tip"] == "internal state: consumed"
    assert rows[published]["retryable"] is False


async def test_downloads_page_retry_confirms_and_routes(user, testdb,
                                                        tmp_path, monkeypatch):
    """Per-row Retry delivery on the downloads page (issue #24 C8): the
    exposed delivery states render in the table, the confirmation dialog
    states the at-least-once semantics, the confirm routes to the
    orchestrator's retry subprocess with the row id, and the rows are
    rebuilt (the retried row turns ``delivered``)."""
    seed = _seed_detail(testdb, tmp_path)
    testdb.set_download_state(seed["dl1"], "failed")
    testdb.increment_download_attempts(seed["dl1"])
    retried = []

    async def fake_retry(self, download_id):
        retried.append(download_id)
        testdb.set_download_state(download_id, "consumed")
        return True, None

    monkeypatch.setattr(Orchestrator, "retry_delivery", fake_retry)
    await _login(user, testdb)
    await user.open("/downloads")

    (table,) = user.find(kind=ui.table).elements
    rows = table.rows
    assert len(rows) == 2
    failed_row = next(r for r in rows if r["delivery"] == "failed delivery (1)")
    assert failed_row["id"] == seed["dl1"]
    assert failed_row["retryable"] is True
    dup_row = next(r for r in rows if r["duplicate"] != "—")
    assert dup_row["delivery"] == "delivered"
    assert dup_row["retryable"] is False

    user.find(kind=ui.table).trigger(
        "dlretry", {"id": seed["dl1"], "task": "svc-a / user1"})
    await user.should_see("Retry the delivery?")
    await user.should_see("at-least-once")
    user.find(marker="downloads-retry-confirm").click()
    await _wait(lambda: retried == [seed["dl1"]],
                "retry did not route to the orchestrator")
    assert user.notify.contains(f"Delivery retried for download #{seed['dl1']}")
    rows = table.rows
    assert next(r for r in rows
                if r["id"] == seed["dl1"])["delivery"] == "delivered"


async def test_detail_manual_badge_shows_only_for_manual_tasks(user, testdb, tmp_path):
    """Manual task mode (5c): the header's teal **Manual** badge (next
    to the status badge) is rendered only for ``mode='manual'``
    tasks."""
    manual = testdb.create_task("svc-m", "user1", enabled=True,
                                cron="0 0 1 * *", mode="manual")
    auto = testdb.create_task("svc-ma", "user1", enabled=True,
                              cron="0 0 1 * *")
    await _login(user, testdb)
    await user.open(f"/tasks/{manual}")

    (badge,) = user.find(marker="detail-manual").elements
    assert badge.text == "Manual"

    await user.open(f"/tasks/{auto}")
    await user.should_not_see(marker="detail-manual")


async def test_detail_pause_card_reads_session_for_a_manual_hold(
        user, testdb, tmp_path):
    """Manual task mode (5c): the pause card's title reads **Session**
    for a manual hold (``pause_reason='manual'``) - a live session the
    user is working in, not a stuck pause."""
    task = testdb.create_task("svc-ms", "user1", enabled=False,
                              mode="manual")
    run = testdb.create_run(task)
    testdb.update_run(run, pause_reason="manual",
                      pause_prompt="manual session live - work in noVNC, "
                                   "then finish")
    testdb.set_task_status(task, "waiting")
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    await user.should_see(marker="detail-pause")
    await user.should_see("Session")
    await user.should_not_see("Paused")


async def test_detail_pause_card_reads_paused_for_a_non_manual_pause(
        user, testdb, tmp_path):
    """Manual task mode (5c): every non-manual pause keeps the
    **Paused** title (the **Session** title is reserved for
    ``pause_reason='manual'``)."""
    task = testdb.create_task("svc-mp", "user1", enabled=False)
    run = testdb.create_run(task)
    testdb.update_run(run, pause_reason="captcha expected",
                      pause_prompt="Solve the captcha")
    testdb.set_task_status(task, "waiting")
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    await user.should_see(marker="detail-pause")
    await user.should_see("Paused")
    await user.should_not_see("Session")


async def test_downloads_row_renders_deleted_for_dangling_task_id(
        user, testdb, tmp_path):
    task = testdb.create_task("svc-gone", "user1")
    run = testdb.create_run(task)
    dl_file = tmp_path / "gone.pdf"
    dl_file.write_bytes(b"pdf-bytes")
    dl_deleted = testdb.insert_download(
        run, task, "http://dl.example/gone.pdf", "gone.pdf", 9,
        "sha-gone", str(dl_file))
    dl_null = testdb.insert_download(
        None, None, "http://dl.example/orphan.pdf", "orphan.pdf", 9,
        "sha-null", str(dl_file))
    ok, err = testdb.delete_task(task)
    assert ok and err is None

    rows = {r["id"]: r for r in build_download_rows(testdb)}
    assert rows[dl_deleted]["task"] == "(deleted)"
    assert rows[dl_null]["task"] == "—"
    assert dl_file.is_file()


async def test_detail_omit_restore_toggle_and_non_idle_guard(
        user, testdb, tmp_path):
    task = testdb.create_task("svc-om", "user1", enabled=True, cron="0 4 * * *")
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    (omit_btn,) = user.find(marker="detail-omit").elements
    assert omit_btn.enabled
    user.find(marker="detail-omit").click()
    assert testdb.get_task(task)["omitted"] == 1
    await user.should_see(marker="detail-omitted-badge")

    user.find(marker="detail-omit").click()
    assert testdb.get_task(task)["omitted"] == 0
    await user.should_not_see(marker="detail-omitted-badge")

    testdb.set_task_status(task, "running")
    await user.open(f"/tasks/{task}")
    (omit_btn,) = user.find(marker="detail-omit").elements
    assert not omit_btn.enabled


async def test_detail_delete_idle_deletes_and_navigates_non_idle_disabled(
        user, testdb, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROFILE_ROOT", tmp_path)
    profile = tmp_path / "prof-del"
    profile.mkdir()
    (profile / "cookie").write_text("x", encoding="utf-8")
    task = testdb.create_task("svc-del", "user1", profile_dir=str(profile))
    run = testdb.create_run(task)
    testdb.set_task_status(task, "running")

    await _login(user, testdb)
    await user.open(f"/tasks/{task}")
    (del_btn,) = user.find(marker="detail-delete").elements
    assert not del_btn.enabled

    testdb.set_task_status(task, "idle")
    await user.open(f"/tasks/{task}")
    (del_btn,) = user.find(marker="detail-delete").elements
    assert del_btn.enabled
    user.find(marker="detail-delete").click()
    await user.should_see("Delete this task?")
    user.find(marker="detail-delete-confirm").click()
    await user.should_see("Dashboard", retries=10)
    assert testdb.get_task(task) is None
    assert not profile.exists()
    assert testdb.get_run(run) is not None


async def test_detail_rerecord_and_action_bar_labels(user, testdb, monkeypatch):
    import asyncio
    from billcollector.orchestrator import Orchestrator

    calls = []

    async def fake_start(self, tid, date_from=None, manual=False):
        calls.append((tid, manual))
        return True

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)
    task = testdb.create_task("svc-rr", "user1", enabled=True)
    await _login(user, testdb)
    await user.open(f"/tasks/{task}")

    for marker in ("detail-run", "detail-rerecord", "detail-omit", "detail-delete"):
        (btn,) = user.find(marker=marker).elements
        assert btn.text
    user.find(marker="detail-rerecord").click()
    await asyncio.sleep(0.05)
    assert calls == [(task, True)]
