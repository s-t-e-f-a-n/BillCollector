"""Issue #20: isolated durable budget, entry guards and real loopback submits."""

import asyncio
import copy
import fcntl
import hashlib
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest import mock

import pytest
import yaml
from playwright.sync_api import sync_playwright

from billcollector import config, pacing, pause, runner  # noqa: E402
from billcollector.control import ControlClient, ControlError  # noqa: E402
from billcollector.db import Database, SCHEMA  # noqa: E402
from billcollector.interrupt import RunInterrupted
from billcollector.login import (
    is_login, login_options, recipe_uses_login, settle_attempt, validate_login_recipe)
from billcollector.orchestrator import Orchestrator
from billcollector.recipes import validate_recipe

pytestmark = pytest.mark.usefixtures('local_portal_policy')


@pytest.fixture(autouse=True)
def no_notification_network(monkeypatch):
    """A missing notification mock must fail locally, never contact ntfy."""
    def refuse(*args, **kwargs):
        raise AssertionError("Notification transport must be mocked in login tests")

    monkeypatch.setattr("billcollector.notify.requests.post", refuse)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "login.db")
    database.set_setting("ntfy_topic", "")
    yield database
    database.close()


def task_run(db, limit=2):
    task = db.create_task("mock", "synthetic", enabled=True, cron="0 0 * * *")
    run = db.create_run(task)
    db.update_task(task, login_failure_limit=limit)
    return task, run


def goto_step():
    return {"step": 1, "methods": [
        {"method": "goto", "arguments": [{"url": "http://x/"}]}]}


def login_step():
    return {
        "step": 2,
        "methods": [{"method": "login", "arguments": [
            {"success": {"selector": "#account"}}, {"timeout_ms": 500},
            {"session_timeout_ms": 1000}]}],
        "steps": [{"step": 21, "methods": [
            {"method": "locator", "arguments": [{"selector": "#password"}]},
            {"method": "fill", "arguments": [{"value": "synthetic-password"}]}]}],
        "submit": {"step": 22, "methods": [
            {"method": "locator", "arguments": [{"selector": "#submit"}]},
            {"method": "click"}]},
    }


def test_migrate_old_database_twice_preserves_data(tmp_path):
    path = tmp_path / "old.db"
    old_schema = "\n".join(line for line in SCHEMA.splitlines() if "login_" not in line)
    with sqlite3.connect(path) as conn:
        conn.executescript(old_schema)
        conn.execute("INSERT INTO Task(service,user,enabled) VALUES ('old','user',1)")
    for _ in range(2):
        with_db = Database(path)
        task = with_db.get_task(1)
        assert task["service"] == "old"
        assert task["enabled"] == 1
        assert task["login_failures"] == task["login_locked"] == 0
        assert task["login_pending_run_id"] is None
        with_db.close()


def test_durable_crash_budget_one_attempt_clear_and_success(db):
    task, run = task_run(db)
    assert db.reserve_login_attempt(task, run, 2)
    assert not db.claim_task_run(task)  # pending survives admission, even if idle
    assert not settle_attempt(db, task, run)
    assert not db.settle_login_attempt(task, run)  # idempotent
    second = db.create_run(task)
    assert db.reserve_login_attempt(task, second, 2)
    path = db.path
    other = Database(path)
    assert settle_attempt(other, task, second)
    assert not other.claim_task_run(task)
    third = other.create_run(task)
    assert not other.reserve_login_attempt(task, third, 2)
    assert other.clear_login_lock(task)
    assert other.get_task(task)["login_failures"] == 1
    assert other.get_task(task)["enabled"] == 1
    assert other.reserve_login_attempt(task, third, 2)
    other.login_succeeded(task, third)
    assert other.get_task(task)["login_failures"] == 0
    assert other.get_task(task)["login_pending_run_id"] is None
    other.close()


def test_clear_requires_idle_locked_task_without_pending_submission(db):
    task, run = task_run(db, 1)
    assert not db.clear_login_lock(task)
    assert db.reserve_login_attempt(task, run, 1)
    db.update_task(task, login_locked=1)
    assert not db.clear_login_lock(task)
    settle_attempt(db, task, run)
    db.set_task_status(task, "waiting")
    assert not db.clear_login_lock(task)
    db.set_task_status(task, "idle")
    assert db.clear_login_lock(task)


def test_concurrent_connections_can_reserve_only_one_attempt(db):
    task, run = task_run(db)

    def reserve(_):
        connection = Database(db.path)
        try:
            return connection.reserve_login_attempt(task, run, 2)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, range(2))) == [False, True]
    assert db.get_task(task)["login_failures"] == 1


def test_orphan_cleanup_consumes_pending_and_keeps_lock(db):
    task, run = task_run(db, 1)
    assert db.reserve_login_attempt(task, run, 1)
    db.set_task_status(task, "running")
    assert Orchestrator(db).cleanup_orphans() == 1
    assert db.get_task(task)["status"] == "idle"
    assert db.get_task(task)["login_locked"] == 1
    assert not db.claim_task_run(task)


def test_monitor_finalization_cannot_remove_login_lock(db):
    task, run = task_run(db, 1)
    db.update_run(run, pid=12345)
    assert db.reserve_login_attempt(task, run, 1)
    Orchestrator(db)._finalize_run(task, 12345, -9, [])
    assert db.get_task(task)["login_locked"] == 1
    assert db.get_run(run)["result"] == "interrupted"


async def test_blocked_manual_and_scheduled_admission_never_spawns(db):
    task, _ = task_run(db)
    db.update_task(task, login_locked=1)
    orchestrator = Orchestrator(db)
    with mock.patch.object(orchestrator, "_spawn") as spawn:
        assert await orchestrator.start_run(task) is None
        assert await orchestrator.start_run(task) is None
    spawn.assert_not_called()
    assert db.list_runs(task)[0]["pid"] is None


def test_blocked_direct_runner_stops_before_recipe_vault_or_display(db, monkeypatch):
    task, _ = task_run(db)
    db.update_task(task, login_locked=1)
    monkeypatch.setattr(config, "DB_FILE", db.path)
    with mock.patch.object(runner, "_install_signal_handlers"), \
            mock.patch.object(runner, "load_recipe") as recipe, \
            mock.patch.object(runner, "_vault_preflight") as vault, \
            mock.patch.object(runner.display, "allocate_display") as display:
        assert runner.run_task(task) == 1
    recipe.assert_not_called()
    vault.assert_not_called()
    display.assert_not_called()


@pytest.mark.parametrize("mutation", ["graceful", "nested", "prepare_click", "double_submit",
                                      "missing_proof", "negative_limit", "two_logins"])
