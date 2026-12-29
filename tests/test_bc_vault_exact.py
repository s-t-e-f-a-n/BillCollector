"""Exact-name vault lookup avoids case-insensitive CLI ambiguity."""
import json
from unittest import mock

import pytest

from billcollector import vault


def response(data):
    return json.dumps({"success": True, "data": data})


def test_case_variants_resolve_exact_id_and_totp_by_id():
    chosen = {"id": "exact-id", "name": "CC Genevois"}
    detail = {**chosen, "login": {"username": "synthetic-user", "password": "synthetic-password",
                                "uris": [{"uri": "https://portal.invalid"}]}}
    with mock.patch.object(vault, "get_json", side_effect=[
            response({"data": [{"id": "other-id", "name": "CC genevois"}, chosen]}),
            response(detail)]) as get, mock.patch.object(vault, "get_totp", return_value=None) as totp:
        result = vault.fetch_credentials("http://127.0.0.1:8087", "CC", "Genevois")
    assert result["item_id"] == "exact-id"
    assert result["user"] == "synthetic-user"
    assert result["password"] == "synthetic-password"
    assert result["otp"] is None
    assert result["url"] == "https://portal.invalid"
    assert result["urls"] == ["https://portal.invalid"]
    assert get.call_args_list == [
        mock.call("http://127.0.0.1:8087/list/object/items?search=CC%20Genevois"),
        mock.call("http://127.0.0.1:8087/object/item/exact-id")]
    totp.assert_called_once_with("http://127.0.0.1:8087/object/totp/exact-id")


def test_all_login_uris_are_returned_for_origin_binding():
    chosen = {"id": "exact-id", "name": "CC Genevois"}
    detail = {**chosen, "login": {
        "username": "synthetic-user", "password": "synthetic-password",
        "uris": [{"uri": "https://portal.invalid"},
                 {"uri": "https://accounts.portal.invalid"}]}}
    with mock.patch.object(vault, "get_json", side_effect=[
            response({"data": [chosen]}), response(detail)]), \
            mock.patch.object(vault, "get_totp", return_value=None):
        result = vault.fetch_credentials("http://127.0.0.1:8087", "CC", "Genevois")
    assert result["url"] == "https://portal.invalid"
    assert result["urls"] == [
        "https://portal.invalid", "https://accounts.portal.invalid"]


@pytest.mark.parametrize("items", [[], [{"id": "one", "name": "CC genevois"}],
    [{"id": "a", "name": "CC Genevois"}, {"id": "b", "name": "CC Genevois"}],
    [{"id": "../SECRET_TOKEN", "name": "CC Genevois"}]])
def test_missing_ambiguous_or_invalid_id_fails_without_totp_or_secret_output(items):
    with mock.patch.object(vault, "get_json", return_value=response({"data": items})) as get, \
            mock.patch.object(vault, "get_totp") as totp:
        with pytest.raises(vault.VaultAPIError) as error:
            vault.fetch_credentials("http://127.0.0.1:8087", "CC", "Genevois")
    assert "SECRET_TOKEN" not in str(error.value)
    assert "Genevois" not in str(error.value)
    assert get.call_count == 1
    totp.assert_not_called()


def test_changed_item_identity_is_rejected():
    with mock.patch.object(vault, "get_json", side_effect=[
            response({"data": [{"id": "id", "name": "CC Genevois"}]}),
            response({"id": "id", "name": "other"})]), mock.patch.object(vault, "get_totp") as totp:
        with pytest.raises(vault.VaultAPIError):
            vault.fetch_credentials("http://127.0.0.1:8087", "CC", "Genevois")
    totp.assert_not_called()


def test_fresh_totp_uses_exact_id_after_initial_lookup():
    from types import SimpleNamespace
    from billcollector import runner
    bcs = SimpleNamespace(api_url="http://127.0.0.1:8087", vault_item_id="exact-id",
                          vault_item_name="CC Genevois", otp_fallback=None)
    with mock.patch.object(runner, "get_totp", return_value=response({"data":"synthetic-otp"})) as get:
        assert runner._fresh_otp(bcs) == "synthetic-otp"
    get.assert_called_once_with("http://127.0.0.1:8087/object/totp/exact-id")


