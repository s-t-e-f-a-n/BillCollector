# -*- coding: utf-8 -*-
"""Settings page for the daemon UI (M2 chunk D6.1; restructured
2026-11-17: grouped cards, one Save; restructured 2026-12-25, Phase 4
item 1: four tabs, one Save per tab).

``/settings`` edits the daemon settings stored in the ``Settings`` table
(locked decision 12). The fields are grouped into four tabs
(``TABS``), each holding its cards and its own right-aligned **Save**
(``set-save-<tab>``, ``save`` icon, tooltip):

- **General & Schedule** - the **Notifications** card (``ntfy_topic``,
  ``ui_base_url``) and the **Runs** card (``pause_deadline_seconds``,
  ``manual_session_deadline_seconds`` (manual task mode),
  ``max_concurrency``)
- **Vault & Delivery** - the **Vault** card (the vault API
  ``vault_api_url`` / ``vault_api_host`` - M4 C1: empty falls back to
  the ``BW_API_URL`` / ``BW_API_HOST`` environment values; an empty
  field shows the currently effective environment value in its hint,
  re-read on page load only - plus the **Sync vault** action) and the
  **Delivery** card (``download_dir``)
- **Catalog & Git** - the **Recipe catalog** card: the
  ``recipe_catalog_enabled`` switch (on by default; read + saved
  directly, not a FIELDS entry), the ``recipe_catalog_url`` field
  (empty = the built-in official-repo URL), and the
  ``recipe_contribute_repo`` field (the Git PR target for the recipe
  editor's Contribute / Push; empty = derived from the catalog URL)
- **Display & System** - the **AI assistance** card (``llm_url``,
  ``llm_model``, ``llm_timeout_seconds``, ``llm_key_source`` and the
  opt-in ``llm_vision_enabled`` switch), the **Display** card
  (``display_start``)
  and the **Security** card (the UI password change, bcrypt hash, with its
  confirm field and its own **Change password** action; a separate
  transaction, not covered by the tab's Save)

Each **Save** validates the tab's fields first (``_validate``; the
catalog switch needs no validation) and the save is all-or-nothing per
tab - all valid writes every value of the tab (the tab's ``FIELDS``
keys, plus ``recipe_catalog_enabled`` on the Catalog tab) and notifies
"Settings saved"; any invalid writes nothing of the tab and notifies
the failing keys' names (``invalid: <key>, <key>``). Saving the Vault
or Catalog tab requests the setup check's background re-check (their
fields change the check targets); the other tabs do not. No dirty
tracking: every Save is always available and idempotent.

``max_concurrency`` takes effect only on the next daemon start (the
orchestrator's semaphore is built at construction) and renders the
amber ``Restart required`` badge next to its input (FR-4.3); every
other field is read from the Settings table at use time and applies
without a restart. ``ui_password_hash``, ``session_secret`` and
``onboarding_done`` are not part of any tab.
"""

import asyncio
from datetime import datetime

from fastapi import Request
from nicegui import ui

from .. import catalog, config, pacing
from .. import secrets as secret_store
from ..db import Database
from .auth import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    require_auth,
    rotate_session_secret,
    set_password_hash,
)
from .layout import build_layout
from .setup_check import request_sync
from .theme import pill

