# -*- coding: utf-8 -*-
"""UI tests for the recipe editor page (M2 chunk D5.4).

Uses ``nicegui.testing.User`` (no browser), the same pattern as the
other UI tests: the main file builds the production wiring against a
fresh temp DB (``BC_UI_TEST_DB``). ``config.RECIPE_DIR`` is pointed at
a per-test temp dir (so the repo's recipes are never touched); the
shared temp DB makes the service names unique per test.

M3 chunk S2.4 (the committed S2.3 tests): the editor opened with
``?run=<run_id>`` renders the failure panel from the run's seeded
``pause_context`` (the ``/runfiles`` screenshot URL, the step label,
the expected locator chain, the error, the candidate rows), **Use**
rewrites the failed step's locator chain in the editor (asserted on
the re-parsed YAML), and the existing Save flow then writes the file
+ the ``recipe(<service>): ...`` commit (the D5.4 pattern). The
not-applicable states show the disabled picker + a hint: a failed
step without a locator prefix (``goto``) and a non-``step_failed``
 pause (``wait_user``).

Manual task mode 5e: opened with ``?proposal=<run_id>`` (the session
page's **Review generated recipe** link), the editor preloads the run's
trainer proposal (``recipe_proposal.yaml`` in the run's data dir) under
the review banner; a missing run or a run without a proposal file shows
a hint and the current recipe, and saving the preloaded proposal runs
through the existing Validate -> Save gate unchanged.

Recipe Library W5 (the pre-install preview stage): when the service has
no local recipe file and the catalog carries an entry for it, the page
renders the read-only preview of the catalog recipe instead of the
editor - the entry's metadata, the step summary (D5.1
``parse_steps``), the trust note, the **Install** action (the full
catalog gate, D4; success writes the file and navigates back to the
editor) and the **New task** deep link. The ``?proposal=`` preload is
editor-only and never runs for the preview. A failed recipe-file fetch
falls through to the unchanged missing-file editor state plus the error
line; a missing entry or a disabled catalog (no fetch at all) leaves
the empty state untouched. The W5 tests stub ``catalog.fetch_index`` /
``catalog.fetch_recipe_file`` (the conftest socket guard allows
loopback only); every earlier test seeds a local file first, so the
preview branch is never reached by them.

Recipe Library W6 (the catalog card on the editor): when the service
has a local recipe file and the catalog carries an entry for it, the
editor page renders a small catalog card under the header row (the
entry's origin badge, version, ``updated``, ``source`` link, and the
row state; an **Update** action with the D4 overwrite confirmation
when the local file differs from the index's sha256 pin). The card
branch fetches the index on every page load, so an autouse fixture
stubs ``catalog.fetch_index`` for every test in the file - the real
fetch is impossible in the suite (the conftest socket guard allows
loopback only) - with the deterministic pre-W7 degraded default (the
built-in URL 404s until the official repo exists, no cache yet); the
W5/W6 tests override the stub per test. A failed fetch, a missing
entry, or a disabled catalog leave the editor untouched (no card).
"""

import asyncio
import base64
import hashlib
import importlib.util
import json
import os
import socket
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import catalog, config, login_adapt, login_proposal  # noqa: E402
from billcollector.control import ControlError  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.orchestrator import Orchestrator  # noqa: E402
from billcollector.runner import MANUAL_PROPOSAL_FILENAME, MANUAL_TRACE_FILENAME  # noqa: E402
from billcollector.trainer import train_recipe  # noqa: E402
from billcollector.ui import auth  # noqa: E402
from billcollector.ui import login_adaptation as login_adaptation_ui  # noqa: E402
from billcollector.ui import recipes as ui_recipes  # noqa: E402

_LOGIN_FIXTURE_SPEC = importlib.util.spec_from_file_location(
    "login_adapt_ui_fixtures", Path(__file__).with_name("test_bc_login_adapt.py"))
_LOGIN_FIXTURES = importlib.util.module_from_spec(_LOGIN_FIXTURE_SPEC)
_LOGIN_FIXTURE_SPEC.loader.exec_module(_LOGIN_FIXTURES)
_login_document = _LOGIN_FIXTURES._document
_login_text = _LOGIN_FIXTURES._text
_login_fix = _LOGIN_FIXTURES._valid_fix

GOOD_PASSWORD = "ui-test-pass-1"

RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "SERVICE"
  description: "Full happy path."
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
  - step: 2
    description: "Dismiss the cookie banner."
    graceful: true
    methods:
    - method: "get_by_role"
      arguments:
      - role: "button"
      - name: "Reject"
    - method: "click"
"""

EDITED = RECIPE.replace('description: "Full happy path."',
                        'description: "Edited happy path."')

# The S2.4 repair-flow recipe: a goto step (no locator prefix, not a
# repair target), the login step with a locator prefix (the failed
# step), and a later fill step with the {{PASSWORD}} placeholder (the
# replacement must keep the actions and the later steps intact).
REPAIR_RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "SERVICE"
  description: "Repair flow."
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
  - step: 2
    description: "Log in to the portal."
    methods:
    - method: "get_by_role"
      arguments:
      - role: "button"
      - name: "Login"
    - method: "click"
  - step: 3
    description: "Fill the password field."
    methods:
    - method: "get_by_label"
      arguments:
      - text: "Password"
    - method: "fill"
      arguments:
      - value: "{{PASSWORD}}"
"""


# A goto-less recipe (sparring-window Step 8): a service block whose
# first step is not a goto - the gate's goto-first contract rejects it
# and the editor offers the **Prepend goto** repair.
GOTOLESS_RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "SERVICE"
  description: "A block without a first goto."
  steps:
  - step: 1
    description: "Fill the password field."
    methods:
    - method: "get_by_label"
      arguments:
      - text: "Password"
    - method: "fill"
      arguments:
      - value: "{{PASSWORD}}"
"""


def _recipe(service: str, template: str = RECIPE) -> str:
    return template.replace('"SERVICE"', f'"{service}"')


def _edited(service: str) -> str:
    return _recipe(service).replace(
        'description: "Full happy path."',
        'description: "Edited happy path."')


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


def _stub_orchestrator(monkeypatch, started: list, stopped: list) -> None:
    """Recording stubs for the orchestrator's run actions (D3.2
    pattern: the class patch reaches the production instance)."""
    async def fake_start(self, task_id):
        started.append(task_id)
        return True

    async def fake_stop(self, task_id, timeout=None):
        stopped.append(task_id)
        return True

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)
    monkeypatch.setattr(Orchestrator, "stop_run", fake_stop)


async def _wait(predicate, message: str, timeout: float = 2.0) -> None:
    """Poll until ``predicate()`` holds (the action handlers are async)."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.01)


def _seed_recipe(tmp_path, monkeypatch, testdb, service: str,
                  template: str = RECIPE) -> dict:
    """A real recipe file in a temp RECIPE_DIR plus one task of the
    service."""
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    path = config.recipe_path_for(service)
    path.write_text(_recipe(service, template), encoding="utf-8")
    task = testdb.create_task(service, "user1", enabled=True, cron="0 0 1 * *")
    return {"path": path, "task": task}


# ---- M3 chunk S2.4 (the S2.3 repair flow, committed) ---------------------

def _step_failed_context(shot: Path, step_number: int = 2,
                         locator_probe=None) -> dict:
    """A realistic ``step_failed`` pause context (the
    ``build_pause_context`` shape, M3 S2.1): the failing step's parsed
    ``transform_step_to_json`` output (step 1 is the prefix-less goto,
    step 2 the login step), the screenshot inside the runfiles tree,
    and the two scan candidates with their ``locator`` dicts."""
    if step_number == 1:
        step = {
            "description": "Open the mock site landing page.",
            "locators": [],
            "actions": [{"action": "goto",
                         "arguments": {"url": "http://127.0.0.1:8787/happy/"}}],
        }
    else:
        step = {
            "description": "Log in to the portal.",
            "locators": [{"locator": "get_by_role",
                          "arguments": {"role": "button", "name": "Login"}}],
            "actions": [{"action": "click", "arguments": {}}],
        }
    context = {
        "reason": "step_failed",
        "prompt": "The login button was not found",
        "url": "http://127.0.0.1:8787/happy/",
        "page_title": "Login",
        "error": "Timeout 30000ms exceeded.",
        "step_number": step_number,
        "step": step,
        "screenshot": {"path": str(shot),
                       "data": base64.b64encode(b"pause-shot").decode()},
        "elements": [
            {"n": 1, "role": "button", "name": "Sign in",
             "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
             "locator": {"locatorType": "get_by_role",
                         "arguments": {"role": "button", "name": "Sign in",
                                       "exact": True}}},
            {"n": 2, "role": "button", "name": "Sign In",
             "rect": {"x": 0, "y": 20, "w": 10, "h": 10},
             "locator": {"locatorType": "get_by_text",
                         "arguments": {"text": "Sign In", "exact": True}}},
        ],
        "page_text": "Sign in",
        "deadline_at": "2026-10-15 21:00:00",
    }
    if locator_probe is not None:
        context["locator_probe"] = locator_probe
    return context


def _wait_user_context(shot: Path) -> dict:
    """A ``wait_user`` pause context: no failing step (``step`` and
    ``step_number`` are None) but the scan candidates are still present
    (the picker must be disabled by the reason, not the candidates)."""
    return {
        "reason": "wait_user",
        "prompt": "Wait for the user to complete the manual step",
        "url": "http://127.0.0.1:8787/happy/",
        "page_title": "Manual step",
        "error": None,
        "step_number": None,
        "step": None,
        "screenshot": {"path": str(shot),
                       "data": base64.b64encode(b"pause-shot").decode()},
        "elements": [
            {"n": 1, "role": "button", "name": "Continue",
             "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
             "locator": {"locatorType": "get_by_role",
                         "arguments": {"role": "button", "name": "Continue",
                                       "exact": True}}},
        ],
        "page_text": "Continue",
        "deadline_at": "2026-10-15 21:00:00",
    }


