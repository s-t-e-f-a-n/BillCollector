# -*- coding: utf-8 -*-
"""UI tests for the first-start onboarding wizard (M4 chunk C2).

Uses ``nicegui.testing.User`` (no browser): the main file (pytest.ini
``main_file``) re-runs per test and builds the production wiring against
a fresh temp DB (``BC_UI_TEST_DB``) with onboarding already completed
(the upgraded-install simulation). The ``onboarding`` fixture re-activates
the wizard for a test by removing the completed flag. Covers decision 1
(wizard gating: middleware redirect, first-start login target, the
auto-complete rule) and decision 2 (vault check/save, INI re-import,
manual task creation, task toggle, finish).

Re-plan C2 (O2 + O9): the page fetches the catalog index once per load,
so an autouse fixture stubs ``catalog.fetch_index_full`` for every test
in the file (the real fetch is impossible in the suite - the conftest
socket guard allows loopback only) with the deterministic degraded
default (the built-in URL 404s, no cache yet); the O2 tests override it.
Covers O2 (the catalog state line, the per-task Install offer running
the full ``catalog.install`` gate, the manual-mode hint for services
with no catalog entry, the soft degradation when the catalog is
unreachable or disabled, and the auto-only rule for manual-mode tasks)
and O9 (the New-task form's Mode + Start URL parity with the dashboard
dialog: the Start URL shows only in manual mode, manual tasks persist
their start URL and skip the missing-recipe warning).

Re-plan C3 (O3): the First run step picks an enabled task (default: the
first enabled) and runs it via the dashboard's enqueue path
(``orchestrator.start_run``, stubbed at the class level like the
dashboard tests); the run row is created by the runner itself, so the
live-session link appears once the row exists (bounded poll, the
fallback status when the bound is exhausted) and **Skip and run later**
keeps the wizard completable without a run.

Restructured 2026-12-25, Phase 4 item 3 (NFR-3): the Tasks step updates
its rows in place instead of clearing and rebuilding the whole box -
the NFR-3 tests pin the element identity of the rows' widgets across a
task toggle, a vault-item check, a task add, an INI re-import, and a
catalog install (which refreshes only the installed row's recipe cell).
"""

import asyncio
import configparser
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

import nicegui  # noqa: E402
from nicegui import ui  # noqa: E402

from billcollector import catalog  # noqa: E402
from billcollector import config  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.orchestrator import Orchestrator  # noqa: E402
from billcollector.scheduler import TaskScheduler  # noqa: E402
from billcollector.ui import auth  # noqa: E402
from billcollector.ui import onboarding as onb  # noqa: E402
from billcollector.vault import VaultAPIError  # noqa: E402

GOOD_PASSWORD = "ui-test-pass-1"
VAULT_URL = "http://192.168.1.20:6100"


@pytest.fixture
def testdb():
    """A direct connection to the same DB file the main file created."""
    db = Database(path=os.environ["BC_UI_TEST_DB"])
    yield db
    db.close()


@pytest.fixture
def onboarding(testdb):
    """Activate the wizard for this test: the main file simulates an
    upgraded install (``onboarding_done=1``), so drop the flag."""
    testdb.conn.execute(
        "DELETE FROM Settings WHERE key='onboarding_done'")
    testdb.conn.commit()
    yield