# (key, label, kind, hint): one entry per daemon setting. ``kind``
# drives the input element and the validation: ``text`` (non-empty),
# ``optional_text`` (empty allowed), ``int`` (positive integer),
# ``password`` (any value, empty allowed), ``select`` (closed value set),
# and ``bool`` (normalized ``true``/``false``). The hints render below the
# input (``text-xs`` muted); the vault hints are replaced by the
# effective environment value when the field is empty.
FIELDS = (
    ("ntfy_topic", "ntfy topic", "optional_text",
     "Empty: no push notifications. Set a topic to opt in (public ntfy.sh "
     "or the bundled self-hosted profile)."),
    ("ui_base_url", "UI base URL", "text",
     "Base for the pause deep links; keep the loopback default or set a "
     "LAN-absolute URL (e.g. http://<nas-lan-ip>:8766) so links open on a "
     "phone on your network."),
    ("pause_deadline_seconds", "Pause deadline (seconds)", "int", ""),
    ("manual_session_deadline_seconds",
     "Manual session deadline (seconds)", "int",
     "How long a manual session may stay open before the deadline ends "
     "it (needs attention)."),
    ("max_concurrency", "Max concurrency", "int",
     "Takes effect on the next daemon start."),
    (pacing.SETTING_KEYS["login"], "Bourse Direct login interval (seconds)",
     "login_interval", "Minimum 60; shared by every task for this provider."),
    (pacing.SETTING_KEYS["document"], "Bourse Direct document interval (seconds)",
     "document_interval", "Minimum 5; shared by every task for this provider."),
    ("display_start", "Display start", "int", ""),
    ("download_dir", "Download directory", "text", ""),
    ("llm_url", "LLM base URL", "optional_text",
     "Empty: AI assistance is off. OpenAI-compatible URL; BC_LLM_URL is "
     "used when unset."),
    ("llm_model", "LLM model", "optional_text",
     "Required together with the base URL; BC_LLM_MODEL is used when unset."),
    ("llm_timeout_seconds", "LLM timeout (seconds)", "int",
     "Positive request timeout; default 120 seconds."),
    ("llm_key_source", "LLM API key source", "select",
     "Environment reads BC_LLM_API_KEY at use time. Vault reads the "
     "BillCollector LLM item's api_key field. Keys are never stored here."),
    ("llm_vision_enabled", "Enable LLM screenshots", "bool",
     "Off by default. Screenshot evidence requires a validated local/LAN "
     "endpoint; cloud endpoints remain text/DOM only."),
    ("credential_provider", "Credential provider", "provider",
     "One provider is selected for the whole daemon; task credentials stay tied to their stored service and user."),
    ("vault_api_url", "Vault API URL", "optional_text",
     "Empty: use the BW_API_URL environment value."),
    ("vault_api_host", "Vault API host", "optional_text",
     "Optional Host header override; empty: the URL's host."),
    ("recipe_catalog_url", "Catalog URL", "optional_text",
     "Empty: the built-in URL (the official recipes repo)."),
    ("recipe_contribute_repo", "Contribute repo", "optional_text",
     "Where Contribute / Push opens its PRs. Empty: derived from the "
     "catalog URL (HTTPS github.com repo URLs only)."),
)

# (key, label, icon): the four tabs (Phase 4 item 1). The labels follow
# the plan's tab names; each tab renders its cards and its own Save.
TABS = (
    ("general", "General & Schedule", "tune"),
    ("vault", "Vault & Delivery", "lock"),
    ("catalog", "Catalog & Git", "book"),
    ("system", "Display & System", "display_settings"),
)
TAB_LABELS = {key: label for key, label, _icon in TABS}

# The FIELDS keys of each tab, in render order (the tab's Save
# validates + writes exactly these; the catalog switch is saved
# directly by the Catalog tab's Save, not listed here).
TAB_FIELDS = {
    "general": ("ntfy_topic", "ui_base_url", "pause_deadline_seconds",
                "manual_session_deadline_seconds", "max_concurrency",
                pacing.SETTING_KEYS["login"], pacing.SETTING_KEYS["document"]),
    "vault": ("credential_provider", "vault_api_url", "vault_api_host",
              "download_dir"),
    "catalog": ("recipe_catalog_url", "recipe_contribute_repo"),
    "system": ("display_start", "llm_url", "llm_model",
               "llm_timeout_seconds", "llm_key_source", "llm_vision_enabled"),
}

# The tabs whose fields change the setup check's targets (vault URL,
# catalog URL): their Save requests the background re-check (round 2
# D2b trigger matrix).
RECHECK_TABS = ("vault", "catalog")

# The fields taking effect only on the next daemon start (the
# orchestrator's semaphore is built at construction): they render the
# amber ``Restart required`` badge next to the input (FR-4.3).
RESTART_FIELDS = ("max_concurrency",)


def _field_spec(key: str):
    """The FIELDS entry of ``key`` (the cards render their fields in
    their own order; validation and the single Save iterate FIELDS)."""
    return next(item for item in FIELDS if item[0] == key)


