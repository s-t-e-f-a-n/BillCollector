import base64
import json
import os
from types import SimpleNamespace
from unittest import mock

import pytest
import yily as yily_sdk

from billcollector import recipe_safety, runner, secrets, vault, yily
from billcollector.db import Database
from billcollector.ui import auth, setup_check


SERVICE = "Portal"
USER = "Alice"
PASSWORD = "synthetic-credential"
TOKEN = "yily_" + "a" * 32
ENVIRONMENT = "ENV0123456789ab"
TASK = {"id": 1, "service": SERVICE, "user": USER, "status": "idle", "mode": "auto"}


class MemoryDB:
    def __init__(self, key):
        self.settings = {"credential_provider": key}
        self.tasks = []
        if key == "vaultwarden":
            self.settings.update({
                "vault_api_url": "http://127.0.0.1:8080",
                "vault_api_host": "vault.internal",
            })
        else:
            self.settings.update({
                "yily_api_url": "https://yily.example.invalid",
                "yily_environment_id": ENVIRONMENT,
            })

    def get_setting(self, key):
        return self.settings.get(key)

    def set_setting(self, key, value):
        self.settings[key] = value

    def list_tasks(self):
        return list(self.tasks)


class Adapter:
    def __init__(self, key, db):
        self.key = key
        self.db = db
        self.provider = secrets.provider(db)
        self.status_calls = []
        self.fetch_calls = []
        self.read_calls = []
        self.values = {}
        self.responders = []
        self.transport_installed = False
        self.request_calls = []


@pytest.fixture(autouse=True)
def _stub_catalog_network(monkeypatch):
    monkeypatch.setattr(
        setup_check.catalog, "fetch_index_full",
        lambda *args, **kwargs: ([], None, "2026-12-30T00:00:00+00:00", False))


@pytest.fixture
def ui_db(user):
    db = Database(path=os.environ["BC_UI_TEST_DB"])
    yield db
    db.close()


@pytest.fixture
def onboarding(ui_db):
    ui_db.conn.execute("DELETE FROM Settings WHERE key='onboarding_done'")
    ui_db.conn.commit()


async def _ui_login(user, db):
    auth.set_password_hash(db, auth.hash_password("ui-test-pass-1"))
    response = await user.http_client.post(
        "/login", data={"password": "ui-test-pass-1"}, follow_redirects=False)
    assert response.status_code == 303


def _configure_ui_provider(db, key, monkeypatch):
    db.set_setting("credential_provider", key)
    if key == "vaultwarden":
        db.set_setting("vault_api_url", "http://127.0.0.1:8080")
        db.set_setting("vault_api_host", "vault.internal")
    else:
        db.set_setting("yily_api_url", "https://yily.example.invalid")
        db.set_setting("yily_environment_id", ENVIRONMENT)
        monkeypatch.setenv("YILY_READ_TOKEN", TOKEN)
    return Adapter(key, db)


def _select_ui_provider(user, key):
    (select,) = user.find(marker="onb-credential-provider").elements
    select.value = key


@pytest.fixture(params=["vaultwarden", "yily"])
def adapter(request, monkeypatch):
    key = request.param
    if key == "yily":
        monkeypatch.setenv("YILY_READ_TOKEN", TOKEN)
    return Adapter(key, MemoryDB(key))


def _add_vault_responder(monkeypatch, adapter, responder, kind):
    if not adapter.transport_installed:
        def request(method, url, payload=None, deadline=None, *, host=None):
            call = (method, url, payload, deadline, host)
            adapter.request_calls.append(call)
            for candidate in adapter.responders:
                response = candidate(call)
                if response is not None:
                    return response
            raise AssertionError(f"unexpected Vaultwarden request: {call}")

        monkeypatch.setattr(vault, "vault_request", request)
        adapter.transport_installed = True
    adapter.responders = [
        existing for existing in adapter.responders
        if getattr(existing, "kind", None) != kind]
    responder.kind = kind
    adapter.responders.append(responder)