def _bind_socket(path) -> None:
    """Bind (and leave) a unix socket file at ``path``: its presence is
    what ``control_sock_alive`` sees (the ControlServer unlinks it in
    ``close``)."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.close()


def _seed_repair_run(tmp_path, monkeypatch, testdb, service: str,
                      kind: str = "step_failed", step_number: int = 2,
                      locator_probe=None, live: bool = False) -> dict:
    """The repair recipe (the 3-step template) plus an ended run whose
    ``pause_context`` survived (the editor's ``?run=`` failure panel,
    M3 S2.3): the screenshot lives in the real runfiles tree so the
    ``/runfiles`` URL resolves, and the context is built from that path
    (``kind`` selects the ``step_failed`` / ``wait_user`` context).
    ``live=True`` keeps the run open in ``waiting`` with a bound control
    socket (the D5 liveness line and the D1 Test buttons)."""
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service,
                        template=REPAIR_RECIPE)
    run = testdb.create_run(seed["task"])
    run_dir = config.RUN_DIR / str(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    shot = run_dir / "pause_1.png"
    shot.write_bytes(b"pause-shot")
    if kind == "step_failed":
        context = _step_failed_context(shot, step_number,
                                       locator_probe=locator_probe)
    elif kind == "login_failed":
        context = _step_failed_context(shot, step_number,
                                       locator_probe=locator_probe)
        context["reason"] = "login_failed"
        context["prompt"] = "Login not proven. Complete it manually, then resume to verify."
        context["error"] = "login_not_proven"
    else:
        context = _wait_user_context(shot)
    if live:
        sock_path = tmp_path / f"repair-run-{run}.sock"
        _bind_socket(sock_path)
        deadline = (datetime.now() + timedelta(seconds=600)).strftime(
            "%Y-%m-%d %H:%M:%S")
        testdb.update_run(run, pause_reason=context["reason"],
                          pause_prompt=context["prompt"],
                          pause_deadline_at=deadline,
                          pause_context=json.dumps(context),
                          control_sock=str(sock_path))
        testdb.set_task_status(seed["task"], "waiting")
    else:
        testdb.update_run(run, result="cancelled",
                          ended_at="2026-10-15 08:00:00",
                          pause_reason=context["reason"],
                          pause_context=json.dumps(context),
                          notes="Paused at the login step")
    seed["run"] = run
    return seed


async def _open_repair(user, testdb, service: str, run: int) -> None:
    """Login + open the editor with the run's failure context
    preloaded (the session page's **Repair recipe** link target).
    Waits for the editor to settle: user.open() can return while the
    async page handler is still suspended at its first await."""
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?run={run}")
    await user.should_see(marker="recipe-editor", retries=10)


def _ai_new_text(service: str) -> str:
    return _recipe(service, REPAIR_RECIPE).replace(
        'name: "Login"', 'name: "Sign in"')


def _ai_result(service: str) -> dict:
    new_text = _ai_new_text(service)
    return {
        "ok": True,
        "fix_type": "step",
        "explanation": "Update the failed locator.",
        "confidence": None,
        "new_text": new_text,
        "diff": "--- a/recipe.yaml\n+++ b/recipe.yaml\n-Login\n+Sign in",
        "error": None,
        "error_kind": None,
        "raw_reply": None,
        "fixed_step": None,
    }


def _configure_ai(monkeypatch, testdb, result):
    testdb.set_setting("llm_url", "http://llm.local:11434/v1")
    testdb.set_setting("llm_model", "test-model")
    testdb.set_setting("llm_timeout_seconds", "5")
    propose = mock.Mock(return_value=result)
    monkeypatch.setattr(ui_recipes.doctor, "propose_fix", propose)
    monkeypatch.setattr(ui_recipes.doctor, "resolve_llm_api_key",
                        lambda _db, _source: None)
    return propose


def _ai_probe_calls(client):
    return [args for action, args in client.calls
            if action == "locator_test"
            and isinstance(args.get("locator"), dict)
            and "methods" in args["locator"]]


async def test_editor_loads_the_current_yaml(user, testdb, tmp_path,
                                             monkeypatch):
    """The editor shows the file content and the service's task list; the
    redundant Step tree sidebar is removed."""
    service = "svc-reca"
    _seed_recipe(tmp_path, monkeypatch, testdb, service)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)
    await user.should_see(content=f"Tasks: {service} / user1")
    await user.should_not_see(content="Step tree")


async def test_invalid_edit_shows_the_error_and_keeps_the_file(
        user, testdb, tmp_path, monkeypatch):
    """Validate and Save on a broken YAML document: the error is shown
    inline, nothing is written (D5.3/D5.4)."""
    service = "svc-recb"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    (editor,) = user.find(marker="recipe-editor").elements
    editor.value = "services: [broken"

    user.find(marker="recipe-validate").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "invalid YAML" in result.text

    user.find(marker="recipe-save").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "invalid YAML" in result.text
    assert seed["path"].read_text(encoding="utf-8") == _recipe(service)


async def test_valid_edit_writes_the_file_without_commit(
        user, testdb, tmp_path, monkeypatch):
    """Save writes the local recipe file and never commits - publishing
    is the explicit, quality-gated Contribute / Push action (D4)."""
    service = "svc-recc"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    (editor,) = user.find(marker="recipe-editor").elements
    editor.value = _edited(service)
    user.find(marker="recipe-save").click()

    assert seed["path"].read_text(encoding="utf-8") == _edited(service)
    (result,) = user.find(marker="recipe-result").elements
    assert "Saved" in result.text
    assert "committed" not in result.text


async def test_run_now_buttons_appear_after_a_successful_save(
        user, testdb, tmp_path, monkeypatch):
    """After a successful save: one Run now button per task of the
    service, routing to ``orchestrator.start_run`` (the D3 action)."""
    service = "svc-rece"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    started, stopped = [], []
    _stub_orchestrator(monkeypatch, started, stopped)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-run-now")
    (editor,) = user.find(marker="recipe-editor").elements
    editor.value = _edited(service)
    user.find(marker="recipe-save").click()

    await user.should_see(marker="recipe-test-run")
    await user.should_see(marker="recipe-run-user")
    user.find(marker="recipe-test-run").click()
    await _wait(lambda: seed["task"] in started,
                "Run now did not call start_run")
    assert started == [seed["task"]]
    assert stopped == []


# ---- the S2.3 repair flow (M3 chunk S2.4) ---------------------------------

async def test_failure_panel_renders_from_the_pause_context(user, testdb,
                                                            tmp_path,
                                                            monkeypatch):
    """Opened with ``?run=<run_id>``: the failure panel renders from the
    seeded ``pause_context`` - the title, the screenshot's ``/runfiles``
    URL, the step label, the expected locator chain, the error, and one
    row per candidate (S2.3, decision 7)."""
    service = "svc-repa"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service)
    await _open_repair(user, testdb, service, seed["run"])

    (title,) = user.find(marker="recipe-failure-title").elements
    assert title.text == f"Failure (run {seed['run']})"
    (shot,) = user.find(marker="recipe-failure-shot").elements
    assert shot.source == f"/runfiles/{seed['run']}/pause_1.png"
    (step,) = user.find(marker="recipe-failure-step").elements
    assert step.text == "Step 2: Log in to the portal."
    locators = user.find(marker="recipe-failure-locator").elements
    assert [loc.text for loc in locators] == \
        ["get_by_role(role=button, name=Login)"]
    (error,) = user.find(marker="recipe-failure-error").elements
    assert error.text == "Error: Timeout 30000ms exceeded."
    rows = user.find(marker="recipe-candidate-row").elements
    assert len(rows) == 2
    candidates = [c.text for c in
                  user.find(marker="recipe-candidate").elements]
    assert sorted(candidates) == [
        "1 · button · Sign in (get_by_role)",
        "2 · button · Sign In (get_by_text)",
    ]
    await user.should_not_see(marker="recipe-repair-hint")
    (use1,) = user.find(marker="recipe-use-1").elements
    (use2,) = user.find(marker="recipe-use-2").elements
    assert use1.enabled and use2.enabled


@pytest.mark.parametrize(("probe", "text"), [
    ({"matches": 0, "visible": None},
     "Probe: no element matches the failing locator"),
    ({"matches": 2, "visible": True},
     "Probe: ambiguous (strict mode) — disambiguate"),
    ({"matches": 1, "visible": False},
     "Probe: matched element is hidden/off-screen"),
])
async def test_failure_panel_locator_probe_diagnostic_line(
        user, testdb, tmp_path, monkeypatch, probe, text):
    """The failing-locator probe's diagnostic line renders for the
    three diagnostic cases (0 / N>1 / 1-hidden)."""
    service = f"svc-repf{probe['matches']}"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            locator_probe=probe)
    await _open_repair(user, testdb, service, seed["run"])

    (line,) = user.find(marker="recipe-failure-locator-probe").elements
    assert line.text == text


async def test_failure_panel_locator_probe_clean_match_has_no_line(
        user, testdb, tmp_path, monkeypatch):
    """A single visible match is the healthy case: no diagnostic line."""
    service = "svc-repfc"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            locator_probe={"matches": 1, "visible": True})
    await _open_repair(user, testdb, service, seed["run"])

    await user.should_not_see(marker="recipe-failure-locator-probe")


# ---- D1/D5: liveness notice + live candidate testing -------------------

class StubRepairControlClient:
    """A recording stand-in for the failure panel's control client:
    the page's ``control_client`` factory is patched to always return
    this instance. ``result`` is the ``locator_test`` payload, ``error``
    raises ``ControlError`` (the run-ended-mid-request degrade path)."""

    def __init__(self, result=None, error=None):
        self.result = (dict(result) if result is not None
                       else {"matches": 1, "visible": True})
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def request(self, action, **args):
        self.calls.append((action, args))
        if self.error is not None:
            raise self.error
        return dict(self.result)


def _stub_repair_control(monkeypatch, result=None, error=None):
    """Patch the recipes module's client factory to one shared stub and
    return it (the session tests' control-client pattern)."""
    client = StubRepairControlClient(result=result, error=error)
    monkeypatch.setattr(ui_recipes, "control_client",
                        lambda path: client)
    return client


async def test_liveness_notice_offers_testing_when_the_run_is_live(
        user, testdb, tmp_path, monkeypatch):
    """A waiting run with its control socket bound: the liveness line
    invites testing the candidates against the current page, and the
    Test buttons are enabled."""
    service = "svc-repl"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            live=True)
    await _open_repair(user, testdb, service, seed["run"])

    (line,) = user.find(marker="recipe-liveness").elements
    assert line.text == ("Run is live — test the candidates against the "
                         "current page before applying.")
    (test1,) = user.find(marker="recipe-test-1").elements
    (test2,) = user.find(marker="recipe-test-2").elements
    assert test1.enabled and test2.enabled


async def test_liveness_notice_states_the_scan_time_when_the_run_ended(
        user, testdb, tmp_path, monkeypatch):
    """An ended run: the liveness line states when the candidates were
    scanned (the pause context's ``deadline_at``) and that the live page
    may have changed since; the Test buttons stay disabled."""
    service = "svc-repe"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service)
    await _open_repair(user, testdb, service, seed["run"])

    (line,) = user.find(marker="recipe-liveness").elements
    assert line.text == ("Candidates were scanned at 2026-10-15 21:00:00; "
                         "the live page may have changed since — verify "
                         "with a run before saving.")
    (test1,) = user.find(marker="recipe-test-1").elements
    assert not test1.enabled


@pytest.mark.parametrize(("payload", "text", "tag"), [
    ({"matches": 1, "visible": True}, "Matches 1 element", "v"),
    ({"matches": 1, "visible": False}, "Matches 1 element (hidden)", "h"),
    ({"matches": 0, "visible": False}, "No match on current page", "z"),
    ({"matches": 3, "visible": True}, "Matches 3 elements (uses first)", "a"),
    ({"matches": None, "visible": None}, "test failed: no result", "n"),
])
async def test_test_button_resolves_the_candidate_on_the_live_page(
        user, testdb, tmp_path, monkeypatch, payload, text, tag):
    """The row's **Test** sends ``locator_test`` with the
    candidate's locator dict and renders the result inline (D1)."""
    service = f"svc-rept{tag}"
    client = _stub_repair_control(monkeypatch, result=payload)
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            live=True)
    await _open_repair(user, testdb, service, seed["run"])

    (label,) = user.find(marker="recipe-test-result-1").elements
    user.find(marker="recipe-test-1").click()
    await _wait(lambda: label.text == text,
                f"test result {text!r} not shown, got {label.text!r}")

    assert ("locator_test", {"locator": {
        "locatorType": "get_by_role",
        "arguments": {"role": "button", "name": "Sign in",
                      "exact": True}}}) in client.calls


async def test_test_button_sends_only_prefix_for_method_chains(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-reptm"
    client = _stub_repair_control(monkeypatch)
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            live=True)
    context = json.loads(testdb.get_run(seed["run"])["pause_context"])
    prefix = [
        {"method": "get_by_role",
         "arguments": [{"role": "button"}, {"name": "Sign in"}]},
        {"method": "first"},
    ]
    context["elements"][0]["locator"] = {
        "methods": prefix + [{"method": "click"}],
    }
    testdb.update_run(seed["run"], pause_context=json.dumps(context))
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-test-1").click()
    await _wait(
        lambda: ("locator_test", {"locator": {"methods": prefix}})
        in client.calls,
        "recipe editor did not truncate the method chain",
    )


async def test_test_button_control_error_renders_an_inline_failure(
        user, testdb, tmp_path, monkeypatch):
    """A failed ``locator_test`` request (the run ended mid-request):
    the row shows a grey inline failure, never a page crash."""
    service = "svc-repte"
    _stub_repair_control(monkeypatch,
                         error=ControlError("stub failure"))
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            live=True)
    await _open_repair(user, testdb, service, seed["run"])

    (label,) = user.find(marker="recipe-test-result-2").elements
    user.find(marker="recipe-test-2").click()
    await _wait(lambda: label.text == "test failed: stub failure",
                f"failure line not shown, got {label.text!r}")


async def test_use_rewrites_the_step_chain_in_the_editor(user, testdb,
                                                          tmp_path,
                                                          monkeypatch):
    """**Use** replaces the failed step's locator prefix with the
    candidate's locator and the editor reloads with the re-dumped YAML:
    the re-parsed document carries the candidate's method entry, the
    step's action keeps following it, and the later steps (the
    ``{{PASSWORD}}`` fill) are untouched."""
    service = "svc-repb"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service)
    await _open_repair(user, testdb, service, seed["run"])

    user.find(marker="recipe-use-1").click()

    (editor,) = user.find(marker="recipe-editor").elements
    steps = yaml.safe_load(editor.value)["services"][0]["steps"]
    assert steps[1]["methods"] == [
        {"method": "get_by_role",
         "arguments": [{"role": "button"}, {"name": "Sign in"},
                       {"exact": True}]},
        {"method": "click"},
    ]
    assert steps[2]["methods"] == [
        {"method": "get_by_label", "arguments": [{"text": "Password"}]},
        {"method": "fill", "arguments": [{"value": "{{PASSWORD}}"}]},
    ]
    assert steps[0] == {"step": 1, "description": "Open the mock site "
                                                  "landing page.",
                        "methods": [{"method": "goto",
                                     "arguments": [{"url":
                                                    "http://127.0.0.1:"
                                                    "8787/happy/"}]}]}
    (result,) = user.find(marker="recipe-result").elements
    assert result.text == "Updated Step 2 — click Save."


async def test_use_then_save_writes_the_file(user, testdb, tmp_path,
                                              monkeypatch):
    """The rewritten editor content runs through the existing Validate
    -> Save flow (the D5.4 pattern): the file is written (and never
    committed - D4)."""
    service = "svc-repc"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service)
    await _open_repair(user, testdb, service, seed["run"])

    user.find(marker="recipe-use-1").click()
    user.find(marker="recipe-save").click()

    (editor,) = user.find(marker="recipe-editor").elements
    assert seed["path"].read_text(encoding="utf-8") == editor.value
    (result,) = user.find(marker="recipe-result").elements
    assert "Saved" in result.text
    assert "committed" not in result.text
    # The written file carries the candidate's locator.
    written = yaml.safe_load(seed["path"].read_text(encoding="utf-8"))
    assert written["services"][0]["steps"][1]["methods"][0] == {
        "method": "get_by_role",
        "arguments": [{"role": "button"}, {"name": "Sign in"},
                      {"exact": True}],
    }


async def test_goto_step_shows_the_disabled_picker_and_hint(user, testdb,
                                                            tmp_path,
                                                            monkeypatch):
    """A failed step without a locator prefix (the ``goto`` step): the
    picker is disabled with the not-repairable hint (the YAML path) -
    the failure panel itself still renders."""
    service = "svc-repd"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            step_number=1)
    await _open_repair(user, testdb, service, seed["run"])

    (step,) = user.find(marker="recipe-failure-step").elements
    assert step.text == "Step 1: Open the mock site landing page."
    await user.should_not_see(marker="recipe-failure-locator")
    (hint,) = user.find(marker="recipe-repair-hint").elements
    assert "cannot be candidate-repaired" in hint.text
    (use1,) = user.find(marker="recipe-use-1").elements
    (use2,) = user.find(marker="recipe-use-2").elements
    assert not use1.enabled and not use2.enabled
    # A disabled Use button leaves the editor content untouched.
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service, REPAIR_RECIPE)


