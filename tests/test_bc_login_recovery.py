import copy
import hashlib
import importlib.util
import tempfile
import types
from pathlib import Path
from unittest import mock

import pytest

from billcollector import login, login_recovery, pacing, recipe_yaml, recipes
from billcollector.db import Database

_SPEC = importlib.util.spec_from_file_location(
    "login_recovery_fixtures", Path(__file__).with_name("test_bc_login_adapt.py"))
_FIXTURES = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_FIXTURES)


class TestLoginRecovery:
    def setup_method(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "bc.db")
        self.recipe_path = Path(self._tmp.name) / "recipe-pw__svc.yaml"
        self.document = copy.deepcopy(_FIXTURES._phased_document())
        self._write_recipe()
        self.task_id = self.db.create_task(
            "svc", "user", recipe_file=str(self.recipe_path))
        self.run_id = self.db.create_run(self.task_id)
        self.db.reserve_login_attempt(self.task_id, self.run_id, 2)
        self.db.settle_login_attempt(self.task_id, self.run_id)
        self.db.update_run(self.run_id, pause_reason="login_failed")
        self.factory_calls = []
        self.proof_calls = []
        self.proof_result = True
        self.proof_results = None
        self.proof_index = 0
        self.retry_calls = []
        self.retry_error = None
        self.retry_error_step = 5
        self.ctx = types.SimpleNamespace(
            db=self.db,
            task=self.db.get_task(self.task_id),
            run_id=self.run_id,
            bcs=types.SimpleNamespace(service="svc"),
            page=object(),
            native_login_proven=False,
            _pause_reason="login_failed",
            _pause_service_name="svc",
            _verified_login_resume=None,
            _login_retry_used=False,
            _login_retry_executor=None,
        )
        self.ctx._login_proof_factory = self._factory
        self.ctx._login_retry_executor = self._execute_retry

    def teardown_method(self):
        self.db.close()
        self._tmp.cleanup()

    def _write_recipe(self):
        text = recipe_yaml.dump_recipe(self.document)
        ok, error, _data = recipes.validate_recipe(text)
        assert ok, error
        self.recipe_path.write_text(text, encoding="utf-8")

    def _hash(self):
        return hashlib.sha256(self.recipe_path.read_bytes()).hexdigest()

    def _set_max_failures(self, limit):
        for argument in self.document["services"][0]["steps"][1]["methods"][0]["arguments"]:
            if "max_failures" in argument:
                argument["max_failures"] = limit
        self._write_recipe()
        self.db.update_task(self.task_id, login_failure_limit=limit)

    def _factory(self, step):
        self.factory_calls.append(step)
        options = login.login_options(step)

        def proven(timeout):
            self.proof_calls.append((step, timeout))
            if self.proof_results is not None:
                index = min(self.proof_index, len(self.proof_results) - 1)
                result = self.proof_results[index]
                self.proof_index += 1
            else:
                result = self.proof_result
            if not result:
                return False
            success = self.db.login_succeeded(self.task_id, self.run_id)
            self.ctx.native_login_proven = True
            return success

        return options, proven

    def _execute_retry(self, step, parent_number):
        self.retry_calls.append((step, parent_number))
        if self.retry_error is not None and step.get("step") == self.retry_error_step:
            raise self.retry_error

    def test_verify_reloads_marker_proves_and_updates_evidence(self):
        self.recipe_path.write_text(
            self.recipe_path.read_text(encoding="utf-8").replace(
                "Account", "New Account"),
            encoding="utf-8")
        response = login_recovery.resume_login(
            self.ctx, self._hash(), "verify")
        assert response["verified"] is True
        assert response["mode"] == "verify"
        assert response["recipe_sha256"] == self._hash()
        assert self.factory_calls[0]["step"] == 2
        options = login.login_options(self.factory_calls[0])
        assert options["success"]["name"] == "New Account"
        assert self.proof_calls[0][1] == options["timeout_ms"]
        assert self.ctx.native_login_proven is True
        assert self.ctx._verified_login_resume["mode"] == "verify"
        assert self.db.get_run(self.run_id)["recipe_sha256"] == self._hash()
        assert self.db.get_run(self.run_id)["pause_reason"] == "login_failed"
        task = self.db.get_task(self.task_id)
        assert task["login_failures"] == 0
        assert task["login_pending_run_id"] is None

    def test_hash_mismatch_and_invalid_hash_stop_before_proof(self):
        with pytest.raises(ValueError, match="hash mismatch"):
            login_recovery.resume_login(self.ctx, "0" * 64, "verify")
        with pytest.raises(ValueError, match="lowercase hex"):
            login_recovery.resume_login(self.ctx, "ABC", "verify")
        assert self.factory_calls == []
        assert self.ctx._verified_login_resume is None
        assert self.db.get_run(self.run_id)["recipe_sha256"] is None

    def test_proof_failure_leaves_pause_and_snapshot_clear(self):
        self.proof_result = False
        with pytest.raises(ValueError, match="not proven"):
            login_recovery.resume_login(self.ctx, self._hash(), "verify")
        assert self.ctx._verified_login_resume is None
        assert self.db.get_run(self.run_id)["recipe_sha256"] is None
        assert self.db.get_run(self.run_id)["pause_reason"] == "login_failed"
        assert self.db.get_task(self.task_id)["login_failures"] == 1

    def test_evidence_update_failure_after_proof_clears_snapshot(self):
        with mock.patch.object(self.db, "update_run",
                               side_effect=RuntimeError("boom")):
            with pytest.raises(ValueError, match="evidence update"):
                login_recovery.resume_login(self.ctx, self._hash(), "verify")
        assert self.ctx._verified_login_resume is None
        assert self.db.get_run(self.run_id)["pause_reason"] == "login_failed"

    def test_service_and_single_phase_target_validation(self):
        self.ctx._pause_service_name = "other"
        with pytest.raises(ValueError, match="service"):
            login_recovery.resume_login(self.ctx, self._hash(), "verify")
        self.ctx._pause_service_name = "svc"
        multi = copy.deepcopy(self.document)
        login_step = multi["services"][0]["steps"][1]
        login_step["phases"] = []
        with mock.patch.object(login_recovery.recipes, "validate_recipe",
                               return_value=(True, None, multi)):
            with pytest.raises(ValueError, match="multi-phase"):
                login_recovery.resume_login(self.ctx, self._hash(), "verify")
        repeated = copy.deepcopy(self.document)
        repeated["services"][0]["steps"].append(
            copy.deepcopy(repeated["services"][0]["steps"][1]))
        with mock.patch.object(login_recovery.recipes, "validate_recipe",
                               return_value=(True, None, repeated)):
            with pytest.raises(ValueError, match="one phased login block"):
                login_recovery.resume_login(self.ctx, self._hash(), "verify")
        assert self.factory_calls == []

    def test_retry_mode_reason_and_factory_are_guarded(self):
        with pytest.raises(ValueError, match="mode"):
            login_recovery.resume_login(self.ctx, self._hash(), "other")
        self.ctx._pause_reason = "step_failed"
        with pytest.raises(ValueError, match="login_failed"):
            login_recovery.resume_login(self.ctx, self._hash(), "retry")
        self.ctx._pause_reason = "login_failed"
        self.ctx._login_proof_factory = None
        with pytest.raises(ValueError, match="proof or executor"):
            login_recovery.resume_login(self.ctx, self._hash(), "retry")
        assert self.factory_calls == []
        assert self.ctx._verified_login_resume is None


