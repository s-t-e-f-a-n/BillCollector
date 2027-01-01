"""Synthetic unit and loopback contract tests for the Yily adapter."""

import base64
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import pytest
import yily as yily_sdk

from billcollector import secrets, yily
from billcollector.ui import setup_check


TEST_TOKEN = "yily_" + "a" * 32
TEST_ENVIRONMENT = "ENV0123456789ab"


def test_variable_names_use_exact_task_identity_and_full_digest():
    expected = hashlib.sha256(b"Bank\0alice").hexdigest().upper()
    names = yily.variable_names("Bank", "alice")
    assert names == {
        field.lower(): f"BC1_{expected}_{field}"
        for field in ("USERNAME", "PASSWORD", "URI", "TOTP_SECRET",
                      "TOTP_ALGORITHM", "TOTP_DIGITS", "TOTP_PERIOD")
    }
    assert yily.variable_names("Bank", "Alice") != names
    assert yily.variable_names("bank", "alice") != names
    assert yily.variable_names("Bank", "")["username"] != names["username"]


@pytest.mark.parametrize("service,user", [("bad\0service", "alice"),
                                           ("Bank", "bad\0user")])
def test_task_identity_rejects_embedded_nul(service, user):
    with pytest.raises(ValueError, match="NUL"):
        yily.variable_names(service, user)


def test_totp_rfc_vectors_and_parameter_validation():
    sha1 = base64.b32encode(b"12345678901234567890").decode("ascii")
    sha256 = base64.b32encode(b"12345678901234567890123456789012").decode("ascii")
    sha512 = base64.b32encode(
        b"1234567890123456789012345678901234567890123456789012345678901234"
    ).decode("ascii")
    assert yily._totp_code(sha1, at=59) == "287082"
    assert yily._totp_code(sha1, "SHA1", "8", "30", at=59) == "94287082"
    assert yily._totp_code(sha256, "SHA256", "8", "30", at=59) == "46119246"
    assert yily._totp_code(sha512, "SHA512", "8", "30", at=59) == "90693936"
    assert yily._totp_code(sha1, "SHA1", "6", "60", at=59) == "755224"
    for args in ((sha1, "MD5", "6", "30"),
                 (sha1, "SHA1", "7", "30"),
                 (sha1, "SHA1", "6", "45"),
                 ("not-base32", "SHA1", "6", "30")):
        with pytest.raises(secrets.CredentialProviderError):
            yily._totp_code(*args, at=59)


class _MemoryDB:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get_setting(self, key):
        return self.values.get(key)

    def set_setting(self, key, value):
        self.values[key] = value


class _Client:
    def __init__(self, values):
        self.values = values
        self.calls = []

    def get(self, name):
        self.calls.append(name)
        if name not in self.values:
            raise yily_sdk.YilyError(
                yily_sdk.YilyErrorCode.VARIABLE_NOT_FOUND,
                "synthetic missing value")
        return self.values[name]


def _provider(monkeypatch, values):
    monkeypatch.setenv("YILY_API_URL", "https://yily.example.invalid")
    monkeypatch.setenv("YILY_ENVIRONMENT_ID", TEST_ENVIRONMENT)
    monkeypatch.setenv("YILY_READ_TOKEN", TEST_TOKEN)
    provider = secrets.provider(_MemoryDB(), "yily")
    client = _Client(values)
    monkeypatch.setattr(provider, "_task_client", lambda deadline=None: client)
    return provider, client


def test_yily_provider_is_registered_but_vaultwarden_remains_default():
    assert secrets.provider_key(None) == "vaultwarden"
    assert secrets.provider_choices() == {"vaultwarden": "Vaultwarden",
                                          "yily": "Yily"}
    assert secrets.provider(_MemoryDB()).key == "vaultwarden"


def test_invalid_readiness_is_visible_in_provider_status():
    row = {"vault": "invalid", "provider_label": "Yily",
           "invalid": ["username"], "recipe": "present", "login": "ok"}
    assert setup_check.setup_provider_cell(row) == (
        "invalid required values: username", "text-rose-400")
    assert setup_check.system_check_summary({
        "vault": "unlocked", "catalog": {"state": "ok"},
        "tasks": [row]}) == ("1 issue", "amber")


