# -*- coding: utf-8 -*-
"""Unit tests for the runner's retry/graceful decision logic, the C5.4/C5.5
pause wiring, the C5.6 terminal results, and the C6.3 per-run display
lifecycle wiring (no vault, no browser, no network; the display stack is
stubbed, the allocation/release lockfile registry is real)."""

import copy
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError  # noqa: E402

from billcollector import config, display, pause, recipes, runner  # noqa: E402
from billcollector.control import ControlClient  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.runner import (  # noqa: E402
    MAX_STEP_ATTEMPTS,
    PauseOutcomeAbort,
    StepAbortError,
    _execute_step_with_pause,
    _handle_download_with_pause,
    derive_outcome,
    run_result,
    step_attempts,
    transform_step_to_json,
)

pytestmark = pytest.mark.usefixtures('local_portal_policy')


class StaleSingletonTests(unittest.TestCase):
    """Pre-launch cleanup of stale Chromium profile singletons - the
    post-redeploy "in use by another computer" launch blocker."""

    def _profile_with_singletons(self, base, names):
        profile = base / "buhl"
        profile.mkdir(parents=True)
        for name in names:
            # A real SingletonLock/Cookie/Socket is a broken symlink (to a
            # hostname-pid or a /tmp socket that no longer exists).
            target = "stalehost-42" if name == "SingletonLock" else "1234567890"
            (profile / name).symlink_to(target)
        return profile

    def test_removes_stale_singletons(self):
        with tempfile.TemporaryDirectory() as td:
            profile = self._profile_with_singletons(
                Path(td), ("SingletonLock", "SingletonCookie", "SingletonSocket"))
            runner._clear_stale_singleton(profile)
            for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
                self.assertFalse((profile / name).exists())
                self.assertFalse((profile / name).is_symlink())

    def test_no_op_when_absent(self):
        with tempfile.TemporaryDirectory() as td:
            profile = Path(td) / "empty"
            profile.mkdir()
            runner._clear_stale_singleton(profile)  # must not raise
            self.assertEqual(list(profile.iterdir()), [])


class RetryDecisionTests(unittest.TestCase):
    def test_graceful_steps_are_single_attempt(self):
        self.assertEqual(step_attempts(True), 1)

    def test_non_graceful_steps_retry_up_to_three_times(self):
        self.assertEqual(MAX_STEP_ATTEMPTS, 3)
        self.assertEqual(step_attempts(False), MAX_STEP_ATTEMPTS)


class RunResultTests(unittest.TestCase):
    """C4: the five collection outcomes and their result mapping (pure)."""

    def test_aborted_run_with_rows_is_partial(self):
        self.assertEqual(derive_outcome(False, [{"duplicate_of_id": None}], False),
                         "partial")

    def test_aborted_run_without_rows_is_failed(self):
        self.assertEqual(derive_outcome(False, [], True), "failed")

    def test_completed_run_with_a_new_row_is_new_documents(self):
        rows = [{"duplicate_of_id": None}, {"duplicate_of_id": 7}]
        self.assertEqual(derive_outcome(True, rows, False), "new_documents")

    def test_completed_run_with_only_duplicate_rows_is_duplicates_only(self):
        rows = [{"duplicate_of_id": 3}, {"duplicate_of_id": 4}]
        self.assertEqual(derive_outcome(True, rows, False), "duplicates_only")

    def test_completed_run_with_empty_proof_is_proved_empty(self):
        self.assertEqual(derive_outcome(True, [], True), "proved_empty")

    def test_completed_run_without_rows_or_proof_is_failed(self):
        self.assertEqual(derive_outcome(True, [], False), "failed")

    def test_new_documents_maps_to_success(self):
        self.assertEqual(run_result(True, [{"duplicate_of_id": None}], False),
                         "success")

    def test_duplicates_only_maps_to_success(self):
        self.assertEqual(run_result(True, [{"duplicate_of_id": 3}], False),
                         "success")

    def test_proved_empty_maps_to_success(self):
        self.assertEqual(run_result(True, [], True), "success")

    def test_completed_run_without_rows_or_proof_is_failure(self):
        self.assertEqual(run_result(True, [], False), "failure")

    def test_aborted_run_with_rows_is_failure(self):
        self.assertEqual(run_result(False, [{"duplicate_of_id": None}], False),
                         "failure")

    def test_aborted_run_without_rows_is_failure(self):
        self.assertEqual(run_result(False, [], True), "failure")

    def test_pause_outcome_cancel_is_cancelled(self):
        self.assertEqual(run_result(False, [{"duplicate_of_id": None}], True,
                                    "cancel"), "cancelled")

    def test_pause_outcome_timeout_is_needs_attention(self):
        self.assertEqual(run_result(True, [], True, "timeout"),
                         "needs_attention")


class DownloadFailureRetentionTests(unittest.TestCase):
    class _Page:
        def __init__(self, error):
            self.error = error

        def expect_download(self):
            raise self.error

    @staticmethod
    def _ctx(error):
        return mock.Mock(
            page=DownloadFailureRetentionTests._Page(error),
            files_downloaded=[],
        )

    def test_download_failure_keeps_category_and_exception_type_only(self):
        secret = "synthetic-download-secret"
        step = {"step": 8, "graceful": False, "steps": []}
        with self.assertLogs("billcollector.runner", level="WARNING") as captured:
            with self.assertRaises(StepAbortError) as caught:
                runner._handle_download(self._ctx(RuntimeError(secret)), step)

        evidence = str(caught.exception) + "\n" + "\n".join(captured.output)
        self.assertIn("failure: download (download)", evidence)
        self.assertIn("RuntimeError", evidence)
        self.assertNotIn(secret, evidence)

    def test_download_timeout_uses_timeout_category(self):
        secret = "synthetic-download-secret"
        step = {"step": 8, "graceful": False, "steps": []}
        with self.assertLogs("billcollector.runner", level="WARNING") as captured:
            with self.assertRaises(StepAbortError) as caught:
                runner._handle_download(
                    self._ctx(PlaywrightTimeoutError(secret)),
                    step,
                )

        evidence = str(caught.exception) + "\n" + "\n".join(captured.output)
        self.assertIn("failure: download (timeout)", evidence)
        self.assertIn("TimeoutError", evidence)
        self.assertNotIn(secret, evidence)


class _FakePageState:
    locator_action = '{"description":"d","locators":[],"actions":[]}'
    error_status = {"error": [{"method": "click", "category": "other"}]}


class _FakeCtx:
    """Bare context: pause_loop is patched, so nothing else is touched.
    The default task points at a recipe file that does not exist, so the
    resume's recipe reload fails closed (the in-memory step is re-executed)."""
    task = {"recipe_file": None, "service": "svc"}


# Recipe file contents for the resume-reload tests: step 7 is the failing
# step; RECIPE_AFTER is the repair the operator saved while paused.
RECIPE_BEFORE = """\
services:
- serviceName: "svc"
  steps:
  - step: 1
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/x/"
  - step: 7
    methods:
    - method: "get_by_role"
      arguments:
      - role: "link"
      - name: "Button"
    - method: "click"
"""

RECIPE_AFTER = """\
services:
- serviceName: "svc"
  steps:
  - step: 1
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/x/"
  - step: 7
    methods:
    - method: "locator"
      arguments:
      - selector: "#postfach"
    - method: "click"
"""