def _healthy_status(monkeypatch, adapter):
    if adapter.key == "vaultwarden":
        def status(call):
            _method, url, _payload, deadline, host = call
            if not url.endswith("/status"):
                return None
            adapter.status_calls.append((url, deadline, host))
            return SimpleNamespace(text=json.dumps({
                "success": True,
                "data": {"template": {"status": "unlocked"}},
            }))

        _add_vault_responder(monkeypatch, adapter, status, "status")
        return

    def send(_self, _request):
        adapter.status_calls.append("metadata")
        return yily_sdk.TransportResponse(
            status_code=200, headers={}, body=json.dumps({"data": {}}).encode())

    monkeypatch.setattr(yily._RetryTransport, "send", send)


def _sdk_values(monkeypatch, adapter, values):
    adapter.values = dict(values)

    def get(_self, name):
        adapter.read_calls.append(name)
        if name not in adapter.values:
            raise yily_sdk.YilyError(
                yily_sdk.YilyErrorCode.VARIABLE_NOT_FOUND,
                "synthetic missing value")
        return adapter.values[name]

    monkeypatch.setattr(yily_sdk.Client, "get", get)


def _credential_values(adapter, uri="https://portal.example/login"):
    if adapter.key == "yily":
        names = yily.variable_names(SERVICE, USER)
        values = {
            names["username"]: USER,
            names["password"]: PASSWORD,
        }
        if uri is not None:
            values[names["uri"]] = uri
        return values
    return {
        "item_id": "item-1",
        "user": USER,
        "password": PASSWORD,
        "otp": "111111",
        "url": uri,
        "urls": [uri] if uri else [],
    }


def _fake_fetch(monkeypatch, adapter, uri="https://portal.example/login"):
    if adapter.key == "vaultwarden":
        raw = _credential_values(adapter, uri)
        if uri == "https://portal.example/login":
            raw["urls"] = [uri, "https://portal.example/sso"]
        item_name = f"{SERVICE} {USER}"
        detail = {
            "id": raw["item_id"],
            "name": item_name,
            "login": {
                "username": raw["user"],
                "password": raw["password"],
                "uris": [{"uri": value} for value in raw["urls"]],
            },
        }

        def fetch(call):
            _method, url, _payload, _deadline, host = call
            if "/list/object/items?search=" in url:
                assert url.endswith("/list/object/items?search=Portal%20Alice")
                api_url = url.split("/list/object/items", 1)[0]
                adapter.fetch_calls.append((api_url, SERVICE, USER, host))
                return SimpleNamespace(text=json.dumps({
                    "success": True,
                    "data": {"data": [{"id": "item-1", "name": item_name}]},
                }))
            if url.endswith("/object/item/item-1"):
                return SimpleNamespace(text=json.dumps({
                    "success": True, "data": detail}))
            if url.endswith("/object/totp/item-1"):
                return SimpleNamespace(text=json.dumps({
                    "data": {"data": raw["otp"]}}))
            return None

        _add_vault_responder(monkeypatch, adapter, fetch, "fetch")
        return

    _sdk_values(monkeypatch, adapter, _credential_values(adapter, uri))


def _assert_fetch_identity(adapter):
    if adapter.key == "vaultwarden":
        assert adapter.fetch_calls == [(
            "http://127.0.0.1:8080", SERVICE, USER, "vault.internal")]
        return
    names = yily.variable_names(SERVICE, USER)
    assert names["username"] in adapter.read_calls
    assert names["password"] in adapter.read_calls


@pytest.mark.parametrize("manual", [False, True], ids=["automatic", "manual"])
def test_healthy_real_status_reaches_fetch_in_runner_preflight(
        adapter, monkeypatch, manual):
    _healthy_status(monkeypatch, adapter)
    _fake_fetch(monkeypatch, adapter)

    if manual:
        credentials = runner._manual_vault_preflight(TASK, adapter.db)
    else:
        credentials = runner._preflight_for_run(TASK, adapter.db)

    assert credentials is not None
    assert credentials.username == USER
    assert credentials.password == PASSWORD
    _assert_fetch_identity(adapter)
    assert len(adapter.status_calls) == 1


def test_public_status_and_connection_use_canonical_ready(adapter, monkeypatch):
    _healthy_status(monkeypatch, adapter)
    assert adapter.provider.check_status() == (True, "ready")
    values = adapter.provider.effective_settings()
    assert adapter.provider.check_connection(values) == (True, "ready")


