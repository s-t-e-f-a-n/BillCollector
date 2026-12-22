# -*- coding: utf-8 -*-
"""Unit tests for the ``sync_vault`` force-resync (vault-sync plan).

Synthetic responses only (the ``vault_request`` transport boundary is
patched - no network). The function never raises: every failure mode
degrades to ``{"state": "error", "error": <bounded>}`` (a status code
or a bounded exception message, never a response body - the module's
redaction policy).
"""

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

vault = importlib.import_module("billcollector.vault")

API_URL = "http://192.168.1.20:6100"


def _patch_request(monkeypatch, response=None, error=None) -> list:
    """A recording ``vault_request`` stub. Returns the call list."""
    calls = []

    def fake(method, url, payload=None, deadline=None):
        calls.append({"method": method, "url": url, "payload": payload,
                      "deadline": deadline})
        if error is not None:
            raise error
        return response

    monkeypatch.setattr(vault, "vault_request", fake)
    return calls


class TestSyncVault:

    def test_success_posts_the_forced_sync_and_returns_the_title(
            self, monkeypatch):
        response = SimpleNamespace(
            json=lambda: {"success": True,
                          "data": {"title": "Syncing complete."}})
        calls = _patch_request(monkeypatch, response=response)
        outcome = vault.sync_vault(API_URL)
        assert outcome == {"state": "ok", "title": "Syncing complete."}
        assert calls == [{"method": "POST",
                          "url": f"{API_URL}/sync?force=true",
                          "payload": None,
                          "deadline": None}]

    def test_success_without_a_title_degrades_to_an_empty_string(
            self, monkeypatch):
        for body in ({"success": True},
                     {"success": True, "data": {"title": 42}},
                     {"success": True, "data": "not a dict"}):
            calls = _patch_request(
                monkeypatch,
                response=SimpleNamespace(json=lambda b=body: b))
            outcome = vault.sync_vault(API_URL)
            assert outcome == {"state": "ok", "title": ""}
            assert len(calls) == 1

    def test_api_error_with_status_reports_the_bounded_status(self,
                                                               monkeypatch):
        calls = _patch_request(
            monkeypatch,
            error=vault.VaultAPIError("Client error: 400", status=400))
        outcome = vault.sync_vault(API_URL)
        assert outcome == {"state": "error",
                           "error": "sync failed (status 400)"}
        assert calls

    def test_api_error_without_status_reports_the_bounded_message(
            self, monkeypatch):
        """A vault error without a status passes its bounded exception
        message through (the transport builds it; never a response
        body), unwrapped - the UI adds its own ``Vault sync failed:``
        prefix."""
        calls = _patch_request(
            monkeypatch,
            error=vault.VaultAPIError("request aborted: deadline passed"))
        outcome = vault.sync_vault(API_URL)
        assert outcome == {"state": "error",
                           "error": "request aborted: deadline passed"}
        assert calls

    def test_transport_error_reports_the_bounded_message(self, monkeypatch):
        calls = _patch_request(
            monkeypatch,
            error=vault.VaultTransportError("connection refused"))
        outcome = vault.sync_vault(API_URL)
        assert outcome == {"state": "error",
                           "error": "connection refused"}
        assert calls

    def test_invalid_json_body_is_a_bounded_error(self, monkeypatch):
        def bad_json():
            raise ValueError("no json here")

        calls = _patch_request(
            monkeypatch,
            response=SimpleNamespace(json=bad_json))
        outcome = vault.sync_vault(API_URL)
        assert outcome == {"state": "error",
                           "error": "sync failed (invalid response)"}
        assert calls

    def test_unexpected_body_is_a_bounded_error(self, monkeypatch):
        for body in ({"success": False},
                     {"other": True},
                     "a bare string"):
            calls = _patch_request(
                monkeypatch,
                response=SimpleNamespace(json=lambda b=body: b))
            outcome = vault.sync_vault(API_URL)
            assert outcome == {"state": "error",
                               "error": "sync failed (unexpected response)"}
            assert len(calls) == 1

    def test_deadline_is_passed_through_to_the_transport(self, monkeypatch):
        response = SimpleNamespace(
            json=lambda: {"success": True,
                          "data": {"title": "Syncing complete."}})
        calls = _patch_request(monkeypatch, response=response)
        vault.sync_vault(API_URL, deadline=12345.5)
        assert calls[0]["deadline"] == 12345.5

    def test_non_vault_exceptions_propagate_to_the_worker_catchall(
            self, monkeypatch):
        """The bounded contract covers the vault transport's error
        types (VaultAPIError / VaultTransportError); any other
        exception escapes here and is degraded by the request_sync
        worker's catch-all (``sync failed (<ExcName>)``)."""
        def boom(method, url, payload=None, deadline=None):
            raise RuntimeError("unexpected")

        monkeypatch.setattr(vault, "vault_request", boom)
        with pytest.raises(RuntimeError):
            vault.sync_vault(API_URL)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
