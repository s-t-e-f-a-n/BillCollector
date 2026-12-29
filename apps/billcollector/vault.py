# -*- coding: utf-8 -*-
"""Shared Vaultwarden (bw serve) API client for BillCollector.

Used by the daemon runner (per-task credential resolution) and by the legacy
batch entry point (``apps/BillCollector.py``), which used to carry its own
copy of this client. Every request carries an explicit timeout and is
retried up to ``VAULT_MAX_ATTEMPTS`` times on transient failures
(connection errors, timeouts, 5xx responses). A 4xx response is final: it is
reported as a ``VaultAPIError`` carrying the status code, so callers can
distinguish expected statuses (e.g. "no TOTP") from real failures.

This module never calls ``sys.exit``: it raises ``VaultAPIError`` and lets
the caller decide (the batch entry point translates that into its documented
exit codes, the daemon runner records the run as failed).
"""

import json
import logging
import re
import time
from urllib.parse import quote

import requests
from flatten_json import flatten

from vault_transport import VaultTransportError, vault_http_request

logger = logging.getLogger(__name__)

VAULT_TIMEOUT = 10        # seconds per request
VAULT_MAX_ATTEMPTS = 3    # total attempts per request
VAULT_RETRY_BACKOFF = 2   # seconds; delay before retry N is backoff * N