def test_readiness_distinguishes_missing_and_empty_required_fields(monkeypatch):
    names = yily.variable_names("Bank", "")
    provider, _ = _provider(monkeypatch, {names["username"]: "alice"})
    missing = provider.task_readiness("Bank", "")
    assert missing["state"] == "missing"
    assert missing["missing_names"] == [names["password"]]
    assert missing["invalid_names"] == []

    provider, _ = _provider(monkeypatch, {
        names["username"]: "", names["password"]: "synthetic-password"})
    invalid = provider.task_readiness("Bank", "")
    assert invalid["state"] == "invalid"
    assert invalid["invalid_names"] == [names["username"]]


def test_fetch_returns_only_required_credentials_and_optional_uri(monkeypatch):
    names = yily.variable_names("Bank", "alice")
    provider, client = _provider(monkeypatch, {
        names["username"]: "alice", names["password"]: "synthetic-password",
        names["uri"]: "https://bank.example"})
    credentials = provider.fetch_credentials("Bank", "alice")
    assert credentials.username == "alice"
    assert credentials.password == "synthetic-password"
    assert credentials.uri == "https://bank.example"
    assert credentials.uris == ("https://bank.example",)
    assert credentials.totp is None
    assert credentials.provider_context is None
    assert names["totp_secret"] not in client.calls


@pytest.mark.parametrize("uri_value", [None, ""])
def test_optional_empty_or_missing_uri_is_unset(monkeypatch, uri_value):
    names = yily.variable_names("Bank", "alice")
    values = {names["username"]: "alice",
              names["password"]: "synthetic-password"}
    if uri_value is not None:
        values[names["uri"]] = uri_value
    provider, _ = _provider(monkeypatch, values)
    credentials = provider.fetch_credentials("Bank", "alice")
    assert credentials.uri is None
    assert credentials.uris == ()


def test_fetch_rejects_empty_required_value_and_sanitizes_errors(monkeypatch):
    names = yily.variable_names("Bank", "alice")
    provider, _ = _provider(monkeypatch, {
        names["username"]: "", names["password"]: "synthetic-password"})
    with pytest.raises(secrets.CredentialProviderError, match="USERNAME"):
        provider.fetch_credentials("Bank", "alice")

    class BrokenClient:
        def get(self, _name):
            raise yily_sdk.APIError(500, "sensitive synthetic response value")

    monkeypatch.setattr(provider, "_task_client", lambda deadline=None: BrokenClient())
    with pytest.raises(secrets.CredentialProviderError) as error:
        provider.fetch_credentials("Bank", "alice")
    assert "sensitive synthetic response value" not in str(error.value)


def test_fresh_totp_reads_seed_each_time_and_never_returns_it(monkeypatch):
    names = yily.variable_names("Bank", "alice")
    seed = base64.b32encode(b"synthetic-seed-value").decode("ascii")
    provider, client = _provider(monkeypatch, {names["totp_secret"]: seed})
    with mock.patch.object(yily, "_totp_code", side_effect=("111111", "222222")) as code:
        assert provider.fresh_totp("Bank", "alice") == "111111"
        assert provider.fresh_totp("Bank", "alice") == "222222"
    assert code.call_count == 2
    assert client.calls.count(names["totp_secret"]) == 2
    assert seed not in repr(provider.fresh_totp.__dict__)


def test_effective_yily_configuration_keeps_pat_out_of_settings(monkeypatch):
    monkeypatch.setenv("YILY_API_URL", "https://env.example")
    monkeypatch.setenv("YILY_ENVIRONMENT_ID", TEST_ENVIRONMENT)
    monkeypatch.setenv("YILY_READ_TOKEN", TEST_TOKEN)
    db = _MemoryDB({"yily_api_url": "https://settings.example"})
    provider = secrets.provider(db, "yily")
    assert provider.effective_settings() == {
        "yily_api_url": "https://settings.example",
        "yily_environment_id": TEST_ENVIRONMENT}
    assert "YILY_READ_TOKEN" not in db.values
    assert all(field.key != "yily_read_token" for field in provider.settings_fields)