async def test_wait_user_pause_disables_the_picker_with_a_hint(user, testdb,
                                                               tmp_path,
                                                               monkeypatch):
    """A pause that is not a step failure (``wait_user``): the picker is
    disabled with the not-a-step-failure hint even though the context
    carries candidate elements."""
    service = "svc-repe"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            kind="wait_user")
    await _open_repair(user, testdb, service, seed["run"])

    await user.should_not_see(marker="recipe-failure-step")
    (hint,) = user.find(marker="recipe-repair-hint").elements
    assert "not a step failure" in hint.text
    assert len(user.find(marker="recipe-candidate-row").elements) == 1
    (use1,) = user.find(marker="recipe-use-1").elements
    assert not use1.enabled


# ---- manual mode 5e: the proposal review path (?proposal=<run_id>) ------

PROPOSAL_START = "https://portal.example/login"
PROPOSAL_PAGE = "https://portal.example/konto"
PROPOSAL_LISTING = "https://portal.example/rechnungen"


def _proposal_trace(run_id: int) -> dict:
    """A synthetic capture trace (the runner's ``capture_trace.json``
    shape) that trains a valid proposal: the start navigation, the
    navigation-triggering click, the invoice click, and the download
    event (the trainer's skeleton + ``expect_download`` output)."""
    return {
        "run_id": run_id, "captured": True, "started_at": None,
        "ended_at": None,
        "events": [
            {"type": "navigation", "url": PROPOSAL_START, "title": None,
             "ts": 1.0, "elements": []},
            {"type": "click", "ts": 2.0,
             "el": {"tag": "a", "role": "link", "name": "Rechnungen",
                    "label": None, "text": "Rechnungen", "url": PROPOSAL_PAGE,
                    "rect": None}},
            {"type": "navigation", "url": PROPOSAL_LISTING, "title": None,
             "ts": 3.0, "elements": []},
            {"type": "click", "ts": 4.0,
             "el": {"tag": "a", "role": None, "name": None, "label": None,
                    "text": "Rechnung 2026", "url": PROPOSAL_LISTING,
                    "rect": None}},
            {"type": "download", "url": PROPOSAL_LISTING,
             "suggested_filename": "rechnung_2026.pdf", "ts": 5.0},
        ],
    }


def _login_trace(run_id: int) -> dict:
    """A synthetic capture trace that holds a credential-fill login
    section (the trainer's shared detection rule): the start navigation,
    the two credential change events (the labels match the variable
    keyword map), the submit click + its navigation, the post-login
    invoice click + navigation, and the download event (the trainer's
    login-block + ``expect_download`` output)."""
    return {
        "run_id": run_id, "captured": True, "started_at": None,
        "ended_at": None,
        "events": [
            {"type": "navigation", "url": PROPOSAL_START, "title": None,
             "ts": 1.0, "elements": []},
            {"type": "change", "ts": 2.0,
             "el": {"tag": "input", "role": "textbox",
                    "name": "Benutzername", "label": "Benutzername",
                    "text": None, "url": PROPOSAL_START, "rect": None}},
            {"type": "change", "ts": 3.0,
             "el": {"tag": "input", "role": "textbox", "name": "Passwort",
                    "label": "Passwort", "text": None,
                    "url": PROPOSAL_START, "rect": None}},
            {"type": "click", "ts": 4.0,
             "el": {"tag": "button", "role": "button", "name": "Anmelden",
                    "label": None, "text": "Anmelden",
                    "url": PROPOSAL_START, "rect": None}},
            {"type": "navigation", "url": PROPOSAL_PAGE, "title": None,
             "ts": 5.0, "elements": []},
            {"type": "click", "ts": 6.0,
             "el": {"tag": "a", "role": "link", "name": "Rechnungen",
                    "label": None, "text": "Rechnungen",
                    "url": PROPOSAL_PAGE, "rect": None}},
            {"type": "navigation", "url": PROPOSAL_LISTING, "title": None,
             "ts": 7.0, "elements": []},
            {"type": "download", "url": PROPOSAL_LISTING,
             "suggested_filename": "rechnung_2026.pdf", "ts": 8.0},
        ],
    }


def _seed_proposal_run(tmp_path, monkeypatch, testdb, service: str,
                       with_proposal: bool, trace: dict = None) -> dict:
    """The current recipe + an ended manual run (the session page's
    **Review generated recipe** link target); the trainer's proposal
    (``train_recipe`` on the synthetic trace) is written to the run's
    data dir only when ``with_proposal`` (a trace without a download
    event trains none), and the capture trace file only when ``trace``
    is given (the protected-login panel's predicate + retrain source).
    The run's data dir is isolated under ``tmp_path`` (every UI test
    gets a fresh DB, so run ids restart at 1 - the session-shared
    ``RUN_DIR`` would leak a sibling test's proposal into a missing-file
    assertion)."""
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    run_dir_root = tmp_path / "runs"
    monkeypatch.setattr(config, "RUN_DIR", run_dir_root)
    run = testdb.create_run(seed["task"])
    testdb.update_run(run, result="success", ended_at="2026-10-15 08:00:00",
                      pause_reason="manual")
    if with_proposal or trace is not None:
        run_dir = run_dir_root / str(run)
        run_dir.mkdir(parents=True, exist_ok=True)
    if with_proposal:
        ok, error, text = train_recipe(_proposal_trace(run), service,
                                       start_url=PROPOSAL_START)
        assert ok, error
        (run_dir / MANUAL_PROPOSAL_FILENAME).write_text(text,
                                                        encoding="utf-8")
        seed["proposal_text"] = text
    if trace is not None:
        (run_dir / MANUAL_TRACE_FILENAME).write_text(
            json.dumps(trace, ensure_ascii=False), encoding="utf-8")
    seed["run"] = run
    return seed


async def test_proposal_preload_loads_the_proposal_with_the_banner(
        user, testdb, tmp_path, monkeypatch):
    """Opened with ``?proposal=<run_id>``: the editor preloads the run's
    trainer proposal (not the current recipe) under the review banner
    (manual mode 5e)."""
    service = "svc-proa"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-proposal-banner", retries=10)

    (banner,) = user.find(marker="recipe-proposal-banner").elements
    assert banner.text == (f"Generated from run {seed['run']} — review, "
                           "then save to activate")
    await user.should_not_see(marker="recipe-proposal-hint")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == seed["proposal_text"]
    assert editor.value != _recipe(service)
    assert "expect_download" in editor.value


async def test_proposal_hint_for_an_unknown_run_id(user, testdb, tmp_path,
                                                   monkeypatch):
    """``?proposal=<id>`` for a run that does not exist: the hint is
    shown and the editor loads the current recipe (the proposal path
    never breaks the editor)."""
    service = "svc-prob"
    _seed_recipe(tmp_path, monkeypatch, testdb, service)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal=99999")
    await user.should_see(marker="recipe-proposal-hint", retries=10)

    (hint,) = user.find(marker="recipe-proposal-hint").elements
    assert "No run with id 99999 exists" in hint.text
    await user.should_not_see(marker="recipe-proposal-banner")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)


async def test_proposal_hint_for_a_run_without_the_file(user, testdb,
                                                        tmp_path,
                                                        monkeypatch):
    """``?proposal=<id>`` for a real run whose capture trace trained no
    proposal (no download event): the hint is shown and the editor loads
    the current recipe."""
    service = "svc-proc"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=False)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-proposal-hint", retries=10)

    (hint,) = user.find(marker="recipe-proposal-hint").elements
    assert "No generated recipe proposal for this run" in hint.text
    await user.should_not_see(marker="recipe-proposal-banner")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)


async def test_saving_a_preloaded_proposal_goes_through_the_existing_gate(
        user, testdb, tmp_path, monkeypatch):
    """Saving the preloaded proposal runs the existing Validate -> Save
    flow unchanged (manual mode 5e): the proposal text is written to the
    recipe file, the success result shows, and the post-save Run now
    section is built."""
    service = "svc-prod"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-save", retries=10)

    user.find(marker="recipe-save").click()

    assert seed["path"].read_text(encoding="utf-8") == seed["proposal_text"]
    (result,) = user.find(marker="recipe-result").elements
    assert result.text == f"Saved {seed['path'].name}."
    assert "committed" not in result.text
    await user.should_see(marker="recipe-test-run")


async def test_saving_a_broken_preloaded_proposal_writes_nothing(
        user, testdb, tmp_path, monkeypatch):
    """A preloaded proposal broken while fine-tuning: Validate and Save
    show the error and write nothing (the existing gate, unchanged)."""
    service = "svc-roe"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-editor", retries=10)

    (editor,) = user.find(marker="recipe-editor").elements
    editor.value = "services: [broken"
    user.find(marker="recipe-validate").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "invalid YAML" in result.text

    user.find(marker="recipe-save").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "invalid YAML" in result.text
    assert seed["path"].read_text(encoding="utf-8") == _recipe(service)
    await user.should_not_see(marker="recipe-run-now")


# ---- C7 proposal review: the protected-login panel (?proposal=) ---------

async def test_login_panel_shown_when_the_trace_has_a_login_section(
        user, testdb, tmp_path, monkeypatch):
    """Opened with ``?proposal=<run_id>`` whose capture trace holds a
    credential-fill login section: the protected-login panel renders
    above the proposal (the title, the marker input, the optional
    max-failures input, the Train action) - the preloaded proposal
    still keeps the wait_user login."""
    service = "svc-loga"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True, trace=_login_trace(1))
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-login-panel-title", retries=10)

    (title,) = user.find(marker="recipe-login-panel-title").elements
    assert title.text == f"Protected login (run {seed['run']})"
    await user.should_see(marker="recipe-login-marker")
    await user.should_see(marker="recipe-login-failures")
    await user.should_see(marker="recipe-login-train")
    # The preloaded proposal is the pre-retrain one (no protected login block yet).
    (editor,) = user.find(marker="recipe-editor").elements
    assert "expect_download" in editor.value
    assert "method: login" not in editor.value


async def test_login_panel_hidden_without_a_login_section(user, testdb,
                                                          tmp_path,
                                                          monkeypatch):
    """A run whose capture trace holds no credential fill (the plain
    proposal trace): the protected-login panel is absent (the wait_user
    proposal is the only outcome for that trace)."""
    service = "svc-logb"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True,
                              trace=_proposal_trace(1))
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-login-panel")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == seed["proposal_text"]


async def test_login_panel_absent_without_a_trace_file(user, testdb,
                                                       tmp_path,
                                                       monkeypatch):
    """A run with a proposal but no capture trace file on disk (a
    corrupt/missing trace): the panel is absent, the proposal still
    preloads."""
    service = "svc-logc"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-login-panel")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == seed["proposal_text"]


async def test_train_action_produces_the_login_block_proposal(
        user, testdb, tmp_path, monkeypatch):
    """The panel's **Train protected login** with a selector marker: the
    trainer re-runs on the run's trace, the editor reloads with the
    login-block proposal (the phased ``login`` step with the success
    locator, the credential preparations, the submit), and the run's
    proposal file is updated (the review link stays current)."""
    service = "svc-logd"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True, trace=_login_trace(1))
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-login-marker", retries=10)

    (marker,) = user.find(marker="recipe-login-marker").elements
    marker.value = "#account-menu"
    user.find(marker="recipe-login-train").click()

    (editor,) = user.find(marker="recipe-editor").elements
    steps = yaml.safe_load(editor.value)["services"][0]["steps"]
    login = next(s for s in steps if s["methods"][0]["method"] == "login")
    assert login["methods"][0]["arguments"][0] == \
        {"success": {"selector": "#account-menu"}}
    assert [p["methods"][-1]["arguments"][0]["value"]
            for p in login["steps"]] == ["{{USERNAME}}", "{{PASSWORD}}"]
    assert login["submit"]["methods"][-1]["method"] == "click"
    (result,) = user.find(marker="recipe-result").elements
    assert "protected-login proposal is loaded" in result.text
    # The step tree re-rendered with the login block.
    await user.should_see(content="Log in with the vault credentials.")
    # The run's proposal file carries the login block now.
    proposal_file = config.RUN_DIR / str(seed["run"]) \
        / MANUAL_PROPOSAL_FILENAME
    reloaded = yaml.safe_load(proposal_file.read_text(encoding="utf-8"))
    assert any(s["methods"][0]["method"] == "login"
               for s in reloaded["services"][0]["steps"])


async def test_train_action_with_a_role_marker_and_max_failures(
        user, testdb, tmp_path, monkeypatch):
    """The ``role:<role>:<name>`` marker spelling plus an explicit
    max_failures: the login block carries both (the budget option is an
    argument of the login method)."""
    service = "svc-loge"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True, trace=_login_trace(1))
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-login-marker", retries=10)

    (marker,) = user.find(marker="recipe-login-marker").elements
    marker.value = "role:link:Mein Account"
    (failures,) = user.find(marker="recipe-login-failures").elements
    failures.value = 5
    user.find(marker="recipe-login-train").click()

    (editor,) = user.find(marker="recipe-editor").elements
    steps = yaml.safe_load(editor.value)["services"][0]["steps"]
    login = next(s for s in steps if s["methods"][0]["method"] == "login")
    args = login["methods"][0]["arguments"]
    assert args[0] == {"success": {"role": "link", "name": "Mein Account"}}
    assert {"max_failures": 5} in args


