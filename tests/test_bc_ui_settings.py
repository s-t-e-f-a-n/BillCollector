# -*- coding: utf-8 -*-
"""UI tests for the settings page (M2 chunk D6.3; restructured
2026-11-17: grouped cards, one Save; restructured 2026-12-25, Phase 4
item 1: four tabs, one Save per tab).

Uses ``nicegui.testing.User`` (no browser), the same pattern as the
other UI tests: the main file builds the production wiring against a
fresh temp DB (``BC_UI_TEST_DB``). Covers the per-tab Save contract:
the fields are grouped into the four tabs of ``TABS``, each with its
own right-aligned Save (``set-save-<tab>``) that validates and writes
the tab's fields all-or-nothing (round-trip: a reloaded page shows
the values); an invalid field writes nothing of its tab and notifies
the failing keys' names; the catalog switch round-trips
``true``/``false`` through the Catalog tab's Save (read + saved
directly, not a FIELDS entry); and the password change (its own
action, not any tab's Save) validates length/match and then rejects
the old password while accepting the new one. The round-2 D2b trigger
matrix is pinned per tab: only the Vault and Catalog tab Saves request
the setup check's background re-check (their fields change the check
targets - the vault re-check uses the just-saved vault URL, one
status call, no navigation); the General and System Saves do not.
The amber ``Restart required`` badge on ``max_concurrency`` (FR-4.3)
is pinned too.
"""

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import catalog, pacing  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.ui import auth  # noqa: E402
from billcollector.ui import settings as ui_settings  # noqa: E402
from billcollector.ui import setup_check as sc  # noqa: E402

GOOD_PASSWORD = "ui-test-pass-1"
NEW_PASSWORD = "new-test-pass-9"
VAULT_URL = "http://192.168.1.20:6100"

# (key, value to save, value the Settings table must hold afterwards),
# each saved through its own tab's Save (``TAB_OF``).
TEXT_FIELDS = (
    ("ntfy_topic", "bc-topic-test", "bc-topic-test"),
    ("pause_deadline_seconds", "2700", "2700"),
    ("manual_session_deadline_seconds", "7200", "7200"),
    ("max_concurrency", "2", "2"),
    ("bourse_direct_login_interval_seconds", "90", "90"),
    ("bourse_direct_document_interval_seconds", "5.0001", "5.001"),
    ("display_start", "101", "101"),
    ("download_dir", "/data/downloads", "/data/downloads"),
    ("ui_base_url", "http://10.0.0.5:8000", "http://10.0.0.5:8000"),
)

# The tab of each field (Phase 4 item 1: the tab's Save validates +
# writes exactly the tab's fields, so each round-trip must press the
# owning tab's Save, not a single page-level one).
TAB_OF = {
    "ntfy_topic": "general",
    "ui_base_url": "general",
    "pause_deadline_seconds": "general",
    "manual_session_deadline_seconds": "general",
    "max_concurrency": "general",
    "bourse_direct_login_interval_seconds": "general",
    "bourse_direct_document_interval_seconds": "general",
    "vault_api_url": "vault",
    "vault_api_host": "vault",
    "download_dir": "vault",
    "recipe_catalog_url": "catalog",
    "recipe_contribute_repo": "catalog",
    "display_start": "system",
    "llm_url": "system",
    "llm_model": "system",
    "llm_timeout_seconds": "system",
    "llm_key_source": "system",
    "llm_vision_enabled": "system",
}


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


def _field(user, key: str):
    (control,) = user.find(marker=f"set-{key}").elements
    return control


def _save(user, key: str) -> None:
    """Press the Save of the tab that owns ``key`` (per-tab Save)."""
    user.find(marker=f"set-save-{TAB_OF[key]}").click()