def test_unconfigured_public_status_and_connection_are_failed_not_locked(
        adapter, monkeypatch):
    if adapter.key == "vaultwarden":
        adapter.db.settings["vault_api_url"] = ""
    else:
        adapter.db.settings["yily_api_url"] = ""
        adapter.db.settings["yily_environment_id"] = ""
        monkeypatch.delenv("YILY_READ_TOKEN", raising=False)
    assert adapter.provider.check_status() == (False, None)
    assert adapter.provider.check_connection({}) == (False, None)


def test_yily_partial_configuration_has_explicit_interactive_error_contract(monkeypatch):
    adapter = Adapter("yily", MemoryDB("yily"))
    monkeypatch.delenv("YILY_READ_TOKEN", raising=False)
    with mock.patch.object(yily._RetryTransport, "send") as send:
        with pytest.raises(secrets.CredentialProviderError,
                           match="YILY_READ_TOKEN is not set"):
            adapter.provider.check_connection(adapter.provider.effective_settings())
        assert adapter.provider.check_status() == (False, None)
        assert adapter.provider.check_connection({}) == (False, None)
    send.assert_not_called()


class StatusProvider:
    key = "stub"
    label = "Stub"
    sync_label = None

    def __init__(self, status, configured=True):
        self.status = status
        self.configured_result = configured
        self.fetch_calls = []
        self.readiness_calls = []

    def configured(self):
        return self.configured_result

    def check_status(self, deadline=None):
        if isinstance(self.status, Exception):
            raise self.status
        return self.status

    def fetch_credentials(self, service, user):
        self.fetch_calls.append((service, user))
        return secrets.Credentials(USER, PASSWORD, uris=())

    def task_readiness(self, service, user, status=None, deadline=None):
        self.readiness_calls.append((service, user, status, deadline))
        return {"state": "ok", "match_count": 1}


@pytest.mark.parametrize("manual", [False, True], ids=["automatic", "manual"])
@pytest.mark.parametrize("status", [
    (True, "locked"),
    (False, None),
    (True, "unlocked"),
    (True, "unexpected"),
    (True, None),
    None,
    (True,),
    secrets.CredentialProviderError("status check failed"),
])
def test_non_ready_status_never_fetches_credentials(
        monkeypatch, manual, status):
    selected = StatusProvider(status)
    monkeypatch.setattr(secrets, "provider", lambda db: selected)

    if manual:
        assert runner._manual_vault_preflight(TASK, MemoryDB("vaultwarden")) is None
    else:
        with pytest.raises(secrets.CredentialProviderError) as error:
            runner._preflight_for_run(TASK, MemoryDB("vaultwarden"))
        if status == (True, "locked"):
            assert "locked" in str(error.value)
        else:
            assert "locked" not in str(error.value)
    assert selected.fetch_calls == []


def test_unconfigured_provider_never_checks_or_fetches(monkeypatch):
    selected = StatusProvider((True, "ready"), configured=False)
    monkeypatch.setattr(secrets, "provider", lambda db: selected)
    with pytest.raises(secrets.CredentialProviderError, match="not configured"):
        runner._preflight_for_run(TASK, MemoryDB("vaultwarden"))
    assert selected.fetch_calls == []


def _setup_db(adapter):
    adapter.db.tasks = [dict(TASK)]
    return adapter.db


def _disable_catalog(monkeypatch):
    monkeypatch.setattr(setup_check.catalog, "catalog_url", lambda db: None)
    monkeypatch.setattr(
        setup_check, "_local_row_fields", lambda task: ("present", "ok"))


