import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config, secrets as secret_store, vault
from billcollector.secrets import (
    CredentialProviderError,
    Credentials,
    VaultwardenProvider,
)


def _synthetic_password():
    return "-".join(("synthetic", "credential"))


class FakeDB:
    def __init__(self, **settings):
        self.settings = dict(settings)

    def get_setting(self, key):
        return self.settings.get(key)

    def set_setting(self, key, value):
        self.settings[key] = value


class CredentialProviderTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB(
            vault_api_url="http://127.0.0.1:8080",
            vault_api_host="vault.internal",
            credential_provider="vaultwarden")
        self.provider = VaultwardenProvider(self.db)

    def _download_dir(self):
        return Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_registry_and_default(self):
        self.assertEqual(secret_store.provider_key(None), "vaultwarden")
        self.assertEqual(secret_store.provider_choices(),
                         {"vaultwarden": "Vaultwarden", "yily": "Yily"})
        self.assertIsInstance(secret_store.provider(self.db), VaultwardenProvider)
        self.assertEqual(config.DEFAULT_SETTINGS["credential_provider"], "vaultwarden")
        with self.assertRaises(ValueError):
            secret_store.provider(self.db, "unknown")

    def test_settings_and_save_use_adapter_fields(self):
        values = self.provider.settings_values()
        self.assertEqual(values["vault_api_url"], "http://127.0.0.1:8080")
        self.provider.save_settings({
            "vault_api_url": " http://127.0.0.1:9090 ",
            "vault_api_host": " other.internal ",
        })
        self.assertEqual(self.db.get_setting("vault_api_url"), "http://127.0.0.1:9090")
        self.assertEqual(self.db.get_setting("vault_api_host"), "other.internal")
        self.assertEqual(self.provider.effective_settings()["vault_api_host"],
                         "other.internal")

    def test_status_and_connection_are_scoped(self):
        with mock.patch.dict(os.environ, {"BW_API_URL": "http://env.invalid",
                                          "BW_API_HOST": "env.internal"}, clear=False):
            with mock.patch.object(secret_store.vault, "bitwarden_api_check_status",
                                   return_value=(True, "unlocked")) as status:
                self.assertEqual(self.provider.check_status(deadline=12.5),
                                 (True, "ready"))
                status.assert_called_once_with(
                    "http://127.0.0.1:8080", deadline=12.5,
                    host="vault.internal")
                self.assertEqual(os.environ["BW_API_URL"], "http://env.invalid")
                self.assertEqual(os.environ["BW_API_HOST"], "env.internal")
            with mock.patch.object(secret_store.vault, "bitwarden_api_check_status",
                                   return_value=(True, "unlocked")) as status:
                self.assertEqual(self.provider.check_connection({
                    "vault_api_url": "http://127.0.0.1:9090",
                    "vault_api_host": "other.internal",
                }), (True, "ready"))
                status.assert_called_once_with(
                    "http://127.0.0.1:9090", host="other.internal")

    def test_readiness_preserves_exact_identity(self):
        with mock.patch.object(secret_store.vault, "vault_item_check",
                               return_value={"state": "ok", "match_count": 1}) as check:
            result = self.provider.task_readiness("Portal", "Alice")
        self.assertEqual(result["state"], "ok")
        check.assert_called_once_with(
            "http://127.0.0.1:8080", "Portal", "Alice", status=None,
            deadline=None, host="vault.internal")

    def test_fetch_preserves_all_uris_and_context(self):
        raw = {
            "item_id": "item-1", "user": "Alice", "password": _synthetic_password(),
            "otp": "111111", "url": "https://portal.example/login",
            "urls": ["https://portal.example/login", "https://portal.example/sso"],
        }
        with mock.patch.object(secret_store.vault, "fetch_credentials",
                               return_value=raw) as fetch:
            credentials = self.provider.fetch_credentials("Portal", "Alice")
        self.assertIsInstance(credentials, Credentials)
        self.assertEqual(credentials.uri, "https://portal.example/login")
        self.assertEqual(credentials.uris,
                         ("https://portal.example/login", "https://portal.example/sso"))
        self.assertEqual(credentials.provider_context, "item-1")
        self.assertEqual(credentials.get("user"), "Alice")
        self.assertEqual(credentials["urls"], credentials.uris)
        fetch.assert_called_once_with(
            "http://127.0.0.1:8080", "Portal", "Alice", host="vault.internal")

    def test_empty_and_invalid_provider_uris(self):
        base = {"item_id": "item-1", "user": "Alice", "password": _synthetic_password()}
        with mock.patch.object(secret_store.vault, "fetch_credentials",
                               return_value={**base, "url": None, "urls": []}):
            credentials = self.provider.fetch_credentials("Portal", "Alice")
        self.assertEqual(credentials.uris, ())
        self.assertIsNone(credentials.uri)
        for raw in (
            {**base, "url": "https://portal.example", "urls": "https://portal.example"},
            {**base, "url": "https://one.example", "urls": ["https://two.example"]},
            {**base, "url": "https://one.example", "urls": [""]},
        ):
            with self.subTest(raw=raw):
                with mock.patch.object(secret_store.vault, "fetch_credentials",
                                       return_value=raw):
                    with self.assertRaises(CredentialProviderError):
                        self.provider.fetch_credentials("Portal", "Alice")

    def test_fresh_totp_uses_context_and_scoped_host(self):
        credentials = Credentials("Alice", _synthetic_password(), provider_context="item-1")
        with mock.patch.object(secret_store.vault, "get_totp",
                               return_value='{"data":{"data":"123456"}}') as totp:
            self.assertEqual(self.provider.fresh_totp("Portal", "Alice", credentials),
                             "123456")
        totp.assert_called_once_with(
            "http://127.0.0.1:8080/object/totp/item-1", host="vault.internal")

    def test_sync_uses_scoped_host(self):
        with mock.patch.object(secret_store.vault, "sync_vault",
                               return_value={"state": "ok"}) as sync:
            self.assertEqual(self.provider.sync(deadline=20), {"state": "ok"})
        sync.assert_called_once_with(
            "http://127.0.0.1:8080", deadline=20, host="vault.internal")

    def test_vault_client_forwards_host_only_when_supplied(self):
        url = "http://127.0.0.1:8080/object/totp/item-1"
        with mock.patch.object(vault, "vault_request",
                               return_value=SimpleNamespace(text="123456")) as request:
            self.assertEqual(vault.get_totp(url, host="vault.internal"), "123456")
            request.assert_called_once_with("GET", url, host="vault.internal")
        with mock.patch.object(vault, "vault_request",
                               return_value=SimpleNamespace(text="123456")) as request:
            self.assertEqual(vault.get_totp(url), "123456")
            request.assert_called_once_with("GET", url)

    def test_catalog_review_uses_selected_provider_and_all_uris(self):
        from billcollector.ui import catalog_review
        task = {"id": 1, "service": "Portal", "user": "Alice"}
        selected = mock.Mock()
        selected.configured.return_value = True
        selected.fetch_credentials.return_value = Credentials(
            "Alice", _synthetic_password(), uri="https://one.example",
            uris=("https://one.example", "https://two.example"))
        with mock.patch.object(catalog_review.secret_store, "provider",
                               return_value=selected):
            self.assertEqual(
                catalog_review.vault_login_uris(self.db, "Portal", [task]),
                ("https://one.example", "https://two.example"))
        selected.fetch_credentials.assert_called_once_with("Portal", "Alice")

    def test_catalog_review_rejects_empty_provider_uris(self):
        from billcollector.ui import catalog_review
        task = {"id": 1, "service": "Portal", "user": "Alice"}
        selected = mock.Mock()
        selected.configured.return_value = True
        selected.fetch_credentials.return_value = Credentials(
            "Alice", _synthetic_password(), uris=())
        with mock.patch.object(catalog_review.secret_store, "provider",
                               return_value=selected):
            with self.assertRaises(CredentialProviderError):
                catalog_review.vault_login_uris(self.db, "Portal", [task])

    def test_empty_adapter_fetch_still_fails_closed_in_run_context(self):
        from billcollector import runner
        raw = {"item_id": "item-1", "user": "Alice", "password": _synthetic_password(),
               "url": None, "urls": []}
        with mock.patch.object(secret_store.vault, "fetch_credentials",
                               return_value=raw):
            credentials = self.provider.fetch_credentials("Portal", "Alice")
        self.assertEqual(credentials.uris, ())
        with mock.patch.object(runner.downloads, "download_dir",
                               return_value=self._download_dir()):
            context = runner._RunContext(
                {"service": "Portal", "user": "Alice"}, 1, None, False,
                credentials, "")
        self.assertEqual(context.bcs.credential_uris, ())

    def test_direct_credentials_without_uris_fail_closed_in_run_context(self):
        from billcollector import runner
        with mock.patch.object(runner.downloads, "download_dir",
                               return_value=self._download_dir()):
            context = runner._RunContext(
                {"service": "Portal", "user": "Alice"}, 1, None, False,
                Credentials("Alice", _synthetic_password()), "")
        self.assertEqual(context.bcs.credential_uris, ())

    def test_runner_mapping_coercion_preserves_uri_semantics(self):
        from billcollector import runner
        credentials = runner._coerce_credentials({
            "user": "Alice", "password": _synthetic_password(), "item_id": "item-1",
            "url": "https://one.example", "urls": ["https://one.example", "https://two.example"],
        })
        self.assertEqual(credentials.uris,
                         ("https://one.example", "https://two.example"))
        self.assertEqual(credentials.provider_context, "item-1")
        empty = runner._coerce_credentials({"urls": [], "item_id": "item-1"})
        self.assertEqual(empty.uris, ())
        synthetic = runner._coerce_credentials({"user": "Alice"})
        self.assertIsNone(synthetic.uris)
        with self.assertRaises(CredentialProviderError):
            runner._coerce_credentials({"uris": "https://one.example"})
        with self.assertRaises(CredentialProviderError):
            runner._coerce_credentials({
                "url": "https://one.example", "urls": ["https://two.example"]})


if __name__ == "__main__":
    unittest.main()