async def test_train_action_rejects_an_invalid_marker(user, testdb, tmp_path,
                                                      monkeypatch):
    """An empty or malformed marker: the error is shown inline, the
    editor keeps the preloaded wait_user proposal, and the run's
    proposal file is untouched."""
    service = "svc-logf"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True, trace=_login_trace(1))
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-login-train", retries=10)

    user.find(marker="recipe-login-train").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "invalid success marker" in result.text

    (marker,) = user.find(marker="recipe-login-marker").elements
    marker.value = "role:onlyrole"
    user.find(marker="recipe-login-train").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "role:<role>:<name>" in result.text

    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == seed["proposal_text"]
    proposal_file = config.RUN_DIR / str(seed["run"]) \
        / MANUAL_PROPOSAL_FILENAME
    assert proposal_file.read_text(encoding="utf-8") == seed["proposal_text"]


async def test_train_then_save_goes_through_the_existing_gate(
        user, testdb, tmp_path, monkeypatch):
    """After a successful retrain, the existing Validate -> Save flow
    activates the login-block proposal (the file is written, the Run now
    section is built)."""
    service = "svc-logg"
    seed = _seed_proposal_run(tmp_path, monkeypatch, testdb, service,
                              with_proposal=True, trace=_login_trace(1))
    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={seed['run']}")
    await user.should_see(marker="recipe-login-marker", retries=10)

    (marker,) = user.find(marker="recipe-login-marker").elements
    marker.value = "#account-menu"
    user.find(marker="recipe-login-train").click()
    user.find(marker="recipe-save").click()

    (editor,) = user.find(marker="recipe-editor").elements
    assert seed["path"].read_text(encoding="utf-8") == editor.value
    (result,) = user.find(marker="recipe-result").elements
    assert "Saved" in result.text
    await user.should_see(marker="recipe-test-run")


# ---- Goto-first contract repair (sparring-window Step 8) --------------

async def test_goto_contract_failure_shows_the_repair_offer(
        user, testdb, tmp_path, monkeypatch):
    """Validate (or Save) on a goto-less recipe: the gate's goto
    contract error is shown and the repair offer appears - the vault
    cannot be reached in the test DB, so the URL input stays empty for
    a manual entry. Nothing is written."""
    service = "svc-gota"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service,
                        template=GOTOLESS_RECIPE)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    # The offer is hidden until the gate fails with the contract error.
    await user.should_not_see(marker="recipe-goto-repair")
    user.find(marker="recipe-validate").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "first step is not a goto" in result.text
    await user.should_see(marker="recipe-goto-repair")
    (url_input,) = user.find(marker="recipe-goto-url").elements
    assert url_input.value in (None, "")
    # The Save path shows the offer too (and writes nothing).
    user.find(marker="recipe-save").click()
    await user.should_see(marker="recipe-goto-repair")
    assert seed["path"].read_text(encoding="utf-8") == \
        _recipe(service, GOTOLESS_RECIPE)


async def test_goto_repair_prefills_the_vault_login_uri(
        user, testdb, tmp_path, monkeypatch):
    """When the vault item's login URI can be resolved, the repair
    input is prefilled with it (fetched once when the offer appears)."""
    service = "svc-gotb"
    _seed_recipe(tmp_path, monkeypatch, testdb, service,
                 template=GOTOLESS_RECIPE)
    monkeypatch.setattr(
        ui_recipes, "_vault_login_url",
        lambda db, svc, tasks: "https://portal.example/login")
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-validate", retries=10)

    user.find(marker="recipe-validate").click()
    (url_input,) = user.find(marker="recipe-goto-url").elements
    assert url_input.value == "https://portal.example/login"


async def test_goto_repair_prepends_the_goto_and_revalidates(
        user, testdb, tmp_path, monkeypatch):
    """**Prepend goto**: the editor is rewritten with the goto step at
    the top (renumbered), the gate is re-run and passes, and the offer
    disappears. An empty URL is an inline error, the editor is
    untouched."""
    service = "svc-gotc"
    _seed_recipe(tmp_path, monkeypatch, testdb, service,
                 template=GOTOLESS_RECIPE)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-validate", retries=10)
    user.find(marker="recipe-validate").click()

    # No URL yet: the action is an inline error, the editor unchanged.
    user.find(marker="recipe-goto-prepend").click()
    (result,) = user.find(marker="recipe-result").elements
    assert "enter the service page URL" in result.text
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service, GOTOLESS_RECIPE)
    await user.should_see(marker="recipe-goto-repair")

    (url_input,) = user.find(marker="recipe-goto-url").elements
    url_input.value = "http://127.0.0.1:8787/happy/login"
    user.find(marker="recipe-goto-prepend").click()
    (result,) = user.find(marker="recipe-result").elements
    assert result.text == "Valid."
    await user.should_not_see(marker="recipe-goto-repair")
    doc = yaml.safe_load(editor.value)
    steps = doc["services"][0]["steps"]
    assert steps[0]["methods"] == [
        {"method": "goto",
         "arguments": [{"url": "http://127.0.0.1:8787/happy/login"}]}]
    assert steps[0]["step"] == 1
    assert steps[1]["step"] == 2


async def test_goto_repair_save_writes_the_repaired_recipe(
        user, testdb, tmp_path, monkeypatch):
    """The repaired editor content goes through the existing Save gate
    (the file is written with the goto step at the top)."""
    service = "svc-gotd"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service,
                        template=GOTOLESS_RECIPE)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-validate", retries=10)
    user.find(marker="recipe-validate").click()
    (url_input,) = user.find(marker="recipe-goto-url").elements
    url_input.value = "http://127.0.0.1:8787/happy/login"
    user.find(marker="recipe-goto-prepend").click()
    user.find(marker="recipe-save").click()

    (editor,) = user.find(marker="recipe-editor").elements
    assert seed["path"].read_text(encoding="utf-8") == editor.value
    (result,) = user.find(marker="recipe-result").elements
    assert "Saved" in result.text
    await user.should_see(marker="recipe-test-run")


# ---- Recipe Library W5 (the pre-install preview stage) -----------------

def _sha(text: str) -> str:
    """The entry's sha256 pin of ``text`` (the index pins the raw file
    bytes; the sha check lives in the real fetcher, which the W5 tests
    stub, so the pin is asserted for consistency only)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cat_entry(key: str, text: str = None) -> dict:
    """One catalog index entry (Design contract section 2 of the plan)."""
    return {
        "service": key,
        "name": key.replace("_", " "),
        "description": "The catalog copy of the recipe.",
        "sha256": _sha(text) if text else "0" * 64,
        "version": "2",
        "origin": "community",
        "updated": "2026-12-01",
        "source": ("https://github.com/s-t-e-f-a-n/"
                   "billcollector-recipes"),
    }


def _stub_index(monkeypatch, entries=(), error=None) -> list:
    """A deterministic ``catalog.fetch_index`` for the preview's index
    lookup (W5): the real fetch is impossible in the suite (the conftest
    socket guard allows loopback only). Returns the list of requested
    URLs."""
    calls: list = []

    def fake(url, timeout=10):
        calls.append(url)
        return list(entries), error

    monkeypatch.setattr(catalog, "fetch_index", fake)
    return calls


def _stub_file(monkeypatch, text: str = None,
               error: str = None) -> list:
    """A deterministic ``catalog.fetch_recipe_file`` (the preview's file
    fetch and the install gate's fetch): returns the given recipe text
    without a network round trip; the full validation gate and the write
    in the install still run for real. Returns the list of requested
    URLs."""
    calls: list = []

    def fake(url, entry, timeout=15):
        calls.append(url)
        return text, error

    monkeypatch.setattr(catalog, "fetch_recipe_file", fake)
    return calls


def _empty_recipe_dir(tmp_path, monkeypatch) -> Path:
    """A per-test temp RECIPE_DIR with no recipe files (the W5
    pre-install state: the service's file is missing)."""
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    return recipe_dir


async def test_preview_renders_and_install_writes_the_file(
        user, testdb, tmp_path, monkeypatch):
    """No local file + a catalog entry: the read-only preview renders
    the entry's metadata, the step summary, and the trust note instead
    of the editor (the ``?proposal=`` preload is editor-only and did not
    run); **Install** runs the full catalog gate and writes the file,
    and the page re-opened after the (client-side) navigation shows the
    editor with the installed content."""
    service = "svc_prev"
    _empty_recipe_dir(tmp_path, monkeypatch)
    testdb.create_task(service, "user1", enabled=True, cron="0 0 1 * *")
    text = _recipe(service)
    entry = _cat_entry(service, text=text)
    index_calls = _stub_index(monkeypatch, entries=[entry])
    file_calls = _stub_file(monkeypatch, text=text)

    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal=99999")
    await user.should_see(marker="recipe-preview-name", retries=10)

    (name,) = user.find(marker="recipe-preview-name").elements
    assert name.text == "svc prev"
    await user.should_see(content="The catalog copy of the recipe.")
    (origin,) = user.find(marker="recipe-preview-origin").elements
    assert origin.text == "community"
    (version,) = user.find(marker="recipe-preview-version").elements
    assert version.text == "v2"
    (updated,) = user.find(marker="recipe-preview-updated").elements
    assert updated.text == "updated 2026-12-01"
    (source,) = user.find(marker="recipe-preview-source").elements
    assert source.props["href"] == entry["source"]
    await user.should_see(content="#1 Open the mock site landing page.")
    await user.should_see(content="goto(url=http://127.0.0.1:8787/happy/)")
    await user.should_see(content=f"Tasks: {service} / user1")
    (trust,) = user.find(marker="recipe-preview-trust").elements
    assert trust.text == ("Trust note: this recipe runs with the task's "
                          f"vault credentials for {service} user1 — read "
                          "it before installing.")
    # The preview replaces the editor; the proposal preload (editor-only)
    # did not run, and no fetch error is shown.
    await user.should_not_see(marker="recipe-editor")
    await user.should_not_see(marker="recipe-proposal-banner")
    await user.should_not_see(marker="recipe-proposal-hint")
    await user.should_not_see(marker="recipe-preview-error")
    assert len(index_calls) == 1
    assert len(file_calls) == 1

    user.find(marker="recipe-install").click()
    path = config.recipe_save_path_for(service)
    assert not path.exists()
    await user.should_see(marker="recipe-install-diff")
    await _wait(lambda: next(iter(user.find(
        marker="recipe-install-confirm").elements)).enabled,
                "preview review did not enable confirmation")
    user.find(marker="recipe-install-confirm").click()
    await _wait(lambda: path.exists(), "reviewed install did not write the file")
    assert path.read_text(encoding="utf-8") == text
    assert len(file_calls) == 2  # the preview fetch, then the review fetch

    # The success navigation is client-side (the simulation cannot run
    # it): re-open the page - the file exists now, so the editor renders
    # with the installed content and the preview is gone.
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == text
    await user.should_not_see(marker="recipe-preview")


async def test_preview_fetch_failure_keeps_the_empty_editor_state(
        user, testdb, tmp_path, monkeypatch):
    """A failed recipe-file fetch: the unchanged missing-file editor
    state plus the error line (the preview does not render)."""
    service = "svc-preva"
    _empty_recipe_dir(tmp_path, monkeypatch)
    _stub_index(monkeypatch, entries=[_cat_entry(service)])
    _stub_file(monkeypatch, error="fetch failed: HTTP 404")

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-preview-error", retries=10)

    (error,) = user.find(marker="recipe-preview-error").elements
    assert error.text == \
        "Catalog recipe fetch failed: fetch failed: HTTP 404"
    await user.should_not_see(marker="recipe-preview")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == ""
    await user.should_see(
        content=f"recipe-pw__{service}.yaml (missing)")


async def test_preview_without_a_catalog_entry_keeps_the_empty_state(
        user, testdb, tmp_path, monkeypatch):
    """The index fetched but carries no entry for the service: the
    unchanged missing-file editor state, no preview, no error line, and
    the file fetch is never attempted."""
    service = "svc-prevb"
    _empty_recipe_dir(tmp_path, monkeypatch)
    index_calls = _stub_index(monkeypatch,
                              entries=[_cat_entry("other-svc")])
    file_calls = _stub_file(monkeypatch, text=_recipe(service))

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-preview")
    await user.should_not_see(marker="recipe-preview-error")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == ""
    assert len(index_calls) == 1
    assert file_calls == []


async def test_preview_disabled_catalog_keeps_the_empty_state(
        user, testdb, tmp_path, monkeypatch):
    """A disabled catalog: no index fetch at all and the unchanged
    missing-file editor state (the preview is never attempted)."""
    service = "svc-prevc"
    _empty_recipe_dir(tmp_path, monkeypatch)
    testdb.set_setting("recipe_catalog_enabled", "0")
    index_calls = _stub_index(monkeypatch, entries=[_cat_entry(service)])
    file_calls = _stub_file(monkeypatch, text=_recipe(service))

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-preview")
    await user.should_not_see(marker="recipe-preview-error")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == ""
    assert index_calls == []
    assert file_calls == []


# ---- Recipe Library W6 (the catalog card on the editor) ----------------

@pytest.fixture(autouse=True)
def degraded_catalog(monkeypatch):
    """The pre-W7 state for every test in the file: the built-in URL
    404s until the official repo exists, no cache yet. The card branch
    (W6) fetches the index on every editor page load (the preview
    branch, W5, does the same for the no-file state), so the real
    fetch is stubbed file-wide (the conftest socket guard allows
    loopback only); the W5/W6 tests override this stub with their own
    entries. Returns the list of requested URLs (empty by default)."""
    return _stub_index(monkeypatch, error="fetch failed: HTTP 404")


async def test_card_offers_update_when_the_local_file_differs(
        user, testdb, tmp_path, monkeypatch):
    """Local file + an entry whose sha256 pin differs from the file
    (``update_available``): the card renders under the header row with
    the entry's origin badge, version, ``updated``, ``source`` link and
    the state, the editor stays unchanged, and **Update** offers the
    D4 overwrite confirmation - **Cancel** keeps the file (and fetches
    nothing), **Replace** overwrites it via the full catalog gate."""
    service = "svc-card"
    local = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    updated_text = _edited(service)
    entry = _cat_entry(service, text=updated_text)
    _stub_index(monkeypatch, entries=[entry])
    file_calls = _stub_file(monkeypatch, text=updated_text)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-catalog-origin", retries=10)

    (origin,) = user.find(marker="recipe-catalog-origin").elements
    assert origin.text == "community"
    (version,) = user.find(marker="recipe-catalog-version").elements
    assert version.text == "v2"
    (updated,) = user.find(marker="recipe-catalog-updated").elements
    assert updated.text == "updated 2026-12-01"
    (source,) = user.find(marker="recipe-catalog-source").elements
    assert source.props["href"] == entry["source"]
    (state,) = user.find(marker="recipe-catalog-state").elements
    assert state.text == "Update available"
    # The card adds to the editor, never replaces it.
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)

    user.find(marker="recipe-catalog-update").click()
    await user.should_see(marker="recipe-catalog-update-message")
    (message,) = user.find(
        marker="recipe-catalog-update-message").elements
    assert message.text == (f"Replace the local recipe for {service}? "
                            "Local edits will be overwritten.")
    # Cancel keeps the local file; the preceding fetch is the diff review.
    # (The dialog's close itself is not assertable: Dialog.close sets
    # value=False, which the browserless ElementFilter does not model as
    # hidden - the file and the fetch call count are the contract.)
    user.find(marker="recipe-catalog-update-cancel").click()
    assert local["path"].read_text(encoding="utf-8") == _recipe(service)
    assert len(file_calls) == 1

    # Re-offer from a fresh page (the closed dialog's buttons would
    # still match the marker in the simulation): Replace overwrites.
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-catalog-update", retries=10)
    user.find(marker="recipe-catalog-update").click()
    await user.should_see(marker="recipe-catalog-update-diff")
    await _wait(lambda: next(iter(user.find(
        marker="recipe-catalog-update-confirm").elements)).enabled,
                "card review did not enable confirmation")
    user.find(marker="recipe-catalog-update-confirm").click()
    await _wait(
        lambda: local["path"].read_text(encoding="utf-8") == updated_text,
        "Replace did not overwrite the local recipe file")
    assert len(file_calls) == 2

    # The success navigation is client-side (the simulation cannot run
    # it): re-open the page - the editor shows the updated content and
    # the card now reads installed (no Update).
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == updated_text
    (state,) = user.find(marker="recipe-catalog-state").elements
    assert state.text == "Installed"
    await user.should_not_see(marker="recipe-catalog-update")


async def test_card_without_update_when_the_local_file_matches(
        user, testdb, tmp_path, monkeypatch):
    """Local file + an entry whose sha256 pin matches the file
    (``installed``): the card renders with the entry's metadata and the
    state, without an Update action, and the file is untouched."""
    service = "svc-carda"
    local = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    entry = _cat_entry(service, text=_recipe(service))
    _stub_index(monkeypatch, entries=[entry])
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-catalog-origin", retries=10)

    (origin,) = user.find(marker="recipe-catalog-origin").elements
    assert origin.text == "community"
    (state,) = user.find(marker="recipe-catalog-state").elements
    assert state.text == "Installed"
    await user.should_not_see(marker="recipe-catalog-update")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)
    assert local["path"].read_text(encoding="utf-8") == _recipe(service)


