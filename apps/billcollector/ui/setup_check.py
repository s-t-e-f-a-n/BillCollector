# -*- coding: utf-8 -*-
"""The aggregated setup check (re-plan C4, O4).

The "what is wrong" answer for an upgraded install: the wizard
auto-completes on those, so the readiness check lives in the shared
header's **System** pill (``layout.build_layout``) and runs
system-wide (all tasks). The checks mirror the run preflight, bounded
and soft - one vault status check for all tasks (whose result is
passed into the O1 ``vault_item_check`` helper: one item search per
task, match state only, never credential values), the per-task recipe
presence (the effective path, auto-only: a manual task needs no
recipe), the login-block state, and the catalog reachability (the same
bounded index fetch the wizard uses). The state words returned by
:func:`run_setup_check` are consumed by the panel renderers below and
by :func:`system_check_summary` for the header pill.

Extracted from ``dashboard.py`` so ``layout.py`` can offer the check
without importing the dashboard page (import-cycle safety).
"""

import os
from pathlib import Path

from nicegui import ui

from .. import catalog, config
from ..config import resolve_recipe_path
from ..db import Database
from ..vault import (
    VaultAPIError,
    bitwarden_api_check_status,
    vault_item_check,
)
from vault_transport import VaultTransportError


def run_setup_check(db: Database, service: str = "All",
                    status: str = "All") -> dict:
    """Compute the setup check result (O4).

    Runs in a worker thread from the UI (the network calls must not
    block the event loop). The effective vault (url, host) pair is
    exported into the process environment for the check only and
    restored afterwards (the onboarding "Check vault items" pattern).
    Every failure degrades into a state word - the check never raises.
    Returns ``{"vault", "catalog", "tasks"}``: the vault state, the
    catalog state, and one row per task in the filtered set (the same
    filters build_rows uses)."""
    tasks = [t for t in db.list_tasks()
             if (service == "All" or t["service"] == service)
             and (status == "All" or t["status"] == status)]

    api_url, api_host = config.vault_settings(db)
    vault_state = "not configured"
    checked_status = None
    if api_url:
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
        if ok and state == "unlocked":
            vault_state = "unlocked"
            checked_status = (ok, state)
        elif ok and state == "locked":
            vault_state = "locked"
        else:
            vault_state = "unreachable"

    catalog_url = catalog.catalog_url(db)
    if catalog_url is None:
        catalog_state = {"state": "disabled", "count": None, "error": None}
    else:
        entries, error, _fetched_at, _stale = \
            catalog.fetch_index_full(catalog_url)
        if error is None:
            catalog_state = {"state": "ok", "count": len(entries),
                             "error": None}
        else:
            catalog_state = {"state": "unavailable", "count": None,
                             "error": error}

    rows = []
    for t in tasks:
        if checked_status is not None:
            check = vault_item_check(api_url, t["service"], t["user"],
                                     status=checked_status)
            item_state = check["state"]
            match_count = check["match_count"]
        else:
            item_state = vault_state
            match_count = None
        if (t["mode"] or "auto") == "manual":
            recipe_state = "manual"
        else:
            recipe_state = ("present"
                            if Path(
                                resolve_recipe_path(
                                    t["recipe_file"],
                                    t["service"])).exists()
                            else "missing")
        if t["login_locked"]:
            login_state = "blocked"
        elif t["login_pending_run_id"] is not None:
            login_state = "pending"
        else:
            login_state = "ok"
        rows.append({
            "id": t["id"],
            "service": t["service"],
            "user": t["user"],
            "task": f"{t['service']} / {t['user'] or '—'}",
            "vault": item_state,
            "match_count": match_count,
            "recipe": recipe_state,
            "login": login_state,
        })
    return {"vault": vault_state, "catalog": catalog_state, "tasks": rows}


def setup_vault_line(vault_state: str) -> tuple[str, str]:
    """The panel's vault line: (text, css color class)."""
    if vault_state == "unlocked":
        return "Vault: reachable and unlocked", "text-green-400"
    if vault_state == "locked":
        return "Vault: locked — unlock it in Vaultwarden", "text-amber-300"
    if vault_state == "unreachable":
        return ("Vault: unreachable — the status check failed",
                "text-red-400")
    return "Vault: no API URL configured — set it in Settings", \
        "text-red-400"


def setup_catalog_line(catalog_state: dict) -> tuple[str, str]:
    """The panel's catalog line: (text, css color class)."""
    if catalog_state["state"] == "ok":
        return (f"Catalog: reachable — {catalog_state['count']} recipes",
                "text-green-400")
    if catalog_state["state"] == "disabled":
        return "Catalog: disabled in Settings", "text-slate-400"
    return (f"Catalog: unavailable ({catalog_state['error']})",
            "text-red-400")