def test_invalid_contract_rejected_by_runtime_and_ui(mutation):
    step = login_step()
    if mutation == "graceful":
        step["graceful"] = True
    elif mutation == "nested":
        step = {"step": 1, "methods": [{"method": "expect_download"}], "steps": [step]}
    elif mutation == "prepare_click":
        step["steps"][0]["methods"][-1] = {"method": "click"}
    elif mutation == "double_submit":
        step["submit"]["methods"].append({"method": "click"})
    elif mutation == "missing_proof":
        step["methods"][0]["arguments"] = []
    elif mutation == "negative_limit":
        step["methods"][0]["arguments"].append({"max_failures": -1})
    recipe = {"services": [{"serviceName": "mock", "steps": [step]}]}
    if mutation == "two_logins":
        recipe["services"][0]["steps"].append(copy.deepcopy(step))
    with pytest.raises(ValueError):
        validate_login_recipe(recipe)
    assert not validate_recipe(yaml.safe_dump(recipe))[0]


def test_valid_contract_accepted():
    recipe = {"services": [{"serviceName": "mock", "steps": [goto_step(), login_step()]}]}
    validate_login_recipe(recipe)
    assert validate_recipe(yaml.safe_dump(recipe))[0]
    assert login_options(login_step())["max_failures"] == 2


def test_recipe_uses_login_flags_a_top_level_login_step():
    # The phased login block (a top-level standalone step) is the
    # protection signal the dashboard's Login column reports.
    assert recipe_uses_login(
        {"services": [{"serviceName": "mock", "steps": [
            {"step": 1, "methods": [{"method": "goto",
                                     "arguments": [{"url": "http://x/"}]}]},
            login_step(),
        ]}]}) is True
    # The same document without the login block is not protected.
    assert recipe_uses_login(
        {"services": [{"serviceName": "mock", "steps": [
            {"step": 1, "methods": [{"method": "goto",
                                     "arguments": [{"url": "http://x/"}]}]},
        ]}]}) is False
    assert recipe_uses_login({"services": []}) is False
    assert recipe_uses_login({}) is False


def test_recipe_uses_login_ignores_nested_login_blocks():
    # Validation forbids a nested login block, but the display-side read
    # only reports on top-level steps (a nested block is a broken
    # recipe, not a protection signal).
    assert recipe_uses_login(
        {"services": [{"serviceName": "mock", "steps": [
            {"step": 1, "methods": [{"method": "expect_download"}],
             "steps": [login_step()]},
        ]}]}) is False


def test_recipe_uses_login_tolerates_malformed_documents():
    # A display-side read (the dashboard's column, not the validated
    # document): never raises on an unparsable document, degrades to
    # the legacy answer instead of blanking the column.
    assert recipe_uses_login(None) is False
    assert recipe_uses_login(["not", "a", "dict"]) is False
    assert recipe_uses_login({"services": ["not-a-dict", 42]}) is False
    assert recipe_uses_login({"services": [
        {"serviceName": "mock", "steps": ["not-a-dict", None]}]}) is False


@pytest.fixture
def portal():
    state = SimpleNamespace(submissions=0, success=False, accept_submissions=False)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            body = ("<div id='account'>Account</div>" if state.success else
                    "<form method='post'><input id='password' name='password' type='password'>"
                    "<button id='submit'>Sign in</button></form>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self):
            state.submissions += 1
            if state.accept_submissions:
                state.success = True
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def browser_ctx(db, portal):
    task, run = task_run(db)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", lambda route: route.continue_()
                   if urlsplit(route.request.url).hostname == "127.0.0.1" else route.abort())
        page.goto(portal.url)
        context = SimpleNamespace(db=db, task=db.get_task(task), run_id=run, page=page,
                                  debug=False, bcs=SimpleNamespace(page=page, service="mock"))
        yield context
        browser.close()


def test_real_browser_failure_pause_resume_never_resubmits(browser_ctx, portal):
    ctx = browser_ctx
    pauses = []

    def pause(*_):
        pauses.append(portal.submissions)
        if len(pauses) == 2:
            portal.success = True  # simulate operator completing authentication
            ctx.page.goto(portal.url)
        return "resume"

    with mock.patch.object(runner, "pause_loop", side_effect=pause):
        runner._execute_login(ctx, login_step())
    assert pauses == [1, 1]
    assert portal.submissions == 1
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0


def test_verified_login_resume_outcome_does_not_replay(browser_ctx, portal):
    ctx = browser_ctx

    def pause(*_args, **_kwargs):
        ctx._verified_login_resume = {
            "step": login_step(),
            "recipe_sha256": "snapshot",
        }
        return "resume"

    with mock.patch.object(runner, "pause_loop", side_effect=pause):
        runner._execute_login(ctx, login_step())
    assert portal.submissions == 1
    assert ctx._verified_login_resume is None


def test_resume_login_socket_verifies_reloaded_marker_without_replay(
        browser_ctx, portal, tmp_path, monkeypatch):
    ctx = browser_ctx
    recipe_path = tmp_path / "recipe-pw__mock.yaml"
    recipe_path.write_text(yaml.safe_dump({
        "services": [{"serviceName": "mock",
                      "steps": [goto_step(), login_step()]}],
    }), encoding="utf-8")
    ctx.db.update_task(ctx.task["id"], recipe_file=str(recipe_path))
    ctx.task = ctx.db.get_task(ctx.task["id"])
    ctx.pause_count = 0
    expected_hash = hashlib.sha256(recipe_path.read_bytes()).hexdigest()
    real_locator_for = runner._locator_for

    class ReloadingLocator:
        def __init__(self, locator):
            self._locator = locator

        def wait_for(self, *args, **kwargs):
            if portal.success:
                ctx.page.goto(portal.url)
            return self._locator.wait_for(*args, **kwargs)

        def is_visible(self):
            if portal.success:
                ctx.page.goto(portal.url)
            return self._locator.is_visible()

    def locator_for(page, until):
        return ReloadingLocator(real_locator_for(page, until))

    monkeypatch.setattr(runner, "_locator_for", locator_for)
    outcome = {}

    def client():
        try:
            sock_path = pause.control_sock_path(ctx.run_id)
            deadline = time.time() + 15
            while not sock_path.exists() and time.time() < deadline:
                time.sleep(0.02)
            if not sock_path.exists():
                raise AssertionError("login pause socket did not open")
            portal.success = True
            outcome["response"] = ControlClient(sock_path).request(
                "resume_login",
                expected_recipe_sha256=expected_hash,
                mode="verify",
            )
        except Exception as error:
            outcome["error"] = error

    thread = threading.Thread(target=client)
    thread.start()
    try:
        runner._execute_login(ctx, login_step(), service_name="mock")
    finally:
        thread.join(timeout=10)
        if thread.is_alive():
            try:
                ControlClient(pause.control_sock_path(ctx.run_id)).request("cancel")
            except Exception:
                pass
            thread.join(timeout=5)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["response"]["verified"] is True
    assert outcome["response"]["mode"] == "verify"
    assert portal.submissions == 1
    assert ctx._verified_login_resume is None
    assert ctx.db.get_run(ctx.run_id)["recipe_sha256"] == expected_hash
    assert ctx.db.get_run(ctx.run_id)["pause_reason"] == "login_failed"
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0