async def test_card_absent_without_a_catalog_entry(user, testdb, tmp_path,
                                                   monkeypatch):
    """A local file whose service the index does not carry: no card,
    the editor renders unchanged, and the index fetch ran once on the
    page load."""
    service = "svc-cardb"
    _seed_recipe(tmp_path, monkeypatch, testdb, service)
    index_calls = _stub_index(monkeypatch,
                              entries=[_cat_entry("other-svc")])
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-catalog-card")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)
    assert len(index_calls) == 1


async def test_card_absent_when_the_catalog_is_disabled(user, testdb,
                                                        tmp_path,
                                                        monkeypatch):
    """A disabled catalog: no index fetch at all and no card (the W4/W5
    guarantee holds on the editor page too)."""
    service = "svc-cardc"
    _seed_recipe(tmp_path, monkeypatch, testdb, service)
    testdb.set_setting("recipe_catalog_enabled", "0")
    index_calls = _stub_index(monkeypatch, entries=[_cat_entry(service)])
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-catalog-card")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)
    assert index_calls == []


async def test_card_absent_on_a_failed_index_fetch(user, testdb, tmp_path,
                                                   monkeypatch):
    """A failed index fetch (the pre-W7 default 404, the autouse
    stub): no card, the editor renders unchanged (the D3 hard
    guarantee)."""
    service = "svc-cardd"
    _seed_recipe(tmp_path, monkeypatch, testdb, service)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-editor", retries=10)

    await user.should_not_see(marker="recipe-catalog-card")
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value == _recipe(service)


async def test_contribute_button_gates_on_clean_automatic_run(
        user, testdb, tmp_path, monkeypatch):
    """Contribute / Push is disabled until all 5 quality gates pass,
    including a content-matched clean automatic success run (a
    ``recipe_sha256`` stamp equal to the file's current digest)."""
    service = "svc-contrib"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)

    (btn,) = user.find(marker="recipe-contribute-btn").elements
    assert btn.enabled is False

    # A run is evidence only for the exact content it executed: stamp it
    # with the file's current digest so the verified-run gate passes.
    file_sha = hashlib.sha256(seed["path"].read_bytes()).hexdigest()
    rid = testdb.create_run(seed["task"])
    testdb.update_run(rid, result="success", recipe_sha256=file_sha)

    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)
    (btn2,) = user.find(marker="recipe-contribute-btn").elements
    assert btn2.enabled is True


def _verified_run(testdb, seed) -> int:
    """A content-matched clean automatic success run (the verified-run
    gate evidence) for the seeded recipe file."""
    file_sha = hashlib.sha256(seed["path"].read_bytes()).hexdigest()
    rid = testdb.create_run(seed["task"])
    testdb.update_run(rid, result="success", recipe_sha256=file_sha)
    return rid


async def test_contribute_push_hidden_without_github_token(
        user, testdb, tmp_path, monkeypatch):
    """Mode A (the one-click PR push) is hidden without a GITHUB_TOKEN:
    the dialog keeps only the copy-paste Mode B block."""
    service = "svc-noauth"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    _verified_run(testdb, seed)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)

    user.find(marker="recipe-contribute-btn").click()
    await user.should_see(marker="recipe-contribute-dialog-title")

    await user.should_not_see(marker="recipe-contribute-push")
    await user.should_not_see(marker="recipe-contribute-target")


async def test_contribute_push_shown_with_token_and_target_label(
        user, testdb, tmp_path, monkeypatch):
    """With GITHUB_TOKEN set and the default catalog (a
    raw.githubusercontent index URL), Mode A is offered and the dialog
    names the derived target repository."""
    service = "svc-withauth"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    _verified_run(testdb, seed)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)

    user.find(marker="recipe-contribute-btn").click()
    await user.should_see(marker="recipe-contribute-push")
    (target,) = user.find(marker="recipe-contribute-target").elements
    assert "s-t-e-f-a-n/billcollector-recipes" in target.text


async def test_contribute_push_reverifies_gates_before_pushing(
        user, testdb, tmp_path, monkeypatch):
    """The push worker re-checks the quality gates in the worker thread
    (D6): a file that stops validating after the dialog opened is
    never pushed."""
    from billcollector import gitcommit

    service = "svc-reverify"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    _verified_run(testdb, seed)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    pushed = []

    def fake_contribute(*args, **kwargs):
        pushed.append((args, kwargs))
        return True, "https://github.com/s-t-e-f-a-n/billcollector-recipes/pull/1"

    monkeypatch.setattr(gitcommit, "contribute_recipe_pr", fake_contribute)

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)
    user.find(marker="recipe-contribute-btn").click()
    await user.should_see(marker="recipe-contribute-push")

    # The dialog is open; the file then stops validating (a gate is
    # stale at click time). The push click only reveals the confirm row;
    # the worker re-checks the gates when Confirm push is clicked.
    seed["path"].write_text("not: [valid yaml", encoding="utf-8")
    user.find(marker="recipe-contribute-push").click()
    await user.should_see(marker="recipe-contribute-confirm")
    user.find(marker="recipe-contribute-confirm").click()
    await user.should_see(content="quality gates no longer pass", retries=10)
    assert pushed == []


async def test_contribute_summary_enriched_with_filename_sha_and_index_entry(
        user, testdb, tmp_path, monkeypatch):
    """The Contribute dialog PR summary names the recipe file and its
    sha256, and renders the ready-to-paste index.json entry for a new
    recipe (no catalog entry, empty cache)."""
    service = "svc-sumnew"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    _verified_run(testdb, seed)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    local_sha = hashlib.sha256(seed["path"].read_bytes()).hexdigest()

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)
    user.find(marker="recipe-contribute-btn").click()
    await user.should_see(marker="recipe-contribute-summary")

    (summary,) = user.find(marker="recipe-contribute-summary").elements
    assert f"recipe({service}): add recipe" in summary.value
    assert f"- Recipe file: {config.RECIPE_PREFIX}{service}.yaml" in summary.value
    assert f"- Recipe sha256: {local_sha}" in summary.value

    (code,) = user.find(marker="recipe-contribute-index-entry").elements
    assert f'"service": "{service}"' in code.content
    assert '"origin": "community"' in code.content
    assert local_sha in code.content


async def test_contribute_summary_update_title_when_catalog_entry_exists(
        user, testdb, tmp_path, monkeypatch):
    """When the catalog already carries an entry for the service (a
    non-empty sha256 pin), the PR summary titles the contribution as an
    update, not an add."""
    service = "svc-sumupd"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    _verified_run(testdb, seed)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    entry = _cat_entry(service, text=_edited(service))
    _stub_index(monkeypatch, entries=[entry])

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)
    user.find(marker="recipe-contribute-btn").click()
    await user.should_see(marker="recipe-contribute-summary")

    (summary,) = user.find(marker="recipe-contribute-summary").elements
    assert f"recipe({service}): update recipe" in summary.value


async def test_contribute_push_reveals_confirm_before_pushing(
        user, testdb, tmp_path, monkeypatch):
    """The Push button only reveals the confirmation row; the push
    worker runs only when Confirm push is clicked."""
    from billcollector import gitcommit

    service = "svc-confirm"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    _verified_run(testdb, seed)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    pushed = []

    def fake_contribute(*args, **kwargs):
        pushed.append(1)
        return True, "https://github.com/s-t-e-f-a-n/billcollector-recipes/pull/2"

    monkeypatch.setattr(gitcommit, "contribute_recipe_pr", fake_contribute)

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)
    user.find(marker="recipe-contribute-btn").click()
    await user.should_see(marker="recipe-contribute-push")

    # The confirm row is hidden until the Push click; the push does not
    # run on the Push click.
    await user.should_not_see(marker="recipe-contribute-confirm")
    user.find(marker="recipe-contribute-push").click()
    await user.should_see(marker="recipe-contribute-confirm")
    assert pushed == []

    # Confirm push runs the worker; the success hint explains the
    # next steps and tracks the PR.
    user.find(marker="recipe-contribute-confirm").click()
    await user.should_see(content="PR opened:", retries=10)
    await user.should_see(content="What happens next:")
    assert len(pushed) == 1


async def test_contribute_push_failure_shows_write_access_hint(
        user, testdb, tmp_path, monkeypatch):
    """A failed push whose redacted tail signals a missing write
    permission shows the write-access hint (referencing the docs and
    the copy-paste Mode B)."""
    from billcollector import gitcommit

    service = "svc-denied"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    _verified_run(testdb, seed)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    def fake_contribute(*args, **kwargs):
        return False, ("remote rejected: 403 - access denied (the token "
                       "lacks write access)")

    monkeypatch.setattr(gitcommit, "contribute_recipe_pr", fake_contribute)

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)
    user.find(marker="recipe-contribute-btn").click()
    user.find(marker="recipe-contribute-push").click()
    await user.should_see(marker="recipe-contribute-confirm")
    user.find(marker="recipe-contribute-confirm").click()
    await user.should_see(content="Push failed:", retries=10)
    await user.should_see(content="lacks write access")
    await user.should_see(content="doc/RECIPE_AUTHORING.md")


async def test_mark_login_graceful_immediately_refreshes_quality_checker(
        user, testdb, tmp_path, monkeypatch):
    """Clicking 'Mark login steps graceful' immediately clears the semantic
    warning in the Quality Checker without requiring a page reload."""
    service = "svc-livechk"
    legacy_yaml = (
        '$schema: "recipe-pw-schema.yaml"\n'
        "services:\n"
        f"  - serviceName: {service}\n"
        "    steps:\n"
        "      - step: 1\n"
        "        description: Open\n"
        "        methods:\n"
        "          - method: goto\n"
        "            arguments:\n"
        '              - url: "https://portal.example/"\n'
        "      - step: 2\n"
        "        description: Fill password\n"
        "        methods:\n"
        "          - method: locator\n"
        "            arguments:\n"
        '              - selector: "#pw"\n'
        "          - method: fill\n"
        "            arguments:\n"
        '              - value: "{{PASSWORD}}"\n'
    )
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    seed["path"].write_text(legacy_yaml, encoding="utf-8")
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")

    await user.should_see(content="Login steps may fail")
    user.find(marker="recipe-validate").click()
    user.find(marker="recipe-mark-login-graceful").click()
    await user.should_see(content="Semantic checks clean: No semantic warnings")
    await user.should_see(content="Unsaved edits")
    assert seed["path"].exists()