def test_retry_existing_session_skips_reservation_and_submit(self):
    response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is True
    assert response["submitted"] is False
    assert response["retry_used"] is False
    assert self.retry_calls == []
    assert self.db.get_task(self.task_id)["login_failures"] == 0


def test_retry_success_reserves_and_submits_once(self):
    self.proof_results = [False, False, False, True]
    response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is True
    assert response["submitted"] is True
    assert response["retry_used"] is True
    assert [step["step"] for step, _parent in self.retry_calls] == [3, 4, 5]
    assert self.retry_calls[-1][0]["methods"][-1]["method"] == "click"
    assert len(self.proof_calls) == 4
    assert self.ctx._verified_login_resume["submitted"] is True
    assert self.db.get_run(self.run_id)["recipe_sha256"] == self._hash()
    assert self.db.get_run(self.run_id)["pause_reason"] == "login_failed"
    task = self.db.get_task(self.task_id)
    assert task["login_failures"] == 0
    assert task["login_pending_run_id"] is None


def test_retry_prepare_failure_does_not_reserve(self):
    self.proof_results = [False, False]
    self.retry_error = RuntimeError("prep")
    self.retry_error_step = 3
    response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is False
    assert response["retry_used"] is True
    assert response["pause"] == "login_failed"
    assert [step["step"] for step, _parent in self.retry_calls] == [3]
    task = self.db.get_task(self.task_id)
    assert task["login_failures"] == 1
    assert task["login_pending_run_id"] is None
    assert self.ctx._verified_login_resume is None


def test_retry_hash_change_before_dispatch_settles_once(self):
    self._set_max_failures(3)
    self.proof_results = [False, False, False]
    original_reserve = self.db.reserve_login_attempt

    def reserve_and_change(*args, **kwargs):
        result = original_reserve(*args, **kwargs)
        self.recipe_path.write_text(
            self.recipe_path.read_text(encoding="utf-8") + "\n# changed\n",
            encoding="utf-8")
        return result

    self.db.reserve_login_attempt = reserve_and_change
    with mock.patch.object(login, "settle_attempt",
                           wraps=login.settle_attempt) as settle:
        response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is False
    assert response["retry_used"] is True
    assert "hash mismatch" in response["error"]
    assert settle.call_count == 1
    assert [step["step"] for step, _parent in self.retry_calls] == [3, 4]
    task = self.db.get_task(self.task_id)
    assert task["login_failures"] == 2
    assert task["login_pending_run_id"] is None