@pytest.mark.parametrize("status,expected_state,expected_readiness", [
    ((True, "ready"), "unlocked", 1),
    ((True, "locked"), "locked", 0),
    ((False, None), "unreachable", 0),
    ((True, "unlocked"), "unreachable", 0),
    ((True, "unexpected"), "unreachable", 0),
])
def test_setup_check_uses_only_canonical_status_for_generic_decisions(
        monkeypatch, status, expected_state, expected_readiness):
    selected = StatusProvider(status)
    db = MemoryDB("vaultwarden")
    db.tasks = [dict(TASK)]
    monkeypatch.setattr(secrets, "provider", lambda db: selected)
    _disable_catalog(monkeypatch)

    result = setup_check.run_setup_check(db)

    assert result["vault"] == expected_state
    assert result["tasks"][0]["vault"] == (
        "ok" if expected_readiness else expected_state)
    assert len(selected.readiness_calls) == expected_readiness
    if expected_readiness:
        assert selected.readiness_calls[0][2] == (True, "ready")


def test_real_adapter_status_composes_with_setup_check_without_second_status(
        adapter, monkeypatch):
    _healthy_status(monkeypatch, adapter)
    _disable_catalog(monkeypatch)
    _setup_db(adapter)
    if adapter.key == "vaultwarden":
        searches = []

        def search(url, item_name, *, host=None, deadline=None):
            searches.append((url, item_name, host, deadline))
            return [{"id": "item-1", "name": item_name}]

        monkeypatch.setattr(vault, "_search_exact_items", search)
    else:
        _sdk_values(monkeypatch, adapter, _credential_values(adapter))

    result = setup_check.run_setup_check(adapter.db)

    assert result["vault"] == "unlocked"
    assert result["tasks"][0]["vault"] == "ok"
    assert len(adapter.status_calls) == 1
    if adapter.key == "vaultwarden":
        assert searches == [(
            "http://127.0.0.1:8080", "Portal Alice", "vault.internal", None)]


def test_vaultwarden_prechecked_ready_translates_without_status_request(monkeypatch):
    adapter = Adapter("vaultwarden", MemoryDB("vaultwarden"))
    status_calls = []
    searches = []
    monkeypatch.setattr(
        vault, "bitwarden_api_check_status",
        lambda *args, **kwargs: status_calls.append((args, kwargs)))

    def search(url, item_name, *, host=None, deadline=None):
        searches.append((url, item_name, host, deadline))
        return [{"id": "item-1", "name": item_name}]

    monkeypatch.setattr(vault, "_search_exact_items", search)
    result = adapter.provider.task_readiness(
        SERVICE, USER, status=(True, "ready"))

    assert result == {"state": "ok", "match_count": 1}
    assert status_calls == []
    assert searches == [(
        "http://127.0.0.1:8080", "Portal Alice", "vault.internal", None)]


def test_setup_check_legacy_shims_keep_raw_vaultwarden_status(monkeypatch):
    adapter = Adapter("vaultwarden", MemoryDB("vaultwarden"))
    _setup_db(adapter)
    _disable_catalog(monkeypatch)
    status_calls = []
    item_calls = []

    def status(url, deadline=None):
        status_calls.append((url, deadline))
        return True, "unlocked"

    def item(url, service, user, status=None, deadline=None):
        item_calls.append((url, service, user, status, deadline))
        return {"state": "ok", "match_count": 1}

    monkeypatch.setattr(setup_check, "bitwarden_api_check_status", status)
    monkeypatch.setattr(setup_check, "vault_item_check", item)
    result = setup_check.run_setup_check(adapter.db)

    assert result["vault"] == "unlocked"
    assert result["tasks"][0]["vault"] == "ok"
    assert status_calls == [("http://127.0.0.1:8080", None)]
    assert item_calls == [(
        "http://127.0.0.1:8080", SERVICE, USER, (True, "unlocked"), None)]


def test_runner_legacy_shims_keep_raw_vaultwarden_status(monkeypatch):
    db = MemoryDB("vaultwarden")
    calls = []
    monkeypatch.setenv("BW_API_URL", "http://127.0.0.1:8080")
    monkeypatch.setenv("BW_API_HOST", "vault.internal")
    monkeypatch.setattr(runner, "pinned_api_url", lambda *args: None)
    monkeypatch.setattr(
        runner, "bitwarden_api_check_status",
        lambda url: calls.append(("status", url)) or (True, "unlocked"))
    monkeypatch.setattr(
        runner, "fetch_credentials",
        lambda url, service, user: calls.append(("fetch", url, service, user))
        or {"user": USER, "password": PASSWORD})

    result = runner._preflight_for_run(TASK, db)

    assert result["user"] == USER
    assert calls == [
        ("status", "http://127.0.0.1:8080"),
        ("fetch", "http://127.0.0.1:8080", SERVICE, USER),
    ]


