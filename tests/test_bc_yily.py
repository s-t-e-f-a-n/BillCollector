"""Read-only Yily provider contracts and deterministic task mapping."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import pytest

from billcollector import yily


def test_variable_names_are_readable_and_service_scoped():
    first = yily.variable_names("Bank")
    assert first == yily.variable_names("Bank")
    assert first["username"] == "BANK_USERNAME"
    assert first["username"].endswith("_USERNAME")
    assert first["password"].endswith("_PASSWORD")
    assert first["totp_secret"].endswith("_TOTP_SECRET")
    assert first["uri"].endswith("_URI")
    assert first["username"] == yily.variable_names("bank")["username"]
    assert first["username"] != yily.variable_names("Other Bank")["username"]
    assert yily.variable_names("freebox") == {
        "username": "FREEBOX_USERNAME",
        "password": "FREEBOX_PASSWORD",
        "totp_secret": "FREEBOX_TOTP_SECRET",
        "uri": "FREEBOX_URI",
    }
    assert yily.variable_names("free")["username"] == "FREE_USERNAME"
    assert (yily.variable_names("free")["username"]
            != yily.variable_names("freebox")["username"])


def test_totp_matches_rfc6238_sha1_vector():
    # RFC 6238 test seed encoded as Base32, timestamp 59, six digits.
    seed = base64.b32encode(b"12345678901234567890").decode("ascii")
    assert yily._totp_code(seed, at=59) == "287082"


def test_reads_use_batch_endpoint_bearer_auth_and_no_redirects():
    response = mock.Mock(status_code=200)
    response.json.return_value = {"data": {"BC_TEST_USERNAME": "alice"}}
    with mock.patch.object(yily.requests, "post", return_value=response) as post:
        values = yily.read_values(
            "https://secrets.example", "env-1", "synthetic-token",
            ["BC_TEST_USERNAME"])
    assert values == {"BC_TEST_USERNAME": "alice"}
    args, kwargs = post.call_args
    assert args[0] == (
        "https://secrets.example/api/v1/environments/env-1/variables/values")
    assert kwargs["headers"] == {
        "Authorization": "Bearer synthetic-token"}
    assert kwargs["json"] == {
        "variables": [{"name": "BC_TEST_USERNAME"}]}
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] > 0


def test_real_local_http_round_trips_connection_and_batch_contracts():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.path, self.headers.get("Authorization"),
                             None))
            payload = json.dumps({
                "status": 200,
                "message": "Environment retrieved successfully",
                "data": {"id": "env-test"},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            received.append((self.path, self.headers.get("Authorization"),
                             body))
            payload = json.dumps({
                "status": 200,
                "message": "Variable values retrieved successfully",
                "data": {"BC_TEST_USERNAME": "alice"},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        assert yily.check_connection(url, "env-test", "synthetic-token")
        values = yily.read_values(
            url, "env-test", "synthetic-token", ["BC_TEST_USERNAME"])
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)

    assert values == {"BC_TEST_USERNAME": "alice"}
    assert received == [(
        "/api/v1/environments/env-test",
        "Bearer synthetic-token",
        None,
    ), (
        "/api/v1/environments/env-test/variables/values",
        "Bearer synthetic-token",
        {"variables": [{"name": "BC_TEST_USERNAME"}]},
    )]


def test_http_errors_do_not_echo_token_or_response_body():
    response = mock.Mock(status_code=403, text="sensitive server detail")
    with mock.patch.object(yily.requests, "post", return_value=response):
        with pytest.raises(yily.YilyAPIError) as error:
            yily.read_values("https://secrets.example", "env-1",
                             "synthetic-token", ["BC_TEST_PASSWORD"])
    assert "synthetic-token" not in str(error.value)
    assert "sensitive server detail" not in str(error.value)


@pytest.mark.parametrize("body", [
    {"status": 200,
     "message": "Variable values retrieved successfully",
     "data": None},
    {"status": 200,
     "message": "Variable values retrieved successfully"},
])
def test_yily_empty_result_is_treated_as_missing_variables(body):
    response = mock.Mock(status_code=200)
    response.json.return_value = body
    with mock.patch.object(yily.requests, "post", return_value=response):
        result = yily.read_values(
            "https://secrets.example", "env-1", "synthetic-token",
            ["BC_TEST_USERNAME"])
    assert result == {}


def test_non_loopback_http_is_rejected_before_network():
    with mock.patch.object(yily.requests, "post") as post:
        with pytest.raises(yily.YilyAPIError, match="HTTPS"):
            yily.read_values("http://secrets.example", "env-1", "token",
                             ["BC_TEST_USERNAME"])
    post.assert_not_called()


def test_task_check_reports_only_required_names():
    names = yily.variable_names("Bank")
    with mock.patch.object(yily, "read_values", return_value={
            names["username"]: "alice"}) as read:
        result = yily.task_item_check(
            "https://secrets.example", "env-1", "token", "Bank")
    assert result["state"] == "missing"
    assert result["missing_names"] == [names["password"]]
    read.assert_called_once_with(
        "https://secrets.example", "env-1", "token",
        [names["username"], names["password"]], deadline=None)


def test_fetch_credentials_returns_compatible_shape_and_generated_totp():
    names = yily.variable_names("Bank")
    with mock.patch.object(yily, "read_values", return_value={
            names["username"]: "alice",
            names["password"]: "synthetic-password",
            names["totp_secret"]: base64.b32encode(
                b"12345678901234567890").decode("ascii"),
            names["uri"]: "https://bank.example"}), \
            mock.patch.object(yily, "_totp_code", return_value="123456"):
        result = yily.fetch_credentials(
            "https://secrets.example", "env-1", "token", "Bank")
    assert result == {
        "item_id": None,
        "user": "alice",
        "password": "synthetic-password",
        "otp": "123456",
        "url": "https://bank.example",
    }
