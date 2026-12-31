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
``subprocess.Popen`` (value over stdin, never argv, logs, or the control
response; the fake owner stays alive like the real selection owner) and
verified by the clipboard read-back (``_x11_clipboard_readback``, patched
to the simulated clipboard: the last owner's stdin buffer); the clipboard
is cleared at the session end.

3d (capture + trace + status): the in-page listener script is tested by
static properties (the live CDP attach is Validation step 2); the
runner-side plumbing (console/download handlers, URL matching, pump,
trace serialization, one-shot guard) runs without a browser;
``capture_start``/``status`` go through the real session hold with a
fake CDP browser.

3e (finalize: trainer hook + edge hardening): the session-end hook
trains the deterministic recipe proposal from the capture trace when it
holds a download event (validated YAML in the run's data dir; a
trace without a download event writes none; a training failure is
reported with the raw trace kept); the deadline timeout with a trace
still writes the trace and the proposal, and the CDP teardown against
an already-dead session browser degrades cleanly.
"""

import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config, display, egress, pause, runner  # noqa: E402
from billcollector.control import ControlClient, ControlError, PROTOCOL_VERSION  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.recipes import validate_recipe  # noqa: E402
from billcollector.redaction import sanitize_url  # noqa: E402
from billcollector.vault import VaultAPIError  # noqa: E402


def _dummy_auth_file(path, _password):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"test-auth")
    path.chmod(0o600)
    return path


@pytest.fixture
def manual_proxy():
    proxy = mock.Mock()
    proxy.url = "http://127.0.0.1:9999"
    proxy.policy.validate_url = mock.Mock()
    return proxy


@pytest.fixture(autouse=True)
def stub_manual_egress(request, manual_proxy):
    manual = mock.Mock()
    with tempfile.TemporaryDirectory() as auth_dir, \
            mock.patch.object(config, "VNC_AUTH_DIR", Path(auth_dir)), \
            mock.patch.object(display, "write_rfb_auth",
                              side_effect=_dummy_auth_file), \
            mock.patch.object(runner.egress, "EgressProxy",
                              return_value=manual_proxy), \
            mock.patch.object(runner.egress, "ManualEgress",
                              return_value=manual) as manual_type:
        if request.instance is not None:
            request.instance.manual_proxy = manual_proxy
            request.instance.manual_type = manual_type
        yield manual_proxy, manual_type


def test_clipboard_timer_clears_and_can_be_cancelled():
    with mock.patch.object(runner, "_x11_clipboard") as write:
        runner._schedule_clipboard_clear(0.01)
        time.sleep(0.05)
        write.assert_called_once_with(" ")
        runner._schedule_clipboard_clear(30)
        runner._cancel_clipboard_clear()
        write.reset_mock()
        time.sleep(0.02)
        write.assert_not_called()


def test_first_paste_cancels_timer_and_clears():
    with mock.patch.object(runner, "_x11_clipboard") as write, \
            mock.patch.object(runner, "_cancel_clipboard_clear") as cancel:
        runner._clipboard_pasted()
        cancel.assert_called_once_with()
        write.assert_called_once_with(" ")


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


class _DyingChromeProc:
    """A stand-in for the manual session's plain-Chrome child that stays
    up until the test marks it dead (the user closing the window)."""

    def __init__(self):
        self.dead = False
        self.terminated = False

    def poll(self):
        return 0 if self.dead else None

    def terminate(self):
        self.terminated = True
        self.dead = True

    def kill(self):
        self.dead = True

    def wait(self, timeout=None):
        self.dead = True
        return 0


class _FakeXclipStdin:
    """A pipe-stdin stand-in: records the value written by the runner,
    tolerates the writer's close, and keeps the buffer readable after it
    (a closed BytesIO would not)."""

    def __init__(self):
        self._buf = bytearray()

    def write(self, data):
        self._buf.extend(data)

    def close(self):
        pass

    def getvalue(self):
        return bytes(self._buf)


class _FakeXclipProc:
    """A stand-in for the xclip selection owner: takes the value over
    stdin, then stays alive (poll() is None), like the real owner on this
    host (it is reaped by the display-stack teardown / killpg, never by
    the runner waiting on it)."""

    def __init__(self, cmd, **kwargs):
        self.cmd = cmd
        self.stdin = _FakeXclipStdin()
        self.stderr = io.BytesIO()

    def poll(self):
        return None


def _fake_readback(xclip_calls):
    """A stand-in for the session display's X11 CLIPBOARD read-back
    (patched over ``runner._x11_clipboard_readback``): the clipboard holds
    whatever the last xclip owner wrote over stdin (the fake owner's
    buffer), or is empty when the owner is dead or none has written yet -
    the same ground truth the production read-back provides (the owner's
    process state is never consulted)."""
    def _readback(xclip):
        if not xclip_calls:
            return b""
        owner = xclip_calls[-1]
        if owner.poll() is not None:
            return b""
        return owner.stdin.getvalue()
    return _readback


class _FakeDownload:
    """A stand-in for the CDP download event object."""

    def __init__(self, url, name):
        self.url = url
        self.suggested_filename = name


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
        self.xclip_calls = []

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _fake_popen(self, args, **kwargs):
        # The xclip clipboard clear (session end) shares the Popen stub:
        # it gets the staying-alive owner fake (recorded in xclip_calls,
        # which the simulated clipboard read-back serves from).
        if Path(args[0]).name == "xclip":
            proc = _FakeXclipProc(args)
            self.xclip_calls.append(proc)
            return proc
        self.popen_args = args
        return self.fake_proc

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
                mock.patch.object(runner, "_x11_clipboard_readback",
                                  side_effect=_fake_readback(
                                      self.xclip_calls)), \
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
        """The vault URL wins and reaches CDP, never Chrome argv."""
        manual_type = self.manual_type
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self._run_task(
            credentials={"item_id": "i1", "user": "u1", "password": "p",
                         "otp": None, "url": "https://vault.example/portal"})
        self.assertEqual(self.popen_args[-1], "about:blank")
        self.assertNotIn("https://vault.example/portal", self.popen_args)
        self.assertEqual(manual_type.call_args.args[1],
                         "https://vault.example/portal")

    def test_start_url_task_url_when_no_vault_url(self):
        """Without a vault item URL the task URL reaches CDP, not argv."""
        manual_type = self.manual_type
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self._run_task(credentials={"item_id": "i1", "user": "u1",
                                    "password": "p", "otp": None,
                                    "url": None})
        self.assertEqual(self.popen_args[-1], "about:blank")
        self.assertNotIn("http://task.example/start", self.popen_args)
        self.assertEqual(manual_type.call_args.args[1],
                         "http://task.example/start")

    def test_blank_tab_when_no_start_url_configured(self):
        """Vault down and no task start URL: Chrome opens a plain new tab
        (no URL argument)."""
        self.db.update_task(self.task_id, start_url=None)
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        self._run_task(vault_error=VaultAPIError("vault down"))
        self.assertNotIn("http://task.example/start", self.popen_args)
        self.assertEqual(self.popen_args[-1], "about:blank")
        self.assertFalse(any(a.startswith(("http://", "https://"))
                             for a in self.popen_args))

    def test_invalid_start_url_is_rejected_before_chrome(self):
        self.manual_proxy.policy.validate_url.side_effect = egress.EgressDenied(
            "invalid start URL")
        self.fake_proc = _FakeChromeProc(exit_immediately=True)
        assert self._run_task() == 1
        assert self.popen_args is None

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
        # The browser fills the run's Xvfb screen exactly (no X desktop
        # margin): the noVNC view shows the browser edge-to-edge.
        self.assertIn("--window-size=1280,1024", args)
        self.assertIn("--window-position=0,0", args)
        # Chrome 158 ignores --download-path: the profile's
        # download.default_directory preference points at the same staging
        # dir and is the mechanism that actually redirects the download.
        prefs = (config.profile_dir_for("svc", "u1")
                 / "Default" / "Preferences")
        content = json.loads(prefs.read_text(encoding="utf-8"))
        self.assertEqual(
            content["download"]["default_directory"],
            str(config.RUN_DIR / "1" / "downloads"))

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


class DownloadPreferenceTests(unittest.TestCase):
    """The profile Preferences write that points Chrome (158 ignores the
    --download-path launch flag) at the per-run download staging dir."""

    @staticmethod
    def _prefs(profile_dir):
        return profile_dir / "Default" / "Preferences"

    def _run(self, fn):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            fn(profile)
            return json.loads(
                self._prefs(profile).read_text(encoding="utf-8"))

    def test_creates_preferences_when_missing(self):
        content = self._run(
            lambda p: runner._set_download_preference(p, "/staging/run1"))
        self.assertEqual(
            content["download"]["default_directory"], "/staging/run1")

    def test_merges_existing_preferences(self):
        def write(profile):
            prefs = self._prefs(profile)
            prefs.parent.mkdir(parents=True)
            prefs.write_text(json.dumps({
                "plugins": {"always_open_pdf_externally": True},
                "download": {"directory_list": ["/old"]},
                "profile": {"name": "svc_u1"},
            }), encoding="utf-8")
            runner._set_download_preference(profile, "/staging/run2")
        content = self._run(write)
        self.assertTrue(content["plugins"]["always_open_pdf_externally"])
        self.assertEqual(content["profile"]["name"], "svc_u1")
        self.assertEqual(content["download"]["directory_list"], ["/old"])
        self.assertEqual(
            content["download"]["default_directory"], "/staging/run2")

    def test_key_rewritten_per_run(self):
        def rewrite(profile):
            runner._set_download_preference(profile, "/staging/run1")
            runner._set_download_preference(profile, "/staging/run2")
        content = self._run(rewrite)
        self.assertEqual(
            content["download"]["default_directory"], "/staging/run2")

    def test_unreadable_preferences_replaced(self):
        def corrupt(profile):
            prefs = self._prefs(profile)
            prefs.parent.mkdir(parents=True)
            prefs.write_text("not json", encoding="utf-8")
            runner._set_download_preference(profile, "/staging/run3")
        content = self._run(corrupt)
        self.assertEqual(
            content["download"]["default_directory"], "/staging/run3")
        self.assertNotIn("profile", content)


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
        self.xclip_calls = []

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

    def _fake_popen(self, args, **kwargs):
        # The xclip clipboard actions share the Popen stub with the
        # Chrome launch: xclip gets the staying-alive owner fake (recorded
        # in xclip_calls), Chrome the session fake.
        if Path(args[0]).name == "xclip":
            proc = _FakeXclipProc(args)
            self.xclip_calls.append(proc)
            return proc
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
                mock.patch.object(runner, "_x11_clipboard_readback",
                                  side_effect=_fake_readback(
                                      self.xclip_calls)), \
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
        totp_bodies = [
            json.dumps({"success": True, "data": {"object": "string",
                                                  "data": "111111"}}),
            json.dumps({"success": True, "data": {"object": "string",
                                                  "data": "222222"}}),
        ]
        with mock.patch.object(runner.config, "vault_settings",
                               return_value=("https://vault.example/api",
                                              "")), \
                mock.patch.object(runner, "get_totp",
                                  side_effect=totp_bodies) as totp:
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

    def test_otp_body_without_code_raises_clean_error(self):
        """A TOTP response body that carries no data.data code is treated
        like a missing TOTP entry: a clean error, never the raw body."""
        creds = self._creds()
        with mock.patch.object(runner.config, "vault_settings",
                               return_value=("https://vault.example/api",
                                              "")), \
                mock.patch.object(runner, "get_totp",
                                  return_value=json.dumps(
                                      {"success": False,
                                       "message": "totp unavailable"})):
            with self.assertRaises(RuntimeError) as ctx:
                runner._manual_clipboard_value(self.db, creds, "otp")
        message = str(ctx.exception)
        self.assertIn("no TOTP entry", message)
        self.assertNotIn("totp unavailable", message)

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
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                  mock.patch.object(runner.subprocess, "Popen",
                                    side_effect=self._fake_popen), \
                  mock.patch.object(runner, "_x11_clipboard_readback",
                                    side_effect=_fake_readback(
                                        self.xclip_calls)):
            runner._x11_clipboard("s3cret")
        self.assertEqual(len(self.xclip_calls), 1)
        proc = self.xclip_calls[0]
        self.assertEqual(proc.cmd, ["/fake/xclip", "-selection", "clipboard"])
        # The read-back confirmed the value on the clipboard: the success
        # path (no exception), the value went over stdin.
        self.assertEqual(proc.stdin.getvalue(), b"s3cret")
        # The value is on stdin only - never in the argv the process list
        # would show.
        self.assertFalse(any("s3cret" in arg for arg in proc.cmd))

    def test_x11_clipboard_xclip_missing(self):
        with mock.patch.object(runner.shutil, "which", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                runner._x11_clipboard("s3cret")
        message = str(ctx.exception)
        self.assertIn("xclip", message)
        self.assertNotIn("s3cret", message)

    def test_x11_clipboard_early_exit_clean_error(self):
        class _DeadProc:
            """An xclip that exits before it can own the selection
            (the real one's failure mode for a missing or dead
            display)."""
            def __init__(self, cmd, **kwargs):
                self.cmd = cmd
                self.stdin = _FakeXclipStdin()
                self.stderr = io.BytesIO(
                    b"xclip: Can't open display: :99\n")
            def poll(self):
                return 1
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                  mock.patch.object(runner.subprocess, "Popen",
                                    side_effect=_DeadProc), \
                  mock.patch.object(runner, "_x11_clipboard_readback",
                                    side_effect=_fake_readback(
                                        self.xclip_calls)):
            with self.assertRaises(RuntimeError) as ctx:
                runner._x11_clipboard("s3cret")
        message = str(ctx.exception)
        self.assertIn("xclip failed", message)
        # The error path read the (dead) owner's stderr detail.
        self.assertIn("Can't open display", message)
        self.assertNotIn("s3cret", message)

    def test_x11_clipboard_popen_error_clean_message(self):
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                 mock.patch.object(runner.subprocess, "Popen",
                                   side_effect=OSError("spawn failed")):
            with self.assertRaises(RuntimeError) as ctx:
                runner._x11_clipboard("s3cret")
        message = str(ctx.exception)
        self.assertIn("xclip could not be started", message)
        self.assertNotIn("s3cret", message)

    def test_x11_clipboard_success_is_readback_not_proc_state(self):
        """When the forked child is reparented away from the runner
        (this host's WSL2 behavior) the owner's process state is
        unprovable: poll() reports a fake death (waitpid ECHILD) and the
        recorded pid is unusable (a signal-0 probe gets ESRCH) - yet the
        owner is alive and owns the X11 selection. Success must come from
        the read-back match alone, never the proc state (whose failure
        branch would raise, and on a real pipe would block on the stderr
        read)."""
        def _dead_pid():
            for pid in range(1, 100000, 7919):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return pid
                except PermissionError:
                    continue
            raise AssertionError("no dead pid found")

        class _FakeDeathProc(_FakeXclipProc):
            """A live owner that poll() nevertheless reports dead, with a
            recorded pid that no longer exists (the WSL2 case where the
            live owner runs under a different pid)."""
            def __init__(self, cmd, **kwargs):
                super().__init__(cmd, **kwargs)
                self.pid = _dead_pid()
            def poll(self):
                return 0
        made = []
        def _spawn(cmd, **kwargs):
            inst = _FakeDeathProc(cmd, **kwargs)
            made.append(inst)
            return inst
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
               mock.patch.object(runner.subprocess, "Popen",
                                 side_effect=_spawn), \
               mock.patch.object(runner, "_x11_clipboard_readback",
                                 return_value=b"s3cret"):
            runner._x11_clipboard("s3cret")
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].stdin.getvalue(), b"s3cret")

    def test_x11_clipboard_readback_never_matches_clean_error(self):
        """The owner stays alive but the read-back never returns the
        value (the display never took it): a clean RuntimeError, the
        value never in the message, and no blocking on the owner's stderr
        (the live owner still holds the pipe's write end)."""
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
                  mock.patch.object(runner.subprocess, "Popen",
                                    side_effect=self._fake_popen), \
                  mock.patch.object(runner, "_x11_clipboard_readback",
                                    return_value=b""):
            with self.assertRaises(RuntimeError) as ctx:
                runner._x11_clipboard("s3cret")
        message = str(ctx.exception)
        self.assertIn("xclip failed", message)
        self.assertNotIn("s3cret", message)

    def test_x11_clipboard_stderr_read_bounded_when_write_end_held(self):
        """The regression for the wedged runner: the owner's stderr pipe
        is still held open (by the live reparented owner) with no data -
        a raw blocking read would wait forever; the bounded read returns
        empty instead."""
        class _HeldStderr:
            def __init__(self, fd):
                self._fd = fd
            def fileno(self):
                return self._fd
            def close(self):
                os.close(self._fd)

        class _Proc:
            pass
        read_fd, write_fd = os.pipe()
        try:
            proc = _Proc()
            proc.stderr = _HeldStderr(read_fd)
            started = time.monotonic()
            detail = runner._x11_clipboard_stderr(proc)
            elapsed = time.monotonic() - started
        finally:
            os.close(write_fd)
        self.assertEqual(detail, "")
        self.assertLess(elapsed, 1.5)

    def test_x11_clipboard_stderr_returns_buffered_detail(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"xclip: Can't open display: :99\n")
        os.close(write_fd)

        class _FdStderr:
            def __init__(self, fd):
                self._fd = fd
            def fileno(self):
                return self._fd
            def close(self):
                os.close(self._fd)

        class _Proc:
            pass
        proc = _Proc()
        proc.stderr = _FdStderr(read_fd)
        self.assertEqual(
            runner._x11_clipboard_stderr(proc),
            "xclip: Can't open display: :99")

    # -- end-to-end through the session hold ----------------------------

    def test_clipboard_password_written_not_returned(self):
        """The clipboard action writes the password to the X11 CLIPBOARD;
        the control response carries the protocol frame only (no value),
        and the session end clears the clipboard to a space."""
        self.fake_proc = _FakeChromeProc()
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"):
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
        self.assertEqual([proc.stdin.getvalue() for proc in self.xclip_calls],
                         [b"s3cret", b" "])
        # The response is the protocol frame only - no value in it.
        response = self.results[0]
        self.assertIsInstance(response, dict)
        self.assertTrue(response["ok"])
        self.assertEqual(set(response), {"v", "ok"})
        self.assertNotIn("s3cret", json.dumps(self.results))

    def test_clipboard_username_written(self):
        self.fake_proc = _FakeChromeProc()
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"):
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
        self.assertEqual([proc.stdin.getvalue() for proc in self.xclip_calls],
                         [b"alice", b" "])

    def test_clipboard_otp_fresh_per_click(self):
        """Two clipboard otp clicks fetch two fresh TOTP values from the
        vault (never the stale preflight copy) and put the 6-digit codes
        (not the raw TOTP response bodies) on the X11 CLIPBOARD."""
        self.fake_proc = _FakeChromeProc()
        totp_values = iter([
            json.dumps({"success": True, "data": {"object": "string",
                                                  "data": "111111"}}),
            json.dumps({"success": True, "data": {"object": "string",
                                                  "data": "222222"}}),
        ])
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"), \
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
        self.assertEqual([proc.stdin.getvalue() for proc in self.xclip_calls],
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
        with mock.patch.object(runner.shutil, "which",
                               return_value="/fake/xclip"):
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
        self.assertEqual([proc.stdin.getvalue() for proc in self.xclip_calls], [b" "])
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

    def clear_permissions(self):
        pass

    def route(self, *_args):
        pass

    def on(self, event, callback):
        self.handlers.append(event)


class _FakeCdpBrowserType:
    """A stand-in for ``playwright.chromium`` (the real
    ``connect_over_cdp`` lives on the browser type)."""

    def __init__(self, pw):
        self._pw = pw

    def connect_over_cdp(self, endpoint, no_defaults=None):
        pw = self._pw
        if pw.attach_error is not None:
            raise pw.attach_error
        pw.endpoint = endpoint
        pw.no_defaults = no_defaults
        return _FakeCdpBrowser(pw)


class _FakeCdpPlaywright:
    """A stand-in for the session's shared Playwright (the live attach is
    covered by ``test_bc_manual_capture_live.py``). ``stop_error`` makes
    the disconnect raise (3e: the CDP teardown against a dead session
    browser)."""

    def __init__(self, context=None, attach_error=None, stop_error=None):
        self.context = context
        self.attach_error = attach_error
        self.stop_error = stop_error
        self.endpoint = None
        self.no_defaults = None
        self.stopped = False
        self.stop_calls = 0
        self.chromium = _FakeCdpBrowserType(self)


class _FakeCdpBrowser:
    def __init__(self, pw):
        self._pw = pw
        self.contexts = [pw.context]

    def close(self):
        self._pw.stop_calls += 1
        if self._pw.stop_error is not None:
            raise self._pw.stop_error
        self._pw.stopped = True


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
        self.assertEqual(len(new_page.handlers), 1)
        self.assertTrue(new_page.frames[0].evaluated)
        urls = [e["url"] for e in self.capture._events
                if e["type"] == "navigation"]
        self.assertEqual(urls, ["https://start.example/",
                                "https://popup.example/"])

    def test_primary_page_none_without_attached_pages(self):
        self.assertIsNone(self.capture.primary_page())

    def test_primary_page_is_the_newest_open_page(self):
        first = _FakeCdpPage()
        second = _FakeCdpPage("https://second.example/")
        self.capture._attach_page(first)
        self.capture._attach_page(second)
        self.assertIs(self.capture.primary_page(), second)

    def test_primary_page_skips_closed_pages(self):
        first = _FakeCdpPage()
        second = _FakeCdpPage("https://second.example/")
        self.capture._attach_page(first)
        self.capture._attach_page(second)
        second._closed = True  # the front tab closed: fall back to the last
        self.assertIs(self.capture.primary_page(), first)
        first._closed = True
        self.assertIsNone(self.capture.primary_page())

    def test_primary_page_skips_a_page_whose_closed_check_raises(self):
        # A dead CDP session makes is_closed() raise: that page is skipped,
        # not an error (the operator still has other tabs).
        first = _FakeCdpPage()
        broken = _FakeCdpPage("https://broken.example/")

        def _raise_closed():
            raise RuntimeError("connection closed")

        broken.is_closed = _raise_closed
        self.capture._attach_page(first)
        self.capture._attach_page(broken)
        self.assertIs(self.capture.primary_page(), first)

    def test_one_shot_guard(self):
        self.capture._pw = object()
        with self.assertRaises(RuntimeError) as ctx:
            self.capture.start(9222, mock.Mock())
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


class CdpDownloadEventsTests(unittest.TestCase):
    """3e: the independent CDP download listener's message handling (the
    /json/version lookup, the setDownloadBehavior command, the
    downloadWillBegin forward, the ack and foreign-domain skip, and the
    degraded end). A duck-typed WebSocket stand-in plays the session browser
    (the live attach is covered by Validation step 2)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.commands = []
        self.records = []

    def tearDown(self):
        self._tmp.cleanup()

    def _record(self, url, name):
        self.records.append((url, name))

    def _ws(self, messages):
        class _Ws:
            def __init__(self, owner, messages):
                self._owner = owner
                self._queue = list(messages)
                self.closed = False

            def send(self, data):
                self._owner.commands.append(json.loads(data))

            def recv(self):
                if not self._queue:
                    raise runner.WsConnectionClosed(None, None)
                return self._queue.pop(0)

            def close(self):
                self.closed = True

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()
                return False
        return _Ws(self, messages)

    def test_ws_url_reads_websocket_debugger_url(self):
        class _Resp:
            def read(self):
                return json.dumps(
                    {"webSocketDebuggerUrl":
                     "ws://127.0.0.1/x/devtools/browser/abc"}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.object(runner.urllib.request, "urlopen",
                               return_value=_Resp()):
            self.assertEqual(
                runner._CdpDownloadEvents(9, "s", self._record)._ws_url(),
                "ws://127.0.0.1/x/devtools/browser/abc")

    def test_ws_url_none_when_field_missing(self):
        class _Resp:
            def read(self):
                return json.dumps({"Browser": "158.0"}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.object(runner.urllib.request, "urlopen",
                               return_value=_Resp()):
            self.assertIsNone(
                runner._CdpDownloadEvents(9, "s", self._record)._ws_url())

    def test_serve_sends_command_and_forwards_download(self):
        staging = self.tmp / "downloads"
        ack = json.dumps({"id": 1, "result": {}})
        foreign = json.dumps({"method": "Page.navigatedWithinDocument"})
        dl = json.dumps({"method": "Browser.downloadWillBegin",
                         "params": {"url": "https://portal/x.pdf",
                                    "suggestedFilename": "x.pdf"}})
        fake = self._ws([ack, foreign, dl])
        with mock.patch.object(runner, "ws_connect", return_value=fake):
            listener = runner._CdpDownloadEvents(1234, staging, self._record)
            with self.assertRaises(runner.WsConnectionClosed):
                listener._serve("ws://127.0.0.1:1234/devtools/browser/x")
        self.assertEqual(len(self.commands), 1)
        cmd = self.commands[0]
        self.assertEqual(cmd["method"], "Browser.setDownloadBehavior")
        self.assertEqual(cmd["params"]["behavior"], "allow")
        self.assertEqual(cmd["params"]["downloadPath"], str(staging))
        self.assertIs(cmd["params"]["eventsEnabled"], True)
        # Only the downloadWillBegin is forwarded (ack + foreign skipped).
        self.assertEqual(self.records,
                         [("https://portal/x.pdf", "x.pdf")])
        self.assertTrue(fake.closed)

    def test_run_degrades_when_endpoint_unreadable(self):
        with mock.patch.object(runner.urllib.request, "urlopen",
                               side_effect=OSError("no browser")):
            runner._CdpDownloadEvents(9, "s", self._record)._run()
        self.assertEqual(self.records, [])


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
        self.xclip_calls = []
        self.results = []

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _fake_popen(self, args, **kwargs):
        # The xclip clipboard clear (session end) shares the Popen stub:
        # it gets the staying-alive owner fake (recorded in xclip_calls,
        # which the simulated clipboard read-back serves from).
        if Path(args[0]).name == "xclip":
            proc = _FakeXclipProc(args)
            self.xclip_calls.append(proc)
            return proc
        self.popen_args = args
        return self.fake_proc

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
                mock.patch.object(runner, "_x11_clipboard_readback",
                                  side_effect=_fake_readback(
                                      self.xclip_calls)), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]), \
                mock.patch.object(self.manual_type.return_value,
                                  "playwright", fake_pw), \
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
        # The attach uses no_defaults: Playwright must not issue its own
        # download behavior (a temp redirect it deletes on teardown) or route
        # download events (dropped on the attached session).
        self.assertTrue(fake_pw.no_defaults)
        self.assertEqual(context.init_scripts,
                         [runner._CAPTURE_INSTALLER_JS])
        self.assertEqual(context.handlers, ["page"])
        self.assertEqual(page.handlers, ["console"])
        self.assertEqual(page.frames[0].evaluated,
                         [runner._CAPTURE_INSTALLER_JS])
        # The responses: ok, the live status (capture on), the one-shot
        # guard error, the resume frame.
        ok, status, again, resume = self.results
        self.assertEqual(ok, {"v": PROTOCOL_VERSION, "ok": True,
                              "capture": True})
        self.assertEqual(
            {key: status[key] for key in (
                "v", "ok", "downloads", "capture", "trainable",
                "credentials", "graceful_next")},
            {"v": PROTOCOL_VERSION, "ok": True, "downloads": 0,
             "capture": True, "trainable": False, "credentials": False,
             "graceful_next": False})
        self.assertTrue(status["events"])
        self.assertEqual(status["events"][0]["type"], "navigation")
        self.assertIsInstance(status["live_yaml"], str)
        self.assertTrue(status["live_yaml"])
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
        self.assertEqual(status, {"v": PROTOCOL_VERSION, "ok": True,
                                  "downloads": 0, "capture": False,
                                  "trainable": False, "credentials": False,
                                  "events": [], "live_yaml": "",
                                  "graceful_next": False})
        self.assertIsInstance(resume, dict)
        # Nothing was connected, so nothing is closed; the trace is
        # written as uncaptured (an empty phase B record).
        self.assertFalse(fake_pw.stopped)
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
        self.assertEqual(status, {"v": PROTOCOL_VERSION, "ok": True,
                                  "downloads": 1, "capture": False,
                                  "trainable": False, "credentials": False,
                                  "events": [], "live_yaml": "",
                                  "graceful_next": False})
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


class TrainerHookTests(unittest.TestCase):
    """3e: the session-end trainer hook (a capture trace that holds a
    download event trains the recipe proposal into the run's data dir)
    and the edge hardening (the deadline timeout with a trace; the CDP
    teardown against an already-dead session browser)."""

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
        self.xclip_calls = []
        self.captures = []
        self.results = []
        # The real capture class, grabbed before the factory patch below.
        self._real_capture = runner._ManualCapture

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _fake_popen(self, args, **kwargs):
        # The xclip clipboard clear (session end) shares the Popen stub:
        # it gets the staying-alive owner fake (recorded in xclip_calls,
        # which the simulated clipboard read-back serves from).
        if Path(args[0]).name == "xclip":
            proc = _FakeXclipProc(args)
            self.xclip_calls.append(proc)
            return proc
        self.popen_args = args
        return self.fake_proc

    def _make_capture(self, run_id, start_url=None):
        """The patched ``_ManualCapture`` factory: the real capture,
        recorded so the test thread can feed it CDP events."""
        capture = self._real_capture(run_id, start_url)
        self.captures.append(capture)
        return capture

    def _run_task(self, fake_pw):
        """One manual run_task with the environment and the CDP attach
        stubbed (same pattern as the 3d tests), the capture instances
        recorded for event injection."""
        with mock.patch.object(runner, "_vault_preflight",
                               return_value=None), \
                mock.patch.object(runner, "_manual_browser_binary",
                                  return_value="/fake/chrome"), \
                mock.patch.object(runner.subprocess, "Popen",
                                  side_effect=self._fake_popen), \
                mock.patch.object(runner, "_x11_clipboard_readback",
                                  side_effect=_fake_readback(
                                      self.xclip_calls)), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]), \
                mock.patch.object(self.manual_type.return_value,
                                  "playwright", fake_pw), \
                mock.patch.object(runner, "scan_elements",
                                  return_value=[]), \
                mock.patch.object(runner, "_ManualCapture",
                                  side_effect=self._make_capture):
            return runner.run_task(self.task_id)

    @staticmethod
    def _console_msg(payload):
        """One in-page listener delivery over the prefixed console
        channel (the 3d handler's delivery path)."""
        class _Msg:
            pass
        msg = _Msg()
        msg.type = "debug"
        msg.text = runner._CAPTURE_CONSOLE_PREFIX + json.dumps(payload)
        return msg

    @staticmethod
    def _click_payload():
        return {"type": "click", "ts": 1.0,
                "el": {"tag": "button", "role": "button",
                       "name": "Download", "label": None,
                       "text": "Download",
                       "url": "https://portal.example/konto",
                       "rect": None}}

    def _capture_download(self):
        """Feed the attached capture a click and a download event (the
        CDP handlers' entry points), like a user clicking through to a
        download in phase B."""
        capture = self.captures[0]
        capture._on_console(self._console_msg(self._click_payload()))
        capture._on_download(_FakeDownload(
            "https://portal.example/rechnung.pdf", "rechnung.pdf"))

    def _send_actions(self, actions, on_capture_ok=None):
        """Send control actions in order once the run's control socket
        exists (like the 3c tests); after an ok capture_start response,
        ``on_capture_ok`` runs before the next action (the CDP events are
        injected while the hold is still open)."""
        sock_path = pause.control_sock_path(1)
        deadline = time.time() + 30
        while not sock_path.exists():
            if time.time() > deadline:
                self.fail("control socket never appeared")
            time.sleep(0.02)
        client = ControlClient(sock_path)
        for action, args in actions:
            try:
                response = client.request(action, **args)
            except ControlError as e:
                response = e
            self.results.append(response)
            if (action == "capture_start" and on_capture_ok is not None
                    and isinstance(response, dict) and response.get("ok")):
                on_capture_ok()

    # -- session level ---------------------------------------------------

    def test_trace_with_download_writes_proposal(self):
        """A capture trace that holds a download event trains the recipe
        proposal into the run's data dir: validated YAML, the run
        referenced, the download-triggering click wrapped in
        expect_download."""
        self.fake_proc = _FakeChromeProc()
        fake_pw = _FakeCdpPlaywright(
            context=_FakeCdpContext(pages=[_FakeCdpPage()]))
        thread = threading.Thread(
            target=self._send_actions,
            args=([("capture_start", {}), ("resume", {})],
                  self._capture_download))
        thread.start()
        try:
            exit_code = self._run_task(fake_pw)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 0)
        self.assertEqual(self.db.get_run(1)["result"], "success")
        # The trace was written with the injected click + download.
        trace_path = config.RUN_DIR / "1" / runner.MANUAL_TRACE_FILENAME
        payload = json.loads(trace_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["captured"])
        self.assertEqual([e["type"] for e in payload["events"]
                          if e["type"] in ("click", "download")],
                         ["click", "download"])
        # The proposal is in the run's data dir and passes the shared
        # recipe gate.
        proposal_path = (config.RUN_DIR / "1"
                         / runner.MANUAL_PROPOSAL_FILENAME)
        self.assertTrue(proposal_path.exists())
        text = proposal_path.read_text(encoding="utf-8")
        ok, error, _ = validate_recipe(text)
        self.assertTrue(ok, error)
        service = yaml.safe_load(text)["services"][0]
        self.assertEqual(service["serviceName"], "svc")
        self.assertIn("run 1", service["description"])
        # Skeleton (goto the start URL, wait_user login) ... wrapped
        # trigger ... close. The start-navigation event races the
        # injected click + download across threads, so the goto for the
        # start URL may land before or after the trigger: assert the
        # invariants, not the exact step indices.
        def methods(step):
            return [(m.get("method"), m.get("arguments", []))
                    for m in step["methods"]]
        steps = service["steps"]
        self.assertEqual(methods(steps[0])[0][0], "goto")
        self.assertEqual(methods(steps[1])[0][0], "wait_user")
        wrapped = [s for s in steps if any(
            m.get("method") == "expect_download" for m in s["methods"])]
        self.assertEqual(len(wrapped), 1)
        self.assertEqual(methods(wrapped[0]["steps"][0]),
                         [("get_by_role", [{"role": "button"},
                                           {"name": "Download"},
                                           {"exact": True}]),
                          ("click", [])])
        self.assertEqual(methods(steps[-1]), [("close", [])])

    def test_trace_without_download_writes_no_proposal(self):
        """A capture trace without a download event writes the trace but
        no proposal (nothing to train)."""
        self.fake_proc = _FakeChromeProc()
        fake_pw = _FakeCdpPlaywright(
            context=_FakeCdpContext(pages=[_FakeCdpPage()]))
        thread = threading.Thread(
            target=self._send_actions,
            args=([("capture_start", {}), ("resume", {})], None))
        thread.start()
        try:
            exit_code = self._run_task(fake_pw)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 0)
        trace_path = config.RUN_DIR / "1" / runner.MANUAL_TRACE_FILENAME
        payload = json.loads(trace_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["captured"])
        self.assertFalse(any(e.get("type") == "download"
                             for e in payload["events"]))
        proposal_path = (config.RUN_DIR / "1"
                         / runner.MANUAL_PROPOSAL_FILENAME)
        self.assertFalse(proposal_path.exists())

    def test_timeout_with_trace_writes_trace_and_proposal(self):
        """The deadline timeout with a captured download still writes the
        trace and the proposal; the run ends needs_attention."""
        self.db.set_setting("manual_session_deadline_seconds", "2")
        self.fake_proc = _FakeChromeProc()
        fake_pw = _FakeCdpPlaywright(
            context=_FakeCdpContext(pages=[_FakeCdpPage()]))
        thread = threading.Thread(
            target=self._send_actions,
            args=([("capture_start", {})], self._capture_download))
        thread.start()
        try:
            exit_code = self._run_task(fake_pw)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "needs_attention")
        self.assertEqual(run["pause_reason"], "manual")
        trace_path = config.RUN_DIR / "1" / runner.MANUAL_TRACE_FILENAME
        payload = json.loads(trace_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["captured"])
        self.assertTrue(any(e.get("type") == "download"
                            for e in payload["events"]))
        proposal_path = (config.RUN_DIR / "1"
                         / runner.MANUAL_PROPOSAL_FILENAME)
        self.assertTrue(proposal_path.exists())
        ok, error, _ = validate_recipe(
            proposal_path.read_text(encoding="utf-8"))
        self.assertTrue(ok, error)

    def test_child_death_during_capture_close_degrades(self):
        """The session browser dying mid-capture (the user closes the
        window): the CDP teardown against the dead browser degrades
        cleanly, the run ends browser_closed, and the trace is still
        written."""
        self.fake_proc = _DyingChromeProc()
        fake_pw = _FakeCdpPlaywright(
            context=_FakeCdpContext(pages=[_FakeCdpPage()]),
            stop_error=RuntimeError("browser gone"))

        def close_browser():
            # The window closes mid-capture: the child exits, the CDP
            # endpoint with it.
            self.fake_proc.dead = True

        thread = threading.Thread(
            target=self._send_actions,
            args=([("capture_start", {})], close_browser))
        thread.start()
        try:
            exit_code = self._run_task(fake_pw)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "needs_attention")
        # The teardown reached the CDP close and survived its failure.
        self.assertEqual(fake_pw.stop_calls, 1)
        # The trace was still written (the attach had landed before the
        # death); no download event, so no proposal.
        trace_path = config.RUN_DIR / "1" / runner.MANUAL_TRACE_FILENAME
        payload = json.loads(trace_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["captured"])
        proposal_path = (config.RUN_DIR / "1"
                         / runner.MANUAL_PROPOSAL_FILENAME)
        self.assertFalse(proposal_path.exists())
        # The already-dead child was not terminated again.
        self.assertFalse(self.fake_proc.terminated)

    # -- the hook itself ---------------------------------------------------

    def _write_trace(self, run_id, payload):
        path = config.RUN_DIR / str(run_id) / runner.MANUAL_TRACE_FILENAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    @staticmethod
    def _events_with_download():
        return [{"type": "navigation",
                 "url": "https://portal.example/login", "title": None,
                 "ts": 1.0, "elements": []},
                {"type": "click", "ts": 2.0,
                 "el": {"tag": "button", "role": "button",
                        "name": "Download", "label": None,
                        "text": "Download",
                        "url": "https://portal.example/konto",
                        "rect": None}},
                {"type": "download", "url": "https://portal.example/d.pdf",
                 "suggested_filename": "d.pdf", "ts": 3.0}]

    @staticmethod
    def _payload(run_id, events):
        return {"run_id": run_id, "captured": True, "started_at": None,
                "ended_at": None, "events": events}

    def test_hook_trains_and_writes_proposal(self):
        """The hook's happy path: a trace with a download event trains
        the validated proposal into the run's data dir."""
        events = self._events_with_download()
        self._write_trace(9, self._payload(9, events))
        runner._manual_train_proposal(
            9, "svc", "https://portal.example/login")
        path = config.RUN_DIR / "9" / runner.MANUAL_PROPOSAL_FILENAME
        self.assertTrue(path.exists())
        ok, error, _ = validate_recipe(path.read_text(encoding="utf-8"))
        self.assertTrue(ok, error)

    def test_hook_without_trace_file_is_a_noop(self):
        runner._manual_train_proposal(9, "svc")  # must not raise
        self.assertFalse(
            (config.RUN_DIR / "9" / runner.MANUAL_PROPOSAL_FILENAME)
            .exists())

    def test_hook_with_trace_without_download_is_a_noop(self):
        events = self._events_with_download()[:-1]  # the click, no download
        self._write_trace(9, self._payload(9, events))
        runner._manual_train_proposal(9, "svc")
        self.assertFalse(
            (config.RUN_DIR / "9" / runner.MANUAL_PROPOSAL_FILENAME)
            .exists())

    def test_hook_with_unparsable_trace_is_a_noop(self):
        path = self._write_trace(9, self._payload(9, []))
        path.write_text("{not json", encoding="utf-8")
        runner._manual_train_proposal(9, "svc")  # must not raise
        self.assertFalse(
            (config.RUN_DIR / "9" / runner.MANUAL_PROPOSAL_FILENAME)
            .exists())

    def test_hook_invalid_result_reported_trace_kept(self):
        """A training failure is reported with the trainer's error; no
        proposal is written and the raw trace stays in the runfiles."""
        events = self._events_with_download()
        path = self._write_trace(9, self._payload(9, events))
        with mock.patch.object(runner, "train_recipe",
                               return_value=(
                                   False, "synthetic failure", None)):
            with self.assertLogs(
                    "billcollector.runner", level="WARNING") as logs:
                runner._manual_train_proposal(9, "svc")
        self.assertTrue(any("synthetic failure" in line
                            for line in logs.output))
        self.assertFalse(
            (config.RUN_DIR / "9" / runner.MANUAL_PROPOSAL_FILENAME)
            .exists())
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["events"], events)


class CaptureFreezeAndReviewFlowTests(unittest.TestCase):
    """Task 10: _ManualCapture freeze/flush/trainable/sanitization and the
    manual -> proposal_review hold flow."""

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
        self.fake_proc = None
        self.xclip_calls = []

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        self.db.close()
        self._tmp.cleanup()

    def _fake_popen(self, args, **kwargs):
        if Path(args[0]).name == "xclip":
            proc = _FakeXclipProc(args)
            self.xclip_calls.append(proc)
            return proc
        return self.fake_proc

    @staticmethod
    def _console_msg(payload):
        msg = mock.Mock()
        msg.type = "debug"
        msg.text = runner._CAPTURE_CONSOLE_PREFIX + json.dumps(payload)
        return msg

    def test_on_console_sanitizes_href_and_url(self):
        cap = runner._ManualCapture(run_id=5, start_url="https://portal.example/")
        msg = self._console_msg({
            "type": "click",
            "el": {
                "tag": "a", "role": "link", "name": "PDF", "text": "PDF",
                "id": "dl-1",
                "href": "/bills/2026.pdf?token=secret#frag",
                "url": "https://portal.example/list?sid=xyz#top",
                "rect": None,
            },
        })
        cap._on_console(msg)
        self.assertEqual(len(cap._events), 1)
        el = cap._events[0]["el"]
        self.assertEqual(el["href"], "/bills/2026.pdf")
        self.assertEqual(el["url"], "https://portal.example/list")

    def test_freeze_stops_console_download_and_pump_appends_and_flush_is_idempotent(self):
        cap = runner._ManualCapture(run_id=6, start_url="https://portal.example/")
        cap._pw = object()
        self.assertFalse(cap.trainable)
        cap._record_download("https://portal.example/a.pdf?t=1", "a.pdf")
        self.assertTrue(cap.trainable)
        self.assertEqual(len(cap._events), 1)

        cap.freeze()
        cap._on_console(self._console_msg({
            "type": "click",
            "el": {"tag": "button", "role": "button", "name": "X",
                   "text": "X", "url": "https://portal.example/"},
        }))
        cap._record_download("https://portal.example/b.pdf", "b.pdf")
        cap._pages.append(_FakeCdpPage(url="https://portal.example/next"))
        cap.pump()
        self.assertEqual(len(cap._events), 1)

        cap.flush_trace()
        trace_path = config.RUN_DIR / "6" / "capture_trace.json"
        first = trace_path.read_text(encoding="utf-8")
        cap.flush_trace()
        second = trace_path.read_text(encoding="utf-8")
        self.assertEqual(first, second)

    def _run_review_scenario(self, review_action, *, review_deadline="30",
                             close_browser_on_review=False):
        self.db.set_setting("pause_deadline_seconds", review_deadline)
        self.fake_proc = _FakeChromeProc()
        page = _FakeCdpPage(url="https://portal.example/bills")
        context = _FakeCdpContext(pages=[page])
        fake_pw = _FakeCdpPlaywright(context=context)
        trace_scan = [
            {"role": "link", "name": "PDF", "id": "dl-btn",
             "rect": {"x": 10, "y": 20, "w": 40, "h": 15},
             "locator": {"locatorType": "get_by_role",
                         "arguments": {"role": "link", "name": "PDF"}},
             "actionTypes": ["click"]},
        ]
        captured_ctx = {}
        notify_calls = []

        def fake_notify(db, run, task):
            notify_calls.append((run["id"], run["pause_reason"]))

        click_msg = self._console_msg({
            "type": "click",
            "ts": 2.0,
            "el": {"tag": "a", "role": "link", "name": "PDF",
                   "text": "Rechnung Juli", "id": "dl-btn",
                   "href": "/bills/july.pdf?tok=1",
                   "url": "https://portal.example/bills"},
        })

        orig_start = runner._ManualCapture.start

        def start_with_events(cap_self, port, playwright):
            orig_start(cap_self, port, playwright)
            cap_self.pump()
            cap_self._on_console(click_msg)
            cap_self._record_download("https://portal.example/july.pdf", "july.pdf")

        def driver():
            sock_path = pause.control_sock_path(1)
            deadline = time.time() + 30
            while not sock_path.exists():
                if time.time() > deadline:
                    return
                time.sleep(0.02)
            client = ControlClient(sock_path)
            client.request("capture_start")
            captured_ctx["before_review_status"] = client.request("status")
            client.request("review_proposal")

            deadline2 = time.time() + 30
            while time.time() < deadline2:
                r = self.db.get_run(1)
                if r and r["pause_reason"] == "proposal_review" and sock_path.exists():
                    captured_ctx["review_run"] = dict(r)
                    break
                time.sleep(0.02)
            if close_browser_on_review:
                self.fake_proc.poll = lambda: 0
                return
            if review_action is not None:
                client.request(review_action)

        thread = threading.Thread(target=driver)
        thread.start()
        try:
            with mock.patch.object(runner, "_vault_preflight", return_value=None), \
                    mock.patch.object(runner, "_manual_browser_binary", return_value="/fake/chrome"), \
                    mock.patch.object(runner.subprocess, "Popen", side_effect=self._fake_popen), \
                    mock.patch.object(runner, "_x11_clipboard_readback",
                                      side_effect=_fake_readback(self.xclip_calls)), \
                    mock.patch.object(display, "start_display_stack", return_value=[]), \
                    mock.patch.object(self.manual_type.return_value, "playwright", fake_pw), \
                    mock.patch.object(runner, "scan_elements", return_value=trace_scan), \
                    mock.patch.object(runner.notify, "notify_manual_ready", side_effect=fake_notify), \
                    mock.patch.object(runner._ManualCapture, "start", start_with_events):
                exit_code = runner.run_task(self.task_id)
        finally:
            thread.join(timeout=40)
            self.assertFalse(thread.is_alive())
        return exit_code, captured_ctx, notify_calls

    def test_review_hold_resume_persists_candidates_elements_and_completes(self):
        exit_code, info, notify_calls = self._run_review_scenario("resume")
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")
        self.assertTrue(info["before_review_status"]["trainable"])
        self.assertEqual(len(notify_calls), 1)
        review_run = info["review_run"]
        self.assertEqual(review_run["pause_reason"], "proposal_review")
        ctx = json.loads(review_run["pause_context"])
        self.assertTrue(ctx["candidates"])
        self.assertEqual(ctx["candidates"][0]["source"], "trainer")
        self.assertIn("methods", ctx["candidates"][0])
        self.assertEqual(len(ctx["elements"]), 1)
        self.assertEqual(ctx["elements"][0]["n"], 1)
        self.assertTrue((config.RUN_DIR / "1" / runner.MANUAL_PROPOSAL_FILENAME).exists())

    def test_review_hold_timeout_maps_to_completed(self):
        exit_code, _info, _notify = self._run_review_scenario(
            None, review_deadline="1")
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")

    def test_review_hold_cancel_maps_to_cancelled(self):
        exit_code, _info, _notify = self._run_review_scenario("cancel")
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "cancelled")

    def test_review_hold_browser_closed_maps_to_needs_attention(self):
        exit_code, _info, _notify = self._run_review_scenario(
            None, close_browser_on_review=True)
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "needs_attention")


if __name__ == "__main__":
    unittest.main()