def test_fetch_preserves_uris_context_and_empty_uri_fail_closed(
        adapter, monkeypatch):
    _fake_fetch(monkeypatch, adapter)
    credentials = adapter.provider.fetch_credentials(SERVICE, USER)
    expected_uris = (
        ("https://portal.example/login", "https://portal.example/sso")
        if adapter.key == "vaultwarden" else ("https://portal.example/login",))
    assert credentials.uris == expected_uris
    assert credentials.uri == expected_uris[0]
    assert credentials.provider_context == (
        "item-1" if adapter.key == "vaultwarden" else None)
    recipe_safety.ensure_credential_origin(
        "https://portal.example/login", credentials.uris)
    _assert_fetch_identity(adapter)

    _fake_fetch(monkeypatch, adapter, uri=None)
    empty = adapter.provider.fetch_credentials(SERVICE, USER)
    assert empty.uris == ()
    assert empty.uri is None
    with pytest.raises(ValueError, match="provider item has no URI"):
        recipe_safety.ensure_credential_origin(
            "https://portal.example/login", empty.uris)


def test_readiness_preserves_exact_identity_and_missing_state(adapter, monkeypatch):
    if adapter.key == "vaultwarden":
        searches = []

        def search(url, item_name, *, host=None, deadline=None):
            searches.append(item_name)
            return []

        monkeypatch.setattr(vault, "_search_exact_items", search)
        result = adapter.provider.task_readiness(
            SERVICE, USER, status=(True, "ready"))
        assert searches == ["Portal Alice"]
        assert result["state"] == "missing"
        return

    names = yily.variable_names(SERVICE, USER)
    _sdk_values(monkeypatch, adapter, {})
    result = adapter.provider.task_readiness(SERVICE, USER)
    assert result["state"] == "missing"
    assert result["missing"] == ["username", "password"]
    assert result["missing_names"] == [names["username"], names["password"]]
    assert adapter.read_calls == [names["username"], names["password"]]


def test_fresh_totp_is_refetched_and_seed_is_not_persisted(adapter, monkeypatch):
    if adapter.key == "vaultwarden":
        calls = []

        def totp(url, *, host=None):
            calls.append((url, host))
            value = "111111" if len(calls) == 1 else "222222"
            return json.dumps({"data": {"data": value}})

        monkeypatch.setattr(vault, "get_totp", totp)
        credentials = secrets.Credentials(
            USER, PASSWORD, provider_context="item-1")
        assert adapter.provider.fresh_totp(SERVICE, USER, credentials) == "111111"
        assert adapter.provider.fresh_totp(SERVICE, USER, credentials) == "222222"
        assert calls == [(
            "http://127.0.0.1:8080/object/totp/item-1", "vault.internal")] * 2
    else:
        names = yily.variable_names(SERVICE, USER)
        seed = base64.b32encode(b"12345678901234567890").decode("ascii")
        _sdk_values(monkeypatch, adapter, {names["totp_secret"]: seed})
        with mock.patch.object(yily.time, "time", side_effect=[59, 89]):
            first = adapter.provider.fresh_totp(SERVICE, USER)
            second = adapter.provider.fresh_totp(SERVICE, USER)
        assert first == "287082"
        assert second != first
        assert adapter.read_calls.count(names["totp_secret"]) == 2

    persisted = repr(adapter.db.settings)
    assert PASSWORD not in persisted
    assert TOKEN not in persisted
    if adapter.key == "yily":
        assert seed not in persisted


def test_sync_support_matches_adapter_contract(adapter, monkeypatch):
    if adapter.key == "vaultwarden":
        calls = []
        monkeypatch.setattr(
            vault, "sync_vault",
            lambda url, deadline=None, *, host=None:
            calls.append((url, deadline, host)) or {"state": "ok"})
        assert adapter.provider.sync(deadline=20) == {"state": "ok"}
        assert calls == [("http://127.0.0.1:8080", 20, "vault.internal")]
    else:
        assert adapter.provider.sync() == {
            "state": "error", "error": "Yily does not need a vault sync"}
        assert adapter.status_calls == []