async def test_catalog_card_renders_incompatible_state_with_disabled_update(
        user, testdb, tmp_path, monkeypatch):
    """When a catalog entry requires a newer BillCollector version, the
    catalog card shows the requirement and disables the Update button."""
    from billcollector import catalog

    service = "svc-incompat"
    testdb.set_setting("recipe_catalog_enabled", "true")
    _seed_recipe(tmp_path, monkeypatch, testdb, service)
    entry = {
        "service": service,
        "origin": "community",
        "version": "2.0",
        "sha256": "f" * 64,
        "min_billcollector": "9.9.0",
    }
    monkeypatch.setattr(catalog, "fetch_index", lambda url, timeout=10: ([entry], None))
    monkeypatch.setattr(
        catalog, "fetch_index_full",
        lambda url, timeout=10, deadline=None: ([entry], None, "2026-12-24T00:00:00Z", False),
    )
    monkeypatch.setattr(catalog.version, "resolve_version", lambda: "v0.9")

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")

    await user.should_see(content="Requires BillCollector >= 9.9.0")
    (btn,) = user.find(marker="recipe-catalog-update").elements
    assert "disable" in btn._props


async def test_contribute_dialog_includes_version_and_verified_at_trailers(
        user, testdb, tmp_path, monkeypatch):
    """The Contribute dialog PR summary includes BillCollector-Version,
    Recipe-Schema, and Verified-At."""
    from billcollector import version as bc_version

    service = "svc-contrib-ver"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    # A clean content-matched success run unlocks the Contribute gate.
    file_sha = hashlib.sha256(seed["path"].read_bytes()).hexdigest()
    rid = testdb.create_run(seed["task"])
    testdb.update_run(rid, result="success", recipe_sha256=file_sha)
    monkeypatch.setattr(bc_version, "resolve_version", lambda: "v0.9-6-g7d1f848")

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-contribute-btn", retries=10)

    user.find(marker="recipe-contribute-btn").click()
    (summary,) = user.find(marker="recipe-contribute-summary").elements
    assert "BillCollector-Version: v0.9-6-g7d1f848" in summary.value
    assert "Recipe-Schema: 1" in summary.value
    assert "Verified-At:" in summary.value


async def test_recipe_test_run_rerecord_and_catalog_preview_diff(
        user, testdb, tmp_path, monkeypatch):
    from billcollector.orchestrator import Orchestrator

    service = "svc-ui-actions"
    testdb.set_setting("recipe_catalog_enabled", "true")
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    remote_yaml = seed["path"].read_text(encoding="utf-8") + "\n# catalog update\n"
    entry = {
        "service": service,
        "origin": "community",
        "version": "2.0",
        "sha256": "e" * 64,
    }
    monkeypatch.setattr(catalog, "fetch_index", lambda url, timeout=10: ([entry], None))
    monkeypatch.setattr(
        catalog, "fetch_index_full",
        lambda url, timeout=10, deadline=None: ([entry], None, "2026-12-24T00:00:00Z", False),
    )
    fetched = []
    monkeypatch.setattr(
        catalog, "fetch_recipe_file",
        lambda url, e, timeout=15: (fetched.append(e["service"]), (remote_yaml, None))[1],
    )
    started = []

    async def fake_start(self, tid, date_from=None, manual=False,
                         reset_profile=False):
        started.append((tid, manual, reset_profile))
        testdb.create_run(tid)
        return True

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-catalog-update", retries=10)

    user.find(marker="recipe-catalog-update").click()
    await user.should_see(marker="recipe-catalog-update-diff")
    await user.should_see("+# catalog update", retries=10)
    assert fetched == [service]
    user.find(marker="recipe-catalog-update-cancel").click()

    user.find(marker="recipe-rerecord").click()
    await user.should_see(marker="recipe-rerecord-dialog")
    await user.should_see(marker="recipe-rerecord-reset-profile")
    user.find(marker="recipe-rerecord-confirm").click()
    await asyncio.sleep(0.05)
    assert started == [(seed["task"], True, False)]

    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-rerecord", retries=10)
    user.find(marker="recipe-rerecord").click()
    await user.should_see(marker="recipe-rerecord-dialog")
    (switch_el,) = user.find(marker="recipe-rerecord-reset-profile").elements
    switch_el.value = True
    user.find(marker="recipe-rerecord-confirm").click()
    await asyncio.sleep(0.05)
    assert started[-1] == (seed["task"], True, True)

    await user.open(f"/recipes/{service}")
    await user.should_see(marker="recipe-test-run", retries=10)
    user.find(marker="recipe-test-run").click()
    await asyncio.sleep(0.05)
    assert started[-1] == (seed["task"], False, False)
    newest = testdb.list_runs(seed["task"])[0]["id"]
    await user.should_see(f"Run {newest}", retries=10)


async def test_candidate_use_updates_all_matching_steps(
        user, testdb, tmp_path, monkeypatch):
    import json

    service = "svc-multi-step"
    multi_yaml = (
        '$schema: "recipe-pw-schema.yaml"\n'
        "services:\n"
        f'- serviceName: "{service}"\n'
        '  description: "Multi-step matching test."\n'
        "  steps:\n"
        "  - step: 1\n"
        "    methods:\n"
        '    - method: "goto"\n'
        "      arguments:\n"
        '      - url: "https://example.test/login"\n'
        "  - step: 2\n"
        "    methods:\n"
        '    - method: "get_by_placeholder"\n'
        "      arguments:\n"
        '      - text: "Passwort"\n'
        '    - method: "click"\n'
        "  - step: 3\n"
        "    methods:\n"
        '    - method: "get_by_placeholder"\n'
        "      arguments:\n"
        '      - text: "Passwort"\n'
        '    - method: "fill"\n'
        "      arguments:\n"
        '      - value: "{{PASSWORD}}"\n'
    )
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    seed["path"].write_text(multi_yaml, encoding="utf-8")
    run = testdb.create_run(seed["task"])
    pause_ctx = {
        "reason": "step_failed",
        "step_number": 2,
        "error": "TimeoutError: waiting for get_by_placeholder('Passwort')",
        "elements": [
            {
                "n": 1,
                "tag": "input",
                "role": "textbox",
                "name": "Kennwort",
                "rect": {"x": 10, "y": 20, "w": 200, "h": 30},
                "locator": {
                    "locatorType": "get_by_label",
                    "arguments": {"text": "Kennwort"},
                },
            },
        ],
    }
    testdb.update_run(
        run, result="failure", pause_reason="step_failed",
        pause_context=json.dumps(pause_ctx),
    )

    await _login(user, testdb)
    await user.open(f"/recipes/{service}?run={run}")

    await user.should_see(marker="recipe-use-1")
    user.find(marker="recipe-use-1").click()
    (editor,) = user.find(marker="recipe-editor").elements
    assert editor.value.count("get_by_label") == 2
    assert "get_by_placeholder" not in editor.value


async def test_split_view_absent_for_plain_local_recipe(
    user, tmp_path, monkeypatch, testdb,
):
    """A plain local recipe with no ?run=, ?proposal=, or catalog diff keeps
    the full-width YAML editor without a split-view right pane."""
    service = "PlainLocal"
    _seed_recipe(tmp_path, monkeypatch, testdb, service)

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")

    await user.should_see(marker="recipe-editor", retries=10)
    await user.should_not_see(marker="recipe-split-view")


async def test_split_view_shows_repair_tab_for_failed_run(
    user, tmp_path, monkeypatch, testdb,
):
    """?run=<id> opens the split-view editor with the Repair tab active
    alongside the YAML editor."""
    service = "SplitRepair"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    run = testdb.create_run(seed["task"])
    pause_ctx = {
        "reason": "step_failed",
        "step_number": 1,
        "error": "TimeoutError: selector not found",
        "elements": [],
    }
    testdb.update_run(
        run, result="failure", pause_reason="step_failed",
        pause_context=json.dumps(pause_ctx),
    )

    await _login(user, testdb)
    await user.open(f"/recipes/{service}?run={run}")

    await user.should_see(marker="recipe-split-view", retries=10)
    await user.should_see(marker="recipe-tab-repair")
    await user.should_see(marker="recipe-failure")
    await user.should_see(marker="recipe-editor")


async def test_split_view_shows_proposal_diff_tab(
    user, tmp_path, monkeypatch, testdb,
):
    """?proposal=<id> opens the split-view editor with the Proposal Diff tab
    showing a unified diff against the saved recipe."""
    service = "SplitProposal"
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    run = testdb.create_run(seed["task"])
    proposal_dir = config.RUN_DIR / str(run)
    proposal_dir.mkdir(parents=True, exist_ok=True)
    proposal_yaml = (
        f"services:\n  {service}:\n"
        "  - step: 1\n"
        "    methods:\n"
        '    - method: "goto"\n'
        "      arguments:\n"
        '      - url: "https://example.test/updated"\n'
    )
    (proposal_dir / MANUAL_PROPOSAL_FILENAME).write_text(
        proposal_yaml, encoding="utf-8"
    )

    await _login(user, testdb)
    await user.open(f"/recipes/{service}?proposal={run}")

    await user.should_see(marker="recipe-split-view", retries=10)
    await user.should_see(marker="recipe-tab-proposal")
    await user.should_see(marker="recipe-proposal-diff")