class StepPauseWiringTests(unittest.TestCase):
    """C5.4: the step loop pauses on an exhausted StepAbortError; a resume
    re-executes the step, cancel/timeout abort with their terminal outcome."""

    step = {"step": 7, "description": "Click the button",
            "methods": [{"method": "click", "arguments": [{"name": "Button"}]}]}

    def _failing_execute_step(self):
        calls = []

        def fake_execute_step(ctx, step):
            calls.append(step)
            if len(calls) == 1:
                raise StepAbortError("Step 7 failed: boom", page_state=_FakePageState())
            return "state"
        return fake_execute_step, calls

    def test_resume_reruns_the_step_with_fresh_budget(self):
        fake_execute_step, calls = self._failing_execute_step()
        with mock.patch.object(runner, "_execute_step", fake_execute_step), \
                mock.patch.object(runner, "pause_loop", return_value="resume") as pause:
            state = _execute_step_with_pause(_FakeCtx(), self.step, "svc")
        self.assertEqual(state, "state")
        self.assertEqual(len(calls), 2)
        args = pause.call_args[0]
        self.assertEqual(args[1], "step_failed")
        self.assertEqual(args[3], _FakePageState.locator_action)
        self.assertEqual(args[4], _FakePageState.error_status)
        self.assertIn("Step 7", args[2])
        self.assertEqual(args[5], 7)  # the failing step's recipe number

    def test_cancel_aborts_with_terminal_outcome(self):
        fake_execute_step, _ = self._failing_execute_step()
        with mock.patch.object(runner, "_execute_step", fake_execute_step), \
                mock.patch.object(runner, "pause_loop", return_value="cancel"):
            with self.assertRaises(PauseOutcomeAbort) as caught:
                _execute_step_with_pause(_FakeCtx(), self.step, "svc")
        self.assertEqual(caught.exception.outcome, "cancel")

    def test_timeout_aborts_with_terminal_outcome(self):
        fake_execute_step, _ = self._failing_execute_step()
        with mock.patch.object(runner, "_execute_step", fake_execute_step), \
                mock.patch.object(runner, "pause_loop", return_value="timeout"):
            with self.assertRaises(PauseOutcomeAbort) as caught:
                _execute_step_with_pause(_FakeCtx(), self.step, "svc")
        self.assertEqual(caught.exception.outcome, "timeout")

    def test_download_failure_pauses_with_download_failed_reason(self):
        step = {"step": 14, "description": "Download the invoice",
                "methods": [{"method": "expect_download", "arguments": []}],
                "steps": []}
        with mock.patch.object(runner, "_handle_download",
                               side_effect=[StepAbortError("no download"), None]), \
                mock.patch.object(runner, "pause_loop", return_value="resume") as pause:
            _handle_download_with_pause(_FakeCtx(), step, "svc")
        args = pause.call_args[0]
        self.assertEqual(args[1], "download_failed")
        self.assertEqual(args[3], transform_step_to_json(step))
        self.assertEqual(
            args[4],
            {"error": [{"method": "expect_download", "category": "download"}]},
        )
        self.assertNotIn("no download", json.dumps(args[4]))
        self.assertIn("Step 14", args[2])
        self.assertEqual(args[5], 14)  # the failing step's recipe number

    def test_download_failure_cancel_aborts(self):
        step = {"step": 14, "description": "Download the invoice",
                "methods": [{"method": "expect_download", "arguments": []}],
                "steps": []}
        with mock.patch.object(runner, "_handle_download", side_effect=StepAbortError("no download")), \
                mock.patch.object(runner, "pause_loop", return_value="cancel"):
            with self.assertRaises(PauseOutcomeAbort) as caught:
                _handle_download_with_pause(_FakeCtx(), step, "svc")
        self.assertEqual(caught.exception.outcome, "cancel")

    def test_nested_step_failure_keeps_its_safe_structural_error(self):
        step = {"step": 14, "description": "Download the invoice",
                "methods": [{"method": "expect_download", "arguments": []}],
                "steps": []}
        failure = StepAbortError(
            "raw synthetic error",
            page_state=_FakePageState(),
        )
        with mock.patch.object(runner, "_handle_download",
                               side_effect=[failure, None]), \
                mock.patch.object(runner, "pause_loop", return_value="resume") as pause:
            _handle_download_with_pause(_FakeCtx(), step, "svc")
        self.assertEqual(pause.call_args[0][4], _FakePageState.error_status)
        self.assertNotIn("raw synthetic error", json.dumps(pause.call_args[0][4]))

    def _reload_ctx(self, recipe_file):
        ctx = _FakeCtx()
        ctx.task = {"recipe_file": str(recipe_file), "service": "svc"}
        return ctx

    def test_resume_reruns_the_repaired_step(self):
        """A repair saved while the run is paused is picked up by the
        resume: the recipe file is re-read and the fresh step dict is
        re-executed."""
        with tempfile.TemporaryDirectory() as td:
            recipe_file = Path(td) / "recipe-pw__svc.yaml"
            recipe_file.write_text(RECIPE_BEFORE, encoding="utf-8")
            ctx = self._reload_ctx(recipe_file)
            fake_execute_step, calls = self._failing_execute_step()

            def pause_side_effect(*args, **kwargs):
                recipe_file.write_text(RECIPE_AFTER, encoding="utf-8")
                return "resume"

            with mock.patch.object(runner, "_execute_step", fake_execute_step), \
                    mock.patch.object(runner, "pause_loop", side_effect=pause_side_effect):
                state = _execute_step_with_pause(ctx, self.step, "svc")
        self.assertEqual(state, "state")
        self.assertEqual(len(calls), 2)
        self.assertIsNot(calls[1], self.step)
        self.assertEqual(calls[1]["methods"][0],
                         {"method": "locator", "arguments": [{"selector": "#postfach"}]})

    def test_resume_falls_back_to_the_in_memory_step_when_the_reload_fails(self):
        """A recipe file that no longer validates between pause and resume
        must not abort or re-pause the run: the in-memory step is
        re-executed (today's behavior)."""
        with tempfile.TemporaryDirectory() as td:
            recipe_file = Path(td) / "recipe-pw__svc.yaml"
            recipe_file.write_text(RECIPE_BEFORE, encoding="utf-8")
            ctx = self._reload_ctx(recipe_file)
            fake_execute_step, calls = self._failing_execute_step()

            def pause_side_effect(*args, **kwargs):
                recipe_file.write_text("services: [unclosed", encoding="utf-8")
                return "resume"

            with mock.patch.object(runner, "_execute_step", fake_execute_step), \
                    mock.patch.object(runner, "pause_loop", side_effect=pause_side_effect):
                state = _execute_step_with_pause(ctx, self.step, "svc")
        self.assertEqual(state, "state")
        self.assertEqual(len(calls), 2)
        self.assertIs(calls[1], self.step)


class ReloadStepTests(unittest.TestCase):
    """The resume's recipe re-read: _reload_step re-parses the recipe file
    (full validation gate) and returns the step by service + step number;
    any failure returns None (the caller falls back to the in-memory
    step)."""

    def _ctx(self, recipe_file):
        ctx = _FakeCtx()
        ctx.task = {"recipe_file": str(recipe_file), "service": "svc"}
        return ctx

    def test_reload_returns_the_freshly_parsed_step(self):
        with tempfile.TemporaryDirectory() as td:
            recipe_file = Path(td) / "recipe-pw__svc.yaml"
            recipe_file.write_text(RECIPE_AFTER, encoding="utf-8")
            step = runner._reload_step(self._ctx(recipe_file), "svc", 7)
        self.assertEqual(step["step"], 7)
        self.assertEqual(step["methods"][0],
                         {"method": "locator", "arguments": [{"selector": "#postfach"}]})

    def test_reload_missing_file_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(
                runner._reload_step(self._ctx(Path(td) / "missing.yaml"), "svc", 7))

    def test_reload_invalid_file_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            recipe_file = Path(td) / "recipe-pw__svc.yaml"
            recipe_file.write_text("services: [unclosed", encoding="utf-8")
            self.assertIsNone(runner._reload_step(self._ctx(recipe_file), "svc", 7))

    def test_reload_missing_service_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            recipe_file = Path(td) / "recipe-pw__svc.yaml"
            recipe_file.write_text(RECIPE_AFTER.replace('"svc"', '"other"'),
                                   encoding="utf-8")
            self.assertIsNone(runner._reload_step(self._ctx(recipe_file), "svc", 7))

    def test_reload_missing_step_number_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            recipe_file = Path(td) / "recipe-pw__svc.yaml"
            recipe_file.write_text(RECIPE_BEFORE, encoding="utf-8")
            self.assertIsNone(runner._reload_step(self._ctx(recipe_file), "svc", 99))


class _FakePage:
    """A page without recipe methods: every dispatched step fails instantly
    (AttributeError -> StepAbortError), so the pause is reached without
    waiting out Playwright's per-attempt timeouts. The element scan and the
    pause-context page reads answer the same way as test_bc_pause.FakePage."""

    url = "http://127.0.0.1:8787/fake/"

    def title(self):
        return "Fake page"

    def inner_text(self, selector):
        return "fake body"

    def goto(self, url, **kwargs):
        # The C6.3 lifecycle recipe uses a goto step that succeeds on the
        # fake page (the C5.6 outcome recipe's click must keep failing).
        return self

    def evaluate(self, script):
        if "MutationObserver" in script:
            return True
        return []

    def screenshot(self, path=None):
        if path is not None:
            Path(path).write_bytes(b"FAKEPNG")
        return b"FAKEPNG"

    def close(self):
        pass