def test_retry_socket_submits_once_and_proves_final_session(
        browser_ctx, portal, tmp_path, monkeypatch):
    ctx = browser_ctx
    recipe_path = tmp_path / "recipe-pw__mock.yaml"
    recipe_path.write_text(yaml.safe_dump({
        "services": [{"serviceName": "mock",
                      "steps": [goto_step(), login_step()]}],
    }), encoding="utf-8")
    ctx.db.update_task(ctx.task["id"], recipe_file=str(recipe_path))
    ctx.task = ctx.db.get_task(ctx.task["id"])
    ctx.pause_count = 0
    expected_hash = hashlib.sha256(recipe_path.read_bytes()).hexdigest()
    flags = {"retry": False, "submitted": False}
    real_locator_for = runner._locator_for
    real_execute_step = runner._execute_step

    class ReloadingLocator:
        def __init__(self, locator):
            self._locator = locator

        def _reload(self):
            if flags["retry"] and flags["submitted"] and portal.success:
                ctx.page.goto(portal.url)

        def wait_for(self, *args, **kwargs):
            self._reload()
            return self._locator.wait_for(*args, **kwargs)

        def is_visible(self):
            self._reload()
            return self._locator.is_visible()

    def locator_for(page, until):
        return ReloadingLocator(real_locator_for(page, until))

    def execute_step(exec_ctx, step, *args, **kwargs):
        result = real_execute_step(exec_ctx, step, *args, **kwargs)
        if flags["retry"] and any(
                entry.get("method") == "click"
                for entry in step.get("methods") or []
                if isinstance(entry, dict)):
            flags["submitted"] = True
        return result

    monkeypatch.setattr(runner, "_locator_for", locator_for)
    monkeypatch.setattr(runner, "_execute_step", execute_step)
    outcome = {}

    def client():
        try:
            sock_path = pause.control_sock_path(ctx.run_id)
            deadline = time.time() + 15
            while not sock_path.exists() and time.time() < deadline:
                time.sleep(0.02)
            if not sock_path.exists():
                raise AssertionError("login pause socket did not open")
            flags["retry"] = True
            portal.success = True
            outcome["response"] = ControlClient(sock_path).request(
                "resume_login",
                expected_recipe_sha256=expected_hash,
                mode="retry",
            )
        except Exception as error:
            outcome["error"] = error

    thread = threading.Thread(target=client)
    thread.start()
    try:
        runner._execute_login(ctx, login_step(), service_name="mock")
    finally:
        thread.join(timeout=10)
        if thread.is_alive():
            try:
                ControlClient(pause.control_sock_path(ctx.run_id)).request("cancel")
            except Exception:
                pass
            thread.join(timeout=5)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    response = outcome["response"]
    assert response["verified"] is True
    assert response["submitted"] is True
    assert response["retry_used"] is True
    assert portal.submissions == 2
    assert ctx._verified_login_resume is None
    assert ctx.db.get_run(ctx.run_id)["recipe_sha256"] == expected_hash
    assert ctx.db.get_run(ctx.run_id)["pause_reason"] == "login_failed"
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0


def test_retry_budget_refusal_aborts_run_with_login_blocked(
        browser_ctx, portal, tmp_path):
    ctx = browser_ctx
    recipe_path = tmp_path / "recipe-pw__mock.yaml"
    recipe_path.write_text(yaml.safe_dump({
        "services": [{"serviceName": "mock",
                      "steps": [goto_step(), login_step()]}],
    }), encoding="utf-8")
    ctx.db.update_task(ctx.task["id"], recipe_file=str(recipe_path))
    ctx.task = ctx.db.get_task(ctx.task["id"])
    ctx.pause_count = 0
    expected_hash = hashlib.sha256(recipe_path.read_bytes()).hexdigest()
    outcome = {}

    def client():
        try:
            sock_path = pause.control_sock_path(ctx.run_id)
            deadline = time.time() + 15
            while not sock_path.exists() and time.time() < deadline:
                time.sleep(0.02)
            if not sock_path.exists():
                raise AssertionError("login pause socket did not open")
            ctx.db.reserve_login_attempt(ctx.task["id"], ctx.run_id, 2)
            ctx.db.settle_login_attempt(ctx.task["id"], ctx.run_id)
            try:
                ControlClient(sock_path).request(
                    "resume_login",
                    expected_recipe_sha256=expected_hash,
                    mode="retry",
                )
                outcome["error"] = AssertionError("retry unexpectedly succeeded")
            except ControlError as error:
                outcome["response"] = error.response
        except Exception as error:
            outcome["error"] = error

    thread = threading.Thread(target=client)
    thread.start()
    try:
        runner._execute_login(ctx, login_step(), service_name="mock")
        outcome["error"] = AssertionError("retry did not abort")
    except runner.PauseOutcomeAbort as error:
        outcome["outcome"] = error.outcome
    finally:
        thread.join(timeout=10)
        if thread.is_alive():
            try:
                ControlClient(pause.control_sock_path(ctx.run_id)).request("cancel")
            except Exception:
                pass
            thread.join(timeout=5)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["outcome"] == "login_blocked"
    assert outcome["response"]["outcome"] == "login_blocked"
    assert outcome["response"]["retry_used"] is True
    assert portal.submissions == 1
    task = ctx.db.get_task(ctx.task["id"])
    assert task["login_locked"] == 1


def test_real_browser_threshold_blocks_and_clear_grants_one_attempt(browser_ctx, portal):
    ctx = browser_ctx
    with mock.patch.object(runner, "pause_loop", return_value="timeout"):
        with pytest.raises(runner.PauseOutcomeAbort):
            runner._execute_login(ctx, login_step())
    assert portal.submissions == 1
    with mock.patch("billcollector.notify.notify_login_locked") as notify:
        with pytest.raises(runner.StepAbortError):
            runner._execute_login(ctx, login_step())
        notify.assert_called_once()
    assert portal.submissions == 2
    assert ctx.db.get_task(ctx.task["id"])["login_locked"] == 1
    assert ctx.db.clear_login_lock(ctx.task["id"])
    with pytest.raises(runner.StepAbortError):
        runner._execute_login(ctx, login_step())
    assert portal.submissions == 3
    assert ctx.db.get_task(ctx.task["id"])["login_locked"] == 1


def test_real_browser_existing_session_skips_and_resets(browser_ctx, portal):
    portal.success = True
    browser_ctx.page.goto(portal.url)
    browser_ctx.page.locator("#account").wait_for(state="visible")
    browser_ctx.db.update_task(browser_ctx.task["id"], login_failures=1)
    runner._execute_login(browser_ctx, login_step())
    assert portal.submissions == 0
    assert browser_ctx.db.get_task(browser_ctx.task["id"])["login_failures"] == 0


# --- Buhl recipe: C7 conversion (no-resubmit, persistent budget) ---