async def test_delete_recipe_removes_local_file_and_navigates_to_list(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-del"
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir()
    recipe_file = recipe_dir / f"recipe-pw__{service}.yaml"
    recipe_file.write_text(
        f"$schema: recipe-pw-schema.yaml\nservices:\n  - serviceName: {service}\n"
        "    steps:\n      - step: 1\n        methods:\n"
        '          - method: "goto"\n            arguments:\n'
        '              - url: "https://example.test"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)

    from billcollector.ui import recipes as recipes_ui
    nav_targets: list[str] = []
    monkeypatch.setattr(
        recipes_ui.ui.navigate, "to",
        lambda target, **_kw: nav_targets.append(target),
    )

    await _login(user, testdb)
    await user.open(f"/recipes/{service}")

    await user.should_see(marker="recipe-delete", retries=10)
    user.find(marker="recipe-delete").click()
    await user.should_see(marker="recipe-delete-dialog")
    user.find(marker="recipe-delete-confirm").click()
    await asyncio.sleep(0.05)
    assert not recipe_file.exists()
    assert "/recipes" in nav_targets


async def test_ask_ai_diff_probe_and_verified_resume(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-ok"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    propose = _configure_ai(monkeypatch, testdb, result)
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True, "verified": True,
    })
    nav_targets = []
    monkeypatch.setattr(ui_recipes.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _open_repair(user, testdb, service, seed["run"])

    ask = user.find(marker="recipe-ask-ai").elements.pop()
    assert ask.enabled
    assert "no screenshot" in user.find(
        marker="recipe-ai-evidence").elements.pop().text
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: bool(_ai_probe_calls(client)),
                "AI locator probe did not run", timeout=5)

    editor = user.find(marker="recipe-editor").elements.pop()
    assert editor.value == result["new_text"]
    assert user.find(marker="recipe-ai-diff").elements.pop().value == result["diff"]
    assert user.find(marker="recipe-ai-review").elements.pop().visible
    assert "exactly one visible match" in user.find(
        marker="recipe-ai-probe-1").elements.pop().text
    save_resume = user.find(marker="recipe-save-resume").elements.pop()
    assert save_resume.enabled

    user.find(marker="recipe-save-resume").click()
    await _wait(lambda: nav_targets == [f"/runs/{seed['run']}"],
                "verified resume did not navigate", timeout=5)
    assert any(action == "resume_verified"
               for action, _args in client.calls)
    assert len(_ai_probe_calls(client)) == 1
    resume_args = [args for action, args in client.calls
                   if action == "resume_verified"][-1]
    assert resume_args["expected_recipe_sha256"] == hashlib.sha256(
        seed["path"].read_bytes()).hexdigest()
    assert resume_args["locators"] == [{"methods": [
        {"method": "get_by_role",
         "arguments": [{"role": "button"}, {"name": "Sign in"}]},
    ]}]
    assert seed["path"].read_text(encoding="utf-8") == result["new_text"]
    assert nav_targets == [f"/runs/{seed['run']}"]
    assert propose.call_args.kwargs["timeout"] == 5
    assert propose.call_args.args[2]["reason"] == "step_failed"


async def test_ask_ai_probe_failure_locks_resume_but_allows_save(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-probe-fail"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    _configure_ai(monkeypatch, testdb, result)
    client = _stub_repair_control(monkeypatch, result={
        "matches": 2, "visible": True,
    })
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: bool(_ai_probe_calls(client)),
                "AI locator probe did not run", timeout=5)

    assert not user.find(marker="recipe-save-resume").elements.pop().enabled
    assert "expected exactly one" in user.find(
        marker="recipe-ai-probe-1").elements.pop().text
    user.find(marker="recipe-save").click()
    assert seed["path"].read_text(encoding="utf-8") == result["new_text"]
    assert not any(action == "resume_verified"
                   for action, _args in client.calls)
    assert user.find(marker="recipe-ai-review").elements.pop().visible
    assert not user.find(marker="recipe-save-resume").elements.pop().enabled


async def test_editor_change_invalidates_probe_until_reprobe(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-edit"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    _configure_ai(monkeypatch, testdb, result)
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: bool(_ai_probe_calls(client)),
                "AI locator probe did not run", timeout=5)

    editor = user.find(marker="recipe-editor").elements.pop()
    editor.value = result["new_text"].replace("Sign in", "Login")
    save_resume = user.find(marker="recipe-save-resume").elements.pop()
    await _wait(lambda: not save_resume.enabled,
                "editor change did not lock resume", timeout=5)
    assert any("Editor changed" in element.text
               for element in user.find(marker="recipe-ai-probe-status").elements)

    user.find(marker="recipe-ai-reprobe").click()
    await _wait(lambda: len(_ai_probe_calls(client)) == 2,
                "re-probe did not run", timeout=5)
    assert save_resume.enabled
    latest = _ai_probe_calls(client)[-1]
    assert latest["locator"]["methods"][0]["arguments"][1] == {
        "name": "Login",
    }


async def test_pause_context_change_resets_ai_without_probe(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-pause-change"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    _configure_ai(monkeypatch, testdb, result)
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: bool(_ai_probe_calls(client)),
                "AI locator probe did not run", timeout=5)

    context = json.loads(testdb.get_run(seed["run"])["pause_context"])
    context["page_text"] = "changed elsewhere"
    testdb.update_run(seed["run"], pause_context=json.dumps(context))
    user.find(marker="recipe-ai-reprobe").click()
    await user.should_not_see(marker="recipe-ai-review", retries=20)
    assert not user.find(marker="recipe-save-resume").elements.pop().enabled
    assert len(_ai_probe_calls(client)) == 1


async def test_ask_ai_timeout_leaves_recipe_unchanged(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-timeout"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    original = seed["path"].read_text(encoding="utf-8")
    result = _ai_result(service)
    propose = _configure_ai(monkeypatch, testdb, result)
    testdb.set_setting("llm_timeout_seconds", "1")

    def slow_propose(*_args, **_kwargs):
        time.sleep(7)
        return result

    propose = mock.Mock(side_effect=slow_propose)
    monkeypatch.setattr(ui_recipes.doctor, "propose_fix", propose)
    client = _stub_repair_control(monkeypatch, result={})
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: "timed out" in user.find(
        marker="recipe-result").elements.pop().text,
        "timeout was not rendered", timeout=10)
    assert user.find(marker="recipe-editor").elements.pop().value == original
    assert seed["path"].read_text(encoding="utf-8") == original
    assert user.find(marker="recipe-ask-ai").elements.pop().enabled
    assert _ai_probe_calls(client) == []
    assert not any(action == "resume_verified"
                   for action, _args in client.calls)
    propose.assert_called_once()
    time.sleep(1.2)


async def test_failed_retry_keeps_ai_resume_locked(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-retry-fail"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    propose = _configure_ai(monkeypatch, testdb, result)
    propose.side_effect = [
        result,
        {
            "ok": False,
            "fix_type": None,
            "explanation": "",
            "error": "endpoint down",
            "error_kind": "llm",
        },
    ]
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: len(_ai_probe_calls(client)) == 1,
                "initial AI probe did not run", timeout=5)
    assert user.find(marker="recipe-save-resume").elements.pop().enabled

    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: "endpoint down" in user.find(
        marker="recipe-result").elements.pop().text,
        "retry error was not rendered", timeout=5)
    assert user.find(marker="recipe-editor").elements.pop().value == \
        result["new_text"]
    assert user.find(marker="recipe-ai-review").elements.pop().visible
    assert not user.find(marker="recipe-save-resume").elements.pop().enabled
    assert not any(action in {"resume", "resume_verified"}
                   for action, _args in client.calls)