def _validate(key: str, kind: str, value):
    """Normalize a field value for the Settings table.

    Returns the string to store, or ``None`` when the value is invalid
    (the caller surfaces the error and writes nothing). ``optional_text``
    accepts the empty value (clearing a field falls back to the
    environment); required ``text`` does not."""
    if kind == "provider":
        text = str(value or "").strip()
        return text if text in secret_store.provider_choices() else None
    if kind == "select":
        text = str(value or "").strip()
        allowed = {"llm_key_source": {"environment", "vault"}}.get(key, set())
        return text if text in allowed else None
    if kind == "bool":
        if isinstance(value, bool):
            return "true" if value else "false"
        text = str(value or "").strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return "true"
        if text in {"", "0", "false", "no", "off"}:
            return "false"
        return None
    if kind in {"login_interval", "document_interval"}:
        return pacing.normalize_interval(kind.removesuffix("_interval"), value)
    if kind == "int":
        try:
            number = int(str(value).strip())
        except ValueError:
            return None
        return str(number) if number > 0 else None
    if kind == "password":
        return str(value)
    if kind == "optional_text":
        return str(value or "").strip()
    # text
    text = str(value).strip()
    return text if text else None


def register_settings(db: Database) -> None:
    """Register the settings page (``/settings``)."""

    @ui.page("/settings", title="Settings")
    def settings_page(request: Request) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        system_pill = build_layout(active="Settings", db=db)
        # The vault sync's completion callback arrives from the worker
        # thread; marshal its UI work onto this page's event loop and
        # re-enter the page's slot (the layout updater pattern).
        loop = asyncio.get_running_loop()
        client = ui.context.client

        ui.label("Settings").classes("text-h6")

        # The per-field inputs, collected for the per-tab Saves (the
        # catalog switch is read directly).
        controls: dict = {}
        provider_controls: dict[str, dict] = {}

        def field_row(label: str, key: str, kind: str, hint: str,
                      restart: bool = False, current=None):
            """One field row: the label (``w-48``) + the input (``w-72``)
            + the hint line below the input (``text-xs``, muted).
            ``restart`` adds the amber ``Restart required`` badge next
            to the input (FR-4.3: the field takes effect on the next
            daemon start)."""
            with ui.row().classes("w-full items-start gap-3"):
                ui.label(label).classes("w-48 shrink-0 pt-3")
                with ui.column().classes("gap-1"):
                    with ui.row().classes("items-center gap-2"):
                        stored = db.get_setting(key) if current is None else current
                        if kind == "provider":
                            control = ui.select(
                                secret_store.provider_choices(),
                                value=stored or "vaultwarden") \
                                .classes("w-72").mark(f"set-{key}")
                        elif kind == "select":
                            control = ui.select(
                                ["environment", "vault"],
                                value=stored or "environment") \
                                .classes("w-72").mark(f"set-{key}")
                        elif kind == "bool":
                            control = ui.checkbox(
                                value=config.setting_bool(stored)) \
                                .classes("w-72").mark(f"set-{key}")
                        elif kind == "password":
                            control = ui.input(
                                value=stored or "") \
                                .props("type=password").classes("w-72") \
                                .mark(f"set-{key}")
                        else:
                            control = ui.input(
                                value=stored or "") \
                                .classes("w-72").mark(f"set-{key}")
                        if restart:
                            ui.label("Restart required").classes(
                                pill("amber", "restart")) \
                                .mark(f"set-restart-{key}")
                    if hint:
                        ui.label(hint).classes("text-xs text-slate-400")
            return control

        def tab_save_row(tab_key: str) -> None:
            """The right-aligned Save of one tab (all-or-nothing for the
            tab's fields): validates first, then writes every valid
            value (plus the catalog switch on the Catalog tab) and
            notifies "Settings saved"; any invalid writes nothing of
            the tab and notifies the failing keys' names. Saving a tab
            in ``RECHECK_TABS`` requests the setup check's background
            re-check (its fields change the check targets)."""
            keys = TAB_FIELDS[tab_key]
            with ui.row().classes("w-full justify-end"):
                save_btn = ui.button(icon="save").props("color=primary") \
                    .mark(f"set-save-{tab_key}")
                with save_btn:
                    ui.tooltip(f"Save {TAB_LABELS[tab_key]} settings")

                def on_tab_save(_e=None) -> None:
                    invalid = []
                    values = {}
                    active_keys = keys
                    provider_field_kinds = {}
                    if tab_key == "vault":
                        active = secret_store.provider(
                            db, str(controls["credential_provider"].value))
                        provider_field_kinds = {
                            field.key: field.kind
                            for field in active.settings_fields}
                        active_keys = ("credential_provider",
                                       *(field.key for field in active.settings_fields),
                                       "download_dir")
                    for key in active_keys:
                        kind = provider_field_kinds.get(key) or _field_spec(key)[2]
                        if tab_key == "vault" and key in provider_field_kinds:
                            control = provider_controls[active.key][key]
                        else:
                            control = controls[key]
                        stored = _validate(key, kind,
                                           control.value)
                        if stored is None:
                            invalid.append(key)
                        else:
                            values[key] = stored
                    if tab_key == "system" and bool(
                            values.get("llm_url")) != bool(values.get("llm_model")):
                        for key in ("llm_url", "llm_model"):
                            if key not in invalid:
                                invalid.append(key)
                    if invalid:
                        ui.notify(f"invalid: {', '.join(invalid)}",
                                  type="negative")
                        return
                    provider_keys = set()
                    if tab_key == "vault":
                        provider_key = values.get("credential_provider")
                        if provider_key:
                            active = secret_store.provider(db, provider_key)
                            provider_keys = {
                                "credential_provider",
                                *(field.key for field in active.settings_fields)}
                            active.save_settings({
                                field.key: values[field.key]
                                for field in active.settings_fields})
                            db.set_setting("credential_provider", provider_key)
                    for key, stored in values.items():
                        if key not in provider_keys:
                            db.set_setting(key, stored)
                    if tab_key == "catalog":
                        db.set_setting("recipe_catalog_enabled",
                                       "true" if catalog_switch.value
                                       else "false")
                    if tab_key in RECHECK_TABS:
                        # The saved settings can change the check
                        # targets (vault, catalog URL): request the
                        # background re-check (round 2 D2b trigger
                        # matrix).
                        system_pill.request_recheck()
                    ui.notify("Settings saved", type="positive")

                save_btn.on("click", on_tab_save)

        with ui.tabs().classes("w-full").props(
            "dense no-caps align=left"
        ).mark("settings-tabs") as tabs:
            for key, label, icon in TABS:
                ui.tab(key, label=label, icon=icon).mark(
                    f"settings-tab-{key}")

        with ui.tab_panels(tabs, value="general").classes(
            "w-full bg-transparent"
        ).props("animated=false").mark("settings-panels"):
            # ---- General & Schedule ------------------------------------
            with ui.tab_panel("general").classes("p-0"):
                with ui.column().classes("w-full gap-6"):
                    with ui.card().classes("w-full"):
                        ui.label("Notifications").classes(
                            "text-subtitle1")
                        with ui.column().classes("w-full gap-4"):
                            for key in ("ntfy_topic", "ui_base_url"):
                                k, label, kind, hint = _field_spec(key)
                                controls[key] = field_row(
                                    label, k, kind, hint)

                    with ui.card().classes("w-full"):
                        ui.label("Runs").classes("text-subtitle1")
                        with ui.column().classes("w-full gap-4"):
                            for key in ("pause_deadline_seconds",
                                        "manual_session_deadline_seconds",
                                        "max_concurrency"):
                                k, label, kind, hint = _field_spec(key)
                                controls[key] = field_row(
                                    label, k, kind, hint,
                                    restart=key in RESTART_FIELDS)
                    with ui.card().classes("w-full"):
                        ui.label("Bourse Direct request pacing").classes("text-subtitle1")
                        ui.label(
                            "Shared by all tasks for this provider. The first protected "
                            "request waits a full interval; changes apply at the next dispatch."
                        ).classes("text-xs text-slate-400")
                        with ui.column().classes("w-full gap-4"):
                            for key, clock_kind in (
                                    (pacing.SETTING_KEYS["login"], "login"),
                                    (pacing.SETTING_KEYS["document"], "document")):
                                k, label, kind, hint = _field_spec(key)
                                controls[key] = field_row(
                                    label, k, kind, hint,
                                    current=pacing.interval_display(db, clock_kind))
                    tab_save_row("general")

            # ---- Vault & Delivery ----------------------------------------
            with ui.tab_panel("vault").classes("p-0"):
                with ui.column().classes("w-full gap-6"):
                    with ui.card().classes("w-full"):
                        ui.label("Credential provider").classes("text-subtitle1")
                        with ui.column().classes("w-full gap-4"):
                            k, label, kind, hint = _field_spec("credential_provider")
                            controls["credential_provider"] = field_row(
                                label, k, kind, hint)
                            ui.label(
                                "One provider is shared by all tasks. Before switching, "
                                "check that every enabled task is ready in the selected "
                                "provider. Vaultwarden settings stay saved so you can "
                                "switch back."
                            ).classes("text-xs text-slate-400")
                            for provider_key, provider_label in \
                                    secret_store.provider_choices().items():
                                active = secret_store.provider(db, provider_key)
                                effective = active.effective_settings()
                                provider_controls[provider_key] = {}
                                with ui.column().classes("w-full gap-3") as section:
                                    hints = active.settings_hints()
                                    for setting in active.settings_fields:
                                        provider_controls[provider_key][setting.key] = field_row(
                                            setting.label, setting.key, setting.kind,
                                            hints.get(setting.key, setting.hint),
                                            current=effective.get(setting.key, ""))
                                    if active.sync_label:
                                        with ui.row().classes(
                                                "w-full items-center gap-3"):
                                            sync_btn = ui.button(
                                                active.sync_label,
                                                icon="sync") \
                                                .props("flat dense no-caps") \
                                                .mark("set-vault-sync")
                                            sync_status = ui.label("").classes(
                                                "text-xs").mark(
                                                    "set-vault-sync-status")
                                            with sync_btn:
                                                ui.tooltip(
                                                    "Run the provider's sync action; "
                                                    "a setup check follows")

                                        def on_vault_sync(_e=None,
                                                          sync_btn=sync_btn,
                                                          sync_status=sync_status,
                                                          active=active) -> None:
                                            if secret_store.provider_key(db) != active.key:
                                                ui.notify(
                                                    "Save the selected provider before syncing",
                                                    type="warning")
                                                return
                                            sync_subject = ("Vault" if
                                                active.sync_label == "Sync vault"
                                                else active.sync_label or "provider")
                                            sync_btn.disable()
                                            sync_status.set_text(
                                                f"Syncing {sync_subject.lower()}…") \
                                                .classes("text-xs text-amber-300")

                                            def apply_sync(outcome) -> None:
                                                try:
                                                    with client:
                                                        sync_btn.enable()
                                                        if outcome.get("state") == "ok":
                                                            stamp = datetime.now().strftime("%H:%M:%S")
                                                            sync_status.set_text(
                                                                f"{sync_subject} synced {stamp}") \
                                                                .classes("text-xs text-emerald-400")
                                                        else:
                                                            sync_status.set_text(
                                                                f"{sync_subject} sync failed: "
                                                                f"{outcome.get('error')}") \
                                                                .classes("text-xs text-rose-400")
                                                except Exception:
                                                    pass

                                            def schedule_sync(outcome) -> None:
                                                loop.call_soon_threadsafe(apply_sync, outcome)

                                            request_sync(db, on_sync=schedule_sync,
                                                         on_recheck=None)

                                        sync_btn.on("click", on_vault_sync)
                                section.bind_visibility_from(
                                    controls["credential_provider"], "value",
                                    value=provider_key)

                    with ui.card().classes("w-full"):
                        ui.label("Task credential names").classes("text-subtitle1")
                        ui.label(
                            "Copy the names for the selected provider. Yily names "
                            "are derived from each task's exact service and user."
                        ).classes("text-xs text-slate-400")
                        with ui.column().classes("w-full gap-2") as yily_names_panel:
                            yily_provider = secret_store.provider(db, "yily")
                            for task in db.list_tasks():
                                try:
                                    names = yily_provider.task_variable_names(
                                        task["service"], task["user"])
                                except secret_store.CredentialProviderError:
                                    ui.label(
                                        f"#{task['id']} task identity cannot be "
                                        "represented by Yily names").classes(
                                            "text-rose-400 text-sm")
                                    continue
                                with ui.expansion(
                                        f"#{task['id']} · {task['service']} / "
                                        f"{task['user'] or '—'}"):
                                    for field_name, variable_name in names.items():
                                        ui.input(
                                            label=field_name.upper(),
                                            value=variable_name) \
                                            .props("readonly dense") \
                                            .classes("w-full") \
                                            .mark(f"set-yily-name-{task['id']}-{field_name}")
                        yily_names_panel.bind_visibility_from(
                            controls["credential_provider"], "value",
                            value="yily")

                    with ui.card().classes("w-full"):
                        ui.label("Delivery").classes("text-subtitle1")
                        with ui.column().classes("w-full gap-4"):
                            k, label, kind, hint = _field_spec(
                                "download_dir")
                            controls["download_dir"] = field_row(
                                label, k, kind, hint)
                    tab_save_row("vault")

            # ---- Catalog & Git -------------------------------------------
            # The switch is read + saved directly (not a FIELDS entry;
            # absent row = on, the D3 default); the URL is the FIELDS
            # optional_text entry (empty = the built-in official-repo
            # URL). The Contribute repo is the Git PR target for the
            # recipe editor's Contribute / Push.
            with ui.tab_panel("catalog").classes("p-0"):
                with ui.column().classes("w-full gap-6"):
                    with ui.card().classes("w-full"):
                        ui.label("Recipe catalog").classes(
                            "text-subtitle1")
                        with ui.column().classes("w-full gap-4"):
                            with ui.row().classes(
                                "w-full items-start gap-3"):
                                ui.label("Enable catalog").classes(
                                    "w-48 shrink-0 pt-3")
                                with ui.column().classes("gap-1"):
                                    catalog_switch = ui.switch(
                                        value=catalog.catalog_enabled(
                                            db)) \
                                        .mark(
                                            "set-recipe_catalog_enabled")
                                    ui.label("Discover and install "
                                             "community recipes from the "
                                             "official recipes repo.") \
                                        .classes("text-xs text-slate-400")
                            k, label, kind, hint = _field_spec(
                                "recipe_catalog_url")
                            controls["recipe_catalog_url"] = field_row(
                                label, k, kind, hint)
                            k, label, kind, hint = _field_spec(
                                "recipe_contribute_repo")
                            controls["recipe_contribute_repo"] = \
                                field_row(label, k, kind, hint)
                    tab_save_row("catalog")

            # ---- Display & System ------------------------------------------
            with ui.tab_panel("system").classes("p-0"):
                with ui.column().classes("w-full gap-6"):
                    with ui.card().classes("w-full"):
                        ui.label("AI assistance").classes(
                            "text-subtitle1")
                        with ui.column().classes("w-full gap-4"):
                            for key in ("llm_url", "llm_model",
                                        "llm_timeout_seconds", "llm_key_source",
                                        "llm_vision_enabled"):
                                k, label, kind, hint = _field_spec(key)
                                controls[key] = field_row(
                                    label, k, kind, hint,
                                    current=config.llm_setting_value(db, k))

                    with ui.card().classes("w-full"):
                        ui.label("Display").classes("text-subtitle1")
                        with ui.column().classes("w-full gap-4"):
                            for key in ("display_start",):
                                k, label, kind, hint = _field_spec(key)
                                controls[key] = field_row(
                                    label, k, kind, hint)

                    with ui.card().classes("w-full"):
                        ui.label("Security").classes("text-subtitle1")
                        ui.label(
                            f"Change the login password (minimum "
                            f"{MIN_PASSWORD_LENGTH} characters).").classes(
                            "text-slate-400 text-sm mb-2")
                        with ui.row().classes("items-end gap-2"):
                            password_input = ui.input(
                                label="New password") \
                                .props("type=password") \
                                .classes("w-64") \
                                .mark("set-password-new")
                            confirm_input = ui.input(
                                label="Repeat password") \
                                .props("type=password") \
                                .classes("w-64") \
                                .mark("set-password-confirm")
                            password_btn = ui.button(icon="vpn_key") \
                                .mark("set-save-password")
                            with password_btn:
                                ui.tooltip("Change password")

                        def on_password(_e=None) -> None:
                            new = str(password_input.value or "")
                            confirm = str(confirm_input.value or "")
                            if len(new) < MIN_PASSWORD_LENGTH:
                                ui.notify(
                                    f"Password must be at least "
                                    f"{MIN_PASSWORD_LENGTH} characters.",
                                    type="negative")
                                return
                            if new != confirm:
                                ui.notify(
                                    "The two password fields must "
                                    "match.", type="negative")
                                return
                            set_password_hash(db, hash_password(new))
                            rotate_session_secret(db)
                            ui.context.client.request.session.clear()
                            password_input.value = ""
                            confirm_input.value = ""
                            ui.notify("Password updated; sign in again",
                                      type="positive")
                            ui.navigate.to("/login?error=password_updated")

                        password_btn.on("click", on_password)
                    tab_save_row("system")
