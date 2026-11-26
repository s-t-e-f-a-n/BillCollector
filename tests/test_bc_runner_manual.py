# -*- coding: utf-8 -*-
"""Unit tests for the runner's manual task mode.

3a (dispatch + hold): a real ``run_task`` on a mode='manual' task with
the display stack, the vault preflight, the browser binary and the Chrome
child (subprocess.Popen) stubbed: the recipe gate is skipped, the session
hold (real ControlServer, real deadline math, real pause persistence) runs
for real, and the terminal result mapping
(resume/cancel/timeout/browser_closed x downloads) is asserted at the
Run-row level.

3b (download watcher): the watcher thread runs for real (short poll and
stability windows); Chrome's staging-dir behavior is simulated
(.crdownload present while in flight, rename-away on completion).

3c (clipboard assist): the control action ``clipboard {field}`` writes the
X11 CLIPBOARD of the session display via xclip - here stubbed at
``subprocess.run`` (value over stdin, never argv, logs, or the control
response); the clipboard is cleared at the session end.

3d (capture + trace + status): the in-page listener script is tested by
static properties (the live CDP attach is Validation step 2); the
runner-side plumbing (console/download handlers, URL matching, pump,
trace serialization, one-shot guard) runs without a browser;
``capture_start``/``status`` go through the real session hold with a
fake CDP browser.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config, display, pause, runner  # noqa: E402
from billcollector.control import ControlClient, ControlError  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.redaction import sanitize_url  # noqa: E402
from billcollector.vault import VaultAPIError  # noqa: E402


class _FakeChromeProc:
    """A stand-in for the manual session's plain-Chrome child."""

    def __init__(self, exit_code=0, exit_immediately=False):
        self.exit_code = exit_code
        self._exited = exit_immediately
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.exit_code if self._exited else None

    def terminate(self):
        self.terminated = True
        self._exited = True

    def kill(self):
        self.killed = True
        self._exited = True

    def wait(self, timeout=None):
        self._exited = True
        return self.exit_code


