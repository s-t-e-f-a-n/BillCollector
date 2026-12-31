# -*- coding: utf-8 -*-
"""Dashboard page for the daemon UI (M2 chunk D2, run actions D3.2).

The operator's home page (spec: gui-concept-dashboard-spec, "Dashboard
specification"; UI redesign: .kilo/plans/1797639106745-dashboard-ui-
redesign.md): a content title, a KPI strip, a full-width toolbar row
grouped by filter scope - the set-defining service/status selects and
the filtered-set ``[N queued]`` badge, then the set-consuming **Run
filtered** action and the filter-independent **Add task** button
adjacent at the right edge (both compact) - one table row per task
(health-based status
badge, ``waiting`` rows highlighted, rows keep their service/user
position) with a per-row icon action column - the morphing
**Run/Pause** button (play/pause icon, a hover tooltip carries the
action text), **Stop**, **Edit** and **View run** (navigates same-tab
to the run's session page, ``/runs/<run_id>``; a live run opens the
live session view, a finished one its ended view) - and a collapsible
level-aware log section (a single header row: the toggle arrow, the
Logs title with the running counts, the All / Errors (n) / Warnings
(m) chip buttons, and Copy; the pane is collapsed by default) whose
pane follows the selected run.

The health-based Status badge (UI redesign): resting rows show the
newest run's result - ``success`` -> ``ok`` (green),
``failure``/``interrupted``/``needs_attention`` -> ``failed`` (red),
anything else (incl. no run, ``cancelled``) -> ``idle`` (grey) - and
live states override: ``running`` (blue), a waiting manual run
``Session`` (orange), a waiting auto run ``paused`` (orange). The live
``status`` field is kept for the row highlight and the action logic;
the badge reads ``status_label``/``status_color``. Last-run and
Session cells are two-line (main line + muted sub line). The system-
wide setup check lives in the shared header's **System** pill
(``layout.build_layout`` with ``db``; ``setup_check`` module), not on
this page anymore.

D3.2 run actions: all calls go through ``orchestrator.start_run`` /
``stop_run`` / ``pause_run`` (the same callbacks the scheduler uses).
Row **Run now** works for disabled tasks too (manual one-off; the
schedule is untouched); while the task is running the same button
morphs into **Pause** (pause at the next step boundary), and while the
row is waiting it morphs into **Resume** - the paused run's control
socket gets the protocol ``resume`` (the same path the session page's
Resume button uses), so a paused run can be resumed or **Stop**ped
from the row without opening the session page. **Stop** is enabled
while the run is running or paused (waiting). **Run filtered**
enqueues all *enabled* tasks in the filtered set (the global semaphore
serializes; skipped tasks are reported in a notify) and re-runs the
page refresh immediately once the enqueued claims land (D5/NFR-1), so
the rows' status badges follow without the ~2 s poll (the poll stays
as the fallback for the Run rows the runner creates after the claim).

D3.3 task management (``ui.tasks``): the toolbar **Add task** button
opens the create dialog and a row **Edit** button opens the edit
dialog (cron + enabled); each change hits
``db.create_task``/``db.update_task`` + ``scheduler.sync_task``.

``ui.timer`` polls the DB (~2 s) and refreshes the table, badges, and
KPI strip (WAL reads), the log section's counts and chip labels, and
- piggybacking the same poll - applies the header **System** pill's
local-only refresh (no network; round 2 D2b), so a task or recipe
change that lands outside a re-check hook still reaches the pill on
the next poll. The log pane reads the run's log file once, then
follows the orchestrator's log subscribers (D2.2) - re-pointing at
the run it should follow on every poll, so a run started via Run now
after the page load streams live too. Step screenshot thumbnails
are no longer shown on the dashboard (UI redesign); they live in the
task detail's run expansion (D4.1b).
"""

import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path

from fastapi import Request
from nicegui import background_tasks
from nicegui import ui

from .. import config
from ..config import resolve_recipe_path
from ..control import ControlError
from ..db import Database
from ..orchestrator import Orchestrator
from ..recipes import recipe_login_kind
from ..scheduler import TaskScheduler, job_id_for

from .auth import require_auth
from . import baseline as baseline_ui
from .format import table_column
from .layout import build_layout
from .logpane import LogPane
from .session import control_sock_alive, send_action
from .tasks import open_task_dialog
from .theme import ACTION_ICONS, kpi_card, set_kpi

# The task statuses a row can carry (Run results are a separate axis).
STATUSES = ("idle", "running", "waiting")
OMITTED_FILTERS = ("Included", "Omitted", "All")
COLUMNS_STORAGE_KEY = "bc_dashboard_columns"
QUICK_STATUS_COLORS = {"idle": "grey", "running": "blue", "waiting": "orange"}

# Last-download filenames are truncated to this width (spec).
DOWNLOAD_NAME_WIDTH = 30

# The DB poll interval of the dashboard refresh (~2 s per the spec).
REFRESH_INTERVAL = 2.0

# The column list follows the shared table convention
# (``format.table_column``; see the note in format.py): numeric columns
# and Actions right-aligned, the service/user pair labelled "Task",
# technical cells mono.
COLUMNS = [
    table_column("task", "Task"),
    table_column("status", "Status"),
    table_column("login", "Login"),
    table_column("last_run", "Last run", mono=True),
    table_column("next_run", "Next run", mono=True),
    table_column("session", "Session"),
    table_column("last_download", "Last download", mono=True),
    table_column("actions", "Actions", align="right"),
]

