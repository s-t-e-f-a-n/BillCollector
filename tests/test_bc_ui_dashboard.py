# -*- coding: utf-8 -*-
"""UI tests for the dashboard (M2 chunk D2).

Uses ``nicegui.testing.User`` (no browser): the main file (pytest.ini
``main_file``) builds the production wiring against a fresh temp DB
(``BC_UI_TEST_DB``). The tests seed three tasks - idle (a finished run
plus a download), running (an active run with a log file), waiting (a
paused active run) - and check the table rows, the filters, the waiting
badge, the sort order, the row-click navigation to the task detail
 placeholder, and the log pane content. The ``/runs/<run_id>`` deep link
 is the session page since M3 S1.1 (the M2 redirect is gone); its tests
 live in ``test_bc_ui_session.py``.

D3.2 adds the run actions: the row **Run now** / **Stop** buttons route
through the ``rowaction`` CustomEvent to ``orchestrator.start_run`` /
``stop_run`` (stubbed), and the toolbar **Run (filtered)** button
enqueues exactly the enabled, non-active tasks in the filtered set
(disabled and active tasks are skipped and reported in a notify). The
row **Open session** button navigates same-tab to the run's session
page: the tests pin the row's ``active_run_id`` (the newest
result-IS-NULL run per task, ``None`` for idle rows) and the
rowaction-to-``/runs/<run_id>`` navigation.

The morphing row button's **Resume** state (waiting after a manual
pause) is covered too: the dispatch carries the run id (the row's
``active_run_id``) and the action lands on the run's control socket
through the session module's ``control_client`` factory (stubbed, the
D3.2 shared-module pattern) - with no orchestrator start/stop/pause in
between; a waiting row whose pause is no longer live degrades to a
notify instead.

D3.3 adds the task management dialogs: the toolbar **Add task** button
(create: service/user/cron/enabled, the derived recipe file shown
read-only with a missing-file warning, duplicate and invalid-cron
rejections) and the row **Edit** button (cron + the enabled toggle;
enabling flips the row's next-run cell from — to the live job's fire
time via ``scheduler.sync_task``).

The KPI strip (the dark-theme plan's D3) pins ``kpi_data`` (task
counts, the 30-day download window, the next cron fire's countdown)
against a real jobstore, the ``_countdown`` zero floor, and the
strip's render of the seed state.

Manual task mode (5c) is pinned at the row level: a manual task's row
carries the ``manual`` flag (the body slot renders the teal **Manual**
badge from it) and a waiting manual run's ``status_label`` reads
**Session** (the status badge's text - a live session, not a stuck
pause) while an auto waiting row reads ``paused``; the rows keep
their service/user position (the standing constraint).

The dashboard UI redesign is pinned too: the health-based Status badge
(running / Session / paused / ok / failed / idle, with its color),
the two-line Last-run and Session cells, the ``queued`` badge, the
prefix-free countdown, and the collapsible level-aware log section
(the All / Errors (n) / Warnings (m) chips with live counts, the
toggle arrow, a Copy action, and the ``classify_level`` markers).
Round 2 (D3/D4/D5) adds the compact toolbar right group (Run filtered
and Add task adjacent, both ``size=sm``, the Add task text label),
the chip log header with its toggle, and the poll's local-only
System-pill refresh.

Re-plan C4 (O4) added the aggregated setup check; the redesign moved
it out of the toolbar into the shared header's **System** pill
(system-wide, all tasks, in the ``setup_check`` module). The checks
run in a worker thread (the stubs are patched on the ``setup_check``
module - one vault status check, then the O1 ``vault_item_check`` per
task - plus ``catalog.fetch_index_full``), so the tests yield until
the result dialog appears and pin the daemon lines (vault, catalog),
the per-task vault/recipe/login cells (including the auto-only recipe
rule and the locked/unreachable/no-URL soft states), the env restore,
the system-wide scope (the pill ignores the row filters), the
no-tasks state, and the pill's green/amber summary; ``run_setup_check``
itself is pinned against a direct temp DB."""

import asyncio
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from nicegui import app as nicegui_app
from nicegui import ui

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import catalog  # noqa: E402
from billcollector import config  # noqa: E402
from billcollector import scheduler as sched_mod  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.orchestrator import Orchestrator  # noqa: E402
from billcollector.scheduler import TaskScheduler  # noqa: E402
from billcollector.ui import auth  # noqa: E402
from billcollector.ui import layout as ui_layout  # noqa: E402
from billcollector.ui import session as ui_session  # noqa: E402
from billcollector.ui import setup_check as sc  # noqa: E402
from billcollector.ui.dashboard import (  # noqa: E402
    REFRESH_INTERVAL, _countdown, _status_health, kpi_data, next_run,
    next_run_countdown)
from billcollector.ui.logpane import classify_level  # noqa: E402
from billcollector.ui.setup_check import (  # noqa: E402
    run_setup_check, setup_catalog_line, setup_login_cell,
    setup_recipe_cell, setup_vault_cell, setup_vault_line)
from billcollector.vault import VaultAPIError  # noqa: E402

GOOD_PASSWORD = "ui-test-pass-1"

# A recipe for svc-a that opts into the phased login method (the
# "protected" kind of the Login column, C7).
LOGIN_RECIPE = """\
services:
- serviceName: "svc-a"
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
  - step: 2
    description: "Phased login."
    methods:
    - method: "login"
      arguments:
      - success:
          selector: "#account"
    steps:
    - step: 21
      methods:
      - method: "locator"
        arguments:
        - selector: "#password"
      - method: "fill"
        arguments:
        - value: "synthetic-password"
    submit:
      step: 22
      methods:
      - method: "locator"
        arguments:
        - selector: "#submit"
      - method: "click"
"""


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


def _seed(testdb, tmp_path) -> dict:
    """The D2.4 seed: three tasks across two services.

    ``svc-a/user1`` is idle (one finished run + a download),
    ``svc-b/user1`` is running (an active run with a log file), and
    ``svc-a/user2`` is waiting (a paused active run). The scheduler was
    started by the lifecycle before any task existed, so the live
    jobstore has no jobs: every row's next-run cell is ``—``."""
    idle = testdb.create_task("svc-a", "user1", enabled=True, cron="0 0 1 * *")
    run_idle = testdb.create_run(idle)
    testdb.update_run(run_idle, result="success", ended_at="2026-10-11 08:00:00")
    testdb.insert_download(run_idle, idle, "http://dl.example/a.pdf",
                           "invoice-a.pdf", 1234, "sha-a",
                           str(tmp_path / "invoice-a.pdf"))
    running = testdb.create_task("svc-b", "user1", enabled=True, cron="* * * * *")
    log = tmp_path / "run.log"
    log.write_text("daemon boot\nline two\n", encoding="utf-8")
    run_running = testdb.create_run(running, log_path=str(log))
    testdb.set_task_status(running, "running")
    waiting = testdb.create_task("svc-a", "user2", enabled=False)
    testdb.update_run(testdb.create_run(waiting), pause_reason="paused by test")
    testdb.set_task_status(waiting, "waiting")
    return {"idle": idle, "running": running, "waiting": waiting,
            "run_idle": run_idle, "run_running": run_running, "log": log}


def _table_rows(user) -> list[dict]:
    """The dashboard table's rows (the single ui.table on the page)."""
    (table,) = user.find(kind=ui.table).elements
    return table.rows


def _set_filter(user, marker: str, value: str) -> None:
    """Drive a toolbar filter (setting the value fires on_value_change)."""
    (select,) = user.find(marker=marker).elements
    select.value = value