def test_existing_ui_presentation_vocabulary_is_unchanged():
    assert setup_check.setup_provider_line("unlocked", "Vaultwarden") == (
        "Vault: reachable and unlocked", "text-emerald-400")
    assert setup_check.setup_provider_line("unlocked", "Yily") == (
        "Yily: reachable and ready", "text-emerald-400")
    assert setup_check.setup_provider_cell({
        "vault": "ok", "provider_label": "Vaultwarden"}) == (
            "vault item OK", "text-emerald-400")
    assert setup_check.setup_provider_cell({
        "vault": "ok", "provider_label": "Yily"}) == (
            "credentials ready", "text-emerald-400")


def test_vaultwarden_readiness_distinguishes_multiple_matches(monkeypatch):
    adapter = Adapter("vaultwarden", MemoryDB("vaultwarden"))
    monkeypatch.setattr(
        vault, "_search_exact_items",
        lambda *args, **kwargs: [{"id": "one"}, {"id": "two"}])
    result = adapter.provider.task_readiness(
        SERVICE, USER, status=(True, "ready"))
    assert result == {"state": "multiple", "match_count": 2}


def test_yily_readiness_distinguishes_invalid_required_values(monkeypatch):
    monkeypatch.setenv("YILY_READ_TOKEN", TOKEN)
    adapter = Adapter("yily", MemoryDB("yily"))
    names = yily.variable_names(SERVICE, USER)
    _sdk_values(monkeypatch, adapter, {
        names["username"]: "", names["password"]: PASSWORD})
    result = adapter.provider.task_readiness(SERVICE, USER)
    assert result["state"] == "invalid"
    assert result["invalid"] == ["username"]
    assert result["invalid_names"] == [names["username"]]


def test_status_errors_are_bounded_and_sanitized(adapter, monkeypatch):
    sensitive = "synthetic-sensitive-response-value"
    if adapter.key == "vaultwarden":
        monkeypatch.setattr(
            vault, "bitwarden_api_check_status",
            mock.Mock(side_effect=vault.VaultAPIError("status check failed")))
    else:
        monkeypatch.setattr(
            yily._RetryTransport, "send",
            mock.Mock(side_effect=OSError(sensitive)))
    with pytest.raises(secrets.CredentialProviderError) as error:
        adapter.provider.check_status()
    assert sensitive not in str(error.value)
    assert TOKEN not in str(error.value)
    assert len(str(error.value)) < 200


@pytest.mark.parametrize("key", ["vaultwarden", "yily"])
async def test_onboarding_healthy_real_connection_uses_canonical_status(
        user, ui_db, onboarding, monkeypatch, key):
    adapter = _configure_ui_provider(ui_db, key, monkeypatch)
    _healthy_status(monkeypatch, adapter)
    await _ui_login(user, ui_db)
    await user.open("/onboarding")
    _select_ui_provider(user, key)

    user.find(marker="onb-vault-check").click()

    expected = ("Vault reachable and unlocked" if key == "vaultwarden"
                else "Yily reachable and ready")
    assert user.notify.contains(expected)
    assert len(adapter.status_calls) == 1


async def test_onboarding_check_says_when_the_yily_token_is_missing(
        user, ui_db, onboarding, monkeypatch):
    _configure_ui_provider(ui_db, "yily", monkeypatch)
    monkeypatch.delenv("YILY_READ_TOKEN")
    await _ui_login(user, ui_db)
    await user.open("/onboarding")
    _select_ui_provider(user, "yily")

    user.find(marker="onb-vault-check").click()

    assert user.notify.contains("YILY_READ_TOKEN is not set")