class ManualSessionTests(unittest.TestCase):
    """3a: the manual session branch of _run_task (dispatch + hold)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        config.DISPLAY_DIR.mkdir(parents=True)
        self.db = Database(self.tmp / "bc.db")
        self.task_id = self.db.create_task(
            "svc", "u1", mode="manual",
            start_url="http://task.example/start")
        # No ntfy network access from the unit tests.
        self.db.set_setting("ntfy_topic", "")
        # Bound every hold: the default manual deadline is an hour, which a
        # stuck test must not wait for.
        self.db.set_setting("manual_session_deadline_seconds", "30")
        self.popen_args = None
        self.fake_proc = None

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _fake_popen(self, args, **kwargs):
        self.popen_args = args
        return self.fake_proc

    @staticmethod
    def _fake_subprocess_run(cmd, **kwargs):
        """A no-op stand-in for ``subprocess.run`` (the session end's
        xclip clipboard clear; its behavior is the 3c test's subject)."""
        return subprocess.CompletedProcess(cmd, 0)

    def _run_task(self, *, credentials=None, vault_error=None):
        """One manual run_task with the environment stubbed (see module
        docstring). ``credentials`` is what the (optional) vault preflight
        returns; ``vault_error`` makes the preflight raise it (vault down)."""
        if vault_error is not None:
            patcher = mock.patch.object(
                runner, "_vault_preflight", side_effect=vault_error)
        else:
            patcher = mock.patch.object(
                runner, "_vault_preflight", return_value=credentials)
        with patcher, \
                mock.patch.object(runner, "_manual_browser_binary",
                                  return_value="/fake/chrome"), \
                mock.patch.object(runner.subprocess, "Popen",
                                  side_effect=self._fake_popen), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=self._fake_subprocess_run), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]):
            return runner.run_task(self.task_id)

    def _control_when_ready(self, action):
        """Send one control action once the run's control socket exists."""
        sock_path = pause.control_sock_path(1)
        deadline = time.time() + 30
        while not sock_path.exists():
            if time.time() > deadline:
                self.fail("control socket never appeared")
            time.sleep(0.02)
        ControlClient(sock_path).request(action)

    def _run_task_resumed(self, **kwargs):
        thread = threading.Thread(target=self._control_when_ready,
                                  args=("resume",))
        thread.start()
        try:
            return self._run_task(**kwargs)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())

    def test_start_url_vault_url_wins(self):
        """The vault item's login URL beats the task's start URL."""
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self._run_task(
            credentials={"item_id": "i1", "user": "u1", "password": "p",
                         "otp": None, "url": "https://vault.example/portal"})
        self.assertEqual(self.popen_args[-1], "https://vault.example/portal")

    def test_start_url_task_url_when_no_vault_url(self):
        """Without a vault item URL the task's start URL is used."""
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self._run_task(credentials={"item_id": "i1", "user": "u1",
                                    "password": "p", "otp": None,
                                    "url": None})
        self.assertEqual(self.popen_args[-1], "http://task.example/start")

    def test_blank_tab_when_no_start_url_configured(self):
        """Vault down and no task start URL: Chrome opens a plain new tab
        (no URL argument)."""
        self.db.update_task(self.task_id, start_url=None)
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self._run_task(vault_error=VaultAPIError("vault down"))
        self.assertNotIn("http://task.example/start", self.popen_args)
        self.assertFalse(any(a.startswith(("http://", "https://"))
                             for a in self.popen_args))

    def test_launch_flags(self):
        """The launch carries the session flags: shared profile, per-run
        staging dir, the display family's CDP port, plain-browser hygiene,
        and the de-DE / Europe/Berlin consistency with the auto launch."""
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self._run_task()
        args = self.popen_args
        self.assertEqual(args[0], "/fake/chrome")
        self.assertIn(f"--user-data-dir={config.profile_dir_for('svc', 'u1')}",
                      args)
        self.assertIn(f"--download-path={config.RUN_DIR / '1' / 'downloads'}",
                      args)
        # display_start 99 is allocated (the first free display): the CDP
        # port stays in the allocated display's port family.
        self.assertIn("--remote-debugging-port=9222", args)
        self.assertIn("--no-first-run", args)
        self.assertIn("--no-default-browser-check", args)
        self.assertIn("--lang=de-DE", args)
        self.assertIn("--time-zone-for-testing=Europe/Berlin", args)

    def test_vault_down_session_still_starts(self):
        """A vault outage never blocks a manual session: the hold starts
        and a resume with no downloads is the proved-empty success."""
        self.fake_proc = _FakeChromeProc()
        exit_code = self._run_task_resumed(
            vault_error=VaultAPIError("vault down"))
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")
        self.assertEqual(run["collection_outcome"], "proved_empty")
        self.assertEqual(run["pause_reason"], "manual")
        self.assertIsNotNone(run["ended_at"])
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")
        self.assertFalse(pause.control_sock_path(1).exists())
        # The still-running browser was killed at the session end.
        self.assertTrue(self.fake_proc.terminated)

    def test_finish_with_downloads_is_new_documents(self):
        """Finish with tracked downloads: success + new_documents."""
        self.fake_proc = _FakeChromeProc()
        self.db.insert_download(
            run_id=1, task_id=self.task_id,
            url="http://127.0.0.1:8787/doc.pdf", filename="doc.pdf",
            size=100, sha256="0" * 64,
            saved_path=str(self.tmp / "downloads" / "doc.pdf"))
        exit_code = self._run_task_resumed()
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")
        self.assertEqual(run["collection_outcome"], "new_documents")

    def test_finish_without_downloads_is_proved_empty(self):
        """Finish with zero downloads: the user confirmed the portal -
        success + proved_empty."""
        self.fake_proc = _FakeChromeProc()
        exit_code = self._run_task_resumed()
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")
        self.assertEqual(run["collection_outcome"], "proved_empty")

    def test_cancel_ends_cancelled(self):
        """A cancel on the session hold ends the run cancelled."""
        self.fake_proc = _FakeChromeProc()
        thread = threading.Thread(target=self._control_when_ready,
                                  args=("cancel",))
        thread.start()
        try:
            exit_code = self._run_task()
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "cancelled")
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")
        self.assertTrue(self.fake_proc.terminated)

    def test_timeout_ends_needs_attention(self):
        """The manual deadline (manual_session_deadline_seconds) ends the
        hold: needs_attention."""
        self.db.set_setting("manual_session_deadline_seconds", "2")
        self.fake_proc = _FakeChromeProc()
        exit_code = self._run_task()
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "needs_attention")
        self.assertEqual(run["pause_reason"], "manual")
        self.assertIsNotNone(run["ended_at"])
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")

    def test_browser_exit_ends_the_run(self):
        """Closing the browser window ends the run (child exit): without
        downloads it is needs_attention (an ambiguous end), with downloads
        it is a normal success."""
        # No downloads: the window closed without a confirmed result.
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        exit_code = self._run_task()
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "needs_attention")
        self.assertEqual(run["pause_reason"], "manual")
        self.assertFalse(self.fake_proc.terminated)  # already gone
        # ...and with a tracked download it is a normal completion. The
        # second run is Run id 2: the row is committed for it before start
        # (like a download that lands while the session is open).
        self.db.insert_download(
            run_id=2, task_id=self.task_id,
            url="http://127.0.0.1:8787/doc.pdf", filename="doc.pdf",
            size=100, sha256="1" * 64,
            saved_path=str(self.tmp / "downloads" / "doc.pdf"))
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self.popen_args = None
        exit_code = self._run_task()
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(2)
        self.assertEqual(run["result"], "success")
        self.assertEqual(run["collection_outcome"], "new_documents")