def _stub_orchestrator(monkeypatch, started: list, stopped: list,
                       paused: list = None) -> None:
    """Replace the orchestrator's run actions with recording stubs (D3.2).

    The patch targets the class methods rather than the instance so it
    reaches the production orchestrator the main file wired in - the
    test and the runpy'd main file share the same
    ``billcollector.orchestrator`` module (and hence class object). The
    stubs record the task id and return ``True`` so the row-action
    handlers take their success path (no warning notify). ``pause_run``
    is the sync manual-pause signal (the morphing row button, N4)."""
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
    """Poll until ``predicate()`` holds (D3.2).

    The row-action handler is async and the Run (filtered) enqueue is
    fanned out through ``background_tasks``; both run as tasks on the
    simulation's loop, so the test yields control here until the recorded
    call lands."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.01)


def test_next_run_reads_the_live_jobstore():
    """The live-job path of ``next_run`` (D2.3): with a running
    scheduler and an enabled task it returns the job's ``next_run_time``
    (the UI tests above only cover the no-job ``—`` path, so this pins
    the attribute read against the real APScheduler job)."""
    tmp = tempfile.TemporaryDirectory()
    try:
        db = Database(Path(tmp.name) / "bc.db")
        task = db.create_task("svc", "u1", enabled=True, cron="* * * * *")
        disabled = db.create_task("svc", "u2", enabled=False, cron="* * * * *")

        async def run_stub(task_id):
            pass

        sched = TaskScheduler(db, run_stub)
        try:
            async def cycle():
                sched.start()
                try:
                    return next_run(sched, task), next_run(sched, disabled)
                finally:
                    sched.stop()
            live, off = asyncio.run(cycle())
        finally:
            sched_mod._run_callback = None
            db.close()

        # The enabled task's job is live: a parseable timestamp (not —).
        parsed = datetime.strptime(live, "%Y-%m-%d %H:%M:%S")
        assert live != "—"
        assert parsed is not None
        # The disabled task has no job: —.
        assert off == "—"
    finally:
        tmp.cleanup()


def test_countdown_formats_and_floors_at_zero():
    """``_countdown`` renders ``HH:MM:SS`` (no "in" prefix, UI
    redesign) and never goes negative (a fire time in the past -
    between jobstore read and poll - reads zero)."""
    assert _countdown(datetime.now() - timedelta(minutes=5)) == "00:00:00"
    future = datetime.now() + timedelta(hours=2, minutes=3, seconds=4)
    # The clock moves between the two now() calls, so the seconds field
    # can drop by one.
    assert _countdown(future) in ("02:03:03", "02:03:02")


def test_kpi_data_counts_tasks_windowed_downloads_and_next_run():
    """``kpi_data`` (the dark-theme plan's D3): enabled/total with the
    running/waiting breakdown, only the downloads inside the 30-day
    window (the older row is backdated out of it via raw SQL, since
    ``insert_download`` always stamps ``now()``), and the next cron
    fire's countdown + task from the live jobstore; ``(None, None)``
    while the scheduler is not running."""
    tmp = tempfile.TemporaryDirectory()
    try:
        db = Database(Path(tmp.name) / "bc.db")
        t_running = db.create_task("svc", "u1", enabled=True,
                                   cron="* * * * *")
        t_waiting = db.create_task("svc", "u2", enabled=True,
                                   cron="* * * * *")
        db.create_task("svc", "u3", enabled=False, cron="* * * * *")
        db.set_task_status(t_running, "running")
        db.set_task_status(t_waiting, "waiting")

        # One in-window download and one backdated 45 days (outside the
        # 30-day window).
        dl_new = db.insert_download(db.create_run(t_running), t_running,
                                    "http://dl.example/a.pdf",
                                    "invoice-a.pdf", 1234, "sha-a",
                                    "/tmp/invoice-a.pdf")
        dl_old = db.insert_download(db.create_run(t_waiting), t_waiting,
                                    "http://dl.example/b.pdf",
                                    "invoice-b.pdf", 2345, "sha-b",
                                    "/tmp/invoice-b.pdf")
        old = (datetime.now() - timedelta(days=45)).strftime(
            "%Y-%m-%d %H:%M:%S")
        with db._lock:
            db.conn.execute("UPDATE Download SET created_at=? WHERE id=?",
                            (old, dl_old))
            db.conn.commit()
        dl_new_date = db.get_download(dl_new)["created_at"][:10]

        async def run_stub(task_id):
            pass

        sched = TaskScheduler(db, run_stub)
        try:
            # No live jobs while the scheduler is not running.
            assert next_run_countdown(sched, db) == (None, None)

            async def cycle():
                sched.start()
                try:
                    return kpi_data(db, sched)
                finally:
                    sched.stop()
            data = asyncio.run(cycle())
        finally:
            sched_mod._run_callback = None
            db.close()

        assert data["tasks"] == ("2/3 enabled", "1 running, 1 waiting")
        assert data["downloads"][0] == "1"
        assert data["downloads"][1] == dl_new_date
        # The next-run value is a bare HH:MM:SS countdown (UI redesign).
        parts = data["next_run"][0].split(":")
        assert len(parts) == 3
        assert all(part.isdigit() for part in parts)
        # The next-run sub carries the fire date + the task (UI
        # redesign): "<Mon DD> - service / user".
        assert data["next_run"][1].split(" - ")[1] in ("svc / u1",
                                                       "svc / u2")
        datetime.strptime(data["next_run"][1].split(" - ")[0], "%b %d")
    finally:
        tmp.cleanup()


async def test_kpi_strip_renders_the_seed_state(user, testdb, tmp_path):
    """The KPI strip renders the seed state (the dark-theme plan's D3):
    2/3 tasks with the running/queued breakdown, the single in-window
    download with its date, and no countdown (the scheduler started
    before any task existed, so no live job). The marked value labels
    are what the ~2 s poll updates in place."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    (kpi_tasks,) = user.find(marker="kpi-tasks").elements
    (kpi_downloads,) = user.find(marker="kpi-downloads").elements
    (kpi_next,) = user.find(marker="kpi-next").elements
    assert kpi_tasks.kpi_value.text == "2/3 enabled"
    assert kpi_tasks.kpi_sub.text == "1 running, 1 waiting"
    (dl,) = testdb.list_downloads()
    assert kpi_downloads.kpi_value.text == "1"
    assert kpi_downloads.kpi_sub.text == dl["created_at"][:10]
    assert kpi_next.kpi_value.text == "—"
    assert kpi_next.kpi_sub.text == ""


async def test_one_row_per_task_sorted_and_populated(user, testdb, tmp_path):
    seed = _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    rows = _table_rows(user)
    # Rows keep their service/user position: running/waiting tasks do
    # not jump to the top of the table.
    assert [r["task"] for r in rows] == [
        "svc-a / user1", "svc-a / user2", "svc-b / user1"]
    assert [r["status"] for r in rows] == ["idle", "waiting", "running"]
    # No live job for any seeded task (the scheduler started empty).
    assert all(r["next_run"] == "—" for r in rows)

    idle_row, waiting_row, running_row = rows
    # Two-line Session cell: the profile state on top (UI redesign).
    assert waiting_row["session"] == "Profile missing"
    # The active run has no result yet: the last-run sub line says
    # running (the main line is the timestamp).
    assert running_row["last_run_sub"] == "running"
    assert running_row["session_sub"].startswith(
        "last used " + running_row["last_run"][:10])
    # The finished run: its started_at timestamp + result; the
    # download's filename + date.
    assert idle_row["last_run_sub"] == "success"
    assert idle_row["last_run"].startswith(
        testdb.get_run(seed["run_idle"])["started_at"][:10] + " ")
    assert idle_row["last_download"].startswith("invoice-a.pdf · ")
    # The health-based Status badge (UI redesign): resting rows show
    # the newest run's result, live rows the live state.
    assert (idle_row["status_label"], idle_row["status_color"]) \
        == ("ok", "green")
    assert (waiting_row["status_label"],
            waiting_row["status_color"]) == ("paused", "orange")
    assert (running_row["status_label"],
            running_row["status_color"]) == ("running", "blue")
    # The queued badge counts the waiting rows of the unfiltered table.
    await user.should_see("1 queued")
    # The Login column (C7): no recipe file resolves for the seeded
    # services, so every unblocked row reports the legacy kind.
    assert all(r["login"] == "legacy" for r in rows)


def test_status_health_maps_the_run_results():
    """``_status_health`` (UI redesign): the resting badge maps the
    newest run's result - ``failure`` / ``interrupted`` /
    ``needs_attention`` to the red ``failed``, ``success`` to the green
    ``ok``, and anything else (no run, ``cancelled``) to the grey
    ``idle`` (the round-1 closeout's gap: the red branch was never
    asserted)."""
    assert _status_health("failure") == ("failed", "red")
    assert _status_health("interrupted") == ("failed", "red")
    assert _status_health("needs_attention") == ("failed", "red")
    assert _status_health("success") == ("ok", "green")
    assert _status_health("cancelled") == ("idle", "grey")
    assert _status_health(None) == ("idle", "grey")


async def test_login_column_reports_the_recipe_kind_and_budget_states(
        user, testdb, tmp_path, monkeypatch):
    """The Login column (C7): an unblocked row reports the effective
    recipe's login-method kind - ``protected`` when the recipe uses the
    phased ``login`` method, ``legacy`` when no recipe file resolves -
    and the budget states ``blocked`` (locked) and ``pending`` (an
    attempt in flight) take priority over the kind. The effective path
    is the runner's run-time resolution, so the label matches what a
    Run would execute."""
    seed = _seed(testdb, tmp_path)
    # A phased-login recipe for svc-a only (svc-b has no recipe file,
    # so its row stays legacy).
    built_in = tmp_path / "recipes"
    built_in.mkdir()
    (built_in / "recipe-pw__svc-a.yaml").write_text(
        LOGIN_RECIPE, encoding="utf-8")
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    # Budget states: the running task is locked, the waiting task is
    # mid-attempt (a pending run on its own run row).
    waiting_run = testdb.list_runs(seed["waiting"])[0]["id"]
    with testdb._lock:
        testdb.conn.execute(
            "UPDATE Task SET login_locked=1 WHERE id=?", (seed["running"],))
        testdb.conn.execute(
            "UPDATE Task SET login_pending_run_id=? WHERE id=?",
            (waiting_run, seed["waiting"]))
        testdb.conn.commit()
    await _login(user, testdb)
    await user.open("/")

    rows = {r["id"]: r for r in _table_rows(user)}
    # Unblocked rows report the effective recipe's kind.
    assert rows[seed["idle"]]["login"] == "protected"
    assert rows[seed["running"]]["login_blocked"] is True
    assert rows[seed["waiting"]]["login_blocked"] is True
    # Blocked and pending stay the budget states, even though the
    # blocked row's recipe resolves to a kind too.
    assert rows[seed["running"]]["login"] == "blocked"
    assert rows[seed["waiting"]]["login"] == "pending"
    # The unblocked row's run button is not disabled by the budget.
    assert rows[seed["idle"]]["login_blocked"] is False


async def test_last_run_cell_appends_the_collection_outcome(user, testdb,
                                                             tmp_path):
    """A finalized run with a collection outcome appends it to the
    last-run sub line (C4, A6; the two-line cell, UI redesign); the
    NULL-outcome rows of the shared seed stay result-only (the
    ``last_run_sub == "success"`` assert in
    ``test_one_row_per_task_sorted_and_populated``)."""
    seed = _seed(testdb, tmp_path)
    testdb.update_run(seed["run_idle"], collection_outcome="proved_empty")
    await _login(user, testdb)
    await user.open("/")

    idle_row = next(r for r in _table_rows(user) if r["id"] == seed["idle"])
    assert idle_row["last_run_sub"] == "success · proved_empty"


async def test_service_filter_narrows_the_rows(user, testdb, tmp_path):
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    _set_filter(user, "service-filter", "svc-a")
    rows = _table_rows(user)
    # The filtered rows keep their service/user position (the waiting
    # task does not jump to the top).
    assert [r["task"] for r in rows] == ["svc-a / user1", "svc-a / user2"]
    # The waiting row survives the filter: the queued badge stays at
    # one.
    await user.should_see("1 queued")
    assert all(r["service"] == "svc-a" for r in rows)


async def test_status_filter_narrows_the_rows_and_badge(user, testdb, tmp_path):
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    _set_filter(user, "status-filter", "running")
    rows = _table_rows(user)
    assert [r["task"] for r in rows] == ["svc-b / user1"]
    assert [r["status"] for r in rows] == ["running"]
    await user.should_see("0 queued")


async def test_row_click_opens_quick_detail_drawer_and_links_to_history(
        user, testdb, tmp_path):
    seed = _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    row = next(r for r in _table_rows(user) if r["id"] == seed["running"])
    user.find(kind=ui.table).trigger("rowclick", {"id": row["id"]})
    await user.should_see(marker="quicktask-drawer")
    await user.should_see(f"Task {seed['running']}: svc-b / user1")
    user.find(marker="quicktask-history").click()
    await user.should_see(f"Task {seed['running']}: svc-b / user1", retries=10)
    await user.should_see(marker="detail-status", retries=10)


async def test_log_pane_shows_the_followed_run_log(user, testdb, tmp_path):
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    # The pane follows the most recent running run: its log file content.
    await user.should_see("daemon boot")
    await user.should_see("line two")


async def test_log_pane_repoints_to_a_run_started_after_the_page_load(
        user, testdb, tmp_path):
    """The Run now flow (D2.3 live log): a run started after the page
    load is picked up on the next ~2 s poll - the pane clears the old
    run's content and shows the new run's log file, then streams its
    live lines from there."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")
    await user.should_see("daemon boot")

    # A new run starts (the row Run now would: claim, spawn, Run row).
    log2 = tmp_path / "fresh-run.log"
    log2.write_text("fresh run line\n", encoding="utf-8")
    task2 = testdb.create_task("svc-c", "user1", enabled=True,
                               cron="0 0 1 * *")
    testdb.create_run(task2, log_path=str(log2))
    testdb.set_task_status(task2, "running")

    # The ~2 s poll re-points the pane at the new active run (the retry
    # window spans the poll interval).
    await user.should_see("fresh run line", retries=10)


def test_classify_level_uses_the_content_markers():
    """``classify_level`` (UI redesign): the content markers are
    case-insensitive, an error beats a warning on the same line, and a
    line without markers is info (the pane receives raw runner stdout,
    some of it without a level token)."""
    assert classify_level(
        "2026-12-19 00:00:00,000 billcollector.runner ERROR step failed") \
        == "error"
    assert classify_level("Traceback (most recent call last):") == "error"
    assert classify_level("Exception in thread 'main'") == "error"
    assert classify_level("WARNING: retrying in 5s") == "warning"
    assert classify_level("warning: an error occurred") == "error"
    assert classify_level("daemon boot") == "info"
    assert classify_level(
        "2026-12-25 11:38:21,808 billcollector.vault WARNING Client error: 400"
    ) == "warning"
    assert classify_level(
        "2026-12-25 11:38:21,809 billcollector.runner INFO Completed with 0 errors"
    ) == "info"
    assert classify_level(
        "2026-12-25 11:38:21,810 billcollector.runner CRITICAL Fatal crash"
    ) == "error"


async def test_log_section_shows_level_tabs_counts_and_copy(
        user, testdb, tmp_path):
    """The level-aware log section (UI redesign, round 2 D4/D5): the
    log body is collapsed by default (the toggle arrow flips the
    chevron and un-hides the pane), then the Logs title's running
    counts, the All / Errors (n) / Warnings (m) chip labels, the level
    views (the selected chip un-hides its pane), and the Copy action
    (copies the active view's lines, the notify reports the count)."""
    seed = _seed(testdb, tmp_path)
    # The followed run's log carries one error and one warning line
    # (content-marker classification, not a level token).
    seed["log"].write_text(
        "daemon boot\n"
        "2026-12-19 00:00:00,000 billcollector.runner ERROR step failed\n"
        "2026-12-19 00:00:01,000 billcollector.runner WARNING retrying\n"
        "line two\n",
        encoding="utf-8")
    await _login(user, testdb)
    await user.open("/")

    # Collapsed by default: the log body is hidden and the arrow points
    # right (the views live inside the body).
    (log_body,) = user.find(marker="log-body").elements
    assert "hidden" in log_body.classes
    (log_toggle,) = user.find(marker="log-toggle").elements
    assert log_toggle.props.get("icon") == "chevron_right"

    # The toggle expands the body and flips the arrow.
    user.find(marker="log-toggle").click()
    await _wait(lambda: "hidden" not in log_body.classes,
                "the log body did not expand")
    assert log_toggle.props.get("icon") == "expand_more"

    # The first ~2 s poll refreshes the counts and the chip labels.
    await user.should_see("1 errors · 1 warnings", retries=10)
    await user.should_see("Errors (1)", retries=10)
    await user.should_see("Warnings (1)", retries=10)

    # Three panes (all / errors / warnings): only the All view shows
    # before a tab is picked.
    (all_log,) = user.find(marker="log-view-all").elements
    (err_log,) = user.find(marker="log-view-error").elements
    (warn_log,) = user.find(marker="log-view-warning").elements
    assert "hidden" not in all_log.classes
    assert "hidden" in err_log.classes
    assert "hidden" in warn_log.classes

    # The Errors tab un-hides its pane (and hides the others).
    user.find(marker="log-tab-error").click()
    await _wait(lambda: "hidden" not in err_log.classes,
                "the Errors pane was not shown")
    assert "hidden" in all_log.classes
    assert "hidden" in warn_log.classes

    # Copy copies the active view's retained lines (the Errors view:
    # one line).
    user.find(marker="log-copy").click()
    await _wait(lambda: user.notify.contains(
        "Copied 1 log line(s)"), "the Copy notify did not appear")


async def test_run_now_calls_start_run(user, testdb, tmp_path, monkeypatch):
    """Row Run now routes to ``orchestrator.start_run`` (D3.2)."""
    seed = _seed(testdb, tmp_path)
    started, stopped = [], []
    _stub_orchestrator(monkeypatch, started, stopped)
    await _login(user, testdb)
    await user.open("/")

    # The idle task is not active: its Run now button is enabled, and the
    # click routes through the rowaction CustomEvent to start_run.
    user.find(kind=ui.table).trigger(
        "rowaction",
        {"action": "run", "id": seed["idle"], "task": "svc-a / user1"})
    await _wait(lambda: seed["idle"] in started,
                "Run now did not call start_run")
    assert started == [seed["idle"]]
    assert stopped == []


async def test_stop_calls_stop_run(user, testdb, tmp_path, monkeypatch):
    """Row Stop routes to ``orchestrator.stop_run`` (D3.2)."""
    seed = _seed(testdb, tmp_path)
    started, stopped = [], []
    _stub_orchestrator(monkeypatch, started, stopped)
    await _login(user, testdb)
    await user.open("/")

    # The running task is the only one whose Stop button is enabled.
    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "stop", "id": seed["running"],
                      "task": "svc-b / user1"})
    await _wait(lambda: seed["running"] in stopped,
                "Stop did not call stop_run")
    assert stopped == [seed["running"]]
    assert started == []


async def test_pause_calls_pause_run(user, testdb, tmp_path, monkeypatch):
    """The morphing row button (running state) dispatches action 'pause'
    and routes to the sync ``orchestrator.pause_run`` (the manual-pause
    signal, N4)."""
    seed = _seed(testdb, tmp_path)
    started, stopped, paused = [], [], []
    _stub_orchestrator(monkeypatch, started, stopped, paused)
    await _login(user, testdb)
    await user.open("/")

    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "pause", "id": seed["running"],
                      "task": "svc-b / user1"})
    await _wait(lambda: seed["running"] in paused,
                "Pause did not call pause_run")
    assert paused == [seed["running"]]
    assert started == []
    assert stopped == []


