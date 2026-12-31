# -*- coding: utf-8 -*-
"""Unit tests for the daemon data layer (schema, ini import, settings, dedup)."""

import configparser
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config, db as bcd  # noqa: E402


class ProfileResetTests(unittest.TestCase):
    """D3.4: the additive profile_reset_at migration and reset_profile."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old_profile_root = config.PROFILE_ROOT
        config.PROFILE_ROOT = self.root / "profiles"
        self.db = bcd.Database(path=self.root / "test.db")

    def tearDown(self):
        self.db.close()
        config.PROFILE_ROOT = self._old_profile_root
        self.tmp.cleanup()

    def task_columns(self, conn):
        return {r["name"] for r in
                conn.execute("PRAGMA table_info(Task)").fetchall()}

    def test_fresh_db_has_the_profile_reset_column(self):
        self.assertIn("profile_reset_at", self.task_columns(self.db.conn))

    def test_migration_adds_the_column_to_a_pre_existing_db(self):
        # A DB file created with the pre-D3.4 Task schema (no
        # profile_reset_at column).
        legacy = self.root / "legacy.db"
        conn = sqlite3.connect(legacy)
        conn.execute(
            """CREATE TABLE Task (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   service TEXT NOT NULL, user TEXT NOT NULL,
                   recipe_file TEXT, enabled INTEGER NOT NULL DEFAULT 0,
                   cron TEXT, last_run TEXT, next_run TEXT,
                   status TEXT NOT NULL DEFAULT 'idle', profile_dir TEXT,
                   created_at TEXT, updated_at TEXT)""")
        conn.execute("INSERT INTO Task (service, user) VALUES ('svc', 'u1')")
        conn.commit()
        conn.close()

        db2 = bcd.Database(path=legacy)
        try:
            self.assertIn("profile_reset_at", self.task_columns(db2.conn))
            # The migration is additive: the pre-existing row survives
            # with a NULL reset timestamp.
            row = db2.get_task(1)
            self.assertEqual(row["service"], "svc")
            self.assertIsNone(row["profile_reset_at"])
        finally:
            db2.close()

    def test_migration_is_idempotent(self):
        # A second open of the same file re-runs the PRAGMA check without
        # error and without duplicating the column.
        bcd.Database(path=self.root / "again.db")
        db2 = bcd.Database(path=self.root / "again.db")
        try:
            cols = [r["name"] for r in
                    db2.conn.execute("PRAGMA table_info(Task)").fetchall()]
            self.assertEqual(cols.count("profile_reset_at"), 1)
        finally:
            db2.close()

    def test_reset_profile_deletes_the_dir_and_sets_the_timestamp(self):
        profile = self.root / "profiles" / "svc_u1"
        profile.mkdir(parents=True)
        (profile / "marker.txt").write_text("warm profile", encoding="utf-8")
        tid = self.db.create_task("svc", "u1", profile_dir=str(profile))

        ok, err = self.db.reset_profile(tid)
        self.assertTrue(ok, err)
        self.assertIsNone(err)
        self.assertFalse(profile.exists())
        self.assertIsNotNone(self.db.get_task(tid)["profile_reset_at"])

    def test_reset_profile_without_a_dir_still_records_the_reset(self):
        # No profile_dir at all (a task that never ran): the reset is
        # recorded so the dashboard can show it.
        tid = self.db.create_task("svc", "u2")
        ok, err = self.db.reset_profile(tid)
        self.assertTrue(ok, err)
        self.assertIsNotNone(self.db.get_task(tid)["profile_reset_at"])

    def test_reset_profile_rejects_outside_root(self):
        outside = self.root / "outside"
        outside.mkdir()
        marker = outside / "marker.txt"
        marker.write_text("keep", encoding="utf-8")
        tid = self.db.create_task("svc", "outside", profile_dir=str(outside))
        ok, err = self.db.reset_profile(tid)
        self.assertFalse(ok)
        self.assertIn("escapes", err)
        self.assertTrue(marker.exists())
        self.assertIsNone(self.db.get_task(tid)["profile_reset_at"])

    def test_reset_profile_rejects_the_profile_root_itself(self):
        config.PROFILE_ROOT.mkdir(parents=True, exist_ok=True)
        marker = config.PROFILE_ROOT / "marker.txt"
        marker.write_text("keep", encoding="utf-8")
        tid = self.db.create_task(
            "svc", "root", profile_dir=str(config.PROFILE_ROOT))
        ok, err = self.db.reset_profile(tid)
        self.assertFalse(ok)
        self.assertIn("root", err)
        self.assertTrue(marker.exists())

    def test_reset_profile_rejected_for_a_running_or_waiting_task(self):
        tid = self.db.create_task("svc", "u3")
        for status in ("running", "waiting"):
            self.db.set_task_status(tid, status)
            ok, err = self.db.reset_profile(tid)
            self.assertFalse(ok, f"{status} should be rejected")
            self.assertIn(status, err)
        self.assertIsNone(self.db.get_task(tid)["profile_reset_at"])

    def test_reset_profile_of_an_unknown_task_is_rejected(self):
        ok, err = self.db.reset_profile(999)
        self.assertFalse(ok)
        self.assertIn("does not exist", err)


class RunOutcomeColumnsTests(unittest.TestCase):
    """C4: the additive collection_outcome + date_from Run migration."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = bcd.Database(path=self.root / "test.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def run_columns(self, conn):
        return {r["name"] for r in
                conn.execute("PRAGMA table_info(Run)").fetchall()}

    def test_fresh_db_has_the_run_outcome_columns(self):
        cols = self.run_columns(self.db.conn)
        self.assertIn("collection_outcome", cols)
        self.assertIn("date_from", cols)
        # The content-strict commissioning stamp (D3): the recipe digest a
        # run executed.
        self.assertIn("recipe_sha256", cols)

    def test_migration_adds_the_columns_to_a_pre_existing_db(self):
        # A DB file created with the pre-C4 Run schema (no
        # collection_outcome / date_from columns).
        legacy = self.root / "legacy.db"
        conn = sqlite3.connect(legacy)
        conn.execute(
            """CREATE TABLE Run (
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
                   notes TEXT)""")
        conn.execute("INSERT INTO Run (task_id, result) VALUES (1, 'success')")
        conn.commit()
        conn.close()

        db2 = bcd.Database(path=legacy)
        try:
            cols = self.run_columns(db2.conn)
            self.assertIn("collection_outcome", cols)
            self.assertIn("date_from", cols)
            self.assertIn("recipe_sha256", cols)
            # The migration is additive: the pre-existing row survives with
            # NULL outcome, window and stamp values (a legacy run has no
            # content stamp, so it is never evidence for the current file).
            row = db2.get_run(1)
            self.assertEqual(row["result"], "success")
            self.assertIsNone(row["collection_outcome"])
            self.assertIsNone(row["date_from"])
            self.assertIsNone(row["recipe_sha256"])
        finally:
            db2.close()

    def test_migration_is_idempotent(self):
        # A second open of the same file re-runs the PRAGMA check without
        # error and without duplicating a column.
        bcd.Database(path=self.root / "again.db")
        db2 = bcd.Database(path=self.root / "again.db")
        try:
            cols = [r["name"] for r in
                    db2.conn.execute("PRAGMA table_info(Run)").fetchall()]
            self.assertEqual(cols.count("collection_outcome"), 1)
            self.assertEqual(cols.count("date_from"), 1)
            self.assertEqual(cols.count("recipe_sha256"), 1)
        finally:
            db2.close()