async def test_settings_page_shows_the_current_values(user, testdb):
    """The inputs are pre-filled from the Settings table (defaults for
    unset keys)."""
    testdb.set_setting("ntfy_topic", "bc-topic-seeded")
    testdb.set_setting("pause_deadline_seconds", "3600")
    testdb.set_setting("manual_session_deadline_seconds", "5400")
    await _login(user, testdb)
    await user.open("/settings")

    assert _field(user, "ntfy_topic").value == "bc-topic-seeded"
    assert _field(user, "pause_deadline_seconds").value == "3600"
    assert _field(user, "manual_session_deadline_seconds").value == "5400"


async def test_manual_session_deadline_defaults_to_an_hour(user, testdb):
    """A fresh install (no Settings row) pre-fills the manual session
    deadline with the DEFAULT_SETTINGS value (3600 s), not an empty
    field."""
    assert testdb.get_setting("manual_session_deadline_seconds") == "3600"
    await _login(user, testdb)
    await user.open("/settings")
    assert _field(user, "manual_session_deadline_seconds").value == "3600"


@pytest.mark.parametrize(
    "key, new_value, stored",
    TEXT_FIELDS,
    ids=[key for key, _v, _s in TEXT_FIELDS],
)
async def test_tab_save_writes_the_field_and_round_trips(
        user, testdb, key, new_value, stored):
    """Editing a field and pressing its tab's Save writes the tab's
    Settings rows (the edited field's new value, the tab's other
    fields' current values); a reloaded page shows the new value (the
    per-tab Save contract)."""
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, key).value = new_value
    _save(user, key)

    assert testdb.get_setting(key) == stored
    assert user.notify.contains("Settings saved")

    await user.open("/settings")  # reload: the value comes from the table
    assert _field(user, key).value == stored


async def test_invalid_values_write_nothing_and_name_the_keys(user, testdb):
    """Invalid fields make the tab's Save write nothing of the tab
    (all-or-nothing) and the notify lists the failing keys' names."""
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, "ntfy_topic").value = "bc-topic-would-be"
    _field(user, "pause_deadline_seconds").value = "not-a-number"
    _field(user, "max_concurrency").value = "0"
    user.find(marker="set-save-general").click()

    assert user.notify.contains(
        "invalid: pause_deadline_seconds, max_concurrency")
    # Nothing was written: the untouched field's edit is dropped too.
    assert testdb.get_setting("pause_deadline_seconds") == "1800"
    assert testdb.get_setting("max_concurrency") == "1"
    assert testdb.get_setting("ntfy_topic") == ""


async def test_pacing_fields_use_environment_fallback(user, testdb, monkeypatch):
    monkeypatch.setenv(pacing.ENV_KEYS["login"], "90")
    monkeypatch.setenv(pacing.ENV_KEYS["document"], "7.5")
    await _login(user, testdb)
    await user.open("/settings")

    assert _field(user, pacing.SETTING_KEYS["login"]).value == "90"
    assert _field(user, pacing.SETTING_KEYS["document"]).value == "7.5"


async def test_pacing_settings_override_environment(user, testdb, monkeypatch):
    monkeypatch.setenv(pacing.ENV_KEYS["login"], "90")
    testdb.set_setting(pacing.SETTING_KEYS["login"], "120")
    await _login(user, testdb)
    await user.open("/settings")

    assert _field(user, pacing.SETTING_KEYS["login"]).value == "120"


async def test_pacing_floor_rejects_the_whole_general_tab(user, testdb):
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, "ntfy_topic").value = "must-not-save"
    _field(user, pacing.SETTING_KEYS["login"]).value = "59"
    _field(user, pacing.SETTING_KEYS["document"]).value = "4.9"
    user.find(marker="set-save-general").click()

    assert user.notify.contains(pacing.SETTING_KEYS["login"])
    assert user.notify.contains(pacing.SETTING_KEYS["document"])
    assert testdb.get_setting("ntfy_topic") == ""
    assert testdb.get_setting(pacing.SETTING_KEYS["login"]) is None
    assert testdb.get_setting(pacing.SETTING_KEYS["document"]) is None

    _field(user, pacing.SETTING_KEYS["login"]).value = "60"
    _field(user, pacing.SETTING_KEYS["document"]).value = "5"
    user.find(marker="set-save-general").click()
    assert testdb.get_setting(pacing.SETTING_KEYS["login"]) == "60"
    assert testdb.get_setting(pacing.SETTING_KEYS["document"]) == "5"
    assert testdb.get_setting("ntfy_topic") == "must-not-save"