async def test_manual_save_resume_keeps_ordinary_resume_action(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-manual"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    client = _stub_repair_control(monkeypatch, result={"verified": True})
    nav_targets = []
    monkeypatch.setattr(ui_recipes.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _open_repair(user, testdb, service, seed["run"])

    save_resume = user.find(marker="recipe-save-resume").elements.pop()
    assert save_resume.enabled
    user.find(marker="recipe-save-resume").click()
    await _wait(lambda: nav_targets == [f"/runs/{seed['run']}"],
                "ordinary resume did not navigate", timeout=5)
    assert [action for action, _args in client.calls
            if action in {"resume", "resume_verified"}] == ["resume"]
    assert nav_targets == [f"/runs/{seed['run']}"]


async def test_verified_resume_rejection_invalidates_probes(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-resume-fail"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    _configure_ai(monkeypatch, testdb, result)
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    original_send = ui_recipes.send_action

    def reject_verified(sock_path, action, **args):
        if action == "resume_verified":
            raise ControlError("hash mismatch")
        return original_send(sock_path, action, **args)

    monkeypatch.setattr(ui_recipes, "send_action", reject_verified)
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: bool(_ai_probe_calls(client)),
                "AI locator probe did not run", timeout=5)
    user.find(marker="recipe-save-resume").click()
    await _wait(lambda: user.notify.contains("verified resume failed"),
                "verified resume error was not rendered", timeout=5)

    assert seed["path"].read_text(encoding="utf-8") == result["new_text"]
    assert not user.find(marker="recipe-save-resume").elements.pop().enabled
    assert any("rejected" in element.text
               for element in user.find(marker="recipe-ai-probe-status").elements)


async def test_ask_ai_vision_attaches_screenshot_and_labels_evidence(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-vision"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    propose = _configure_ai(monkeypatch, testdb, result)
    testdb.set_setting("llm_vision_enabled", "true")
    validate = mock.Mock(return_value=None)
    monkeypatch.setattr(ui_recipes.doctor, "validate_vision_endpoint", validate)
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: len(_ai_probe_calls(client)) == 1,
                "vision AI probe did not run", timeout=5)

    expected = "data:image/png;base64," + base64.b64encode(
        b"pause-shot").decode()
    assert propose.call_args.kwargs["image_url"] == expected
    validate.assert_called_once_with("http://llm.local:11434/v1")
    evidence = user.find(marker="recipe-ai-evidence").elements.pop().text
    assert "+ screenshot" in evidence
    assert "local/LAN" in evidence


async def test_ask_ai_nonlocal_vision_falls_back_to_text_dom(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-vision-cloud"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    result = _ai_result(service)
    propose = _configure_ai(monkeypatch, testdb, result)
    testdb.set_setting("llm_vision_enabled", "true")
    monkeypatch.setattr(
        ui_recipes.doctor, "validate_vision_endpoint",
        mock.Mock(side_effect=ValueError("public endpoint")))
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: len(_ai_probe_calls(client)) == 1,
                "text/DOM fallback probe did not run", timeout=5)

    assert propose.call_args.kwargs["image_url"] is None
    evidence = user.find(marker="recipe-ai-evidence").elements.pop().text
    assert "screenshot not sent" in evidence
    assert "text/DOM" in evidence
    assert user.find(marker="recipe-editor").elements.pop().value == \
        result["new_text"]


async def test_ask_ai_vision_without_screenshot_data_stays_text_only(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-vision-no-shot"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    context = json.loads(testdb.get_run(seed["run"])["pause_context"])
    context["screenshot"] = {"path": context["screenshot"]["path"]}
    testdb.update_run(seed["run"], pause_context=json.dumps(context))
    result = _ai_result(service)
    propose = _configure_ai(monkeypatch, testdb, result)
    testdb.set_setting("llm_vision_enabled", "true")
    validate = mock.Mock(return_value=None)
    monkeypatch.setattr(ui_recipes.doctor, "validate_vision_endpoint", validate)
    client = _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-ask-ai").click()
    await _wait(lambda: len(_ai_probe_calls(client)) == 1,
                "no-screenshot AI probe did not run", timeout=5)

    assert propose.call_args.kwargs["image_url"] is None
    validate.assert_not_called()
    assert "pause has no screenshot data" in user.find(
        marker="recipe-ai-evidence").elements.pop().text


async def test_ask_ai_requires_configuration_and_eligible_pause(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-ai-unconfigured"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service, live=True)
    await _open_repair(user, testdb, service, seed["run"])
    ask = user.find(marker="recipe-ask-ai").elements.pop()
    assert not ask.enabled
    assert user.find(marker="recipe-ai-evidence").elements.pop().visible

    other = "svc-ai-wait-user"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, other,
                            kind="wait_user", live=True)
    await _open_repair(user, testdb, other, seed["run"])
    await user.should_not_see(marker="recipe-ask-ai")


def _seed_login_adaptation(tmp_path, monkeypatch, testdb, service, document=None):
    seed = _seed_recipe(tmp_path, monkeypatch, testdb, service)
    legacy = _login_text(document or _login_document(service))
    seed["path"].write_text(legacy, encoding="utf-8")
    seed["legacy"] = legacy
    seed["save_path"] = config.recipe_save_path_for(service)
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    return seed


def _configure_login_ai(monkeypatch, testdb, seed, service):
    testdb.set_setting("llm_url", "http://llm.local:11434/v1")
    testdb.set_setting("llm_model", "test-model")
    testdb.set_setting("llm_timeout_seconds", "5")
    analysis = login_adapt.analyze_legacy_login(seed["legacy"], service)
    proposal = _login_fix(analysis) if analysis["eligible"] else None
    result = {
        "ok": True,
        "status": "proposal" if analysis["eligible"] else "manual",
        "analysis": analysis,
        "proposal": proposal,
        "error": None,
        "error_kind": None,
        "raw_reply": None,
    }
    propose = mock.Mock(return_value=result)
    monkeypatch.setattr(
        login_adaptation_ui.login_adapt, "propose_login_adaptation", propose)
    monkeypatch.setattr(login_adaptation_ui.doctor, "resolve_llm_api_key",
                        lambda _db, _source: None)
    return propose


def _write_login_artifact(seed, service, evidence=None):
    analysis = login_adapt.analyze_legacy_login(seed["legacy"], service)
    proposal = _login_fix(analysis)
    assembled = login_proposal.assemble_login_proposal(
        seed["legacy"], service, analysis, proposal,
        marker="role:heading:Account", evidence=evidence or {})
    assert assembled["ok"] is True, assembled["error"]
    login_proposal.write_login_proposal(
        seed["save_path"], assembled, evidence=evidence or {},
        marker_input="role:heading:Account", legacy_text=seed["legacy"])
    return assembled


async def test_login_adaptation_create_review_and_activate(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-ok"
    seed = _seed_login_adaptation(tmp_path, monkeypatch, testdb, service)
    propose = _configure_login_ai(monkeypatch, testdb, seed, service)
    nav_targets = []
    monkeypatch.setattr(login_adaptation_ui.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _login(user, testdb)
    await user.open(f"/login-adapt/{service}")
    user.find(marker="login-adapt-marker").elements.pop().value = \
        "role:heading:Account"
    user.find(marker="login-adapt-create").click()
    await _wait(lambda: "method: login" in user.find(
        marker="login-adapt-editor").elements.pop().value,
        "login proposal was not created", timeout=5)

    assert seed["path"].read_text(encoding="utf-8") == seed["legacy"]
    paths = login_proposal.proposal_paths(seed["save_path"])
    assert paths[0].is_file()
    assert paths[1].is_file()
    save = user.find(marker="login-adapt-save").elements.pop()
    assert not save.enabled
    for marker in ("login-adapt-logged-out", "login-adapt-logged-in",
                   "login-adapt-semantic"):
        user.find(marker=marker).elements.pop().value = True
    await _wait(lambda: save.enabled,
                "evidence did not activate Save", timeout=5)
    user.find(marker="login-adapt-save").click()
    await _wait(lambda: nav_targets == [f"/recipes/{service}"],
                "activation did not navigate", timeout=5)
    assert "method: login" in seed["path"].read_text(encoding="utf-8")
    assert not paths[0].exists()
    assert not paths[1].exists()
    assert propose.call_args.kwargs["timeout"] == 5


async def test_login_adaptation_requires_fresh_semantic_confirmation(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-fresh"
    seed = _seed_login_adaptation(tmp_path, monkeypatch, testdb, service)
    _write_login_artifact(seed, service, evidence={
        "logged_out_absent": True,
        "logged_in_unique_visible": True,
        "semantic_confirmed": True,
    })
    await _login(user, testdb)
    await user.open(f"/login-adapt/{service}")
    await user.should_see(marker="login-adapt-banner", retries=10)
    assert user.find(marker="login-adapt-logged-out").elements.pop().value is True
    assert user.find(marker="login-adapt-logged-in").elements.pop().value is True
    semantic = user.find(marker="login-adapt-semantic").elements.pop()
    assert semantic.value is False
    save = user.find(marker="login-adapt-save").elements.pop()
    assert not save.enabled
    semantic.value = True
    await _wait(lambda: save.enabled,
                "fresh semantic confirmation did not activate Save", timeout=5)


async def test_login_adaptation_editor_and_marker_changes_invalidate(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-invalidate"
    seed = _seed_login_adaptation(tmp_path, monkeypatch, testdb, service)
    _configure_login_ai(monkeypatch, testdb, seed, service)
    await _login(user, testdb)
    await user.open(f"/login-adapt/{service}")
    user.find(marker="login-adapt-marker").elements.pop().value = \
        "role:heading:Account"
    user.find(marker="login-adapt-create").click()
    await _wait(lambda: "method: login" in user.find(
        marker="login-adapt-editor").elements.pop().value,
        "login proposal was not created", timeout=5)

    editor = user.find(marker="login-adapt-editor").elements.pop()
    editor.value = editor.value.replace("Account", "Other")
    await _wait(lambda: "Editor changed" in user.find(
        marker="login-adapt-banner").elements.pop().text,
        "editor change did not invalidate proposal", timeout=5)
    assert not user.find(marker="login-adapt-save").elements.pop().enabled
    for marker in ("login-adapt-logged-out", "login-adapt-logged-in",
                   "login-adapt-semantic"):
        assert user.find(marker=marker).elements.pop().value is False
    assert seed["path"].read_text(encoding="utf-8") == seed["legacy"]

    user.find(marker="login-adapt-marker").elements.pop().value = \
        "role:heading:Other"
    await _wait(lambda: "Marker changed" in user.find(
        marker="login-adapt-banner").elements.pop().text,
        "marker change did not invalidate proposal", timeout=5)
    assert not user.find(marker="login-adapt-save").elements.pop().enabled


async def test_login_adaptation_stale_artifact_shows_current_recipe(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-stale"
    seed = _seed_login_adaptation(tmp_path, monkeypatch, testdb, service)
    _write_login_artifact(seed, service)
    changed = seed["legacy"] + "\n# changed\n"
    seed["path"].write_text(changed, encoding="utf-8")
    await _login(user, testdb)
    await user.open(f"/login-adapt/{service}")
    await _wait(lambda: "stale" in user.find(
        marker="login-adapt-result").elements.pop().text,
        "stale artifact was not reported", timeout=5)
    assert user.find(marker="login-adapt-editor").elements.pop().value == changed
    assert not user.find(marker="login-adapt-save").elements.pop().enabled


async def test_login_adaptation_manual_fallback_does_not_call_llm(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-literal"
    document = _login_document(service)
    document["services"][0]["steps"][2]["methods"][-1]["arguments"][0]["value"] = \
        "literal-secret"
    seed = _seed_login_adaptation(tmp_path, monkeypatch, testdb, service, document)
    propose = _configure_login_ai(monkeypatch, testdb, seed, service)
    await _login(user, testdb)
    await user.open(f"/login-adapt/{service}")
    user.find(marker="login-adapt-create").click()
    await _wait(lambda: "literal credential" in user.find(
        marker="login-adapt-result").elements.pop().text,
        "manual fallback was not rendered", timeout=5)
    propose.assert_not_called()
    assert seed["path"].read_text(encoding="utf-8") == seed["legacy"]
    paths = login_proposal.proposal_paths(seed["save_path"])
    assert not paths[0].exists()
    assert not paths[1].exists()


async def test_login_adaptation_resets_evidence_on_retry(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-retry"
    seed = _seed_login_adaptation(tmp_path, monkeypatch, testdb, service)
    propose = _configure_login_ai(monkeypatch, testdb, seed, service)
    await _login(user, testdb)
    await user.open(f"/login-adapt/{service}")
    user.find(marker="login-adapt-marker").elements.pop().value = \
        "role:heading:Account"
    user.find(marker="login-adapt-create").click()
    await _wait(lambda: "method: login" in user.find(
        marker="login-adapt-editor").elements.pop().value,
        "initial proposal was not created", timeout=5)
    for marker in ("login-adapt-logged-out", "login-adapt-logged-in",
                   "login-adapt-semantic"):
        user.find(marker=marker).elements.pop().value = True
    await _wait(lambda: user.find(marker="login-adapt-save").elements.pop().enabled,
                "initial evidence did not activate Save", timeout=5)

    user.find(marker="login-adapt-create").click()
    await _wait(lambda: propose.call_count == 2,
                "retry did not call the model", timeout=5)
    await _wait(lambda: "Proposal saved outside" in user.find(
        marker="login-adapt-banner").elements.pop().text,
        "retry proposal was not created", timeout=5)
    for marker in ("login-adapt-logged-out", "login-adapt-logged-in",
                   "login-adapt-semantic"):
        assert user.find(marker=marker).elements.pop().value is False
    assert not user.find(marker="login-adapt-save").elements.pop().enabled


async def test_login_adaptation_save_detects_external_active_edit(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-external"
    seed = _seed_login_adaptation(tmp_path, monkeypatch, testdb, service)
    _configure_login_ai(monkeypatch, testdb, seed, service)
    nav_targets = []
    monkeypatch.setattr(login_adaptation_ui.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _login(user, testdb)
    await user.open(f"/login-adapt/{service}")
    user.find(marker="login-adapt-marker").elements.pop().value = \
        "role:heading:Account"
    user.find(marker="login-adapt-create").click()
    await _wait(lambda: "method: login" in user.find(
        marker="login-adapt-editor").elements.pop().value,
        "proposal was not created", timeout=5)
    for marker in ("login-adapt-logged-out", "login-adapt-logged-in",
                   "login-adapt-semantic"):
        user.find(marker=marker).elements.pop().value = True
    await _wait(lambda: user.find(marker="login-adapt-save").elements.pop().enabled,
                "evidence did not activate Save", timeout=5)

    external = seed["legacy"] + "\n# external edit\n"
    seed["path"].write_text(external, encoding="utf-8")
    user.find(marker="login-adapt-save").click()
    await _wait(lambda: "Active recipe changed" in user.find(
        marker="login-adapt-result").elements.pop().text,
        "external edit was not detected", timeout=5)
    assert seed["path"].read_text(encoding="utf-8") == external
    assert nav_targets == []
    paths = login_proposal.proposal_paths(seed["save_path"])
    assert paths[0].is_file()
    assert paths[1].is_file()


async def test_standard_editor_adapt_login_link(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-adapt-link"
    _seed_login_adaptation(tmp_path, monkeypatch, testdb, service)
    nav_targets = []
    monkeypatch.setattr(ui_recipes.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _login(user, testdb)
    await user.open(f"/recipes/{service}")
    link = user.find(marker="recipe-adapt-login").elements.pop()
    assert link.visible
    user.find(marker="recipe-adapt-login").click()
    await _wait(lambda: nav_targets == [f"/login-adapt/{service}"],
                "Adapt login did not navigate", timeout=5)


async def test_retry_login_dialog_confirm_sends_retry_once(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-retry-ok"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            kind="login_failed", live=True)
    testdb.update_task(seed["task"], login_failures=1)
    client = _stub_repair_control(monkeypatch, result={
        "verified": True,
        "submitted": True,
        "retry_used": True,
        "recipe_sha256": "abc",
        "mode": "retry",
    })
    nav_targets = []
    monkeypatch.setattr(ui_recipes.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _open_repair(user, testdb, service, seed["run"])
    retry = user.find(marker="recipe-retry-login").elements.pop()
    assert retry.visible
    assert retry.enabled
    user.find(marker="recipe-retry-login").click()
    await user.should_see(marker="recipe-retry-warning", retries=10)
    assert "1 / 2" in user.find(marker="recipe-retry-warning").elements.pop().text
    assert "idempotency" in user.find(marker="recipe-retry-warning").elements.pop().text
    assert user.find(marker="recipe-retry-diff").elements.pop().visible
    user.find(marker="recipe-retry-login-confirm").click()
    await _wait(lambda: nav_targets == [f"/runs/{seed['run']}"],
                "retry did not navigate", timeout=5)
    calls = [args for action, args in client.calls if action == "resume_login"]
    assert len(calls) == 1
    assert calls[0]["mode"] == "retry"
    assert calls[0]["expected_recipe_sha256"] == hashlib.sha256(
        seed["path"].read_bytes()).hexdigest()
    assert not any(action == "resume" for action, _args in client.calls)


async def test_retry_login_existing_session_message(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-retry-existing"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            kind="login_failed", live=True)
    _stub_repair_control(monkeypatch, result={
        "verified": True,
        "submitted": False,
        "retry_used": False,
        "mode": "retry",
    })
    nav_targets = []
    monkeypatch.setattr(ui_recipes.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-retry-login").click()
    await user.should_see(marker="recipe-retry-login-confirm", retries=10)
    user.find(marker="recipe-retry-login-confirm").click()
    await _wait(lambda: nav_targets == [f"/runs/{seed['run']}"],
                "existing-session retry did not navigate", timeout=5)
    assert user.notify.contains("no retry submit needed")


async def test_retry_login_cancel_makes_no_request(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-retry-cancel"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            kind="login_failed", live=True)
    client = _stub_repair_control(monkeypatch, result={})
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-retry-login").click()
    await user.should_see(marker="recipe-retry-cancel", retries=10)
    user.find(marker="recipe-retry-cancel").click()
    await _wait(lambda: not user.find(marker="recipe-retry-dialog").elements.pop().value,
                "dialog did not close", timeout=5)
    assert not any(action == "resume_login" for action, _args in client.calls)


async def test_retry_login_failure_disables_further_retry(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-retry-fail"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            kind="login_failed", live=True)
    client = _stub_repair_control(monkeypatch, result={
        "verified": False,
        "retry_used": True,
        "pause": "login_failed",
        "error": "not proven",
        "mode": "retry",
    })
    nav_targets = []
    monkeypatch.setattr(ui_recipes.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-retry-login").click()
    await user.should_see(marker="recipe-retry-login-confirm", retries=10)
    user.find(marker="recipe-retry-login-confirm").click()
    await _wait(lambda: "not proven" in user.find(
        marker="recipe-result").elements.pop().text,
        "retry failure was not rendered", timeout=5)
    assert not user.find(marker="recipe-retry-login").elements.pop().enabled
    assert nav_targets == []
    user.find(marker="recipe-retry-login").click()
    assert len([action for action, _args in client.calls
                if action == "resume_login"]) == 1


async def test_retry_login_budget_blocked_navigates_to_run(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-retry-blocked"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            kind="login_failed", live=True)
    _stub_repair_control(monkeypatch, result={
        "matches": 1, "visible": True,
    })
    original_send = ui_recipes.send_action

    def blocked(sock_path, action, **args):
        if action == "resume_login":
            error = ControlError("Login attempt limit reached; task blocked")
            error.response = {
                "outcome": "login_blocked",
                "retry_used": True,
                "error": "Login attempt limit reached; task blocked",
            }
            raise error
        return original_send(sock_path, action, **args)

    monkeypatch.setattr(ui_recipes, "send_action", blocked)
    nav_targets = []
    monkeypatch.setattr(ui_recipes.ui.navigate, "to",
                        lambda target, **_kw: nav_targets.append(target))
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-retry-login").click()
    await user.should_see(marker="recipe-retry-login-confirm", retries=10)
    user.find(marker="recipe-retry-login-confirm").click()
    await _wait(lambda: nav_targets == [f"/runs/{seed['run']}"],
                "blocked retry did not navigate", timeout=5)


async def test_retry_login_editor_change_requires_new_dialog(
        user, testdb, tmp_path, monkeypatch):
    service = "svc-retry-editor"
    seed = _seed_repair_run(tmp_path, monkeypatch, testdb, service,
                            kind="login_failed", live=True)
    original = seed["path"].read_text(encoding="utf-8")
    client = _stub_repair_control(monkeypatch, result={})
    await _open_repair(user, testdb, service, seed["run"])
    user.find(marker="recipe-retry-login").click()
    await user.should_see(marker="recipe-retry-login-confirm", retries=10)
    user.find(marker="recipe-editor").elements.pop().value = original + "\n# edit\n"
    user.find(marker="recipe-retry-login-confirm").click()
    await _wait(lambda: "Editor changed" in user.find(
        marker="recipe-result").elements.pop().text,
        "editor freshness was not enforced", timeout=5)
    assert not any(action == "resume_login" for action, _args in client.calls)
    assert seed["path"].read_text(encoding="utf-8") == original


def _document_warning_recipe(date, sort_by='date'):
    intent = {'strategy': 'all_unseen'}
    if sort_by is not None:
        intent['sort_by'] = sort_by
    options = {
        'documents': {
            'container': 'table.invoices tbody tr',
            'fields': {'date': date, 'link': 'a.invoice-download'},
        },
        'intent': intent,
    }
    return {'services': [{'serviceName': 'svc', 'steps': [{
        'step': 7,
        'methods': [{'method': 'download_documents', 'arguments': [options]}],
    }]}]}


def test_date_sorting_without_explicit_format_has_the_approved_warning():
    warnings = ui_recipes._semantic_warnings(_document_warning_recipe({
        'selector': 'td.date',
    }))
    expected = (
        'rows whose day and month are both ≤ 12 (e.g. `03/04/2027`) fail closed '
        'at runtime (`date_parse_failed`); unambiguous numerics are inferred (D2). '
        'Set `documents.fields.date.format` for strict behavior'
    )
    assert warnings == [f'Step 7: {expected}']


def test_default_date_sorting_without_explicit_format_has_the_same_warning():
    implicit = ui_recipes._semantic_warnings(_document_warning_recipe(
        {'selector': 'td.date'}, sort_by=None))
    explicit = ui_recipes._semantic_warnings(_document_warning_recipe(
        {'selector': 'td.date'}))
    assert len(implicit) == 1
    assert implicit == explicit


def test_date_sorting_with_explicit_format_has_no_ambiguity_warning():
    assert ui_recipes._semantic_warnings(_document_warning_recipe({
        'selector': 'td.date',
        'format': 'DD/MM/YYYY',
    })) == []


def test_non_date_sorting_intent_has_no_ambiguity_warning():
    assert ui_recipes._semantic_warnings(_document_warning_recipe(
        {'selector': 'td.date'}, sort_by='id')) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