# Frozen copy of the buhl recipe: since the built-in slimming (Community
# Recipe Library phase 1) the live recipe lives in the official
# billcollector-recipes catalog; the tests exercise the C7-converted login
# block from this copy so the suite does not depend on the repo tree.
BUHL_RECIPE = """$schema: recipe-pw-schema.yaml
services:
- serviceName: buhl
  description: ''
  steps:
  - step: 1
    description: ''
    methods:
    - method: goto
      arguments:
      - url: "https://www.buhl.de/mein-buhlkonto/?buhlparam=1010101"
  - step: 2
    description: ''
    graceful: true
    methods:
    - method: get_by_label
      arguments:
      - text: "Nur technisch notwendige"
    - method: click
  - step: 3
    description: Log in with the vault credentials.
    methods:
    - method: login
      arguments:
      - success:
          role: "link"
          name: "Abmelden"
    steps:
    - step: 4
      description: Fill E-Mail-Adresse for the login.
      methods:
      - method: get_by_role
        arguments:
        - role: "textbox"
        - name: "E-Mail-Adresse"
      - method: fill
        arguments:
        - value: "{{USERNAME}}"
    - step: 5
      description: Fill Passwort for the login.
      methods:
      - method: get_by_role
        arguments:
        - role: "textbox"
        - name: "Passwort"
      - method: fill
        arguments:
        - value: "{{PASSWORD}}"
    submit:
      step: 6
      description: Submit the login form.
      methods:
      - method: get_by_role
        arguments:
        - role: "button"
        - name: "Anmelden"
      - method: click
  - step: 7
    description: ''
    methods:
    - method: goto
      arguments:
      - url: "https://www.buhl.de/kundencenter/dokumente"
  - step: 8
    description: ''
    methods:
    - method: expect_download
    steps:
    - step: 9
      description: ''
      methods:
      - method: get_by_label
        arguments:
        - text: "WISO Steuer 2025 herunterladen"
      - method: click
  - step: 10
    description: ''
    methods:
    - method: close
"""


def test_buhl_recipe_is_single_phase_protected():
    # The buhl recipe (C7 conversion) opts into the phased login method: one
    # phase, the live-verified logout-link marker, the two credential fills
    # as preparations and the Anmelden click as submit.
    ok, error, data = validate_recipe(BUHL_RECIPE)
    assert ok, error
    validate_login_recipe(data)
    logins = [step for step in data["services"][0]["steps"] if is_login(step)]
    assert len(logins) == 1
    options = login_options(copy.deepcopy(logins[0]))
    assert options["success"] == {"role": "link", "name": "Abmelden"}
    assert len(options["phases"]) == 1
    phase = options["phases"][0]
    fills = [preparation["methods"][-1]["arguments"][0]["value"]
             for preparation in phase["steps"]]
    assert fills == ["{{USERNAME}}", "{{PASSWORD}}"]
    assert phase["submit"]["methods"][-1] == {"method": "click"}
    assert phase["submit"]["methods"][0]["arguments"] == [
        {"role": "button"}, {"name": "Anmelden"}]


def buhl_login_step():
    """The buhl login block (the document's own locators) with short test
    timeouts so the suite stays fast."""
    ok, error, data = validate_recipe(BUHL_RECIPE)
    assert ok, error
    step = next(s for s in data["services"][0]["steps"] if is_login(s))
    step = copy.deepcopy(step)
    step["methods"][0]["arguments"].extend(
        [{"timeout_ms": 500}, {"session_timeout_ms": 1000}])
    return step


@pytest.fixture
def buhl_portal():
    """A buhl-shaped portal: labeled E-Mail-Adresse/Passwort textboxes,
    the Anmelden submit, and the logout link only after success."""
    state = SimpleNamespace(submissions=0, success=False, accept_submissions=False)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            body = ("<a id='logout' href='#'>Abmelden</a>" if state.success else
                    "<form method='post'>"
                    "<input id='email' name='email' type='text' "
                    "aria-label='E-Mail-Adresse'>"
                    "<input id='password' name='password' type='password' "
                    "aria-label='Passwort'>"
                    "<button id='submit' type='submit'>Anmelden</button></form>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self):
            state.submissions += 1
            if state.accept_submissions:
                state.success = True
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def buhl_ctx(db, buhl_portal):
    task = db.create_task("buhl", "synthetic", enabled=True, cron="0 0 * * *")
    db.update_task(task, login_failure_limit=2)
    run = db.create_run(task)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", lambda route: route.continue_()
                   if urlsplit(route.request.url).hostname == "127.0.0.1"
                   else route.abort())
        page.goto(buhl_portal.url)
        context = SimpleNamespace(db=db, task=db.get_task(task), run_id=run,
                                  page=page, debug=False,
                                  bcs=SimpleNamespace(page=page, service="buhl",
                                                      usr="synthetic-user",
                                                      pwd="synthetic-password"))
        yield context
        browser.close()


def test_buhl_failure_pause_resume_never_resubmits(buhl_ctx, buhl_portal):
    ctx = buhl_ctx
    pauses = []

    def pause(*_):
        pauses.append(buhl_portal.submissions)
        if len(pauses) == 2:
            buhl_portal.success = True  # simulate operator completing authentication
            ctx.page.goto(buhl_portal.url)
        return "resume"

    with mock.patch.object(runner, "pause_loop", side_effect=pause):
        runner._execute_login(ctx, buhl_login_step())
    assert pauses == [1, 1]
    assert buhl_portal.submissions == 1
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0


def test_buhl_threshold_blocks_and_clear_grants_one_attempt(buhl_ctx, buhl_portal):
    ctx = buhl_ctx
    with mock.patch.object(runner, "pause_loop", return_value="timeout"):
        with pytest.raises(runner.PauseOutcomeAbort):
            runner._execute_login(ctx, buhl_login_step())
    assert buhl_portal.submissions == 1
    with mock.patch("billcollector.notify.notify_login_locked") as notify:
        with pytest.raises(runner.StepAbortError):
            runner._execute_login(ctx, buhl_login_step())
        notify.assert_called_once()
    assert buhl_portal.submissions == 2
    assert ctx.db.get_task(ctx.task["id"])["login_locked"] == 1
    assert ctx.db.clear_login_lock(ctx.task["id"])
    with pytest.raises(runner.StepAbortError):
        runner._execute_login(ctx, buhl_login_step())
    assert buhl_portal.submissions == 3
    assert ctx.db.get_task(ctx.task["id"])["login_locked"] == 1


def test_interruption_after_reservation_remains_durable(browser_ctx):
    step = login_step()
    step["steps"] = []
    with mock.patch.object(runner, "_execute_step", side_effect=RunInterrupted("test")):
        with pytest.raises(RunInterrupted):
            runner._execute_login(browser_ctx, step)
    task = browser_ctx.db.get_task(browser_ctx.task["id"])
    assert task["login_failures"] == 1
    assert task["login_pending_run_id"] == browser_ctx.run_id


def test_prepare_failure_never_consumes_attempt(browser_ctx, portal):
    with mock.patch.object(runner, "_execute_step", side_effect=runner.StepAbortError("test")):
        with pytest.raises(runner.StepAbortError):
            runner._execute_login(browser_ctx, login_step())
    assert portal.submissions == 0
    assert browser_ctx.db.get_task(browser_ctx.task["id"])["login_failures"] == 0