async def _login(user, testdb) -> None:
    """Seed the password and authenticate the simulated session.

    With a hash stored, the login POST always redirects to ``/``; while
    the wizard is active the middleware then sends the next request to
    ``/onboarding``."""
    auth.set_password_hash(testdb, auth.hash_password(GOOD_PASSWORD))
    response = await user.http_client.post(
        "/login", data={"password": GOOD_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    assert len(response.headers.get_list("set-cookie")) == 1, \
        response.headers.get_list("set-cookie")
    assert response.headers["location"] == "/"


# ---- O2: catalog install + manual-mode hint (Tasks step) -------------------

# The deterministic fetched_at stamp of the O2 stubs (the state line
# shows its first 10 characters).
FETCHED_AT = "2026-12-10T08:00:00+00:00"


def _entry(key: str, name: str = None, sha: str = None) -> dict:
    """One catalog index entry (the same shape as the recipe index
    page's stubs)."""
    return {
        "service": key,
        "name": name or key.replace("_", " "),
        "sha256": sha or "0" * 64,
        "version": "1",
        "origin": "community",
    }


def _stub_fetch(monkeypatch, entries=(), error=None,
                fetched_at: str = FETCHED_AT, stale: bool = False) -> list:
    """A deterministic ``catalog.fetch_index_full`` for the page load.

    The real fetch is impossible in the suite (the conftest socket guard
    allows loopback only) and the page re-fetches on every load, so the
    autouse fixture below gives every test in the file a stub; the O2
    tests override it. Returns the list of requested URLs."""
    calls: list = []

    def fake(url, timeout=10):
        calls.append(url)
        return list(entries), error, fetched_at, stale

    monkeypatch.setattr(catalog, "fetch_index_full", fake)
    return calls


@pytest.fixture(autouse=True)
def degraded_catalog(monkeypatch):
    """The page fetches the catalog index once per load; every test gets
    a deterministic stub with the pre-W7 degraded default (the built-in
    URL 404s until the official repo exists, no cache yet). The O2
    tests override this stub with their own entries."""
    return _stub_fetch(monkeypatch, error="fetch failed: HTTP 404")


async def _wait(predicate, message: str, timeout: float = 5.0) -> None:
    """Poll until ``predicate()`` holds: the Install handler runs async
    (the install in a worker thread, then the row re-render), so the
    test yields control until the effect lands (the recipe index page's
    pattern)."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.01)


async def _confirm_catalog_install(user, task_id) -> None:
    prefix = f"onb-install-{task_id}"
    await user.should_see(marker=f"{prefix}-diff")
    await _wait(lambda: next(iter(user.find(
        marker=f"{prefix}-confirm").elements)).enabled,
                "onboarding review did not enable confirmation")
    user.find(marker=f"{prefix}-confirm").click()


def _marker_absent(user, marker: str) -> bool:
    """True once no visible element carries ``marker`` (``user.find``
    raises for an absent element)."""
    try:
        user.find(marker=marker)
        return False
    except AssertionError:
        return True


def _empty_recipe_dir(tmp_path, monkeypatch) -> Path:
    """Point the recipe dir at an empty temp dir (the O2 install tests
    write there; the repo's recipes are never touched)."""
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", None)
    return recipe_dir


def _fake_install(monkeypatch, ok: bool = True,
                  error: str = None) -> list:
    """Deterministic review + install doubles; install requires a review."""
    calls: list = []

    def fake_review(db, entry, **_kwargs):
        return {
            "ok": True, "error": None, "text": "services: []\n",
            "diff": ["--- local", "+++ catalog", "+services: []"],
            "host_warnings": [], "revision": catalog.CATALOG_COMMIT,
        }

    def fake(db, entry, *, review=None, **_kwargs):
        assert review is not None
        calls.append(entry)
        if ok:
            path = config.recipe_save_path_for(str(entry["service"]))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("services: []\n", encoding="utf-8")
        return ok, error

    monkeypatch.setattr(catalog, "review_recipe", fake_review)
    monkeypatch.setattr(catalog, "install", fake)
    return calls


# ---- decision 1: wizard gating ---------------------------------------------

async def test_unauthenticated_request_goes_to_login_while_active(
        user, onboarding):
    """The unauthenticated redirect is unchanged by the wizard gate."""
    response = await user.http_client.get("/", follow_redirects=False)
    assert response.status_code == 307, (
        response.text, response.request.headers.get("host"))
    assert response.headers["location"] == "/login"


async def test_untrusted_host_header_is_rejected(user, testdb):
    response = await user.http_client.get(
        "/", headers={"Host": "evil.example"}, follow_redirects=False)
    assert response.status_code == 400
    assert response.text == "Invalid host header"


async def test_authenticated_request_is_redirected_to_the_wizard(
        user, onboarding, testdb):
    """While active, every authenticated path except /onboarding bounces
    to the wizard (M4 C2, decision 1)."""
    await _login(user, testdb)
    for path in ("/", "/settings", "/downloads"):
        response = await user.http_client.get(path, follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "/onboarding"


async def test_nicegui_static_assets_pass_the_wizard_gate(
        user, onboarding, testdb):
    """The page's own JS/CSS dependencies must pass through the gate; a
    redirect would 307 the module import to /onboarding, fail the bundle,
    and render the dead ES-modules fallback (M4 C2, decision 1)."""
    await _login(user, testdb)
    response = await user.http_client.get(
        f"/_nicegui/{nicegui.__version__}/static/dompurify.mjs",
        follow_redirects=False)
    assert response.status_code == 200
    assert "location" not in response.headers


async def test_the_wizard_page_is_reachable_while_active(
        user, onboarding, testdb):
    """The wizard itself must not redirect to itself (no loop)."""
    await _login(user, testdb)
    response = await user.http_client.get(
        "/onboarding", follow_redirects=False)
    assert response.status_code == 200


async def test_wizard_navigation_moves_between_steps(
        user, onboarding, testdb):
    """Continue/Back must move between the wizard's steps: the exit pass
    found the steps had no navigation at all (M4 exit pass, 2026-10-21);
    O3 inserted the First run step between Tasks and Finish."""
    await _login(user, testdb)
    await user.open("/onboarding")

    stepper = next(iter(user.find(kind=ui.stepper).elements))
    assert stepper.value == "Vault"

    user.find(marker="onb-continue-vault").click()
    assert stepper.value == "Tasks"

    user.find(marker="onb-back-tasks").click()
    assert stepper.value == "Vault"

    user.find(marker="onb-continue-vault").click()
    user.find(marker="onb-continue-tasks").click()
    assert stepper.value == "First run"

    user.find(marker="onb-back-first-run").click()
    assert stepper.value == "Tasks"

    user.find(marker="onb-continue-tasks").click()
    user.find(marker="onb-skip-run").click()
    assert stepper.value == "Finish"

    user.find(marker="onb-back-finish").click()
    assert stepper.value == "First run"


async def test_first_start_setup_token_then_login_targets_the_wizard(
        user, onboarding, testdb):
    """A fresh start requires the one-time token, then a fresh login."""
    testdb.conn.execute(
        "DELETE FROM Settings WHERE key='ui_password_hash'")
    testdb.conn.commit()
    token = auth.rotate_setup_token(testdb)

    response = await user.http_client.post(
        "/login", data={"password": GOOD_PASSWORD,
                        "password_confirm": GOOD_PASSWORD},
        follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?error=setup_required"
    assert auth.get_password_hash(testdb) is None

    response = await user.http_client.post(
        "/login", data={"setup_token": token,
                        "password": GOOD_PASSWORD,
                        "password_confirm": GOOD_PASSWORD},
        follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?error=password_updated"
    assert auth.get_password_hash(testdb) is not None
    assert not auth.setup_token_valid(testdb, token)

    response = await user.http_client.post(
        "/login", data={"password": GOOD_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    response = await user.http_client.get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/onboarding"


async def test_completed_wizard_is_not_enforced(user, testdb):
    """With the main file's completed state the gate is inert: protected
    pages load and the wizard shows its done page."""
    await _login(user, testdb)
    response = await user.http_client.get("/", follow_redirects=False)
    assert response.status_code == 200

    await user.open("/onboarding")
    await user.should_see("Onboarding is already complete.")
    assert user.find(marker="onb-done").elements


def test_auto_complete_onboarding_rule(tmp_path):
    """The serve-startup rule: a stored hash AND at least one enabled
    task auto-complete; any missing part keeps the wizard active (M4 C2,
    decision 1)."""
    db = Database(path=tmp_path / "t.db")
    try:
        assert auth.auto_complete_onboarding(db) is False  # nothing at all

        db.create_task("svc", "u1", enabled=True)
        assert auth.auto_complete_onboarding(db) is False  # no hash yet

        auth.set_password_hash(db, auth.hash_password("test-pass-12"))
        db.update_task(db.list_tasks()[0]["id"], enabled=0)
        assert auth.auto_complete_onboarding(db) is False  # no enabled task

        db.update_task(db.list_tasks()[0]["id"], enabled=1)
        assert auth.auto_complete_onboarding(db) is True
        assert db.get_setting("onboarding_done") == "1"
    finally:
        db.close()


# ---- decision 2, step 1: vault ---------------------------------------------

async def test_vault_check_reports_unlocked(user, onboarding, testdb,
                                            monkeypatch):
    """Check runs the same vetting + status call as the run preflight
    and reports an unlocked vault positively."""
    pinned = []
    monkeypatch.setattr(onb, "pinned_api_url",
                        lambda url, *a: pinned.append(url))
    monkeypatch.setattr(onb, "bitwarden_api_check_status",
                        lambda url: (True, "unlocked"))
    await _login(user, testdb)
    await user.open("/onboarding")

    (url_input,) = user.find(marker="onb-vault-url").elements
    url_input.value = VAULT_URL
    user.find(marker="onb-vault-check").click()

    assert pinned == [VAULT_URL]
    assert user.notify.contains("Vault reachable and unlocked")


async def test_vault_check_reports_locked(user, onboarding, testdb,
                                          monkeypatch):
    monkeypatch.setattr(onb, "pinned_api_url", lambda *a: None)
    monkeypatch.setattr(onb, "bitwarden_api_check_status",
                        lambda url: (True, "locked"))
    await _login(user, testdb)
    await user.open("/onboarding")

    (url_input,) = user.find(marker="onb-vault-url").elements
    url_input.value = VAULT_URL
    user.find(marker="onb-vault-check").click()

    assert user.notify.contains("Vault reachable but locked")


async def test_vault_check_without_url_is_rejected(user, onboarding, testdb,
                                                   monkeypatch):
    """An empty URL reports without touching the vault."""
    status_calls = []
    monkeypatch.setattr(onb, "pinned_api_url", lambda *a: None)
    monkeypatch.setattr(onb, "bitwarden_api_check_status",
                        lambda url: status_calls.append(url) or (True,
                                                                 "unlocked"))
    await _login(user, testdb)
    await user.open("/onboarding")

    # The input is pre-filled with the effective URL; clear it to reach
    # the empty-URL guard regardless of environment state.
    (url_input,) = user.find(marker="onb-vault-url").elements
    url_input.value = ""
    user.find(marker="onb-vault-check").click()

    assert user.notify.contains("Enter a vault API URL to check")
    assert status_calls == []


async def test_vault_check_reports_a_vault_error(user, onboarding, testdb,
                                                 monkeypatch):
    def boom(url):
        raise VaultAPIError("the vault said no")

    monkeypatch.setattr(onb, "pinned_api_url", lambda *a: None)
    monkeypatch.setattr(onb, "bitwarden_api_check_status", boom)
    await _login(user, testdb)
    await user.open("/onboarding")

    (url_input,) = user.find(marker="onb-vault-url").elements
    url_input.value = VAULT_URL
    user.find(marker="onb-vault-check").click()

    assert user.notify.contains("the vault said no")


async def test_vault_check_restores_the_environment(user, onboarding, testdb,
                                                    monkeypatch):
    """The entered pair is exported for the check only; the previous
    process values come back afterwards (unsaved values must not leak
    into later runs)."""
    monkeypatch.setenv("BW_API_URL", "http://env:6100")
    monkeypatch.setenv("BW_API_HOST", "env-host")
    monkeypatch.setattr(onb, "pinned_api_url", lambda *a: None)
    monkeypatch.setattr(onb, "bitwarden_api_check_status",
                        lambda url: (True, "unlocked"))
    await _login(user, testdb)
    await user.open("/onboarding")

    (url_input,) = user.find(marker="onb-vault-url").elements
    url_input.value = VAULT_URL
    user.find(marker="onb-vault-check").click()

    assert os.environ["BW_API_URL"] == "http://env:6100"
    assert os.environ["BW_API_HOST"] == "env-host"


async def test_vault_save_writes_the_settings(user, onboarding, testdb,
                                              monkeypatch):
    """Save writes both Settings rows (empty allowed) and hides the
    skip warning once a URL is present."""
    monkeypatch.delenv("BW_API_URL", raising=False)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    await _login(user, testdb)
    await user.open("/onboarding")

    (warning,) = user.find(marker="onb-vault-warning").elements
    assert warning.visible

    (url_input,) = user.find(marker="onb-vault-url").elements
    url_input.value = VAULT_URL
    (host_input,) = user.find(marker="onb-vault-host").elements
    host_input.value = "vault.local"
    user.find(marker="onb-vault-save").click()

    assert testdb.get_setting("vault_api_url") == VAULT_URL
    assert testdb.get_setting("vault_api_host") == "vault.local"
    assert user.notify.contains("Vault settings saved")
    assert not warning.visible


# ---- decision 2, step 2: tasks ---------------------------------------------

async def test_import_from_ini_adds_only_missing_pairs(user, onboarding,
                                                       testdb, tmp_path,
                                                       monkeypatch):
    """The wizard's re-import runs import_ini(force=True): the temp INI's
    pairs are added (disabled, default cron); a second click adds
    nothing (the duplicate guard still applies)."""
    ini = tmp_path / "onb.ini"
    cp = configparser.ConfigParser()
    cp["Playwright"] = {"onb-svc-a": "u1, u2", "onb-svc-b": ""}
    with ini.open("w") as fh:
        cp.write(fh)
    monkeypatch.setattr(config, "INI_FILES", (ini,))
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-import-ini").click()

    tasks = {(t["service"], t["user"]) for t in testdb.list_tasks()}
    assert tasks == {("onb-svc-a", "u1"), ("onb-svc-a", "u2"),
                     ("onb-svc-b", "")}
    for task in testdb.list_tasks():
        assert task["enabled"] == 0
        assert task["cron"] == "0 0 1 * *"
    assert user.notify.contains("INI import: 3 task(s) added")

    user.find(marker="onb-import-ini").click()
    assert user.notify.contains("INI import: 0 task(s) added")
    assert len(testdb.list_tasks()) == 3


async def test_add_task_creates_a_disabled_task_with_derived_paths(
        user, onboarding, testdb, monkeypatch):
    """New task: (service, user, cron) with the recipe file and profile
    dir derived as in the INI import; the scheduler sync hook runs."""
    synced = []
    monkeypatch.setattr(TaskScheduler, "sync_task",
                        lambda self, task_id: synced.append(task_id))
    await _login(user, testdb)
    await user.open("/onboarding")

    (service_input,) = user.find(marker="onb-task-service").elements
    service_input.value = "onb-svc"
    (user_input,) = user.find(marker="onb-task-user").elements
    user_input.value = "onb-user1"
    (cron_input,) = user.find(marker="onb-task-cron").elements
    cron_input.value = "0 6 * * *"
    user.find(marker="onb-add-task").click()

    task = testdb.get_task_by_service_user("onb-svc", "onb-user1")
    assert task is not None
    assert task["enabled"] == 0
    assert task["cron"] == "0 6 * * *"
    # recipe_file is NULL: the runner resolves the overlay-aware path at run time.
    assert task["recipe_file"] is None
    assert task["profile_dir"].endswith("onb-svc_onb-user1")
    assert synced == [task["id"]]
    assert user.notify.contains("Task onb-svc / onb-user1 added")
    assert user.notify.contains("recipe-pw__onb-svc.yaml is missing")


async def test_add_task_rejects_duplicates_and_bad_crons(
        user, onboarding, testdb, monkeypatch):
    monkeypatch.setattr(TaskScheduler, "sync_task", lambda self, task_id: None)
    testdb.create_task("onb-dup", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")

    (service_input,) = user.find(marker="onb-task-service").elements
    service_input.value = "onb-dup"
    (user_input,) = user.find(marker="onb-task-user").elements
    user_input.value = "u1"
    user.find(marker="onb-add-task").click()
    assert user.notify.contains("Task onb-dup / u1 already exists")

    (cron_input,) = user.find(marker="onb-task-cron").elements
    cron_input.value = "not a cron"
    service_input.value = "onb-other"
    user_input.value = "u9"
    user.find(marker="onb-add-task").click()
    assert user.notify.contains("Invalid cron expression")
    assert testdb.get_task_by_service_user("onb-other", "u9") is None


async def test_task_toggle_updates_enabled_and_syncs(user, onboarding,
                                                     testdb, monkeypatch):
    """The per-task switch writes the enabled flag through
    db.update_task and keeps the scheduler in step."""
    synced = []
    monkeypatch.setattr(TaskScheduler, "sync_task",
                        lambda self, task_id: synced.append(task_id))
    task_id = testdb.create_task("onb-tog", "u1", enabled=False)
    await _login(user, testdb)
    await user.open("/onboarding")

    (toggle,) = user.find(marker=f"onb-toggle-{task_id}").elements
    assert toggle.value is False
    toggle.value = True

    assert testdb.get_task(task_id)["enabled"] == 1
    assert synced == [task_id]
    assert user.notify.contains("Task onb-tog / u1 enabled")


async def test_task_switches_are_independent(user, onboarding, testdb, monkeypatch):
    synced = []
    monkeypatch.setattr(TaskScheduler, "sync_task",
                        lambda self, task_id: synced.append(task_id))
    first = testdb.create_task("onb-first", "u1", enabled=False, cron="0 0 1 * *")
    second = testdb.create_task("onb-second", "u2", enabled=False, cron="0 0 1 * *")
    await _login(user, testdb)
    await user.open("/onboarding")
    (first_toggle,) = user.find(marker=f"onb-toggle-{first}").elements
    (second_toggle,) = user.find(marker=f"onb-toggle-{second}").elements
    first_toggle.value = True
    assert testdb.get_task(first)["enabled"] == 1
    assert testdb.get_task(second)["enabled"] == 0
    second_toggle.value = True
    first_toggle.value = False
    assert testdb.get_task(first)["enabled"] == 0
    assert testdb.get_task(second)["enabled"] == 1
    assert synced == [first, second, first]
    await user.open("/onboarding")
    (first_reload,) = user.find(marker=f"onb-toggle-{first}").elements
    (second_reload,) = user.find(marker=f"onb-toggle-{second}").elements
    assert first_reload.value is False
    assert second_reload.value is True
    # A new process opens the persisted database, as after daemon restart.
    result = subprocess.run(
        [sys.executable, "-c",
         "import json,sys; from billcollector.db import Database; "
         "from billcollector.scheduler import TaskScheduler; "
         "db=Database(sys.argv[1]); scheduler=TaskScheduler(db, lambda _: None); "
         "scheduler.resync(); "
         "print(json.dumps([t['enabled'] for t in db.list_tasks()])); "
         "assert [j.id for j in scheduler.scheduler.get_jobs()]==['task-'+sys.argv[2]]; "
         "db.close()",
         str(testdb.path), str(second)],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "apps")},
        check=True, capture_output=True, text=True, timeout=15)
    assert result.stdout.strip() == "[0, 1]"


# ---- O1: vault-item readiness (Tasks step "Check vault items") --------------

async def test_check_all_without_a_vault_url_is_soft(user, onboarding,
                                                     testdb, monkeypatch):
    """No effective vault URL: the check reports without touching the
    vault and the rows stay unchecked (the wizard stays completable)."""
    monkeypatch.delenv("BW_API_URL", raising=False)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls = []
    monkeypatch.setattr(
        onb, "bitwarden_api_check_status",
        lambda url: status_calls.append(url) or (True, "unlocked"))
    task_id = testdb.create_task("onb-nv", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-check-all").click()

    assert status_calls == []
    assert user.notify.contains("No vault API URL configured")
    (label,) = user.find(marker=f"onb-readiness-{task_id}").elements
    assert label.text == "vault: not checked"


async def test_check_all_marks_every_task_locked(user, onboarding, testdb,
                                                 monkeypatch):
    """A locked vault marks every row locked (one status check, no item
    searches) with the actionable unlock hint."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    monkeypatch.setattr(onb, "bitwarden_api_check_status",
                        lambda url: (True, "locked"))
    item_calls = []
    monkeypatch.setattr(onb, "vault_item_check",
                        lambda *a, **k: item_calls.append(a) or None)
    first = testdb.create_task("onb-ld-a", "u1", enabled=True)
    second = testdb.create_task("onb-ld-b", "u2", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-check-all").click()

    assert item_calls == []
    for task_id in (first, second):
        (label,) = user.find(marker=f"onb-readiness-{task_id}").elements
        assert "vault locked" in label.text
    assert user.notify.contains("Vault locked")


async def test_check_all_shows_the_per_task_states(user, onboarding, testdb,
                                                   monkeypatch):
    """Unlocked: one status check for all tasks, then one item check per
    task carrying the pre-checked status; the rows render the actionable
    text per state."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    status_calls = []
    monkeypatch.setattr(
        onb, "bitwarden_api_check_status",
        lambda url: status_calls.append(url) or (True, "unlocked"))
    item_calls = []

    def fake_check(api_url, service, user, status=None):
        item_calls.append((service, status))
        if service == "onb-ck-ok":
            return {"state": "ok", "match_count": 1}
        if service == "onb-ck-missing":
            return {"state": "missing", "match_count": 0}
        return {"state": "multiple", "match_count": 2}

    monkeypatch.setattr(onb, "vault_item_check", fake_check)
    ok_id = testdb.create_task("onb-ck-ok", "u1", enabled=True)
    missing_id = testdb.create_task("onb-ck-missing", "u2", enabled=True)
    multi_id = testdb.create_task("onb-ck-multi", "u3", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-check-all").click()

    assert status_calls == [VAULT_URL]
    assert item_calls == [("onb-ck-ok", (True, "unlocked")),
                          ("onb-ck-missing", (True, "unlocked")),
                          ("onb-ck-multi", (True, "unlocked"))]
    (ok_label,) = user.find(marker=f"onb-readiness-{ok_id}").elements
    assert ok_label.text == "vault item OK"
    (missing_label,) = user.find(marker=f"onb-readiness-{missing_id}").elements
    assert missing_label.text == ("no vault item: create one named "
                                  "exactly 'onb-ck-missing u2'")
    (multi_label,) = user.find(marker=f"onb-readiness-{multi_id}").elements
    assert multi_label.text == ("2 vault items match 'onb-ck-multi u3': "
                                "rename so exactly one exists")
    assert user.notify.contains("Vault check: 1 missing, 1 multiple, 1 ok")


async def test_check_all_unreachable_keeps_the_wizard_completable(
        user, onboarding, testdb, monkeypatch):
    """A failed status check marks every row unreachable and the wizard
    still completes (the skip-a-step contract)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)

    def boom(url):
        raise VaultAPIError("connection failed")

    monkeypatch.setattr(onb, "bitwarden_api_check_status", boom)
    item_calls = []
    monkeypatch.setattr(onb, "vault_item_check",
                        lambda *a, **k: item_calls.append(a) or None)
    task_id = testdb.create_task("onb-un", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-check-all").click()

    assert item_calls == []
    (label,) = user.find(marker=f"onb-readiness-{task_id}").elements
    assert "vault unreachable" in label.text
    assert user.notify.contains("Vault unreachable")

    user.find(marker="onb-continue-tasks").click()
    user.find(marker="onb-finish").click()
    assert testdb.get_setting("onboarding_done") == "1"


async def test_check_all_restores_the_environment(user, onboarding, testdb,
                                                  monkeypatch):
    """The saved (url, host) pair is exported for the check only; the
    previous process values come back afterwards."""
    monkeypatch.setenv("BW_API_URL", "http://env:6100")
    monkeypatch.setenv("BW_API_HOST", "env-host")
    testdb.set_setting("vault_api_url", VAULT_URL)
    testdb.set_setting("vault_api_host", "saved-host")
    monkeypatch.setattr(onb, "bitwarden_api_check_status",
                        lambda url: (True, "unlocked"))
    monkeypatch.setattr(
        onb, "vault_item_check",
        lambda *a, **k: {"state": "ok", "match_count": 1})
    testdb.create_task("onb-env", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-check-all").click()

    assert os.environ["BW_API_URL"] == "http://env:6100"
    assert os.environ["BW_API_HOST"] == "env-host"


# ---- O2: catalog install + manual-mode hint (Tasks step) -------------------

async def test_missing_recipe_with_catalog_entry_offers_install(
        user, onboarding, testdb, tmp_path, monkeypatch):
    """An auto-mode task whose recipe file is missing and whose service
    the index lists offers the Install action; the click runs the full
    catalog.install gate in a worker thread and the row re-renders once
    the file exists (the D3 hard guarantee: the local row was there all
    along)."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    install_calls = _fake_install(monkeypatch)
    fetch_calls = _stub_fetch(monkeypatch, entries=[_entry("onb-inst")])
    task_id = testdb.create_task("onb-inst", "u1", enabled=True)

    await _login(user, testdb)
    await user.open("/onboarding")

    (state,) = user.find(marker="onb-catalog-state").elements
    assert state.text == f"Catalog: 1 recipes — updated {FETCHED_AT[:10]}"
    assert fetch_calls == [catalog.DEFAULT_CATALOG_URL]
    assert not _marker_absent(user, f"onb-install-{task_id}")
    assert _marker_absent(user, f"onb-recipe-hint-{task_id}")

    user.find(marker=f"onb-install-{task_id}").click()
    path = config.recipe_save_path_for("onb-inst")
    assert not path.exists()
    await user.should_see(marker=f"onb-install-{task_id}-diff")
    await _wait(lambda: next(iter(user.find(
        marker=f"onb-install-{task_id}-confirm").elements)).enabled,
                "onboarding review did not enable confirmation")
    user.find(marker=f"onb-install-{task_id}-confirm").click()
    await _wait(lambda: path.exists(),
                "reviewed install did not write the recipe file")
    assert [e["service"] for e in install_calls] == ["onb-inst"]
    # The row re-renders: no (missing) label, no Install button.
    await _wait(lambda: _marker_absent(user, f"onb-install-{task_id}"),
                "the row did not re-render after the install")
    await user.should_not_see(content="recipe-pw__onb-inst.yaml (missing)")
    assert user.notify.contains("Recipe installed from the catalog")


async def test_missing_recipe_without_catalog_entry_shows_the_manual_hint(
        user, onboarding, testdb, tmp_path, monkeypatch):
    """A successful fetch whose index lists no entry for the service
    (and no other entry at all) shows the manual-mode hint instead of
    an Install offer."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    _stub_fetch(monkeypatch, entries=())
    task_id = testdb.create_task("onb-noent", "u1", enabled=True)

    await _login(user, testdb)
    await user.open("/onboarding")

    assert _marker_absent(user, f"onb-install-{task_id}")
    (hint,) = user.find(marker=f"onb-recipe-hint-{task_id}").elements
    assert hint.text == ("no catalog recipe for onb-noent: create it as "
                         "a manual task (Mode = manual, Start URL) or "
                         "author a recipe")


async def test_catalog_unavailable_shows_the_state_and_the_hint(
        user, onboarding, testdb, tmp_path, monkeypatch, degraded_catalog):
    """A fresh fetch failure (the autouse stub's 404) shows the
    degraded state line and the unavailable-prefixed hint for a
    missing-recipe task; the local row still renders."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    task_id = testdb.create_task("onb-unavail", "u1", enabled=True)

    await _login(user, testdb)
    await user.open("/onboarding")

    (state,) = user.find(marker="onb-catalog-state").elements
    assert state.text == "Catalog unavailable (fetch failed: HTTP 404)"
    assert degraded_catalog == [catalog.DEFAULT_CATALOG_URL]
    assert _marker_absent(user, f"onb-install-{task_id}")
    (hint,) = user.find(marker=f"onb-recipe-hint-{task_id}").elements
    assert hint.text == ("catalog unavailable: create it as a manual task "
                         "(Mode = manual, Start URL) or author a recipe")
    (label,) = user.find(marker=f"onb-readiness-{task_id}").elements
    assert label.text == "vault: not checked"


async def test_catalog_fetch_failure_with_stale_cache_offers_install(
        user, onboarding, testdb, tmp_path, monkeypatch):
    """A failed fetch served from the stale cache (entries present)
    keeps offering the Install of the cached entry, with the stale
    note in the state line."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    install_calls = _fake_install(monkeypatch)
    _stub_fetch(monkeypatch, entries=[_entry("onb-stale")],
                error="fetch failed: HTTP 500", stale=True)
    task_id = testdb.create_task("onb-stale", "u1", enabled=True)

    await _login(user, testdb)
    await user.open("/onboarding")

    (state,) = user.find(marker="onb-catalog-state").elements
    assert state.text == \
        "Catalog: 1 recipes (stale cache — fetch failed: HTTP 500)"
    user.find(marker=f"onb-install-{task_id}").click()
    await _confirm_catalog_install(user, task_id)
    await _wait(lambda: config.recipe_save_path_for("onb-stale").exists(),
                "reviewed stale-cache install did not write the recipe file")
    assert [e["service"] for e in install_calls] == ["onb-stale"]


async def test_disabled_catalog_degrades_soft(
        user, onboarding, testdb, tmp_path, monkeypatch, degraded_catalog):
    """A disabled catalog renders no state line, no Install offer, and
    no hint, and never fetches; the local row still renders (the D3
    hard guarantee)."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    testdb.set_setting("recipe_catalog_enabled", "0")
    task_id = testdb.create_task("onb-dis", "u1", enabled=True)

    await _login(user, testdb)
    await user.open("/onboarding")

    await user.should_not_see(marker="onb-catalog-state")
    assert _marker_absent(user, f"onb-install-{task_id}")
    assert _marker_absent(user, f"onb-recipe-hint-{task_id}")
    assert degraded_catalog == []
    (label,) = user.find(marker=f"onb-readiness-{task_id}").elements
    assert label.text == "vault: not checked"


async def test_catalog_install_failure_notifies_and_keeps_the_row(
        user, onboarding, testdb, tmp_path, monkeypatch):
    """A failed install gate (validation failure: nothing written)
    notifies the first error line and the row still offers Install."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    install_calls = _fake_install(
        monkeypatch, ok=False,
        error="validation failed: steps are missing\nsecond line")
    _stub_fetch(monkeypatch, entries=[_entry("onb-fail")])
    task_id = testdb.create_task("onb-fail", "u1", enabled=True)

    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker=f"onb-install-{task_id}").click()
    await _confirm_catalog_install(user, task_id)
    await _wait(lambda: user.notify.contains(
        "validation failed: steps are missing"),
        "the install failure did not notify")
    assert len(install_calls) == 1
    assert not config.recipe_save_path_for("onb-fail").exists()
    assert not _marker_absent(user, f"onb-install-{task_id}")


async def test_manual_task_gets_no_recipe_affordances(
        user, onboarding, testdb, tmp_path, monkeypatch):
    """A manual-mode task runs without a recipe, so its row offers
    neither the catalog Install nor the manual-mode hint (the same
    auto-only rule as the missing-recipe warning in the New-task
    form)."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    _stub_fetch(monkeypatch, entries=[_entry("onb-man")])
    task_id = testdb.create_task(
        "onb-man", "u1", enabled=True, mode="manual",
        start_url="http://127.0.0.1:9/portal")

    await _login(user, testdb)
    await user.open("/onboarding")

    assert _marker_absent(user, f"onb-install-{task_id}")
    assert _marker_absent(user, f"onb-recipe-hint-{task_id}")


# ---- O9: New-task form parity (Mode + Start URL) ---------------------------

async def test_new_task_form_mode_toggle_reveals_the_start_url(
        user, onboarding, testdb):
    """The New-task form defaults to auto mode with the Start URL
    hidden; switching to manual reveals it (parity with the dashboard
    dialog's update_manual_fields)."""
    await _login(user, testdb)
    await user.open("/onboarding")

    (mode,) = user.find(marker="onb-task-mode").elements
    assert mode.value == "auto"
    await user.should_not_see(marker="onb-task-start-url")

    mode.value = "manual"
    await user.should_see(marker="onb-task-start-url")

    mode.value = "auto"
    await user.should_not_see(marker="onb-task-start-url")


async def test_add_manual_task_persists_mode_and_start_url_without_warning(
        user, onboarding, testdb, monkeypatch):
    """A manual task persists mode + start_url, the inputs reset, and
    the missing-recipe warning is auto-only (a manual task runs
    without a recipe)."""
    synced = []
    monkeypatch.setattr(TaskScheduler, "sync_task",
                        lambda self, task_id: synced.append(task_id))
    await _login(user, testdb)
    await user.open("/onboarding")

    (service_input,) = user.find(marker="onb-task-service").elements
    service_input.value = "onb-manual"
    (user_input,) = user.find(marker="onb-task-user").elements
    user_input.value = "u1"
    (mode,) = user.find(marker="onb-task-mode").elements
    mode.value = "manual"
    (start,) = user.find(marker="onb-task-start-url").elements
    start.value = "http://127.0.0.1:9999/portal"
    user.find(marker="onb-add-task").click()

    task = testdb.get_task_by_service_user("onb-manual", "u1")
    assert task is not None
    assert task["mode"] == "manual"
    assert task["start_url"] == "http://127.0.0.1:9999/portal"
    assert synced == [task["id"]]
    assert user.notify.contains("Task onb-manual / u1 added")
    assert not user.notify.contains("is missing")
    (start_after,) = user.find(marker="onb-task-start-url").elements
    assert start_after.value == ""


async def test_add_auto_task_without_start_url_keeps_it_none(
        user, onboarding, testdb, monkeypatch):
    """The auto default persists start_url None (an empty Start URL in
    auto mode is never stored)."""
    monkeypatch.setattr(TaskScheduler, "sync_task", lambda self, task_id: None)
    await _login(user, testdb)
    await user.open("/onboarding")

    (service_input,) = user.find(marker="onb-task-service").elements
    service_input.value = "onb-auto"
    (user_input,) = user.find(marker="onb-task-user").elements
    user_input.value = "u1"
    user.find(marker="onb-add-task").click()

    task = testdb.get_task_by_service_user("onb-auto", "u1")
    assert task is not None
    assert task["mode"] == "auto"
    assert task["start_url"] is None


# ---- NFR-3: row-scoped updates (Tasks step) ---------------------------------

async def test_toggle_updates_the_row_in_place(user, onboarding, testdb,
                                               monkeypatch):
    """NFR-3: toggling a task writes the DB + scheduler but never
    rebuilds its row: the toggle and readiness label keep their element
    identity (and so do the other rows' widgets)."""
    synced = []
    monkeypatch.setattr(TaskScheduler, "sync_task",
                        lambda self, task_id: synced.append(task_id))
    first = testdb.create_task("onb-n3-a", "u1", enabled=False,
                               cron="0 0 1 * *")
    second = testdb.create_task("onb-n3-b", "u2", enabled=False,
                                cron="0 0 1 * *")
    await _login(user, testdb)
    await user.open("/onboarding")

    (toggle,) = user.find(marker=f"onb-toggle-{first}").elements
    (readiness,) = user.find(marker=f"onb-readiness-{first}").elements
    (other_toggle,) = user.find(marker=f"onb-toggle-{second}").elements

    toggle.value = True

    assert testdb.get_task(first)["enabled"] == 1
    assert synced == [first]
    assert user.notify.contains("Task onb-n3-a / u1 enabled")
    # The row was updated in place: the same element objects survive.
    assert user.find(marker=f"onb-toggle-{first}").elements == {toggle}
    assert user.find(marker=f"onb-readiness-{first}").elements == {readiness}
    assert user.find(marker=f"onb-toggle-{second}").elements == {other_toggle}


async def test_check_all_refreshes_the_rows_in_place(user, onboarding,
                                                     testdb, monkeypatch):
    """NFR-3: "Check vault items" refreshes each row's readiness label
    in place (set_text + class replace): the rows' widgets keep their
    element identity, no rows are added or removed."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    monkeypatch.setattr(onb, "bitwarden_api_check_status",
                        lambda url: (True, "unlocked"))
    monkeypatch.setattr(onb, "vault_item_check",
                        lambda *a, **k: {"state": "ok", "match_count": 1})
    first = testdb.create_task("onb-n3-c", "u1", enabled=True)
    second = testdb.create_task("onb-n3-d", "u2", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")

    (readiness,) = user.find(marker=f"onb-readiness-{first}").elements
    (toggle,) = user.find(marker=f"onb-toggle-{first}").elements
    (other_readiness,) = user.find(marker=f"onb-readiness-{second}").elements
    assert readiness.text == "vault: not checked"

    user.find(marker="onb-check-all").click()

    assert user.find(marker=f"onb-readiness-{first}").elements == \
        {readiness}
    assert readiness.text == "vault item OK"
    assert user.find(marker=f"onb-readiness-{second}").elements == \
        {other_readiness}
    assert other_readiness.text == "vault item OK"
    assert user.find(marker=f"onb-toggle-{first}").elements == {toggle}


async def test_add_task_appends_a_row_without_rebuilding_the_others(
        user, onboarding, testdb, monkeypatch):
    """NFR-3: adding a task appends its row (and removes the "no tasks"
    placeholder) without rebuilding the existing rows: their widgets
    keep their element identity."""
    monkeypatch.setattr(TaskScheduler, "sync_task",
                        lambda self, task_id: None)
    await _login(user, testdb)
    await user.open("/onboarding")

    assert not _marker_absent(user, "onb-no-tasks")

    (service_input,) = user.find(marker="onb-task-service").elements
    (user_input,) = user.find(marker="onb-task-user").elements
    service_input.value = "onb-n3-e"
    user_input.value = "u1"
    user.find(marker="onb-add-task").click()

    first = testdb.get_task_by_service_user("onb-n3-e", "u1")
    assert first is not None
    assert _marker_absent(user, "onb-no-tasks")
    (first_toggle,) = user.find(marker=f"onb-toggle-{first['id']}").elements
    (first_readiness,) = user.find(
        marker=f"onb-readiness-{first['id']}").elements

    service_input.value = "onb-n3-f"
    user_input.value = "u2"
    user.find(marker="onb-add-task").click()
    second = testdb.get_task_by_service_user("onb-n3-f", "u2")
    assert second is not None

    # The first row survived the second add (element identity).
    assert user.find(marker=f"onb-toggle-{first['id']}").elements == \
        {first_toggle}
    assert user.find(marker=f"onb-readiness-{first['id']}").elements == \
        {first_readiness}
    assert not _marker_absent(user, f"onb-toggle-{second['id']}")
    assert _marker_absent(user, "onb-no-tasks")


async def test_import_appends_rows_without_rebuilding_the_existing(
        user, onboarding, testdb, tmp_path, monkeypatch):
    """NFR-3: an INI re-import adds only the missing pairs and appends
    their rows; the rows from the first import keep their element
    identity."""
    ini = tmp_path / "n3.ini"
    cp = configparser.ConfigParser()
    cp["Playwright"] = {"onb-n3-g": "u1", "onb-n3-h": "u2"}
    with ini.open("w") as fh:
        cp.write(fh)
    monkeypatch.setattr(config, "INI_FILES", (ini,))
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-import-ini").click()
    first = testdb.get_task_by_service_user("onb-n3-g", "u1")
    (first_toggle,) = user.find(marker=f"onb-toggle-{first['id']}").elements
    (first_readiness,) = user.find(
        marker=f"onb-readiness-{first['id']}").elements

    cp = configparser.ConfigParser()
    cp["Playwright"] = {"onb-n3-g": "u1", "onb-n3-h": "u2",
                        "onb-n3-i": "u3"}
    with ini.open("w") as fh:
        cp.write(fh)
    user.find(marker="onb-import-ini").click()

    third = testdb.get_task_by_service_user("onb-n3-i", "u3")
    assert third is not None
    assert user.notify.contains("INI import: 1 task(s) added")
    assert user.find(marker=f"onb-toggle-{first['id']}").elements == \
        {first_toggle}
    assert user.find(marker=f"onb-readiness-{first['id']}").elements == \
        {first_readiness}
    assert not _marker_absent(user, f"onb-toggle-{third['id']}")


async def test_install_refreshes_only_the_installed_row(
        user, onboarding, testdb, tmp_path, monkeypatch):
    """NFR-3: a catalog install refreshes only the installed row's
    recipe cell; the other row (and the installed row's own toggle and
    readiness label) keeps its element identity."""
    _empty_recipe_dir(tmp_path, monkeypatch)
    install_calls = _fake_install(monkeypatch)
    _stub_fetch(monkeypatch, entries=[_entry("onb-n3-j"),
                                      _entry("onb-n3-k")])
    first = testdb.create_task("onb-n3-j", "u1", enabled=True)
    second = testdb.create_task("onb-n3-k", "u2", enabled=True)

    await _login(user, testdb)
    await user.open("/onboarding")

    (other_install,) = user.find(marker=f"onb-install-{second}").elements
    (toggle,) = user.find(marker=f"onb-toggle-{first}").elements
    (readiness,) = user.find(marker=f"onb-readiness-{first}").elements

    user.find(marker=f"onb-install-{first}").click()
    await _confirm_catalog_install(user, first)
    await _wait(lambda: _marker_absent(user, f"onb-install-{first}"),
                "the installed row's recipe cell did not refresh")
    await user.should_not_see(
        content="recipe-pw__onb-n3-j.yaml (missing)")

    assert [e["service"] for e in install_calls] == ["onb-n3-j"]
    # Only the installed row's recipe cell changed: the other row's
    # widgets (and this row's toggle / readiness) are the same objects.
    assert user.find(marker=f"onb-install-{second}").elements == \
        {other_install}
    assert user.find(marker=f"onb-toggle-{first}").elements == {toggle}
    assert user.find(marker=f"onb-readiness-{first}").elements == {readiness}


# ---- O3: First run step -----------------------------------------------------


def _to_first_run(user) -> None:
    """Navigate from the default Vault step to the First run step."""
    user.find(marker="onb-continue-vault").click()
    user.find(marker="onb-continue-tasks").click()


async def test_first_run_step_offers_the_enabled_tasks_with_the_first_as_default(
        user, onboarding, testdb):
    """The step lists exactly the enabled tasks and the picker defaults
    to the first enabled one (O3)."""
    testdb.create_task("onb-run-a", "u1", enabled=True)
    testdb.create_task("onb-run-b", "u2", enabled=True)
    testdb.create_task("onb-run-off", "u3", enabled=False)
    await _login(user, testdb)
    await user.open("/onboarding")
    _to_first_run(user)

    (select,) = user.find(marker="onb-run-task").elements
    assert select.options == ["onb-run-a / u1", "onb-run-b / u2"]
    assert select.value == "onb-run-a / u1"
    assert _marker_absent(user, "onb-run-none")
    assert not _marker_absent(user, "onb-run-expect")


async def test_first_run_without_enabled_tasks_stays_completable(
        user, onboarding, testdb):
    """No enabled task: the step degrades soft (the hint, Run now
    disabled) and Skip and run later still completes onboarding without
    a run (the wizard's skippable contract, O3)."""
    await _login(user, testdb)
    await user.open("/onboarding")
    _to_first_run(user)

    assert not _marker_absent(user, "onb-run-none")
    assert _marker_absent(user, "onb-run-task")
    (btn,) = user.find(marker="onb-run-now").elements
    assert btn.enabled is False

    user.find(marker="onb-skip-run").click()
    user.find(marker="onb-finish").click()
    assert testdb.get_setting("onboarding_done") == "1"


async def test_run_now_enqueues_and_links_the_session_page(
        user, onboarding, testdb, monkeypatch):
    """Run now uses the dashboard's enqueue path (``start_run``, D3.2,
    stubbed at the class level like the dashboard tests); the fake
    creates the Run row the runner would, and the live-session link
    appears once the row exists (O3)."""
    started, created = [], []

    async def fake_start(self, task_id, *, date_from=None):
        started.append(task_id)
        created.append(testdb.create_run(task_id))
        return True

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)
    task_id = testdb.create_task("onb-run", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")
    _to_first_run(user)

    user.find(marker="onb-run-now").click()
    await _wait(lambda: not _marker_absent(user, "onb-run-link"),
                "the session-page link did not appear")

    assert started == [task_id]
    assert user.notify.contains("Run enqueued")
    (link,) = user.find(marker="onb-run-link").elements
    assert link.props["href"] == f"/runs/{created[0]}"


async def test_run_now_falls_back_when_the_run_row_never_appears(
        user, onboarding, testdb, monkeypatch):
    """A started run whose row never appears (the runner died before the
    display claim) falls back to the dashboard pointer; the bounded poll
    keeps the wizard from blocking (O3)."""
    started = []

    async def fake_start(self, task_id, *, date_from=None):
        started.append(task_id)
        return True

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)
    monkeypatch.setattr(onb, "RUN_ROW_WAIT", 0.3)
    monkeypatch.setattr(onb, "RUN_ROW_POLL", 0.05)
    task_id = testdb.create_task("onb-run-late", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")
    _to_first_run(user)

    user.find(marker="onb-run-now").click()
    (status,) = user.find(marker="onb-run-status").elements
    await _wait(lambda: "dashboard" in status.text,
                "the fallback status did not appear")

    assert started == [task_id]
    assert user.notify.contains("Run enqueued")
    assert _marker_absent(user, "onb-run-link")


async def test_run_now_rejects_a_task_that_is_already_running(
        user, onboarding, testdb, monkeypatch):
    """``start_run`` returning falsy (the claim guard: the task is
    already running/waiting) notifies and links nothing (O3)."""
    started = []

    async def fake_start(self, task_id, *, date_from=None):
        started.append(task_id)
        return None

    monkeypatch.setattr(Orchestrator, "start_run", fake_start)
    task_id = testdb.create_task("onb-run-busy", "u1", enabled=True)
    await _login(user, testdb)
    await user.open("/onboarding")
    _to_first_run(user)

    user.find(marker="onb-run-now").click()
    await _wait(lambda: user.notify.contains(
        "Not started: the task is already running or waiting"),
        "the not-started warning did not appear")

    assert started == [task_id]
    assert _marker_absent(user, "onb-run-link")


# ---- decision 2, step 3: finish ---------------------------------------------

async def test_finish_writes_the_completed_flag(user, onboarding, testdb):
    """Finish onboarding writes onboarding_done=1; the middleware gate
    is inert afterwards."""
    await _login(user, testdb)
    await user.open("/onboarding")

    user.find(marker="onb-finish").click()

    assert testdb.get_setting("onboarding_done") == "1"
    response = await user.http_client.get("/", follow_redirects=False)
    assert response.status_code == 200


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