async def test_valid_save_after_fixing_the_field(user, testdb):
    """Once the invalid fields are fixed, the same Save writes
    everything (no stale rejection)."""
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, "pause_deadline_seconds").value = "not-a-number"
    user.find(marker="set-save-general").click()
    assert user.notify.contains("invalid: pause_deadline_seconds")

    _field(user, "pause_deadline_seconds").value = "2700"
    _field(user, "ntfy_topic").value = "bc-topic-after-fix"
    user.find(marker="set-save-general").click()

    assert user.notify.contains("Settings saved")
    assert testdb.get_setting("pause_deadline_seconds") == "2700"
    assert testdb.get_setting("ntfy_topic") == "bc-topic-after-fix"


async def test_ntfy_topic_is_opt_in(user, testdb):
    """The ntfy topic is opt-in (C1/F04): an unseeded fresh install has an
    empty topic (no push notifications), setting a topic stores it, and
    clearing it back to empty is a valid save (stores ""), unlike the
    required text fields."""
    assert testdb.get_setting("ntfy_topic") == ""
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, "ntfy_topic").value = "my-phone-topic"
    _save(user, "ntfy_topic")
    assert testdb.get_setting("ntfy_topic") == "my-phone-topic"
    assert user.notify.contains("Settings saved")

    _field(user, "ntfy_topic").value = "   "
    _save(user, "ntfy_topic")
    assert testdb.get_setting("ntfy_topic") == ""
    assert user.notify.contains("Settings saved")


async def test_recipe_catalog_switch_defaults_on(user, testdb):
    """The catalog switch is on by default (absent Settings row -> on,
    the D3 default)."""
    assert testdb.get_setting("recipe_catalog_enabled") is None
    await _login(user, testdb)
    await user.open("/settings")
    (switch,) = user.find(marker="set-recipe_catalog_enabled").elements
    assert switch.value is True


async def test_recipe_catalog_switch_round_trips(user, testdb):
    """The switch stores ``true``/``false`` via the single Save (read +
    saved directly, not a FIELDS entry) and a reloaded page shows the
    stored state."""
    await _login(user, testdb)
    await user.open("/settings")

    (switch,) = user.find(marker="set-recipe_catalog_enabled").elements
    assert switch.value is True  # the D3 default (on)
    switch.value = False
    user.find(marker="set-save-catalog").click()
    assert testdb.get_setting("recipe_catalog_enabled") == "false"

    await user.open("/settings")
    (switch,) = user.find(marker="set-recipe_catalog_enabled").elements
    assert switch.value is False
    switch.value = True
    user.find(marker="set-save-catalog").click()
    assert testdb.get_setting("recipe_catalog_enabled") == "true"


async def test_recipe_catalog_url_round_trips_and_allows_empty(user, testdb):
    """The catalog URL field writes its Settings row through the single
    Save; clearing it is valid (empty = the built-in default URL, the D3
    default), unlike the required text fields."""
    await _login(user, testdb)
    await user.open("/settings")

    assert _field(user, "recipe_catalog_url").value == ""
    _field(user, "recipe_catalog_url").value = "http://catalog.local/index.json"
    _save(user, "recipe_catalog_url")
    assert testdb.get_setting("recipe_catalog_url") \
        == "http://catalog.local/index.json"
    assert user.notify.contains("Settings saved")

    _field(user, "recipe_catalog_url").value = "   "
    _save(user, "recipe_catalog_url")
    assert testdb.get_setting("recipe_catalog_url") == ""

    await user.open("/settings")  # reload: the value comes from the table
    assert _field(user, "recipe_catalog_url").value == ""