class DownloadWatcherTests(unittest.TestCase):
    """3b: the manual session's download watcher (staging dir -> the
    normal downloads pipeline)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        self.db = Database(self.tmp / "bc.db")
        self.db.set_setting("download_dir", str(self.tmp / "downloads"))
        self.task_id = self.db.create_task("svc", "u1", mode="manual")
        self.task = self.db.get_task(self.task_id)
        self.run_id = self.db.create_run(self.task_id)
        self.staging = self.tmp / "staging"
        self.staging.mkdir()
        self.watcher = runner._ManualDownloadWatcher(
            self.staging, self.run_id, self.task, self.db,
            poll_interval=0.05, stable_seconds=0.3)
        self.watcher.start()

    def tearDown(self):
        self.watcher.stop()
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _rows(self):
        return self.db.list_downloads(run_id=self.run_id)

    def _wait_rows(self, count, timeout=10):
        """Wait for ``count`` rows whose tracking has settled: the row is
        committed as ``staged`` before the file is published to
        ``saved_path``, so a row that is still ``staged`` is not done."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            rows = self._rows()
            if len(rows) >= count and all(
                    r["state"] != "staged" for r in rows):
                return rows
            time.sleep(0.02)
        return self._rows()

    def _download(self, name, data, expect_rows):
        """One Chrome-style download into the staging dir: the
        .crdownload is present while in flight, the rename-away
        completes it."""
        partial = self.staging / f"{name}.crdownload"
        partial.write_bytes(data)
        time.sleep(0.15)
        os.replace(partial, self.staging / name)
        return self._wait_rows(expect_rows)

    def test_rename_tracked_exactly_once(self):
        """A completed rename is tracked exactly once; the file lingering
        in the staging dir is not re-tracked after the stability window."""
        rows = self._download("doc.pdf", b"invoice bytes", 1)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["filename"], "doc.pdf")
        self.assertEqual(row["url"], "")
        self.assertIsNone(row["duplicate_of_id"])
        self.assertEqual(
            row["sha256"], hashlib.sha256(b"invoice bytes").hexdigest())
        self.assertEqual(Path(row["saved_path"]).read_bytes(),
                         b"invoice bytes")
        time.sleep(0.6)  # well past the stability window
        self.assertEqual(len(self._rows()), 1)

    def test_duplicate_content_duplicate_row_no_second_publication(self):
        """A second download of the same content (same name) yields the
        usual duplicate row: the row is committed, the document is
        published only once."""
        rows = self._download("doc.pdf", b"same bytes", 1)
        first = rows[0]
        rows = self._download("doc.pdf", b"same bytes", 2)
        second = rows[1]
        self.assertEqual(second["duplicate_of_id"], first["id"])
        self.assertEqual(second["saved_path"], first["saved_path"])
        published = sorted(
            p.name for p in
            Path(self.db.get_setting("download_dir")).iterdir()
            if p.is_file() and not p.name.startswith("."))
        self.assertEqual(published, ["doc.pdf"])

    def test_final_file_without_crdownload_tracked_when_stable(self):
        """A final file that appears without a visible crdownload phase
        (missed between polls) is tracked once its size is stable."""
        (self.staging / "direct.pdf").write_bytes(b"direct bytes")
        rows = self._wait_rows(1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["filename"], "direct.pdf")

    def test_stop_prevents_tracking_after_session_end(self):
        """A file that completes after the session end is never tracked
        (the watch stops and joins before the stability window passes)."""
        (self.staging / "late.pdf").write_bytes(b"late bytes")
        self.watcher.stop()
        time.sleep(0.6)  # well past the stability window
        self.assertEqual(len(self._rows()), 0)