def _stub_vnc_auth(testcase):
    old_dir = config.VNC_AUTH_DIR
    config.VNC_AUTH_DIR = testcase.tmp / "vnc-auth"
    config.VNC_AUTH_DIR.mkdir(parents=True, exist_ok=True)
    config.VNC_AUTH_DIR.chmod(0o700)
    testcase.addCleanup(setattr, config, "VNC_AUTH_DIR", old_dir)
    patcher = mock.patch.object(display, "write_rfb_auth")
    patcher.start()
    testcase.addCleanup(patcher.stop)


class _FakeContext:
    def __init__(self):
        self._page = _FakePage()

    def new_page(self):
        return self._page

    def clear_permissions(self):
        pass

    def route(self, *_args):
        pass

    def close(self):
        pass


class _EmptyListingLocator:
    """A locator whose key listing is empty (the C4 allow_empty proof)."""

    def evaluate_all(self, _script, _attribute):
        return []


class _EmptyListingPage(_FakePage):
    def locator(self, selector):
        if selector != ".rows":
            raise AssertionError(selector)
        return _EmptyListingLocator()


class _EmptyListingContext(_FakeContext):
    def __init__(self):
        self._page = _EmptyListingPage()


class _FakePlaywrightManager:
    """Stand-in for ``sync_playwright()``: the real ``_launch_browser`` runs
    (profile setup included), only the browser factory is faked."""

    def __enter__(self):
        chromium = mock.Mock()
        chromium.launch_persistent_context.return_value = _FakeContext()
        self.playwright = mock.Mock(chromium=chromium)
        return self.playwright

    def __exit__(self, *exc):
        return False


class RunTaskOutcomeTests(unittest.TestCase):
    """C5.6: terminal results of a paused run at the Run-row level.

    A real ``run_task`` with only the vault preflight, the recipe check and
    the browser factory stubbed: the step loop, the 3x retry, the pause loop
    (real ControlServer, real deadline math) and the terminal result mapping
    all run for real. One step that clicks an element the fake page does not
    have exhausts its attempts instantly and pauses the run."""

    RECIPE = {
        "services": [{
            "serviceName": "svc",
            "steps": [
                {"step": 1, "description": "Click",
                 "methods": [{"method": "click",
                              "arguments": [{"name": "Missing"}]}]},
            ],
        }]
    }

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        self._old_display_env = os.environ.get("DISPLAY")
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        config.DISPLAY_DIR.mkdir(parents=True)
        self.db = Database(self.tmp / "bc.db")
        self.task_id = self.db.create_task("svc", "u1")
        # No ntfy network access from the unit tests.
        self.db.set_setting("ntfy_topic", "")
        _stub_vnc_auth(self)

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        if self._old_display_env is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = self._old_display_env
        self.db.close()
        self._tmp.cleanup()

    def _run_task(self, deadline_seconds=None):
        if deadline_seconds is not None:
            self.db.set_setting("pause_deadline_seconds", str(deadline_seconds))
        with mock.patch.object(runner, "load_recipe", return_value=(True, None, None, self.RECIPE)), \
                mock.patch.object(runner, "_vault_preflight",
                                  return_value={"user": "u1",
                                                "password": "p",
                                                "otp": "o"}), \
                mock.patch.object(runner, "sync_playwright",
                                  return_value=_FakePlaywrightManager()), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]):
            return runner.run_task(self.task_id)

    def test_cancelled_run_ends_cancelled(self):
        # Bound the worst case: if the cancel thread ever fails to reach the
        # socket, the run times out after 20 s instead of the 30 min hold.
        self.db.set_setting("pause_deadline_seconds", "20")

        def cancel_when_paused():
            sock_path = pause.control_sock_path(1)
            deadline = time.time() + 25
            while not sock_path.exists():
                if time.time() > deadline:
                    return
                time.sleep(0.02)
            ControlClient(sock_path).request("cancel")

        thread = threading.Thread(target=cancel_when_paused)
        thread.start()
        try:
            exit_code = self._run_task()
        finally:
            thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "cancelled")
        self.assertEqual(run["pause_reason"], "step_failed")
        self.assertIsNotNone(run["ended_at"])
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")
        self.assertFalse(pause.control_sock_path(1).exists())

    def test_timed_out_run_ends_needs_attention_and_keeps_the_profile(self):
        profile_dir = config.profile_dir_for("svc", "u1")
        profile_dir.mkdir(parents=True, exist_ok=True)
        marker = profile_dir / "marker.txt"
        marker.write_text("persist me", encoding="utf-8")
        history = profile_dir / "Default" / "History"
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_text("stale", encoding="utf-8")

        exit_code = self._run_task(deadline_seconds=1)

        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "needs_attention")
        self.assertEqual(run["pause_reason"], "step_failed")
        self.assertIsNotNone(run["ended_at"])
        # The deadline came from the pause_deadline_seconds setting (1 s),
        # not the 30 min default.
        delta = (pause.parse_ts(run["pause_deadline_at"])
                 - pause.parse_ts(run["started_at"])).total_seconds()
        self.assertGreaterEqual(delta, 0.5)
        self.assertLessEqual(delta, 10)
        context = json.loads(run["pause_context"])
        self.assertEqual(context["reason"], "step_failed")
        self.assertEqual(context["deadline_at"], run["pause_deadline_at"])
        # C5.6 / decision 9: the profile is preserved on timeout - only the
        # stale history is wiped before launch, cookies/contents survive.
        self.assertTrue(marker.exists())
        self.assertTrue((profile_dir / "Default" / "Preferences").exists())
        self.assertFalse(history.exists())
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")

    def test_aborted_run_with_a_committed_row_finalizes_partial(self):
        # A download row committed on the run's run_id (inserted directly;
        # the launch failure aborts the run before the step loop) makes the
        # collection outcome partial and the result failure (C4, issue #24).
        self.db.insert_download(run_id=1, task_id=self.task_id,
                                url="http://127.0.0.1:8787/doc.pdf",
                                filename="doc.pdf", size=100,
                                sha256="0" * 64,
                                saved_path=str(self.tmp / "downloads" / "doc.pdf"))
        with mock.patch.object(runner, "load_recipe",
                               return_value=(True, None, None, self.RECIPE)), \
                mock.patch.object(runner, "_vault_preflight",
                                  return_value={"user": "u1",
                                                "password": "p",
                                                "otp": "o"}), \
                mock.patch.object(runner, "sync_playwright",
                                  return_value=_FakePlaywrightManager()), \
                mock.patch.object(runner, "_launch_browser",
                                  side_effect=RuntimeError("launch failed")), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]):
            exit_code = runner.run_task(self.task_id)
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "failure")
        self.assertEqual(run["collection_outcome"], "partial")
        self.assertIsNotNone(run["date_from"])
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")