# Custom row body: plain string cells cannot carry colors (or buttons),
# so the cells are rendered through the QTable body slot - a color-coded
# status badge, the highlight of waiting rows (spec), and the row action
# icon buttons: the morphing **Run/Pause/Resume** (play_arrow when
# idle, pause while running, play_arrow again while waiting - the
# paused run is resumed from the row via its control socket), **Stop**
# (enabled while running or waiting), **Edit** and **View run** (the
# row's newest run, live or ended - a live run opens the live session
# view, a finished run the ended view). Every icon button carries a
# ``q-tooltip`` with the action text (mouse-over).
#
# The template must NOT be wrapped in <template v-slot="props">: NiceGUI
# compiles the slot string with the Vue *runtime* compiler (nicegui.js),
# which passes the slot scope in as the component prop ``props``. A
# v-slot-wrapped root is an SFC-only construct and makes the runtime
# compiler crash (TypeError: reading 'type'), blanking the whole page.
#
# Action buttons: the slot template is not a NiceGUI element, so a click
# cannot call a Python handler directly. Instead the button dispatches a
# bubbling DOM ``rowaction`` CustomEvent (``detail`` = the payload) on
# itself; ``table.on("rowaction", ...)`` below lands on the q-table root
# element through Vue's attr fallthrough (the nicegui table wrapper and
# QTable do not declare the event), where the NiceGUI client has bound
# the listener. The binding's ``js_handler`` re-emits the bare
# ``event.detail`` (the args-spec form would filter the event's fields
# and arrive wrapped as ``{"detail": ...}``). ``.stop`` keeps the click
# from reaching the row, so an action click never triggers the row's
# task-detail navigation. The morphing button dispatches
# ``action: 'pause'`` while the row is running, ``'resume'`` while it
# is waiting (with ``id`` = the row's ``active_run_id`` - the run id,
# not the task id - because the resume goes to that run's control
# socket), and ``'run'`` otherwise (with the row's task id); the
# **View run** button dispatches ``action: 'view-run'`` with
# ``id: active_run_id || latest_run_id`` (the run id, not the task id)
# and is enabled whenever the task has any run.
#
# Row click: Quasar's q-table only emits its own rowClick event on the
# default body rendering - with this custom body slot the row never gets
# the click binding - so the tr dispatches a bubbling DOM ``rowclick``
# CustomEvent (``detail`` = the row's task id), bound below with the same
# bare-``detail`` js_handler; the buttons' ``.stop`` keeps their clicks
# from also triggering it.
ROW_BODY = """
<q-tr :props="props"
      :class="[props.row.selected ? 'bg-sky-500/15 ring-1 ring-inset ring-sky-400/50' : (props.row.status === 'waiting' ? 'bg-amber-500/10' : ''), 'cursor-pointer']"
      @click="$event.currentTarget.dispatchEvent(new CustomEvent('rowclick', {detail: {id: props.row.id}, bubbles: true}))">
  <q-td v-for="col in props.cols" :key="col.name" :props="{ ...props, col: col }">
      <span v-if="col.name === 'status'" class="flex flex-col items-start gap-1">
        <q-badge :color="props.row.status_color" outline>{{ props.row.status_label }}</q-badge>
        <q-badge v-if="props.row.baseline_note" color="grey" outline>{{ props.row.baseline_note }}</q-badge>
        <q-btn v-for="warning in props.row.baseline_warnings" :key="warning"
               dense flat size="sm" color="primary" :label="`Accept ${warning}`"
               :data-testid="`baseline-accept-${warning}`"
               @click.stop="$event.currentTarget.dispatchEvent(new CustomEvent('rowaction', {detail: {action: 'baseline_accept', id: props.row.id, run_id: props.row.baseline_run_id, warning, task: props.row.task}, bubbles: true}))">
          <q-tooltip>Accept only this baseline aspect</q-tooltip>
        </q-btn>
      </span>
      <q-badge v-else-if="col.name === 'login'"
               :color="props.row.login === 'blocked' ? 'red' : (props.row.login === 'pending' ? 'orange' : (props.row.login === 'protected' ? 'blue' : 'grey'))"
               outline>{{ props.row.login }}</q-badge>
       <span v-else-if="col.name === 'task'" class="flex items-center gap-2">
        {{ props.row[col.name] }}
        <q-badge v-if="props.row.manual" color="teal" outline>Manual</q-badge>
      </span>
      <span v-else-if="col.name === 'last_run'" class="flex flex-col leading-tight font-mono">
        {{ props.row.last_run }}
        <span v-if="props.row.last_run_sub" class="text-xs text-slate-400">{{ props.row.last_run_sub }}</span>
      </span>
      <span v-else-if="col.name === 'session'" class="flex flex-col leading-tight">
        {{ props.row.session }}
        <span v-if="props.row.session_sub" class="text-xs text-slate-400">{{ props.row.session_sub }}</span>
      </span>
      <span v-else-if="col.name === 'actions'">
         <q-btn size="sm" color="primary"
                :icon="props.row.status === 'running' ? '%(pause)s' : (props.row.status === 'waiting' ? '%(resume)s' : '%(run)s')"
                :disable="props.row.status === 'idle' && props.row.login_blocked"
                @click.stop="$event.currentTarget.dispatchEvent(new CustomEvent('rowaction', {detail: {action: props.row.status === 'running' ? 'pause' : (props.row.status === 'waiting' ? 'resume' : 'run'), id: props.row.status === 'waiting' ? props.row.active_run_id : props.row.id, task: props.row.task}, bubbles: true}))">
           <q-tooltip>{{ props.row.status === 'running' ? 'Pause at next step boundary' : (props.row.status === 'waiting' ? 'Resume run' : (props.row.login_blocked ? 'Run now (login blocked)' : 'Run now')) }}</q-tooltip>
         </q-btn>
          <q-btn size="sm" color="negative" icon="%(stop)s"
                :disable="props.row.status !== 'running' && props.row.status !== 'waiting'"
               @click.stop="$event.currentTarget.dispatchEvent(new CustomEvent('rowaction', {detail: {action: 'stop', id: props.row.id, task: props.row.task}, bubbles: true}))">
          <q-tooltip>Stop run</q-tooltip>
        </q-btn>
        <q-btn size="sm" icon="%(edit)s"
               @click.stop="$event.currentTarget.dispatchEvent(new CustomEvent('rowaction', {detail: {action: 'edit', id: props.row.id, task: props.row.task}, bubbles: true}))">
          <q-tooltip>Edit task (cron, enabled)</q-tooltip>
        </q-btn>
        <q-btn v-if="props.row.active_run_id" size="sm" icon="%(view_run)s"
               @click.stop="$event.currentTarget.dispatchEvent(new CustomEvent('rowaction', {detail: {action: 'view-run', id: props.row.active_run_id, task: props.row.task}, bubbles: true}))">
          <q-tooltip>View run</q-tooltip>
        </q-btn>
      </span>
    <span v-else :class="col.mono ? 'font-mono' : ''">{{ props.row[col.name] }}</span>
  </q-td>
</q-tr>
""" % ACTION_ICONS


def _truncate(name: str, width: int = DOWNLOAD_NAME_WIDTH) -> str:
    """Truncate a filename for the last-download column (spec)."""
    return name if len(name) <= width else name[:width - 3] + "..."


def next_run(scheduler: TaskScheduler, task_id: int) -> str:
    """The task's next cron fire from the live jobstore (D2.3).

    ``Task.next_run`` is not maintained by the scheduler, so the display
    reads the APScheduler job's ``next_run_time`` (job id ``task-<id>``).
    Disabled tasks have no job: ``—``."""
    if not scheduler.scheduler.running:
        return "—"
    job = scheduler.scheduler.get_job(job_id_for(task_id))
    if job is None or job.next_run_time is None:
        return "—"
    return job.next_run_time.strftime("%Y-%m-%d %H:%M:%S")


# One-line hover tooltips for the three KPI cards (locked decision: every
# new chrome element carries mouse-over text).
KPI_TASKS_TIP = "Enabled/total tasks; running and queued right now."
KPI_DOWNLOADS_TIP = "Files collected in the last 30 days (all states)."
KPI_NEXT_RUN_TIP = "Time to the next scheduled cron fire (enabled tasks)."


def next_run_countdown(scheduler: TaskScheduler, db: Database):
    """The earliest upcoming cron fire as ``(datetime, task)``.

    Mirrors :func:`next_run`'s jobstore pattern (job id ``task-<id>``)
    but returns the raw datetimes, so the KPI strip can take the min over
    enabled tasks and render a live countdown. ``(None, None)`` when no
    enabled task has a scheduled job (or the scheduler is stopped)."""
    if not scheduler.scheduler.running:
        return None, None
    best_dt = None
    best_task = None
    for task in db.list_tasks():
        if not task["enabled"] or task["omitted"]:
            continue
        job = scheduler.scheduler.get_job(job_id_for(task["id"]))
        if job is None or job.next_run_time is None:
            continue
        if best_dt is None or job.next_run_time < best_dt:
            best_dt = job.next_run_time
            best_task = task
    return best_dt, best_task