class ClipboardAssistTests(unittest.TestCase):
    """3c: the manual session's clipboard assist: the control action
    ``clipboard {field}`` writes the X11 CLIPBOARD of the session display
    via xclip (value over stdin, never in argv, logs, or the control
    response); the clipboard is cleared at the session end."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        config.DISPLAY_DIR.mkdir(parents=True)
        self.db = Database(self.tmp / "bc.db")
        self.task_id = self.db.create_task("svc", "u1", mode="manual")
        # No ntfy network access from the unit tests.
        self.db.set_setting("ntfy_topic", "")
        # Bound every hold: the default manual deadline is an hour, which a
        # stuck test must not wait for.
        self.db.set_setting("manual_session_deadline_seconds", "30")
        self.popen_args = None
        self.fake_proc = None

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    @staticmethod
    def _creds(**overrides):
        creds = {"item_id": "i1", "user": "alice", "password": "s3cret",
                 "otp": "999999", "url": "https://portal.example/"}
        creds.update(overrides)
        return creds

    @staticmethod
    def _fake_xclip(calls):
        """A stubbed xclip: records (argv, stdin) and exits 0."""
        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs.get("input")))
            return subprocess.CompletedProcess(cmd, 0)
        return fake_run

    def _fake_popen(self, args, **kwargs):
        self.popen_args = args
        return self.fake_proc

    def _run_task(self, *, credentials=None, vault_error=None):
        """One manual run_task with the environment stubbed (same
        pattern as the 3a tests)."""
        if vault_error is not None:
            patcher = mock.patch.object(
                runner, "_vault_preflight", side_effect=vault_error)
        else:
            patcher = mock.patch.object(
                runner, "_vault_preflight", return_value=credentials)
        with patcher, \
                mock.patch.object(runner, "_manual_browser_binary",
                                  return_value="/fake/chrome"), \
                mock.patch.object(runner.subprocess, "Popen",
                                  side_effect=self._fake_popen), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]):
            return runner.run_task(self.task_id)

    def _send_actions(self, actions):
        """Send control actions in order once the run's control socket
        exists; each response (or ControlError) lands in self.results."""
        sock_path = pause.control_sock_path(1)
        deadline = time.time() + 30
        while not sock_path.exists():
            if time.time() > deadline:
                self.fail("control socket never appeared")
            time.sleep(0.02)
        client = ControlClient(sock_path)
        self.results = []
        for action, args in actions:
            try:
                self.results.append(client.request(action, **args))
            except ControlError as e:
                self.results.append(e)

    # -- resolver unit tests ------------------------------------------

    def test_username_and_password_from_preflight_cache(self):
        creds = self._creds()
        self.assertEqual(
            runner._manual_clipboard_value(self.db, creds, "username"),
            "alice")
        self.assertEqual(
            runner._manual_clipboard_value(self.db, creds, "password"),
            "s3cret")

    def test_otp_fresh_fetch_per_call(self):
        creds = self._creds()
        with mock.patch.object(runner.config, "vault_settings",
                               return_value=("https://vault.example/api",
                                              "")), \
                mock.patch.object(runner, "get_totp",
                                  side_effect=["111111", "222222"]) as totp:
            self.assertEqual(
                runner._manual_clipboard_value(self.db, creds, "otp"),
                "111111")
            self.assertEqual(
                runner._manual_clipboard_value(self.db, creds, "otp"),
                "222222")
        self.assertEqual(totp.call_count, 2)
        for call in totp.call_args_list:
            self.assertEqual(call.args[0],
                             "https://vault.example/api/object/totp/i1")

    def test_otp_without_totp_entry(self):
        creds = self._creds()
        with mock.patch.object(runner.config, "vault_settings",
                               return_value=("https://vault.example/api",
                                              "")), \
                mock.patch.object(runner, "get_totp", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                runner._manual_clipboard_value(self.db, creds, "otp")
        self.assertIn("no TOTP entry", str(ctx.exception))

    def test_otp_without_api_url(self):
        creds = self._creds()
        with mock.patch.object(runner.config, "vault_settings",
                               return_value=("", "")), \
                mock.patch.object(runner, "get_totp") as totp:
            with self.assertRaises(RuntimeError) as ctx:
                runner._manual_clipboard_value(self.db, creds, "otp")
        self.assertIn("vault API URL", str(ctx.exception))
        totp.assert_not_called()

    def test_no_credentials_clean_error(self):
        for field in ("username", "password", "otp"):
            with self.assertRaises(RuntimeError) as ctx:
                runner._manual_clipboard_value(self.db, None, field)
            message = str(ctx.exception)
            self.assertIn("no vault credentials", message)
            self.assertNotIn("s3cret", message)

    def test_unknown_field_rejected(self):
        with self.assertRaises(ValueError):
            runner._manual_clipboard_value(self.db, self._creds(), "token")

    # -- xclip writer unit tests ----------------------------------------

    def test_x11_clipboard_value_via_stdin_not_argv(self):
        calls = []
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=self._fake_xclip(calls)):
            runner._x11_clipboard("s3cret")
        self.assertEqual(len(calls), 1)
        cmd, stdin = calls[0]
        self.assertEqual(cmd, ["/fake/xclip", "-selection", "clipboard"])
        self.assertEqual(stdin, b"s3cret")
        # The value is on stdin only - never in the argv the process list
        # would show.
        self.assertFalse(any("s3cret" in arg for arg in cmd))

    def test_x11_clipboard_xclip_missing(self):
        with mock.patch.object(runner.shutil, "which", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                runner._x11_clipboard("s3cret")
        message = str(ctx.exception)
        self.assertIn("xclip", message)
        self.assertNotIn("s3cret", message)

    def test_x11_clipboard_failure_clean_error(self):
        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(
                cmd, 1, stdout=b"",
                stderr=b"xclip: Can't open display: :99\n")
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=fake_run):
            with self.assertRaises(RuntimeError) as ctx:
                runner._x11_clipboard("s3cret")
        message = str(ctx.exception)
        self.assertIn("xclip failed", message)
        self.assertNotIn("s3cret", message)

    # -- end-to-end through the session hold ----------------------------

    def test_clipboard_password_written_not_returned(self):
        """The clipboard action writes the password to the X11 CLIPBOARD;
        the control response carries the protocol frame only (no value),
        and the session end clears the clipboard to a space."""
        self.fake_proc = _FakeChromeProc()
        xclip_calls = []
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=self._fake_xclip(xclip_calls)):
            thread = threading.Thread(
                target=self._send_actions,
                args=([("clipboard", {"field": "password"}),
                       ("resume", {})],))
            thread.start()
            try:
                exit_code = self._run_task(credentials=self._creds())
            finally:
                thread.join(timeout=40)
                self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 0)
        # The password was written, the session end cleared it.
        self.assertEqual([stdin for _cmd, stdin in xclip_calls],
                         [b"s3cret", b" "])
        # The response is the protocol frame only - no value in it.
        response = self.results[0]
        self.assertIsInstance(response, dict)
        self.assertTrue(response["ok"])
        self.assertEqual(set(response), {"v", "ok"})
        self.assertNotIn("s3cret", json.dumps(self.results))

    def test_clipboard_username_written(self):
        self.fake_proc = _FakeChromeProc()
        xclip_calls = []
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=self._fake_xclip(xclip_calls)):
            thread = threading.Thread(
                target=self._send_actions,
                args=([("clipboard", {"field": "username"}),
                       ("resume", {})],))
            thread.start()
            try:
                self._run_task(credentials=self._creds())
            finally:
                thread.join(timeout=40)
                self.assertFalse(thread.is_alive())
        self.assertEqual([stdin for _cmd, stdin in xclip_calls],
                         [b"alice", b" "])

    def test_clipboard_otp_fresh_per_click(self):
        """Two clipboard otp clicks fetch two fresh TOTP values from the
        vault (never the stale preflight copy)."""
        self.fake_proc = _FakeChromeProc()
        xclip_calls = []
        totp_values = iter(["111111", "222222"])
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=self._fake_xclip(xclip_calls)), \
                mock.patch.object(runner, "get_totp",
                                  side_effect=lambda _url:
                                  next(totp_values)) as totp, \
                mock.patch.object(runner.config, "vault_settings",
                                  return_value=("https://vault.example/api",
                                                 "")):
            thread = threading.Thread(
                target=self._send_actions,
                args=([("clipboard", {"field": "otp"}),
                       ("clipboard", {"field": "otp"}),
                       ("resume", {})],))
            thread.start()
            try:
                self._run_task(credentials=self._creds())
            finally:
                thread.join(timeout=40)
                self.assertFalse(thread.is_alive())
        self.assertEqual([stdin for _cmd, stdin in xclip_calls],
                         [b"111111", b"222222", b" "])
        self.assertEqual(totp.call_count, 2)
        for call in totp.call_args_list:
            self.assertEqual(call.args[0],
                             "https://vault.example/api/object/totp/i1")

    def test_clipboard_without_credentials_ok_false(self):
        """Vault absent at session start: the clipboard action fails with
        a clean error (no value anywhere); the session itself still ends
        normally on resume."""
        self.fake_proc = _FakeChromeProc()
        xclip_calls = []
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=self._fake_xclip(xclip_calls)):
            thread = threading.Thread(
                target=self._send_actions,
                args=([("clipboard", {"field": "password"}),
                       ("resume", {})],))
            thread.start()
            try:
                exit_code = self._run_task(
                    vault_error=VaultAPIError("vault down"))
            finally:
                thread.join(timeout=40)
                self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 0)
        error = self.results[0]
        self.assertIsInstance(error, ControlError)
        message = str(error)
        self.assertIn("no vault credentials", message)
        self.assertNotIn("s3cret", message)
        # No value was ever written; only the session-end clear ran.
        self.assertEqual([stdin for _cmd, stdin in xclip_calls], [b" "])
        self.assertIsInstance(self.results[1], dict)


class _FakeCdpFrame:
    """A stand-in for one frame of the session browser."""

    def __init__(self):
        self.evaluated = []

    def evaluate(self, script):
        self.evaluated.append(script)


class _FakeCdpPage:
    """A stand-in for one page of the session browser."""

    def __init__(self, url="https://start.example/"):
        self.url = url
        self.frames = [_FakeCdpFrame()]
        self.handlers = []
        self._closed = False

    def is_closed(self):
        return self._closed

    def title(self):
        return "Start"

    def on(self, event, callback):
        self.handlers.append(event)


class _FakeCdpContext:
    """A stand-in for the session browser's default context."""

    def __init__(self, pages=()):
        self.pages = list(pages)
        self.init_scripts = []
        self.handlers = []

    def add_init_script(self, script):
        self.init_scripts.append(script)

    def on(self, event, callback):
        self.handlers.append(event)