class _StubControlClient:
    """A recording stand-in for ``ControlClient``: the session module's
    ``control_client`` factory is patched to return this instance, so
    the row's Resume hits it instead of a real socket (the D3.2
    shared-module pattern; ``send_action`` resolves ``control_client``
    in the session module at call time)."""

    def __init__(self, calls: list):
        self.calls = calls

    def request(self, action, **args):
        self.calls.append((action, args))
        return {}


async def test_resume_row_action_sends_resume_via_the_control_socket(
        user, testdb, tmp_path, monkeypatch):
    """The morphing row button (waiting state) dispatches action
    'resume' with the run id (the row's ``active_run_id``) and the
    action lands on the run's control socket - the session page's own
    path - with no orchestrator start/stop/pause in between."""
    seed = _seed(testdb, tmp_path)
    waiting_run = next(r["id"] for r in testdb.list_active_runs()
                       if r["task_id"] == seed["waiting"])
    sock_path = tmp_path / f"run-{waiting_run}.sock"
    sock_path.touch()  # presence is what control_sock_alive checks
    testdb.update_run(waiting_run, control_sock=str(sock_path))

    started, stopped, paused = [], [], []
    _stub_orchestrator(monkeypatch, started, stopped, paused)
    calls: list = []
    monkeypatch.setattr(ui_session, "control_client",
                        lambda path: _StubControlClient(calls))
    await _login(user, testdb)
    await user.open("/")

    row = next(r for r in _table_rows(user) if r["id"] == seed["waiting"])
    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "resume", "id": row["active_run_id"],
                      "task": "svc-a / user2"})
    await _wait(lambda: ("resume", {}) in calls,
                "Resume did not reach the run's control socket")
    assert started == []
    assert stopped == []
    assert paused == []


async def test_resume_row_action_degrades_without_a_live_pause(
        user, testdb, tmp_path, monkeypatch):
    """A waiting row whose pause is no longer live (the seed run has no
    control socket) degrades to a notify: no socket call, no
    orchestrator action."""
    seed = _seed(testdb, tmp_path)
    started, stopped, paused = [], [], []
    _stub_orchestrator(monkeypatch, started, stopped, paused)
    await _login(user, testdb)
    await user.open("/")

    row = next(r for r in _table_rows(user) if r["id"] == seed["waiting"])
    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "resume", "id": row["active_run_id"],
                      "task": "svc-a / user2"})
    await _wait(lambda: user.notify.contains("no active pause to resume"),
                "Resume did not degrade to a notify")
    assert started == []
    assert stopped == []
    assert paused == []


async def test_row_carries_the_active_and_latest_run_ids(user, testdb,
                                                          tmp_path):
    """The row's run ids, resolved in build_rows (the body-slot template
    cannot query the DB): active_run_id is the task's newest
    result-IS-NULL run (None without a live run) and latest_run_id its
    newest Run row at all (None for a task that never ran) - together
    the View run button's target (active first, latest for ended runs)."""
    seed = _seed(testdb, tmp_path)
    never = testdb.create_task("svc-d", "user1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    rows = {r["id"]: r for r in _table_rows(user)}
    assert rows[seed["running"]]["active_run_id"] == seed["run_running"]
    # The waiting seed run is created inline, so fetch its id to pin the
    # exact resolution (not just non-None).
    waiting_run = next(r["id"] for r in testdb.list_active_runs()
                       if r["task_id"] == seed["waiting"])
    assert rows[seed["waiting"]]["active_run_id"] == waiting_run
    assert rows[seed["idle"]]["active_run_id"] is None
    # latest_run_id: the newest Run row at all - for the running and
    # waiting rows the same run as active_run_id, for the idle row its
    # finished run, for the never-run task None.
    assert rows[seed["running"]]["latest_run_id"] == seed["run_running"]
    assert rows[seed["waiting"]]["latest_run_id"] == waiting_run
    assert rows[seed["idle"]]["latest_run_id"] == seed["run_idle"]
    assert rows[never]["latest_run_id"] is None
    assert rows[never]["active_run_id"] is None


async def test_view_run_row_action_navigates_to_the_session_page(
        user, testdb, tmp_path):
    """Row View run navigates same-tab to the run's session page
    (``/runs/<run_id>``, mirroring the row-click navigation test; the
    payload id is the run id - active first, else the newest finished)."""
    seed = _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    user.find(kind=ui.table).trigger(
        "rowaction",
        {"action": "view-run", "id": seed["run_running"],
         "task": "svc-b / user1"})
    # The navigation is a background page load: allow a few extra retries.
    # The session page header ``Run <run_id>`` is the assertion target
    # (run_running has result IS NULL and no pause: it renders the
    # running state).
    await user.should_see(f"Run {seed['run_running']}", retries=10)


async def test_run_filtered_enqueues_only_enabled_tasks(user, testdb, tmp_path,
                                                        monkeypatch):
    """Toolbar Run (filtered) enqueues exactly the enabled, non-active
    tasks in the (unfiltered) set (D3.2)."""
    seed = _seed(testdb, tmp_path)
    started, stopped = [], []
    _stub_orchestrator(monkeypatch, started, stopped)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="run-filtered").click()
    await _wait(lambda: len(started) == 1,
                "Run (filtered) did not enqueue the idle task")
    # Only the enabled+idle task is enqueued; the disabled task and the
    # active task are reported in a notify, not started.
    assert started == [seed["idle"]]
    assert stopped == []
    assert user.notify.contains("Run enqueued for 1 task(s)")
    assert user.notify.contains("svc-a / user2 (disabled)")
    assert user.notify.contains("svc-b / user1 (active)")


async def test_run_filtered_respects_the_service_filter(user, testdb, tmp_path,
                                                        monkeypatch):
    """Run (filtered) only considers tasks in the filtered set (D3.2)."""
    _seed(testdb, tmp_path)
    started, stopped = [], []
    _stub_orchestrator(monkeypatch, started, stopped)
    await _login(user, testdb)
    await user.open("/")

    # svc-b holds a single task, and it is active: nothing is enqueued,
    # the task is reported as skipped, and no enqueue notify is raised.
    _set_filter(user, "service-filter", "svc-b")
    user.find(marker="run-filtered").click()
    # No task is enqueued, so no background start_run is scheduled.
    await asyncio.sleep(0.05)
    assert started == []
    assert user.notify.contains("svc-b / user1 (active)")
    assert not user.notify.contains("Run enqueued")


async def test_run_filtered_refreshes_the_table_immediately(
        user, testdb, tmp_path, monkeypatch):
    """D5/NFR-1: the toolbar Run filtered re-runs the page refresh as
    soon as the enqueued claims land - the enqueued row's status cell
    turns ``running`` without waiting for the ~2 s poll (the poll stays
    as the fallback for the Run row the runner creates after the
    claim)."""
    seed = _seed(testdb, tmp_path)
    started = []

    async def claim_start(self, task_id):
        # The production start_run claims the task (status -> running)
        # before its first await; the stub mirrors that so the immediate
        # refresh has the new state to read.
        started.append(task_id)
        testdb.set_task_status(task_id, "running")
        return True

    monkeypatch.setattr(Orchestrator, "start_run", claim_start)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="run-filtered").click()
    await _wait(lambda: started == [seed["idle"]],
                "Run (filtered) did not enqueue the idle task")
    # The handler already re-read the rows (the first poll tick is ~2 s
    # out): the enqueued task's status cell is live, and the rows that
    # were already active are unchanged.
    rows = {r["id"]: r for r in _table_rows(user)}
    assert rows[seed["idle"]]["status"] == "running"
    assert rows[seed["idle"]]["status_label"] == "running"
    assert rows[seed["idle"]]["status_color"] == "blue"
    assert rows[seed["running"]]["status_label"] == "running"
    assert rows[seed["waiting"]]["status_label"] == "paused"


async def test_toolbar_right_group_is_compact_and_ordered(user, testdb,
                                                          tmp_path):
    """Round 2 D3: the toolbar's right group is the set-consuming Run
    filtered and the filter-independent Add task, adjacent at the right
    edge after the ui.space() - both compact ``size=sm`` buttons, and
    Add task carries the text label (the icon-only tooltip is gone)."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    (run_btn,) = user.find(marker="run-filtered").elements
    (add_btn,) = user.find(marker="add-task").elements
    assert run_btn.props.get("size") == "sm"
    assert add_btn.props.get("size") == "sm"
    assert add_btn.text == "Add task"
    # Creation order pins the row order: Run filtered precedes Add task
    # (the ids are monotonic per client, as _latest relies on).
    assert run_btn.id < add_btn.id


def _latest(user, marker: str):
    """The newest element carrying the marker (D3.3).

    A closed dialog is hidden, not deleted: after a second dialog opens,
    the markers of both dialogs match, and the element with the highest
    id belongs to the newest one (ids are monotonic per client)."""
    return max(user.find(marker=marker).elements, key=lambda e: e.id)


async def test_add_task_dialog_creates_a_task(user, testdb, tmp_path, monkeypatch):
    """Toolbar Add task: the create dialog inserts the task (D3.3)."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    synced = []

    def fake_sync(self, task_id):
        synced.append(task_id)

    monkeypatch.setattr(TaskScheduler, "sync_task", fake_sync)

    user.find(marker="add-task").click()
    service = _latest(user, "task-service")
    user_input = _latest(user, "task-user")
    service.value = "svc-c"
    user_input.value = "user9"
    _latest(user, "task-date-window").value = 30
    # The recipe file is derived from the service and shown read-only;
    # the missing file is made explicit (a warning, not a block).
    await user.should_see("Recipe (shared): recipe-pw__svc-c.yaml (missing)")
    user.find(marker="task-save").click()

    rows = _table_rows(user)
    assert any(r["task"] == "svc-c / user9" for r in rows)
    task = testdb.get_task_by_service_user("svc-c", "user9")
    assert task is not None
    assert task["enabled"] == 0
    assert task["cron"] == "0 0 1 * *"
    assert task["status"] == "idle"
    assert task["date_window_days"] == 30
    # recipe_file is NULL: the runner resolves the overlay-aware path at run time.
    assert task["recipe_file"] is None
    assert task["profile_dir"].endswith("svc-c_user9")
    # Every create goes through the scheduler hook (C7.1).
    assert synced == [task["id"]]
    assert user.notify.contains("Task svc-c / user9 created")
    assert user.notify.contains("recipe-pw__svc-c.yaml is missing")


async def test_add_task_rejects_a_duplicate(user, testdb, tmp_path, monkeypatch):
    """The (service, user) UNIQUE constraint is surfaced as a notify, not
    an exception (D3.3)."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    monkeypatch.setattr(TaskScheduler, "sync_task", lambda self, task_id: None)

    for _ in range(2):
        user.find(marker="add-task").click()
        _latest(user, "task-service").value = "svc-c"
        _latest(user, "task-user").value = "user9"
        user.find(marker="task-save").click()
        # A closed dialog stays in the page layout (hidden, not deleted),
        # so the second attempt opens on a fresh page load.
        await user.open("/")

    assert len([t for t in testdb.list_tasks()
                if t["service"] == "svc-c"]) == 1
    assert user.notify.contains("Task svc-c / user9 already exists")
    assert user.notify.messages.count("Task svc-c / user9 created") == 1


async def test_add_task_rejects_an_invalid_cron(user, testdb, tmp_path):
    """A cron that does not parse is not saved (D3.3)."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="add-task").click()
    _latest(user, "task-service").value = "svc-c"
    _latest(user, "task-user").value = "user9"
    _latest(user, "task-cron").value = "not a cron"
    user.find(marker="task-save").click()

    assert testdb.get_task_by_service_user("svc-c", "user9") is None
    assert user.notify.contains("Invalid cron expression")
    assert not user.notify.contains("created")