class RunInterruptedTests(unittest.TestCase):
    """C7.5: a shutdown signal (SIGTERM from the daemon, Ctrl+C standalone)
    interrupts a running task gracefully: the process' signal handler raises
    RunInterrupted in the main thread, the teardown reaps the display stack
    and releases the claim, and the run ends ``result=interrupted`` (distinct
    from a step failure and from a pause outcome).

    A real ``run_task`` with only the vault preflight, the recipe check and
    the browser factory stubbed: the step loop, the 3x retry and the pause
    loop (real ControlServer) all run for real. A signal thread sends SIGTERM
    to the test process once the Run row is committed; the signal lands
    wherever the main thread is and must take the whole teardown with it."""

    RECIPE = {
        "services": [{
            "serviceName": "svc",
            "steps": [
                {"step": 1, "description": "Click",
                 "methods": [{"method": "click",
                              "arguments": [{"name": "Missing"}]}]},
            ],
        }]
    }

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        self._old_display_env = os.environ.get("DISPLAY")
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        config.DISPLAY_DIR.mkdir(parents=True)
        self.db = Database(self.tmp / "bc.db")
        self.task_id = self.db.create_task("svc", "u1")
        # No ntfy network access from the unit tests.
        self.db.set_setting("ntfy_topic", "")
        _stub_vnc_auth(self)
        # run_task installs its own SIGTERM/SIGINT handlers (C7.5); restore
        # the test process' handlers after each test.
        self._old_term = signal.getsignal(signal.SIGTERM)
        self._old_int = signal.getsignal(signal.SIGINT)

    def tearDown(self):
        signal.signal(signal.SIGTERM, self._old_term)
        signal.signal(signal.SIGINT, self._old_int)
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        if self._old_display_env is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = self._old_display_env
        self.db.close()
        self._tmp.cleanup()

    def _run_task(self):
        with mock.patch.object(runner, "load_recipe", return_value=(True, None, None, self.RECIPE)), \
                mock.patch.object(runner, "_vault_preflight",
                                  return_value={"user": "u1",
                                                "password": "p",
                                                "otp": "o"}), \
                mock.patch.object(runner, "sync_playwright",
                                  return_value=_FakePlaywrightManager()), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]):
            return runner.run_task(self.task_id)

    def _term_when_row_exists(self):
        """Send SIGTERM to the test process once the Run row is committed.

        Python delivers the signal to the main thread (where run_task is
        running), wherever it is - step loop, pause loop or teardown."""
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.db.list_runs(self.task_id):
                os.kill(os.getpid(), signal.SIGTERM)
                return
            time.sleep(0.02)

    def test_signal_handlers_raise_run_interrupted(self):
        runner._install_signal_handlers()
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.assertRaises(runner.RunInterrupted):
                os.kill(os.getpid(), signum)

    def test_sigterm_during_the_run_ends_interrupted(self):
        # The step fails 3x instantly and the run then blocks in the pause
        # loop; the deadline is long enough that only the signal ends it.
        self.db.set_setting("pause_deadline_seconds", "30")

        thread = threading.Thread(target=self._term_when_row_exists)
        thread.start()
        try:
            exit_code = self._run_task()
        finally:
            thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "interrupted")
        self.assertIsNotNone(run["ended_at"])
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")
        # The run's claim is released with the run, and the control socket
        # (if the pause had started before the signal) is removed.
        self.assertFalse((config.DISPLAY_DIR / ":99.lock").exists())
        self.assertFalse(pause.control_sock_path(1).exists())

    def test_sigterm_with_a_committed_row_ends_interrupted_partial(self):
        # A download row committed on the run's run_id before the signal
        # makes the collection outcome partial while the result stays
        # interrupted (C4, issue #24): the finalization re-lists the
        # run's committed rows.
        self.db.set_setting("pause_deadline_seconds", "30")

        def insert_row_then_term():
            deadline = time.time() + 30
            while time.time() < deadline:
                if self.db.list_runs(self.task_id):
                    self.db.insert_download(run_id=1, task_id=self.task_id,
                                            url="http://127.0.0.1:8787/doc.pdf",
                                            filename="doc.pdf", size=100,
                                            sha256="0" * 64,
                                            saved_path=str(self.tmp
                                                           / "downloads"
                                                           / "doc.pdf"))
                    os.kill(os.getpid(), signal.SIGTERM)
                    return
                time.sleep(0.02)

        thread = threading.Thread(target=insert_row_then_term)
        thread.start()
        try:
            exit_code = self._run_task()
        finally:
            thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "interrupted")
        self.assertEqual(run["collection_outcome"], "partial")
        self.assertIsNotNone(run["date_from"])


class _LaunchDisplayManager:
    """Like _FakePlaywrightManager, but also captures the DISPLAY env var at
    browser-launch time (where the real launch_persistent_context reads it)."""

    def __init__(self):
        self.display_at_launch = None

    def __enter__(self):
        self.display_at_launch = os.environ.get("DISPLAY")
        chromium = mock.Mock()
        chromium.launch_persistent_context.return_value = _FakeContext()
        self.playwright = mock.Mock(chromium=chromium)
        return self.playwright

    def __exit__(self, *exc):
        return False


class _EmptyListingManager(_LaunchDisplayManager):
    """A launch manager whose browser context answers an empty key listing
    (the C4 allow_empty proof)."""

    def __enter__(self):
        playwright = super().__enter__()
        playwright.chromium.launch_persistent_context.return_value = \
            _EmptyListingContext()
        return playwright