class _FakeCdpBrowserType:
    """A stand-in for ``playwright.chromium`` (the real
    ``connect_over_cdp`` lives on the browser type)."""

    def __init__(self, pw):
        self._pw = pw

    def connect_over_cdp(self, endpoint):
        pw = self._pw
        if pw.attach_error is not None:
            raise pw.attach_error
        pw.endpoint = endpoint
        return _FakeCdpBrowser(pw.context)


class _FakeCdpPlaywright:
    """A stand-in for ``sync_playwright()``'s CDP attach path (the
    live attach is covered by Validation step 2)."""

    def __init__(self, context=None, attach_error=None):
        self.context = context
        self.attach_error = attach_error
        self.endpoint = None
        self.stopped = False
        self.chromium = _FakeCdpBrowserType(self)

    def start(self):
        return self

    def stop(self):
        self.stopped = True


class _FakeCdpBrowser:
    def __init__(self, context):
        self.contexts = [context]


class CaptureInstallerTests(unittest.TestCase):
    """3d: the in-page capture listener script (static properties; the
    live behavior is covered by Validation step 2)."""

    def test_installer_script_properties(self):
        js = runner._CAPTURE_INSTALLER_JS
        # Idempotent per document: an already-installed frame is not
        # double-listened (the init script re-runs on every navigation).
        self.assertIn("__bcCaptureInstalled", js)
        # Both event types, capture phase (the listener sees the event
        # before the page's own scripts).
        self.assertIn('addEventListener("click"', js)
        self.assertIn('addEventListener("change"', js)
        # Delivery over the prefixed console channel (no other channel).
        self.assertIn("console.debug", js)
        self.assertIn(runner._CAPTURE_CONSOLE_PREFIX, js)
        # Element metadata only - never a field value.
        self.assertNotRegex(js, r"\.value\b")
        self.assertNotIn("innerHTML", js)


