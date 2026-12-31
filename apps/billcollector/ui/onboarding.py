# -*- coding: utf-8 -*-
"""First-start onboarding wizard (M4 chunk C2, decision 2).

The ``/onboarding`` page walks a new operator through the four setup
steps that remain after the password was set on ``/login``:

- **Vault** - the vault API URL (+ optional host override) with a
  **Check** button (the same DNS vetting + status check the run preflight
  makes) and **Save** (the Settings keys ``vault_api_url`` /
  ``vault_api_host``; empty is allowed = environment fallback). Skipping
  is allowed but flagged: while no URL resolves, task runs fail at the
  vault preflight.
- **Tasks** - the imported task list with per-task enable toggles (each
  change goes through ``db.update_task`` + ``scheduler.sync_task``), an
  **Import from INI** button (re-runs ``import_ini`` with ``force=True``:
  only (service, user) pairs missing from the table are added), a
  **Check vault items** action (one vault status check + one item search
  per task, via ``vault_item_check``; each row shows its readiness state
  ``ok`` / ``missing`` / ``multiple`` / ``locked`` / ``unreachable`` with
  actionable text - match state only, never credential values), and a
  **New task** form (recipe file + profile dir derived as in the INI
  import, plus the dashboard dialog's **Mode** (``auto``/``manual``) and
  **Start URL** fields - O9 parity: the Start URL shows only in manual
  mode, and the missing-recipe warning is auto-only, because a manual
  task runs without a recipe).
  The recipe catalog index is fetched once per page load (a bounded
  10 s fetch in a worker thread): an auto-mode task whose recipe file is
  missing offers a catalog **Install** (the full ``catalog.install``
  gate, writing to the overlay-aware path) when the index lists its
  service, else a manual-mode hint ("no catalog recipe for <service> -
  create it as a manual task (Mode = manual, Start URL) or author a
  recipe") - O2. Manual-mode tasks get neither (their recipe is not
  required, the same auto-only rule as the missing-recipe warning). A
    disabled or unreachable catalog degrades soft: the local rows always
    render (the D3 hard guarantee). Rows update in place (NFR-3): adding
    or importing a task appends its row, a catalog install refreshes
    only that row's recipe cell, and a vault-item check refreshes each
    row's readiness label - the task box is never cleared and rebuilt.
- **First run** (O3) - pick one of the enabled tasks (default: the first
   enabled) and **Run now** (the same enqueue path the dashboard's row
   button uses, ``orchestrator.start_run``). The run is watched live on
   its session page (``/runs/<run id>``), a paused run means the portal
   needs the operator's help via the session page's Copilot view, and a
   finished run puts the collected document on the Downloads page. The
   runner creates the Run row itself (after the display claim), so the
   session-page link appears once that row exists (a bounded poll; the
   wizard never blocks on it). **Skip and run later** moves on without a
   run, so the wizard stays fully skippable.
- **Finish** - a summary and **Finish onboarding** (writes
   ``onboarding_done=1`` and navigates to the dashboard).

While the wizard is active the auth middleware redirects every
authenticated request except ``/onboarding`` to it (M4 C2, decision 1);
serve startup auto-completes it for upgraded installs, so the page is
normally only seen on a fresh first start.
"""

import asyncio
import os
import time

from fastapi import Request
from nicegui import ui

from .. import catalog, config
from .. import secrets as secret_store
from .. import vault as _vault
from ..db import Database
from ..orchestrator import Orchestrator
from ..scheduler import TaskScheduler
from ..vault import VaultAPIError
from vault_transport import VaultTransportError, pinned_api_url

from . import setup_check
from .auth import is_onboarding_active, require_auth
from .catalog_review import open_review
from .layout import build_layout
from .tasks import DEFAULT_CRON, _valid_cron
from .theme import ACTION_ICONS

_LEGACY_STATUS = _vault.bitwarden_api_check_status
_LEGACY_ITEM = _vault.vault_item_check
_LEGACY_PIN = pinned_api_url
bitwarden_api_check_status = _LEGACY_STATUS
vault_item_check = _LEGACY_ITEM
VAULT_MAX_ATTEMPTS = _vault.VAULT_MAX_ATTEMPTS
VAULT_RETRY_BACKOFF = _vault.VAULT_RETRY_BACKOFF