def _countdown(dt) -> str:
    """Format a future datetime as ``HH:MM:SS`` (floored at zero)."""
    total = int((dt - datetime.now(dt.tzinfo)).total_seconds())
    if total < 0:
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def kpi_data(db: Database, scheduler: TaskScheduler,
             omitted: str = "Included") -> dict:
    """The KPI strip's three ``(value, sub)`` pairs, recomputed per poll.

    Kept separate from the render so it is unit-testable without a
    browser: task counts by status (filtered by ``omitted``), the
    downloads inside the 30-day window (all delivery states), and the
    next cron fire's countdown + its task's ``service/user``.
    """
    all_tasks = db.list_tasks()
    if omitted == "Included":
        tasks = [t for t in all_tasks if not t["omitted"]]
    elif omitted == "Omitted":
        tasks = [t for t in all_tasks if t["omitted"]]
    else:
        tasks = list(all_tasks)
    total = len(tasks)
    enabled = sum(1 for t in tasks if t["enabled"])
    running = sum(1 for t in tasks if t["status"] == "running")
    waiting = sum(1 for t in tasks if t["status"] == "waiting")
    task_sub = f"{running} running, {waiting} waiting"

    cutoff = (datetime.now() - timedelta(days=30)).strftime(
        "%Y-%m-%d %H:%M:%S")
    window = [d for d in db.list_downloads()
              if (d["created_at"] or "") >= cutoff]
    newest = max((d["created_at"] for d in window if d["created_at"]),
                 default="")

    dt, task = next_run_countdown(scheduler, db)
    if dt is None:
        next_value, next_sub = "—", ""
    else:
        next_value = _countdown(dt)
        next_sub = (f"{dt.strftime('%b %d')} - "
                    f"{task['service']} / {task['user'] or '—'}")

    return {
        "tasks": (f"{enabled}/{total} enabled", task_sub),
        "downloads": (str(len(window)), newest[:10] or "—"),
        "next_run": (next_value, next_sub),
    }


def _login_cell(task) -> str:
    """The Login column of an unblocked row: the effective recipe's
    login-method kind - ``protected`` when it uses the phased ``login``
    method, ``legacy`` otherwise (C7). The previous ``available`` label
    said nothing about the recipe and could be mistaken for a verified
    login/session state, so it is gone: blocked/pending stay the budget
    states, everything else reports the recipe kind. The effective path
    is the runner's run-time resolution (stored ``recipe_file`` only
    when it is a non-default existing file, else the overlay-aware
    per-service path), so the label always matches what a Run would
    execute."""
    return recipe_login_kind(
        resolve_recipe_path(task["recipe_file"], task["service"]))


def _plain_outcome_summary(run) -> str:
    """Concise plain-English failure/outcome summary for operators."""
    if run is None:
        return ""
    pc_raw = run["pause_context"] if "pause_context" in run.keys() else None
    if pc_raw:
        try:
            pc = json.loads(pc_raw) if isinstance(pc_raw, str) else pc_raw
            if isinstance(pc, dict):
                step_no = pc.get("step_number")
                raw_err = pc.get("error")
                target = ""
                step_obj = pc.get("step")
                if isinstance(step_obj, dict):
                    locs = step_obj.get("locators") or []
                    if isinstance(locs, list) and locs and isinstance(locs[0], dict):
                        args = locs[0].get("arguments") or {}
                        if isinstance(args, dict):
                            target = str(
                                args.get("text") or args.get("name") or ""
                            ).strip()
                err_txt = ""
                if isinstance(raw_err, dict):
                    items = raw_err.get("error")
                    if isinstance(items, list) and items and isinstance(items[0], dict):
                        method = str(items[0].get("method") or "step").strip()
                        cat = str(items[0].get("category") or "failed").strip()
                        if cat == "timeout":
                            err_txt = (
                                f"timed out looking for '{target}'"
                                if target else f"{method} timed out"
                            )
                        else:
                            err_txt = f"{method} {cat}"
                elif raw_err:
                    err_txt = str(raw_err).strip().splitlines()[0]
                if step_no is not None and err_txt:
                    msg = (
                        f"Step {step_no} {err_txt}"
                        if err_txt.startswith("timed out")
                        else f"Step {step_no} failed: {err_txt}"
                    )
                    return msg[:72] + ("…" if len(msg) > 72 else "")
        except (ValueError, TypeError):
            pass
    err_msg = (run["error_message"] if "error_message" in run.keys() else None) or ""
    if err_msg.strip():
        first = err_msg.strip().splitlines()[0]
        return first[:72] + ("…" if len(first) > 72 else "")
    return ""


def _last_run_cell(run) -> tuple[str, str]:
    """Last run cell (two-line): ``(main, sub)``. The main line is the
    timestamp (``—`` when the task never ran); the muted sub line is
    ``result · outcome`` (or a concise failure summary when available)."""
    if run is None:
        return "—", ""
    result = run["result"] or "running"
    sub = result
    if run["collection_outcome"]:
        sub += f" · {run['collection_outcome']}"
    if result in ("error", "failed", "aborted", "needs_attention",
                  "cancelled", "interrupted"):
        summary = _plain_outcome_summary(run)
        if summary:
            sub = summary
    return run["started_at"] or "—", sub


def _session_cell(task, latest_run) -> tuple[str, str]:
    """Session cell (two-line): ``(main, sub)``. The main line is the
    profile state (``Profile present`` / ``Profile missing``); the muted
    sub line is the last-used date (the newest run's started_at, or
    ``never used``) + the last reset (``profile_reset_at``, D3.4)."""
    profile = task["profile_dir"]
    present = bool(profile) and Path(profile).exists()
    main = "Profile present" if present else "Profile missing"
    used = (latest_run["started_at"] or "")[:10] if latest_run else ""
    sub = f"last used {used}" if used else "never used"
    if task["profile_reset_at"]:
        sub += f" · reset {task['profile_reset_at'][:10]}"
    return main, sub


def _download_cell(db: Database, task_id: int) -> str:
    """Last download: newest filename (truncated) + date (spec)."""
    downloads = db.list_downloads(task_id=task_id)
    if not downloads:
        return "—"
    last = downloads[-1]
    name = last["filename"] or "—"
    return f"{_truncate(name)} · {(last['created_at'] or '')[:10]}"


def _status_health(result) -> tuple[str, str]:
    """The resting Status badge for a task's newest run result
    (UI redesign): ``success`` -> ``ok`` (green),
    ``failure``/``interrupted``/``needs_attention`` -> ``failed`` (red),
    anything else (no run, ``cancelled``) -> ``idle`` (grey). Live task
    states (running/waiting) are mapped separately in :func:`build_rows`."""
    if result in ("failure", "interrupted", "needs_attention"):
        return "failed", "red"
    if result == "success":
        return "ok", "green"
    return "idle", "grey"