@pytest.mark.parametrize(("status", "reason"), (
    (401, "Yily rejected the read token"),
    (403, "the read token has no access to this environment"),
    (404, "Yily environment not found"),
))
async def test_onboarding_yily_http_reason_is_detailed_and_sanitized(
        user, ui_db, onboarding, monkeypatch, status, reason):
    _configure_ui_provider(ui_db, "yily", monkeypatch)
    response = yily_sdk.TransportResponse(
        status_code=status, headers={}, body=b"private response detail")
    monkeypatch.setattr(yily._RetryTransport, "send",
                        mock.Mock(return_value=response))
    await _ui_login(user, ui_db)
    await user.open("/onboarding")
    _select_ui_provider(user, "yily")
    user.find(marker="onb-vault-check").click()

    messages = "\n".join(user.notify.messages)
    assert reason in messages
    assert TOKEN not in messages
    assert "private response detail" not in messages
    assert "https://yily.example.invalid" not in messages


@pytest.mark.parametrize("key", ["vaultwarden", "yily"])
async def test_onboarding_locked_connection_decision_agrees_with_runner(
        user, ui_db, onboarding, monkeypatch, key):
    _configure_ui_provider(ui_db, key, monkeypatch)
    monkeypatch.setattr(
        secrets.PROVIDER_TYPES[key], "check_connection",
        lambda self, values, deadline=None: (True, "locked"))
    await _ui_login(user, ui_db)
    await user.open("/onboarding")
    _select_ui_provider(user, key)

    user.find(marker="onb-vault-check").click()

    assert user.notify.contains("locked")


@pytest.mark.parametrize("key", ["vaultwarden", "yily"])
async def test_onboarding_rejects_noncanonical_healthy_status(
        user, ui_db, onboarding, monkeypatch, key):
    _configure_ui_provider(ui_db, key, monkeypatch)
    monkeypatch.setattr(
        secrets.PROVIDER_TYPES[key], "check_connection",
        lambda self, values, deadline=None: (True, "unlocked"))
    await _ui_login(user, ui_db)
    await user.open("/onboarding")
    _select_ui_provider(user, key)

    user.find(marker="onb-vault-check").click()

    expected = ("status check failed" if key == "vaultwarden"
                else "Yily check failed")
    assert user.notify.contains(expected)
    assert not user.notify.contains("reachable and unlocked")
    assert not user.notify.contains("reachable and ready")


@pytest.mark.parametrize("key", ["vaultwarden", "yily"])
async def test_onboarding_healthy_real_readiness_agrees_with_setup_check(
        user, ui_db, onboarding, monkeypatch, key):
    adapter = _configure_ui_provider(ui_db, key, monkeypatch)
    _healthy_status(monkeypatch, adapter)
    task_id = ui_db.create_task(SERVICE, USER, enabled=True)
    if key == "vaultwarden":
        monkeypatch.setattr(
            vault, "_search_exact_items",
            lambda url, item_name, **kwargs: [{"id": "item-1", "name": item_name}])
    else:
        _sdk_values(monkeypatch, adapter, _credential_values(adapter))
    await _ui_login(user, ui_db)
    await user.open("/onboarding")
    _select_ui_provider(user, key)

    user.find(marker="onb-check-all").click()

    (label,) = user.find(marker=f"onb-readiness-{task_id}").elements
    assert label.text == ("vault item OK" if key == "vaultwarden"
                          else "credentials ready")
    assert len(adapter.status_calls) == 1


@pytest.mark.parametrize("key", ["vaultwarden", "yily"])
async def test_onboarding_locked_readiness_never_reads_task_credentials(
        user, ui_db, onboarding, monkeypatch, key):
    adapter = _configure_ui_provider(ui_db, key, monkeypatch)
    task_id = ui_db.create_task(SERVICE, USER, enabled=True)
    monkeypatch.setattr(
        secrets.PROVIDER_TYPES[key], "check_status",
        lambda self, deadline=None: (True, "locked"))
    if key == "vaultwarden":
        monkeypatch.setattr(
            vault, "_search_exact_items",
            lambda *args, **kwargs: adapter.read_calls.append("search"))
    else:
        _sdk_values(monkeypatch, adapter, _credential_values(adapter))
    await _ui_login(user, ui_db)
    await user.open("/onboarding")
    _select_ui_provider(user, key)

    user.find(marker="onb-check-all").click()

    (label,) = user.find(marker=f"onb-readiness-{task_id}").elements
    assert "locked" in label.text
    assert adapter.read_calls == []
