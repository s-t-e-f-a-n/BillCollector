"""Credential-provider contract and its credential-store adapters.

Application and UI code depend on :class:`CredentialProvider`, not on a
provider's HTTP API or naming convention. Vaultwarden remains the default;
Yily is an optional read-only adapter for daemon runs. The contract is global
to the daemon; task identity remains the exact stored ``(service, user)`` pair.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Mapping, Protocol, runtime_checkable

from . import config, vault
from vault_transport import VaultTransportError


class CredentialProviderError(Exception):
    """A bounded failure at the credential-provider boundary."""


@dataclass(frozen=True)
class SettingField:
    key: str
    label: str
    kind: str
    hint: str = ""


@dataclass(frozen=True)
class Credentials:
    """Provider-neutral credentials needed by a task run.

    ``provider_context`` is opaque to callers and lets an adapter retain
    private lookup metadata needed by a later fresh-TOTP request.
    """

    username: str | None
    password: str | None
    uri: str | None = None
    totp: str | None = None
    provider_context: object = None


@runtime_checkable
class CredentialProvider(Protocol):
    key: str
    label: str
    settings_fields: tuple[SettingField, ...]
    required_settings: tuple[str, ...]
    check_prompt: str
    sync_label: str | None

    def settings_values(self) -> dict[str, str]: ...
    def effective_settings(self) -> dict[str, str]: ...
    def settings_hints(self) -> dict[str, str]: ...
    def save_settings(self, values: Mapping[str, str]) -> None: ...
    def configured(self) -> bool: ...
    def check_status(self, deadline: float | None = None): ...
    def check_connection(self, values: Mapping[str, str],
                         deadline: float | None = None): ...
    def task_readiness(self, service: str, user: str, status=None,
                       deadline: float | None = None) -> dict: ...
    def task_variable_names(self, service: str,
                            user: str) -> Mapping[str, str]: ...
    def fetch_credentials(self, service: str, user: str) -> Credentials: ...
    def fresh_totp(self, service: str, user: str,
                   credentials: Credentials | None = None) -> str | None: ...
    def sync(self, deadline: float | None = None) -> dict: ...


_ENV_LOCK = threading.RLock()


@contextmanager
def _vault_environment(api_url: str, api_host: str):
    """Apply one effective Vaultwarden target for a serialized API call.

    The existing transport reads the optional Host override from the process
    environment. Save and restore both variables while holding a lock so
    concurrent setup checks cannot interleave their targets.
    """
    with _ENV_LOCK:
        names = ("BW_API_URL", "BW_API_HOST")
        saved = {name: os.environ.get(name) for name in names}
        os.environ["BW_API_URL"] = api_url
        os.environ["BW_API_HOST"] = api_host
        try:
            yield
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


class VaultwardenProvider:
    key = "vaultwarden"
    label = "Vaultwarden"
    sync_label = "Sync vault"
    required_settings = ("vault_api_url",)
    check_prompt = "Enter a vault API URL to check"
    settings_fields = (
        SettingField(
            "vault_api_url", "Vault API URL", "optional_text",
            "Empty: use the BW_API_URL environment value."),
        SettingField(
            "vault_api_host", "Vault API host", "optional_text",
            "Optional Host header override; empty: the URL's host."),
    )

    def __init__(self, db):
        self.db = db

    def settings_values(self) -> dict[str, str]:
        return {field.key: str(self.db.get_setting(field.key) or "").strip()
                for field in self.settings_fields}

    def effective_settings(self) -> dict[str, str]:
        api_url, api_host = config.vault_settings(self.db)
        return {"vault_api_url": api_url, "vault_api_host": api_host}

    def settings_hints(self) -> dict[str, str]:
        effective = config.vault_settings(self.db)
        hints = {field.key: field.hint for field in self.settings_fields}
        for field, env_name, value in zip(
                self.settings_fields, ("BW_API_URL", "BW_API_HOST"),
                effective):
            if not self.settings_values()[field.key] and value:
                hints[field.key] = (f"Empty: using the {env_name} "
                                    f"environment value ({value}).")
            elif (not self.settings_values()[field.key] and not value
                  and field.key == "vault_api_url"):
                hints[field.key] = "Empty: no BW_API_URL environment value set."
        return hints

    def save_settings(self, values: Mapping[str, str]) -> None:
        for field in self.settings_fields:
            self.db.set_setting(field.key, str(values.get(field.key) or "").strip())

    def configured(self) -> bool:
        return bool(config.vault_settings(self.db)[0])

    @staticmethod
    def _status(api_url: str, api_host: str, deadline=None):
        try:
            with _vault_environment(api_url, api_host):
                if deadline is None:
                    return vault.bitwarden_api_check_status(api_url)
                return vault.bitwarden_api_check_status(api_url,
                                                        deadline=deadline)
        except (vault.VaultAPIError, VaultTransportError) as exc:
            raise CredentialProviderError(
                str(exc) or "provider status check failed") \
                from exc

    def check_status(self, deadline: float | None = None):
        api_url, api_host = config.vault_settings(self.db)
        if not api_url:
            return False, None
        return self._status(api_url, api_host, deadline)

    def check_connection(self, values: Mapping[str, str],
                         deadline: float | None = None):
        api_url = str(values.get("vault_api_url") or "").strip()
        api_host = str(values.get("vault_api_host") or "").strip()
        if not api_url:
            return False, None
        return self._status(api_url, api_host, deadline)

    def task_readiness(self, service: str, user: str, status=None,
                       deadline: float | None = None) -> dict:
        api_url, api_host = config.vault_settings(self.db)
        if not api_url:
            return {"state": "unreachable", "match_count": None}
        try:
            with _vault_environment(api_url, api_host):
                if deadline is None:
                    return vault.vault_item_check(
                        api_url, service, user, status=status)
                return vault.vault_item_check(
                    api_url, service, user, status=status, deadline=deadline)
        except (vault.VaultAPIError, VaultTransportError) as exc:
            raise CredentialProviderError("task readiness check failed") \
                from exc

    def task_variable_names(self, service: str,
                            user: str) -> Mapping[str, str]:
        return {}

    def fetch_credentials(self, service: str, user: str) -> Credentials:
        api_url, api_host = config.vault_settings(self.db)
        if not api_url:
            raise CredentialProviderError("credential provider is not configured")
        try:
            with _vault_environment(api_url, api_host):
                raw = vault.fetch_credentials(api_url, service, user)
        except (vault.VaultAPIError, VaultTransportError) as exc:
            raise CredentialProviderError(
                str(exc) or "credential lookup failed") \
                from exc
        return Credentials(
            username=raw.get("user"), password=raw.get("password"),
            uri=raw.get("url"), totp=raw.get("otp"),
            provider_context=raw.get("item_id"))

    def fresh_totp(self, service: str, user: str,
                   credentials: Credentials | None = None) -> str | None:
        api_url, api_host = config.vault_settings(self.db)
        if not api_url:
            return None
        item = (credentials.provider_context if credentials is not None
                else None) or f"{service} {user}".strip()
        try:
            with _vault_environment(api_url, api_host):
                response = vault.get_totp(f"{api_url}/object/totp/{item}")
        except (vault.VaultAPIError, VaultTransportError) as exc:
            raise CredentialProviderError(
                str(exc) or "fresh one-time code unavailable") \
                from exc
        if response is None:
            return None
        return vault.get_json_property_value(response, "data_data")

    def sync(self, deadline: float | None = None) -> dict:
        api_url, api_host = config.vault_settings(self.db)
        if not api_url:
            return {"state": "error", "error": "vault API URL is not configured"}
        with _vault_environment(api_url, api_host):
            return vault.sync_vault(api_url, deadline=deadline)


# The adapter imports this module's contract types, so load it after the
# contract and Vaultwarden adapter are fully defined.
from .yily import YilyProvider  # noqa: E402


PROVIDER_TYPES = {
    VaultwardenProvider.key: VaultwardenProvider,
    YilyProvider.key: YilyProvider,
}


def provider_key(db) -> str:
    if db is None:
        return "vaultwarden"
    return str(db.get_setting("credential_provider") or "vaultwarden")


def provider(db, key: str | None = None) -> CredentialProvider:
    selected = key or provider_key(db)
    provider_type = PROVIDER_TYPES.get(selected)
    if provider_type is None:
        raise ValueError(f"Unsupported credential provider: {selected}")
    return provider_type(db)


def provider_choices() -> dict[str, str]:
    return {key: provider_type.label
            for key, provider_type in PROVIDER_TYPES.items()}
