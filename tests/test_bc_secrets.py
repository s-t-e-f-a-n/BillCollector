"""Provider-neutral credential contract and adapter compatibility tests."""

import json

from billcollector import secrets, vault


class Settings:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get_setting(self, key):
        return self.values.get(key)

    def set_setting(self, key, value):
        self.values[key] = value


def test_vaultwarden_is_the_default_global_provider():
    db = Settings()
    assert secrets.provider_key(db) == "vaultwarden"
    assert secrets.provider(db).key == "vaultwarden"
    assert secrets.provider_choices() == {
        "vaultwarden": "Vaultwarden", "yily": "Yily"}


def test_unknown_provider_selection_fails_closed():
    db = Settings({"credential_provider": "unknown"})
    try:
        secrets.provider(db)
    except ValueError as exc:
        assert "Unsupported credential provider" in str(exc)
    else:
        raise AssertionError("unknown provider was accepted")


def test_vaultwarden_preserves_the_exact_task_identity(monkeypatch):
    db = Settings({"vault_api_url": "http://127.0.0.1:8087"})
    adapter = secrets.provider(db)
    calls = []

    def fetch(api_url, service, user):
        calls.append((api_url, service, user))
        return {"item_id": "opaque-item", "user": "portal-user",
                "password": "synthetic-password", "otp": None,
                "url": "https://portal.invalid/login"}

    monkeypatch.setattr(vault, "fetch_credentials", fetch)
    credentials = adapter.fetch_credentials("Service Exact", "User Exact")

    assert calls == [("http://127.0.0.1:8087", "Service Exact", "User Exact")]
    assert credentials.username == "portal-user"
    assert credentials.password == "synthetic-password"
    assert credentials.uri == "https://portal.invalid/login"
    assert credentials.provider_context == "opaque-item"


def test_provider_fresh_totp_uses_opaque_adapter_context(monkeypatch):
    db = Settings({"vault_api_url": "http://127.0.0.1:8087"})
    adapter = secrets.provider(db)
    credentials = secrets.Credentials("portal-user", "synthetic-password",
                                      provider_context="opaque-item")
    calls = []
    monkeypatch.setattr(
        vault, "get_totp",
        lambda url: calls.append(url) or
        json.dumps({"data": {"data": "synthetic-code"}}))

    assert adapter.fresh_totp("Service Exact", "User Exact", credentials) \
        == "synthetic-code"
    assert calls == [
        "http://127.0.0.1:8087/object/totp/opaque-item"]


def test_provider_scopes_and_restores_transport_environment(monkeypatch):
    db = Settings({"vault_api_url": "http://set-host:8087",
                   "vault_api_host": "set-host"})
    monkeypatch.setenv("BW_API_URL", "http://original:8087")
    monkeypatch.setenv("BW_API_HOST", "original")
    seen = []

    def status(api_url):
        seen.append((api_url, __import__("os").environ["BW_API_HOST"]))
        return True, "unlocked"

    monkeypatch.setattr(vault, "bitwarden_api_check_status", status)
    assert secrets.provider(db).check_status() == (True, "unlocked")
    assert seen == [("http://set-host:8087", "set-host")]
    assert __import__("os").environ["BW_API_URL"] == "http://original:8087"
    assert __import__("os").environ["BW_API_HOST"] == "original"