def build_rows(db: Database, scheduler: TaskScheduler,
               service: str = "All", status: str = "All",
               omitted: str = "Included") -> list[dict]:
    """One display row per task, filtered and sorted per the spec.

    Rows are sorted by service/user only - a task keeps its row position
    while it runs (``running``/``waiting`` rows do not jump to the top);
    the hidden ``id``/``service``/``user`` fields carry the row key (the
    table's ``row_key``) and the sort order. ``active_run_id`` carries
    the task's newest active run (``result IS NULL``; ``None`` when the
    task has no live run) and ``latest_run_id`` the task's newest Run
    row at all (``None`` when the task never ran) - together they are
    the per-row **View run** button's target (``active_run_id ||
    latest_run_id``: a live run opens the live session view, a finished
    one the ended view; the body-slot template cannot query the DB, so
    the ids are resolved here and only the button, not a cell, reads
    them)."""
    active_by_task = {}
    for run in db.list_active_runs():
        active_by_task[run["task_id"]] = run["id"]
    rows = []
    for task in db.list_tasks():
        if omitted == "Included" and task["omitted"]:
            continue
        if omitted == "Omitted" and not task["omitted"]:
            continue
        if service != "All" and task["service"] != service:
            continue
        if status != "All" and task["status"] != status:
            continue
        runs = db.list_runs(task["id"])
        latest = runs[0] if runs else None
        manual = task["mode"] == "manual"
        # Health-based Status badge (UI redesign): live states override -
        # running (blue); a waiting manual run is a live session, a
        # waiting auto run a paused one (both orange); resting rows show
        # the newest run's result via _status_health.
        task_status = task["status"]
        if task_status == "running":
            status_label, status_color = "running", "blue"
        elif task_status == "waiting":
            status_label = "Session" if manual else "paused"
            status_color = "orange"
        else:
            status_label, status_color = _status_health(
                latest["result"] if latest else None)
        baseline_warnings = []
        baseline_note = ""
        baseline_run_id = None
        if task_status == "idle" and latest is not None:
            baseline_warnings = baseline_ui.warnings(latest)
            baseline_note = baseline_ui.note(latest)
            baseline_label, baseline_color = baseline_ui.status(latest)
            if baseline_label is not None:
                status_label, status_color = baseline_label, baseline_color
            if baseline_warnings:
                baseline_run_id = latest["id"]
        last_run, last_run_sub = _last_run_cell(latest)
        session, session_sub = _session_cell(task, latest)
        rows.append({
            "id": task["id"],
            "service": task["service"],
            "user": task["user"],
            "task": f"{task['service']} / {task['user'] or '—'}",
            "status": task_status,
            "status_label": status_label,
            "status_color": status_color,
            "baseline_warnings": baseline_warnings,
            "baseline_note": baseline_note,
            "baseline_run_id": baseline_run_id,
            "manual": manual,
            "omitted": bool(task["omitted"]),
            "login_blocked": bool(task["login_locked"] or task["login_pending_run_id"] is not None),
            # Login column: the budget states (blocked/pending) take
            # priority; an unblocked row reports the effective recipe's
            # login-method kind instead of a state word (protected/
            # legacy; C7).
            "login": ("blocked" if task["login_locked"] else
                      "pending" if task["login_pending_run_id"] is not None
                      else _login_cell(task)),
            "last_run": last_run,
            "last_run_sub": last_run_sub,
            "next_run": next_run(scheduler, task["id"]),
            "session": session,
            "session_sub": session_sub,
            "last_download": _download_cell(db, task["id"]),
            "active_run_id": active_by_task.get(task["id"]),
            "latest_run_id": latest["id"] if latest else None,
        })
    rows.sort(key=lambda r: (r["service"], r["user"] or ""))
    return rows


def _default_run(db: Database):
    """The run the log pane follows initially: the most recent running
    run, else the most recent waiting run, else the most recent finished
    run (spec)."""
    active = db.list_active_runs()
    if active:
        for run in reversed(active):
            task = db.get_task(run["task_id"])
            if task is not None and task["status"] == "running":
                return run
        return active[-1]
    for run in db.list_runs():
        if run["result"] is not None:
            return run
    return None


def _task_latest_run(db: Database, task_id: int):
    """Most recent active run for ``task_id``, else its newest run."""
    runs = db.list_runs(task_id)
    if not runs:
        return None
    active = next((r for r in runs if r["result"] is None), None)
    return active if active is not None else runs[0]


def _log_source_label(task, run) -> str:
    """Format the task + run provenance label for the Technical log header."""
    if task is not None:
        task_name = f"{task['service']} / {task['user'] or '—'}"
        if run is not None:
            return f"{task_name} · Run #{run['id']}"
        return f"{task_name} · no runs yet"
    if run is not None:
        return f"Run #{run['id']}"
    return "No runs yet"