async def test_contribute_repo_round_trips_and_allows_empty(user, testdb):
    """The Contribute repo field writes its Settings row through the
    single Save; clearing it is valid (empty = derive the PR target
    from the catalog URL)."""
    await _login(user, testdb)
    await user.open("/settings")

    assert _field(user, "recipe_contribute_repo").value == ""
    _field(user, "recipe_contribute_repo").value = \
        "https://github.com/acme/recipes"
    _save(user, "recipe_contribute_repo")
    assert testdb.get_setting("recipe_contribute_repo") \
        == "https://github.com/acme/recipes"
    assert user.notify.contains("Settings saved")

    _field(user, "recipe_contribute_repo").value = "   "
    _save(user, "recipe_contribute_repo")
    assert testdb.get_setting("recipe_contribute_repo") == ""


async def test_vault_fields_round_trip_and_allow_empty(user, testdb):
    """The vault fields write their Settings rows through the single
    Save; clearing one is valid (empty = environment fallback), unlike
    the required text fields (M4 C1)."""
    await _login(user, testdb)
    await user.open("/settings")

    assert _field(user, "vault_api_url").value == ""
    _field(user, "vault_api_url").value = "http://192.168.1.20:6100"
    _save(user, "vault_api_url")
    assert testdb.get_setting("vault_api_url") == "http://192.168.1.20:6100"
    assert user.notify.contains("Settings saved")

    _field(user, "vault_api_url").value = "   "
    _save(user, "vault_api_url")
    assert testdb.get_setting("vault_api_url") == ""

    _field(user, "vault_api_host").value = "vault.local"
    _save(user, "vault_api_host")
    assert testdb.get_setting("vault_api_host") == "vault.local"

    await user.open("/settings")  # reload: the value comes from the table
    assert _field(user, "vault_api_host").value == "vault.local"


async def test_yily_settings_are_provider_scoped_and_task_names_are_copyable(
        user, testdb):
    """Yily fields and complete names appear without replacing Vaultwarden."""
    from billcollector.yily import variable_names

    testdb.set_setting("vault_api_url", VAULT_URL)
    task_id = testdb.create_task("Bank Exact", "User Exact", enabled=True)
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, "credential_provider").value = "yily"
    _field(user, "yily_api_url").value = "https://yily.example"
    _field(user, "yily_environment_id").value = "ENV0123456789ab"
    names = variable_names("Bank Exact", "User Exact")
    for field_name, name in names.items():
        (control,) = user.find(
            marker=f"set-yily-name-{task_id}-{field_name}").elements
        assert control.value == name

    user.find(marker="set-save-vault").click()
    assert testdb.get_setting("credential_provider") == "yily"
    assert testdb.get_setting("yily_api_url") == "https://yily.example"
    assert testdb.get_setting("yily_environment_id") == "ENV0123456789ab"
    assert testdb.get_setting("vault_api_url") == VAULT_URL
    assert user.notify.contains("Settings saved")


async def test_yily_missing_token_hint_is_rendered(user, testdb, monkeypatch):
    monkeypatch.delenv("YILY_READ_TOKEN", raising=False)
    testdb.set_setting("credential_provider", "yily")
    testdb.set_setting("yily_api_url", "https://yily.example.invalid")
    testdb.set_setting("yily_environment_id", "ENV0123456789ab")
    await _login(user, testdb)
    await user.open("/settings")

    await user.should_see("YILY_READ_TOKEN is not set")
    await user.should_see("add it to apps/.env and restart BillCollector")