async def test_new_task_deep_link_opens_the_create_dialog_prefilled(
        user, testdb, tmp_path, monkeypatch):
    """The ?new_task=<service> deep link (the recipe catalog's "New task"
    action, W3) opens the create dialog with the service input prefilled;
    the recipe-label auto-update reflects the prefilled service, and
    saving creates the task."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)

    synced = []

    def fake_sync(self, task_id):
        synced.append(task_id)

    monkeypatch.setattr(TaskScheduler, "sync_task", fake_sync)

    await user.open("/?new_task=svc-c")
    # The create dialog is open (the service input exists only in the
    # create dialog, never the edit one) and is prefilled.
    service = _latest(user, "task-service")
    assert service.value == "svc-c"
    # The recipe label auto-updated to the prefilled service (the file is
    # missing for svc-c, so the "(missing)" suffix shows).
    await user.should_see("Recipe (shared): recipe-pw__svc-c.yaml (missing)")

    _latest(user, "task-user").value = "user9"
    user.find(marker="task-save").click()
    task = testdb.get_task_by_service_user("svc-c", "user9")
    assert task is not None
    assert task["service"] == "svc-c"
    assert task["user"] == "user9"
    # Every create still goes through the scheduler hook (C7.1).
    assert synced == [task["id"]]
    assert user.notify.contains("Task svc-c / user9 created")


async def test_dashboard_without_new_task_param_opens_no_dialog(
        user, testdb, tmp_path):
    """Without ?new_task the dashboard renders normally and no create
    dialog is open (the deep link is opt-in, W3)."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")
    await user.should_not_see(marker="task-service")


async def test_edit_dialog_cron_and_enable_flip_the_row(user, testdb, tmp_path):
    """Row Edit: the dialog's cron + enabled toggle update the task, and
    the row's next-run cell flips from — to the live job's fire time
    (D3.3)."""
    seed = _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    tid = seed["waiting"]  # disabled, no cron
    row = next(r for r in _table_rows(user) if r["id"] == tid)
    assert row["next_run"] == "—"

    # The Edit button routes through the same rowaction CustomEvent as
    # Run now / Stop (D3.2 pattern).
    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "edit", "id": tid, "task": "svc-a / user2"})
    await user.should_see("Edit task: svc-a / user2")

    (cron,) = user.find(marker="task-cron").elements
    cron.value = "0 0 1 * *"
    user.find(marker="task-enabled").click()  # toggle off -> on
    user.find(marker="task-save").click()

    task = testdb.get_task(tid)
    assert task["enabled"] == 1
    assert task["cron"] == "0 0 1 * *"
    rows = _table_rows(user)
    row = next(r for r in rows if r["id"] == tid)
    # sync_task created the live APScheduler job: the next-run cell flips
    # from — to a parseable timestamp without waiting for the poll.
    assert row["next_run"] != "—"
    datetime.strptime(row["next_run"], "%Y-%m-%d %H:%M:%S")
    assert user.notify.contains("Task svc-a / user2 updated")


async def test_add_task_dialog_mode_defaults_auto_and_manual_toggle_reveals_start_url(
        user, testdb, tmp_path):
    """Create dialog (manual task mode, 5b): the Mode select defaults to
    auto and the Start URL input is hidden; switching to manual reveals
    the input and switches the recipe label to the "not required" text;
    switching back hides the input and restores the auto label."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="add-task").click()
    service = _latest(user, "task-service")
    mode = _latest(user, "task-mode")
    (recipe,) = user.find(marker="task-recipe").elements

    # Default: auto mode, the Start URL input is hidden, no service ->
    # no recipe state yet.
    assert mode.value == "auto"
    await user.should_not_see(marker="task-start-url")
    assert recipe.text == "Recipe (shared): —"

    service.value = "svc-e"
    assert recipe.text == "Recipe (shared): recipe-pw__svc-e.yaml (missing)"

    mode.value = "manual"
    await user.should_see(marker="task-start-url")
    (start_url,) = user.find(marker="task-start-url").elements
    assert start_url.value == ""
    assert recipe.text == (
        "Recipe (shared): recipe-pw__svc-e.yaml "
        "(not required for manual mode)")

    mode.value = "auto"
    await user.should_not_see(marker="task-start-url")
    assert recipe.text == "Recipe (shared): recipe-pw__svc-e.yaml (missing)"


async def test_add_task_dialog_manual_persists_mode_start_url_and_skips_the_recipe_warning(
        user, testdb, tmp_path, monkeypatch):
    """Create dialog (5b): saving a manual task persists ``mode`` +
    ``start_url`` and suppresses the missing-recipe warning; an auto
    task for a recipe-less service still warns (the warning stays
    auto-only)."""
    _seed(testdb, tmp_path)
    await _login(user, testdb)
    await user.open("/")

    monkeypatch.setattr(TaskScheduler, "sync_task", lambda self, task_id: None)

    user.find(marker="add-task").click()
    _latest(user, "task-service").value = "svc-e"
    _latest(user, "task-user").value = "user1"
    _latest(user, "task-mode").value = "manual"
    _latest(user, "task-start-url").value = "https://portal.example/start"
    user.find(marker="task-save").click()

    task = testdb.get_task_by_service_user("svc-e", "user1")
    assert task is not None
    assert task["mode"] == "manual"
    assert task["start_url"] == "https://portal.example/start"
    assert user.notify.contains("Task svc-e / user1 created")
    # Manual mode needs no recipe: the missing-recipe warning is auto-only.
    assert not user.notify.contains("is missing")

    # A closed dialog stays in the page layout (hidden, not deleted), so
    # the auto attempt opens on a fresh page load.
    await user.open("/")
    user.find(marker="add-task").click()
    _latest(user, "task-service").value = "svc-f"
    _latest(user, "task-user").value = "user1"
    user.find(marker="task-save").click()

    task = testdb.get_task_by_service_user("svc-f", "user1")
    assert task is not None
    assert task["mode"] == "auto"
    assert task["start_url"] is None
    assert user.notify.contains("Task svc-f / user1 created")
    assert user.notify.contains("recipe-pw__svc-f.yaml is missing")


async def test_edit_dialog_pre_fills_mode_and_start_url_and_persists_the_change(
        user, testdb, tmp_path):
    """Edit dialog (5b): a manual task's mode + start URL are pre-filled
    (the Start URL input visible in manual mode); switching to auto and
    clearing the URL persists via ``update_task`` (start_url -> NULL)."""
    _seed(testdb, tmp_path)
    manual = testdb.create_task(
        "svc-e", "user1", enabled=True, cron="0 0 1 * *",
        mode="manual", start_url="https://portal.example/start")
    await _login(user, testdb)
    await user.open("/")

    user.find(kind=ui.table).trigger(
        "rowaction",
        {"action": "edit", "id": manual, "task": "svc-e / user1"})
    await user.should_see("Edit task: svc-e / user1")

    mode = _latest(user, "task-mode")
    start_url = _latest(user, "task-start-url")
    (recipe,) = user.find(marker="task-recipe").elements
    assert mode.value == "manual"
    assert start_url.value == "https://portal.example/start"
    assert start_url.visible is True
    assert recipe.text == (
        "Recipe (shared): recipe-pw__svc-e.yaml "
        "(not required for manual mode)")

    mode.value = "auto"
    start_url.value = ""
    user.find(marker="task-save").click()

    task = testdb.get_task(manual)
    assert task["mode"] == "auto"
    assert task["start_url"] is None
    assert user.notify.contains("Task svc-e / user1 updated")


async def test_edit_dialog_switches_an_auto_task_to_manual_with_a_start_url(
        user, testdb, tmp_path):
    """Edit dialog (5b): the inverse direction — an auto task (Start URL
    hidden, empty) switched to manual reveals the input; saving persists
    ``mode`` + ``start_url`` via ``update_task``."""
    _seed(testdb, tmp_path)
    auto = testdb.create_task("svc-f", "user1", enabled=True,
                              cron="0 0 1 * *")
    await _login(user, testdb)
    await user.open("/")

    user.find(kind=ui.table).trigger(
        "rowaction",
        {"action": "edit", "id": auto, "task": "svc-f / user1"})
    await user.should_see("Edit task: svc-f / user1")

    mode = _latest(user, "task-mode")
    assert mode.value == "auto"
    await user.should_not_see(marker="task-start-url")

    mode.value = "manual"
    await user.should_see(marker="task-start-url")
    (start_url,) = user.find(marker="task-start-url").elements
    assert start_url.value == ""
    start_url.value = "https://portal.example/other"
    user.find(marker="task-save").click()

    task = testdb.get_task(auto)
    assert task["mode"] == "manual"
    assert task["start_url"] == "https://portal.example/other"
    assert user.notify.contains("Task svc-f / user1 updated")


async def test_manual_rows_carry_the_badge_flag_and_the_session_status_label(
        user, testdb, tmp_path):
    """Manual task mode (5c): the row's ``manual`` flag feeds the body
    slot's teal **Manual** badge, and a waiting manual run's
    ``status_label`` reads **Session** (the status badge's text - a
    live session, not a stuck pause) while an auto waiting row reads
    ``paused`` and an idle manual row reads ``idle`` (the health-based
    badge, UI redesign); the rows keep their service/user position
    (the standing constraint)."""
    _seed(testdb, tmp_path)
    manual_waiting = testdb.create_task(
        "svc-a", "user3", enabled=False, mode="manual")
    testdb.update_run(testdb.create_run(manual_waiting),
                      pause_reason="manual")
    testdb.set_task_status(manual_waiting, "waiting")
    testdb.create_task("svc-b", "user2", enabled=True,
                       cron="0 0 1 * *", mode="manual")
    await _login(user, testdb)
    await user.open("/")

    rows = _table_rows(user)
    # The waiting manual row keeps its service/user position: it does
    # not jump to the top of the table.
    assert [r["task"] for r in rows] == [
        "svc-a / user1", "svc-a / user2", "svc-a / user3", "svc-b / user1",
        "svc-b / user2"]
    by_task = {r["task"]: r for r in rows}
    # The waiting manual run: the flag is set and the status label
    # reads Session.
    mrow = by_task["svc-a / user3"]
    assert mrow["status"] == "waiting"
    assert (mrow["status_label"], mrow["status_color"]) \
        == ("Session", "orange")
    assert mrow["manual"] is True
    # The auto waiting seed row reads "paused" (the Session label is
    # manual-only).
    arow = by_task["svc-a / user2"]
    assert arow["status"] == "waiting"
    assert (arow["status_label"], arow["status_color"]) \
        == ("paused", "orange")
    assert arow["manual"] is False
    # An idle manual row carries the flag but keeps the resting health
    # label (Session is the waiting state's label, not the mode's).
    irow = by_task["svc-b / user2"]
    assert irow["manual"] is True
    assert irow["status"] == "idle"
    assert (irow["status_label"], irow["status_color"]) == ("idle", "grey")
    # The resting auto rows show the newest run's result (UI redesign):
    # the idle seed row's finished run reads ok, the running seed row
    # the live state; the auto rows never carry the flag.
    assert by_task["svc-a / user1"]["manual"] is False
    assert by_task["svc-a / user1"]["status_label"] == "ok"
    assert by_task["svc-a / user1"]["status_color"] == "green"
    assert (by_task["svc-b / user1"]["status_label"],
            by_task["svc-b / user1"]["status_color"]) == ("running", "blue")
    assert by_task["svc-b / user1"]["manual"] is False


# ---- Check setup (re-plan C4, O4) ------------------------------------------

VAULT_URL = "http://192.168.1.20:6100"


def _stub_vault_unlocked(monkeypatch) -> tuple[list, list]:
    """The O4 stub pair: one unlocked status check for all tasks, and a
    per-task ``vault_item_check`` that records the (service, status) it
    was called with. Returns ``(item_calls, status_calls)``."""
    status_calls = []
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url, deadline=None:
            status_calls.append(url) or (True, "unlocked"))
    item_calls = []

    def fake_check(api_url, service, user, status=None, deadline=None):
        item_calls.append((service, status))
        if service == "svc-a":
            return {"state": "ok", "match_count": 1}
        if service == "svc-b":
            return {"state": "missing", "match_count": 0}
        return {"state": "multiple", "match_count": 2}

    monkeypatch.setattr(sc, "vault_item_check", fake_check)
    return item_calls, status_calls


def _stub_catalog(monkeypatch, entries=(), error=None) -> list:
    """A deterministic ``catalog.fetch_index_full`` for the check (the
    real fetch is impossible in the suite - the conftest socket guard
    allows loopback only). Returns the list of requested URLs."""
    calls = []

    def fake(url, timeout=10, deadline=None):
        calls.append(url)
        return list(entries), error, "2026-12-10T08:00:00+00:00", False

    monkeypatch.setattr(catalog, "fetch_index_full", fake)
    return calls


def _marker_absent(user, marker: str) -> bool:
    """True once no visible element carries ``marker`` (``user.find``
    raises for an absent element)."""
    try:
        user.find(marker=marker)
        return False
    except AssertionError:
        return True


async def _wait_setup(user) -> None:
    """Poll until the setup check panel appeared (opened by the
    header's System pill): the handler is async (the checks run in a
    worker thread), so the test yields control until the dialog
    lands."""
    def ready() -> bool:
        try:
            user.find(marker="setup-vault")
            return True
        except AssertionError:
            return False
    await _wait(ready, "the setup check panel did not appear")


def test_setup_panel_state_words():
    """The panel's state vocabulary (O4): the daemon lines and the
    per-task cells carry the same actionable words the wizard's Tasks
    step uses (O1), plus the recipe/login states."""
    assert setup_vault_line("unlocked") == \
        ("Vault: reachable and unlocked", "text-emerald-400")
    assert setup_vault_line("locked") == \
        ("Vault: locked — unlock it in Vaultwarden", "text-amber-300")
    assert setup_vault_line("unreachable") == \
        ("Vault: unreachable — the status check failed", "text-rose-400")
    assert setup_vault_line("not configured") == \
        ("Vault: no API URL configured — set it in Settings",
         "text-rose-400")

    assert setup_catalog_line(
        {"state": "ok", "count": 3, "error": None}) == \
        ("Catalog: reachable — 3 recipes", "text-emerald-400")
    assert setup_catalog_line(
        {"state": "disabled", "count": None, "error": None}) == \
        ("Catalog: disabled in Settings", "text-slate-400")
    assert setup_catalog_line(
        {"state": "unavailable", "count": None,
         "error": "fetch failed: HTTP 500"}) == \
        ("Catalog: unavailable (fetch failed: HTTP 500)", "text-rose-400")

    row = {"service": "svc-x", "user": "u1"}
    assert setup_vault_cell({**row, "vault": "ok", "match_count": 1}) \
        == ("vault item OK", "text-emerald-400")
    assert setup_vault_cell(
        {**row, "vault": "missing", "match_count": 0}) == \
        ("no vault item: create one named exactly 'svc-x u1'",
         "text-amber-300")
    assert setup_vault_cell(
        {**row, "vault": "multiple", "match_count": 2}) == \
        ("2 vault items match 'svc-x u1': rename so exactly one exists",
         "text-amber-300")
    assert setup_vault_cell(
        {**row, "vault": "locked", "match_count": None}) == \
        ("vault locked: unlock it in Vaultwarden", "text-amber-300")
    assert setup_vault_cell(
        {**row, "vault": "unreachable", "match_count": None}) == \
        ("vault unreachable: check the URL in Settings", "text-rose-400")
    assert setup_vault_cell(
        {**row, "vault": "not configured", "match_count": None}) == \
        ("vault not configured (Settings)", "text-rose-400")

    assert setup_recipe_cell({"recipe": "present"}) == \
        ("recipe present", "text-emerald-400")
    assert setup_recipe_cell({"recipe": "missing"}) == \
        ("recipe missing", "text-amber-300")
    assert setup_recipe_cell({"recipe": "manual"}) == \
        ("manual task: no recipe needed", "text-slate-400")

    assert setup_login_cell({"login": "blocked"}) == \
        ("login blocked", "text-rose-400")
    assert setup_login_cell({"login": "pending"}) == \
        ("login pending", "text-amber-300")
    assert setup_login_cell({"login": "ok"}) == \
        ("login ok", "text-emerald-400")


def test_run_setup_check_shapes_the_result(tmp_path, monkeypatch):
    """``run_setup_check`` (O4): one status check feeds every item
    check (the result is passed through, not re-fetched), the recipe
    cell follows the auto-only rule, and the login cell maps the
    task's budget columns."""
    db = Database(path=tmp_path / "bc.db")
    try:
        monkeypatch.setenv("BW_API_URL", VAULT_URL)
        monkeypatch.delenv("BW_API_HOST", raising=False)
        status_calls = []
        monkeypatch.setattr(
            sc, "bitwarden_api_check_status",
            lambda url: status_calls.append(url) or (True, "unlocked"))
        item_calls = []
        monkeypatch.setattr(
            sc, "vault_item_check",
            lambda api_url, service, user, status=None:
                item_calls.append((service, status))
                or {"state": "ok", "match_count": 1})
        _stub_catalog(monkeypatch, entries=[{"service": "a"},
                                            {"service": "b"}])
        recipe = tmp_path / "r.yaml"
        recipe.write_text("services: []\n", encoding="utf-8")
        monkeypatch.setattr(sc, "resolve_recipe_path",
                            lambda stored, service: str(recipe))
        auto = db.create_task("cs-ag", "u1", enabled=True)
        manual = db.create_task("cs-agm", "u1", enabled=True,
                                mode="manual")
        db.conn.execute(
            "UPDATE Task SET login_pending_run_id=? WHERE id=?",
            (1, manual))
        db.conn.commit()

        result = run_setup_check(db)

        assert status_calls == [VAULT_URL]
        assert [c[0] for c in item_calls] == ["cs-ag", "cs-agm"]
        assert all(c[1] == (True, "unlocked") for c in item_calls)
        assert result["vault"] == "unlocked"
        assert result["catalog"] == {"state": "ok", "count": 2,
                                     "error": None}
        by_id = {row["id"]: row for row in result["tasks"]}
        assert by_id[auto]["recipe"] == "present"
        assert by_id[auto]["login"] == "ok"
        assert by_id[manual]["recipe"] == "manual"
        assert by_id[manual]["login"] == "pending"
    finally:
        db.close()