class DeliveryAttemptsColumnTests(unittest.TestCase):
    """C8: the additive delivery_attempts Download migration."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = bcd.Database(path=self.root / "test.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def download_columns(self, conn):
        return {r["name"] for r in
                conn.execute("PRAGMA table_info(Download)").fetchall()}

    def test_fresh_db_has_the_delivery_attempts_column(self):
        self.assertIn("delivery_attempts",
                      self.download_columns(self.db.conn))

    def test_migration_adds_the_column_to_a_pre_existing_db(self):
        # A DB file created with the pre-C8 Download schema (no
        # delivery_attempts column).
        legacy = self.root / "legacy.db"
        conn = sqlite3.connect(legacy)
        conn.execute(
            """CREATE TABLE Download (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   run_id INTEGER, task_id INTEGER,
                   url TEXT, filename TEXT, size INTEGER,
                   sha256 TEXT, saved_path TEXT,
                   created_at TEXT,
                   duplicate_of_id INTEGER,
                   state TEXT NOT NULL DEFAULT 'consumed',
                   staged_path TEXT,
                   source_identity TEXT,
                   revision_sha256 TEXT)""")
        conn.execute(
            "INSERT INTO Download (run_id, task_id, url, filename, size, "
            "sha256, saved_path, created_at, state) "
            "VALUES (1, 1, 'http://x/a.pdf', 'a.pdf', 10, 'sha-AAA', "
            "'/tmp/a.pdf', '2026-01-01 00:00:00', 'consumed')")
        conn.commit()
        conn.close()

        db2 = bcd.Database(path=legacy)
        try:
            self.assertIn("delivery_attempts",
                          self.download_columns(db2.conn))
            # The migration is additive: the pre-existing row survives with
            # a NULL attempt count.
            rows = db2.list_downloads()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["filename"], "a.pdf")
            self.assertIsNone(rows[0]["delivery_attempts"])
        finally:
            db2.close()

    def test_migration_is_idempotent(self):
        # A second open of the same file re-runs the PRAGMA check without
        # error and without duplicating the column.
        bcd.Database(path=self.root / "again.db")
        db2 = bcd.Database(path=self.root / "again.db")
        try:
            cols = [r["name"] for r in
                    db2.conn.execute("PRAGMA table_info(Download)").fetchall()]
            self.assertEqual(cols.count("delivery_attempts"), 1)
        finally:
            db2.close()


class TaskModeColumnTests(unittest.TestCase):
    """Manual-task-mode: the additive mode + start_url Task migration."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = bcd.Database(path=self.root / "test.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def task_columns(self, conn):
        return {r["name"] for r in
                conn.execute("PRAGMA table_info(Task)").fetchall()}

    def test_fresh_db_has_the_mode_columns(self):
        cols = self.task_columns(self.db.conn)
        self.assertIn("mode", cols)
        self.assertIn("start_url", cols)

    def test_migration_adds_the_columns_to_a_pre_existing_db(self):
        # A DB file created with the pre-manual-mode Task schema.
        legacy = self.root / "legacy.db"
        conn = sqlite3.connect(legacy)
        conn.execute(
            """CREATE TABLE Task (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   service TEXT NOT NULL, user TEXT NOT NULL,
                   recipe_file TEXT, enabled INTEGER NOT NULL DEFAULT 0,
                   cron TEXT, last_run TEXT, next_run TEXT,
                   status TEXT NOT NULL DEFAULT 'idle', profile_dir TEXT,
                   profile_reset_at TEXT,
                   date_window_days INTEGER NOT NULL DEFAULT 90,
                   login_failures INTEGER NOT NULL DEFAULT 0,
                   login_failure_limit INTEGER NOT NULL DEFAULT 2,
                   login_locked INTEGER NOT NULL DEFAULT 0,
                   login_cycle_active INTEGER NOT NULL DEFAULT 0,
                   login_pending_run_id INTEGER,
                   created_at TEXT, updated_at TEXT)""")
        conn.execute("INSERT INTO Task (service, user) VALUES ('svc', 'u1')")
        conn.commit()
        conn.close()

        db2 = bcd.Database(path=legacy)
        try:
            cols = self.task_columns(db2.conn)
            self.assertIn("mode", cols)
            self.assertIn("start_url", cols)
            # The migration is additive: the pre-existing row keeps its data
            # and inherits the 'auto' mode default with no start URL.
            row = db2.get_task(1)
            self.assertEqual(row["service"], "svc")
            self.assertEqual(row["mode"], "auto")
            self.assertIsNone(row["start_url"])
        finally:
            db2.close()

    def test_migration_is_idempotent(self):
        bcd.Database(path=self.root / "again.db")
        db2 = bcd.Database(path=self.root / "again.db")
        try:
            cols = [r["name"] for r in
                    db2.conn.execute("PRAGMA table_info(Task)").fetchall()]
            self.assertEqual(cols.count("mode"), 1)
            self.assertEqual(cols.count("start_url"), 1)
        finally:
            db2.close()

    def test_create_task_defaults_to_auto_with_no_start_url(self):
        tid = self.db.create_task("svc", "u1")
        row = self.db.get_task(tid)
        self.assertEqual(row["mode"], "auto")
        self.assertIsNone(row["start_url"])

    def test_create_task_roundtrips_manual_mode_and_start_url(self):
        tid = self.db.create_task(
            "svc", "u2", mode="manual", start_url="https://portal.example")
        row = self.db.get_task(tid)
        self.assertEqual(row["mode"], "manual")
        self.assertEqual(row["start_url"], "https://portal.example")
        # Mode is normalized: case- and whitespace-insensitive.
        tid2 = self.db.create_task("svc", "u3", mode="  MANUAL  ")
        self.assertEqual(self.db.get_task(tid2)["mode"], "manual")

    def test_create_task_rejects_an_unknown_mode(self):
        with self.assertRaises(ValueError):
            self.db.create_task("svc", "u4", mode="semi")

    def test_update_task_roundtrips_mode_and_start_url(self):
        tid = self.db.create_task("svc", "u5")
        self.db.update_task(tid, mode="manual",
                            start_url=" https://portal.example/login ")
        row = self.db.get_task(tid)
        self.assertEqual(row["mode"], "manual")
        self.assertEqual(row["start_url"], "https://portal.example/login")
        # A blank start_url normalizes to NULL (the session opens a blank tab
        # and the page shows the hint).
        self.db.update_task(tid, mode="auto", start_url="   ")
        row = self.db.get_task(tid)
        self.assertEqual(row["mode"], "auto")
        self.assertIsNone(row["start_url"])

    def test_update_task_rejects_an_unknown_mode(self):
        tid = self.db.create_task("svc", "u6")
        with self.assertRaises(ValueError):
            self.db.update_task(tid, mode="manualish")


class DateOrderPatternColumnTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_db_has_a_null_date_order_pattern_and_reopens_idempotently(self):
        path = self.root / "fresh.db"
        db = bcd.Database(path=path)
        task_id = db.create_task("svc", "user")
        self.assertIsNone(db.get_task(task_id)["date_order_pattern_json"])
        db.close()
        reopened = bcd.Database(path=path)
        try:
            columns = [row["name"] for row in reopened.conn.execute(
                "PRAGMA table_info(Task)").fetchall()]
            self.assertEqual(columns.count("date_order_pattern_json"), 1)
            self.assertIsNone(reopened.get_task(task_id)["date_order_pattern_json"])
        finally:
            reopened.close()

    def test_migration_adds_date_order_pattern_to_a_legacy_task(self):
        path = self.root / "legacy.db"
        conn = sqlite3.connect(path)
        conn.execute(
            """CREATE TABLE Task (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   service TEXT NOT NULL,
                   user TEXT NOT NULL,
                   enabled INTEGER NOT NULL DEFAULT 0,
                   status TEXT NOT NULL DEFAULT 'idle'
               )""")
        conn.execute("INSERT INTO Task (service, user) VALUES ('svc', 'user')")
        conn.commit()
        conn.close()

        migrated = bcd.Database(path=path)
        try:
            row = migrated.get_task(1)
            self.assertEqual(row["service"], "svc")
            self.assertIsNone(row["date_order_pattern_json"])
        finally:
            migrated.close()


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = bcd.Database(path=Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def tables(self):
        rows = self.db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return {r["name"] for r in rows}

    def test_schema_tables_created(self):
        for t in ("Task", "Run", "PageStatus", "Download", "Settings"):
            self.assertIn(t, self.tables())

    def test_ini_import_creates_disabled_tasks(self):
        ini = Path(self.tmp.name) / "sample.ini"
        cp = configparser.ConfigParser()
        cp["Playwright"] = {"svcA": "user1, user2", "svcB": ""}
        with ini.open("w") as fh:
            cp.write(fh)

        created = self.db.import_ini([ini])
        self.assertEqual(created, 3)  # svcA/user1, svcA/user2, svcB/(empty)
        # configparser lowercases option names, matching the batch path which
        # reads the same ini with the same parser (recipes are lowercase too).
        tasks = {(t["service"], t["user"]) for t in self.db.list_tasks()}
        self.assertIn(("svca", "user1"), tasks)
        self.assertIn(("svca", "user2"), tasks)
        self.assertIn(("svcb", ""), tasks)

        for t in self.db.list_tasks():
            self.assertEqual(t["enabled"], 0, "imported tasks start disabled")
            self.assertEqual(t["status"], "idle")
            self.assertEqual(t["cron"], "0 0 1 * *")
            # recipe_file is left NULL: the runner resolves the overlay-aware
            # recipe path at run time (no stale built-in snapshot stored).
            self.assertIsNone(t["recipe_file"])

    def test_ini_import_is_one_time(self):
        ini = Path(self.tmp.name) / "s2.ini"
        cp = configparser.ConfigParser()
        cp["Playwright"] = {"svcA": "u1"}
        with ini.open("w") as fh:
            cp.write(fh)
        self.assertEqual(self.db.import_ini([ini]), 1)
        # A second import must be a no-op (Task table is no longer empty).
        self.assertEqual(self.db.import_ini([ini]), 0)
        self.assertEqual(len(self.db.list_tasks()), 1)

    def test_ini_import_force_re_adds_only_missing_pairs(self):
        # M4 C2, decision 2: force=True skips the empty-table guard but
        # keeps the (service, user) duplicate guard, so only pairs missing
        # from the table are added - including ones the user deleted.
        ini = Path(self.tmp.name) / "s3.ini"
        cp = configparser.ConfigParser()
        cp["Playwright"] = {"svcA": "u1", "svcB": "u2"}
        with ini.open("w") as fh:
            cp.write(fh)
        self.assertEqual(self.db.import_ini([ini]), 2)
        self.db.conn.execute(
            "DELETE FROM Task WHERE service=? AND user=?", ("svcb", "u2"))
        self.db.conn.commit()
        self.assertEqual(self.db.import_ini([ini], force=True), 1)
        tasks = {(t["service"], t["user"]) for t in self.db.list_tasks()}
        self.assertEqual(tasks, {("svca", "u1"), ("svcb", "u2")})
        self.assertEqual(self.db.import_ini([ini], force=True), 0)
        self.assertEqual(len(self.db.list_tasks()), 2)

    def test_reconcile_recipe_files_resets_builtin_snapshots(self):
        # Older rows captured the built-in default at creation; the startup
        # reconciliation resets them to NULL so the runner's overlay-aware
        # run-time resolution takes effect.
        id1 = self.db.create_task("svca", "u1")
        id2 = self.db.create_task("svcb", "u2")
        for tid, svc in ((id1, "svca"), (id2, "svcb")):
            self.db.conn.execute(
                "UPDATE Task SET recipe_file=? WHERE id=?",
                (str(config.recipe_builtin_path_for(svc)), tid))
        self.db.conn.commit()
        self.db.reconcile_recipe_files()
        for tid in (id1, id2):
            self.assertIsNone(self.db.get_task(tid)["recipe_file"])

    def test_reconcile_recipe_files_preserves_an_explicit_override(self):
        # A manually stored non-default path is not the auto-populated default
        # and is preserved by the reconciliation.
        tid = self.db.create_task("svca", "u1")
        custom = str(config.recipe_builtin_path_for("svca")) + ".custom.yaml"
        self.db.conn.execute(
            "UPDATE Task SET recipe_file=? WHERE id=?", (custom, tid))
        self.db.conn.commit()
        self.db.reconcile_recipe_files()
        self.assertEqual(self.db.get_task(tid)["recipe_file"], custom)

    def test_reconcile_recipe_files_is_idempotent(self):
        tid = self.db.create_task("svca", "u1")
        self.db.conn.execute(
            "UPDATE Task SET recipe_file=? WHERE id=?",
            (str(config.recipe_builtin_path_for("svca")), tid))
        self.db.conn.commit()
        self.db.reconcile_recipe_files()
        self.assertIsNone(self.db.get_task(tid)["recipe_file"])
        # A second pass is a no-op (the row is already NULL).
        self.db.reconcile_recipe_files()
        self.assertIsNone(self.db.get_task(tid)["recipe_file"])

    def test_settings_get_set_and_defaults(self):
        self.assertEqual(self.db.get_setting("missing_key"), None)
        self.assertEqual(self.db.get_setting("max_concurrency"), "1")  # default
        self.db.set_setting("ntfy_topic", "mytopic")
        self.assertEqual(self.db.get_setting("ntfy_topic"), "mytopic")

    def test_claim_task_run_lock(self):
        tid = self.db.create_task("svc", "u1")
        self.assertTrue(self.db.claim_task_run(tid))
        self.assertEqual(self.db.get_task(tid)["status"], "running")
        self.assertFalse(self.db.claim_task_run(tid))  # already running
        self.db.set_task_status(tid, "waiting")
        self.assertFalse(self.db.claim_task_run(tid))  # waiting is locked too
        self.db.set_task_status(tid, "idle")
        self.assertTrue(self.db.claim_task_run(tid))    # idle can be claimed

    def test_download_dedup_lookup(self):
        tid = self.db.create_task("svc", "u1")
        rid = self.db.create_run(tid)
        self.db.insert_download(rid, tid, "http://x/a.pdf", "a.pdf", 10, "sha-AAA", "/tmp/a.pdf")
        self.assertIsNone(self.db.find_download_by_sha(tid, "sha-BBB"))
        hit = self.db.find_download_by_sha(tid, "sha-AAA")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["filename"], "a.pdf")

    def test_run_and_page_status_roundtrip(self):
        tid = self.db.create_task("svc", "u1")
        rid = self.db.create_run(tid, display=99, control_sock="/tmp/x.sock",
                                 recipe_sha256="a" * 64)
        run = self.db.get_run(rid)
        self.assertEqual(run["display"], 99)
        self.assertEqual(run["control_sock"], "/tmp/x.sock")
        self.assertEqual(run["recipe_sha256"], "a" * 64)
        self.db.update_run(rid, result="success", ended_at="now",
                           recipe_sha256="b" * 64)
        self.assertEqual(self.db.get_run(rid)["result"], "success")
        self.assertEqual(self.db.get_run(rid)["recipe_sha256"], "b" * 64)

        self.db.insert_page_status(rid, 3, locator_action={"actions": []},
                                   error={"error": [{"method": "click", "message": "nope"}]})
        ps = self.db.list_page_status(rid)
        self.assertEqual(len(ps), 1)
        self.assertEqual(ps[0]["step_number"], 3)
        import json
        self.assertIn("error", json.loads(ps[0]["error"]))

    def test_vnc_secret_is_separate_and_cleared_with_the_result(self):
        tid = self.db.create_task("svc", "u1")
        rid = self.db.create_run(tid)
        self.assertIsNone(self.db.get_run_vnc_password(rid))
        self.db.set_run_vnc_password(rid, "random-secret")
        self.assertEqual(self.db.get_run_vnc_password(rid), "random-secret")
        self.assertNotIn("vnc_password", self.db.get_run(rid).keys())
        self.db.update_run(rid, result="success")
        self.assertIsNone(self.db.get_run_vnc_password(rid))

    def test_active_and_waiting_runs(self):
        tid = self.db.create_task("svc", "u1")
        rid1 = self.db.create_run(tid)
        rid2 = self.db.create_run(tid)
        self.assertEqual({r["id"] for r in self.db.list_active_runs()}, {rid1, rid2})
        self.assertEqual(self.db.list_waiting_runs(), [])
        self.db.update_run(rid1, pause_reason="step_failed", pause_prompt="please")
        self.db.set_task_status(tid, "waiting")
        waiting = self.db.list_waiting_runs()
        self.assertEqual([r["id"] for r in waiting], [rid1])
        # Resumed: task status flips back to running while pause_reason stays.
        self.db.set_task_status(tid, "running")
        self.assertEqual(self.db.list_waiting_runs(), [])
        self.db.set_task_status(tid, "waiting")
        self.db.update_run(rid1, result="success", ended_at="now")
        # Finalized: no longer active nor waiting, even though pause_reason is set.
        self.assertEqual(self.db.list_waiting_runs(), [])
        self.assertEqual([r["id"] for r in self.db.list_active_runs()], [rid2])


