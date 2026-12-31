"""SQLite data layer for the daemon.

WAL mode with a busy_timeout; writers are split by table (orchestrator owns
Task/Run lifecycle, the runner owns PageStatus/Download, the UI owns Task CRUD
and Settings) and all writes are short. The legacy batch tables (``Service``,
``PageStatus_<service>_RunN``) are left untouched in the same file: they are
runtime status, not an archive (decision 7).
"""

import configparser
import json
import os
import shutil
import sqlite3
import threading
from datetime import datetime

from . import baseline
from . import config
from .variables import validate_window


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# Task execution modes: 'auto' runs the recipe's step loop; 'manual' opens a
# user-driven browser session (runner._run_manual_session) with vault
# clipboard assist and recipe training.
TASK_MODES = ("auto", "manual")


def _normalize_mode(value):
    """The task's execution mode, normalized and validated.

    Whitespace- and case-insensitive; anything other than auto/manual is an
    error (a silent default would hide a typo the operator typed)."""
    mode = str(value if value is not None else "auto").strip().lower()
    if mode not in TASK_MODES:
        raise ValueError(
            f"task mode must be one of {', '.join(TASK_MODES)} (got {mode!r})")
    return mode


def _normalize_start_url(value):
    """The optional session start URL: None/blank -> None, else a stripped string."""
    if value is None:
        return None
    url = str(value).strip()
    return url or None