def test_run_setup_check_uses_yily_and_reports_deterministic_names(
        tmp_path, monkeypatch):
    db = Database(path=tmp_path / "bc-yily.db")
    task_id = db.create_task("Bank", "Alice", enabled=True)
    names = ["BC_SYNTHETIC_USERNAME", "BC_SYNTHETIC_PASSWORD"]
    checks = []
    monkeypatch.setattr(sc.secret_store, "provider", lambda _db: "yily")
    monkeypatch.setattr(sc.secret_store, "configured", lambda _db: True)
    monkeypatch.setattr(sc.secret_store, "status",
                        lambda _db, deadline=None: (True, "unlocked"))

    def task_check(_db, service, user, status=None, deadline=None):
        checks.append((service, user, status))
        return {"state": "missing", "match_count": 0,
                "missing_names": names}

    monkeypatch.setattr(sc.secret_store, "task_check", task_check)
    _stub_catalog(monkeypatch, entries=[])
    try:
        result = run_setup_check(db)
        row = result["tasks"][0]
        assert result["provider"] == "yily"
        assert result["vault"] == "unlocked"
        assert row["id"] == task_id
        assert row["provider"] == "yily"
        assert row["missing_names"] == names
        assert setup_vault_cell(row)[0] == \
            "missing: create BC_SYNTHETIC_USERNAME, BC_SYNTHETIC_PASSWORD"
        assert checks == [("Bank", "Alice", (True, "unlocked"))]
    finally:
        db.close()


def test_run_setup_check_deadline_bounds_the_network_parts(tmp_path,
                                                           monkeypatch):
    """The deadline bound (D2c): with a near deadline and a stub that
    sleeps ~1 s per call, the check returns quickly - only the in-flight
    status call runs, the catalog fetch and the per-task item searches
    are skipped past the deadline, the vault degrades to "unreachable"
    and the catalog to "unavailable (check timed out)" (no hang)."""
    db = Database(path=tmp_path / "bc.db")
    try:
        monkeypatch.setenv("BW_API_URL", VAULT_URL)
        monkeypatch.delenv("BW_API_HOST", raising=False)

        def slow_status(url, deadline=None):
            time.sleep(1.0)
            raise VaultAPIError("connection failed")

        monkeypatch.setattr(sc, "bitwarden_api_check_status", slow_status)
        item_calls = []

        def slow_item(api_url, service, user, status=None, deadline=None):
            item_calls.append(service)
            time.sleep(1.0)
            return {"state": "ok", "match_count": 1}

        monkeypatch.setattr(sc, "vault_item_check", slow_item)
        catalog_calls = []

        def slow_catalog(url, timeout=10, deadline=None):
            catalog_calls.append(url)
            time.sleep(1.0)
            return [], "fetch failed: hang", None, False

        monkeypatch.setattr(catalog, "fetch_index_full", slow_catalog)
        db.create_task("cs-dl-1", "u1", enabled=True)
        db.create_task("cs-dl-2", "u1", enabled=True)

        start = time.monotonic()
        result = run_setup_check(db, deadline=start + 0.5)
        elapsed = time.monotonic() - start

        # One in-flight status call (~1 s) is all that runs: unbounded,
        # the catalog fetch and the two item searches would add ~3 s.
        assert elapsed < 2.0
        assert result["vault"] == "unreachable"
        assert result["catalog"] == \
            {"state": "unavailable", "count": None,
             "error": "check timed out"}
        assert catalog_calls == []
        assert item_calls == []
        for row in result["tasks"]:
            assert row["vault"] == "unreachable"
            assert row["match_count"] is None
    finally:
        db.close()


async def test_check_setup_renders_the_aggregated_states(user, testdb,
                                                          tmp_path,
                                                          monkeypatch):
    """Unlocked vault: two passes (the page-load kick + the click),
    each doing one status check for all tasks, then one item check per
    task carrying the pre-checked status; the panel shows the daemon
    lines and the per-task vault/recipe/login cells."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    item_calls, status_calls = _stub_vault_unlocked(monkeypatch)
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("services: []\n", encoding="utf-8")

    def fake_recipe_path(stored, service):
        return (str(recipe) if service == "svc-a"
                else str(tmp_path / "nope.yaml"))

    monkeypatch.setattr(sc, "resolve_recipe_path", fake_recipe_path)
    ok_id = testdb.create_task("svc-a", "u1", enabled=True)
    missing_id = testdb.create_task("svc-b", "u1", enabled=True)
    multi_id = testdb.create_task("svc-c", "u1", enabled=True)
    blocked_id = testdb.create_task("svc-d", "u1", enabled=True)
    testdb.conn.execute("UPDATE Task SET login_locked=1 WHERE id=?",
                        (blocked_id,))
    testdb.conn.commit()
    await _login(user, testdb)
    await user.open("/")

    # The page-load wiring kicked a background pass (the conftest reset
    # the cache): wait for it to settle before the click, otherwise the
    # click hits skip-if-busy and the in-flight load pass consumes the
    # dirty flag, collapsing two passes into one.
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the load-time pass did not settle")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    # The panel opened immediately with the load-pass result (markers
    # present), so _wait_setup returned early: wait for the click pass
    # to complete before the count assertions.
    await _wait(lambda: len(status_calls) == 2 and len(item_calls) == 8,
                "the click pass did not complete")

    assert status_calls == [VAULT_URL, VAULT_URL]
    assert [c[0] for c in item_calls] == \
        ["svc-a", "svc-b", "svc-c", "svc-d"] * 2
    assert all(c[1] == (True, "unlocked") for c in item_calls)
    (vault,) = user.find(marker="setup-vault").elements
    assert vault.text == "Vault: reachable and unlocked"
    (catalog_line,) = user.find(marker="setup-catalog").elements
    assert catalog_line.text == "Catalog: reachable — 1 recipes"
    (ok,) = user.find(marker=f"setup-vault-{ok_id}").elements
    assert ok.text == "vault item OK"
    (miss,) = user.find(marker=f"setup-vault-{missing_id}").elements
    assert miss.text == \
        "no vault item: create one named exactly 'svc-b u1'"
    (multi,) = user.find(marker=f"setup-vault-{multi_id}").elements
    assert multi.text == \
        "2 vault items match 'svc-c u1': rename so exactly one exists"
    (present,) = user.find(marker=f"setup-recipe-{ok_id}").elements
    assert present.text == "recipe present"
    (no_recipe,) = user.find(
        marker=f"setup-recipe-{missing_id}").elements
    assert no_recipe.text == "recipe missing"
    (login_ok,) = user.find(marker=f"setup-login-{ok_id}").elements
    assert login_ok.text == "login ok"
    (login_blocked,) = user.find(
        marker=f"setup-login-{blocked_id}").elements
    assert login_blocked.text == "login blocked"


async def test_check_setup_locked_marks_every_task(user, testdb,
                                                   monkeypatch):
    """A locked vault: one status check, no item searches, every task
    row reads locked, and the catalog line reports the failed fetch
    (the soft-failure mix)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    monkeypatch.setattr(sc, "bitwarden_api_check_status",
                        lambda url, deadline=None: (True, "locked"))
    item_calls = []
    monkeypatch.setattr(sc, "vault_item_check",
                        lambda *a, **k: item_calls.append(a) or None)
    _stub_catalog(monkeypatch, error="fetch failed: HTTP 404")
    first = testdb.create_task("cs-ld-a", "u1", enabled=True)
    second = testdb.create_task("cs-ld-b", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    assert item_calls == []
    (vault,) = user.find(marker="setup-vault").elements
    assert vault.text == "Vault: locked — unlock it in Vaultwarden"
    for task_id in (first, second):
        (label,) = user.find(marker=f"setup-vault-{task_id}").elements
        assert label.text == "vault locked: unlock it in Vaultwarden"
    (catalog_line,) = user.find(marker="setup-catalog").elements
    assert catalog_line.text == \
        "Catalog: unavailable (fetch failed: HTTP 404)"


async def test_check_setup_without_a_vault_url_is_soft(user, testdb,
                                                       monkeypatch):
    """No effective vault URL: the check reports without touching the
    vault; the panel shows the not-configured states."""
    monkeypatch.delenv("BW_API_URL", raising=False)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls = []
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url: status_calls.append(url) or (True, "unlocked"))
    _stub_catalog(monkeypatch, error="fetch failed: HTTP 404")
    task_id = testdb.create_task("cs-nv", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    assert status_calls == []
    (vault,) = user.find(marker="setup-vault").elements
    assert "no API URL configured" in vault.text
    (label,) = user.find(marker=f"setup-vault-{task_id}").elements
    assert label.text == "vault not configured (Settings)"


async def test_check_setup_unreachable_vault(user, testdb, monkeypatch):
    """A failed status check: the line and every row read unreachable
    (the failure mode to avoid: no "item missing" while the vault is
    down)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)

    def boom(url, deadline=None):
        raise VaultAPIError("connection failed")

    monkeypatch.setattr(sc, "bitwarden_api_check_status", boom)
    item_calls = []
    monkeypatch.setattr(sc, "vault_item_check",
                        lambda *a, **k: item_calls.append(a) or None)
    _stub_catalog(monkeypatch, error="fetch failed: HTTP 404")
    task_id = testdb.create_task("cs-un", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    assert item_calls == []
    (vault,) = user.find(marker="setup-vault").elements
    assert "unreachable" in vault.text
    (label,) = user.find(marker=f"setup-vault-{task_id}").elements
    assert "unreachable" in label.text


async def test_check_setup_disabled_catalog_and_manual_task(user, testdb,
                                                            monkeypatch):
    """A disabled catalog reads disabled (no fetch at all); a manual
    task's recipe cell is the no-recipe-needed state (the auto-only
    rule)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    _stub_vault_unlocked(monkeypatch)
    fetch_calls = _stub_catalog(monkeypatch, error="fetch failed: HTTP 404")
    testdb.set_setting("recipe_catalog_enabled", "0")
    manual_id = testdb.create_task("cs-manual", "u1", enabled=True,
                                    mode="manual")
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    assert fetch_calls == []
    (catalog_line,) = user.find(marker="setup-catalog").elements
    assert catalog_line.text == "Catalog: disabled in Settings"
    (recipe,) = user.find(marker=f"setup-recipe-{manual_id}").elements
    assert recipe.text == "manual task: no recipe needed"


