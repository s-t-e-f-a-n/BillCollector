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
from ..db import Database
from ..orchestrator import Orchestrator
from ..scheduler import TaskScheduler
from ..vault import (
    VAULT_MAX_ATTEMPTS,
    VAULT_RETRY_BACKOFF,
    VaultAPIError,
    bitwarden_api_check_status,
    vault_item_check,
)
from vault_transport import VaultTransportError, pinned_api_url

from . import setup_check
from .auth import is_onboarding_active, require_auth
from .layout import build_layout
from .tasks import DEFAULT_CRON, _valid_cron
from .theme import ACTION_ICONS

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
            "Set up BillCollector: the vault, your tasks, an optional "
            "first run, and a final check. You can skip a step and fix "
            "it later in Settings."
        ).classes("text-slate-400")

        effective_url, effective_host = config.vault_settings(db)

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
            # ---- Step 1: Vault --------------------------------------------
            with ui.step("Vault", "Vault"):
                provider_input = ui.select(
                    {"vaultwarden": "Vaultwarden", "yily": "Yily"},
                    label="Secrets provider",
                    value=config.secrets_provider(db),
                ).classes("w-96").mark("onb-secrets-provider")
                ui.label(
                    "Vaultwarden remains the default. Yily is optional and "
                    "uses a read-only personal access token."
                ).classes("text-slate-400")
                vault_fields = ui.column().classes("w-full gap-3")
                with vault_fields:
                    ui.label("Vaultwarden (bw serve) API").classes(
                        "text-subtitle1")
                    ui.label(
                        "The local vault API the runs read their portal "
                        "credentials from (must be a local http:// URL)."
                    ).classes("text-slate-400")
                    vault_url_input = ui.input(
                        label="Vault API URL", value=effective_url) \
                        .classes("w-96").mark("onb-vault-url")
                    vault_host_input = ui.input(
                        label="Vault API host (optional)",
                        value=effective_host) \
                        .classes("w-96").mark("onb-vault-host")
                    vault_warning = ui.label(
                        "No vault API URL (neither saved nor in the "
                        "environment): task runs will fail at the vault "
                        "preflight until you set one. You can continue and "
                        "fix it later in Settings."
                    ).classes("text-amber-200 text-sm") \
                        .mark("onb-vault-warning")

                yily_url, yily_environment = config.yily_settings(db)
                yily_fields = ui.column().classes("w-full gap-3")
                with yily_fields:
                    ui.label("Yily connection").classes("text-subtitle1")
                    yily_url_input = ui.input(
                        label="Yily server URL", value=yily_url) \
                        .classes("w-96").mark("onb-yily-url")
                    yily_environment_input = ui.input(
                        label="Yily environment ID", value=yily_environment) \
                        .classes("w-96").mark("onb-yily-environment")
                    ui.label(
                        "Read token: " + ("configured in apps/.env"
                                          if config.yily_token()
                                          else "not configured in apps/.env")
                    ).classes("text-xs text-slate-400") \
                        .mark("onb-yily-token-status")
                    yily_warning = ui.label(
                        "Set YILY_READ_TOKEN in the host-side apps/.env "
                        "file. The token is not stored in BillCollector's "
                        "database or sent to the browser."
                    ).classes("text-amber-200 text-sm") \
                        .mark("onb-yily-warning")

                vault_fields.bind_visibility_from(
                    provider_input, "value", value="vaultwarden")
                yily_fields.bind_visibility_from(
                    provider_input, "value", value="yily")

                def refresh_warning() -> None:
                    if provider_input.value == "yily":
                        yily_warning.visible = not bool(
                            str(yily_url_input.value or "").strip()
                            and str(yily_environment_input.value or "").strip()
                            and config.yily_token())
                    else:
                        vault_warning.visible = \
                            not str(vault_url_input.value or "").strip()

                refresh_warning()

                with ui.row().classes("gap-2"):
                    check_btn = ui.button("Check", icon="link") \
                        .mark("onb-vault-check")
                    save_btn = ui.button("Save", icon="save") \
                        .mark("onb-vault-save")

                def on_check(_e=None) -> None:
                    """DNS vetting + status check of the entered values.

                    The entered pair is exported into the process
                    environment for the duration of the check only (the
                    transport reads BW_API_HOST from the environment);
                    the previous values are restored afterwards, so
                    unsaved values never leak into later runs."""
                    if provider_input.value == "yily":
                        async def check_yily() -> None:
                            try:
                                await asyncio.to_thread(
                                    secret_store.check_yily_connection,
                                    str(yily_url_input.value or "").strip(),
                                    str(yily_environment_input.value or "")
                                    .strip(), config.yily_token())
                            except VaultAPIError as exc:
                                ui.notify(str(exc), type="negative")
                                return
                            ui.notify("Yily reachable and authorized",
                                      type="positive")

                        asyncio.create_task(check_yily())
                        return
                    api_url = str(vault_url_input.value or "").strip()
                    if not api_url:
                        ui.notify("Enter a vault API URL to check",
                                  type="negative")
                        return
                    saved_env = {name: os.environ.get(name)
                                 for name in ("BW_API_URL", "BW_API_HOST")}
                    os.environ["BW_API_URL"] = api_url
                    os.environ["BW_API_HOST"] = \
                        str(vault_host_input.value or "").strip()
                    try:
                        pinned_api_url(api_url, VAULT_MAX_ATTEMPTS,
                                       VAULT_RETRY_BACKOFF)
                        ok, status = bitwarden_api_check_status(api_url)
                    except (VaultTransportError, VaultAPIError) as exc:
                        ui.notify(str(exc), type="negative")
                        return
                    finally:
                        for name, value in saved_env.items():
                            if value is None:
                                os.environ.pop(name, None)
                            else:
                                os.environ[name] = value
                    if not ok:
                        ui.notify(
                            "Vault check failed: the status endpoint did "
                            "not answer", type="negative")
                        return
                    if status == "unlocked":
                        ui.notify("Vault reachable and unlocked",
                                  type="positive")
                    else:
                        ui.notify("Vault reachable but locked: unlock the "
                                  "vault in Vaultwarden", type="warning")

                def on_vault_save(_e=None) -> None:
                    db.set_setting("secrets_provider", provider_input.value)
                    db.set_setting("vault_api_url",
                                   str(vault_url_input.value or "").strip())
                    db.set_setting("vault_api_host",
                                   str(vault_host_input.value or "").strip())
                    db.set_setting("yily_api_url",
                                   str(yily_url_input.value or "").strip())
                    db.set_setting("yily_environment_id",
                                   str(yily_environment_input.value or "")
                                   .strip())
                    refresh_warning()
                    ui.notify("Secrets provider settings saved",
                              type="positive")

                check_btn.on("click", on_check)
                save_btn.on("click", on_vault_save)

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
                    item_name = (
                        f"{task['service']} {task['user'] or ''}".strip())
                    state = check["state"]
                    if state == "ok":
                        return ("Yily credentials OK" if
                                secret_store.provider(db) == "yily"
                                else "vault item OK", "text-emerald-400")
                    if state == "missing":
                        if secret_store.provider(db) == "yily":
                            missing = ", ".join(check.get(
                                "missing_names", ()))
                            return (f"missing Yily variable(s): {missing}",
                                    "text-amber-300")
                        return (f"no vault item: create one named exactly "
                                f"'{item_name}'", "text-amber-300")
                    if state == "multiple":
                        return (f"{check['match_count']} vault items match "
                                f"'{item_name}': rename so exactly one "
                                "exists", "text-amber-300")
                    if state == "locked":
                        return ("vault locked: unlock it in Vaultwarden",
                                "text-amber-300")
                    return ("Yily unreachable: check the connection settings"
                            if secret_store.provider(db) == "yily" else
                            "vault unreachable: fix the URL in the Vault "
                            "step", "text-rose-400")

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
                                # offer the full install gate in a worker
                                # thread; once the file exists only this
                                # row's recipe cell is refreshed (NFR-3).
                                async def on_install(
                                        _e=None,
                                        entry=entry) -> None:
                                    ok, error = await asyncio.to_thread(
                                        catalog.install, db, entry)
                                    if ok:
                                        ui.notify(
                                            "Recipe installed from the "
                                            "catalog"
                                            + (f" ({error})"
                                               if error else ""),
                                            type="warning"
                                            if error else "positive")
                                        fresh = db.get_task(task["id"])
                                        live = task_rows.get(task["id"])
                                        if fresh is not None \
                                                and live is not None:
                                            refresh_recipe_cell(fresh,
                                                                live)
                                    else:
                                        ui.notify(
                                            (error or "install "
                                             "failed").split("\n")[0],
                                            type="negative")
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
                    check_all_btn = ui.button("Check credential items",
                                              icon="fact_check") \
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
                    """Check the vault item of every task (O1): one vault
                    status check for all tasks, then one item search per
                    task (vault_item_check; match state only, no
                    credential values). Fails soft: every error state is
                    reported per row and never blocks the wizard."""
                    tasks = db.list_tasks()
                    if not tasks:
                        ui.notify("No tasks to check", type="warning")
                        return
                    provider = secret_store.provider(db)
                    provider_name = ("Vault" if provider == "vaultwarden"
                                     else "Yily")
                    if not secret_store.configured(db):
                        ui.notify(
                            "No vault API URL configured" if provider ==
                            "vaultwarden" else
                            "Yily connection settings are incomplete",
                            type="warning")
                        return
                    if provider == "vaultwarden":
                        api_url, api_host = config.vault_settings(db)
                        saved_env = {name: os.environ.get(name)
                                     for name in ("BW_API_URL", "BW_API_HOST")}
                        os.environ["BW_API_URL"] = api_url
                        os.environ["BW_API_HOST"] = api_host
                        try:
                            try:
                                ok, state = bitwarden_api_check_status(api_url)
                            except (VaultTransportError, VaultAPIError):
                                ok, state = False, None
                        finally:
                            for name, value in saved_env.items():
                                if value is None:
                                    os.environ.pop(name, None)
                                else:
                                    os.environ[name] = value
                    else:
                        api_url = None
                        ok, state = secret_store.status(db)
                    if not ok or (provider == "vaultwarden"
                                  and state == "locked"):
                        for task in tasks:
                            readiness[task["id"]] = {
                                "state": "locked" if provider == "vaultwarden"
                                and state == "locked"
                                else "unreachable",
                                "match_count": None}
                        render_tasks()
                        ui.notify(
                            "Vault locked: unlock it in Vaultwarden and "
                            "check again" if provider == "vaultwarden"
                            and state == "locked" else
                            f"{provider_name} unreachable: the status "
                            "check failed",
                            type="warning")
                        return
                    for task in tasks:
                        if provider == "vaultwarden":
                            readiness[task["id"]] = vault_item_check(
                                api_url, task["service"], task["user"],
                                status=(ok, state))
                        else:
                            readiness[task["id"]] = secret_store.task_check(
                                db, task["service"], task["user"],
                                status=(ok, state))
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
                        f"{provider_name} check: {summary}",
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
                provider = secret_store.provider(db)
                if provider == "yily":
                    provider_url, provider_env = config.yily_settings(db)
                    provider_note = (f"{provider_url} / {provider_env}"
                                     if provider_url and provider_env else
                                     "not configured (runs will fail at "
                                     "the Yily preflight)")
                else:
                    provider_url, _host = config.vault_settings(db)
                    provider_note = provider_url or (
                        "not configured (runs will fail at the vault "
                        "preflight)")
                ui.label(
                    f"{len(tasks)} task(s), {enabled} enabled, "
                    f"{missing} with a missing recipe file. "
                    f"{provider.title()} settings: {provider_note}."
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