class DisplayLifecycleTests(unittest.TestCase):
    """C6.3: the runner owns the per-run display lifecycle: it allocates a
    display before the Run row (the row records display/novnc_port), starts
    the display stack and points DISPLAY at it for the headful browser
    launch, and reaps the stack + releases the claim in the run teardown.

    The display stack is stubbed (start returns a scripted child list; the
    real stop_display_stack reaps it); the allocation/release lockfile
    registry and the whole run_task path (step loop included) run for real
    against a fake browser whose goto step succeeds (no pause, no network)."""

    RECIPE = {
        "services": [{
            "serviceName": "svc",
            "steps": [
                {"step": 1, "description": "Goto the portal",
                 "methods": [{"method": "goto",
                              "arguments": [{"url": "http://127.0.0.1:8787/svc/"}]}]},
            ],
        }]
    }

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_db_file = config.DB_FILE
        self._old_run_dir = config.RUN_DIR
        self._old_profile_root = config.PROFILE_ROOT
        self._old_display_dir = config.DISPLAY_DIR
        self._old_vnc_auth_dir = config.VNC_AUTH_DIR
        self._old_display_env = os.environ.get("DISPLAY")
        config.DB_FILE = self.tmp / "bc.db"
        config.RUN_DIR = self.tmp / "runs"
        config.PROFILE_ROOT = self.tmp / "profiles"
        config.DISPLAY_DIR = self.tmp / "displays"
        config.VNC_AUTH_DIR = self.tmp / "vnc-auth"
        config.DISPLAY_DIR.mkdir(parents=True)
        config.VNC_AUTH_DIR.mkdir(parents=True)
        config.VNC_AUTH_DIR.chmod(0o700)
        self.db = Database(self.tmp / "bc.db")
        self._write_auth_patcher = mock.patch.object(display, "write_rfb_auth")
        self._write_auth_mock = self._write_auth_patcher.start()
        self.addCleanup(self._write_auth_patcher.stop)
        self.task_id = self.db.create_task("svc", "u1")
        self.db.set_setting("ntfy_topic", "")

    def tearDown(self):
        config.DB_FILE = self._old_db_file
        config.RUN_DIR = self._old_run_dir
        config.PROFILE_ROOT = self._old_profile_root
        config.DISPLAY_DIR = self._old_display_dir
        config.VNC_AUTH_DIR = self._old_vnc_auth_dir
        if self._old_display_env is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = self._old_display_env
        self.db.close()
        self._tmp.cleanup()

    def _run_task(self, manager=None):
        manager = manager or _LaunchDisplayManager()
        with mock.patch.object(runner, "load_recipe", return_value=(True, None, None, self.RECIPE)), \
                mock.patch.object(runner, "_vault_preflight",
                                  return_value={"user": "u1",
                                                "password": "p",
                                                "otp": "o"}), \
                mock.patch.object(runner, "sync_playwright",
                                  return_value=manager):
            return runner.run_task(self.task_id)

    def _sleep_child(self):
        """A real child standing in for the display stack (start is stubbed;
        the real stop_display_stack must reap it in the run teardown)."""
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(
            lambda: child.kill() if child.poll() is None else None)
        return child

    def test_incremental_all_known_finishes_run_successfully(self):
        self.db.insert_download(None, self.task_id, "https://fixture.invalid/one",
                                "one.pdf", 1, "synthetic", "unused",
                                source_key="id=one")

        def collect(ctx, recipe):
            locator = mock.Mock()
            locator.evaluate_all.return_value = ["one"]
            runner._collection_actions(ctx)["download_all"](locator, {
                "key_attribute": "id", "max_items": 5,
                "timeout_ms": 100, "event_window_ms": 5,
                "incremental": True,
            })
            locator.nth.assert_not_called()
            return ctx.files_downloaded, False, None

        with mock.patch.object(display, "start_display_stack", return_value=[]), \
                mock.patch.object(runner, "_run_recipe", side_effect=collect), \
                self.assertLogs(runner.logger, level="INFO") as logs:
            exit_code = self._run_task()
        self.assertEqual(exit_code, 0)
        self.assertEqual(self.db.get_run(1)["result"], "success")
        self.assertEqual(self.db.get_run(1)["collection_outcome"],
                         "duplicates_only")
        self.assertIn("all items known", " ".join(logs.output))
        self.assertEqual(len(self.db.list_downloads()), 1)

    def test_run_task_records_the_display_on_the_run_row(self):
        with mock.patch.object(display, "start_display_stack",
                               return_value=[]) as start:
            exit_code = self._run_task()
        # No download in the recipe: the run fails by the legacy success
        # contract, but the run row and the lifecycle are fully exercised.
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        # The row records the runner process' pid so the orchestrator
        # (C7.2) can match the spawned subprocess to the row it created.
        self.assertEqual(run["pid"], os.getpid())
        self.assertEqual(run["display"], 99)
        self.assertEqual(run["novnc_port"], 6080)
        start.assert_called_once_with(
            99, rfb_auth_file=config.VNC_AUTH_DIR / "1.rfbauth")

    def test_browser_launch_points_display_at_the_allocated_display(self):
        manager = _LaunchDisplayManager()
        with mock.patch.object(display, "start_display_stack",
                               return_value=[]):
            self._run_task(manager=manager)
        # The display reference depends on the live transport (the unix
        # socket on a normal host, the loopback TCP listener on WSL2/WSLg);
        # either form must point at the allocated display number.
        self.assertIn(
            manager.display_at_launch,
            (display.x_display_ref(99, "unix"),
             display.x_display_ref(99, "tcp")))

    def test_run_task_starts_and_reaps_the_display_stack(self):
        child = self._sleep_child()
        with mock.patch.object(display, "start_display_stack",
                               return_value=[child]):
            self._run_task()
        # The real stop_display_stack reaped the stack child in teardown.
        self.assertIsNotNone(child.poll())
        # And the display claim was released with the run.
        self.assertFalse((config.DISPLAY_DIR / ":99.lock").exists())

    def test_run_task_honors_the_display_settings(self):
        self.db.set_setting("display_start", "130")
        self.db.set_setting("display_count", "4")
        manager = _LaunchDisplayManager()
        with mock.patch.object(display, "start_display_stack",
                               return_value=[]) as start:
            self._run_task(manager=manager)
        run = self.db.get_run(1)
        self.assertEqual(run["display"], 130)
        self.assertEqual(run["novnc_port"], 6080)
        start.assert_called_once_with(
            130, rfb_auth_file=config.VNC_AUTH_DIR / "1.rfbauth")
        # Transport-agnostic display reference (see the lifecycle test above).
        self.assertIn(
            manager.display_at_launch,
            (display.x_display_ref(130, "unix"),
             display.x_display_ref(130, "tcp")))

    def test_run_task_fails_without_creating_a_run_when_no_display_is_free(self):
        self.db.set_setting("display_count", "0")
        with mock.patch.object(display, "start_display_stack") as start:
            exit_code = self._run_task()
        self.assertEqual(exit_code, 1)
        self.assertEqual(self.db.list_runs(), [])
        start.assert_not_called()

    def test_run_task_fails_and_releases_the_claim_when_the_stack_fails(self):
        with mock.patch.object(
                display, "start_display_stack",
                side_effect=display.DisplayError("no Xvfb binary")):
            exit_code = self._run_task()
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "failure")
        self.assertEqual(run["display"], 99)
        self.assertIsNotNone(run["ended_at"])
        self.assertFalse((config.DISPLAY_DIR / ":99.lock").exists())
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")

    def test_run_task_generates_and_clears_a_per_run_vnc_credential(self):
        original_set_password = Database.set_run_vnc_password
        with mock.patch.object(runner.secrets, "token_urlsafe",
                               return_value="random-secret"), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]) as start, \
                mock.patch.object(Database, "set_run_vnc_password",
                                  autospec=True,
                                  side_effect=original_set_password) as set_password:
            self._run_task()
        path = config.VNC_AUTH_DIR / "1.rfbauth"
        self._write_auth_mock.assert_called_once_with(path, "random-secret")
        start.assert_called_once_with(99, rfb_auth_file=path)
        set_password.assert_called_once_with(mock.ANY, 1, "random-secret")
        self.assertIsNone(self.db.get_run_vnc_password(1))

    def test_run_task_deletes_the_rfb_auth_file_at_end(self):
        with mock.patch.object(display, "start_display_stack",
                               return_value=[]), \
                mock.patch.object(display, "delete_rfb_auth") as delete:
            self._run_task()
        delete.assert_called_once_with(1)

    def test_run_task_clears_the_x11_clipboard_at_end(self):
        os.environ["DISPLAY"] = ":99"
        with mock.patch.object(display, "start_display_stack",
                               return_value=[]), \
                mock.patch.object(runner, "_x11_clipboard") as clear:
            self._run_task()
        clear.assert_any_call(" ")

    def test_completed_run_without_downloads_finalizes_failed(self):
        # The goto recipe completes without downloading anything and without
        # an empty proof: the run ends failure with outcome failed, and the
        # row records the collection outcome and the window start (C4,
        # issue #24).
        with mock.patch.object(display, "start_display_stack",
                               return_value=[]):
            exit_code = self._run_task()
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "failure")
        self.assertEqual(run["collection_outcome"], "failed")
        expected_from = runner.DateContext.capture(
            self.db.get_task(self.task_id)["date_window_days"], None
        ).date_from.isoformat()
        self.assertEqual(run["date_from"], expected_from)
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")

    def _run_task_empty_listing(self, options):
        # A download_all step against the empty-listing fake context; the
        # options dict is supplied by the test (C4, issue #24).
        recipe = {
            "services": [{
                "serviceName": "svc",
                "steps": [
                    {"step": 1, "description": "Download all invoices",
                     "methods": [
                         {"method": "locator",
                          "arguments": [{"selector": ".rows"}]},
                         {"method": "download_all",
                          "arguments": [options]},
                     ]},
                ],
            }]
        }
        with mock.patch.object(runner, "load_recipe",
                               return_value=(True, None, None, recipe)), \
                mock.patch.object(runner, "_vault_preflight",
                                  return_value={"user": "u1",
                                                "password": "p",
                                                "otp": "o"}), \
                mock.patch.object(runner, "sync_playwright",
                                  return_value=_EmptyListingManager()), \
                mock.patch.object(display, "start_display_stack",
                                  return_value=[]):
            return runner.run_task(self.task_id)

    def test_completed_empty_listing_with_allow_empty_proves_empty(self):
        # C4 (issue #24): a download_all that completes on an empty listing
        # under allow_empty is the run's empty proof - the run ends success
        # with outcome proved_empty.
        exit_code = self._run_task_empty_listing({
            "key_attribute": "data-key", "max_items": 5,
            "timeout_ms": 500, "event_window_ms": 30,
            "allow_empty": True,
        })
        self.assertEqual(exit_code, 0)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "success")
        self.assertEqual(run["collection_outcome"], "proved_empty")
        self.assertIsNotNone(run["date_from"])
        self.assertEqual(self.db.list_downloads(run_id=1), [])
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")

    def test_empty_listing_without_allow_empty_proves_nothing(self):
        # C4 (issue #24): the same recipe without allow_empty - download_all
        # fails closed on the empty listing. The run pauses (C5.6, bounded by
        # the pause deadline) and cancels; the raised action counts as ran,
        # never proven, so the outcome stays failed, not proved_empty.
        self.db.set_setting("pause_deadline_seconds", "20")

        def cancel_when_paused():
            sock_path = pause.control_sock_path(1)
            deadline = time.time() + 25
            while not sock_path.exists():
                if time.time() > deadline:
                    return
                time.sleep(0.02)
            ControlClient(sock_path).request("cancel")

        thread = threading.Thread(target=cancel_when_paused)
        thread.start()
        try:
            exit_code = self._run_task_empty_listing({
                "key_attribute": "data-key", "max_items": 5,
                "timeout_ms": 500, "event_window_ms": 30,
            })
        finally:
            thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(exit_code, 1)
        run = self.db.get_run(1)
        self.assertEqual(run["result"], "cancelled")
        self.assertEqual(run["collection_outcome"], "failed")
        self.assertEqual(self.db.get_task(self.task_id)["status"], "idle")