class CapturePlumbingTests(unittest.TestCase):
    """3d: the runner-side trace plumbing without a browser (console /
    download handlers, download-URL matching, pump, trace
    serialization, one-shot guard)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_run_dir = config.RUN_DIR
        config.RUN_DIR = self.tmp / "runs"
        self.capture = runner._ManualCapture(1)

    def tearDown(self):
        config.RUN_DIR = self._old_run_dir
        self._tmp.cleanup()

    @staticmethod
    def _msg(mtype, text):
        class _Msg:
            pass
        msg = _Msg()
        msg.type = mtype
        msg.text = text
        return msg

    def test_console_handler_records_prefixed_event(self):
        payload = {"type": "click", "ts": 1234.5,
                   "el": {"tag": "button", "role": None,
                          "name": "Download", "label": None,
                          "text": "Download", "url": "https://x.example/",
                          "rect": {"x": 0, "y": 0, "w": 10, "h": 10}}}
        self.capture._on_console(self._msg(
            "debug",
            runner._CAPTURE_CONSOLE_PREFIX + json.dumps(payload)))
        self.assertEqual(self.capture._events, [payload])

    def test_console_handler_ignores_other_messages(self):
        junk = {"type": "click", "el": {"tag": "a"}}
        for msg in (
                self._msg("log",
                          runner._CAPTURE_CONSOLE_PREFIX + json.dumps(junk)),
                self._msg("debug", "unrelated console noise"),
                self._msg("debug",
                          runner._CAPTURE_CONSOLE_PREFIX + "not json"),
                self._msg("debug",
                          runner._CAPTURE_CONSOLE_PREFIX + "[1, 2]")):
            self.capture._on_console(msg)
        self.assertEqual(self.capture._events, [])

    def test_console_handler_ignores_malformed_message_object(self):
        class _Broken:
            @property
            def type(self):
                raise RuntimeError("loop gone")
        self.capture._on_console(_Broken())  # must not raise
        self.assertEqual(self.capture._events, [])

    def test_download_handler_records_url_and_name(self):
        class _Download:
            url = "https://portal.example/doc.pdf?token=abc"
            suggested_filename = "doc.pdf"
        self.capture._on_download(_Download())
        self.assertEqual(len(self.capture._downloads), 1)
        record = self.capture._downloads[0]
        self.assertEqual(record["url"],
                         "https://portal.example/doc.pdf?token=abc")
        self.assertEqual(record["suggested_filename"], "doc.pdf")
        self.assertEqual(self.capture._events[0]["type"], "download")
        # The trace copy is pure (no consumption marker leaks into it).
        self.assertNotIn("consumed", self.capture._events[0])

    def test_download_url_for_matches_and_consumes(self):
        class _Download:
            def __init__(self, url, name):
                self.url = url
                self.suggested_filename = name
        self.capture._on_download(_Download("https://a/1.pdf", "a.pdf"))
        self.capture._on_download(_Download("https://a/2.pdf", "a.pdf"))
        # Newest matching record first, each consumed exactly once.
        self.assertEqual(self.capture.download_url_for("a.pdf"),
                         "https://a/2.pdf")
        self.assertEqual(self.capture.download_url_for("a.pdf"),
                         "https://a/1.pdf")
        self.assertEqual(self.capture.download_url_for("a.pdf"), "")
        self.assertEqual(self.capture.download_url_for("other.pdf"), "")

    def test_pump_records_initial_and_changed_urls(self):
        page = _FakeCdpPage()
        self.capture._attach_page(page)
        with mock.patch.object(runner, "scan_elements",
                               return_value=[{"role": "button",
                                               "name": "Download"}]):
            self.capture.pump()
            self.assertEqual(len(self.capture._events), 1)
            first = self.capture._events[0]
            self.assertEqual(first["type"], "navigation")
            self.assertEqual(first["url"], "https://start.example/")
            self.assertEqual(first["title"], "Start")
            self.assertEqual(first["elements"],
                             [{"role": "button", "name": "Download"}])
            page.url = "https://next.example/page"
            self.capture.pump()
            self.capture.pump()  # same URL: no duplicate record
            self.assertEqual(len(self.capture._events), 2)
            self.assertEqual(self.capture._events[1]["url"],
                             "https://next.example/page")

    def test_pump_attaches_new_pages_and_drops_closed_pages(self):
        page = _FakeCdpPage()
        self.capture._attach_page(page)
        self.capture.pump()
        page._closed = True
        new_page = _FakeCdpPage("https://popup.example/")
        self.capture._on_new_page(new_page)  # the loop-thread path
        with mock.patch.object(runner, "scan_elements", return_value=[]):
            self.capture.pump()
        self.assertEqual(self.capture._pages, [new_page])
        self.assertEqual(len(new_page.handlers), 2)
        self.assertTrue(new_page.frames[0].evaluated)
        urls = [e["url"] for e in self.capture._events
                if e["type"] == "navigation"]
        self.assertEqual(urls, ["https://start.example/",
                                "https://popup.example/"])

    def test_one_shot_guard(self):
        self.capture._pw = object()
        with self.assertRaises(RuntimeError) as ctx:
            self.capture.start(9222)
        self.assertIn("already started", str(ctx.exception))
        self.assertTrue(self.capture.active)

    def test_trace_written_to_runfile(self):
        self.capture._events.append(
            {"type": "navigation", "url": "https://x.example/",
             "title": "t", "ts": 1.0, "elements": []})
        self.capture._started = True
        self.capture._started_at = "2026-11-26 05:00:00"
        self.capture.close()
        path = config.RUN_DIR / "1" / "capture_trace.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["run_id"], 1)
        self.assertTrue(payload["captured"])
        self.assertEqual(payload["started_at"], "2026-11-26 05:00:00")
        self.assertIsNotNone(payload["ended_at"])
        self.assertEqual(payload["events"][0]["type"], "navigation")
        # Idempotent: a second close rewrites the same trace.
        self.capture.close()
        self.assertEqual(json.loads(path.read_text())["events"],
                         payload["events"])

    def test_close_without_capture_writes_empty_trace(self):
        self.capture.close()
        path = config.RUN_DIR / "1" / "capture_trace.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(payload["captured"])
        self.assertIsNone(payload["started_at"])
        self.assertEqual(payload["events"], [])


class CaptureSessionTests(unittest.TestCase):
    """3d: capture_start / status through the session hold (the real
    ControlServer, the fake Chrome child, the fake CDP browser)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        config.DISPLAY_DIR.mkdir(parents=True)
        self.db = Database(self.tmp / "bc.db")
        self.task_id = self.db.create_task("svc", "u1", mode="manual")
        self.db.set_setting("ntfy_topic", "")
        self.db.set_setting("manual_session_deadline_seconds", "30")
        self.popen_args = None
        self.fake_proc = None
        self.results = []

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _fake_popen(self, args, **kwargs):
        self.popen_args = args
        return self.fake_proc

    @staticmethod
    def _fake_subprocess_run(cmd, **kwargs):
        """A no-op stand-in for ``subprocess.run`` (the session end's
        xclip clipboard clear; its behavior is the 3c test's subject)."""
        return subprocess.CompletedProcess(cmd, 0)

    def _run_task(self, fake_pw):
        """One manual run_task with the environment and the CDP attach
        stubbed (same pattern as the 3a/3c tests). The element scan is
        stubbed: the fake CDP page has no real DOM (a live scan would
        retry with sleeps)."""
        with mock.patch.object(runner, "_vault_preflight",
                               return_value=None), \
                mock.patch.object(runner, "_manual_browser_binary",
                                  return_value="/fake/chrome"), \
                mock.patch.object(runner.subprocess, "Popen",
                                  side_effect=self._fake_popen), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=self._fake_subprocess_run), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]), \
                mock.patch.object(runner, "sync_playwright",
                                  side_effect=lambda: fake_pw), \
                mock.patch.object(runner, "scan_elements",
                                  return_value=[]):
            return runner.run_task(self.task_id)

    def _send_actions(self, actions):
        """Send control actions in order once the run's control socket
        exists (like the 3c tests)."""
        sock_path = pause.control_sock_path(1)
        deadline = time.time() + 30
        while not sock_path.exists():
            if time.time() > deadline:
                self.fail("control socket never appeared")
            time.sleep(0.02)
        client = ControlClient(sock_path)
        for action, args in actions:
            try:
                self.results.append(client.request(action, **args))
            except ControlError as e:
                self.results.append(e)

    def test_capture_start_success_status_and_trace(self):
        """capture_start attaches CDP (one-shot), status reports the
        capture state, the trace lands in the run's data dir, and the
        CDP connection is torn down before the Chrome child is killed."""
        self.fake_proc = _FakeChromeProc()
        page = _FakeCdpPage()
        context = _FakeCdpContext(pages=[page])
        fake_pw = _FakeCdpPlaywright(context=context)
        actions = [("capture_start", {}),
                   ("status", {}),
                   ("capture_start", {}),
                   ("resume", {})]
        thread = threading.Thread(
            target=self._send_actions,
            kwargs={"actions": actions})
        thread.start()
        try:
            exit_code = self._run_task(fake_pw)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")
        # The attach used the display family's loopback CDP port and
        # installed the listener (init script for future loads, evaluate
        # for the open frame) plus the event subscriptions.
        self.assertEqual(fake_pw.endpoint, "http://127.0.0.1:9222")
        self.assertEqual(context.init_scripts,
                         [runner._CAPTURE_INSTALLER_JS])
        self.assertEqual(context.handlers, ["page"])
        self.assertEqual(page.handlers, ["console", "download"])
        self.assertEqual(page.frames[0].evaluated,
                         [runner._CAPTURE_INSTALLER_JS])
        # The responses: ok, the live status (capture on), the one-shot
        # guard error, the resume frame.
        ok, status, again, resume = self.results
        self.assertEqual(ok, {"v": 2, "ok": True, "capture": True})
        self.assertEqual(status, {"v": 2, "ok": True, "downloads": 0,
                                  "capture": True})
        self.assertIsInstance(again, ControlError)
        self.assertIn("already started", str(again))
        self.assertIsInstance(resume, dict)
        # The CDP connection was torn down before the Chrome child.
        self.assertTrue(fake_pw.stopped)
        self.assertTrue(self.fake_proc.terminated)
        # The trace was written: captured, with the pump's starting
        # navigation record of the open page.
        trace_path = config.RUN_DIR / "1" / "capture_trace.json"
        payload = json.loads(trace_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["captured"])
        navigations = [e for e in payload["events"]
                       if e["type"] == "navigation"]
        self.assertEqual(
            [e["url"] for e in navigations],
            [sanitize_url("https://start.example/")])

    def test_capture_start_failure_session_continues(self):
        """A failed CDP attach reports a clean error (no internals), the
        session keeps serving (status shows capture off), and the trace
        is written as uncaptured."""
        self.fake_proc = _FakeChromeProc()
        fake_pw = _FakeCdpPlaywright(
            context=_FakeCdpContext(), attach_error=RuntimeError("boom"))
        actions = [("capture_start", {}),
                   ("status", {}),
                   ("resume", {})]
        thread = threading.Thread(
            target=self._send_actions,
            kwargs={"actions": actions})
        thread.start()
        try:
            exit_code = self._run_task(fake_pw)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")
        error, status, resume = self.results
        self.assertIsInstance(error, ControlError)
        message = str(error)
        self.assertIn("capture_start failed", message)
        self.assertNotIn("boom", message)
        self.assertEqual(status, {"v": 2, "ok": True, "downloads": 0,
                                  "capture": False})
        self.assertIsInstance(resume, dict)
        # The half-started playwright instance was stopped, the trace
        # written as uncaptured (an empty phase B record).
        self.assertTrue(fake_pw.stopped)
        payload = json.loads(
            (config.RUN_DIR / "1" / "capture_trace.json")
            .read_text(encoding="utf-8"))
        self.assertFalse(payload["captured"])
        self.assertEqual(payload["events"], [])

    def test_status_counts_tracked_downloads(self):
        """The status download count is the run's tracked (non-duplicate)
        download rows."""
        self.fake_proc = _FakeChromeProc()
        self.db.insert_download(
            run_id=1, task_id=self.task_id,
            url="http://127.0.0.1:8787/doc.pdf", filename="doc.pdf",
            size=100, sha256="0" * 64,
            saved_path=str(self.tmp / "downloads" / "doc.pdf"))
        actions = [("status", {}), ("resume", {})]
        thread = threading.Thread(
            target=self._send_actions,
            kwargs={"actions": actions})
        thread.start()
        try:
            exit_code = self._run_task(_FakeCdpPlaywright(
                context=_FakeCdpContext()))
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 0)
        status, resume = self.results
        self.assertEqual(status, {"v": 2, "ok": True, "downloads": 1,
                                  "capture": False})
        self.assertIsInstance(resume, dict)