def test_external_socket_transport_is_denied():
    with socket.socket() as connection, pytest.raises(AssertionError, match="loopback"):
        connection.connect(("192.0.2.1", 443))


def test_concurrent_direct_entry_stops_before_task_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    directory = tmp_path / "task-locks"
    directory.mkdir()
    with (directory / "task-7.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with mock.patch.object(runner, "_run_task") as execute:
            assert runner.run_task(7) == 1
            execute.assert_not_called()
    with mock.patch.object(runner, "_run_task", return_value=0) as execute:
        assert runner.run_task(7) == 0
        execute.assert_called_once_with(7, False)


def test_rejected_contender_cannot_release_active_task(db):
    task, run = task_run(db)
    db.set_task_status(task, "running")
    Orchestrator(db)._finalize_run(task, 98765, 1, [])
    assert db.get_task(task)["status"] == "running"
    db.update_run(run, result="interrupted")
    db.release_task_run(task)
    assert db.get_task(task)["status"] == "idle"


def test_foreign_or_completed_run_cannot_reset_budget(db):
    task, run = task_run(db)
    other_task = db.create_task("other", "synthetic")
    foreign = db.create_run(other_task)
    db.reserve_login_attempt(task, run, 2)
    assert not db.login_succeeded(task, foreign)
    db.update_run(run, result="failure")
    assert not db.login_succeeded(task, run)
    assert db.get_task(task)["login_failures"] == 1


def test_limit_cannot_increase_to_bypass_clear_budget(db):
    task, run = task_run(db)
    assert db.reserve_login_attempt(task, run, 2)
    settle_attempt(db, task, run)
    second = db.create_run(task)
    assert db.reserve_login_attempt(task, second, 9)
    assert db.get_task(task)["login_failure_limit"] == 2
    assert settle_attempt(db, task, second)
    assert db.clear_login_lock(task)
    third = db.create_run(task)
    assert db.reserve_login_attempt(task, third, 9)
    assert settle_attempt(db, task, third)


def test_notification_is_mocked_and_sent_once_per_block(db):
    task, run = task_run(db)
    db.set_setting("ntfy_topic", "synthetic-test-only")
    assert db.reserve_login_attempt(task, run, 1)
    with mock.patch("billcollector.notify.requests.post",
                    return_value=SimpleNamespace(status_code=200)) as post:
        assert settle_attempt(db, task, run)
        assert settle_attempt(db, task, run)
    post.assert_called_once()
    assert "blocked after 1" in post.call_args.kwargs["data"].decode()


@pytest.mark.parametrize("base", ["", "https://synthetic.invalid/ui/"])
def test_login_notification_links_require_a_base_url(db, base):
    task, run = task_run(db, 1)
    db.set_setting("ntfy_topic", "synthetic-test-only")
    db.set_setting("ui_base_url", base)
    assert db.reserve_login_attempt(task, run, 1)
    with mock.patch("billcollector.notify.requests.post",
                    return_value=SimpleNamespace(status_code=200)) as post:
        settle_attempt(db, task, run)
    message = post.call_args.kwargs["data"].decode()
    if base:
        assert message.endswith(f"\n{base.rstrip('/')}/tasks/{task}")
    else:
        assert "\n" not in message
        assert "/tasks/" not in message


@pytest.mark.parametrize("path", ["finalize", "orphan", "terminal_orphan", "shutdown"])
async def test_slow_login_notification_keeps_daemon_loop_responsive(db, path):
    task, run = task_run(db, 1)
    db.set_setting("ntfy_topic", "synthetic-test-only")
    assert db.reserve_login_attempt(task, run, 1)
    orch = Orchestrator(db)
    finished = threading.Event()
    worker_threads = []
    loop_thread = threading.get_ident()

    def slow_post(*args, **kwargs):
        worker_threads.append(threading.get_ident())
        time.sleep(0.3)
        finished.set()
        return SimpleNamespace(status_code=200)

    heartbeat = asyncio.Event()
    asyncio.get_running_loop().call_later(0.01, heartbeat.set)
    shutdown = None
    with mock.patch("billcollector.notify.requests.post", side_effect=slow_post) as post:
        try:
            if path == "finalize":
                db.update_run(run, pid=12345)
                orch._finalize_run(task, 12345, -9, [])
            elif path == "shutdown":
                db.update_run(run, pid=12345)
                orch._processes[task] = SimpleNamespace(
                    pid=12345, returncode=-9, wait=mock.AsyncMock(return_value=-9))
                shutdown = asyncio.create_task(orch.shutdown())
            else:
                if path == "terminal_orphan":
                    db.update_run(run, result="failure")
                orch.cleanup_orphans()
            await asyncio.wait_for(heartbeat.wait(), timeout=2)
            assert not finished.is_set(), "HTTP transport blocked the event loop"
            assert db.get_task(task)["login_locked"] == 1
            assert db.get_task(task)["login_pending_run_id"] is None
        finally:
            if shutdown is not None:
                await shutdown
            else:
                await orch.shutdown()
        # The finalize and orphan paths also send the terminal run
        # notification (issue #49) alongside the login lock one.
        expected_posts = 2 if path in ("finalize", "orphan") else 1
        assert finished.is_set()
        assert len(worker_threads) == expected_posts
        assert all(t != loop_thread for t in worker_threads)
        assert post.call_count == expected_posts
        assert not orch._notifications


def test_submission_exception_never_replays_and_consumes_budget(browser_ctx):
    step = login_step()
    step["steps"] = []
    with mock.patch.object(runner, "_execute_step", side_effect=RuntimeError("synthetic")) as submit, \
            mock.patch.object(runner, "pause_loop", return_value="cancel"):
        with pytest.raises(runner.PauseOutcomeAbort):
            runner._execute_login(browser_ctx, step)
    submit.assert_called_once()
    assert browser_ctx.db.get_task(browser_ctx.task["id"])["login_failures"] == 1
    assert browser_ctx.db.get_task(browser_ctx.task["id"])["login_pending_run_id"] is None


@pytest.mark.parametrize("terminal", ["click", "press"])
def test_dispatcher_runs_login_and_continues_only_after_success(browser_ctx, portal, terminal):
    ctx = browser_ctx
    ctx.context = ctx.page.context
    ctx.bcs.usr = "synthetic"
    ctx.files_downloaded = []
    portal.accept_submissions = True
    after_login = {"step": 3, "methods": [{"method": "locator",
                                            "arguments": [{"selector": "#account"}]}]}
    step = login_step()
    if terminal == "press":
        step["submit"]["methods"][-1] = {"method": "press", "arguments": [{"key": "Enter"}]}
    recipe = {"services": [{"serviceName": "mock", "steps": [step, after_login]}]}
    with mock.patch.object(runner, "sync_playwright", return_value=nullcontext(None)), \
            mock.patch.object(runner, "_launch_browser"), \
            mock.patch.object(runner, "pause_loop") as pause:
        _, aborted, outcome = runner._run_recipe(ctx, recipe)
    assert not aborted and outcome is None
    pause.assert_not_called()
    assert portal.submissions == 1
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0
    assert any(row["step_number"] == 3 for row in ctx.db.list_page_status(ctx.run_id))


def test_process_crash_after_reservation_recovers_without_replay(db):
    task, run = task_run(db)
    script = (
        "import os,sys; from billcollector.db import Database; "
        "db=Database(sys.argv[1]); "
        "assert db.reserve_login_attempt(int(sys.argv[2]),int(sys.argv[3]),1); "
        "os._exit(9)"
    )
    process = subprocess.run([sys.executable, "-c", script, db.path, str(task), str(run)],
                             cwd=str(config.APP_DIR), check=False)
    assert process.returncode == 9
    assert db.get_task(task)["login_pending_run_id"] == run
    Orchestrator(db).cleanup_orphans()
    assert db.get_task(task)["login_failures"] == 1
    assert db.get_task(task)["login_locked"] == 1
    assert not db.claim_task_run(task)


def test_crash_between_finalization_and_settlement_recovers(db):
    task, run = task_run(db)
    db.reserve_login_attempt(task, run, 1)
    db.set_task_status(task, "running")
    db.update_run(run, result="failure")
    assert Orchestrator(db).cleanup_orphans() == 0
    recovered = db.get_task(task)
    assert recovered["login_pending_run_id"] is None
    assert recovered["login_locked"] == 1
    assert recovered["status"] == "idle"
    assert db.clear_login_lock(task)


def phased_login_step():
    step = login_step()
    first = {"steps": step.pop("steps"), "submit": step.pop("submit"),
             "success": {"selector": "#otp"}}
    second = copy.deepcopy(first)
    second["success"] = {"selector": "#account"}
    second["steps"][0]["methods"][0]["arguments"] = [{"selector": "#otp"}]
    second["steps"][0]["methods"][-1]["arguments"] = [{"value": "123456"}]
    second["submit"]["methods"][0]["arguments"] = [{"selector": "#verify"}]
    step["phases"] = [first, second]
    return step


def input_triggered_phased_login_step():
    """A two-phase login where each credential fill submits the phase."""
    step = phased_login_step()
    for index, phase in enumerate(step["phases"]):
        phase["submit"] = phase["steps"].pop()
        phase["submit"]["step"] = 22 + index
    step["phases"][1]["submit"]["methods"][-1]["arguments"] = [{"value": "{{OTP}}"}]
    return step


@pytest.fixture
def input_login(browser_ctx):
    ctx = browser_ctx
    submissions = []

    def submitted(phase):
        # A second connection proves the reservation was committed before
        # the portal's input handler observes the credential submission.
        connection = Database(ctx.db.path)
        try:
            task = connection.get_task(ctx.task["id"])
            submissions.append((phase, task["login_failures"], task["login_pending_run_id"]))
        finally:
            connection.close()

    ctx.page.expose_function("submitted", submitted)
    ctx.page.set_content("""
        <input id="password" type="password">
        <input id="otp" type="password" hidden>
        <div id="account" hidden>Account</div>
        <script>
        window.counts = [0, 0];
        window.finalize = true;
        window.acceptOTP = true;
        const password = document.querySelector('#password');
        const otp = document.querySelector('#otp');
        const account = document.querySelector('#account');
        password.addEventListener('input', async () => {
            if (password.value === 'synthetic-password') {
                counts[0]++;
                await submitted('password');
                otp.hidden = false;
            }
        });
        otp.addEventListener('input', async () => {
            if (otp.value === '123456') {
                counts[1]++;
                await submitted('otp');
                if (window.acceptOTP && window.finalize) {
                    // OTP acceptance still requires the final portal transition.
                    setTimeout(() => { account.hidden = false; }, 50);
                }
            }
        });
        </script>
    """)
    ctx.bcs.api_url = "http://127.0.0.1:1"
    ctx.bcs.vault_item_name = "synthetic"
    ctx.bcs.otp_fallback = "stale-code"
    with mock.patch.object(runner, "get_totp", return_value='{"data":{"data":"123456"}}') as otp:
        yield ctx, submissions, otp


@pytest.mark.parametrize("start_at_otp", [False, True])
def test_input_triggered_login_submits_once_and_supports_direct_otp(
        input_login, start_at_otp):
    ctx, submissions, otp = input_login
    if start_at_otp:
        ctx.page.locator("#otp").evaluate("element => element.hidden = false")
    step = input_triggered_phased_login_step()
    recipe = {"services": [{"serviceName": "mock", "steps": [goto_step(), step]}]}
    validate_login_recipe(recipe)
    assert validate_recipe(yaml.safe_dump(recipe))[0]

    runner._execute_login(ctx, step)

    assert ctx.page.evaluate("counts") == [int(not start_at_otp), 1]
    expected_phases = ["otp"] if start_at_otp else ["password", "otp"]
    assert submissions == [(phase, 1, ctx.run_id) for phase in expected_phases]
    otp.assert_called_once()
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0
    assert ctx.db.get_task(ctx.task["id"])["login_pending_run_id"] is None


def test_input_triggered_login_existing_session_skips_all_input(input_login):
    ctx, submissions, otp = input_login
    ctx.db.update_task(ctx.task["id"], login_failures=1)
    ctx.page.locator("#account").evaluate("element => element.hidden = false")
    runner._execute_login(ctx, input_triggered_phased_login_step())
    assert submissions == []
    assert ctx.page.evaluate("counts") == [0, 0]
    otp.assert_not_called()
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0


@pytest.mark.parametrize("failure", ["rejected", "not_finalized"])
def test_input_triggered_login_resume_waits_for_final_proof_without_replay(input_login, failure):
    ctx, submissions, otp = input_login
    ctx.page.locator("#otp").evaluate("element => element.hidden = false")
    ctx.page.evaluate("window.acceptOTP = false" if failure == "rejected"
                      else "window.finalize = false")
    pauses = []

    def resume(*_):
        task = ctx.db.get_task(ctx.task["id"])
        assert task["login_failures"] == 1
        assert task["login_pending_run_id"] is None
        pauses.append(ctx.page.evaluate("counts.slice()"))
        if len(pauses) == 2:
            ctx.page.locator("#account").evaluate("element => element.hidden = false")
        return "resume"

    with mock.patch.object(runner, "pause_loop", side_effect=resume):
        runner._execute_login(ctx, input_triggered_phased_login_step())
    assert pauses == [[0, 1], [0, 1]]
    assert submissions == [("otp", 1, ctx.run_id)]
    otp.assert_called_once()
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0


@pytest.mark.parametrize("after_fill", [False, True])
def test_input_triggered_login_interruption_is_durable_before_and_after_fill(input_login, after_fill):
    ctx, submissions, otp = input_login
    ctx.page.locator("#otp").evaluate("element => element.hidden = false")
    ctx.page.evaluate("window.finalize = false")
    step = input_triggered_phased_login_step()
    step["methods"][0]["arguments"].append({"max_failures": 1})
    execute = runner._execute_step

    def interrupt(context, action, **kwargs):
        assert context.db.get_task(context.task["id"])["login_pending_run_id"] == ctx.run_id
        if after_fill:
            execute(context, action, **kwargs)
            ctx.page.wait_for_function("counts[1] === 1")
        raise RunInterrupted("synthetic interruption")

    with mock.patch.object(runner, "_execute_step", side_effect=interrupt):
        with pytest.raises(RunInterrupted):
            runner._execute_login(ctx, step)
    task = ctx.db.get_task(ctx.task["id"])
    assert task["login_failures"] == 1
    assert task["login_pending_run_id"] == ctx.run_id
    assert ctx.page.evaluate("counts") == [0, int(after_fill)]
    assert submissions == ([("otp", 1, ctx.run_id)] if after_fill else [])
    assert otp.call_count == int(after_fill)
    # Simulate monitor recovery after the interrupted runner exits.
    ctx.db.update_run(ctx.run_id, pid=98765)
    Orchestrator(ctx.db)._finalize_run(ctx.task["id"], 98765, -9, [])
    assert ctx.db.get_task(ctx.task["id"])["login_pending_run_id"] is None
    assert ctx.db.get_task(ctx.task["id"])["login_locked"] == 1
    assert not ctx.db.claim_task_run(ctx.task["id"])


@pytest.mark.parametrize("failure", [None, "password", "otp"])
@pytest.mark.parametrize("start_at_otp", [False, True])
def test_two_phase_browser_login_counts_one_transaction(browser_ctx, failure, start_at_otp):
    ctx = browser_ctx
    ctx.page.set_content("""
        <input id="password"><button id="submit">Password</button>
        <section id="second" hidden><input id="otp"><button id="verify">OTP</button></section>
        <div id="account" hidden>Account</div>
        <script>
        window.counts = [0, 0];
        document.querySelector('#submit').onclick = () => {
            counts[0]++;
            if (window.failure !== 'password') document.querySelector('#second').hidden = false;
        };
        document.querySelector('#verify').onclick = () => {
            counts[1]++;
            if (window.failure !== 'otp') document.querySelector('#account').hidden = false;
        };
        </script>
    """)
    ctx.page.evaluate("failure => window.failure = failure", failure)
    if start_at_otp:
        ctx.page.locator("#second").evaluate("element => element.hidden = false")
    step = phased_login_step()
    recipe = {"services": [{"serviceName": "mock", "steps": [goto_step(), step]}]}
    validate_login_recipe(recipe)
    assert validate_recipe(yaml.safe_dump(recipe))[0]
    pauses = []

    def resume(*_):
        pauses.append(ctx.page.evaluate("counts.slice()"))
        assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 1
        ctx.page.locator("#account").evaluate("element => element.hidden = false")
        return "resume"

    with mock.patch.object(runner, "pause_loop", side_effect=resume):
        runner._execute_login(ctx, step)
    expected = [int(not start_at_otp), int(start_at_otp or failure != "password")]
    assert ctx.page.evaluate("counts") == expected
    assert len(pauses) == int(failure == "otp" or (failure == "password" and not start_at_otp))
    assert ctx.db.get_task(ctx.task["id"])["login_failures"] == 0


@pytest.mark.parametrize("mutation", ["mixed", "empty", "final", "nested", "unknown"])
def test_phased_contract_rejects_ambiguous_or_nested_actions(mutation):
    step = phased_login_step()
    if mutation == "mixed":
        step["steps"] = []
    elif mutation == "empty":
        step["phases"] = []
    elif mutation == "final":
        step["phases"][-1]["success"] = {"selector": "#not-final"}
    elif mutation == "nested":
        step["phases"][0]["steps"][0]["phases"] = [{}]
    else:
        step["phases"][0]["graceful"] = True
    with pytest.raises(ValueError):
        login_options(step)


def test_interruption_between_phases_keeps_one_durable_attempt(browser_ctx):
    ctx = browser_ctx
    step = phased_login_step()
    # Successful first submit exposes OTP. Death during OTP preparation cannot
    # refund the transaction or execute the second submit.
    actions = []

    def execute(_, action, **kwargs):
        actions.append(action)
        if len(actions) == 2:
            ctx.page.set_content('<input id="otp">')
        if len(actions) == 3:
            raise RunInterrupted()

    with mock.patch.object(runner, "_execute_step", side_effect=execute):
        with pytest.raises(RunInterrupted):
            runner._execute_login(ctx, step)
    assert len(actions) == 3
    task = ctx.db.get_task(ctx.task["id"])
    assert task["login_failures"] == 1
    assert task["login_pending_run_id"] == ctx.run_id
    settle_attempt(ctx.db, ctx.task["id"], ctx.run_id)
    assert ctx.db.get_task(ctx.task["id"])["login_pending_run_id"] is None


def test_lowered_limit_clear_grants_exactly_one_retry(db):
    task, run = task_run(db)
    assert db.reserve_login_attempt(task, run, 2)
    settle_attempt(db, task, run)
    retry = db.create_run(task)
    assert not db.reserve_login_attempt(task, retry, 1)
    blocked = db.get_task(task)
    assert blocked["login_locked"] == 1
    assert blocked["login_failure_limit"] == 1
    assert db.clear_login_lock(task)
    assert db.reserve_login_attempt(task, retry, 1)
    assert settle_attempt(db, task, retry)
    assert not db.reserve_login_attempt(task, db.create_run(task), 1)


def test_unsupported_test_id_option_rejected_before_runtime(db, monkeypatch):
    step = login_step()
    step["methods"][0]["arguments"][0] = {"success": {"test_id": "account", "exact": True}}
    recipe = {"services": [{"serviceName": "mock", "steps": [step]}]}
    assert not validate_recipe(yaml.safe_dump(recipe))[0]
    task, _ = task_run(db)
    monkeypatch.setattr(config, "DB_FILE", db.path)
    with mock.patch.object(runner, "_install_signal_handlers"), \
            mock.patch.object(runner, "load_recipe", return_value=(True, None, None, recipe)), \
            mock.patch.object(runner, "_vault_preflight") as vault, \
            mock.patch.object(runner.display, "allocate_display") as display:
        assert runner.run_task(task) == 1
    vault.assert_not_called()
    display.assert_not_called()


def test_finalized_attempt_recovery_preserves_another_active_run(db):
    task, run = task_run(db)
    assert db.reserve_login_attempt(task, run, 2)
    db.set_task_status(task, "running")
    db.update_run(run, result="failure")
    active = db.create_run(task, pid=os.getpid())
    assert Orchestrator(db).cleanup_orphans() == 0
    assert db.get_task(task)["login_pending_run_id"] is None
    assert db.get_task(task)["status"] == "running"
    assert db.get_run(active)["result"] is None


def test_limit_one_clear_cannot_raise_budget_and_survives_restart(db):
    task, run = task_run(db, 1)
    assert db.reserve_login_attempt(task, run, 1)
    assert settle_attempt(db, task, run)
    assert db.clear_login_lock(task)
    reopened = Database(db.path)
    try:
        retry = reopened.create_run(task)
        assert reopened.reserve_login_attempt(task, retry, 2)
        assert reopened.get_task(task)["login_failure_limit"] == 1
        assert settle_attempt(reopened, task, retry)
        assert not reopened.reserve_login_attempt(task, reopened.create_run(task), 2)
        assert reopened.clear_login_lock(task)
        success = reopened.create_run(task)
        assert reopened.reserve_login_attempt(task, success, 2)
        assert reopened.login_succeeded(task, success)
        assert reopened.reserve_login_attempt(task, reopened.create_run(task), 2)
        assert reopened.get_task(task)["login_failure_limit"] == 2
    finally:
        reopened.close()



def test_migrate_prior_candidate_preserves_cleared_limit_one(tmp_path):
    path = tmp_path / "prior-candidate.db"
    prior_schema = "\n".join(line for line in SCHEMA.splitlines()
                             if "login_cycle_active" not in line)
    with sqlite3.connect(path) as conn:
        conn.executescript(prior_schema)
        conn.execute("""INSERT INTO Task(service,user,login_failure_limit)
                        VALUES ('prior','synthetic',1)""")
    for _ in range(2):
        migrated = Database(path)
        assert migrated.get_task(1)["login_cycle_active"] == 1
        migrated.close()
    migrated = Database(path)
    migrated.set_setting("ntfy_topic", "")
    try:
        run = migrated.create_run(1)
        assert migrated.reserve_login_attempt(1, run, 2)
        assert migrated.get_task(1)["login_failure_limit"] == 1
        assert settle_attempt(migrated, 1, run)
    finally:
        migrated.close()


@pytest.mark.parametrize("path", ["final", "otp", "chooser", "existing"])
@pytest.mark.parametrize("delay_ms", [0, 150])
def test_optional_login_phases_follow_actual_session(input_login, path, delay_ms):
    """A password response may finish login or skip the configured chooser."""
    ctx, submissions, otp = input_login
    step = input_triggered_phased_login_step()
    chooser = {"steps": [], "success": {"selector": "#otp"},
               "submit": {"step": 24, "methods": [
                   {"method": "locator", "arguments": [{"selector": "#choose"}]},
                   {"method": "click"}]}}
    step["phases"][0]["success"] = {"selector": "#choose"}
    step["phases"].insert(1, chooser)
    ctx.page.evaluate("""({path, delay}) => {
        window.choices = 0;
        const button = document.createElement('button');
        button.id = 'choose'; button.textContent = 'Choose'; button.hidden = true;
        button.onclick = () => {
            choices++; button.hidden = true;
            document.querySelector('#otp').hidden = false;
        };
        document.body.append(button);
        const old = document.querySelector('#password');
        const password = old.cloneNode(true); old.replaceWith(password);
        password.addEventListener('input', async () => {
            counts[0]++;
            await submitted('password');
            setTimeout(() => {
                password.hidden = true;
                document.querySelector(path === 'final' ? '#account' :
                    path === 'chooser' ? '#choose' : '#otp').hidden = false;
            }, delay);
        });
        if (path === 'existing') document.querySelector('#account').hidden = false;
    }""", {"path": path, "delay": delay_ms})
    with mock.patch.object(runner, "pause_loop", return_value="cancel") as pause:
        runner._execute_login(ctx, step)
    pause.assert_not_called()
    expected_otp = int(path in {"otp", "chooser"})
    assert ctx.page.evaluate("counts") == [int(path != "existing"), expected_otp]
    assert ctx.page.evaluate("choices") == int(path == "chooser")
    assert otp.call_count == expected_otp
    assert submissions == [(phase, 1, ctx.run_id) for phase in
                           ([] if path == "existing" else ["password"] +
                            (["otp"] if expected_otp else []))]
    assert ctx.native_login_proven
    assert ctx.page.locator("#account").is_visible()
    task = ctx.db.get_task(ctx.task["id"])
    assert task["login_failures"] == 0
    assert task["login_pending_run_id"] is None


class _PacingClock:
    def __init__(self):
        self.now = 1_000_000
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, milliseconds):
        self.sleeps.append(milliseconds)
        self.now += milliseconds


