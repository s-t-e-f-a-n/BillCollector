"""Read-only Yily credential-provider adapter.

Yily naming, transport details, and TOTP handling stay behind the
``CredentialProvider`` boundary. Credential identity is the exact stored
``(service, user)`` pair; no values are cached by this adapter.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import ssl
import time
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import quote, urlsplit

import yily as yily_sdk

from . import config
from .secrets import (CredentialProviderError, Credentials, SettingField)

YILY_TIMEOUT = 5.0
YILY_MAX_ATTEMPTS = 3
YILY_MAX_RESPONSE_BYTES = 1024 * 1024
YILY_RETRY_BACKOFF = 0.1
_FIELDS = ("USERNAME", "PASSWORD", "URI", "TOTP_SECRET",
           "TOTP_ALGORITHM", "TOTP_DIGITS", "TOTP_PERIOD")
_READ_PAT_MISSING = ("YILY_READ_TOKEN is not set on the server: add it to "
                  "apps/.env and restart BillCollector")
_VARIABLE_RE = re.compile(r"BC1_[0-9A-F]{64}_[A-Z0-9_]+\Z", re.ASCII)
_ALGORITHMS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256,
               "SHA512": hashlib.sha512}


def variable_names(service: str, user: str) -> dict[str, str]:
    """Return the complete deterministic Yily names for one task identity."""
    if not isinstance(service, str) or not isinstance(user, str):
        raise ValueError("service and user must be strings")
    if "\0" in service or "\0" in user:
        raise ValueError("service and user must not contain NUL")
    digest = hashlib.sha256(
        service.encode("utf-8") + b"\0" + user.encode("utf-8")
    ).hexdigest().upper()
    return {field.lower(): f"BC1_{digest}_{field}" for field in _FIELDS}


def _literal_loopback(hostname: str) -> bool:
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return address.is_loopback and not (
        isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped)


class _RetryTransport:
    """Small public-SDK transport with bounded reads and read-only retries.

    The SDK calls this only for its public variable-read operations. It uses
    ``http.client`` directly so process proxy settings cannot redirect the
    PAT, and follows no redirects. TLS uses Python's verified default context.
    """

    @staticmethod
    def _remaining(request: yily_sdk.TransportRequest) -> float:
        if request.cancel is not None and request.cancel.is_set():
            raise yily_sdk.YilyError(
                yily_sdk.YilyErrorCode.REQUEST_FAILED,
                "yily: request cancelled")
        remaining = request.deadline - time.monotonic()
        if remaining <= 0:
            raise yily_sdk.YilyError(
                yily_sdk.YilyErrorCode.REQUEST_FAILED,
                "yily: request timed out")
        return remaining

    def send(self, request: yily_sdk.TransportRequest
             ) -> yily_sdk.TransportResponse:
        for attempt in range(YILY_MAX_ATTEMPTS):
            try:
                response = self._send_once(request)
            except (TimeoutError, OSError, http.client.HTTPException):
                if attempt + 1 == YILY_MAX_ATTEMPTS:
                    raise
                self._backoff(request, attempt)
                continue
            if response.status_code < 500 or attempt + 1 == YILY_MAX_ATTEMPTS:
                return response
            self._backoff(request, attempt)
        raise yily_sdk.YilyError(
            yily_sdk.YilyErrorCode.REQUEST_FAILED,
            "yily: request failed after retries")

    @staticmethod
    def _backoff(request: yily_sdk.TransportRequest, attempt: int) -> None:
        remaining = _RetryTransport._remaining(request)
        delay = min(YILY_RETRY_BACKOFF * (attempt + 1), remaining)
        if delay > 0:
            time.sleep(delay)
        _RetryTransport._remaining(request)

    def _send_once(self, request: yily_sdk.TransportRequest
                   ) -> yily_sdk.TransportResponse:
        remaining = self._remaining(request)
        parsed = urlsplit(request.url)
        hostname = parsed.hostname
        if not hostname:
            raise OSError("invalid request target")
        port = parsed.port
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        if parsed.scheme == "https":
            connection: http.client.HTTPConnection = http.client.HTTPSConnection(
                hostname, port=port, timeout=remaining,
                context=ssl.create_default_context())
        elif parsed.scheme == "http" and request.allow_insecure_http \
                and _literal_loopback(hostname):
            connection = http.client.HTTPConnection(
                hostname, port=port, timeout=remaining)
        else:
            raise OSError("insecure or invalid request target")

        headers = dict(request.headers)
        if not any(key.lower() == "accept-encoding" for key in headers):
            headers["Accept-Encoding"] = "identity"
        limit = min(request.max_response_bytes, YILY_MAX_RESPONSE_BYTES)
        try:
            connection.connect()
            self._remaining(request)
            if connection.sock is not None:
                connection.sock.settimeout(self._remaining(request))
            connection.request(request.method, target,
                               body=request.body, headers=headers)
            if connection.sock is not None:
                connection.sock.settimeout(self._remaining(request))
            response = connection.getresponse()
            grouped: dict[str, list[str]] = {}
            for key, value in response.headers.items():
                grouped.setdefault(key.lower(), []).append(value)
            normalized = {key: tuple(values) for key, values in grouped.items()}
            for raw_length in normalized.get("content-length", ()):
                if raw_length.strip().isascii() \
                        and raw_length.strip().isdigit() \
                        and int(raw_length.strip()) > limit:
                    raise yily_sdk.YilyError(
                        yily_sdk.YilyErrorCode.REQUEST_FAILED,
                        "yily: response body exceeds adapter limit")
            chunks: list[bytes] = []
            total = 0
            while True:
                self._remaining(request)
                if connection.sock is not None:
                    connection.sock.settimeout(self._remaining(request))
                chunk = response.read(min(65536, limit - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise yily_sdk.YilyError(
                        yily_sdk.YilyErrorCode.REQUEST_FAILED,
                        "yily: response body exceeds adapter limit")
                chunks.append(chunk)
            return yily_sdk.TransportResponse(
                status_code=response.status,
                headers=normalized,
                body=b"".join(chunks))
        finally:
            connection.close()


def _client(base_url: str, environment_id: str, token: str,
            timeout: float = YILY_TIMEOUT):
    parsed = urlsplit(str(base_url or "").strip())
    insecure_loopback = (parsed.scheme.lower() == "http"
                         and parsed.hostname is not None
                         and _literal_loopback(parsed.hostname))
    sdk_config = yily_sdk.Config(
        base_url=base_url,
        environment_id=environment_id,
        token=token,
        timeout=timeout,
        allow_insecure_http=insecure_loopback,
        transport=_RetryTransport())
    return yily_sdk.Client(sdk_config), sdk_config


def _read_optional(client, name: str) -> str | None:
    try:
        value = client.get(name)
    except yily_sdk.YilyError as exc:
        if exc.code == yily_sdk.YilyErrorCode.VARIABLE_NOT_FOUND:
            return None
        raise
    return value or None


def _totp_code(seed: str, algorithm: str = "SHA1", digits: str = "6",
               period: str = "30", at: float | None = None) -> str:
    """Generate an RFC 6238 code after validating its sanitized parameters."""
    normalized_algorithm = str(algorithm or "SHA1").upper()
    if normalized_algorithm not in _ALGORITHMS:
        raise CredentialProviderError("invalid Yily TOTP algorithm")
    normalized_digits = str(digits or "6")
    if normalized_digits not in ("6", "8"):
        raise CredentialProviderError("invalid Yily TOTP digit count")
    normalized_period = str(period or "30")
    if normalized_period not in ("30", "60"):
        raise CredentialProviderError("invalid Yily TOTP period")
    if not isinstance(seed, str) or not seed.strip():
        raise CredentialProviderError("invalid Yily TOTP seed")
    normalized_seed = re.sub(r"[\s-]", "", seed).upper()
    try:
        key = base64.b32decode(
            normalized_seed + "=" * ((8 - len(normalized_seed) % 8) % 8),
            casefold=True)
    except (ValueError, TypeError):
        raise CredentialProviderError("invalid Yily TOTP seed") from None
    counter = int(time.time() if at is None else at) // int(normalized_period)
    digest = hmac.new(key, counter.to_bytes(8, "big"),
                      _ALGORITHMS[normalized_algorithm]).digest()
    offset = digest[-1] & 0x0F
    binary = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{binary % (10 ** int(normalized_digits)):0{normalized_digits}d}"


@dataclass
class YilyProvider:
    """Yily adapter, daemon-only and read-only."""

    db: object

    key = "yily"
    label = "Yily"
    sync_label = None
    required_settings = ("yily_api_url", "yily_environment_id")
    check_prompt = "Enter a Yily server URL and environment ID to check"
    settings_fields = (
        SettingField("yily_api_url", "Yily server URL", "optional_text",
                     "Empty: use YILY_API_URL from apps/.env or the process."),
        SettingField("yily_environment_id", "Yily environment ID",
                     "optional_text",
                     "Empty: use YILY_ENVIRONMENT_ID from apps/.env or the process."),
    )

    def settings_values(self) -> dict[str, str]:
        return {field.key: str(self.db.get_setting(field.key) or "").strip()
                for field in self.settings_fields}

    def effective_settings(self) -> dict[str, str]:
        url, environment_id = config.yily_settings(self.db)
        return {"yily_api_url": url,
                "yily_environment_id": environment_id}

    def settings_hints(self) -> dict[str, str]:
        stored = self.settings_values()
        effective = self.effective_settings()
        hints = {field.key: field.hint for field in self.settings_fields}
        for key, env_name in (("yily_api_url", "YILY_API_URL"),
                              ("yily_environment_id", "YILY_ENVIRONMENT_ID")):
            if not stored[key] and effective[key]:
                hints[key] = f"Empty: using the {env_name} environment value."
            elif not stored[key]:
                hints[key] = f"Empty: no {env_name} environment value set."
        if not config.yily_token():
            # The PAT is host-only, so no input field can hint at it.
            hints["yily_environment_id"] += f" {_READ_PAT_MISSING}."
        return hints

    def save_settings(self, values: Mapping[str, str]) -> None:
        for field in self.settings_fields:
            self.db.set_setting(field.key,
                                str(values.get(field.key) or "").strip())

    def configured(self) -> bool:
        url, environment_id = config.yily_settings(self.db)
        return bool(url and environment_id and config.yily_token())

    @staticmethod
    def _connection(base_url: str, environment_id: str, token: str,
                    deadline: float | None = None):
        if not token:
            raise CredentialProviderError(_READ_PAT_MISSING)
        try:
            _client_obj, sdk_config = _client(base_url, environment_id, token)
            parsed = urlsplit(sdk_config.base_url)
            endpoint = (sdk_config.base_url.rstrip("/")
                        + "/api/v1/environments/"
                        + quote(environment_id, safe=""))
            request_deadline = (deadline if deadline is not None
                                else time.monotonic() + YILY_TIMEOUT)
            request = yily_sdk.TransportRequest(
                method="GET", url=endpoint, deadline=request_deadline,
                headers={"Authorization": f"Bearer {token}",
                         "Accept": "application/json"},
                max_response_bytes=YILY_MAX_RESPONSE_BYTES,
                allow_insecure_http=(parsed.scheme.lower() == "http"
                                     and parsed.hostname is not None
                                     and _literal_loopback(parsed.hostname)))
            response = _RetryTransport().send(request)
            if response.status_code != 200:
                reason = {
                    401: "Yily rejected the read token",
                    403: "the read token has no access to this environment",
                    404: "Yily environment not found",
                }.get(response.status_code,
                      f"Yily answered HTTP {response.status_code}")
                raise CredentialProviderError(reason)
            body = json.loads(response.body.decode("utf-8"))
            if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
                raise CredentialProviderError("invalid Yily connection response")
            return True, "ready"
        except CredentialProviderError:
            raise
        except (yily_sdk.YilyError, OSError, http.client.HTTPException,
                TimeoutError, ValueError, TypeError, UnicodeError):
            raise CredentialProviderError("Yily connection check failed") from None

    def check_status(self, deadline: float | None = None):
        url, environment_id = config.yily_settings(self.db)
        if not url or not environment_id or not config.yily_token():
            return False, None
        return self._connection(url, environment_id, config.yily_token(), deadline)

    def check_connection(self, values: Mapping[str, str],
                         deadline: float | None = None):
        url = str(values.get("yily_api_url") or "").strip()
        environment_id = str(values.get("yily_environment_id") or "").strip()
        if not url or not environment_id:
            return False, None
        return self._connection(url, environment_id, config.yily_token(),
                                deadline)

    def task_variable_names(self, service: str,
                            user: str) -> Mapping[str, str]:
        try:
            return variable_names(service, user)
        except (TypeError, ValueError, UnicodeError):
            raise CredentialProviderError(
                "task identity cannot be represented as Yily variable names") from None

    def _task_client(self, deadline: float | None = None):
        url, environment_id = config.yily_settings(self.db)
        token = config.yily_token()
        if not url or not environment_id or not token:
            raise CredentialProviderError("Yily provider is not configured")
        try:
            timeout = YILY_TIMEOUT
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CredentialProviderError("Yily request deadline passed")
                timeout = min(timeout, remaining)
            client, _sdk_config = _client(url, environment_id, token, timeout)
            return client
        except (yily_sdk.YilyError, TypeError, ValueError):
            raise CredentialProviderError("Yily provider configuration is invalid") from None

    @staticmethod
    def _required(client, name: str, field: str) -> str:
        try:
            value = client.get(name)
        except yily_sdk.YilyError as exc:
            if exc.code == yily_sdk.YilyErrorCode.VARIABLE_NOT_FOUND:
                raise CredentialProviderError(
                    f"required Yily variable {field} is missing") from None
            raise CredentialProviderError("Yily credential read failed") from None
        if value == "":
            raise CredentialProviderError(
                f"required Yily variable {field} is empty")
        return value

    def task_readiness(self, service: str, user: str, status=None,
                       deadline: float | None = None) -> dict:
        names = self.task_variable_names(service, user)
        try:
            client = self._task_client(deadline)
            missing = []
            invalid = []
            for field in ("username", "password"):
                try:
                    value = client.get(names[field])
                except yily_sdk.YilyError as exc:
                    if exc.code == yily_sdk.YilyErrorCode.VARIABLE_NOT_FOUND:
                        missing.append(field)
                        continue
                    raise
                if value == "":
                    invalid.append(field)
            state = "invalid" if invalid else "missing" if missing else "ok"
            return {"state": state, "match_count": 1 if state == "ok" else 0,
                    "missing": missing, "invalid": invalid,
                    "missing_names": [names[field] for field in missing],
                    "invalid_names": [names[field] for field in invalid]}
        except CredentialProviderError:
            raise
        except yily_sdk.YilyError:
            raise CredentialProviderError("Yily readiness check failed") from None

    def fetch_credentials(self, service: str, user: str) -> Credentials:
        names = self.task_variable_names(service, user)
        client = self._task_client()
        username = self._required(client, names["username"], "USERNAME")
        password = self._required(client, names["password"], "PASSWORD")
        try:
            uri = _read_optional(client, names["uri"])
        except yily_sdk.YilyError:
            raise CredentialProviderError("Yily credential read failed") from None
        return Credentials(
            username=username,
            password=password,
            uri=uri, uris=(uri,) if uri else ())

    def fresh_totp(self, service: str, user: str,
                   credentials: Credentials | None = None) -> str | None:
        names = self.task_variable_names(service, user)
        client = self._task_client()
        try:
            seed = _read_optional(client, names["totp_secret"])
            if seed is None:
                return None
            algorithm = _read_optional(client, names["totp_algorithm"]) or "SHA1"
            digits = _read_optional(client, names["totp_digits"]) or "6"
            period = _read_optional(client, names["totp_period"]) or "30"
            return _totp_code(seed, algorithm, digits, period)
        except CredentialProviderError:
            raise
        except yily_sdk.YilyError:
            raise CredentialProviderError("Yily TOTP read failed") from None

    def sync(self, deadline: float | None = None) -> dict:
        return {"state": "error", "error": "Yily does not need a vault sync"}