def _legacy_status_check(api_url, api_host):
    saved = {name: os.environ.get(name) for name in ("BW_API_URL", "BW_API_HOST")}
    os.environ["BW_API_URL"] = api_url
    os.environ["BW_API_HOST"] = api_host
    try:
        return bitwarden_api_check_status(api_url)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _legacy_connection_check(api_url, api_host):
    saved = {name: os.environ.get(name) for name in ("BW_API_URL", "BW_API_HOST")}
    os.environ["BW_API_URL"] = api_url
    os.environ["BW_API_HOST"] = api_host
    try:
        pinned_api_url(api_url, VAULT_MAX_ATTEMPTS, VAULT_RETRY_BACKOFF)
        return bitwarden_api_check_status(api_url)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

# O3 (First run step): the runner creates the Run row itself, after the
# display claim, so the session-page link waits for the row with a
# bounded poll (the wizard never blocks on it).
RUN_ROW_WAIT = 30.0
RUN_ROW_POLL = 0.5


def register_onboarding(db: Database, orchestrator: Orchestrator,
                        scheduler: TaskScheduler) -> None:
    """Register the onboarding wizard (``/onboarding``)."""

    @ui.page("/onboarding", title="Onboarding")
    async def onboarding_page(request: Request) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        build_layout(active="", daemon_running=scheduler.scheduler.running)

        ui.label("Onboarding").classes("text-h6")

        if not is_onboarding_active(db):
            ui.label("Onboarding is already complete.").mark("onb-done")
            ui.button("Go to the dashboard", icon="dashboard",
                      on_click=lambda: ui.navigate.to("/")).mark("onb-goto")
            return

        ui.label(
            "Set up BillCollector: a credential provider, your tasks, an optional "
            "first run, and a final check. You can skip a step and fix "
            "it later in Settings."
        ).classes("text-slate-400")

        selected_provider = secret_store.provider(db)

        # The recipe catalog index (O2): fetched once per page load in a
        # worker thread (the bounded 10 s fetch must not block the event
        # loop), so the Tasks step can offer a catalog Install for a
        # task whose recipe file is missing. A disabled catalog (url
        # None) or a failed fetch degrades soft: the local task rows
        # always render (the D3 hard guarantee).
        url = catalog.catalog_url(db)
        entries: list[dict] = []
        cat_error: str | None = None
        fetched_at: str | None = None
        if url is not None:
            entries, cat_error, fetched_at, _stale = await asyncio.to_thread(
                catalog.fetch_index_full, url)
        by_key = {str(e["service"]): e for e in entries}

        stepper = ui.stepper() \
            .classes("w-full").props("padding='8px' header-nav")
        with stepper:
            # ---- Step 1: Credential provider ----------------------
            with ui.step("Vault", "Credential provider"):
                provider_select = ui.select(
                    options=secret_store.provider_choices(),
                    value=selected_provider.key,
                    label="Credential provider") \
                    .classes("w-96").mark("onb-credential-provider")
                ui.label("Credential provider settings") \
                    .classes("text-subtitle1")
                ui.label(
                    "One credential provider is used by all tasks. "
                    "Task service and user identities stay unchanged. "
                    "Before switching, check that every enabled task is ready "
                    "in the selected provider; Vaultwarden settings stay saved "
                    "so you can switch back."
                ).classes("text-slate-400")
                provider_inputs: dict[str, dict] = {}
                for provider_key in secret_store.provider_choices():
                    active = secret_store.provider(db, provider_key)
                    effective = active.effective_settings()
                    provider_inputs[provider_key] = {}
                    with ui.column().classes("w-full gap-2") as section:
                        provider_hints = active.settings_hints()
                        for setting in active.settings_fields:
                            legacy_mark = {
                                "vault_api_url": "onb-vault-url",
                                "vault_api_host": "onb-vault-host",
                            }.get(setting.key)
                            setting_input = ui.input(
                                label=setting.label,
                                value=effective.get(setting.key, "")) \
                                .classes("w-96").mark(
                                    legacy_mark or f"onb-provider-{setting.key}")
                            provider_inputs[provider_key][setting.key] = setting_input
                            hint = provider_hints.get(setting.key, setting.hint)
                            if hint:
                                ui.label(hint).classes("text-xs text-slate-400")
                    section.bind_visibility_from(
                        provider_select, "value", value=provider_key)
                provider_warning = ui.label(
                    "Credential provider settings are incomplete. Runs may "
                    "fail until the provider is configured; you can continue "
                    "and fix this later in Settings."
                ).classes("text-amber-200 text-sm").mark("onb-vault-warning")

                def refresh_warning() -> None:
                    active = secret_store.provider(db, str(provider_select.value))
                    provider_warning.visible = not active.configured()

                refresh_warning()

                with ui.row().classes("gap-2"):
                    check_btn = ui.button("Check", icon="link") \
                        .mark("onb-vault-check")
                    save_btn = ui.button("Save", icon="save") \
                        .mark("onb-vault-save")

                def on_check(_e=None) -> None:
                    provider = secret_store.provider(db, str(provider_select.value))
                    values = {key: str(control.value or "").strip()
                              for key, control in
                              provider_inputs[provider.key].items()}
                    if any(not values.get(key)
                           for key in provider.required_settings):
                        ui.notify(provider.check_prompt, type="negative")
                        return
                    legacy_check = (pinned_api_url is not _LEGACY_PIN
                                    or bitwarden_api_check_status is not _LEGACY_STATUS)
                    try:
                        if legacy_check:
                            result = _legacy_connection_check(
                                values.get("vault_api_url", ""),
                                values.get("vault_api_host", ""))
                            ok, status = secret_store.canonical_status(
                                result, legacy_unlocked=True)
                        else:
                            ok, status = secret_store.canonical_status(
                                provider.check_connection(values))
                    except (secret_store.CredentialProviderError, VaultAPIError,
                            VaultTransportError) as exc:
                        message = (str(exc) if provider.key == "vaultwarden"
                                   else f"{provider.label} check failed: {exc}")
                        ui.notify(message, type="negative")
                        return
                    if not ok:
                        ui.notify("Vault check failed: the status endpoint did "
                                  "not answer" if provider.key == "vaultwarden"
                                  else f"{provider.label} check failed",
                                  type="negative")
                        return
                    if status == "ready":
                        ui.notify("Vault reachable and unlocked"
                                  if provider.key == "vaultwarden"
                                  else f"{provider.label} reachable and ready",
                                  type="positive")
                    else:
                        ui.notify("Vault reachable but locked: unlock the "
                                  "vault in Vaultwarden"
                                  if provider.key == "vaultwarden" else
                                  f"{provider.label} is locked; check the provider",
                                  type="warning")

                def on_provider_save(_e=None) -> None:
                    provider_key = str(provider_select.value)
                    provider = secret_store.provider(db, provider_key)
                    values = {key: str(control.value or "").strip()
                              for key, control in provider_inputs[provider_key].items()}
                    provider.save_settings(values)
                    db.set_setting("credential_provider", provider_key)
                    setup_check.mark_stale()
                    refresh_warning()
                    ui.notify("Vault settings saved"
                              if provider.key == "vaultwarden"
                              else "Credential provider settings saved",
                              type="positive")

                check_btn.on("click", on_check)
                save_btn.on("click", on_provider_save)

                with ui.stepper_navigation().classes("items-center"):
                    continue_btn = ui.button("Continue",
                                             icon="arrow_forward") \
                        .mark("onb-continue-vault")

                def on_continue_vault(_e=None) -> None:
                    """Move to the tasks step (the vault is optional)."""
                    stepper.value = "Tasks"

                continue_btn.on("click", on_continue_vault)

            # ---- Step 2: Tasks --------------------------------------------
            with ui.step("Tasks", "Tasks"):
                ui.label("Tasks").classes("text-subtitle1")
                ui.label(
                    "Import the tasks from your INI file or create one "
                    "manually, then enable the tasks the daemon should "
                    "run on schedule."
                ).classes("text-slate-400")
                if url is not None:
                    if cat_error is None:
                        state_text = (
                            f"Catalog: {len(entries)} recipes — "
                            f"updated {fetched_at[:10]}")
                    elif entries:
                        state_text = (
                            f"Catalog: {len(entries)} recipes "
                            f"(stale cache — {cat_error})")
                    else:
                        state_text = f"Catalog unavailable ({cat_error})"
                    ui.label(state_text).classes(
                        "text-slate-400 text-sm") \
                        .mark("onb-catalog-state")
                tasks_box = ui.column().classes("w-full gap-1")
                # Vault-item readiness per task (O1): set by "Check vault
                # items" (one status check + one item search per task).
                # The states carry the match state only, never credential
                # values (the vault_item_check contract).
                readiness = {}
                # NFR-3 (row-scoped updates): the live task rows, keyed
                # by task id. render_tasks() reconciles this registry -
                # appending a row for a new task, dropping the row of a
                # vanished one, and refreshing the readiness labels of
                # the remaining rows - instead of clearing and rebuilding
                # the whole box.
                task_rows: dict = {}
                no_tasks_label = None

                def readiness_text(task, check):
                    """Actionable label text + color class for one state."""
                    state = check["state"]
                    active_provider = secret_store.provider(
                        db, str(provider_select.value))
                    if state == "ok":
                        if active_provider.key == "vaultwarden":
                            return "vault item OK", "text-emerald-400"
                        return "credentials ready", "text-emerald-400"
                    if state == "missing":
                        if active_provider.key == "vaultwarden":
                            item_name = (f"{task['service']} "
                                         f"{task['user'] or ''}").strip()
                            return (f"no vault item: create one named "
                                    f"exactly '{item_name}'",
                                    "text-amber-300")
                        missing = ", ".join(check.get("missing", []))
                        return (f"credentials missing in {active_provider.label}"
                                + (f": {missing}" if missing else ""),
                                "text-amber-300")
                    if state == "invalid":
                        invalid = ", ".join(check.get("invalid", []))
                        return ("invalid required values"
                                + (f": {invalid}" if invalid else ""),
                                "text-rose-400")
                    if state == "multiple":
                        if active_provider.key == "vaultwarden":
                            item_name = (f"{task['service']} "
                                         f"{task['user'] or ''}").strip()
                            return (f"{check['match_count']} vault items "
                                    f"match '{item_name}': rename so exactly "
                                    "one exists", "text-amber-300")
                        return (f"{check['match_count']} credential records "
                                f"match in {active_provider.label}",
                                "text-amber-300")
                    if state == "locked":
                        if active_provider.key == "vaultwarden":
                            return ("vault locked: unlock it in Vaultwarden",
                                    "text-amber-300")
                        return (f"{active_provider.label} is locked",
                                "text-amber-300")
                    if active_provider.key == "vaultwarden":
                        return ("vault unreachable: fix the URL in the "
                                "Vault step", "text-rose-400")
                    return (f"{active_provider.label} unreachable: "
                            "check provider settings in the Credentials step",
                            "text-rose-400")

                def refresh_recipe_cell(task, row) -> None:
                    """Rebuild one row's recipe cell in place (NFR-3):
                    the recipe name with its (missing) marker, and - for
                    an auto-mode task whose recipe is missing - either
                    the catalog Install offer or the manual-mode hint.
                    Manual-mode tasks run without a recipe (the session
                    is the authoring path), so the O2 install/hint is
                    auto-only (the same rule as the missing-recipe
                    warning in on_add_task)."""
                    row["recipe"].clear()
                    with row["recipe"]:
                        recipe = config.recipe_path_for(task["service"])
                        ui.label(
                            recipe.name
                            + ("" if recipe.exists() else " (missing)")
                        ).classes("text-slate-400")
                        if not recipe.exists() \
                                and (task["mode"] or "auto") != "manual":
                            entry = by_key.get(
                                task["service"].lower().replace(" ", "_"))
                            if entry is not None:
                                # O2: the catalog lists this service -
                                # offer the shared diff review; once the
                                # reviewed file exists only this row's recipe
                                # cell is refreshed (NFR-3).
                                async def on_install(
                                        _e=None, entry=entry, task=task) -> None:
                                    def installed() -> None:
                                        ui.notify("Recipe installed from the catalog",
                                                  type="positive")
                                        fresh = db.get_task(task["id"])
                                        live = task_rows.get(task["id"])
                                        if fresh is not None and live is not None:
                                            refresh_recipe_cell(fresh, live)

                                    prefix = f"onb-install-{task['id']}"
                                    await open_review(
                                        db, entry, [task], installed,
                                        confirm_marker=f"{prefix}-confirm",
                                        cancel_marker=f"{prefix}-cancel",
                                        diff_marker=f"{prefix}-diff",
                                        message_marker=f"{prefix}-message")
                                install_btn = ui.button(
                                    "Install",
                                    icon="download") \
                                    .props("flat dense") \
                                    .classes("text-xs") \
                                    .mark(
                                        f"onb-install-{task['id']}")
                                install_btn.on("click", on_install)
                            elif url is not None:
                                # O2: the index lists no entry (a
                                # successful fetch), or the fetch itself
                                # failed - the manual-mode hint is the
                                # actionable fallback (the D3 hard
                                # guarantee: the local rows always render).
                                hint_prefix = (
                                    f"no catalog recipe for "
                                    f"{task['service']}: "
                                    if cat_error is None
                                    else
                                    "catalog unavailable: ")
                                ui.label(
                                    hint_prefix
                                    + "create it as a manual "
                                    "task (Mode = manual, "
                                    "Start URL) or author a "
                                    "recipe"
                                ).classes(
                                    "text-xs text-slate-400"
                                ).mark(
                                    f"onb-recipe-hint-{task['id']}")

                def refresh_readiness(task, row) -> None:
                    """Refresh one row's vault-readiness label in place
                    (NFR-3: the row - and the box - is never rebuilt)."""
                    check = readiness.get(task["id"])
                    if check is None:
                        text, css = ("vault: not checked",
                                     "text-slate-400")
                    else:
                        text, css = readiness_text(task, check)
                    row["readiness"].set_text(text)
                    row["readiness"].classes(replace=f"w-72 text-sm {css}")

                def on_provider_changed(_e=None) -> None:
                    readiness.clear()
                    refresh_warning()
                    for task in db.list_tasks():
                        row = task_rows.get(task["id"])
                        if row is not None:
                            refresh_readiness(task, row)

                provider_select.on_value_change(on_provider_changed)

                def make_task_row(task) -> None:
                    """Build one task row inside tasks_box and register
                    its widgets (NFR-3: afterwards the row is only ever
                    updated in place, never rebuilt)."""
                    with tasks_box:
                        with ui.row().classes(
                                "w-full items-center gap-3") as row_el:
                            ui.label(
                                f"#{task['id']} · {task['service']} / "
                                f"{task['user'] or '—'}"
                            ).classes("w-56")
                            ui.label(task["cron"] or "—") \
                                .classes("w-32 text-slate-400")
                            row = {
                                "row": row_el,
                                "recipe": ui.column().classes("w-64 gap-0"),
                                "readiness": ui.label("vault: not checked")
                                    .classes("w-72 text-sm text-slate-400")
                                    .mark(f"onb-readiness-{task['id']}"),
                            }
                            task_rows[task["id"]] = row
                            refresh_recipe_cell(task, row)
                            refresh_readiness(task, row)
                            toggle = ui.switch(
                                value=bool(task["enabled"])) \
                                .mark(f"onb-toggle-{task['id']}")

                            def on_toggle(
                                    _e=None, task_id=task["id"],
                                    toggle=toggle) -> None:
                                fresh = db.get_task(task_id)
                                if fresh is None:
                                    return
                                enabled = int(bool(toggle.value))
                                db.update_task(task_id, enabled=enabled)
                                scheduler.sync_task(task_id)
                                # The page has no pill: mark the cached
                                # check stale (the next page load
                                # re-checks the network parts).
                                setup_check.mark_stale()
                                state = ("enabled"
                                         if enabled else "disabled")
                                ui.notify(
                                    f"Task {fresh['service']} / "
                                    f"{fresh['user'] or '—'} {state}",
                                    type="positive")

                            toggle.on_value_change(on_toggle)

                def render_tasks() -> None:
                    """Reconcile the task rows in place (NFR-3): a new
                    task appends its row, a vanished task drops its row,
                    and the readiness labels of the remaining rows are
                    refreshed - without clearing and rebuilding the
                    whole box."""
                    nonlocal no_tasks_label
                    tasks = db.list_tasks()
                    live = {t["id"] for t in tasks}
                    for gone_id in list(task_rows):
                        if gone_id not in live:
                            task_rows.pop(gone_id)["row"].delete()
                    for task in tasks:
                        if task["id"] not in task_rows:
                            make_task_row(task)
                        else:
                            refresh_readiness(task, task_rows[task["id"]])
                    if tasks:
                        if no_tasks_label is not None:
                            no_tasks_label.delete()
                            no_tasks_label = None
                    elif no_tasks_label is None:
                        with tasks_box:
                            no_tasks_label = ui.label(
                                "No tasks yet: import from INI or add one "
                                "below."
                            ).classes("text-slate-400") \
                                .mark("onb-no-tasks")

                render_tasks()

                with ui.row().classes("gap-2"):
                    import_btn = ui.button("Import from INI",
                                           icon="upload_file") \
                        .mark("onb-import-ini")
                    check_all_btn = ui.button(
                        "Check vault items" if selected_provider.key == "vaultwarden"
                        else "Check credentials", icon="fact_check") \
                        .mark("onb-check-all")

                def on_import(_e=None) -> None:
                    """Re-import the INI: only pairs missing from the Task
                    table are added (the duplicate guard still applies),
                    including ones the user deleted (M4 C2, decision 2)."""
                    created = db.import_ini(force=True)
                    setup_check.mark_stale()
                    render_tasks()
                    ui.notify(
                        f"INI import: {created} task(s) added (existing "
                        "tasks left untouched)", type="positive")

                import_btn.on("click", on_import)

                def on_check_all(_e=None) -> None:
                    """Check each task through the selected provider."""
                    tasks = db.list_tasks()
                    if not tasks:
                        ui.notify("No tasks to check", type="warning")
                        return
                    provider = secret_store.provider(db, str(provider_select.value))
                    if not provider.configured():
                        ui.notify(
                            "No vault API URL configured: complete the Vault step first"
                            if provider.key == "vaultwarden" else
                            "Credential provider is not configured: complete this step first",
                            type="warning")
                        return
                    legacy_check = (bitwarden_api_check_status is not _LEGACY_STATUS
                                    or vault_item_check is not _LEGACY_ITEM)
                    legacy_url, legacy_host = (config.vault_settings(db)
                                               if legacy_check else (None, None))
                    try:
                        if legacy_check:
                            result = _legacy_status_check(legacy_url, legacy_host)
                            ok, state = secret_store.canonical_status(
                                result, legacy_unlocked=True)
                        else:
                            ok, state = secret_store.canonical_status(
                                provider.check_status())
                    except (secret_store.CredentialProviderError, VaultAPIError,
                            VaultTransportError):
                        ok, state = False, None
                    if not ok or state != "ready":
                        for task in tasks:
                            readiness[task["id"]] = {
                                "state": "locked" if state == "locked"
                                else "unreachable",
                                "match_count": None}
                        render_tasks()
                        if state == "locked" and provider.key == "vaultwarden":
                            message = "Vault locked: unlock it in Vaultwarden and check again"
                        elif state == "locked":
                            message = f"{provider.label} is locked; unlock it and check again"
                        elif provider.key == "vaultwarden":
                            message = "Vault unreachable: the status check failed"
                        else:
                            message = f"{provider.label} status check failed"
                        ui.notify(message, type="warning")
                        return
                    for task in tasks:
                        try:
                            if legacy_check:
                                readiness[task["id"]] = vault_item_check(
                                    legacy_url, task["service"], task["user"],
                                    status=secret_store.vaultwarden_legacy_status(
                                        (ok, state)))
                            else:
                                readiness[task["id"]] = provider.task_readiness(
                                    task["service"], task["user"], status=(ok, state))
                        except (secret_store.CredentialProviderError, VaultAPIError,
                                VaultTransportError):
                            readiness[task["id"]] = {
                                "state": "unreachable", "match_count": None}
                    render_tasks()
                    checks = [readiness[task["id"]] for task in tasks]
                    counts = {}
                    for check in checks:
                        counts[check["state"]] = \
                            counts.get(check["state"], 0) + 1
                    summary = ", ".join(
                        f"{n} {state}"
                        for state, n in sorted(counts.items()))
                    ui.notify(
                        f"{'Vault' if provider.key == 'vaultwarden' else provider.label} check: {summary}",
                        type="positive"
                        if counts == {"ok": len(tasks)} else "warning")

                check_all_btn.on("click", on_check_all)

                with ui.column().classes("w-full gap-2"):
                    ui.label("New task").classes("text-subtitle1")
                    with ui.row().classes("items-end gap-2"):
                        service_input = ui.input(label="Service") \
                            .classes("w-40").mark("onb-task-service")
                        user_input = ui.input(label="User") \
                            .classes("w-40").mark("onb-task-user")
                        cron_input = ui.input(label="Cron",
                                              value=DEFAULT_CRON) \
                            .classes("w-40").mark("onb-task-cron")
                        # O9: parity with the dashboard dialog's Mode +
                        # Start URL fields (the recipe label parity is
                        # covered by the per-task recipe cell above).
                        mode_select = ui.select(
                            ["auto", "manual"], value="auto",
                            label="Mode") \
                            .classes("w-24").mark("onb-task-mode")
                        start_url_input = ui.input(
                            label="Start URL (optional)") \
                            .classes("w-48") \
                            .mark("onb-task-start-url")
                        enabled_switch = ui.switch("Enabled") \
                            .mark("onb-task-enabled")
                        add_btn = ui.button("Add task", icon="add") \
                            .mark("onb-add-task")

                def update_manual_fields(_e=None) -> None:
                    """The Start URL only applies to manual mode (parity
                    with the dashboard dialog's update_manual_fields)."""
                    start_url_input.set_visibility(
                        (mode_select.value or "auto") == "manual")

                mode_select.on_value_change(update_manual_fields)
                update_manual_fields()

                def on_add_task(_e=None) -> None:
                    service = str(service_input.value or "").strip()
                    user_ = str(user_input.value or "").strip()
                    cron = str(cron_input.value or "").strip() or DEFAULT_CRON
                    mode = (mode_select.value or "auto").strip()
                    start_url = (start_url_input.value or "").strip() \
                        or None
                    if not service:
                        ui.notify("Service is required", type="negative")
                        return
                    if not _valid_cron(cron):
                        ui.notify(f"Invalid cron expression: {cron!r}",
                                  type="negative")
                        return
                    if db.get_task_by_service_user(service, user_) is not None:
                        ui.notify(
                            f"Task {service} / {user_ or '—'} already "
                            "exists", type="warning")
                        return
                    # recipe_file left NULL: the runner resolves the
                    # overlay-aware path at run time.
                    new_id = db.create_task(
                        service, user_,
                        enabled=bool(enabled_switch.value), cron=cron,
                        profile_dir=str(
                            config.profile_dir_for(service, user_)),
                        mode=mode, start_url=start_url)
                    scheduler.sync_task(new_id)
                    # The page has no pill: mark the cached check stale
                    # (the next page load re-checks the network parts).
                    setup_check.mark_stale()
                    service_input.value = ""
                    user_input.value = ""
                    start_url_input.value = ""
                    render_tasks()
                    ui.notify(f"Task {service} / {user_ or '—'} added",
                              type="positive")
                    recipe = config.recipe_path_for(service)
                    # Manual tasks run without a recipe (the session is
                    # the authoring path), so the missing-recipe warning
                    # is auto-only (parity with the dashboard dialog).
                    if mode != "manual" and not recipe.exists():
                        ui.notify(
                            f"Recipe file {recipe.name} is missing: the "
                            "run will fail until a recipe exists",
                            type="warning")

                add_btn.on("click", on_add_task)

                with ui.stepper_navigation().classes("items-center"):
                    back_btn = ui.button("Back", icon="arrow_back") \
                        .props("flat").mark("onb-back-tasks")
                    continue_btn = ui.button("Continue",
                                             icon="arrow_forward") \
                        .mark("onb-continue-tasks")

                def on_back_tasks(_e=None) -> None:
                    stepper.value = "Vault"

                def on_continue_tasks(_e=None) -> None:
                    stepper.value = "First run"

                back_btn.on("click", on_back_tasks)
                continue_btn.on("click", on_continue_tasks)

            # ---- Step 3: First run ----------------------------------------
            with ui.step("First run", "First run"):
                ui.label("First run").classes("text-subtitle1")
                ui.label(
                    "Pick an enabled task and run it now, or skip this "
                    "step and run later from the dashboard."
                ).classes("text-slate-400")
                first_run_box = ui.column().classes("w-full gap-2")
                # O3 state across re-renders: the picker select, the
                # status label, the row the session-page link joins, and
                # whether a run was started from the step (a started run
                # keeps its status and link across step navigations).
                run_state = {"select": None, "status": None, "row": None,
                             "started": False}

                async def on_run_now(_e=None) -> None:
                    """Run now (O3): the same enqueue path the dashboard's
                    row button uses (D3.2, ``orchestrator.start_run``;
                    the claim inside stays the double-start guard). The
                    runner creates the Run row itself (after the display
                    claim), so the live-session link is added once that
                    row exists (bounded poll - the wizard never blocks
                    on it)."""
                    sel = run_state["select"]
                    if sel is None or not sel.value:
                        ui.notify("No enabled task to run",
                                  type="warning")
                        return
                    label = str(sel.value)
                    task = next(
                        (t for t in db.list_tasks()
                         if t["enabled"] and
                         f"{t['service']} / {t['user'] or '—'}" == label),
                        None)
                    if task is None:
                        ui.notify(
                            "Task not found: it changed in the Tasks "
                            "step", type="warning")
                        return
                    run_state["started"] = True
                    status = run_state["status"]
                    status.text = "Starting the run..."
                    started = await orchestrator.start_run(task["id"])
                    if not started:
                        run_state["started"] = False
                        status.text = ""
                        ui.notify("Not started: the task is already "
                                  "running or waiting", type="warning")
                        return
                    ui.notify("Run enqueued", type="positive")
                    run_id = None
                    deadline = time.monotonic() + RUN_ROW_WAIT
                    while run_id is None:
                        runs = [r for r in db.list_runs(task["id"])
                                if r["result"] is None]
                        if runs:
                            run_id = runs[0]["id"]
                        elif time.monotonic() < deadline:
                            await asyncio.sleep(RUN_ROW_POLL)
                        else:
                            break
                    if run_id is None:
                        status.text = (
                            "Run started: open it from the dashboard's "
                            "run row once the session page exists")
                        return
                    status.text = ""
                    with run_state["row"]:
                        ui.link(
                            f"Open the live session page (/runs/{run_id})",
                            f"/runs/{run_id}") \
                            .classes("text-sky-400") \
                            .mark("onb-run-link")

                def render_first_run() -> None:
                    """The task picker + what-to-expect + Run now (O3).
                    Rebuilt on every arrival at the step: the Tasks step
                    may have changed the enabled set since the page
                    load."""
                    first_run_box.clear()
                    with first_run_box:
                        enabled = [t for t in db.list_tasks()
                                   if t["enabled"]]
                        if not enabled:
                            ui.label(
                                "No enabled tasks: enable one in the "
                                "Tasks step, or skip this step and run "
                                "later on the dashboard."
                            ).classes("text-amber-300 text-sm") \
                                .mark("onb-run-none")
                        else:
                            # Default: the first enabled task (the plan's
                            # "pick an enabled task (default: first
                            # enabled)").
                            run_state["select"] = ui.select(
                                [f"{t['service']} / {t['user'] or '—'}"
                                 for t in enabled],
                                value=(f"{enabled[0]['service']} / "
                                       f"{enabled[0]['user'] or '—'}"),
                                label="Task to run") \
                                .classes("w-96") \
                                .mark("onb-run-task")
                        ui.label(
                            "What to expect: the run is watched live on "
                            "its session page (/runs/<run id>). A paused "
                            "run means the portal needs your help - the "
                            "session page's Copilot view shows the page "
                            "and the available actions. On success the "
                            "collected document lands on the Downloads "
                            "page."
                        ).classes("text-slate-400 text-sm") \
                            .mark("onb-run-expect")
                        with ui.row().classes("items-center gap-3") \
                                as run_row:
                            run_btn = ui.button("Run now",
                                                icon=ACTION_ICONS["run"]) \
                                .mark("onb-run-now")
                            if not enabled:
                                run_btn.disable()
                            run_state["status"] = ui.label("") \
                                .classes("text-sm text-slate-400") \
                                .mark("onb-run-status")
                        run_state["row"] = run_row
                        run_btn.on("click", on_run_now)

                render_first_run()

                def on_step_change(e) -> None:
                    """Arriving at the step re-renders the picker with a
                    fresh enabled set (the Tasks step's toggles land in
                    the DB); a run started from the step keeps its
                    status and link across the navigation."""
                    if e.value == "First run" and not run_state["started"]:
                        render_first_run()

                stepper.on_value_change(on_step_change)

                with ui.stepper_navigation().classes("items-center"):
                    back_btn = ui.button("Back", icon="arrow_back") \
                        .props("flat").mark("onb-back-first-run")
                    skip_btn = ui.button("Skip and run later",
                                         icon="skip_next") \
                        .mark("onb-skip-run")

                def on_back_first_run(_e=None) -> None:
                    stepper.value = "Tasks"

                def on_skip_run(_e=None) -> None:
                    stepper.value = "Finish"

                back_btn.on("click", on_back_first_run)
                skip_btn.on("click", on_skip_run)

            # ---- Step 4: Finish -------------------------------------------
            with ui.step("Finish", "Finish"):
                ui.label("Finish").classes("text-subtitle1")

                tasks = db.list_tasks()
                enabled = sum(1 for t in tasks if t["enabled"])
                missing = sum(
                    1 for t in tasks
                    if not config.recipe_path_for(t["service"]).exists())
                if selected_provider.key == "vaultwarden":
                    vault_state = selected_provider.effective_settings().get(
                        "vault_api_url", "")
                    vault_note = vault_state or (
                        "not configured (runs will fail at the vault preflight)")
                    provider_note = f"Vault API URL: {vault_note}."
                else:
                    provider_note = (f"Credential provider: {selected_provider.label}"
                                     + ("" if selected_provider.configured()
                                        else " (not configured)") + ".")
                ui.label(
                    f"{len(tasks)} task(s), {enabled} enabled, "
                    f"{missing} with a missing recipe file. "
                    f"{provider_note}"
                ).classes("text-sm").mark("onb-summary")
                ui.label(
                    "After finishing you can change everything in "
                    "Settings (the ntfy topic, the deep-link base URL, the "
                    "vault API) and on the dashboard (per-task cron and "
                    "enabled)."
                ).classes("text-slate-400 text-sm")
                with ui.stepper_navigation().classes("items-center"):
                    back_btn = ui.button("Back", icon="arrow_back") \
                        .props("flat").mark("onb-back-finish")
                    finish_btn = ui.button("Finish onboarding",
                                           icon="done") \
                        .mark("onb-finish")

                def on_back_finish(_e=None) -> None:
                    stepper.value = "First run"

                def on_finish(_e=None) -> None:
                    db.set_setting("onboarding_done", "1")
                    ui.navigate.to("/")

                back_btn.on("click", on_back_finish)
                finish_btn.on("click", on_finish)