class VaultAPIError(Exception):
    """Fatal Vaultwarden API error: a final 4xx response or exhausted retries."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _host_kwargs(host):
    return {} if host is None else {"host": host}


def vault_request(method, url, payload=None, deadline=None, *, host=None):
    """One vault HTTP request with the shared retry policy.

    Transient failures (transport errors, timeouts, 5xx) are retried; a 4xx
    response raises immediately with its status code attached.

    ``deadline`` (monotonic seconds, optional) bounds the retry sequence for
    the setup check: an attempt is skipped once the deadline has passed, and
    the backoff sleep is capped at the remaining budget. The default
    ``None`` keeps the unbounded policy (the runner path is untouched).
    """
    for attempt in range(1, VAULT_MAX_ATTEMPTS + 1):
        if deadline is not None and time.monotonic() >= deadline:
            raise VaultAPIError("request aborted: deadline passed")
        try:
            if host is None:
                response = vault_http_request(method, url, payload, VAULT_TIMEOUT)
            else:
                response = vault_http_request(method, url, payload, VAULT_TIMEOUT,
                                              host_override=host)
        except VaultTransportError as e:
            raise VaultAPIError(str(e)) from None
        except requests.exceptions.RequestException as e:
            # Exceptions can include the request URL, credentials or a response
            # body. Keep only bounded diagnostics (the class name) from this
            # credential service.
            logger.warning(
                f"Attempt {attempt}/{VAULT_MAX_ATTEMPTS} failed: network error ({type(e).__name__})")
            response = None
        else:
            if 400 <= response.status_code < 500:
                # Log the status only: the 4xx body can carry account identity.
                logger.warning(f"Client error: {response.status_code}")
                raise VaultAPIError(
                    f"Client error: {response.status_code}",
                    status=response.status_code)
            if response.status_code < 400:
                return response
            logger.warning(
                f"Attempt {attempt}/{VAULT_MAX_ATTEMPTS} failed: "
                f"server error {response.status_code}")
        if attempt < VAULT_MAX_ATTEMPTS:
            delay = VAULT_RETRY_BACKOFF * attempt
            if deadline is not None:
                delay = min(delay, max(0.0, deadline - time.monotonic()))
            if delay > 0:
                time.sleep(delay)
    raise VaultAPIError(f"Request failed after {VAULT_MAX_ATTEMPTS} attempts")


def get_json(url, deadline=None, *, host=None):
    """GET ``url`` and return the raw response body. Raises VaultAPIError.

    ``deadline`` (monotonic seconds, optional) is passed to
    :func:`vault_request` - the setup-check bound."""
    if deadline is None:
        return vault_request("GET", url, **_host_kwargs(host)).text
    return vault_request("GET", url, deadline=deadline, **_host_kwargs(host)).text


# Get a vault item's TOTP. A 400 from the TOTP endpoint means the item has no
# TOTP entry: an expected status, not a failure (the item is known to exist,
# it was fetched directly above). Any other 4xx is a real failure.
def get_totp(url, *, host=None):
    try:
        return vault_request("GET", url, **_host_kwargs(host)).text
    except VaultAPIError as e:
        if e.status == 400:
            logger.warning(f"No TOTP for this vault item, continuing without OTP: {e}")
            return None
        raise


# Check Bitwarden API status
def bitwarden_api_check_status(url, deadline=None, *, host=None):
    """Return (ok, status) for the vault: ok=False on a failed check,
    status in {"unlocked", "locked"} when the check itself succeeded.

    ``deadline`` (monotonic seconds, optional) bounds the status request -
    the setup-check use."""
    if deadline is None:
        content = get_json(f"{url}/status", **_host_kwargs(host))
    else:
        content = get_json(f"{url}/status", deadline=deadline, **_host_kwargs(host))
    logger.debug("Vault status request completed")
    if not is_json_property_value(content, "success", True):
        return False, None
    if not is_json_property_value(content, "data_template_status", "unlocked"):
        return True, "locked"
    return True, "unlocked"


def is_json_property_value(content, prop, val):
    if not is_json_valid(content):
        return False
    if not is_string_valid(prop):
        return False
    data = flatten(json.loads(content))
    result = data.get(prop)
    if (result) == val:
        return True
    return False


def is_json_valid(content):
    try:
        json.loads(content)
        return True
    except ValueError as e:
        logger.error(f"Error: Invalid JSON {e}")
        return False


def is_string_valid(string):
    try:
        if not isinstance(string, str) or not string or string.isspace():
            raise ValueError("Invalid string")
        return True
    except ValueError as e:
        logger.error(f"Error: {e}")
        return False


def sync_vault(api_url, deadline=None, *, host=None):
    """Force a resync of the local ``bw serve`` cache.

    ``POST {api_url}/sync?force=true`` (the README-documented form)
    refreshes the ``bw serve`` in-memory sync state, so vault items
    created or changed in the Vaultwarden web vault become visible to
    the API without a container restart. Returns
    ``{"state": "ok", "title"}`` on success (``title`` is the server's
    informational line, e.g. ``"Syncing complete."``) or
    ``{"state": "error", "error"}`` with bounded diagnostics only - a
    status code or a bounded exception message, never a response body
    (the module's redaction policy). The function never raises.

    ``deadline`` (monotonic seconds, optional) is passed to
    :func:`vault_request` - the same semantics as the setup-check use."""
    url = f"{api_url}/sync?force=true"
    try:
        if deadline is None:
            response = vault_request("POST", url, None, **_host_kwargs(host))
        else:
            response = vault_request("POST", url, None, deadline=deadline,
                                     **_host_kwargs(host))
    except (VaultAPIError, VaultTransportError) as e:
        status = getattr(e, "status", None)
        if status is not None:
            return {"state": "error",
                    "error": f"sync failed (status {status})"}
        return {"state": "error",
                "error": str(e) or type(e).__name__}
    try:
        body = response.json()
    except (TypeError, ValueError):
        return {"state": "error", "error": "sync failed (invalid response)"}
    if isinstance(body, dict) and body.get("success") is True:
        data = body.get("data")
        title = data.get("title") if isinstance(data, dict) else None
        return {"state": "ok",
                "title": title if isinstance(title, str) else ""}
    return {"state": "error", "error": "sync failed (unexpected response)"}


def post_json(url, payload):
    """POST ``payload``; returns the JSON body as a string, or False on error."""
    try:
        response = vault_request("POST", url, payload)
    except VaultAPIError as e:
        logger.error(str(e))
        return False
    if response.status_code in (200, 201):
        logger.info("Successfully posted!")
        return json.dumps(response.json())
    logger.error(f"Error: {response.status_code}")
    return False


def get_json_property_value(content, prop):
    data = flatten(json.loads(content))
    return data.get(prop)


def _search_exact_items(api_url, item_name, deadline=None, *, host=None):
    """The vault items whose name equals ``item_name`` exactly.

    Shared by :func:`fetch_credentials` (which requires exactly one match)
    and :func:`vault_item_check` (which reports the match state). The list
    endpoint is name-based; the exact-name filter is what makes the lookup
    unambiguous. Raises VaultAPIError when the response is not a valid
    item list.

    ``deadline`` (monotonic seconds, optional) bounds the search - the
    setup-check use.
    """
    search_url = \
        f"{api_url}/list/object/items?search={quote(item_name, safe='')}"
    try:
        if deadline is None:
            payload = json.loads(get_json(search_url, **_host_kwargs(host)))
        else:
            payload = json.loads(get_json(search_url, deadline=deadline,
                                          **_host_kwargs(host)))
        items = payload["data"]["data"]
        if payload.get("success") is not True or not isinstance(items, list):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise VaultAPIError("Invalid vault item response") from None
    return [item for item in items
            if isinstance(item, dict) and item.get("name") == item_name]


def vault_item_check(api_url, service, user, status=None, deadline=None, *, host=None):
    """Check whether the vault holds one task's portal item (O1).

    The readiness counterpart of :func:`fetch_credentials`: it reuses the
    exact-name search and reports the match state without resolving any
    credential values. Returns ``{"state", "match_count"}`` where ``state``
    is one of:

    - ``"unreachable"``: the vault could not be reached, or the check
      itself failed,
    - ``"locked"``: the vault is reachable but locked,
    - ``"ok"``: exactly one item named ``<service> <user>`` exists,
    - ``"missing"``: no item has that exact name,
    - ``"multiple"``: more than one item has that exact name
      (``match_count`` holds the number of matches).

    ``status`` may carry a prior ``bitwarden_api_check_status`` result
    ``(ok, state)`` to skip the per-call status request (the wizard's
    "Check all" checks the vault once for all tasks).

    ``deadline`` (monotonic seconds, optional) bounds the status request
    and the item search - the setup-check use.
    """
    if status is None:
        try:
            if deadline is None:
                status = bitwarden_api_check_status(api_url, **_host_kwargs(host))
            else:
                status = bitwarden_api_check_status(
                    api_url, deadline=deadline, **_host_kwargs(host))
        except (VaultAPIError, VaultTransportError):
            return {"state": "unreachable", "match_count": None}
    ok, state = status
    if ok and state == "locked":
        return {"state": "locked", "match_count": None}
    if not (ok and state == "unlocked"):
        return {"state": "unreachable", "match_count": None}
    item_name = f"{service} {user}".strip()
    try:
        if deadline is None:
            matches = _search_exact_items(api_url, item_name, **_host_kwargs(host))
        else:
            matches = _search_exact_items(api_url, item_name, deadline=deadline,
                                          **_host_kwargs(host))
    except VaultAPIError:
        return {"state": "unreachable", "match_count": None}
    if len(matches) == 1:
        return {"state": "ok", "match_count": 1}
    if not matches:
        return {"state": "missing", "match_count": 0}
    return {"state": "multiple", "match_count": len(matches)}


def fetch_credentials(api_url, service, user, *, host=None):
    """Resolve the portal credentials of one task from the vault.

    The item name is the name-based link ``<service> <user>`` (decision 7).
    Returns ``{"item_id", "user", "password", "otp", "url", "urls"}``; ``otp`` is None when the
    item has no TOTP entry, ``url`` is the item's first login URI and ``urls``
    contains every login URI used for credential origin binding.
    Raises VaultAPIError on any real failure.
    """
    item_name = f"{service} {user}".strip()
    try:
        matches = _search_exact_items(api_url, item_name, **_host_kwargs(host))
        if len(matches) != 1:
            raise VaultAPIError("Expected one exact vault item match")
        item_id = matches[0]["id"]
        if not isinstance(item_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item_id):
            raise ValueError
        item = get_json(f"{api_url}/object/item/{item_id}", **_host_kwargs(host))
        detail = json.loads(item)
        if (detail.get("success") is not True or detail["data"].get("id") != item_id
                or detail["data"].get("name") != item_name):
            raise ValueError
        login = detail["data"].get("login") or {}
        raw_uris = login.get("uris") or []
        if not isinstance(raw_uris, list):
            raise ValueError
        urls = []
        for entry in raw_uris:
            if (not isinstance(entry, dict)
                    or not isinstance(entry.get("uri"), str)
                    or not entry["uri"].strip()):
                raise ValueError
            urls.append(entry["uri"])
    except (ValueError, TypeError, KeyError, AttributeError):
        raise VaultAPIError("Invalid vault item response") from None
    totp_item = get_totp(f"{api_url}/object/totp/{item_id}", **_host_kwargs(host))
    return {
        "item_id": item_id,
        "user": get_json_property_value(item, "data_login_username"),
        "password": get_json_property_value(item, "data_login_password"),
        "otp": get_json_property_value(totp_item, "data_data") if totp_item is not None else None,
        "url": urls[0] if urls else None,
        "urls": urls,
    }


def fetch_llm_api_key(api_url, item_name="BillCollector LLM"):
    ok, state = bitwarden_api_check_status(api_url)
    if not ok:
        raise VaultAPIError("Vault status check failed")
    if state != "unlocked":
        raise VaultAPIError("Vault is locked")
    try:
        matches = _search_exact_items(api_url, item_name)
        if len(matches) != 1:
            raise VaultAPIError("Expected one exact vault item match")
        item_id = matches[0]["id"]
        if not isinstance(item_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item_id):
            raise ValueError
        item = get_json(f"{api_url}/object/item/{item_id}")
        detail = json.loads(item)
        if (detail.get("success") is not True or detail["data"].get("id") != item_id
                or detail["data"].get("name") != item_name):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise VaultAPIError("Invalid vault item response") from None
    fields = [field for field in detail["data"].get("fields") or []
              if isinstance(field, dict) and field.get("name") == "api_key"]
    if len(fields) != 1:
        raise VaultAPIError("Expected one non-empty api_key field")
    value = fields[0].get("value")
    if not isinstance(value, str) or not value.strip():
        raise VaultAPIError("Expected one non-empty api_key field")
    return value