async def test_check_setup_is_system_wide(user, testdb, monkeypatch):
    """The pill checks ALL tasks: the dashboard's row filters do not
    narrow the check (the old filtered-set scoping went with the
    toolbar button)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls = []
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url, deadline=None:
            status_calls.append(url) or (True, "unlocked"))
    item_calls = []
    monkeypatch.setattr(
        sc, "vault_item_check",
        lambda api_url, service, user, status=None, deadline=None:
            item_calls.append(service)
            or {"state": "ok", "match_count": 1})
    _stub_catalog(monkeypatch, error="fetch failed: HTTP 404")
    keep = testdb.create_task("cs-f-keep", "u1", enabled=True)
    drop = testdb.create_task("cs-f-drop", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    # Settle the page-load pass before the click (the same skip-if-busy
    # collapse as the aggregated-states test).
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the load-time pass did not settle")

    _set_filter(user, "service-filter", "cs-f-keep")
    user.find(marker="system-pill").click()
    await _wait_setup(user)

    # Two full passes (load + click): every task is checked, not just
    # the filtered row set - each service appears twice.
    await _wait(lambda: len(item_calls) == 4,
                "the click pass did not complete")
    assert sorted(item_calls) == \
        ["cs-f-drop", "cs-f-drop", "cs-f-keep", "cs-f-keep"]
    assert not _marker_absent(user, f"setup-vault-{keep}")
    assert not _marker_absent(user, f"setup-vault-{drop}")


async def test_check_setup_no_tasks(user, testdb, monkeypatch):
    """No tasks at all: the panel still renders the daemon lines plus
    the no-tasks state (the check is system-wide, so there is no
    filtered-set variant of it)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    _stub_vault_unlocked(monkeypatch)
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    (label,) = user.find(marker="setup-no-tasks").elements
    assert label.text == "No tasks"