class CaptureWatcherUrlTests(unittest.TestCase):
    """3d: the download watcher feeds the tracked row's URL from the
    capture's CDP download event."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        self.db = Database(self.tmp / "bc.db")
        self.db.set_setting("download_dir", str(self.tmp / "downloads"))
        self.task_id = self.db.create_task("svc", "u1", mode="manual")
        self.task = self.db.get_task(self.task_id)
        self.run_id = self.db.create_run(self.task_id)
        self.staging = self.tmp / "staging"
        self.staging.mkdir()
        self.capture = runner._ManualCapture(self.run_id)
        self.watcher = runner._ManualDownloadWatcher(
            self.staging, self.run_id, self.task, self.db,
            poll_interval=0.05, stable_seconds=0.3,
            url_source=self.capture.download_url_for)
        self.watcher.start()

    def tearDown(self):
        self.watcher.stop()
        self.capture.close()
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _wait_rows(self, count, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            rows = self.db.list_downloads(run_id=self.run_id)
            if len(rows) >= count:
                return rows
            time.sleep(0.02)
        return self.db.list_downloads(run_id=self.run_id)

    def test_tracked_row_url_from_cdp_download_event(self):
        """A CDP download event recorded for the file fills the tracked
        row's URL (sanitized: the query string is stripped)."""
        class _Download:
            url = "https://portal.example/doc.pdf?token=abc"
            suggested_filename = "doc.pdf"
        self.capture._on_download(_Download())
        partial = self.staging / "doc.pdf.crdownload"
        partial.write_bytes(b"invoice bytes")
        time.sleep(0.15)
        os.replace(partial, self.staging / "doc.pdf")
        rows = self._wait_rows(1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"],
                         "https://portal.example/doc.pdf")

    def test_tracked_row_url_empty_without_download_event(self):
        """Without a recorded CDP download event (phase A download) the
        row's URL stays empty (the 3b behavior)."""
        partial = self.staging / "doc.pdf.crdownload"
        partial.write_bytes(b"invoice bytes")
        time.sleep(0.15)
        os.replace(partial, self.staging / "doc.pdf")
        rows = self._wait_rows(1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], "")


if __name__ == "__main__":
    unittest.main()