def test_sdk_public_client_uses_bounded_loopback_transport_without_proxy(monkeypatch):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = json.dumps({"data": {"id": TEST_ENVIRONMENT}}).encode()
            received.append((self.path, None,
                             self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            received.append((self.path, body, self.headers.get("Authorization")))
            name = body["variables"][0]["name"]
            payload = json.dumps({"data": {name: "alice"}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    try:
        client, _ = yily._client(
            f"http://127.0.0.1:{server.server_port}",
            TEST_ENVIRONMENT, TEST_TOKEN)
        name = yily.variable_names("service", "user")["username"]
        assert client.get(name) == "alice"
        assert received == [(
            "/api/v1/environments/" + TEST_ENVIRONMENT + "/variables/values",
            {"variables": [{"name": name}]},
            "Bearer " + TEST_TOKEN)]
        assert yily.YilyProvider._connection(
            f"http://127.0.0.1:{server.server_port}", TEST_ENVIRONMENT,
            TEST_TOKEN) == (True, "ready")
        assert received[-1] == (
            "/api/v1/environments/" + TEST_ENVIRONMENT,
            None, "Bearer " + TEST_TOKEN)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@pytest.mark.parametrize("first_status,expected_attempts,should_succeed", [
    (503, 2, True), (403, 1, False),
])
def test_transport_retries_only_server_errors_and_stops_on_client_errors(
        first_status, expected_attempts, should_succeed):
    calls = []
    name = yily.variable_names("service", "user")["username"]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(self.path)
            if first_status == 403 or len(calls) == 1:
                self.send_response(first_status)
                payload = b'{"message":"synthetic response detail"}'
            else:
                self.send_response(200)
                payload = json.dumps({"data": {name: "alice"}}).encode()
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        client, _ = yily._client(
            f"http://127.0.0.1:{server.server_port}",
            TEST_ENVIRONMENT, TEST_TOKEN)
        if should_succeed:
            assert client.get(name) == "alice"
        else:
            with pytest.raises(yily_sdk.APIError):
                client.get(name)
        assert len(calls) == expected_attempts
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_metadata_check_does_not_follow_redirects():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/redirect-target")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with pytest.raises(secrets.CredentialProviderError):
            yily.YilyProvider._connection(
                f"http://127.0.0.1:{server.server_port}",
                TEST_ENVIRONMENT, TEST_TOKEN)
        assert paths == ["/api/v1/environments/" + TEST_ENVIRONMENT]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_metadata_errors_are_sanitized_and_unsafe_urls_are_refused():
    with mock.patch.object(yily._RetryTransport, "send",
                           side_effect=OSError("secret-url-detail")):
        with pytest.raises(secrets.CredentialProviderError) as error:
            yily.YilyProvider._connection(
                "https://yily.example.invalid", TEST_ENVIRONMENT, TEST_TOKEN)
    assert "secret-url-detail" not in str(error.value)
    assert TEST_TOKEN not in str(error.value)

    with pytest.raises(secrets.CredentialProviderError):
        yily.YilyProvider._connection(
            "https://user:password@yily.example.invalid",
            TEST_ENVIRONMENT, TEST_TOKEN)
    with pytest.raises(yily_sdk.YilyError):
        yily._client("http://yily.example.invalid", TEST_ENVIRONMENT,
                     TEST_TOKEN)


@pytest.mark.parametrize(("status", "reason"), [
    (401, "rejected the read token"),
    (403, "no access to this environment"),
    (404, "environment not found"),
    (302, "HTTP 302"),
])
def test_connection_check_names_the_http_failure(status, reason):
    response = yily_sdk.TransportResponse(
        status_code=status, headers={}, body=b"private response detail")
    with mock.patch.object(yily._RetryTransport, "send",
                           return_value=response):
        with pytest.raises(secrets.CredentialProviderError) as error:
            yily.YilyProvider._connection(
                "https://yily.example.invalid", TEST_ENVIRONMENT, TEST_TOKEN)
    assert reason in str(error.value)
    assert "private response detail" not in str(error.value)
    assert TEST_TOKEN not in str(error.value)


def test_missing_token_is_named_in_the_check_and_the_hints(monkeypatch):
    provider = secrets.provider(_MemoryDB({}), "yily")
    values = {"yily_api_url": "https://yily.example.invalid",
              "yily_environment_id": TEST_ENVIRONMENT}
    monkeypatch.delenv("YILY_READ_TOKEN", raising=False)
    with mock.patch.object(yily._RetryTransport, "send") as send:
        with pytest.raises(secrets.CredentialProviderError,
                           match="YILY_READ_TOKEN is not set"):
            provider.check_connection(values)
    send.assert_not_called()
    assert "YILY_READ_TOKEN" in provider.settings_hints()["yily_environment_id"]

    monkeypatch.setenv("YILY_READ_TOKEN", TEST_TOKEN)
    assert "YILY_READ_TOKEN" not in "".join(provider.settings_hints().values())


def test_task_variable_names_are_copyable_values_in_provider_contract(monkeypatch):
    provider, _ = _provider(monkeypatch, {})
    names = provider.task_variable_names("Bank", "alice")
    assert set(names) == {field.lower() for field in yily._FIELDS}
    assert all(re.fullmatch(r"BC1_[0-9A-F]{64}_[A-Z0-9_]+", name)
               for name in names.values())