def test_daemon_preflight_fetches_credentials_through_real_transport(monkeypatch):
    """Exercise status, exact lookup, item and optional TOTP over real HTTP."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from billcollector import runner

    received = []
    item_name = "CC Genevois & #/?"
    item = {"id": "exact-id", "name": item_name, "login": {
        "username": "synthetic-user", "password": "synthetic-password",
        "uris": [{"uri": "https://portal.invalid"}]}}
    search_path = "/list/object/items?search=CC%20Genevois%20%26%20%23%2F%3F"
    routes = {
        "/status": (200, {"template": {"status": "unlocked"}}),
        search_path: (200, {"data": [{"id": "other-id", "name": item_name.lower()}, item]}),
        "/object/item/exact-id": (200, item),
        "/object/totp/exact-id": (400, {}),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.path, self.headers.get("Host")))
            status, data = routes.get(self.path, (404, {}))
            body = response(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    api_url = f"http://127.0.0.1:{server.server_port}"
    # Only inject configuration; preflight, DNS, transport and HTTP stay real.
    monkeypatch.setattr(runner.config, "vault_settings", lambda db: (api_url, ""))
    monkeypatch.setenv("BW_API_URL", api_url)
    monkeypatch.setenv("BW_API_HOST", "")
    try:
        result = runner._vault_preflight({"service": "CC", "user": "Genevois & #/?"}, None)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert result == {"item_id": "exact-id", "user": "synthetic-user",
                      "password": "synthetic-password", "otp": None,
                      "url": "https://portal.invalid",
                      "urls": ["https://portal.invalid"]}
    assert received == [(path, f"127.0.0.1:{server.server_port}") for path in routes]


# ---- vault_item_check (O1: match-state preflight) ---------------------------

def test_item_check_ok_when_exactly_one_item_matches():
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json",
                              return_value=response({"data": [
                                  {"id": "id", "name": "CC Genevois"}]})):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "ok", "match_count": 1}


def test_item_check_missing_when_no_item_has_the_exact_name():
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json",
                              return_value=response({"data": [
                                  {"id": "id", "name": "cc genevois"}]})):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "missing", "match_count": 0}


def test_item_check_multiple_reports_the_match_count():
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json",
                              return_value=response({"data": [
                                  {"id": "a", "name": "CC Genevois"},
                                  {"id": "b", "name": "CC Genevois"}]})):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "multiple", "match_count": 2}


def test_item_check_reports_locked_and_unreachable_states():
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "locked")) as status, \
            mock.patch.object(vault, "get_json") as get:
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "locked", "match_count": None}
    status.assert_called_once_with("http://127.0.0.1:8087")
    get.assert_not_called()

    with mock.patch.object(vault, "bitwarden_api_check_status",
                           side_effect=vault.VaultAPIError("no route")):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "unreachable", "match_count": None}

    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(False, None)):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "unreachable", "match_count": None}


def test_item_check_uses_a_prechecked_status_without_rechecking():
    """The wizard's "Check all" checks the vault once for all tasks: a
    prior status result skips the per-call status request."""
    with mock.patch.object(vault, "bitwarden_api_check_status") as status, \
            mock.patch.object(vault, "get_json",
                              return_value=response({"data": [
                                  {"id": "id", "name": "CC Genevois"}]})):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois",
            status=(True, "unlocked"))
    assert result == {"state": "ok", "match_count": 1}
    status.assert_not_called()


def test_item_check_treats_a_protocol_failure_as_unreachable():
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json", return_value="not json"):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "unreachable", "match_count": None}


def test_item_check_never_returns_credential_values():
    """The check is a match-state probe: the login fields present in the
    search response must not reach the result."""
    item = {"id": "id", "name": "CC Genevois",
            "login": {"username": "synthetic-user",
                      "password": "synthetic-password",
                      "uris": [{"uri": "https://portal.invalid"}]}}
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json",
                              return_value=response({"data": [item]})):
        result = vault.vault_item_check(
            "http://127.0.0.1:8087", "CC", "Genevois")
    assert result == {"state": "ok", "match_count": 1}
    assert "synthetic" not in str(result)
    assert "portal.invalid" not in str(result)


def _llm_item(fields=None):
    return {
        "id": "llm-id",
        "name": "BillCollector LLM",
        "fields": [{"name": "api_key", "value": "synthetic-key"}]
        if fields is None else fields,
    }


def test_llm_key_resolves_one_exact_item_and_custom_field():
    item = _llm_item()
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")) as status, \
            mock.patch.object(vault, "get_json", side_effect=[
                response({"data": [item]}), response(item),
            ]) as get:
        result = vault.fetch_llm_api_key("http://127.0.0.1:8087")
    assert result == "synthetic-key"
    status.assert_called_once_with("http://127.0.0.1:8087")
    assert get.call_args_list == [
        mock.call("http://127.0.0.1:8087/list/object/items?search=BillCollector%20LLM"),
        mock.call("http://127.0.0.1:8087/object/item/llm-id"),
    ]


@pytest.mark.parametrize("items", [
    [],
    [{"id": "other", "name": "billcollector llm"}],
    [_llm_item(), _llm_item()],
])
def test_llm_key_rejects_missing_case_variant_and_duplicate_items(items):
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json",
                              return_value=response({"data": items})) as get:
        with pytest.raises(vault.VaultAPIError) as error:
            vault.fetch_llm_api_key("http://127.0.0.1:8087")
    assert "Expected one exact vault item match" in str(error.value)
    assert "synthetic-key" not in str(error.value)
    assert get.call_count == 1


@pytest.mark.parametrize("fields", [
    [],
    [{"name": "other", "value": "synthetic-key"}],
    [{"name": "api_key", "value": ""},
     {"name": "api_key", "value": "synthetic-key"}],
    [{"name": "api_key", "value": "  "}],
])
def test_llm_key_rejects_missing_duplicate_and_empty_custom_fields(fields):
    item = _llm_item(fields)
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json", side_effect=[
                response({"data": [item]}), response(item),
            ]):
        with pytest.raises(vault.VaultAPIError) as error:
            vault.fetch_llm_api_key("http://127.0.0.1:8087")
    assert "Expected one non-empty api_key field" in str(error.value)
    assert "synthetic-key" not in str(error.value)


def test_llm_key_rejects_locked_unreachable_and_changed_identity():
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "locked")), \
            mock.patch.object(vault, "get_json") as get:
        with pytest.raises(vault.VaultAPIError, match="locked"):
            vault.fetch_llm_api_key("http://127.0.0.1:8087")
        get.assert_not_called()
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           side_effect=vault.VaultAPIError("no route")), \
            mock.patch.object(vault, "get_json") as get:
        with pytest.raises(vault.VaultAPIError, match="no route"):
            vault.fetch_llm_api_key("http://127.0.0.1:8087")
        get.assert_not_called()
    item = _llm_item()
    changed = {**item, "name": "Other item"}
    with mock.patch.object(vault, "bitwarden_api_check_status",
                           return_value=(True, "unlocked")), \
            mock.patch.object(vault, "get_json", side_effect=[
                response({"data": [item]}), response(changed),
            ]):
        with pytest.raises(vault.VaultAPIError, match="Invalid vault item response"):
            vault.fetch_llm_api_key("http://127.0.0.1:8087")