class _UntilLocator:
    """A fake Playwright locator with a scripted wait_for outcome: each
    entry is None (found) or the exception instance to raise."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def wait_for(self, state=None, timeout=None):
        self.calls.append({"state": state, "timeout": timeout})
        if not self.outcomes:
            return None
        outcome = self.outcomes.pop(0)
        if outcome is not None:
            raise outcome
        return None


class _UntilPage:
    """A fake page exposing the Playwright locator factory methods that the
    until-locator mapping can select."""

    def __init__(self, locator):
        self._locator = locator
        self.calls = []

    def evaluate(self, script):
        # The element scan is not under test here.
        return None

    def _make(self, name, kwargs):
        self.calls.append((name, kwargs))
        return self._locator

    def get_by_role(self, **kwargs):
        return self._make("get_by_role", kwargs)

    def get_by_test_id(self, **kwargs):
        return self._make("get_by_test_id", kwargs)

    def get_by_placeholder(self, **kwargs):
        return self._make("get_by_placeholder", kwargs)

    def get_by_label(self, **kwargs):
        return self._make("get_by_label", kwargs)

    def get_by_text(self, **kwargs):
        return self._make("get_by_text", kwargs)

    def locator(self, **kwargs):
        return self._make("locator", kwargs)


class WaitUserTests(unittest.TestCase):
    """C5.5: a wait_user step pauses before execution (reason=wait_user) and
    completes on resume (consumed, not re-executed); an until locator, when
    given, must be visible before the step completes (bounded by the pause
    deadline, a miss re-pauses with the same prompt)."""

    step = {"step": 11, "description": "Wait for the operator",
            "methods": [{"method": "wait_user",
                         "arguments": [{"prompt": "Type the code"}]}]}

    def _ctx(self, page):
        ctx = _FakeCtx()
        ctx.page = page
        ctx.bcs = mock.Mock(service="waituser")
        ctx.last_pause_deadline = datetime.now() + timedelta(seconds=60)
        return ctx

    def _until_step(self, until):
        return {"step": 11, "description": "Wait for the operator",
                "methods": [{"method": "wait_user",
                             "arguments": [{"prompt": "p"}, {"until": until}]}]}

    def test_wait_user_method_is_detected(self):
        self.assertIsNotNone(runner._wait_user_method(self.step))
        normal = {"step": 1, "methods": [{"method": "click", "arguments": []}]}
        self.assertIsNone(runner._wait_user_method(normal))

    def test_wait_user_args_extract_prompt_and_until(self):
        method = {"method": "wait_user",
                  "arguments": [{"prompt": "p"}, {"until": {"role": "link"}}]}
        self.assertEqual(runner._wait_user_args(self.step, method),
                         ("p", {"role": "link"}))
        # prompt and until may also share one argument dict.
        method2 = {"method": "wait_user",
                   "arguments": [{"prompt": "p", "until": {"text": "t"}}]}
        self.assertEqual(runner._wait_user_args(self.step, method2),
                         ("p", {"text": "t"}))

    def test_wait_user_prompt_falls_back_to_the_step_prompt(self):
        method = {"method": "wait_user", "arguments": []}
        prompt, until = runner._wait_user_args(self.step, method)
        self.assertIsNone(until)
        self.assertIn("Step 11", prompt)

    def test_locator_for_builds_the_matching_locator_method(self):
        for until, expected in (
                ({"role": "link", "name": "My account"}, "get_by_role"),
                ({"test_id": "done"}, "get_by_test_id"),
                ({"placeholder": "code"}, "get_by_placeholder"),
                ({"label": "code"}, "get_by_label"),
                ({"text": "Done", "exact": True}, "get_by_text"),
                ({"selector": "#done"}, "locator")):
            page = _UntilPage(_UntilLocator([]))
            runner._locator_for(page, until)
            kwargs = dict(until)
            for key in ("label", "placeholder"):
                if key in kwargs:
                    kwargs["text"] = kwargs.pop(key)
            self.assertEqual(page.calls, [(expected, kwargs)])

    def test_locator_for_rejects_unrecognized_dicts(self):
        page = _UntilPage(_UntilLocator([]))
        with self.assertRaises(ValueError):
            runner._locator_for(page, {"bogus": 1})
        with self.assertRaises(ValueError):
            runner._locator_for(page, "not a dict")

    def test_resume_completes_the_step_without_reexecution(self):
        ctx = self._ctx(_UntilPage(_UntilLocator([])))
        with mock.patch.object(runner, "pause_loop", return_value="resume") as pause, \
                mock.patch.object(runner, "_record_step") as record:
            runner._execute_wait_user_step(
                ctx, self.step, runner._wait_user_method(self.step))
        self.assertEqual(pause.call_count, 1)
        args = pause.call_args[0]
        self.assertEqual(args[1], "wait_user")
        self.assertEqual(args[2], "Type the code")
        self.assertEqual(args[3], transform_step_to_json(self.step))
        self.assertIsNone(args[4])  # no error on a wait_user pause
        self.assertEqual(args[5], 11)  # the wait_user step's recipe number
        self.assertEqual(record.call_count, 1)
        state = record.call_args[0][1]
        self.assertEqual(state.locator_action, transform_step_to_json(self.step))
        self.assertEqual(state.error_status, {})

    def test_until_completes_when_the_locator_is_visible(self):
        locator = _UntilLocator([None])
        ctx = self._ctx(_UntilPage(locator))
        step = self._until_step({"role": "link", "name": "My account"})
        with mock.patch.object(runner, "pause_loop", return_value="resume") as pause, \
                mock.patch.object(runner, "_record_step"):
            runner._execute_wait_user_step(ctx, step, runner._wait_user_method(step))
        self.assertEqual(pause.call_count, 1)
        self.assertEqual(locator.calls[0]["state"], "visible")
        self.assertGreaterEqual(locator.calls[0]["timeout"], 0)
        self.assertLessEqual(locator.calls[0]["timeout"], 60000)

    def test_until_repauses_when_the_locator_is_not_found_in_time(self):
        locator = _UntilLocator([PlaywrightTimeoutError("deadline"), None])
        ctx = self._ctx(_UntilPage(locator))
        step = self._until_step({"role": "link", "name": "My account"})
        with mock.patch.object(runner, "pause_loop", return_value="resume") as pause, \
                mock.patch.object(runner, "_record_step") as record:
            runner._execute_wait_user_step(ctx, step, runner._wait_user_method(step))
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(len(locator.calls), 2)
        self.assertEqual(record.call_count, 1)

    def test_until_cancel_aborts_before_completion(self):
        locator = _UntilLocator([None])
        ctx = self._ctx(_UntilPage(locator))
        step = self._until_step({"role": "link", "name": "My account"})
        with mock.patch.object(runner, "pause_loop", return_value="cancel"), \
                mock.patch.object(runner, "_record_step") as record:
            with self.assertRaises(PauseOutcomeAbort) as caught:
                runner._execute_wait_user_step(ctx, step, runner._wait_user_method(step))
        self.assertEqual(caught.exception.outcome, "cancel")
        self.assertEqual(locator.calls, [])
        record.assert_not_called()

    def test_invalid_until_aborts_before_any_pause(self):
        ctx = self._ctx(_UntilPage(_UntilLocator([])))
        step = self._until_step({"bogus": 1})
        with mock.patch.object(runner, "pause_loop") as pause, \
                mock.patch.object(runner, "_record_step") as record:
            with self.assertRaises(StepAbortError):
                runner._execute_wait_user_step(ctx, step, runner._wait_user_method(step))
        pause.assert_not_called()
        record.assert_not_called()


class TestUserPause(unittest.TestCase):
    def test_sigusr1_pauses_at_step_boundary_with_user_paused_and_resumes(self):
        import types
        from billcollector import pause as bc_pause

        class _FakePage:
            url = "https://portal.example/home"
            def title(self):
                return "Portal"
            def inner_text(self, _sel):
                return "body"
            def evaluate(self, _script):
                return []
            def screenshot(self, path=None):
                return b"PNG"
            def close(self):
                pass

        class _FakeContext:
            def close(self):
                pass

        class _FakePlaywrightCM:
            def __enter__(self):
                return object()
            def __exit__(self, *_a):
                return False

        ctx = types.SimpleNamespace(
            bcs=types.SimpleNamespace(usr="alice"),
            page=_FakePage(),
            context=_FakeContext(),
            files_downloaded=[],
        )
        recipe = {
            "services": [{
                "serviceName": "svc",
                "steps": [
                    {"step": 1, "description": "Step 1", "methods": []},
                    {"step": 2, "description": "Step 2", "methods": []},
                ],
            }]
        }
        executed = []
        captured = {}

        def fake_exec(_ctx, step, _svc):
            executed.append(step["step"])
            if step["step"] == 1:
                runner.MANUAL_PAUSE_REQUESTED = True
            return types.SimpleNamespace(locator_action="{}")

        def fake_pause_loop(p_ctx, reason, prompt, step_action_json, error, step_number=None, **_kw):
            captured["reason"] = reason
            captured["step_action_json"] = step_action_json
            captured["error"] = error
            captured["step_number"] = step_number
            captured["context"] = bc_pause.build_pause_context(
                p_ctx, reason, prompt, step_action_json, error,
                "2026-12-23T22:00:00", step_number=step_number,
            )
            return "resume"

        runner.MANUAL_PAUSE_REQUESTED = False
        try:
            with mock.patch.object(runner, "sync_playwright", return_value=_FakePlaywrightCM()), \
                    mock.patch.object(runner, "_launch_browser"), \
                    mock.patch.object(runner, "_execute_step_with_pause", side_effect=fake_exec), \
                    mock.patch.object(runner, "pause_loop", side_effect=fake_pause_loop):
                _files, aborted, outcome = runner._run_recipe(ctx, recipe)
        finally:
            runner.MANUAL_PAUSE_REQUESTED = False

        self.assertFalse(aborted)
        self.assertIsNone(outcome)
        self.assertEqual(executed, [1, 2])
        self.assertEqual(captured["reason"], "user_paused")
        self.assertIsNone(captured["step_action_json"])
        self.assertIsNone(captured["error"])
        self.assertEqual(captured["step_number"], 2)
        self.assertEqual(captured["context"]["step_number"], 2)
        self.assertEqual(captured["context"]["reason"], "user_paused")

    def test_resume_reloads_subsequent_steps_from_disk(self):
        import types

        class _FakePage:
            def close(self):
                pass

        class _FakeContext:
            def close(self):
                pass

        class _FakePlaywrightCM:
            def __enter__(self):
                return object()
            def __exit__(self, *_a):
                return False

        ctx = types.SimpleNamespace(
            bcs=types.SimpleNamespace(usr="alice"),
            task={"recipe_file": "recipe-pw__svc.yaml", "service": "svc"},
            page=_FakePage(),
            context=_FakeContext(),
            files_downloaded=[],
        )
        recipe = {
            "services": [{
                "serviceName": "svc",
                "steps": [
                    {"step": 1, "description": "Old 1", "methods": []},
                    {"step": 2, "description": "Old 2", "methods": []},
                ],
            }]
        }
        seen_descriptions = []

        def fake_exec(e_ctx, step, _svc):
            seen_descriptions.append(step["description"])
            if step["step"] == 1:
                e_ctx._pause_reloaded = True
            return types.SimpleNamespace(locator_action="{}")

        fresh_steps = [
            {"step": 1, "description": "New 1", "methods": []},
            {"step": 2, "description": "New 2", "methods": []},
        ]
        with mock.patch.object(runner, "sync_playwright", return_value=_FakePlaywrightCM()), \
                mock.patch.object(runner, "_launch_browser"), \
                mock.patch.object(runner, "_execute_step_with_pause", side_effect=fake_exec), \
                mock.patch.object(runner, "_reload_service_steps", return_value=fresh_steps):
            _files, aborted, outcome = runner._run_recipe(ctx, recipe)

        self.assertFalse(aborted)
        self.assertIsNone(outcome)
        self.assertEqual(seen_descriptions, ["Old 1", "New 2"])


class VerifiedResumeTests(unittest.TestCase):
    def test_current_step_uses_snapshot_without_disk_reload(self):
        _ok, _error, document = recipes.validate_recipe(
            RECIPE_AFTER, check_methods=False)
        ctx = _FakeCtx()
        ctx._verified_resume = {
            "document": document,
            "recipe_sha256": "snapshot",
        }
        calls = []

        def fake_execute(_ctx, step):
            calls.append(step)
            if len(calls) == 1:
                raise StepAbortError("failed", page_state=_FakePageState())
            return "state"

        with mock.patch.object(runner, "_execute_step", side_effect=fake_execute), \
                mock.patch.object(runner, "pause_loop", return_value="resume"), \
                mock.patch.object(runner, "_reload_step",
                                  side_effect=AssertionError("disk fallback used")):
            state = _execute_step_with_pause(
                ctx, StepPauseWiringTests.step, "svc")
        self.assertEqual(state, "state")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["methods"][0],
                         {"method": "locator",
                          "arguments": [{"selector": "#postfach"}]})

    def test_download_resume_uses_snapshot_without_disk_reload(self):
        original = {
            "step": 14,
            "description": "original",
            "methods": [{"method": "expect_download"}],
            "steps": [],
        }
        snapshot = copy.deepcopy(original)
        snapshot["description"] = "snapshot"
        snapshot["steps"] = [{
            "step": 15,
            "methods": [
                {"method": "locator", "arguments": [{"selector": "#invoice"}]},
                {"method": "click"},
            ],
        }]
        ctx = _FakeCtx()
        ctx._verified_resume = {
            "document": {"services": [{"serviceName": "svc", "steps": [snapshot]}]},
            "recipe_sha256": "snapshot",
        }
        calls = []

        def fake_download(_ctx, step):
            calls.append(step)
            if len(calls) == 1:
                raise StepAbortError("no download")

        with mock.patch.object(runner, "_handle_download", side_effect=fake_download), \
                mock.patch.object(runner, "pause_loop", return_value="resume"), \
                mock.patch.object(runner, "_reload_step",
                                  side_effect=AssertionError("disk fallback used")):
            _handle_download_with_pause(ctx, original, "svc")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["description"], "snapshot")
        self.assertEqual(calls[1]["steps"][0]["methods"][0]["arguments"],
                         [{"selector": "#invoice"}])

    def test_tail_uses_snapshot_and_clears_it(self):
        import types

        class _FakePage:
            def close(self):
                pass

        class _FakeContext:
            def close(self):
                pass

        class _FakePlaywrightCM:
            def __enter__(self):
                return object()

            def __exit__(self, *_args):
                return False

        fresh_steps = [
            {"step": 1, "description": "New 1", "methods": []},
            {"step": 2, "description": "New 2", "methods": []},
        ]
        ctx = types.SimpleNamespace(
            bcs=types.SimpleNamespace(usr="alice"),
            task={"recipe_file": "recipe-pw__svc.yaml", "service": "svc"},
            page=_FakePage(),
            context=_FakeContext(),
            files_downloaded=[],
            _verified_resume={
                "document": {"services": [{
                    "serviceName": "svc",
                    "steps": fresh_steps,
                }]},
                "recipe_sha256": "snapshot",
            },
        )
        recipe = {
            "services": [{
                "serviceName": "svc",
                "steps": [
                    {"step": 1, "description": "Old 1", "methods": []},
                    {"step": 2, "description": "Old 2", "methods": []},
                ],
            }]
        }
        seen = []

        def fake_exec(e_ctx, step, _svc):
            seen.append(step["description"])
            if step["step"] == 1:
                e_ctx._pause_reloaded = True
            return types.SimpleNamespace(locator_action="{}")

        with mock.patch.object(runner, "sync_playwright", return_value=_FakePlaywrightCM()), \
                mock.patch.object(runner, "_launch_browser"), \
                mock.patch.object(runner, "_execute_step_with_pause", side_effect=fake_exec), \
                mock.patch.object(runner, "_reload_service_steps",
                                  side_effect=AssertionError("disk fallback used")):
            _files, aborted, outcome = runner._run_recipe(ctx, recipe)
        self.assertFalse(aborted)
        self.assertIsNone(outcome)
        self.assertEqual(seen, ["Old 1", "New 2"])
        self.assertIsNone(ctx._verified_resume)


def _install_fake_documents(monkeypatch):
    module = types.ModuleType('billcollector.documents')

    class DateParseError(Exception):
        def __init__(self, row_index):
            self.row_index = row_index
            super().__init__('synthetic-secret')

    class CandidatesBelowMinimum(Exception):
        def __init__(self, observed, minimum):
            self.observed = observed
            self.minimum = minimum
            super().__init__('synthetic-secret')

    module.DateParseError = DateParseError
    module.CandidatesBelowMinimum = CandidatesBelowMinimum
    monkeypatch.setitem(sys.modules, 'billcollector.documents', module)
    return module


@pytest.mark.parametrize('wrapped', [False, True])
def test_download_documents_dispatch_uses_the_pinned_collector(monkeypatch, wrapped):
    module = _install_fake_documents(monkeypatch)
    observation = {'direction': 'desc', 'anomalies': [], 'window': ['2026-01-01', '2026-01-31']}
    calls = []

    def collect(page, context, save_download, options, known_keys, *, evidence_callback=None):
        calls.append({
            'page': page,
            'context': context,
            'save_download': save_download,
            'options': options,
            'known_keys': known_keys,
            'evidence_callback': evidence_callback,
        })
        evidence_callback({'date_order': observation} if wrapped else observation)
        return []

    module.collect_documents = collect
    page = object()
    context = object()
    db = mock.Mock()
    db.known_source_keys.return_value = {
        'data-bc-invoice-key=known',
        'another-namespace=ignored',
    }
    ctx = types.SimpleNamespace(
        page=page,
        context=context,
        db=db,
        task={'id': 4},
        run_id=9,
        files_downloaded=[],
    )
    options = {'documents': {}, 'intent': {'strategy': 'all_unseen'}}
    actions = runner._collection_actions(ctx, {'step': 3})
    assert actions['download_documents'](page, options) == []
    assert len(calls) == 1
    call = calls[0]
    assert call['page'] is page and call['context'] is context
    assert callable(call['save_download'])
    assert call['options'] is options
    assert call['known_keys'] == {'known'}
    assert callable(call['evidence_callback'])
    assert ctx.collection_evidence == [{'date_order': observation}]
    assert ctx.collection_actions_ran == 1
    assert ctx.all_items_known is True


def test_download_documents_is_a_bounded_terminal_action():
    step = {'step': 3, 'methods': [
        {'method': 'download_documents', 'arguments': [{}]},
    ]}
    payload = json.loads(transform_step_to_json(step))
    assert payload['locators'] == []
    assert payload['actions'] == [{
        'action': 'download_documents',
        'arguments': {},
    }]
    assert 'download_documents' in runner._COLLECTION_METHODS


def test_select_option_is_an_action_not_a_locator():
    step = {'step': 4, 'methods': [
        {'method': 'locator', 'arguments': [{'selector': 'select'}]},
        {'method': 'select_option', 'arguments': [{'label': 'Documents'}]},
    ]}
    payload = json.loads(transform_step_to_json(step))
    assert payload['locators'] == [{
        'locator': 'locator',
        'arguments': {'selector': 'select'},
    }]
    assert payload['actions'] == [{
        'action': 'select_option',
        'arguments': {'label': 'Documents'},
    }]


@pytest.mark.parametrize(('kind', 'reason', 'detail'), [
    ('date', 'date_parse_failed', 'row 7'),
    ('candidates', 'candidates_below_minimum', 'observed 0 minimum 2'),
])
def test_document_guard_failures_are_sanitized_and_never_pause_or_retry(
        monkeypatch, kind, reason, detail):
    module = _install_fake_documents(monkeypatch)
    if kind == 'date':
        error = module.DateParseError(7)
    else:
        error = module.CandidatesBelowMinimum(0, 2)
    action = mock.Mock(side_effect=error)
    page = mock.Mock()
    page.evaluate.return_value = []
    ctx = types.SimpleNamespace(
        bcs=types.SimpleNamespace(page=page, service='synthetic'),
        page=page,
        debug=False,
        run_id=1,
    )
    step = {'step': 3, 'methods': [
        {'method': 'download_documents', 'arguments': [{}]},
    ]}
    pause = mock.Mock(side_effect=AssertionError('repair pause must not be used'))
    probe = mock.Mock(side_effect=AssertionError('locator repair must not be used'))
    monkeypatch.setattr(runner.collection, 'validate_collection_chain', lambda _methods: None)
    monkeypatch.setattr(
        runner.collection, 'validate_terminal_action', lambda *_args: None)
    monkeypatch.setattr(
        runner, '_collection_actions', lambda *_args: {'download_documents': action})
    monkeypatch.setattr(runner, '_record_step', lambda *_args: None)
    monkeypatch.setattr(runner, 'pause_loop', pause)
    monkeypatch.setattr(runner, 'probe', probe)
    with pytest.raises(runner.StepAbortError) as caught:
        runner._execute_step_with_pause(ctx, step, 'synthetic')
    assert action.call_count == 1
    pause.assert_not_called()
    probe.assert_not_called()
    message = str(caught.value)
    assert reason in message and detail in message
    assert 'download_documents' in message
    assert 'synthetic-secret' not in message
    assert 'synthetic-secret' not in json.dumps(caught.value.page_state.error_status)
    assert runner.run_result(False, [], False) == 'failure'


@pytest.mark.parametrize('outcome', ['new_documents', 'duplicates_only', 'proved_empty'])
def test_clean_date_order_observation_advances_through_task_fields(monkeypatch, outcome):
    stored = {'direction': 'asc', 'anomalies': [], 'window': ['2026-01-01', '2026-01-31']}
    observed = {'direction': 'desc', 'anomalies': [], 'window': ['2026-02-01', '2026-02-28']}
    advanced = {'direction': 'desc', 'anomalies': ['notice'], 'window': ['2026-02-01', '2026-02-28']}
    calls = []

    def evaluate(stored_pattern, observation, actual_outcome):
        calls.append((stored_pattern, observation, actual_outcome))
        return [], advanced

    monkeypatch.setattr(runner.baseline, 'evaluate_date_order', evaluate, raising=False)
    db = mock.Mock()
    db.get_task.return_value = {'date_order_pattern_json': json.dumps(stored)}
    ctx = types.SimpleNamespace(collection_evidence=[{'date_order': observed}])
    ended = '2026-03-01 00:00:00'
    document, warnings, fields = runner._baseline_finalization(
        db, 4, ctx, outcome, ended)
    assert calls == [(stored, observed, outcome)]
    assert warnings == []
    assert document['date_order'] == observed
    assert document['snapshots'] == []
    assert json.loads(fields['date_order_pattern_json']) == advanced
    if outcome == 'new_documents':
        assert fields['last_new_doc_at'] == ended
    else:
        assert set(fields) == {'date_order_pattern_json'}


@pytest.mark.parametrize('outcome', ['new_documents', 'duplicates_only', 'proved_empty'])
def test_date_order_warning_never_advances_the_pattern(monkeypatch, outcome):
    observed = {'direction': 'asc', 'anomalies': [], 'window': ['2026-02-01', '2026-02-28']}
    monkeypatch.setattr(
        runner.baseline,
        'evaluate_date_order',
        lambda *_args: (['date_order_warning'], None),
        raising=False,
    )
    db = mock.Mock()
    db.get_task.return_value = {'date_order_pattern_json': None}
    ctx = types.SimpleNamespace(collection_evidence=[{'date_order': observed}])
    ended = '2026-03-01 00:00:00'
    document, warnings, fields = runner._baseline_finalization(
        db, 4, ctx, outcome, ended)
    assert document['date_order'] == observed
    assert warnings == ['date_order_warning']
    assert fields == {}


def test_date_order_warning_appends_without_changing_phase1_evaluation(monkeypatch):
    snapshot = {'candidate_count': 2, 'dom_fingerprint': 'dom', 'row_list_digest': 'rows'}
    observed = {'direction': 'desc', 'anomalies': [], 'window': ['2026-02-01', '2026-02-28']}
    phase1_calls = []
    order_calls = []

    def evaluate_phase1(_task, evidence, _now):
        phase1_calls.append(evidence)
        return ['drift_warning']

    def evaluate_order(stored, observation, outcome):
        order_calls.append((stored, observation, outcome))
        return ['date_order_warning'], None

    monkeypatch.setattr(runner.baseline, 'evaluate_baseline', evaluate_phase1)
    monkeypatch.setattr(runner.baseline, 'evaluate_date_order', evaluate_order, raising=False)
    db = mock.Mock()
    db.get_task.return_value = {'date_order_pattern_json': None}
    ctx = types.SimpleNamespace(
        collection_evidence=[snapshot, {'date_order': observed}])
    document, warnings, fields = runner._baseline_finalization(
        db, 4, ctx, 'duplicates_only', '2026-03-01 00:00:00')
    assert phase1_calls == [snapshot]
    assert order_calls == [(None, observed, 'duplicates_only')]
    assert warnings == ['drift_warning', 'date_order_warning']
    assert document['snapshots'] == [snapshot]
    assert document['date_order'] == observed
    assert fields == {}


def test_multiple_date_order_observations_are_neutral(monkeypatch):
    first = {'direction': 'asc', 'anomalies': [], 'window': ['2026-01-01', '2026-01-31']}
    second = {'direction': 'desc', 'anomalies': [], 'window': ['2026-02-01', '2026-02-28']}
    calls = []

    def evaluate(_stored, observation, _outcome):
        calls.append(observation)
        return [], None

    monkeypatch.setattr(runner.baseline, 'evaluate_date_order', evaluate, raising=False)
    db = mock.Mock()
    db.get_task.return_value = {'date_order_pattern_json': None}
    ctx = types.SimpleNamespace(collection_evidence=[
        {'date_order': first},
        {'date_order': second},
    ])
    document, warnings, fields = runner._baseline_finalization(
        db, 4, ctx, 'duplicates_only', '2026-03-01 00:00:00')
    assert calls == [None]
    assert document['date_order'] is None
    assert warnings == [] and fields == {}


def test_legacy_finalization_does_not_require_date_order_api():
    db = mock.Mock()
    document, warnings, fields = runner._baseline_finalization(
        db, 4, types.SimpleNamespace(), 'duplicates_only', '2026-03-01 00:00:00')
    assert document == {
        'evaluated': False,
        'reason': 'no_bounded_collection',
        'snapshots': [],
    }
    assert warnings == [] and fields == {}
    db.get_task.assert_not_called()


if __name__ == "__main__":
    unittest.main()