def _normalize_stale_after_days(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("stale_after_days must be NULL or a non-negative integer")
    return value


SCHEMA = """
CREATE TABLE IF NOT EXISTS Task (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service TEXT NOT NULL,
    user TEXT NOT NULL,
    recipe_file TEXT,
    enabled INTEGER NOT NULL DEFAULT 0,
    cron TEXT,
    last_run TEXT,
    next_run TEXT,
    status TEXT NOT NULL DEFAULT 'idle',
    profile_dir TEXT,
    profile_reset_at TEXT,
    date_window_days INTEGER NOT NULL DEFAULT 90,
    login_failures INTEGER NOT NULL DEFAULT 0,
    login_failure_limit INTEGER NOT NULL DEFAULT 2,
    login_locked INTEGER NOT NULL DEFAULT 0,
    login_cycle_active INTEGER NOT NULL DEFAULT 0,
    login_pending_run_id INTEGER,
    mode TEXT NOT NULL DEFAULT 'auto',
    start_url TEXT,
    omitted INTEGER NOT NULL DEFAULT 0,
    last_new_doc_at TEXT,
    last_candidate_count INTEGER,
    last_dom_fingerprint TEXT,
    row_list_digest TEXT,
    date_order_pattern_json TEXT,
    stale_after_days INTEGER DEFAULT 40,
    created_at TEXT,
    updated_at TEXT,
    UNIQUE (service, user)
);
CREATE TABLE IF NOT EXISTS Run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    pid INTEGER,
    display INTEGER,
    novnc_port INTEGER,
    log_path TEXT,
    control_sock TEXT,
    started_at TEXT,
    ended_at TEXT,
    result TEXT,
    pause_reason TEXT,
    pause_prompt TEXT,
    pause_context TEXT,
    pause_deadline_at TEXT,
    notes TEXT,
    collection_outcome TEXT,
    date_from TEXT,
    recipe_sha256 TEXT,
    baseline_evidence_json TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS RunVncSecret (
    run_id INTEGER PRIMARY KEY,
    password TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES Run(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS PageStatus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    step_number INTEGER,
    locator_action TEXT,
    interactive_elements TEXT,
    screenshot_path TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS Download (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    task_id INTEGER,
    url TEXT,
    filename TEXT,
    size INTEGER,
    sha256 TEXT,
    saved_path TEXT,
    created_at TEXT,
    duplicate_of_id INTEGER,
    state TEXT NOT NULL DEFAULT 'consumed',
    staged_path TEXT,
    source_identity TEXT,
    revision_sha256 TEXT,
    delivery_attempts INTEGER,
    source_key TEXT
);
CREATE TABLE IF NOT EXISTS Settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS ProviderRequestClock (
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,
    last_at_ms INTEGER NOT NULL CHECK(last_at_ms >= 0),
    PRIMARY KEY (provider, kind)
);
CREATE TABLE IF NOT EXISTS BaselineEvent (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    run_id INTEGER NOT NULL,
    warning TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES Task(id) ON DELETE CASCADE,
    FOREIGN KEY (run_id) REFERENCES Run(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_baseline_event_task_run
    ON BaselineEvent(task_id, run_id);
"""


class Database:
    def __init__(self, path=None):
        self.path = str(path or config.DB_FILE)
        config.ensure_dirs()
        # One connection shared by every daemon thread (event loop, anyio
        # worker threads, APScheduler). check_same_thread=False alone does
        # NOT serialize statement use: concurrent execute/fetch on the same
        # connection corrupts statement state (IndexError / InterfaceError -
        # the C6 noVNC incident), so every access below takes self._lock.
        # WAL + busy_timeout additionally cover the runner subprocesses,
        # which open their own connections to the same file.
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=30000")
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()
            from .pacing import seed_legacy_request_clocks
            seed_legacy_request_clocks(self)

    def _migrate(self):
        """Additive column migrations for pre-existing DBs (D3.4).

        The schema above is ``CREATE TABLE IF NOT EXISTS`` only, so a DB file
        created before a column was added keeps the old layout; each new
        column gets a one-time ``ALTER TABLE`` guarded by a
        ``PRAGMA table_info`` check (idempotent, no migration framework)."""
        with self._lock:
            cols = {r["name"] for r in
                    self.conn.execute("PRAGMA table_info(Task)").fetchall()}
            if "profile_reset_at" not in cols:
                self.conn.execute(
                    "ALTER TABLE Task ADD COLUMN profile_reset_at TEXT")
            for name, definition in {
                "date_window_days": "INTEGER NOT NULL DEFAULT 90",
                "login_failures": "INTEGER NOT NULL DEFAULT 0",
                "login_failure_limit": "INTEGER NOT NULL DEFAULT 2",
                "login_locked": "INTEGER NOT NULL DEFAULT 0",
                "login_cycle_active": "INTEGER NOT NULL DEFAULT 0",
                "login_pending_run_id": "INTEGER",
                "mode": "TEXT NOT NULL DEFAULT 'auto'",
                "start_url": "TEXT",
                "omitted": "INTEGER NOT NULL DEFAULT 0",
                "last_new_doc_at": "TEXT",
                "last_candidate_count": "INTEGER",
                "last_dom_fingerprint": "TEXT",
                "row_list_digest": "TEXT",
                "date_order_pattern_json": "TEXT",
                "stale_after_days": "INTEGER DEFAULT 40",
            }.items():
                if name not in cols:
                    self.conn.execute(
                        f"ALTER TABLE Task ADD COLUMN {name} {definition}")

            if "login_cycle_active" not in cols:
                # Old candidates cannot distinguish a cleared limit-one task
                # from success. Preserve its cap conservatively until fresh
                # session proof.
                self.conn.execute(
                    """UPDATE Task SET login_cycle_active=1
                       WHERE login_failures>0 OR login_locked=1
                         OR login_pending_run_id IS NOT NULL
                         OR login_failure_limit=1""")

            download_cols = {r["name"] for r in
                             self.conn.execute("PRAGMA table_info(Download)")}
            for name, definition in {
                "state": "TEXT NOT NULL DEFAULT 'consumed'",
                "staged_path": "TEXT",
                "source_identity": "TEXT",
                "revision_sha256": "TEXT",
                "delivery_attempts": "INTEGER",
                "source_key": "TEXT",
            }.items():
                if name not in download_cols:
                    self.conn.execute(
                        f"ALTER TABLE Download ADD COLUMN {name} {definition}")

            run_cols = {r["name"] for r in
                        self.conn.execute("PRAGMA table_info(Run)")}
            for name, definition in {
                "collection_outcome": "TEXT",
                "date_from": "TEXT",
                "recipe_sha256": "TEXT",
                "baseline_evidence_json": "TEXT",
                "warnings_json": "TEXT NOT NULL DEFAULT '[]'",
            }.items():
                if name not in run_cols:
                    self.conn.execute(
                        f"ALTER TABLE Run ADD COLUMN {name} {definition}")
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS download_notice_revision "
                "ON Download(task_id, source_identity, revision_sha256)")

    # ---- Task -------------------------------------------------------------
    def create_task(self, service, user, recipe_file=None, enabled=False,
                    cron=None, profile_dir=None, date_window_days=90,
                    mode="auto", start_url=None, stale_after_days=40):
        validate_window(date_window_days)
        task_mode = _normalize_mode(mode)
        start = _normalize_start_url(start_url)
        stale_after_days = _normalize_stale_after_days(stale_after_days)
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO Task (service, user, recipe_file, enabled, cron, status,
                                      profile_dir, date_window_days, mode, start_url,
                                      stale_after_days, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'idle', ?, ?, ?, ?, ?, ?, ?)""",
                (service, user, recipe_file, int(bool(enabled)), cron,
                 profile_dir, date_window_days, task_mode, start, stale_after_days,
                 now(), now()),
            )
            lastrowid = cur.lastrowid
            self.conn.commit()
        return lastrowid

    def get_task(self, task_id):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Task WHERE id=?", (task_id,)).fetchone()

    def get_task_by_service_user(self, service, user):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Task WHERE service=? AND user=?",
                (service, user)).fetchone()

    def list_tasks(self):
        with self._lock:
            return self.conn.execute("SELECT * FROM Task ORDER BY id").fetchall()

    def update_task(self, task_id, **fields):
        if not fields:
            return
        if "date_window_days" in fields:
            validate_window(fields["date_window_days"])
        if "mode" in fields:
            fields["mode"] = _normalize_mode(fields["mode"])
        if "start_url" in fields:
            fields["start_url"] = _normalize_start_url(fields["start_url"])
        if "stale_after_days" in fields:
            fields["stale_after_days"] = _normalize_stale_after_days(
                fields["stale_after_days"])
        fields["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [task_id]
        with self._lock:
            self.conn.execute(f"UPDATE Task SET {cols} WHERE id=?", vals)
            self.conn.commit()

    def set_task_status(self, task_id, status):
        with self._lock:
            self.conn.execute(
                "UPDATE Task SET status=?, updated_at=? WHERE id=?",
                (status, now(), task_id))
            self.conn.commit()

    def reset_profile(self, task_id):
        """Delete the task's browser profile so the next run cold-starts (D3.4).

        Rejected unless the task is ``idle`` (locked decision 8: a reset
        under a live runner would race its profile lock). Removes the
        profile dir if present and records ``profile_reset_at`` either way.
        Returns ``(ok, error)``."""
        task = self.get_task(task_id)
        if task is None:
            return False, f"task {task_id} does not exist"
        if task["status"] != "idle":
            return False, (f"task {task_id} is {task['status']}; "
                           "reset the profile only while idle")
        profile = task["profile_dir"]
        if profile:
            try:
                profile = config.confined_profile_dir(profile)
            except ValueError as e:
                return False, str(e)
            if os.path.isdir(profile):
                try:
                    shutil.rmtree(profile)
                except OSError as e:
                    return False, f"could not remove {profile}: {e}"
        self.update_task(task_id, profile_reset_at=now())
        return True, None

    def delete_task(self, task_id):
        task = self.get_task(task_id)
        if task is None:
            return False, f"task {task_id} does not exist"
        if task["status"] != "idle":
            return False, (f"task {task_id} is {task['status']}; "
                           "delete only while idle")
        profile = task["profile_dir"]
        if profile:
            try:
                profile = config.confined_profile_dir(profile)
            except ValueError as e:
                return False, str(e)
            if os.path.isdir(profile):
                try:
                    shutil.rmtree(profile)
                except OSError as e:
                    return False, f"could not remove {profile}: {e}"
        with self._lock:
            self.conn.execute("DELETE FROM Task WHERE id=?", (task_id,))
            self.conn.commit()
        return True, None

    def claim_task_run(self, task_id):
        """Atomically mark a task ``running`` unless it is already running/waiting.

        Returns True when this caller won the claim (the DB row lock of the
        orchestration flow)."""
        with self._lock:
            cur = self.conn.execute(
                """UPDATE Task SET status='running', updated_at=?
                   WHERE id=? AND status NOT IN ('running','waiting')
                     AND login_locked=0 AND login_pending_run_id IS NULL""",
                (now(), task_id))
            won = cur.rowcount == 1
            self.conn.commit()
        return won

    def release_task_run(self, task_id):
        """Do not let a rejected contender release another runner's task."""
        with self._lock:
            self.conn.execute(
                """UPDATE Task SET status='idle', updated_at=? WHERE id=?
                   AND NOT EXISTS (SELECT 1 FROM Run WHERE task_id=?
                                   AND result IS NULL)""",
                (now(), task_id, task_id))
            self.conn.commit()

    def reserve_login_attempt(self, task_id, run_id, limit):
        """Commit the attempt before dispatch. An uncertain submit consumes it."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("login failure limit must be a positive integer")
        with self._lock:
            cur = self.conn.execute(
                """UPDATE Task SET login_failures=login_failures+1,
                       login_cycle_active=1,
                       login_failure_limit=CASE
                         WHEN login_failures>0 OR login_cycle_active=1
                         THEN MIN(login_failure_limit,?) ELSE ? END,
                       login_pending_run_id=?, updated_at=?
                   WHERE id=? AND login_locked=0 AND login_pending_run_id IS NULL
                     AND login_failures < CASE
                         WHEN login_failures>0 OR login_cycle_active=1
                         THEN MIN(login_failure_limit,?) ELSE ? END""",
                (limit, limit, run_id, now(), task_id, limit, limit))
            reserved = cur.rowcount == 1
            if not reserved:
                self.conn.execute(
                    """UPDATE Task SET login_locked=1, login_cycle_active=1,
                           login_failure_limit=MIN(login_failure_limit,?),
                           updated_at=?
                       WHERE id=? AND login_pending_run_id IS NULL
                         AND login_failures>=MIN(login_failure_limit,?)""",
                    (limit, now(), task_id, limit))
            self.conn.commit()
        return reserved

    def settle_login_attempt(self, task_id, run_id):
        """Consume an unproven submission once, including crash recovery."""
        with self._lock:
            cur = self.conn.execute(
                """UPDATE Task SET login_pending_run_id=NULL,
                       login_locked=CASE WHEN login_failures>=login_failure_limit
                                         THEN 1 ELSE login_locked END,
                       updated_at=? WHERE id=? AND login_pending_run_id=?""",
                (now(), task_id, run_id))
            settled = cur.rowcount == 1
            self.conn.commit()
        return settled

    def login_succeeded(self, task_id, run_id):
        """Only an explicit session proof resets the consecutive budget."""
        with self._lock:
            cur = self.conn.execute(
                """UPDATE Task SET login_failures=0, login_locked=0,
                       login_cycle_active=0, login_pending_run_id=NULL,
                       updated_at=? WHERE id=?
                       AND login_locked=0
                       AND (login_pending_run_id IS NULL
                            OR login_pending_run_id=?)
                       AND EXISTS (SELECT 1 FROM Run WHERE id=? AND task_id=?
                                   AND result IS NULL)""",
                (now(), task_id, run_id, run_id, task_id))
            succeeded = cur.rowcount == 1
            self.conn.commit()
        return succeeded

    def clear_login_lock(self, task_id):
        """Grant one further attempt. Preserve profile and scheduling intent."""
        with self._lock:
            cur = self.conn.execute(
                """UPDATE Task SET login_locked=0, login_cycle_active=1,
                       login_failures=MAX(0, login_failure_limit-1), updated_at=?
                   WHERE id=? AND status='idle' AND login_locked=1
                     AND login_pending_run_id IS NULL""", (now(), task_id))
            cleared = cur.rowcount == 1
            self.conn.commit()
        return cleared

    def import_ini(self, ini_paths=None, default_cron="0 0 1 * *",
                   force=False):
        """One-time import of the ``[Playwright]`` sections into Tasks.

        Imported tasks are created disabled (decision 7: "disabled until
        confirmed in the UI") with a default monthly cron. Without
        ``force`` this runs only when the Task table is still empty (the
        first-start import); with ``force=True`` (the onboarding wizard's
        re-import, M4 C2) the empty-table guard is skipped while the
        existing (service, user) duplicate guard still applies, so only
        pairs missing from the table are added - including ones the user
        deleted. Duplicate (service, user) pairs across files are imported
        only once. Returns the number of tasks created.
        """
        with self._lock:
            already = self.conn.execute(
                "SELECT COUNT(*) c FROM Task").fetchone()["c"]
        if not force and already:
            return 0
        created = 0
        for ini in (ini_paths if ini_paths is not None else config.INI_FILES):
            ini = str(ini)
            if not os.path.exists(ini):
                continue
            parser = configparser.ConfigParser()
            parser.read(ini, encoding="utf-8")
            if not parser.has_section("Playwright"):
                continue
            for service, users_raw in parser["Playwright"].items():
                users = ([u.strip() for u in users_raw.split(",") if u.strip()]
                         if users_raw.strip() else [""])
                for user in users:
                    if self.get_task_by_service_user(service, user) is not None:
                        continue
                    # recipe_file is left NULL: the runner resolves the
                    # (overlay-aware) recipe path at run time, so the column
                    # is not a stale snapshot of the built-in path.
                    self.create_task(
                        service, user,
                        enabled=False, cron=default_cron,
                        profile_dir=str(config.profile_dir_for(service, user)))
                    created += 1
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO Settings (key, value) "
                "VALUES ('ini_imported', '1')")
            self.conn.commit()
        return created

    def reconcile_recipe_files(self):
        """Reset ``Task.recipe_file`` to NULL where it holds the auto-populated
        built-in default for the service.

        Newer tasks store NULL (the runner resolves the overlay-aware path at
        run time); older rows captured the built-in path at creation. Resetting
        those to NULL keeps the column from being a stale snapshot and lets a
        recipe overlay (``BC_RECIPE_EXTRA_DIR``) shadow take effect for
        existing tasks. An explicitly stored non-default path (manual DB edit)
        is preserved. Idempotent."""
        with self._lock:
            for row in self.conn.execute(
                    "SELECT id, service, recipe_file FROM Task").fetchall():
                stored = row["recipe_file"]
                if stored is None:
                    continue
                if stored == str(config.recipe_builtin_path_for(row["service"])):
                    self.conn.execute(
                        "UPDATE Task SET recipe_file=NULL, updated_at=? "
                        "WHERE id=?",
                        (now(), row["id"]))
            self.conn.commit()

    # ---- Run --------------------------------------------------------------
    def create_run(self, task_id, pid=None, display=None, novnc_port=None,
                   log_path=None, control_sock=None, recipe_sha256=None):
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO Run (task_id, pid, display, novnc_port, log_path,
                                    control_sock, started_at, recipe_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (task_id, pid, display, novnc_port, log_path, control_sock,
                 now(), recipe_sha256))
            lastrowid = cur.lastrowid
            self.conn.commit()
        return lastrowid

    def get_run(self, run_id):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Run WHERE id=?", (run_id,)).fetchone()

    def get_run_for_pid(self, task_id, pid):
        """Latest Run row of a task created by the given pid.

        The orchestrator matches the runner subprocess it spawned (whose pid
        it knows) to the Run row the runner itself created."""
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Run WHERE task_id=? AND pid=? "
                "ORDER BY id DESC LIMIT 1",
                (task_id, pid)).fetchone()

    def update_run(self, run_id, **fields):
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [run_id]
        with self._lock:
            if fields.get("result") is not None:
                self.conn.execute(
                    "DELETE FROM RunVncSecret WHERE run_id=?", (run_id,))
            self.conn.execute(f"UPDATE Run SET {cols} WHERE id=?", vals)
            self.conn.commit()

    def _update_baseline_fields(self, task_id, fields, updated_at):
        date_order_pattern = fields.get("date_order_pattern_json")
        if isinstance(date_order_pattern, dict):
            date_order_pattern = json.dumps(date_order_pattern, ensure_ascii=False)
        self.conn.execute(
            """UPDATE Task SET
               last_new_doc_at=COALESCE(?, last_new_doc_at),
               last_candidate_count=COALESCE(?, last_candidate_count),
               last_dom_fingerprint=COALESCE(?, last_dom_fingerprint),
               row_list_digest=COALESCE(?, row_list_digest),
               date_order_pattern_json=COALESCE(?, date_order_pattern_json),
               updated_at=?
               WHERE id=?""",
            (fields.get("last_new_doc_at"),
             fields.get("last_candidate_count"),
             fields.get("last_dom_fingerprint"),
             fields.get("row_list_digest"), date_order_pattern,
             updated_at, task_id))

    def finalize_run_baseline(self, run_id, task_id, *, result, ended_at,
                              collection_outcome, date_from, evidence_document,
                              warnings, task_fields):
        with self._lock, self.conn:
            if result is not None:
                self.conn.execute(
                    "DELETE FROM RunVncSecret WHERE run_id=?", (run_id,))
            self.conn.execute(
                """UPDATE Run SET result=?, ended_at=?, collection_outcome=?,
                   date_from=?, baseline_evidence_json=?, warnings_json=?
                   WHERE id=?""",
                (result, ended_at, collection_outcome, date_from,
                 json.dumps(evidence_document, ensure_ascii=False),
                 json.dumps(warnings), run_id))
            if task_fields:
                self._update_baseline_fields(task_id, task_fields, ended_at)

    def accept_baseline_warning(self, task_id, run_id, warning):
        if warning not in baseline.ACCEPT_FIELDS:
            raise ValueError(f"unknown baseline warning: {warning}")
        with self._lock, self.conn:
            task = self.conn.execute(
                "SELECT id FROM Task WHERE id=?", (task_id,)).fetchone()
            run = self.conn.execute(
                "SELECT * FROM Run WHERE id=? AND task_id=?",
                (run_id, task_id)).fetchone()
            if task is None or run is None:
                raise ValueError("task/run not found for baseline acceptance")
            latest = self.conn.execute(
                "SELECT id FROM Run WHERE task_id=? ORDER BY id DESC LIMIT 1",
                (task_id,)).fetchone()
            if latest is None or latest["id"] != run_id:
                raise ValueError("only the latest run warning can be accepted")
            warnings = json.loads(run["warnings_json"] or "[]")
            if warning not in warnings:
                raise ValueError("baseline warning is not active on this run")
            document = json.loads(run["baseline_evidence_json"] or "null")
            if warning == baseline.DATE_ORDER_WARNING:
                date_order = document.get("date_order") if isinstance(document, dict) else None
                if not isinstance(date_order, dict) or not date_order:
                    raise ValueError(
                        "date_order acceptance requires top-level date_order evidence")
                evidence = document
            else:
                if (not isinstance(document, dict)
                        or document.get("evaluated") is not True
                        or len(document.get("snapshots") or []) != 1):
                    raise ValueError(
                        "baseline acceptance requires one evaluated snapshot")
                evidence = document["snapshots"][0]
            accepted_at = now()
            fields = baseline.accepted_fields(warning, evidence, accepted_at)
            self._update_baseline_fields(task_id, fields, accepted_at)
            remaining = [item for item in baseline.WARNING_ORDER
                         if item in warnings and item != warning]
            self.conn.execute(
                "UPDATE Run SET warnings_json=? WHERE id=?",
                (json.dumps(remaining), run_id))
            cursor = self.conn.execute(
                """INSERT INTO BaselineEvent (task_id, run_id, warning, created_at)
                   VALUES (?, ?, ?, ?)""",
                (task_id, run_id, warning, accepted_at))
            return {
                "fields": fields,
                "warnings": remaining,
                "event_id": cursor.lastrowid,
            }

    def list_baseline_events(self, task_id):
        with self._lock:
            return self.conn.execute(
                """SELECT * FROM BaselineEvent WHERE task_id=? ORDER BY id""",
                (task_id,)).fetchall()

    def set_run_vnc_password(self, run_id, password) -> None:
        """Store one live run's RFB password outside general Run rows."""
        if not password:
            raise ValueError("empty VNC password")
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO RunVncSecret (run_id, password) "
                "VALUES (?, ?)", (run_id, password))
            self.conn.commit()

    def get_run_vnc_password(self, run_id):
        """Return the live run's RFB password, or None when absent/ended."""
        with self._lock:
            row = self.conn.execute(
                "SELECT password FROM RunVncSecret WHERE run_id=?",
                (run_id,)).fetchone()
        return row["password"] if row is not None else None

    def list_runs(self, task_id=None):
        with self._lock:
            if task_id is None:
                return self.conn.execute(
                    "SELECT * FROM Run ORDER BY id DESC").fetchall()
            return self.conn.execute(
                "SELECT * FROM Run WHERE task_id=? ORDER BY id DESC",
                (task_id,)).fetchall()

    def list_active_runs(self):
        """Runs that have not been finalized yet (result IS NULL), i.e. the
        runner subprocess is expected to still own them."""
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Run WHERE result IS NULL ORDER BY id").fetchall()

    def list_waiting_runs(self):
        """Active runs currently paused, awaiting operator interaction."""
        with self._lock:
            return self.conn.execute(
                "SELECT r.* FROM Run r "
                "JOIN Task t ON t.id = r.task_id "
                "WHERE r.result IS NULL AND r.pause_reason IS NOT NULL "
                "AND t.status = 'waiting' ORDER BY r.id").fetchall()

    def has_live_novnc_port(self, port):
        """True when ``port`` is the ``novnc_port`` of a live Run row
        (``result IS NULL``) - the vncproxy's row-level allowlist check."""
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM Run WHERE novnc_port = ? AND result IS NULL "
                "LIMIT 1",
                (port,)).fetchone()
        return row is not None

    # ---- PageStatus -------------------------------------------------------
    def insert_page_status(self, run_id, step_number, locator_action=None,
                           interactive_elements=None, screenshot_path=None, error=None):
        with self._lock:
            self.conn.execute(
                """INSERT INTO PageStatus (run_id, step_number, locator_action,
                                           interactive_elements, screenshot_path,
                                           error)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (run_id, step_number,
                 json.dumps(locator_action) if isinstance(locator_action, (dict, list)) else locator_action,
                 json.dumps(interactive_elements) if isinstance(interactive_elements, (dict, list)) else interactive_elements,
                 screenshot_path,
                 json.dumps(error) if isinstance(error, (dict, list)) else error))
            self.conn.commit()

    def list_page_status(self, run_id):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM PageStatus WHERE run_id=? "
                "ORDER BY step_number, id",
                (run_id,)).fetchall()

    # ---- Download ---------------------------------------------------------
    def insert_download(self, run_id, task_id, url, filename, size, sha256,
                        saved_path, duplicate_of_id=None, *,
                        state="consumed", staged_path=None, source_identity=None,
                        revision_sha256=None, source_key=None):
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO Download (run_id, task_id, url, filename, size,
                                         sha256, saved_path, created_at,
                                         duplicate_of_id, state, staged_path,
                                         source_identity, revision_sha256,
                                         source_key)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_id, task_id, url, filename, size, sha256, saved_path, now(),
                 duplicate_of_id, state, staged_path, source_identity,
                 revision_sha256, source_key))
            lastrowid = cur.lastrowid
            self.conn.commit()
        return lastrowid

    def get_download(self, download_id):
        """The Download row with the given id, or None."""
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Download WHERE id=?", (download_id,)).fetchone()

    def set_download_state(self, download_id, state):
        with self._lock:
            self.conn.execute("UPDATE Download SET state=? WHERE id=?",
                              (state, download_id))
            self.conn.commit()

    def increment_download_attempts(self, download_id):
        with self._lock:
            self.conn.execute(
                "UPDATE Download SET "
                "delivery_attempts=COALESCE(delivery_attempts, 0) + 1 "
                "WHERE id=?",
                (download_id,))
            self.conn.commit()

    def pending_downloads(self):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Download WHERE state!='consumed' ORDER BY id"
            ).fetchall()

    def find_download_by_sha(self, task_id, sha256):
        """First Download row for this task with the given sha256 (dedup key)."""
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Download WHERE task_id=? AND sha256=? ORDER BY id",
                (task_id, sha256)).fetchone()

    def find_notice_revision(self, task_id, source_identity, revision_sha256):
        """First published row for this task's source+revision pair (notice dedup key)."""
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM Download WHERE task_id=? AND source_identity=? "
                "AND revision_sha256=? AND duplicate_of_id IS NULL ORDER BY id",
                (task_id, source_identity, revision_sha256)).fetchone()

    def known_source_keys(self, task_id):
        """Source keys already committed for this task; old rows stay unknown."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT DISTINCT source_key FROM Download "
                "WHERE task_id=? AND source_key IS NOT NULL",
                (task_id,)).fetchall()
        return {r["source_key"] for r in rows}

    def list_downloads(self, run_id=None, task_id=None):
        with self._lock:
            if run_id is not None:
                return self.conn.execute(
                    "SELECT * FROM Download WHERE run_id=? ORDER BY id",
                    (run_id,)).fetchall()
            if task_id is not None:
                return self.conn.execute(
                    "SELECT * FROM Download WHERE task_id=? ORDER BY id",
                    (task_id,)).fetchall()
            return self.conn.execute(
                "SELECT * FROM Download ORDER BY id").fetchall()

    @staticmethod
    def _request_clock_identity(provider, kind):
        if (not isinstance(provider, str) or not 1 <= len(provider) <= 128
                or not isinstance(kind, str) or not 1 <= len(kind) <= 32):
            raise ValueError("invalid request clock identity")
        return provider, kind

    def get_request_clock(self, provider, kind):
        provider, kind = self._request_clock_identity(provider, kind)
        with self._lock:
            row = self.conn.execute(
                "SELECT last_at_ms FROM ProviderRequestClock "
                "WHERE provider=? AND kind=?", (provider, kind)).fetchone()
        return None if row is None else row["last_at_ms"]

    def reserve_request_clock(self, provider, kind, expected_last_at_ms, new_last_at_ms):
        provider, kind = self._request_clock_identity(provider, kind)
        if not callable(new_last_at_ms):
            if (isinstance(new_last_at_ms, bool) or not isinstance(new_last_at_ms, int)
                    or new_last_at_ms < 0):
                raise ValueError("new request clock timestamp must be a non-negative integer")
        if expected_last_at_ms is not None:
            if (isinstance(expected_last_at_ms, bool)
                    or not isinstance(expected_last_at_ms, int)
                    or expected_last_at_ms < 0):
                raise ValueError("expected request clock timestamp is invalid")

        def timestamp():
            value = new_last_at_ms() if callable(new_last_at_ms) else new_last_at_ms
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("new request clock timestamp must be a non-negative integer")
            if expected_last_at_ms is not None and value < expected_last_at_ms:
                raise ValueError("request clock cannot move backwards")
            return value

        with self._lock:
            if self.conn.in_transaction:
                raise RuntimeError("request clock reservation requires a clean transaction")
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.conn.execute(
                    "SELECT last_at_ms FROM ProviderRequestClock "
                    "WHERE provider=? AND kind=?", (provider, kind)).fetchone()
                if expected_last_at_ms is None:
                    if row is not None:
                        self.conn.commit()
                        return False
                elif row is None or row["last_at_ms"] != expected_last_at_ms:
                    self.conn.commit()
                    return False
                new_value = timestamp()
                if expected_last_at_ms is None:
                    self.conn.execute(
                        "INSERT INTO ProviderRequestClock(provider, kind, last_at_ms) "
                        "VALUES (?, ?, ?)", (provider, kind, new_value))
                else:
                    updated = self.conn.execute(
                        "UPDATE ProviderRequestClock SET last_at_ms=? "
                        "WHERE provider=? AND kind=? AND last_at_ms=?",
                        (new_value, provider, kind, expected_last_at_ms))
                    if updated.rowcount != 1:
                        self.conn.commit()
                        return False
                self.conn.commit()
                return True
            except Exception:
                self.conn.rollback()
                raise

    # ---- Settings ---------------------------------------------------------
    def get_setting(self, key):
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM Settings WHERE key=?", (key,)).fetchone()
        if row is not None:
            return row["value"]
        return config.DEFAULT_SETTINGS.get(key)

    def set_setting(self, key, value):
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO Settings (key, value) VALUES (?, ?)",
                (key, str(value)))
            self.conn.commit()

    def close(self):
        with self._lock:
            if self.conn:
                self.conn.close()
                self.conn = None