class ConcurrentAccessTests(unittest.TestCase):
    """Regression (C6 noVNC incident): the daemon shares ONE sqlite3
    connection across threads (event loop, anyio workers, APScheduler).
    Without the Database lock, concurrent execute/fetch corrupts the
    statement state and surfaces IndexError / InterfaceError inside
    get_setting() - which killed the vncproxy port check and left the
    noVNC tab stuck on "waiting to connect". This test hammers the same
    connection from several threads and requires zero errors plus intact
    data afterwards."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = bcd.Database(path=self.root / "test.db")
        self.errors = []
        self.error_lock = threading.Lock()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _record(self, exc):
        with self.error_lock:
            self.errors.append(f"{type(exc).__name__}: {exc}")

    def test_hammer_from_multiple_threads_is_error_free(self):
        iters = 2000
        stop = threading.Event()

        def settings_worker():
            for i in range(iters):
                try:
                    self.db.set_setting("display_start", str(99 + i % 4))
                    self.assertEqual(
                        self.db.get_setting("display_count"), "16")
                except BaseException as e:
                    self._record(e)
                    return
                if stop.is_set():
                    return

        def tasks_worker():
            for i in range(iters):
                try:
                    tid = self.db.create_task(
                        "svc-hammer", f"user-{i}")
                    self.db.update_task(tid, enabled=True)
                    self.db.set_task_status(tid, "idle")
                    self.assertIsNotNone(self.db.get_task(tid))
                except BaseException as e:
                    self._record(e)
                    return
                if stop.is_set():
                    return

        def runs_worker():
            tid = self.db.create_task("svc-runs", "u1")
            for i in range(iters):
                try:
                    rid = self.db.create_run(
                        tid, display=99 + (i % 16),
                        novnc_port=6080 + (i % 16))
                    self.assertTrue(self.db.has_live_novnc_port(6080 + (i % 16)))
                    self.db.list_active_runs()
                    self.db.update_run(rid, result="success", ended_at="now")
                    self.assertFalse(self.db.has_live_novnc_port(6080 + (i % 16)))
                except BaseException as e:
                    self._record(e)
                    return
                if stop.is_set():
                    return

        def readers_worker():
            for i in range(iters):
                try:
                    self.db.list_tasks()
                    self.db.list_runs()
                    self.db.list_downloads()
                    self.db.get_setting("ntfy_topic")
                    self.db.known_source_keys(1)
                    self.db.list_page_status(1)
                except BaseException as e:
                    self._record(e)
                    return
                if stop.is_set():
                    return

        threads = [
            threading.Thread(target=settings_worker, daemon=True),
            threading.Thread(target=tasks_worker, daemon=True),
            threading.Thread(target=runs_worker, daemon=True),
            threading.Thread(target=readers_worker, daemon=True),
            threading.Thread(target=settings_worker, daemon=True),
            threading.Thread(target=readers_worker, daemon=True),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)

        self.assertEqual(
            self.errors, [],
            "concurrent access to the shared connection raised: "
            + "; ".join(self.errors[:5]))
        # Data integrity: every hammer task is retrievable and the live-run
        # bookkeeping survived the interleaving.
        tasks = self.db.list_tasks()
        self.assertTrue(any(t["service"] == "svc-hammer" for t in tasks))
        self.assertTrue(any(t["service"] == "svc-runs" for t in tasks))
        for run in self.db.list_active_runs():
            self.fail(f"a run stayed active after the hammer: {run['id']}")


class TaskOmissionAndDeleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old_profile_root = config.PROFILE_ROOT
        config.PROFILE_ROOT = self.root / "profiles"
        self.db = bcd.Database(path=self.root / "test.db")

    def tearDown(self):
        self.db.close()
        config.PROFILE_ROOT = self._old_profile_root
        self.tmp.cleanup()

    def test_migrate_adds_omitted_column_with_default_zero(self):
        legacy_path = self.root / "legacy.db"
        conn = sqlite3.connect(legacy_path)
        conn.execute(
            """CREATE TABLE Task (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                service TEXT NOT NULL,
                user TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'idle'
            )"""
        )
        conn.execute(
            "INSERT INTO Task (service, user, enabled) VALUES ('svc-old', 'u1', 1)"
        )
        conn.commit()
        conn.close()

        migrated = bcd.Database(path=legacy_path)
        try:
            task = migrated.get_task_by_service_user("svc-old", "u1")
            self.assertEqual(task["omitted"], 0)
        finally:
            migrated.close()

    def test_omit_and_restore_roundtrip_via_update_task(self):
        tid = self.db.create_task("svc-o", "u1", enabled=True, cron="0 4 * * *")
        self.assertEqual(self.db.get_task(tid)["omitted"], 0)
        self.db.update_task(tid, omitted=1)
        row = self.db.get_task(tid)
        self.assertEqual(row["omitted"], 1)
        self.assertEqual(row["enabled"], 1)
        self.assertEqual(row["cron"], "0 4 * * *")
        self.db.update_task(tid, omitted=0)
        self.assertEqual(self.db.get_task(tid)["omitted"], 0)

    def test_delete_task_idle_removes_row_and_profile_keeps_history(self):
        profile = self.root / "profiles" / "profile-1"
        profile.mkdir(parents=True, exist_ok=True)
        (profile / "cookie").write_text("data", encoding="utf-8")
        tid = self.db.create_task("svc-d", "u1", profile_dir=str(profile))
        rid = self.db.create_run(tid)
        self.db.insert_page_status(rid, 1, locator_action="click")
        dl_id = self.db.insert_download(
            rid, tid, "http://example/a.pdf", "a.pdf", 10, "sha1", "/tmp/a.pdf")

        ok, err = self.db.delete_task(tid)
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertIsNone(self.db.get_task(tid))
        self.assertFalse(profile.exists())
        self.assertIsNotNone(self.db.get_run(rid))
        self.assertEqual(len(self.db.list_page_status(rid)), 1)
        self.assertEqual([d["id"] for d in self.db.list_downloads()], [dl_id])

    def test_delete_task_rejects_non_idle(self):
        profile = self.root / "profiles" / "profile-2"
        profile.mkdir(parents=True, exist_ok=True)
        tid = self.db.create_task("svc-r", "u1", profile_dir=str(profile))
        for status in ("running", "waiting"):
            self.db.set_task_status(tid, status)
            ok, err = self.db.delete_task(tid)
            self.assertFalse(ok)
            self.assertIn(status, err)
            self.assertIsNotNone(self.db.get_task(tid))
            self.assertTrue(profile.is_dir())

    def test_delete_task_rejects_a_symlink_escape(self):
        config.PROFILE_ROOT.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside"
        outside.mkdir()
        marker = outside / "marker.txt"
        marker.write_text("keep", encoding="utf-8")
        link = config.PROFILE_ROOT / "linked-profile"
        link.symlink_to(outside, target_is_directory=True)
        tid = self.db.create_task("svc", "link", profile_dir=str(link))
        ok, err = self.db.delete_task(tid)
        self.assertFalse(ok)
        self.assertIn("escapes", err)
        self.assertTrue(marker.exists())
        self.assertIsNotNone(self.db.get_task(tid))

    def test_delete_task_tolerates_missing_profile_dir(self):
        missing = self.root / "profiles" / "does-not-exist"
        tid = self.db.create_task("svc-m", "u1", profile_dir=str(missing))
        ok, err = self.db.delete_task(tid)
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertIsNone(self.db.get_task(tid))


if __name__ == "__main__":
    unittest.main()