def setup_vault_cell(row: dict) -> tuple[str, str]:
    """One task's vault-item cell: (text, css color class).

    The same actionable words the wizard's Tasks step uses (O1) - the
    match state only, never credential values."""
    state = row["vault"]
    if state == "ok":
        return "vault item OK", "text-green-400"
    if state in ("missing", "multiple"):
        item_name = f"{row['service']} {row['user'] or ''}".strip()
        if state == "missing":
            return (f"no vault item: create one named exactly "
                    f"'{item_name}'", "text-amber-300")
        return (f"{row['match_count']} vault items match '{item_name}': "
                "rename so exactly one exists", "text-amber-300")
    if state == "locked":
        return "vault locked: unlock it in Vaultwarden", "text-amber-300"
    if state == "unreachable":
        return ("vault unreachable: check the URL in Settings",
                "text-red-400")
    return "vault not configured (Settings)", "text-red-400"


def setup_recipe_cell(row: dict) -> tuple[str, str]:
    """One task's recipe cell: (text, css color class). Auto-only: a
    manual task runs without a recipe (the same rule as the
    missing-recipe warning)."""
    if row["recipe"] == "present":
        return "recipe present", "text-green-400"
    if row["recipe"] == "manual":
        return "manual task: no recipe needed", "text-slate-400"
    return "recipe missing", "text-amber-300"


def setup_login_cell(row: dict) -> tuple[str, str]:
    """One task's login-block cell: (text, css color class)."""
    if row["login"] == "blocked":
        return "login blocked", "text-red-400"
    if row["login"] == "pending":
        return "login pending", "text-amber-300"
    return "login ok", "text-green-400"


def system_check_summary(result: dict) -> tuple[str, str]:
    """The header pill's summary for a check result: (label, hue).

    ``(label, hue)`` with ``hue`` one of ``"green"`` / ``"amber"`` (the
    :func:`theme.pill` hue names). Zero issues -> ``("System OK",
    "green")``; otherwise ``("N issue(s)", "amber")``. The issue count
    is: one for an unhealthy vault (anything but ``unlocked`` - that
    already explains every per-task vault row), one for an
    ``unavailable`` catalog (a disabled catalog is not an issue), and
    per task one for a missing recipe and one for a blocked login; a
    per-task vault ``missing``/``multiple`` counts only while the vault
    is unlocked (otherwise the vault-level issue covers it). A pending
    login is transient and not counted."""
    issues = 0
    if result["vault"] != "unlocked":
        issues += 1
    if result["catalog"]["state"] == "unavailable":
        issues += 1
    for row in result["tasks"]:
        if row["recipe"] == "missing":
            issues += 1
        if row["login"] == "blocked":
            issues += 1
        if (row["vault"] in ("missing", "multiple")
                and result["vault"] == "unlocked"):
            issues += 1
    if issues == 0:
        return "System OK", "green"
    return (f"{issues} issue" if issues == 1 else f"{issues} issues",
            "amber")


def render_setup_result(result: dict):
    """The setup check result dialog (O4): the vault line, the catalog
    line, and one row per task (vault item / recipe / login-block
    cells; a no-tasks state when there are no tasks at all). Returns
    the dialog - the caller keeps it to close the previous panel
    before the next check (one dialog at a time)."""
    with ui.dialog() as dialog:
        dialog.open()
        with ui.column().classes("w-[640px] gap-2"):
            ui.label("Check setup").classes("text-h6")
            vault_text, vault_css = setup_vault_line(result["vault"])
            ui.label(vault_text).classes(f"m-2 {vault_css}") \
                .mark("setup-vault")
            catalog_text, catalog_css = setup_catalog_line(
                result["catalog"])
            ui.label(catalog_text).classes(f"m-2 {catalog_css}") \
                .mark("setup-catalog")
            with ui.column().classes("w-full gap-1"):
                if not result["tasks"]:
                    ui.label("No tasks") \
                        .classes("text-slate-400").mark("setup-no-tasks")
                for row in result["tasks"]:
                    with ui.row().classes("w-full items-center gap-3"):
                        ui.label(f"#{row['id']} · {row['task']}") \
                            .classes("w-52")
                        item_text, item_css = setup_vault_cell(row)
                        ui.label(item_text).classes(
                            f"w-80 text-sm {item_css}") \
                            .mark(f"setup-vault-{row['id']}")
                        recipe_text, recipe_css = setup_recipe_cell(row)
                        ui.label(recipe_text).classes(
                            f"text-sm {recipe_css}") \
                            .mark(f"setup-recipe-{row['id']}")
                        login_text, login_css = setup_login_cell(row)
                        ui.label(login_text).classes(
                            f"text-sm {login_css}") \
                            .mark(f"setup-login-{row['id']}")
    return dialog