async def test_password_change_rejects_the_old_and_accepts_the_new(
        user, testdb, monkeypatch):
    """The change form (its own action, not the single Save) writes the
    new bcrypt hash; the old password is rejected at login, the new one
    accepted."""
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, "password-new").value = NEW_PASSWORD
    _field(user, "password-confirm").value = NEW_PASSWORD
    user.find(marker="set-save-password").click()

    assert user.notify.contains("Password updated")
    assert auth.verify_password(NEW_PASSWORD, auth.get_password_hash(testdb))
    now = [1000.0]
    monkeypatch.setattr(auth, "_now", lambda: now[0])
    monkeypatch.setattr(auth, "_backoff_jitter", lambda: 0.0)

    response = await user.http_client.post(
        "/login", data={"password": GOOD_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?error=wrong_password"

    now[0] = 1002.0
    response = await user.http_client.post(
        "/login", data={"password": NEW_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


async def test_password_change_validates_length_and_match(user, testdb):
    """Too-short and mismatched passwords are rejected with a notify
    and the stored hash is left untouched."""
    await _login(user, testdb)
    await user.open("/settings")

    _field(user, "password-new").value = "short-1"
    _field(user, "password-confirm").value = "short-1"
    user.find(marker="set-save-password").click()
    assert user.notify.contains("at least")
    assert auth.verify_password(GOOD_PASSWORD, auth.get_password_hash(testdb))

    _field(user, "password-new").value = NEW_PASSWORD
    _field(user, "password-confirm").value = "different-pass"
    user.find(marker="set-save-password").click()
    assert user.notify.contains("must match")
    assert auth.verify_password(GOOD_PASSWORD, auth.get_password_hash(testdb))


async def _wait(predicate, message: str, timeout: float = 5.0) -> None:
    """Poll until ``predicate()`` holds (the setup-check pass runs in a
    worker thread, so the test yields until it settles)."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.02)


async def test_save_requests_the_background_setup_recheck(
        user, testdb, monkeypatch):
    """W6 trigger matrix (round 2, D2b): a successful Save requests the
    setup check's background re-check - the re-check runs against the
    just-saved vault URL (one status call, no other change) and the
    page stays put (no navigation). The page-load pass (empty cache,
    no vault URL yet) settles first with zero status calls."""
    status_calls = []
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url, deadline=None:
            status_calls.append(url) or (True, "unlocked"))
    monkeypatch.setattr(sc, "vault_item_check",
                        lambda *a, **k: {"state": "ok", "match_count": 1})
    monkeypatch.setattr(
        catalog, "fetch_index_full",
        lambda url, timeout=10, deadline=None:
            ([], None, "2026-12-10T08:00:00+00:00", False))
    await _login(user, testdb)
    await user.open("/settings")

    # Page load with the conftest-reset empty cache kicks one
    # background pass; with no vault URL configured yet it makes no
    # status call. Wait for it to settle so the save's re-check does
    # not hit skip-if-busy.
    await _wait(lambda: not sc.in_flight,
                "the load-time pass did not settle")
    assert status_calls == []

    _field(user, "vault_api_url").value = VAULT_URL
    user.find(marker="set-save-vault").click()
    assert user.notify.contains("Settings saved")

    # The Save's hook requested exactly one background re-check, and
    # it used the just-saved vault URL (not the environment).
    await _wait(lambda: len(status_calls) == 1 and not sc.in_flight,
                "the save did not trigger the background recheck")
    assert status_calls == [VAULT_URL]

    # No navigation: the settings page is still mounted.
    assert user.find(marker="set-save-vault").elements


async def test_the_four_tabs_render(user, testdb):
    """The page renders the four tabs of ``TABS`` (Phase 4 item 1),
    each with its marker, the panels mounted, and the General tab
    active by default."""
    await _login(user, testdb)
    await user.open("/settings")

    (tabs,) = user.find(marker="settings-tabs").elements
    assert tabs.value == "general"
    for key, _label, _icon in ui_settings.TABS:
        assert user.find(marker=f"settings-tab-{key}").elements
    assert user.find(marker="settings-panels").elements


async def test_max_concurrency_shows_the_restart_required_badge(
        user, testdb):
    """FR-4.3: ``max_concurrency`` takes effect on the next daemon
    start, so its row renders the amber ``Restart required`` pill next
    to the input (no other field gets the badge)."""
    await _login(user, testdb)
    await user.open("/settings")

    (badge,) = user.find(marker="set-restart-max_concurrency").elements
    assert badge.text == "Restart required"
    assert "bg-amber-500/10" in " ".join(badge.classes)


async def test_recheck_is_requested_only_by_vault_and_catalog_saves(
        user, testdb, monkeypatch):
    """Round-2 D2b trigger matrix, per tab: only the Vault and Catalog
    tab Saves request the setup check's background re-check (their
    fields change the check targets); the General and System Saves do
    not. The completed-pass count is the discriminator: the page-load
    pass runs once, then only a re-checking tab's Save adds a pass."""
    pass_calls = []

    def fake_pass(db, service="All", status="All", deadline=None):
        pass_calls.append(1)
        return {"vault": "not configured",
                "catalog": {"state": "disabled", "count": None,
                            "error": None},
                "tasks": []}

    monkeypatch.setattr(sc, "run_setup_check", fake_pass)
    await _login(user, testdb)
    await user.open("/settings")

    # The page-load pass (conftest-reset empty cache) settles first.
    await _wait(lambda: len(pass_calls) == 1 and not sc.in_flight,
                "the load-time pass did not settle")

    # The General and System Saves save fine but request no re-check.
    _field(user, "ntfy_topic").value = "bc-topic-general"
    user.find(marker="set-save-general").click()
    assert user.notify.contains("Settings saved")
    _field(user, "display_start").value = "102"
    user.find(marker="set-save-system").click()
    assert user.notify.contains("Settings saved")

    # Give a spurious re-check (there is none) time to appear.
    for _ in range(50):
        await asyncio.sleep(0.02)
    assert len(pass_calls) == 1

    # The Catalog tab's Save requests exactly one background pass.
    user.find(marker="set-save-catalog").click()
    assert user.notify.contains("Settings saved")
    await _wait(lambda: len(pass_calls) == 2 and not sc.in_flight,
                "the catalog save did not trigger the background recheck")


async def test_settings_vault_card_sync_button(user, testdb, monkeypatch):
    """The Vault card's **Sync vault** button (vault-sync plan): it
    kicks the shared ``request_sync`` worker (patched here), disables
    the button while the sync runs and reports the bounded outcome
    beside it (``Syncing vault…`` → ``Vault sync failed: …`` in red);
    the requested re-check is ``None`` (the settings page has no panel
    of its own; the module cache is still updated inside the worker's
    re-check)."""
    monkeypatch.setenv("BW_API_URL", VAULT_URL)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    monkeypatch.setattr(
        sc, "bitwarden_api_check_status",
        lambda url, deadline=None: (True, "unlocked"))
    monkeypatch.setattr(sc, "vault_item_check",
                        lambda *a, **k: {"state": "ok", "match_count": 1})
    monkeypatch.setattr(
        catalog, "fetch_index_full",
        lambda url, timeout=10, deadline=None:
            ([], None, "2026-12-10T08:00:00+00:00", False))

    sync_calls = []

    def fake_request_sync(d, on_sync=None, on_recheck=None):
        sync_calls.append({"db": d, "on_recheck": on_recheck})

        def deliver():
            time.sleep(0.1)
            on_sync({"state": "error",
                     "error": "sync failed (status 400)"})

        threading.Thread(target=deliver, daemon=True).start()

    monkeypatch.setattr(ui_settings, "request_sync", fake_request_sync)

    await _login(user, testdb)
    await user.open("/settings")
    await _wait(lambda: not sc.in_flight,
                "the load-time pass did not settle")

    (btn,) = user.find(marker="set-vault-sync").elements
    (status,) = user.find(marker="set-vault-sync-status").elements

    # The click handler runs inline (a sync handler): the button is
    # disabled and the status armed before the (fake) worker delivers.
    user.find(marker="set-vault-sync").click()
    assert btn.enabled is False
    assert status.text == "Syncing vault…"

    await _wait(lambda: status.text.startswith("Vault sync failed"),
                "the sync outcome did not land on the status label")
    assert "sync failed (status 400)" in status.text
    assert "text-rose-400" in " ".join(status.classes)
    assert btn.enabled is True

    # The handler passes the page's own connection (same file as the
    # fixture's connection, a different object) and requests no panel
    # re-check of its own.
    assert len(sync_calls) == 1
    assert sync_calls[0]["db"].path == os.environ["BC_UI_TEST_DB"]
    assert sync_calls[0]["on_recheck"] is None


async def test_llm_settings_defaults_and_round_trip(user, testdb):
    await _login(user, testdb)
    await user.open("/settings")
    assert _field(user, "llm_url").value == ""
    assert _field(user, "llm_model").value == ""
    assert _field(user, "llm_timeout_seconds").value == "120"
    assert _field(user, "llm_key_source").value == "environment"
    assert _field(user, "llm_vision_enabled").value is False

    _field(user, "llm_url").value = "http://127.0.0.1:11434/v1"
    _field(user, "llm_model").value = "local-model"
    _field(user, "llm_timeout_seconds").value = "45"
    _field(user, "llm_key_source").value = "vault"
    _field(user, "llm_vision_enabled").value = True
    user.find(marker="set-save-system").click()

    assert user.notify.contains("Settings saved")
    assert testdb.get_setting("llm_url") == "http://127.0.0.1:11434/v1"
    assert testdb.get_setting("llm_model") == "local-model"
    assert testdb.get_setting("llm_timeout_seconds") == "45"
    assert testdb.get_setting("llm_key_source") == "vault"
    assert testdb.get_setting("llm_vision_enabled") == "true"
    assert testdb.get_setting("llm_api_key") is None

    await user.open("/settings")
    assert _field(user, "llm_url").value == "http://127.0.0.1:11434/v1"
    assert _field(user, "llm_model").value == "local-model"
    assert _field(user, "llm_timeout_seconds").value == "45"
    assert _field(user, "llm_key_source").value == "vault"
    assert _field(user, "llm_vision_enabled").value is True


async def test_llm_url_model_pair_is_all_or_nothing(user, testdb):
    await _login(user, testdb)
    await user.open("/settings")
    _field(user, "display_start").value = "103"
    _field(user, "llm_url").value = "http://127.0.0.1:11434/v1"
    user.find(marker="set-save-system").click()

    assert user.notify.contains("invalid: llm_url, llm_model")
    assert testdb.get_setting("llm_url") == ""
    assert testdb.get_setting("llm_model") == ""
    assert testdb.get_setting("display_start") == "99"

    _field(user, "llm_model").value = "local-model"
    user.find(marker="set-save-system").click()
    assert user.notify.contains("Settings saved")
    assert testdb.get_setting("llm_url") == "http://127.0.0.1:11434/v1"
    assert testdb.get_setting("llm_model") == "local-model"
    assert testdb.get_setting("display_start") == "103"


def test_llm_select_and_bool_validation():
    assert ui_settings._validate(
        "llm_key_source", "select", "environment") == "environment"
    assert ui_settings._validate(
        "llm_key_source", "select", "vault") == "vault"
    assert ui_settings._validate(
        "llm_key_source", "select", "other") is None
    assert ui_settings._validate(
        "llm_vision_enabled", "bool", True) == "true"
    assert ui_settings._validate(
        "llm_vision_enabled", "bool", "off") == "false"
    assert ui_settings._validate(
        "llm_vision_enabled", "bool", "not-a-bool") is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
