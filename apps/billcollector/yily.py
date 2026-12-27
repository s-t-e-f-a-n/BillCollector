"""Read-only Yily API client for BillCollector.

This module mirrors the small HTTP-client role of :mod:`vault` without
embedding or invoking Yily's CLI. Values are fetched by name on demand and
never cached or logged. The read PAT is supplied by the caller so this
module remains independent of BillCollector's configuration and UI.
"""

import base64
import hashlib
import hmac
import logging
import re
import time
from urllib.parse import quote, urlsplit, urlunsplit

import requests

from .vault import VaultAPIError

logger = logging.getLogger(__name__)

YILY_TIMEOUT = 5
YILY_MAX_ATTEMPTS = 3
YILY_RETRY_BACKOFF = 2
_VARIABLE_RE = re.compile(r"^[A-Z0-9_]{1,255}$")
_SERVICE_ID_RE = re.compile(r"^[a-z0-9_]+$")
_MAX_VARIABLE_PREFIX_LENGTH = 244  # leaves room for the longest field name


class YilyAPIError(VaultAPIError):
    """A bounded Yily API failure; never includes request or response data."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def variable_prefix(service):
    """Return a collision-safe, readable Yily prefix for one service.

    Yily uppercases names and replaces whitespace with underscores. To avoid
    silently merging distinct service IDs, accept only lowercase IDs whose
    normalization is one-to-one (ASCII letters, digits and underscores), and
    reserve ``FREE`` for BillCollector's existing ``freebox`` -> ``FREE_*``
    compatibility name.
    """
    if (not isinstance(service, str) or not service
            or service != service.strip()):
        raise ValueError("service must be a non-empty, trimmed string")
    service_id = service
    if not _SERVICE_ID_RE.fullmatch(service_id):
        raise ValueError(
            "Yily service IDs must contain only lowercase ASCII letters, "
            "digits, and underscores")
    canonical = service_id.upper()
    # The catalog identifies the Freebox recipe as ``freebox``; its Yily
    # variables use the familiar service name ``FREE_*``.
    if canonical == "FREEBOX":
        canonical = "FREE"
    elif canonical == "FREE":
        raise ValueError("free is reserved for the freebox service")
    if len(canonical) + 1 > _MAX_VARIABLE_PREFIX_LENGTH:
        raise ValueError("Yily service ID is too long for variable names")
    prefix = canonical
    return f"{prefix}_"


def variable_names(service):
    """Return the required and optional Yily variable names for a service."""
    prefix = variable_prefix(service)
    return {
        "username": prefix + "USERNAME",
        "password": prefix + "PASSWORD",
        "totp_secret": prefix + "TOTP_SECRET",
        "uri": prefix + "URI",
    }


def _base_url(value):
    raw = str(value or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query
            or parsed.fragment):
        raise YilyAPIError("invalid Yily server URL")
    if parsed.scheme == "http" and parsed.hostname not in (
            "localhost", "127.0.0.1", "::1"):
        raise YilyAPIError("Yily requires HTTPS outside loopback")
    # Keep an optional reverse-proxy path while removing duplicate slashes.
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def read_values(base_url, environment_id, token, names, deadline=None):
    """Read named values with Yily's read-only batch endpoint.

    The response data is returned only to the caller. Errors deliberately
    omit the URL, PAT, request payload and server response body.
    """
    if not token:
        raise YilyAPIError("Yily read token is not configured")
    if not isinstance(environment_id, str) or not environment_id.strip():
        raise YilyAPIError("Yily environment ID is not configured")
    if not names or any(not isinstance(n, str) or not _VARIABLE_RE.fullmatch(n)
                        for n in names):
        raise YilyAPIError("invalid Yily variable selection")
    if len(set(names)) != len(names) or len(names) > 1000:
        raise YilyAPIError("invalid Yily variable selection")
    base = _base_url(base_url)
    endpoint = (f"{base}/api/v1/environments/"
                f"{quote(environment_id.strip(), safe='')}/variables/values")
    payload = {"variables": [{"name": name} for name in names]}
    for attempt in range(1, YILY_MAX_ATTEMPTS + 1):
        if deadline is not None and time.monotonic() >= deadline:
            raise YilyAPIError("Yily request deadline passed")
        timeout = YILY_TIMEOUT
        if deadline is not None:
            timeout = min(timeout, max(0.1, deadline - time.monotonic()))
        try:
            response = requests.post(
                endpoint,
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.exceptions.RequestException as exc:
            logger.warning("Yily request failed (network error: %s)",
                           type(exc).__name__)
            response = None
        else:
            if 300 <= response.status_code < 400:
                raise YilyAPIError("Yily redirect refused",
                                   status=response.status_code)
            if response.status_code in (401, 403):
                raise YilyAPIError("Yily authorization failed",
                                   status=response.status_code)
            if response.status_code == 404:
                raise YilyAPIError("Yily environment was not found",
                                   status=response.status_code)
            if 400 <= response.status_code < 500:
                raise YilyAPIError("Yily request was rejected",
                                   status=response.status_code)
            if response.status_code < 500:
                try:
                    body = response.json()
                    data = body.get("data") if isinstance(body, dict) else None
                    if isinstance(body, dict) and data is None \
                            and response.status_code == 200:
                        # Yily omits `data` for an empty result map; its SDK
                        # contract treats absent variables as omitted too.
                        data = {}
                    if (response.status_code != 200
                            or not isinstance(body, dict)
                            or not isinstance(data, dict)
                            or not all(isinstance(k, str)
                                       and isinstance(v, str)
                                       for k, v in data.items())):
                        raise ValueError
                except (TypeError, ValueError):
                    raise YilyAPIError("invalid Yily response",
                                       status=response.status_code) from None
                return data
            logger.warning("Yily server error (%s)", response.status_code)
        if attempt < YILY_MAX_ATTEMPTS:
            delay = YILY_RETRY_BACKOFF * attempt
            if deadline is not None:
                delay = min(delay, max(0.0, deadline - time.monotonic()))
            if delay > 0:
                time.sleep(delay)
    raise YilyAPIError("Yily request failed after retries")


def check_connection(base_url, environment_id, token, deadline=None):
    """Verify URL, environment and read PAT without requesting secret values."""
    if not token:
        raise YilyAPIError("Yily read token is not configured")
    if not isinstance(environment_id, str) or not environment_id.strip():
        raise YilyAPIError("Yily environment ID is not configured")
    base = _base_url(base_url)
    endpoint = (f"{base}/api/v1/environments/"
                f"{quote(environment_id.strip(), safe='')}")
    for attempt in range(1, YILY_MAX_ATTEMPTS + 1):
        if deadline is not None and time.monotonic() >= deadline:
            raise YilyAPIError("Yily request deadline passed")
        timeout = YILY_TIMEOUT
        if deadline is not None:
            timeout = min(timeout, max(0.1, deadline - time.monotonic()))
        try:
            response = requests.get(
                endpoint,
                headers={"Authorization": f"Bearer {token}"},
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.exceptions.RequestException as exc:
            logger.warning("Yily connection check failed (network error: %s)",
                           type(exc).__name__)
            response = None
        else:
            if 300 <= response.status_code < 400:
                raise YilyAPIError("Yily redirect refused",
                                   status=response.status_code)
            if response.status_code in (401, 403):
                raise YilyAPIError("Yily authorization failed",
                                   status=response.status_code)
            if response.status_code == 404:
                raise YilyAPIError("Yily environment was not found",
                                   status=response.status_code)
            if 400 <= response.status_code < 500:
                raise YilyAPIError("Yily request was rejected",
                                   status=response.status_code)
            if response.status_code < 500:
                try:
                    body = response.json()
                    data = body.get("data") if isinstance(body, dict) else None
                    if response.status_code != 200 or not isinstance(data, dict):
                        raise ValueError
                except (TypeError, ValueError):
                    raise YilyAPIError("invalid Yily response",
                                       status=response.status_code) from None
                return True
            logger.warning("Yily server error (%s)", response.status_code)
        if attempt < YILY_MAX_ATTEMPTS:
            delay = YILY_RETRY_BACKOFF * attempt
            if deadline is not None:
                delay = min(delay, max(0.0, deadline - time.monotonic()))
            if delay > 0:
                time.sleep(delay)
    raise YilyAPIError("Yily connection check failed after retries")


def task_item_check(base_url, environment_id, token, service, deadline=None):
    """Return service readiness without exposing any Yily values."""
    names = variable_names(service)
    try:
        values = read_values(
            base_url, environment_id, token,
            [names["username"], names["password"]], deadline=deadline)
    except YilyAPIError:
        return {"state": "unreachable", "match_count": None,
                "missing": []}
    missing = [key for key in ("username", "password")
               if names[key] not in values]
    if missing:
        return {"state": "missing", "match_count": 0,
                "missing": missing,
                "missing_names": [names[key] for key in missing]}
    return {"state": "ok", "match_count": 1, "missing": [],
            "missing_names": []}


def _totp_code(seed, at=None):
    """Generate a 6-digit, 30-second RFC 6238 code from a Base32 seed."""
    if not isinstance(seed, str) or not seed.strip():
        return None
    normalized = re.sub(r"[\s-]", "", seed).upper()
    try:
        key = base64.b32decode(
            normalized + "=" * ((8 - len(normalized) % 8) % 8),
            casefold=True,
        )
    except (ValueError, TypeError):
        raise YilyAPIError("invalid TOTP seed in Yily") from None
    timestamp = time.time() if at is None else at
    counter = int(timestamp) // 30
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{binary % 1_000_000:06d}"


def fetch_credentials(base_url, environment_id, token, service):
    """Read one service's values and return the runner's credential shape."""
    names = variable_names(service)
    values = read_values(base_url, environment_id, token, list(names.values()))
    if names["username"] not in values or names["password"] not in values:
        raise YilyAPIError("required Yily credential variables are missing")
    seed = values.get(names["totp_secret"])
    return {
        "item_id": None,
        "user": values[names["username"]],
        "password": values[names["password"]],
        "otp": _totp_code(seed) if seed else None,
        "url": values.get(names["uri"]),
    }


def fetch_totp(base_url, environment_id, token, service):
    """Fetch and generate a fresh TOTP code without caching the seed."""
    name = variable_names(service)["totp_secret"]
    values = read_values(base_url, environment_id, token, [name])
    seed = values.get(name)
    if seed is None:
        return None
    return _totp_code(seed)