def test_retry_budget_refusal_raises_login_blocked(self):
    self.proof_results = [False, False]
    self.db.reserve_login_attempt(self.task_id, self.run_id, 2)
    self.db.settle_login_attempt(self.task_id, self.run_id)
    with pytest.raises(login_recovery.LoginBlocked) as caught:
        login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert caught.value.outcome == "login_blocked"
    assert caught.value.retry_used is True
    task = self.db.get_task(self.task_id)
    assert task["login_locked"] == 1
    assert self.retry_calls == []
    assert self.proof_calls == []
    assert len(self.factory_calls) == 1


def test_retry_submit_failure_settles_once_and_locks_further_retry(self):
    self._set_max_failures(3)
    self.proof_results = [False, False, False, False]
    self.retry_error = RuntimeError("submit")
    with mock.patch.object(login, "settle_attempt",
                           wraps=login.settle_attempt) as settle:
        response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
        assert response["verified"] is False
        assert response["retry_used"] is True
        assert settle.call_count == 1
        calls_before = len(self.retry_calls)
        with pytest.raises(login_recovery.RetryError, match="already used"):
            login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert len(self.retry_calls) == calls_before
    assert settle.call_count == 1
    task = self.db.get_task(self.task_id)
    assert task["login_failures"] == 2
    assert task["login_pending_run_id"] is None


def test_retry_interruption_does_not_settle(self):
    self._set_max_failures(3)
    self.proof_results = [False, False, False]
    self.retry_error = login_recovery.RunInterrupted("stop")
    with mock.patch.object(login, "settle_attempt") as settle:
        with pytest.raises(login_recovery.RunInterrupted):
            login_recovery.resume_login(self.ctx, self._hash(), "retry")
    settle.assert_not_called()
    assert self.db.get_task(self.task_id)["login_pending_run_id"] == self.run_id
    assert self.ctx._login_retry_used is True


def test_retry_proof_before_dispatch_skips_submit(self):
    self.proof_results = [False, False, True]
    response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is True
    assert response["submitted"] is False
    assert response["retry_used"] is True
    assert [step["step"] for step, _parent in self.retry_calls] == [3, 4]
    assert self.db.get_task(self.task_id)["login_failures"] == 0


class _RecoveryPacer:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def wait(self, kind, interval_ms, timeout_ms):
        self.calls.append((kind, interval_ms, timeout_ms))
        if self.error is not None:
            raise self.error


class _NoRecoveryPacer:
    def wait(self, *_args):
        raise AssertionError("pacing must be bypassed")


def test_verify_mode_bypasses_candidate_pacing(self):
    self.ctx.bourse_direct_candidate = object()
    self.ctx._request_pacer = _NoRecoveryPacer()
    response = login_recovery.resume_login(self.ctx, self._hash(), "verify")
    assert response["verified"] is True
    assert self.retry_calls == []


def test_retry_existing_session_bypasses_candidate_pacing(self):
    self.ctx.bourse_direct_candidate = object()
    self.ctx._request_pacer = _NoRecoveryPacer()
    response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is True
    assert response["submitted"] is False
    assert self.retry_calls == []


def test_retry_candidate_paces_only_the_submit(self):
    events = []
    original_executor = self.ctx._login_retry_executor

    def executor(step, parent):
        events.append(step["step"])
        return original_executor(step, parent)

    class Pacer:
        def wait(self, kind, interval_ms, timeout_ms):
            events.append("pace")
            assert kind == "login"
            assert interval_ms == 60_000

    self.ctx._login_retry_executor = executor
    self.ctx.bourse_direct_candidate = object()
    self.ctx._request_pacer = Pacer()
    self.proof_results = [False, False, False, True]
    response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is True
    assert response["submitted"] is True
    assert events == [3, 4, "pace", 5]


def test_retry_pacing_deadline_settles_without_submit(self):
    self._set_max_failures(3)
    pacer = _RecoveryPacer(pacing.RequestPacingTimeout())
    self.ctx.bourse_direct_candidate = object()
    self.ctx._request_pacer = pacer
    self.proof_results = [False, False, False]
    response = login_recovery.resume_login(self.ctx, self._hash(), "retry")
    assert response["verified"] is False
    assert [step["step"] for step, _parent in self.retry_calls] == [3, 4]
    assert len(pacer.calls) == 1
    task = self.db.get_task(self.task_id)
    assert task["login_pending_run_id"] is None
    assert task["login_failures"] == 1


@pytest.fixture
def self():
    case = TestLoginRecovery()
    case.setup_method()
    yield case
    case.teardown_method()