def register_dashboard(db: Database, orchestrator: Orchestrator,
                       scheduler: TaskScheduler) -> None:
    """Register the dashboard (``/``) and the ntfy deep-link route
    (``/runs/<run_id>``)."""

    @ui.page("/", title="BillCollector")
    def index(request: Request) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        system_pill = build_layout(active="Dashboard",
                                   daemon_running=scheduler.scheduler.running,
                                   db=db)
        ui.label("Dashboard").classes("text-h5 font-bold") \
            .mark("content-title")

        # ---- KPI strip (above the toolbar) --------------------------------
        # Three cards: task counts, downloads in the last 30 days, and the
        # next cron fire's live countdown. The value/sub labels are updated
        # in place on each poll (set_kpi) rather than rebuilt.
        data = kpi_data(db, scheduler)
        with ui.grid(columns=3).classes("w-full gap-3").mark("kpi-strip"):
            kpi_tasks = kpi_card("Tasks", data["tasks"][0],
                                 data["tasks"][1],
                                 tooltip=KPI_TASKS_TIP).mark("kpi-tasks")
            kpi_downloads = kpi_card(
                "Downloads (30 days)", data["downloads"][0],
                data["downloads"][1],
                tooltip=KPI_DOWNLOADS_TIP).mark("kpi-downloads")
            kpi_next = kpi_card("Next run", data["next_run"][0],
                                data["next_run"][1],
                                tooltip=KPI_NEXT_RUN_TIP).mark("kpi-next")
        kpi_tasks.kpi_value.mark("kpi-tasks-value")
        kpi_downloads.kpi_value.mark("kpi-downloads-value")
        kpi_next.kpi_value.mark("kpi-next-value")

        services = sorted({t["service"] for t in db.list_tasks()})
        rows = build_rows(db, scheduler)
        waiting = sum(1 for r in rows if r["status"] == "waiting")

        # ---- Toolbar row (below the KPI strip) ---------------------------
        # One full-width row grouped by filter scope: A) the set-defining
        # filters (service/status selects, the filtered-set queued badge),
        # then B) the set-consuming action (Run filtered) and C) the
        # filter-independent action (Add task) adjacent at the right edge
        # after the ui.space() (round 2 D3: both compact size=sm buttons;
        # Add task carries the text label instead of the icon-only
        # tooltip). The system-wide setup check lives in the shared
        # header's System pill (layout.build_layout with db).
        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
            service_select = ui.select(["All"] + services, value="All",
                                        label="Service").classes("w-52") \
                .mark("service-filter")
            status_select = ui.select(["All"] + list(STATUSES), value="All",
                                       label="Status").classes("w-40") \
                .mark("status-filter")
            omitted_select = ui.select(list(OMITTED_FILTERS),
                                       value="Included",
                                       label="Daemon").classes("w-36") \
                .mark("omitted-filter")
            waiting_badge = ui.badge(f"{waiting} queued",
                                     color="orange" if waiting else "grey")
            ui.space()
            with ui.button(icon="help_outline") \
                    .props("flat dense round").classes("text-slate-400") \
                    .mark("col-legend"):
                ui.tooltip("Status and result color legend")
                with ui.menu().classes("bg-slate-900 border border-slate-800"):
                    with ui.column().classes("p-3 gap-2 w-64 text-xs"):
                        ui.label("Status badges").classes(
                            "font-semibold text-slate-200")
                        for lbl, col, desc in (
                            ("running", "blue", "Run in progress"),
                            ("paused / Session", "orange",
                             "Waiting for operator"),
                            ("ok", "green", "Last run succeeded"),
                            ("failed", "red",
                             "Failure, interrupted, or needs attention"),
                            ("idle", "grey", "Never ran or cancelled"),
                        ):
                            with ui.row().classes("items-center gap-2"):
                                ui.badge(lbl, color=col).props("outline")
                                ui.label(desc).classes("text-slate-400")
                        ui.separator().classes("bg-slate-800")
                        ui.label("Last-run results").classes(
                            "font-semibold text-slate-200")
                        ui.label(
                            "success (emerald) · failure / interrupted / "
                            "needs_attention (rose/amber) · cancelled (slate)"
                        ).classes("text-slate-400")

            toggleable_cols = [c for c in COLUMNS if c["name"] != "actions"]
            hidden_cols: set[str] = set()
            col_checks: dict = {}

            def apply_columns(persist: bool = True) -> None:
                table.columns = [
                    c for c in COLUMNS
                    if c["name"] == "actions" or c["name"] not in hidden_cols
                ]
                if persist:
                    payload = json.dumps(sorted(hidden_cols))
                    try:
                        ui.run_javascript(
                            f"localStorage.setItem({COLUMNS_STORAGE_KEY!r}, "
                            f"{payload!r})")
                    except Exception:
                        pass

            with ui.button("Columns", icon="view_column") \
                    .props("flat dense no-caps size=sm") \
                    .classes("text-slate-300").mark("col-picker"):
                ui.tooltip("Show or hide table columns")
                with ui.menu().classes("bg-slate-900 border border-slate-800"):
                    with ui.column().classes("p-2 gap-1"):
                        for col in toggleable_cols:
                            cname = col["name"]

                            def _make_toggle(name: str):
                                def _on_change(e) -> None:
                                    if e.value:
                                        hidden_cols.discard(name)
                                    else:
                                        hidden_cols.add(name)
                                    apply_columns(persist=True)
                                return _on_change

                            cb = ui.checkbox(
                                col["label"], value=True,
                                on_change=_make_toggle(cname),
                            ).mark(f"col-toggle-{cname}")
                            col_checks[cname] = cb

            run_filtered_btn = ui.button("Run filtered", icon=ACTION_ICONS["run"]) \
                .props("size=sm").mark("run-filtered")
            add_task_btn = ui.button("Add task", icon="add") \
                .props("size=sm").mark("add-task")

        table = ui.table(columns=COLUMNS, rows=rows).classes("w-full")
        table.add_slot("body", ROW_BODY)

        async def _load_saved_columns() -> None:
            try:
                raw = await ui.run_javascript(
                    f"localStorage.getItem({COLUMNS_STORAGE_KEY!r})",
                    timeout=2.0)
            except Exception:
                return
            if not raw:
                return
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                return
            if not isinstance(parsed, list):
                return
            valid = {c["name"] for c in toggleable_cols}
            hidden_cols.clear()
            hidden_cols.update(
                name for name in parsed
                if isinstance(name, str) and name in valid)
            for cname, cb in col_checks.items():
                cb.value = cname not in hidden_cols
            apply_columns(persist=False)

        ui.timer(0.1, _load_saved_columns, once=True)

        # ---- Quick-Detail right drawer (v1 wireframe 6.4) ---------------
        quick_drawer = ui.right_drawer(value=False, fixed=False, elevated=True) \
            .props("overlay bordered width=420") \
            .classes("bg-slate-900 border-l border-slate-800 p-4") \
            .mark("quicktask-drawer")
        quick_state = {"task_id": None, "sig": None}
        log_state = {"task_id": None}

        def close_quick_drawer() -> None:
            quick_state["task_id"] = None
            quick_state["sig"] = None
            quick_drawer.hide()
            for r in table.rows:
                r["selected"] = False
            table.update()

        def _on_key(e) -> None:
            if e.action.keydown and e.key.escape and quick_drawer.value:
                close_quick_drawer()

        ui.keyboard(on_key=_on_key)

        def render_quick_drawer(force: bool = False) -> None:
            tid = quick_state["task_id"]
            if tid is None:
                return
            task = db.get_task(tid)
            if task is None:
                close_quick_drawer()
                ui.notify("Task was deleted", type="warning")
                return
            runs = db.list_runs(tid)
            recent = runs[:3]
            sig = (
                task["status"], task["enabled"], task["omitted"],
                task["cron"], task["mode"], task["login_locked"],
                task["login_pending_run_id"], task["profile_reset_at"],
                tuple((r["id"], r["result"], r["started_at"]) for r in recent),
            )
            if not force and sig == quick_state["sig"]:
                return
            quick_state["sig"] = sig
            quick_drawer.clear()
            status = task["status"]
            blocked = bool(task["login_locked"]
                           or task["login_pending_run_id"] is not None)
            is_omitted = bool(task["omitted"])
            recipe_path = task["recipe_file"] or str(
                config.recipe_path_for(task["service"]))
            recipe_missing = (
                task["mode"] != "manual" and not Path(recipe_path).exists())
            with quick_drawer, ui.column().classes("w-full gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(
                        f"Task {task['id']}: {task['service']} / "
                        f"{task['user'] or '—'}"
                    ).classes("text-base font-semibold text-slate-100") \
                        .mark("quicktask-title")
                    ui.button(icon="close", on_click=close_quick_drawer) \
                        .props("flat dense round")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.badge(
                        status,
                        color=QUICK_STATUS_COLORS.get(status, "grey"),
                    ).mark("quicktask-status")
                    if is_omitted:
                        ui.badge("Omitted", color="amber") \
                            .mark("quicktask-omitted-badge")
                    if task["mode"] == "manual":
                        ui.badge("Manual", color="teal")
                    ui.label(
                        f"Enabled: {'yes' if task['enabled'] else 'no'} · "
                        f"Cron: {task['cron'] or '—'}"
                    ).classes("text-xs text-slate-400 font-mono")
                with ui.row().classes("items-center gap-1 text-xs"):
                    ui.label("Recipe:").classes("text-slate-400")
                    ui.link(
                        f"{Path(recipe_path).name}"
                        f"{' (missing)' if recipe_missing else ''}",
                        f"/recipes/{task['service']}",
                    ).classes("text-sky-400 hover:text-sky-300") \
                        .mark("quicktask-recipe")

                with ui.row().classes("items-center gap-2"):
                    async def _on_q_run(_e, t_id=tid) -> None:
                        prev_runs = db.list_runs(t_id)
                        prev_id = prev_runs[0]["id"] if prev_runs else 0
                        started = await orchestrator.start_run(t_id)
                        if not started:
                            ui.notify(
                                "Not started (already running/waiting?)",
                                type="warning")
                            refresh()
                            return
                        for _ in range(25):
                            cur_runs = db.list_runs(t_id)
                            if cur_runs and cur_runs[0]["id"] > prev_id:
                                ui.navigate.to(f"/runs/{cur_runs[0]['id']}")
                                return
                            await asyncio.sleep(0.1)
                        refresh()

                    def _on_q_pause(_e, t_id=tid) -> None:
                        if not orchestrator.pause_run(t_id):
                            ui.notify("No live runner to pause",
                                      type="warning")
                        refresh()

                    async def _on_q_stop(_e, t_id=tid) -> None:
                        if not await orchestrator.stop_run(t_id):
                            ui.notify("No live runner to stop",
                                      type="warning")
                        refresh()

                    async def _on_q_rerecord(_e, t_id=tid) -> None:
                        started = await orchestrator.start_run(
                            t_id, manual=True)
                        if started:
                            ui.notify(
                                "Manual capture started — open the session "
                                "to record", type="positive")
                        else:
                            ui.notify(
                                "Not started (already running/waiting?)",
                                type="warning")
                        refresh()

                    q_run = ui.button(
                        "Test", icon=ACTION_ICONS["run"],
                        on_click=_on_q_run,
                    ).props("no-caps dense color=primary") \
                        .mark("quicktask-run")
                    q_run.set_enabled(not blocked and status == "idle")
                    q_rerecord = ui.button(
                        "Capture", icon="fiber_manual_record",
                        on_click=_on_q_rerecord,
                    ).props("no-caps dense outline") \
                        .mark("quicktask-rerecord")
                    q_rerecord.set_enabled(not blocked and status == "idle")
                    q_pause = ui.button(
                        "Pause", icon=ACTION_ICONS["pause"],
                        on_click=_on_q_pause,
                    ).props("no-caps dense outline") \
                        .mark("quicktask-pause")
                    q_pause.set_enabled(status == "running")
                    q_stop = ui.button(
                        "Stop", icon=ACTION_ICONS["stop"],
                        on_click=_on_q_stop,
                    ).props("no-caps dense color=negative") \
                        .mark("quicktask-stop")
                    q_stop.set_enabled(status in ("running", "waiting"))
                    if recent and recent[0]["pause_reason"] == "step_failed":
                        latest_fail = recent[0]
                        fail_summary = _plain_outcome_summary(latest_fail)
                        if fail_summary:
                            ui.label(fail_summary).classes(
                                "w-full text-xs text-rose-300 bg-rose-500/10 "
                                "border border-rose-500/30 rounded px-2 py-1"
                            ).mark("quicktask-fail-summary")
                        ui.button(
                            "Repair recipe", icon="build",
                            on_click=lambda _e, s=task["service"], r_id=latest_fail["id"]:
                                ui.navigate.to(f"/recipes/{s}?run={r_id}"),
                        ).props("no-caps dense color=info") \
                            .mark("quicktask-repair")

                ui.separator().classes("bg-slate-800")
                ui.label("Recent runs").classes(
                    "text-xs font-semibold uppercase tracking-wider "
                    "text-slate-400")
                with ui.column().classes("w-full gap-1.5") \
                        .mark("quicktask-recent"):
                    if not recent:
                        ui.label("No runs yet.").classes(
                            "text-xs text-slate-500")
                    for r in recent:
                        rid = r["id"]
                        res = r["result"] or "running"
                        with ui.row().classes(
                                "w-full items-center justify-between text-xs"):
                            ui.label(
                                f"#{rid} · {res} · "
                                f"{(r['started_at'] or '—')[:16]}"
                            ).classes("font-mono text-slate-300")
                            if r["result"] is None:
                                ui.link("View run", f"/runs/{rid}").classes(
                                    "text-sky-400 hover:text-sky-300")

                ui.separator().classes("bg-slate-800")
                ui.label("Daemon controls").classes(
                    "text-xs font-semibold uppercase tracking-wider "
                    "text-slate-400")

                def _on_q_omit(_e, t_id=tid) -> None:
                    cur = db.get_task(t_id)
                    if cur is None:
                        close_quick_drawer()
                        refresh()
                        return
                    if not cur["omitted"] and cur["status"] != "idle":
                        ui.notify(
                            f"task {t_id} is {cur['status']}; "
                            "omit only while idle", type="warning")
                        refresh()
                        return
                    new_om = 0 if cur["omitted"] else 1
                    db.update_task(t_id, omitted=new_om)
                    scheduler.sync_task(t_id)
                    ui.notify(
                        "Task omitted from daemon (profile and history kept)"
                        if new_om else "Task restored to daemon")
                    if new_om and (omitted_select.value or "Included") == "Included":
                        close_quick_drawer()
                    else:
                        quick_state["sig"] = None
                    refresh()

                def _on_q_delete(_e, t_id=tid) -> None:
                    with ui.dialog() as confirm, ui.card().classes("w-96"):
                        confirm.open()
                        ui.label("Delete this task?").classes(
                            "text-h6 text-rose-400")
                        ui.label(
                            "The task row and its browser profile directory "
                            "will be deleted. Run history and downloads are "
                            "kept. Use Omit from daemon for a non-destructive "
                            "alternative.")
                        with ui.row().classes(
                                "w-full justify-end items-center gap-2"):
                            ui.button(
                                "Cancel", on_click=confirm.close
                            ).props("flat")
                            ok_btn = ui.button("Delete task") \
                                .mark("quicktask-delete-confirm") \
                                .props("color=negative")

                    def _confirm_del(_e2) -> None:
                        ok, error = db.delete_task(t_id)
                        confirm.close()
                        if ok:
                            scheduler.sync_task(t_id)
                            ui.notify("Task deleted")
                            close_quick_drawer()
                        else:
                            ui.notify(error, type="warning")
                        refresh()

                    ok_btn.on("click", _confirm_del)

                def _on_q_reset(_e, t_id=tid) -> None:
                    with ui.dialog() as confirm, ui.card().classes("w-96"):
                        confirm.open()
                        ui.label("Reset the profile?").classes("text-h6")
                        ui.label(
                            "The browser profile directory is deleted and "
                            "the next run cold-starts.")
                        with ui.row().classes(
                                "w-full justify-end items-center gap-2"):
                            ui.button(
                                "Cancel", on_click=confirm.close
                            ).props("flat")
                            ok_btn = ui.button("Reset") \
                                .mark("quicktask-reset-confirm") \
                                .props("color=primary")

                    def _confirm_reset(_e2) -> None:
                        ok, error = db.reset_profile(t_id)
                        confirm.close()
                        if ok:
                            ui.notify(
                                "Profile reset; the next run cold-starts")
                        else:
                            ui.notify(error, type="warning")
                        refresh()

                    ok_btn.on("click", _confirm_reset)

                def _on_q_clear_login(_e, t_id=tid) -> None:
                    cleared = db.clear_login_lock(t_id)
                    ui.notify(
                        "One login attempt allowed" if cleared
                        else "Not cleared: task must be idle and blocked")
                    refresh()

                with ui.column().classes("w-full gap-2"):
                    q_omit = ui.button(
                        "Restore to daemon" if is_omitted
                        else "Omit from daemon",
                        icon=("add_circle_outline" if is_omitted
                              else "remove_circle_outline"),
                        on_click=_on_q_omit,
                    ).props(
                        f"no-caps dense outline "
                        f"color={'primary' if is_omitted else 'warning'}"
                    ).classes("w-full").mark("quicktask-omit")
                    q_omit.set_enabled(is_omitted or status == "idle")

                    q_del = ui.button(
                        "Delete task", icon=ACTION_ICONS["delete"],
                        on_click=_on_q_delete,
                    ).props("no-caps dense outline color=negative") \
                        .classes("w-full").mark("quicktask-delete")
                    q_del.set_enabled(status == "idle")

                    q_reset = ui.button(
                        "Reset profile", icon=ACTION_ICONS["reset"],
                        on_click=_on_q_reset,
                    ).props("no-caps dense outline") \
                        .classes("w-full").mark("quicktask-reset")
                    q_reset.set_enabled(status == "idle")

                    q_clear = ui.button(
                        "Clear login block", icon="lock_open",
                        on_click=_on_q_clear_login,
                    ).props("no-caps dense outline") \
                        .classes("w-full").mark("quicktask-clear-login")
                    q_clear.set_enabled(
                        status == "idle" and bool(task["login_locked"]))

                ui.separator().classes("bg-slate-800")
                with ui.link("Full history", f"/tasks/{tid}") \
                        .classes(
                            "inline-flex items-center gap-1 text-sm "
                            "font-medium text-sky-400 hover:text-sky-300") \
                        .mark("quicktask-history"):
                    ui.icon("open_in_new").classes("text-base")

        # ---- Log section (level-aware views, round 2 D4/D5) --------------
        # A single header row: [toggle arrow] [Logs] [counts] [All]
        # [Errors (n)] [Warnings (m)] <space> [Copy]. The level views are
        # compact chip buttons (round 2 D4, replacing the old ui.tabs -
        # the log-tab-* markers stay) with the active chip in primary
        # and the rest grey-9; the running counts sit beside the title.
        # The pane is built inside the log-body wrapper, collapsed by
        # default (round 2 D5): the toggle arrow flips the hidden class
        # and its chevron, and the LogPane keeps following the run while
        # collapsed, so the header counts stay live.
        with ui.row().classes("w-full items-center gap-3"):
            log_toggle_btn = ui.button(icon="chevron_right") \
                .props("flat dense").mark("log-toggle")
            ui.label("Technical log").classes("text-h6").mark("log-title")
            log_source = ui.label("").classes(
                "text-xs text-slate-300 font-medium").mark("log-source")
            log_counts = ui.label("").classes(
                "text-xs text-slate-400").mark("log-counts")
            log_tab_all = ui.button("All", color="primary") \
                .props("size=sm").mark("log-tab-all")
            log_tab_err = ui.button("Errors (0)", color="grey-9") \
                .props("size=sm").mark("log-tab-error")
            log_tab_warn = ui.button("Warnings (0)", color="grey-9") \
                .props("size=sm").mark("log-tab-warning")
            ui.space()
            copy_btn = ui.button(icon="content_copy").mark("log-copy")
            with copy_btn:
                ui.tooltip("Copy the visible log lines")

        log_body = ui.column().classes("w-full gap-2 hidden") \
            .mark("log-body")
        with log_body:
            pane = LogPane(orchestrator, with_levels=True)
            pane.log.mark("log-view-all")
            pane.log_error.mark("log-view-error")
            pane.log_warning.mark("log-view-warning")

        # The active level view (D4: a closure var replaces the old
        # tabs' value - on_copy and the chip color sync read it).
        active_view = "all"
        chips = (("all", log_tab_all), ("error", log_tab_err),
                 ("warning", log_tab_warn))

        def set_active_view(view: str) -> None:
            """A level chip: switch the pane to that view and re-sync
            the chip colors (active primary, the rest grey-9)."""
            nonlocal active_view
            active_view = view
            pane.set_view(view)
            for name, chip in chips:
                chip.props(
                    f"color={'primary' if name == view else 'grey-9'}")

        for name, chip in chips:
            chip.on("click", lambda _e, view=name: set_active_view(view))

        def on_log_toggle(_e) -> None:
            """Toggle the log body (D5): flip the hidden class and the
            arrow's chevron; the pane keeps following the run while
            collapsed, so the header counts stay live."""
            if "hidden" in log_body.classes:
                log_body.classes(remove="hidden")
                log_toggle_btn.props("icon=expand_more")
            else:
                log_body.classes("hidden")
                log_toggle_btn.props("icon=chevron_right")

        log_toggle_btn.on("click", on_log_toggle)

        def on_copy(_e) -> None:
            """Copy the active log view's retained lines to the
            clipboard (the pane keeps the per-view line lists)."""
            lines = pane.lines[active_view]
            if lines:
                ui.clipboard.write("\n".join(lines))
                ui.notify(f"Copied {len(lines)} log line(s)")
            else:
                ui.notify("No log lines to copy", type="warning")

        copy_btn.on("click", on_copy)

        def refresh_log() -> None:
            """Follow the last clicked task's latest run when a task row
            was selected, else the most recent active/finished run overall."""
            sel_id = log_state["task_id"]
            if sel_id is not None:
                task = db.get_task(sel_id)
                run = _task_latest_run(db, sel_id)
            else:
                run = _default_run(db)
                task = db.get_task(run["task_id"]) if run is not None else None
            target_id = run["id"] if run is not None else None
            if pane.selected_run_id != target_id:
                pane.follow(run)
            log_source.set_text(_log_source_label(task, run))
            log_counts.set_text(
                f"{pane.error_count} errors · "
                f"{pane.warning_count} warnings")
            log_tab_err.set_text(f"Errors ({pane.error_count})")
            log_tab_warn.set_text(f"Warnings ({pane.warning_count})")

        refresh_log()

        def refresh() -> None:
            """DB poll (~2 s): rebuild the table, the queued badge, and
            the KPI strip, re-point the log pane at the run it should
            follow, refresh the log section's counts and chip labels,
            and apply the header System pill's local-only refresh
            (round 2 D2b piggyback: no network, so a task or recipe
            change that lands outside a re-check hook still reaches the
            pill on this poll)."""
            omitted_val = omitted_select.value or "Included"
            rows = build_rows(db, scheduler,
                              service=service_select.value or "All",
                              status=status_select.value or "All",
                              omitted=omitted_val)
            sel_id = quick_state["task_id"] if quick_drawer.value else None
            for r in rows:
                r["selected"] = (sel_id is not None and r["id"] == sel_id)
            table.rows = rows
            waiting = sum(1 for r in rows if r["status"] == "waiting")
            waiting_badge.set_text(f"{waiting} queued")
            waiting_badge.props(
                f"color={'orange' if waiting else 'grey'}")
            data = kpi_data(db, scheduler, omitted=omitted_val)
            set_kpi(kpi_tasks, *data["tasks"])
            set_kpi(kpi_downloads, *data["downloads"])
            set_kpi(kpi_next, *data["next_run"])
            if quick_state["task_id"] is not None and quick_drawer.value:
                render_quick_drawer()
            refresh_log()
            system_pill.refresh_local()

        service_select.on_value_change(lambda _e: refresh())
        status_select.on_value_change(lambda _e: refresh())
        omitted_select.on_value_change(lambda _e: refresh())
        ui.timer(REFRESH_INTERVAL, refresh)

        def on_row_click(e) -> None:
            """Row click -> toggle Quick-Detail right drawer (v1 wireframe 6.4)."""
            detail = e.args if isinstance(e.args, dict) else {}
            task_id = detail.get("id")
            if task_id is None:
                return
            if quick_drawer.value and quick_state["task_id"] == task_id:
                close_quick_drawer()
                return
            log_state["task_id"] = task_id
            quick_state["task_id"] = task_id
            quick_state["sig"] = None
            render_quick_drawer(force=True)
            quick_drawer.show()
            for r in table.rows:
                r["selected"] = (r["id"] == task_id)
            table.update()
            refresh_log()

        # The js_handler emits the CustomEvent's bare ``detail`` payload
        # (the rowaction contract; the User simulation's
        # ``trigger("rowclick", ...)`` delivers the same bare payload).
        table.on("rowclick", on_row_click,
                 js_handler="(event) => emit(event.detail)")

        async def on_run_filtered(_e) -> None:
            """Toolbar Run filtered: enqueue every *enabled*, non-omitted
            task in the filtered set (D3.2). The global semaphore serializes
            the runs; disabled, omitted, and already-active tasks are
            skipped and reported. D5/NFR-1: once the enqueued start_run
            coroutines have claimed their tasks, the page refresh is
            re-run immediately (below), so the rows' status badges follow
            the new state without waiting for the ~2 s poll."""
            rows = build_rows(db, scheduler,
                              service=service_select.value or "All",
                              status=status_select.value or "All",
                              omitted=omitted_select.value or "Included")
            enqueued = []
            skipped = []
            for row in rows:
                task = db.get_task(row["id"])
                if task is None:
                    continue
                if task["omitted"]:
                    skipped.append(f"{row['task']} (omitted)")
                    continue
                if not task["enabled"]:
                    skipped.append(f"{row['task']} (disabled)")
                    continue
                if task["login_locked"] or task["login_pending_run_id"] is not None:
                    skipped.append(f"{row['task']} (login blocked)")
                    continue
                if task["status"] in ("running", "waiting"):
                    skipped.append(f"{row['task']} (active)")
                    continue
                enqueued.append(row["task"])
                background_tasks.create(orchestrator.start_run(row["id"]))
            if enqueued:
                ui.notify(f"Run enqueued for {len(enqueued)} task(s)")
            if skipped:
                ui.notify("Skipped: " + ", ".join(skipped), type="warning")
            if not enqueued and not skipped:
                ui.notify("No tasks in the filtered set", type="warning")
            if enqueued:
                # The background start_run coroutines run to their first
                # suspension on the next loop turn, and each claims its
                # task (status -> running) before that suspension, so one
                # yield lets every claim land before the refresh reads.
                await asyncio.sleep(0)
                refresh()

        run_filtered_btn.on("click", on_run_filtered)

        def on_add_task(_e) -> None:
            """Toolbar Add task (D3.3): the create dialog."""
            open_task_dialog(db, scheduler, refresh,
                             on_saved=system_pill.request_recheck)

        add_task_btn.on("click", on_add_task)

        # New-task deep link (the recipe catalog's "New task" action, W3):
        # ?new_task=<service> opens the create dialog with the service
        # prefilled, read once per page load. The dialog's recipe-label
        # auto-update covers the rest (the service may have no task yet,
        # which is the point: the catalog row links here to start one).
        new_task_service = request.query_params.get("new_task")
        if new_task_service:
            open_task_dialog(db, scheduler, refresh,
                             service=new_task_service,
                             on_saved=system_pill.request_recheck)

        def confirm_baseline_accept(task_id, run_id, warning, task_label):
            with ui.dialog() as dialog, ui.card():
                ui.label(f"Accept {warning} for {task_label}?").classes("text-h6")
                ui.label(
                    "Only this baseline aspect advances. Other fields and warnings are unchanged."
                ).classes("text-sm text-slate-400")
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button("Cancel", on_click=dialog.close)

                    def accept():
                        try:
                            db.accept_baseline_warning(task_id, run_id, warning)
                        except ValueError as error:
                            ui.notify(str(error), type="warning")
                        else:
                            dialog.close()
                            ui.notify("Baseline accepted", type="positive")
                            refresh()

                    ui.button("Accept", on_click=accept).props("color=primary").mark(
                        f"baseline-accept-confirm-{warning}")
            dialog.open()

        async def on_row_action(e) -> None:
            """Row action buttons (D3.2/D3.3): Run/Pause/Resume / Stop /
            Edit / View run, routed from the body-slot icon buttons
            through the ``rowaction`` CustomEvent (see ROW_BODY). Run
            now works for disabled tasks too (manual one-off, schedule
            unchanged); Pause sends the runner the manual-pause signal
            (pause at the next step boundary) and, like Stop, only
            reaches a live runner; Resume sends the paused run's
            control socket the protocol ``resume`` (the session page's
            own path) - its payload ``id`` is the run id, not the task
            id. The claim inside start_run stays the authoritative
            double-start guard. Edit opens the D3.3 task dialog (cron +
            enabled). View run navigates same-tab to the run's session
            page (``/runs/<run_id>``); its payload ``id`` is the row's
            newest run id (live first, else the last finished one - the
            run id, not the task id)."""
            detail = e.args if isinstance(e.args, dict) else {}
            if detail.get("action") == "baseline_accept":
                confirm_baseline_accept(
                    detail.get("id"), detail.get("run_id"),
                    detail.get("warning"), detail.get("task", detail.get("id")))
                return
            if detail.get("action") == "view-run":
                # The navigation leaves the page, so do not refresh. The
                # None guard covers the edge where the run row was just
                # finalized; it self-heals on the next ~2 s poll.
                run_id = detail.get("id")
                if run_id is None:
                    ui.notify(f"{detail.get('task')}: no run",
                              type="warning")
                    return
                ui.navigate.to(f"/runs/{run_id}")
                return
            if detail.get("action") == "resume":
                # The payload id is the run id (the row's active run):
                # the resume goes to that run's control socket, the same
                # path the session page's Resume button uses. A dead
                # socket (the pause resolved, the run ended) degrades to
                # a notify; the ~2 s poll shows the true state.
                run = (db.get_run(detail.get("id"))
                       if detail.get("id") is not None else None)
                if run is None or not control_sock_alive(run):
                    ui.notify(f"{detail.get('task')}: no active pause to "
                              "resume", type="warning")
                else:
                    try:
                        await asyncio.to_thread(
                            send_action, run["control_sock"], "resume")
                    except ControlError:
                        ui.notify(f"{detail.get('task')}: the run ended "
                                  "while resuming", type="warning")
                refresh()
                return
            task_id = detail.get("id")
            if task_id is None:
                return
            if detail.get("action") == "run":
                started = await orchestrator.start_run(task_id)
                if not started:
                    ui.notify(f"{detail.get('task', task_id)}: not started "
                              "(already running/waiting?)", type="warning")
            elif detail.get("action") == "pause":
                paused = orchestrator.pause_run(task_id)
                if not paused:
                    ui.notify(f"{detail.get('task', task_id)}: no live "
                              "runner to pause", type="warning")
            elif detail.get("action") == "stop":
                stopped = await orchestrator.stop_run(task_id)
                if not stopped:
                    ui.notify(f"{detail.get('task', task_id)}: no live "
                              "runner to stop", type="warning")
            elif detail.get("action") == "edit":
                open_task_dialog(db, scheduler, refresh, task_id=task_id,
                                 on_saved=system_pill.request_recheck)
                return
            # Refresh immediately so the button states (the morphing
            # button per status, Stop enabled while running or waiting)
            # follow the new status without waiting for the ~2 s poll.
            refresh()

        # The js_handler emits the CustomEvent's bare ``detail`` payload:
        # with the ``["detail"]`` args spec instead, the client only
        # filters the event's fields and the server receives
        # ``{"detail": ...}`` (wrapped), which the handler above does not
        # expect. The bare payload is also exactly what the User
        # simulation's ``trigger("rowaction", ...)`` delivers, so both
        # paths agree on the contract.
        table.on("rowaction", on_row_action,
                 js_handler="(event) => emit(event.detail)")

        ui.context.client.on_disconnect(pane.close)
