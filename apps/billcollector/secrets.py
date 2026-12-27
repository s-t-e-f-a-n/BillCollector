"""Narrow provider boundary for collector credential reads.

Vaultwarden remains the default and keeps its existing client semantics.
Yily is an optional read-only provider selected through Settings. This module
adapts both backends to the operations the runner and UI already need.
"""

from . import config, vault, yily


def provider(db):
    return config.secrets_provider(db)


def configured(db):
    """Whether the selected provider has enough configuration to be checked."""
    if provider(db) == "vaultwarden":
        return bool(config.vault_settings(db)[0])
    url, environment_id = config.yily_settings(db)
    return bool(url and environment_id and config.yily_token())


def status(db, deadline=None):
    """Return the selected provider's established status tuple."""
    if provider(db) == "vaultwarden":
        url, _host = config.vault_settings(db)
        if not url:
            return False, None
        return vault.bitwarden_api_check_status(url, deadline=deadline)
    url, environment_id = config.yily_settings(db)
    try:
        yily.check_connection(url, environment_id, config.yily_token(),
                             deadline=deadline)
    except yily.YilyAPIError:
        return False, None
    # Keep the existing ready/unlocked state contract used by setup checks.
    return True, "unlocked"


def task_check(db, service, user, status=None, deadline=None):
    """Check one task's required credential fields without returning values."""
    if provider(db) == "vaultwarden":
        url, _host = config.vault_settings(db)
        return vault.vault_item_check(url, service, user, status=status,
                                      deadline=deadline)
    url, environment_id = config.yily_settings(db)
    return yily.task_item_check(url, environment_id, config.yily_token(),
                                service, user, deadline=deadline)


def fetch_credentials(db, service, user):
    """Resolve one task's username, password, optional OTP and URI."""
    if provider(db) == "vaultwarden":
        url, _host = config.vault_settings(db)
        return vault.fetch_credentials(url, service, user)
    url, environment_id = config.yily_settings(db)
    return yily.fetch_credentials(url, environment_id, config.yily_token(),
                                  service, user)


def fetch_totp(db, service, user, credentials=None):
    """Fetch a current OTP for a task; no seed is returned to the caller."""
    if provider(db) == "yily":
        url, environment_id = config.yily_settings(db)
        return yily.fetch_totp(url, environment_id, config.yily_token(),
                               service, user)
    url, _host = config.vault_settings(db)
    item_id = (credentials or {}).get("item_id")
    if not url or not item_id:
        return None
    response = vault.get_totp(f"{url}/object/totp/{item_id}")
    if response is None:
        return None
    return vault.get_json_property_value(response, "data_data")


def check_yily_connection(base_url, environment_id, token, deadline=None):
    """Connection-check entry point for unsaved Settings form values."""
    return yily.check_connection(base_url, environment_id, token,
                                 deadline=deadline)