async def test_check_setup_restores_the_environment(user, testdb,
                                                    monkeypatch):
    """The effective (url, host) pair is exported for the check only;
    the previous process values come back afterwards."""
    monkeypatch.setenv("BW_API_URL", "http://env:6100")
    monkeypatch.setenv("BW_API_HOST", "env-host")
    testdb.set_setting("vault_api_url", VAULT_URL)
    testdb.set_setting("vault_api_host", "saved-host")
    status_calls = []
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url, deadline=None:
            status_calls.append(url) or (True, "unlocked"))
    monkeypatch.setattr(
        sc, "vault_item_check",
        lambda *a, **k: {"state": "ok", "match_count": 1})
    _stub_catalog(monkeypatch, error="fetch failed: HTTP 404")
    testdb.create_task("cs-env", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    # Settle the page-load pass before the click: the two passes' env
    # swaps (load + click) are serialized by env_lock.
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the load-time pass did not settle")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    # Wait until both passes' env swaps have finished (each pass
    # restores the previous values before its in_flight flag clears).
    await _wait(lambda: len(status_calls) == 2 and not sc.in_flight,
                "the click pass did not complete")

    assert os.environ["BW_API_URL"] == "http://env:6100"
    assert os.environ["BW_API_HOST"] == "env-host"


async def test_system_pill_transitions_to_the_check_summary(
        user, testdb, tmp_path, monkeypatch):
    """The header's System pill (round 2, D2b): the page-load pass
    settles the pill to green ``System OK`` before any click, a click
    opens the panel immediately with that summary, and the second
    click's pass updates the pill to amber ``N issues`` while the open
    panel is re-rendered (no reopen needed)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls = []
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url, deadline=None:
            status_calls.append(url) or (True, "unlocked"))
    monkeypatch.setattr(
        sc, "vault_item_check",
        lambda *a, **k: {"state": "ok", "match_count": 1})
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("services: []\n", encoding="utf-8")
    monkeypatch.setattr(sc, "resolve_recipe_path",
                        lambda stored, service: str(recipe))
    testdb.create_task("sp-ok", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    (pill,) = user.find(marker="system-pill").elements
    (pill_label,) = user.find(marker="system-pill-label").elements

    # The cache is empty at page load, so the load-time wiring kicked a
    # background pass; the all-OK stubs settle the pill to green
    # "System OK" before any click.
    await _wait(lambda: pill_label.text == "System OK",
                "the load-time pass did not settle the pill")
    assert "text-emerald-400" in " ".join(pill.classes)

    # The click opens the panel immediately with the load-pass summary
    # (no placeholder, no network wait) and kicks a second pass.
    user.find(marker="system-pill").click()
    await _wait_setup(user)
    assert pill_label.text == "System OK"
    assert "text-emerald-400" in " ".join(pill.classes)

    # Let that pass settle before the next change: while it is in
    # flight, the second click's re-check would hit skip-if-busy and
    # the in-flight pass (already all OK) would consume the dirty flag
    # without a follow-up pass.
    await _wait(lambda: not sc.in_flight,
                "the first click's pass did not settle")

    # A blocked login plus a missing recipe make the next check amber.
    bad_id = testdb.create_task("sp-bad", "u1", enabled=True)
    testdb.conn.execute("UPDATE Task SET login_locked=1 WHERE id=?",
                        (bad_id,))
    testdb.conn.commit()
    monkeypatch.setattr(
        sc, "resolve_recipe_path",
        lambda stored, service: str(recipe) if service == "sp-ok"
        else str(tmp_path / "nope.yaml"))
    user.find(marker="system-pill").click()
    # The first panel's markers are still present, so _wait_setup would
    # return before this second check lands. Wait on the pass call
    # count, not the pill label: the poll's local refresh (round 2
    # D2b) can already have turned the pill amber before this click,
    # and only the network pass re-renders the open panel's vault cell
    # with the pass's item state (the assertion below).
    await _wait(lambda: len(status_calls) == 3 and not sc.in_flight,
                "the second check's pass did not settle")
    assert pill_label.text == "2 issues"
    assert "text-amber-400" in " ".join(pill.classes)
    # The open panel was re-rendered by the second pass's completion
    # (no reopen): the new task's vault cell carries the pass's item
    # state instead of the cache-fallback text it had at the immediate
    # open, and its login cell shows the DB-derived block state.
    (bad_vault,) = user.find(marker=f"setup-vault-{bad_id}").elements
    assert bad_vault.text == "vault item OK"
    (bad_login,) = user.find(marker=f"setup-login-{bad_id}").elements
    assert bad_login.text == "login blocked"


async def test_setup_panel_sits_on_an_opaque_card_surface(
        user, testdb, tmp_path, monkeypatch):
    """Round 3: the System panel's content renders on an opaque
    ``ui.card`` (a dialog has no surface of its own) - exactly one
    card inside the ``setup-dialog`` marker, with the result rows
    inside it; a bare column would show the page through the text."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    _stub_vault_unlocked(monkeypatch)
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("services: []\n", encoding="utf-8")
    monkeypatch.setattr(sc, "resolve_recipe_path",
                        lambda stored, service: str(recipe))
    testdb.create_task("sp-card", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    with user.scope(marker="setup-dialog"):
        cards = user.find(kind=ui.card).elements
        assert len(cards) == 1
        (vault,) = user.find(marker="setup-vault").elements


async def test_setup_panel_sync_vault_button(user, testdb, monkeypatch):
    """The System panel's **Sync vault** button (vault-sync plan): it
    kicks the shared ``request_sync`` worker (patched here), disables
    the button while the sync runs and reports the bounded outcome
    beside it (``Syncing vault…`` → ``Vault synced HH:MM:SS``); the
    requested re-check carries the panel's own updater (the in-place
    re-render path, not ``None``), and the sync row keeps the same
    button instance across the panel's content swaps (it lives on the
    card, above the swapped column)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    _stub_vault_unlocked(monkeypatch)
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])

    sync_calls = []

    def fake_request_sync(d, on_sync=None, on_recheck=None):
        sync_calls.append({"db": d, "on_recheck": on_recheck})

        def deliver():
            time.sleep(0.1)
            on_sync({"state": "ok", "title": "Syncing complete."})

        threading.Thread(target=deliver, daemon=True).start()

    monkeypatch.setattr(ui_layout, "request_sync", fake_request_sync)

    testdb.create_task("sp-sync", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")
    await _wait(lambda: not sc.in_flight,
                "the load-time pass did not settle")

    user.find(marker="system-pill").click()
    await _wait_setup(user)

    (btn,) = user.find(marker="setup-sync-btn").elements
    (status,) = user.find(marker="setup-sync-status").elements

    # The click handler runs inline (a sync handler): the button is
    # disabled and the status armed before the (fake) worker delivers.
    user.find(marker="setup-sync-btn").click()
    assert btn.enabled is False
    assert status.text == "Syncing vault…"

    await _wait(lambda: status.text.startswith("Vault synced"),
                "the sync outcome did not land on the status label")
    assert btn.enabled is True
    assert "text-emerald-400" in " ".join(status.classes)

    # The requested re-check carries the panel's own updater; the
    # handler passes the page's own connection (same file as the
    # fixture's connection, a different object).
    assert len(sync_calls) == 1
    assert sync_calls[0]["db"].path == os.environ["BC_UI_TEST_DB"]
    assert sync_calls[0]["on_recheck"] is not None

    # The sync row is part of the card, not the swapped content column:
    # the same button instance answers the marker.
    assert user.find(marker="setup-sync-btn").elements == {btn}


async def test_system_pill_carries_the_centered_flex_classes(
        user, testdb, monkeypatch):
    """D2a: the System pill keeps ``flex items-center`` both in its
    initial classes and in the ``classes(replace=...)`` after a check,
    so its height matches the Daemon pill instead of stacking the dot
    and the label vertically."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    _stub_vault_unlocked(monkeypatch)
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    await _login(user, testdb)
    await user.open("/")

    (pill,) = user.find(marker="system-pill").elements
    assert "flex items-center" in " ".join(pill.classes)

    user.find(marker="system-pill").click()
    await _wait_setup(user)
    assert "flex items-center" in " ".join(pill.classes)


def _gated_second_status(monkeypatch) -> tuple[list, threading.Event]:
    """A ``bitwarden_api_check_status`` stub that runs the first call
    (the load pass) free and holds the second (the first click's
    re-check) on a gate: the click pass's in-place re-render is
    therefore fully under the test's control (the round 2 D2 fix
    tests drain it before observing the poll / a re-click)."""
    status_calls = []
    gate = threading.Event()

    def gated_status(url, deadline=None):
        status_calls.append(url)
        if len(status_calls) == 2:
            gate.wait()
        return (True, "unlocked")

    monkeypatch.setattr(sc, "bitwarden_api_check_status", gated_status)
    return status_calls, gate


async def test_setup_panel_poll_does_not_rerender_unchanged_content(
        user, testdb, monkeypatch):
    """Round 2 D2 fix (poll): while the panel is open and the content
    signature is unchanged, the ~2 s dashboard poll's local refresh
    re-renders nothing - the persistent dialog and the vault row stay
    the same element instances across the poll (no flash)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls, gate = _gated_second_status(monkeypatch)
    monkeypatch.setattr(
        sc, "vault_item_check",
        lambda *a, **k: {"state": "ok", "match_count": 1})
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    testdb.create_task("d2-poll", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    # The load pass settles the cache (one status call).
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the load pass did not settle")

    # The click opens the panel immediately and kicks the gated click
    # pass (held, so its re-render cannot race the capture below).
    user.find(marker="system-pill").click()
    await _wait_setup(user)
    (dialog,) = user.find(marker="setup-dialog").elements
    (vault,) = user.find(marker="setup-vault").elements

    # Release the click pass: its completion re-renders the open panel
    # in place (checked_at_wall advances the signature). Wait for that
    # re-render to land, then capture the stable elements.
    gate.set()
    await _wait(lambda: len(status_calls) == 2 and not sc.in_flight,
                "the click pass did not settle")
    await _wait(lambda: user.find(marker="setup-vault").elements != {vault},
                "the click pass's in-place re-render did not land")
    (dialog,) = user.find(marker="setup-dialog").elements
    (vault,) = user.find(marker="setup-vault").elements

    # REFRESH_INTERVAL plus margin: the dashboard poll fires and its
    # local refresh recomputes an identical content signature, so it
    # re-renders nothing - the same instances survive.
    await asyncio.sleep(REFRESH_INTERVAL + 1.0)
    assert user.find(marker="setup-dialog").elements == {dialog}
    assert user.find(marker="setup-vault").elements == {vault}


async def test_setup_panel_second_click_reuses_the_dialog(
        user, testdb, monkeypatch):
    """Round 2 D2 fix (re-click): a second pill click with unchanged
    content reuses the one persistent dialog (open() on the open
    dialog is a no-op): exactly one ``setup-dialog`` (the same
    instance) and one ``setup-vault`` row at all times - no
    close/delete/recreate, no duplicates."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls, gate = _gated_second_status(monkeypatch)
    monkeypatch.setattr(
        sc, "vault_item_check",
        lambda *a, **k: {"state": "ok", "match_count": 1})
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    testdb.create_task("d2-reuse", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    # The load pass settles the cache (one status call).
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the load pass did not settle")

    # First click: the panel opens with the last known result and the
    # gated click pass is held, so the first-render elements are stable.
    user.find(marker="system-pill").click()
    await _wait_setup(user)
    (dialog,) = user.find(marker="setup-dialog").elements
    (vault,) = user.find(marker="setup-vault").elements

    # Release the click pass; its completion re-renders the open panel
    # in place (checked_at_wall advances the signature).
    gate.set()
    await _wait(lambda: len(status_calls) == 2 and not sc.in_flight,
                "the click pass did not settle")
    await _wait(lambda: user.find(marker="setup-vault").elements != {vault},
                "the click pass's in-place re-render did not land")

    # Second click with unchanged content: no new dialog, no
    # duplicated rows; its re-check completes and re-renders in place.
    user.find(marker="system-pill").click()
    await _wait(lambda: len(status_calls) == 3 and not sc.in_flight,
                "the second click's pass did not settle")
    assert user.find(marker="setup-dialog").elements == {dialog}
    assert len(user.find(marker="setup-vault").elements) == 1


async def test_fresh_navigation_within_the_ttl_does_not_rehit_the_network(
        user, testdb, monkeypatch):
    """Round 2 D2b trigger matrix - page load: the first navigation
    warms the cache (one network pass); a later navigation while the
    cache is warm, not dirty, and not older than STALE_AFTER applies
    only the local refresh, so the vault stub's call count does not
    increase (the external-change pickup stays on the TTL, not on every
    navigation)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    _, status_calls = _stub_vault_unlocked(monkeypatch)
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    testdb.create_task("fn-ok", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    # The cache was empty at page load, so the load-time wiring kicked
    # one network pass; wait for it to settle.
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the load-time pass did not settle")
    assert sc.result is not None

    # A fresh navigation within the TTL: the warm, not-dirty, not-stale
    # cache makes the re-check not due, so the page load applies only the
    # local refresh. request_recheck would set in_flight synchronously
    # during the page build, so its absence is deterministic.
    await user.open("/downloads")
    assert sc.in_flight is False
    assert len(status_calls) == 1
    assert sc.result is not None


async def test_stale_cache_triggers_a_recheck_on_the_next_page_load(
        user, testdb, monkeypatch):
    """Round 2 D2b trigger matrix - page-load TTL: once the cache is
    older than STALE_AFTER, the next navigation runs a new network pass
    (the external-change pickup within the TTL window)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    _, status_calls = _stub_vault_unlocked(monkeypatch)
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    testdb.create_task("ttl-ok", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    # Warm the cache with one pass.
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the load-time pass did not settle")

    # Make the cache immediately stale: STALE_AFTER = 0 means the cache is
    # older than the TTL the moment the next navigation reads it.
    monkeypatch.setattr(sc, "STALE_AFTER", 0)
    await user.open("/downloads")

    # The stale cache triggered a new network pass (one more status check).
    await _wait(lambda: len(status_calls) == 2 and not sc.in_flight,
                "the stale cache did not trigger a re-check")
    assert status_calls == [VAULT_URL, VAULT_URL]


# ---- Collapsible sidebar (round 2, D6) --------------------------------------


def _menu_label(item) -> ui.label:
    """The page-name label of a menu item: the link's second child
    (the item's first child is the item's tooltip)."""
    (_tip, link) = item.default_slot.children
    (_icon, label) = link.default_slot.children
    return label


async def test_sidebar_toggle_collapses_and_expands(user, testdb):
    """D6: the header's sidebar-toggle collapses the drawer (labels
    hidden, 64 px) and persists the choice in the per-browser-session
    user storage; a second click expands it again."""
    await _login(user, testdb)
    await user.open("/")

    (drawer,) = user.find(marker="left-menu").elements
    (item,) = user.find(marker="menu-dashboard").elements
    label = _menu_label(item)
    assert drawer.props.get("width") == 176
    assert "hidden" not in label.classes

    user.find(marker="sidebar-toggle").click()
    assert drawer.props.get("width") == 64
    assert "hidden" in label.classes
    assert nicegui_app.storage.user["sidebar_collapsed"] is True

    user.find(marker="sidebar-toggle").click()
    assert drawer.props.get("width") == 176
    assert "hidden" not in label.classes
    assert nicegui_app.storage.user["sidebar_collapsed"] is False


async def test_menu_items_stay_on_a_single_row(user, testdb):
    """D1: every menu item is one flex row (icon left, label right) that
    never wraps. The row is ``flex-nowrap`` and the label truncates
    (min-width 0 + ellipsis) instead of dropping below its icon once the
    two longest labels (Dashboard, Downloads) run out of horizontal space."""
    await _login(user, testdb)
    await user.open("/")

    for marker in ("menu-dashboard", "menu-downloads"):
        (item,) = user.find(marker=marker).elements
        (_tip, link) = item.default_slot.children
        (_icon, label) = link.default_slot.children
        link_classes = " ".join(link.classes)
        label_classes = " ".join(label.classes)
        assert "flex-nowrap" in link_classes
        for cls in ("min-w-0", "whitespace-nowrap", "overflow-hidden",
                    "text-ellipsis"):
            assert cls in label_classes


# ---- Hybrid state machine (round 2, D2b) -----------------------------------

def _wait_module(predicate, message: str, timeout: float = 5.0) -> None:
    """Sync poll for the module-level state machine tests (the
    background pass runs in a worker thread)."""
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= end:
            raise AssertionError(message)
        time.sleep(0.01)


def test_request_recheck_skips_if_busy_and_consumes_dirty(tmp_path,
                                                          monkeypatch):
    """Skip-if-busy + dirty (D2b): while a pass is in flight, a
    second request starts no concurrent pass (the vault call count
    stays put) and marks the cache dirty; after the in-flight pass
    completes, a fresh request runs exactly one more pass and
    consumes the flag."""
    db = Database(path=tmp_path / "bc.db")
    try:
        db.create_task("cs-busy", "u1", enabled=True)
        monkeypatch.setenv("BW_API_URL", VAULT_URL)
        monkeypatch.delenv("BW_API_HOST", raising=False)
        release = threading.Event()
        status_calls = []

        def gated_status(url, deadline=None):
            status_calls.append(url)
            release.wait()
            return (True, "unlocked")

        monkeypatch.setattr(sc, "bitwarden_api_check_status", gated_status)
        monkeypatch.setattr(
            sc, "vault_item_check",
            lambda *a, **k: {"state": "ok", "match_count": 1})
        _stub_catalog(monkeypatch, entries=[{"service": "x"}])

        sc.request_recheck(db)
        _wait_module(lambda: len(status_calls) == 1,
                     "the first re-check pass did not start")

        # Second request while the first is in flight: no concurrent
        # pass, only the dirty flag.
        sc.request_recheck(db)
        assert len(status_calls) == 1
        assert sc.dirty is True

        release.set()
        _wait_module(lambda: sc.in_flight is False
                     and sc.result is not None,
                     "the first re-check pass did not complete")

        # A fresh request after the release runs exactly one more
        # pass (the dirty flag is consumed on completion).
        sc.request_recheck(db)
        _wait_module(lambda: len(status_calls) == 2,
                     "the post-release re-check pass did not start")
        _wait_module(lambda: sc.in_flight is False and sc.dirty is False,
                     "the second re-check pass did not complete")
        assert len(status_calls) == 2
    finally:
        db.close()


def test_reset_state_clears_the_cached_check(tmp_path, monkeypatch):
    """Cache isolation (D2b): after a completed pass,
    ``local_refresh`` merges fresh rows with the cached network state
    (a task created after the pass falls back to the vault state);
    ``reset_state()`` clears everything - a fresh ``local_refresh``
    returns ``None`` again."""
    db = Database(path=tmp_path / "bc.db")
    try:
        db.create_task("cs-cache", "u1", enabled=True)
        monkeypatch.setenv("BW_API_URL", VAULT_URL)
        monkeypatch.delenv("BW_API_HOST", raising=False)
        monkeypatch.setattr(
            sc, "bitwarden_api_check_status",
            lambda url, deadline=None: (True, "unlocked"))
        monkeypatch.setattr(
            sc, "vault_item_check",
            lambda *a, **k: {"state": "ok", "match_count": 1})
        _stub_catalog(monkeypatch, entries=[{"service": "x"}])

        sc.request_recheck(db)
        _wait_module(lambda: sc.result is not None,
                     "the re-check pass did not complete")
        assert sc.checked_at_wall is not None
        assert sc.local_refresh(db) is not None

        # A task created after the pass has no item check of its own:
        # it inherits the vault state.
        new_id = db.create_task("cs-cache-new", "u2", enabled=True)
        fresh = sc.local_refresh(db)
        row = next(r for r in fresh["tasks"] if r["id"] == new_id)
        assert row["vault"] == "unlocked"
        assert row["match_count"] is None

        sc.reset_state()
        assert sc.result is None
        assert sc.checked_at is None
        assert sc.checked_at_wall is None
        assert sc.dirty is False
        assert sc.in_flight is False
        assert sc.sync_in_flight is False
        assert sc.local_refresh(db) is None
    finally:
        db.close()


def test_request_sync_exports_env_and_requests_the_recheck(tmp_path,
                                                           monkeypatch):
    """The sync worker (vault-sync plan): it resolves the effective
    vault URL, exports the (url, host) pair around the ``sync_vault``
    call (the ``vault_http_request`` Host-header pattern) and restores
    the environment afterwards; on success it delivers the outcome via
    ``on_sync`` and then requests exactly one setup re-check (the
    ``on_recheck`` token is passed through as the re-check's
    updater)."""
    db = Database(path=tmp_path / "bc.db")
    try:
        db.create_task("cs-sync", "u1", enabled=True)
        monkeypatch.setenv("BW_API_URL", VAULT_URL)
        monkeypatch.delenv("BW_API_HOST", raising=False)

        env_seen = []
        calls = []
        rechecks = []

        def fake_sync(api_url, deadline=None):
            calls.append(api_url)
            env_seen.append((os.environ.get("BW_API_URL"),
                             os.environ.get("BW_API_HOST")))
            return {"state": "ok", "title": "Syncing complete."}

        monkeypatch.setattr(sc, "sync_vault", fake_sync)
        monkeypatch.setattr(
            sc, "request_recheck",
            lambda d, updater=None: rechecks.append((d, updater)))

        outcomes = []
        sc.request_sync(db, on_sync=outcomes.append,
                        on_recheck="updater-token")
        _wait_module(lambda: outcomes and not sc.sync_in_flight,
                     "the sync worker did not complete")

        assert calls == [VAULT_URL]
        assert env_seen == [(VAULT_URL, "")]
        # The environment is restored once the worker finishes.
        assert os.environ.get("BW_API_URL") == VAULT_URL
        assert "BW_API_HOST" not in os.environ
        assert outcomes == [{"state": "ok",
                             "title": "Syncing complete."}]
        assert len(rechecks) == 1
        assert rechecks[0][0] is db
        assert rechecks[0][1] == "updater-token"
    finally:
        db.close()


def test_request_sync_without_a_vault_url_is_a_bounded_error(tmp_path,
                                                             monkeypatch):
    """The sync worker's no-URL path (vault-sync plan): with no vault
    API URL in Settings or the environment it reports the bounded
    error, makes no ``sync_vault`` call (no network) and never
    re-checks."""
    db = Database(path=tmp_path / "bc.db")
    try:
        monkeypatch.delenv("BW_API_URL", raising=False)
        monkeypatch.delenv("BW_API_HOST", raising=False)
        calls = []
        rechecks = []
        monkeypatch.setattr(sc, "sync_vault",
                            lambda *a, **k: calls.append(a))
        monkeypatch.setattr(
            sc, "request_recheck",
            lambda d, updater=None: rechecks.append(d))

        outcomes = []
        sc.request_sync(db, on_sync=outcomes.append)
        _wait_module(lambda: outcomes, "the sync worker did not complete")

        assert outcomes == [{"state": "error",
                             "error":
                                 "no vault API URL configured "
                                 "(Settings)"}]
        assert calls == []
        assert rechecks == []
        assert sc.sync_in_flight is False
    finally:
        db.close()


def test_request_sync_skips_while_a_sync_is_in_flight(tmp_path,
                                                      monkeypatch):
    """The sync worker's skip-if-busy (vault-sync plan): a second
    ``request_sync`` while the first sync is in flight starts no
    concurrent ``sync_vault`` call and reports the bounded skip; the
    first sync completes untouched afterwards."""
    db = Database(path=tmp_path / "bc.db")
    try:
        db.create_task("cs-sync-busy", "u1", enabled=True)
        monkeypatch.setenv("BW_API_URL", VAULT_URL)
        monkeypatch.delenv("BW_API_HOST", raising=False)
        started = threading.Event()
        release = threading.Event()
        calls = []
        rechecks = []

        def gated_sync(api_url, deadline=None):
            calls.append(api_url)
            started.set()
            release.wait()
            return {"state": "ok", "title": "Syncing complete."}

        monkeypatch.setattr(sc, "sync_vault", gated_sync)
        monkeypatch.setattr(
            sc, "request_recheck",
            lambda d, updater=None: rechecks.append(d))

        first = []
        second = []
        sc.request_sync(db, on_sync=first.append)
        _wait_module(started.is_set, "the first sync did not start")

        # Second request while the first is in flight: no concurrent
        # sync call, only the bounded skip (the flag is set before
        # the sync_vault call, so this is deterministic).
        sc.request_sync(db, on_sync=second.append)
        _wait_module(lambda: second, "the second sync did not complete")
        assert second == [{"state": "error",
                           "error": "sync already in progress"}]
        assert len(calls) == 1

        release.set()
        _wait_module(lambda: first and not sc.sync_in_flight,
                     "the first sync did not complete")
        assert first == [{"state": "ok", "title": "Syncing complete."}]
        assert sc.sync_in_flight is False
        assert len(rechecks) == 1
    finally:
        db.close()


def test_request_sync_failure_reports_and_skips_the_recheck(tmp_path,
                                                            monkeypatch):
    """The sync worker's failure path (vault-sync plan): a failed sync
    delivers the bounded error via ``on_sync`` and never requests the
    setup re-check (the last known state stays the best known state)."""
    db = Database(path=tmp_path / "bc.db")
    try:
        monkeypatch.setenv("BW_API_URL", VAULT_URL)
        monkeypatch.delenv("BW_API_HOST", raising=False)
        rechecks = []
        monkeypatch.setattr(
            sc, "sync_vault",
            lambda *a, **k: {"state": "error",
                             "error": "sync failed (status 400)"})
        monkeypatch.setattr(
            sc, "request_recheck",
            lambda d, updater=None: rechecks.append(d))

        outcomes = []
        sc.request_sync(db, on_sync=outcomes.append)
        _wait_module(lambda: outcomes, "the sync worker did not complete")

        assert outcomes == [{"state": "error",
                             "error": "sync failed (status 400)"}]
        assert rechecks == []
        assert sc.sync_in_flight is False
    finally:
        db.close()


async def test_dashboard_poll_piggybacks_the_local_pill_refresh(
        user, testdb, tmp_path, monkeypatch):
    """Round 2 D2b piggyback: with a warm cache, a task inserted
    directly in the DB (no stale mark, no re-check hook) reaches the
    header System pill through the dashboard's ~2 s poll alone - the
    poll's local refresh turns the pill amber (the new auto task's
    missing recipe) without any further vault call (no network pass is
    kicked)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls = []
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url, deadline=None:
            status_calls.append(url) or (True, "unlocked"))
    monkeypatch.setattr(
        sc, "vault_item_check",
        lambda *a, **k: {"state": "ok", "match_count": 1})
    _stub_catalog(monkeypatch, entries=[{"service": "x"}])
    recipe = tmp_path / "recipe.yaml"
    recipe.write_text("services: []\n", encoding="utf-8")
    monkeypatch.setattr(
        sc, "resolve_recipe_path",
        lambda stored, service: str(recipe) if service == "pb-ok"
        else str(tmp_path / "nope.yaml"))
    testdb.create_task("pb-ok", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    (pill,) = user.find(marker="system-pill").elements
    (pill_label,) = user.find(marker="system-pill-label").elements

    # The cache was empty at page load, so the load-time wiring kicked
    # one network pass; the all-OK stubs settle the pill to green.
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight
                and pill_label.text == "System OK",
                "the load-time pass did not settle the pill green")

    # A new auto task with a missing recipe lands directly in the DB:
    # no stale mark, no re-check hook - only the ~2 s poll's local
    # refresh can carry it to the pill.
    testdb.create_task("pb-miss", "u1", enabled=True, cron="0 0 1 * *")
    # REFRESH_INTERVAL plus margin: the poll's local refresh recomputes
    # the rows from the DB (the new task's recipe is missing) and turns
    # the pill amber - with no further vault call.
    await _wait(lambda: pill_label.text == "1 issue",
                "the poll's local refresh did not turn the pill amber",
                timeout=REFRESH_INTERVAL + 3.0)
    assert "text-amber-400" in " ".join(pill.classes)
    assert len(status_calls) == 1
    assert sc.in_flight is False


# ---- Phase 2: Active Sessions pill, Omitted filter, Columns, Drawers --------


async def test_active_sessions_pill_tracks_running_and_waiting(
        user, testdb, tmp_path):
    await _login(user, testdb)
    await user.open("/")
    await user.should_not_see(marker="active-sessions-pill")

    t1 = testdb.create_task("svc-live", "u1", enabled=True)
    r1 = testdb.create_run(t1)
    testdb.set_task_status(t1, "running")
    await user.open("/")
    await user.should_see(marker="active-sessions-pill")
    (cnt,) = user.find(marker="active-sessions-count").elements
    assert cnt.text == "1 Running"
    await user.should_see(marker=f"active-session-item-{r1}")

    testdb.update_run(r1, pause_reason="manual")
    testdb.set_task_status(t1, "waiting")
    await user.open("/")
    (cnt,) = user.find(marker="active-sessions-count").elements
    assert cnt.text == "1 Waiting"


async def test_omitted_filter_and_quick_detail_omit_restore_delete(
        user, testdb, tmp_path):
    t_inc = testdb.create_task("svc-inc", "u1", enabled=True, cron="0 4 * * *")
    t_om = testdb.create_task("svc-om", "u1", enabled=True, cron="0 4 * * *")
    testdb.update_task(t_om, omitted=1)
    await _login(user, testdb)
    await user.open("/")

    assert [r["service"] for r in _table_rows(user)] == ["svc-inc"]
    (om_sel,) = user.find(marker="omitted-filter").elements
    om_sel.set_value("Omitted")
    assert [r["service"] for r in _table_rows(user)] == ["svc-om"]
    om_sel.set_value("All")
    assert [r["service"] for r in _table_rows(user)] == ["svc-inc", "svc-om"]

    om_sel.set_value("Included")
    user.find(kind=ui.table).trigger("rowclick", {"id": t_inc})
    await user.should_see(marker="quicktask-omit")
    user.find(marker="quicktask-omit").click()
    assert testdb.get_task(t_inc)["omitted"] == 1
    assert _table_rows(user) == []

    om_sel.set_value("Omitted")
    user.find(kind=ui.table).trigger("rowclick", {"id": t_inc})
    user.find(marker="quicktask-delete").click()
    await user.should_see("Delete this task?")
    user.find(marker="quicktask-delete-confirm").click()
    assert testdb.get_task(t_inc) is None


async def test_column_picker_and_color_legend_and_task_drawer(user, testdb):
    testdb.create_task("svc-col", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/")

    await user.should_see(marker="col-legend")
    await user.should_see(marker="col-picker")
    (table,) = user.find(kind=ui.table).elements
    assert any(c["name"] == "login" for c in table.columns)
    (cb,) = user.find(marker="col-toggle-login").elements
    cb.set_value(False)
    assert all(c["name"] != "login" for c in table.columns)
    assert any(c["name"] == "actions" for c in table.columns)
    cb.set_value(True)
    assert any(c["name"] == "login" for c in table.columns)

    user.find(marker="add-task").click()
    await user.should_see(marker="task-drawer")
    await user.should_see("New task")


async def test_quick_detail_test_navigates_to_run_and_rerecord_and_repair(
        user, testdb, tmp_path, monkeypatch):
    import asyncio

    t = testdb.create_task("svc-qt", "u1", enabled=True)
    failed_run = testdb.create_run(t)
    testdb.update_run(
        failed_run, result="failure", pause_reason="step_failed",
        pause_context='{"reason": "step_failed", "step_number": 3, "error": "timeout"}',
    )
    calls = []

    async def fake_start(self, tid, date_from=None, manual=False):
        calls.append((tid, manual))
        testdb.create_run(tid)
        testdb.set_task_status(tid, "running")
        return True

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)

    await _login(user, testdb)
    await user.open("/")
    user.find(kind=ui.table).trigger("rowclick", {"id": t})
    await user.should_see(marker="quicktask-repair")
    await user.should_see(marker="quicktask-rerecord")

    user.find(marker="quicktask-rerecord").click()
    await asyncio.sleep(0.05)
    assert calls == [(t, True)]

    testdb.set_task_status(t, "idle")
    for r in testdb.list_runs(t):
        if r["result"] is None:
            testdb.update_run(r["id"], result="success")

    await user.open("/")
    user.find(kind=ui.table).trigger("rowclick", {"id": t})
    user.find(marker="quicktask-run").click()
    await asyncio.sleep(0.05)
    assert calls[-1] == (t, False)
    newest = testdb.list_runs(t)[0]["id"]
    await user.should_see(f"Run {newest}", retries=10)


async def test_technical_log_shows_source_and_follows_clicked_task_row(
        user, testdb, tmp_path):
    """Technical log header names the task and run producing the log, and
    clicking a task row switches the log pane to that task's latest run."""
    t_a = testdb.create_task("svc-a", "alice", enabled=True)
    log_a = tmp_path / "run_a.log"
    log_a.write_text("2026-12-25 ERROR alpha boom\n", encoding="utf-8")
    r_a = testdb.create_run(t_a, log_path=str(log_a))
    testdb.update_run(r_a, result="failure")

    t_b = testdb.create_task("svc-b", "bob", enabled=True)
    log_b = tmp_path / "run_b.log"
    log_b.write_text("2026-12-25 WARNING beta heads up\n", encoding="utf-8")
    r_b = testdb.create_run(t_b, log_path=str(log_b))
    testdb.update_run(r_b, result="success")

    t_c = testdb.create_task("svc-c", "", enabled=True)

    await _login(user, testdb)
    await user.open("/")

    (source_lbl,) = user.find(marker="log-source").elements
    assert source_lbl.text == f"svc-b / bob · Run #{r_b}"
    await user.should_see("beta heads up")

    user.find(kind=ui.table).trigger("rowclick", {"id": t_a})
    assert source_lbl.text == f"svc-a / alice · Run #{r_a}"
    await user.should_see("alpha boom")
    (counts_lbl,) = user.find(marker="log-counts").elements
    assert counts_lbl.text == "1 errors · 0 warnings"

    user.find(kind=ui.table).trigger("rowclick", {"id": t_a})
    assert source_lbl.text == f"svc-a / alice · Run #{r_a}"
    assert counts_lbl.text == "1 errors · 0 warnings"

    user.find(kind=ui.table).trigger("rowclick", {"id": t_c})
    assert source_lbl.text == "svc-c / — · no runs yet"
    assert counts_lbl.text == "0 errors · 0 warnings"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