class _NoPacer:
    def wait(self, *_args):
        raise AssertionError("pacing must be bypassed")


def test_login_pacing_bypasses_non_candidates_and_stored_sessions(browser_ctx, portal):
    ctx = browser_ctx
    ctx._request_pacer = _NoPacer()
    portal.accept_submissions = True
    runner._execute_login(ctx, login_step())
    assert portal.submissions == 1

    portal.success = True
    ctx.page.goto(portal.url)
    ctx.bourse_direct_candidate = object()
    runner._execute_login(ctx, login_step())
    assert portal.submissions == 1


def test_candidate_login_shares_persistent_clock_across_runs(browser_ctx, portal):
    ctx = browser_ctx
    clock = _PacingClock()
    ctx.bourse_direct_candidate = object()
    ctx._request_pacer = pacing.RequestPacer(ctx.db, clock=clock, sleeper=clock.sleep)
    step = login_step()
    step["methods"][0]["arguments"][1]["timeout_ms"] = 70_000
    portal.accept_submissions = True

    runner._execute_login(ctx, step)
    assert portal.submissions == 1
    assert clock.sleeps == [60_000]

    task = ctx.db.create_task("mock", "other", enabled=True)
    ctx.task = ctx.db.get_task(task)
    ctx.run_id = ctx.db.create_run(task)
    ctx.native_login_proven = False
    ctx._request_pacer = pacing.RequestPacer(ctx.db, clock=clock, sleeper=clock.sleep)
    portal.success = False
    ctx.page.goto(portal.url)
    runner._execute_login(ctx, step)

    assert portal.submissions == 2
    assert clock.sleeps == [60_000, 60_000]
    assert ctx.db.get_request_clock("bourse_direct", "login") == 1_120_000


def test_candidate_login_deadline_never_submits(browser_ctx, portal):
    ctx = browser_ctx
    clock = _PacingClock()
    ctx.bourse_direct_candidate = object()
    ctx._request_pacer = pacing.RequestPacer(ctx.db, clock=clock, sleeper=clock.sleep)
    portal.accept_submissions = True

    with mock.patch.object(runner, "pause_loop", return_value="cancel"):
        with pytest.raises(runner.PauseOutcomeAbort):
            runner._execute_login(ctx, login_step())

    assert portal.submissions == 0
    assert len(clock.sleeps) == 1
    assert 0 < clock.sleeps[0] <= 500
    task = ctx.db.get_task(ctx.task["id"])
    assert task["login_pending_run_id"] is None
    assert task["login_failures"] == 0
