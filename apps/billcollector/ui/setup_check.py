# -*- coding: utf-8 -*-
"""The aggregated setup check (re-plan C4, O4).

The "what is wrong" answer for an upgraded install: the wizard
auto-completes on those, so the readiness check lives in the shared
header's **System** pill (``layout.build_layout``) and runs
system-wide (all tasks). The checks mirror the run preflight, bounded
and soft - one selected-provider status check for all tasks (whose result
feeds per-task readiness checks: state only, never credential values),
the per-task recipe
presence (the effective path, auto-only: a manual task needs no
recipe), the login-block state, and the catalog reachability (the same
bounded index fetch the wizard uses). The state words returned by
:func:`run_setup_check` are consumed by the panel renderers below and
by :func:`system_check_summary` for the header pill.

Extracted from ``dashboard.py`` so ``layout.py`` can offer the check
without importing the dashboard page (import-cycle safety).

Hybrid update model (dashboard UI round 2, D2b): the header pill
always shows *fresh local state + last known network state*. The
process-wide module state below (the UI runs in the daemon process, so
one cache serves all pages/clients) holds the last completed network
check (``result``), its monotonic timestamp (``checked_at``), its
wall-clock timestamp (``checked_at_wall``, the panel's "Checked
HH:MM:SS" line), the ``dirty`` flag, and the ``in_flight`` flag,
guarded by ``lock`` (state transitions and cache reads only - never
held during network I/O, so skip-if-busy and ``local_refresh`` are
never blocked by a check). Provider adapters serialize any process
state needed for their operations.

- :func:`local_refresh` recomputes the per-task rows from the current
  DB/fs merged with the cached network state - no network, and
  ``None`` while there is no cache yet.
- :func:`request_recheck` runs one bounded network pass in a worker
  thread (``deadline = now + CHECK_DEADLINE_SECONDS``).
- :func:`request_sync` invokes the selected provider's optional sync action
  in a worker thread (bounded by ``SYNC_DEADLINE_SECONDS``) and, on success,
  requests one setup re-check.

Network passes happen only for specific reasons (the trigger matrix):
page load only when the cache is empty, dirty, or older than
``STALE_AFTER`` seconds; settings saved; a task created/updated; a
pill click (always); and external changes (vault unlock/lock, catalog
publish, disk-edited recipe) at the next page load via the TTL.
Guarantees: at most one pass in flight, nothing is ever queued (a
request while one is in flight only marks the cache dirty), the event
loop is never blocked (worker thread), no call awaits the network, and
every pass returns within roughly ``CHECK_DEADLINE_SECONDS``.
"""

import os
import threading
import time
from datetime import datetime
from pathlib import Path

from nicegui import ui

from .. import catalog, config as _config, secrets as secret_store
from .. import vault as _vault
from ..config import resolve_recipe_path
from ..db import Database
from vault_transport import VaultTransportError

_LEGACY_STATUS = _vault.bitwarden_api_check_status
_LEGACY_ITEM = _vault.vault_item_check
_LEGACY_SYNC = _vault.sync_vault
bitwarden_api_check_status = _LEGACY_STATUS
vault_item_check = _LEGACY_ITEM
sync_vault = _LEGACY_SYNC


def _status_with_legacy(provider, db, deadline):
    if bitwarden_api_check_status is not _LEGACY_STATUS:
        api_url, _ = _config.vault_settings(db)
        if deadline is None:
            result = bitwarden_api_check_status(api_url)
        else:
            result = bitwarden_api_check_status(api_url, deadline=deadline)
        return secret_store.canonical_status(result, legacy_unlocked=True)
    return secret_store.canonical_status(provider.check_status(deadline=deadline))


def _readiness_with_legacy(provider, db, service, user, status, deadline):
    if vault_item_check is not _LEGACY_ITEM:
        api_url, _ = _config.vault_settings(db)
        status = secret_store.vaultwarden_legacy_status(status)
        if deadline is None:
            return vault_item_check(api_url, service, user, status=status)
        return vault_item_check(api_url, service, user, status=status,
                                deadline=deadline)
    return provider.task_readiness(service, user, status=status,
                                   deadline=deadline)


def _sync_with_legacy(provider, db, deadline):
    if sync_vault is _LEGACY_SYNC:
        return provider.sync(deadline=deadline)
    api_url, api_host = _config.vault_settings(db)
    saved = {name: os.environ.get(name) for name in ("BW_API_URL", "BW_API_HOST")}
    os.environ["BW_API_URL"] = api_url
    os.environ["BW_API_HOST"] = api_host
    try:
        return sync_vault(api_url, deadline=deadline)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

# Hybrid update model state (process-wide; see the module docstring).
# ``result``: the last completed network check (the
# :func:`run_setup_check` shape) or ``None``; ``checked_at``: its
# monotonic timestamp; ``checked_at_wall``: its wall-clock timestamp
# (the panel's "Checked HH:MM:SS" line); ``dirty``: a trigger fired
# while a pass was in flight (or the last pass errored);
# ``in_flight``: one background pass is running.
STALE_AFTER = 600
CHECK_DEADLINE_SECONDS = 20
# Worst-case sync bound: 3 attempts * 10 s timeout under the standard
# retry policy (vault.py), plus the retry backoffs.
SYNC_DEADLINE_SECONDS = 35

result: dict | None = None
checked_at: float | None = None
checked_at_wall: datetime | None = None
dirty = False
in_flight = False
# One "Sync vault" action is running (skip-if-busy, mirrors the check
# protocol; shared by the System panel and the Settings Vault card).
sync_in_flight = False
lock = threading.Lock()


def _deadline_passed(deadline: float | None) -> bool:
    """True when the setup-check deadline (monotonic seconds) has passed;
    ``None`` is unbounded (today's behavior)."""
    return deadline is not None and time.monotonic() >= deadline


def run_setup_check(db: Database, service: str = "All",
                    status: str = "All",
                    deadline: float | None = None) -> dict:
    """Compute the setup check result (O4).

    Runs in a worker thread from the UI (the network calls must not
    block the event loop). Provider configuration and transport stay
    inside the selected adapter.
    Every failure degrades into a state word - the check never raises.
    Returns ``{"vault", "catalog", "tasks"}``: the vault state, the
    catalog state, and one row per task in the filtered set (the same
    filters build_rows uses).

    ``deadline`` (monotonic seconds, optional) bounds the network parts:
    each network call is gated on the deadline, and a call whose budget
    is already spent is skipped - the affected part degrades to its
    failure state word (the vault reads ``"unreachable"``, the catalog
    ``"unavailable (check timed out)"``, the item rows inherit the vault
    state) while the local parts (task set, recipe presence, login-block)
    are always computed. The default ``None`` keeps the unbounded
    behavior of the run preflight."""
    tasks = [t for t in db.list_tasks()
             if (service == "All" or t["service"] == service)
             and (status == "All" or t["status"] == status)]

    selected_provider = secret_store.provider(db)
    vault_state = "not configured"
    checked_status = None
    if not selected_provider.configured():
        vault_state = "not configured"
    elif _deadline_passed(deadline):
        vault_state = "unreachable"
    else:
        try:
            provider_status = _status_with_legacy(selected_provider, db, deadline)
            ok, state = provider_status
        except (secret_store.CredentialProviderError, _vault.VaultAPIError,
                VaultTransportError):
            ok, state = False, None
        if ok and state == "ready":
            vault_state = "unlocked"
            checked_status = (True, "ready")
        elif ok and state == "locked":
            vault_state = "locked"
        else:
            vault_state = "unreachable"

    catalog_url = catalog.catalog_url(db)
    if catalog_url is None:
        catalog_state = {"state": "disabled", "count": None, "error": None}
    elif _deadline_passed(deadline):
        catalog_state = {"state": "unavailable", "count": None,
                         "error": "check timed out"}
    else:
        if deadline is None:
            entries, error, _fetched_at, _stale = \
                catalog.fetch_index_full(catalog_url)
        else:
            entries, error, _fetched_at, _stale = \
                catalog.fetch_index_full(catalog_url, deadline=deadline)
        if error is None:
            catalog_state = {"state": "ok", "count": len(entries),
                             "error": None}
        else:
            catalog_state = {"state": "unavailable", "count": None,
                             "error": error}

    rows = []
    for t in tasks:
        if (checked_status is not None
                and not _deadline_passed(deadline)):
            try:
                check = _readiness_with_legacy(
                    selected_provider, db, t["service"], t["user"],
                    checked_status, deadline)
            except (secret_store.CredentialProviderError, _vault.VaultAPIError,
                    VaultTransportError):
                check = {"state": "unreachable", "match_count": None}
            item_state = check["state"]
            match_count = check["match_count"]
        else:
            item_state = vault_state
            match_count = None
        recipe_state, login_state = _local_row_fields(t)
        rows.append({
            "id": t["id"],
            "service": t["service"],
            "user": t["user"],
            "task": f"{t['service']} / {t['user'] or '—'}",
            "vault": item_state,
            "match_count": match_count,
            "missing": check.get("missing", []) if checked_status is not None else [],
            "invalid": check.get("invalid", []) if checked_status is not None else [],
            "recipe": recipe_state,
            "login": login_state,
            "provider": selected_provider.key,
            "provider_label": selected_provider.label,
        })
    return {"vault": vault_state, "provider": selected_provider.key,
            "provider_label": selected_provider.label,
            "catalog": catalog_state, "tasks": rows}


def _local_row_fields(t: dict) -> tuple[str, str]:
    """One task's local (no-network) row states: (recipe, login).

    The recipe cell follows the auto-only rule (a manual task needs no
    recipe, the same rule as the missing-recipe warning); the login
    cell maps the task's budget columns."""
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
    return recipe_state, login_state


def local_refresh(db: Database) -> dict | None:
    """Fresh local state + last known network state (no network).

    Recomputes the per-task rows from the current DB/fs (task set,
    recipe presence, login-block state) merged with the cached
    vault/catalog state; a task missing from the cache falls back to
    the vault state (the ``checked_status is None`` semantics of
    :func:`run_setup_check`). Returns ``None`` while there is no cache
    yet. Cost: one ``db.list_tasks()`` + one ``Path.exists()`` per
    task - negligible, safe to call from the event loop."""
    with lock:
        cached = result
        if cached is None:
            return None
    rows = []
    for t in db.list_tasks():
        cached_row = next(
            (r for r in cached["tasks"] if r["id"] == t["id"]), None)
        if cached_row is None:
            item_state = cached["vault"]
            match_count = None
            missing = []
            invalid = []
        else:
            item_state = cached_row["vault"]
            match_count = cached_row["match_count"]
            missing = cached_row.get("missing", [])
            invalid = cached_row.get("invalid", [])
        recipe_state, login_state = _local_row_fields(t)
        rows.append({
            "id": t["id"],
            "service": t["service"],
            "user": t["user"],
            "task": f"{t['service']} / {t['user'] or '—'}",
            "vault": item_state,
            "match_count": match_count,
            "missing": missing,
            "invalid": invalid,
            "recipe": recipe_state,
            "login": login_state,
            "provider": cached.get("provider", "vaultwarden"),
            "provider_label": cached.get("provider_label", "Vaultwarden"),
        })
    return {"vault": cached["vault"],
            "provider": cached.get("provider", "vaultwarden"),
            "provider_label": cached.get("provider_label", "Vaultwarden"),
            "catalog": cached["catalog"],
            "tasks": rows}


def request_recheck(db: Database, updater=None) -> None:
    """Start one bounded network re-check in a worker thread.

    Skip-if-busy: while a pass is in flight this only marks the cache
    dirty and returns (nothing is ever queued). Otherwise it runs
    :func:`run_setup_check` with ``deadline = now +
    CHECK_DEADLINE_SECONDS``. On completion the cache is updated (the
    result, plus both timestamps - the timestamps also on error, so
    the TTL logic never spins), the dirty flag is consumed, and
    ``updater(result)`` is called. On an unexpected error the result
    cache is left as it was, the dirty flag is set, and
    ``updater(None)`` is called so the caller can reset its display to
    neutral. The caller never blocks; ``updater`` runs in the worker
    thread and must tolerate the kicking page having unloaded (the
    cache update happens either way)."""
    global in_flight, dirty
    with lock:
        if in_flight:
            dirty = True
            return
        in_flight = True

    def _pass() -> None:
        global result, checked_at, checked_at_wall, in_flight, dirty
        error = False
        outcome = None
        try:
            outcome = run_setup_check(
                db, deadline=time.monotonic() + CHECK_DEADLINE_SECONDS)
        except Exception:
            error = True
        with lock:
            checked_at = time.monotonic()
            checked_at_wall = datetime.now()
            in_flight = False
            if error:
                dirty = True
            else:
                result = outcome
                dirty = False
        if updater is not None:
            try:
                updater(None if error else outcome)
            except Exception:
                pass

    threading.Thread(target=_pass, name="setup-check",
                      daemon=True).start()


def request_sync(db: Database, on_sync=None, on_recheck=None) -> None:
    """Start one bounded selected-provider sync in a worker thread.

    The event loop is never blocked. The worker skips when a sync is already
    in flight and delegates the request to the selected adapter with
    ``deadline = now + SYNC_DEADLINE_SECONDS``.
    Success calls ``on_sync({"state": "ok", "title"})`` and then
    requests one setup re-check (``on_recheck`` is passed through as
    the re-check's updater - ``None`` keeps the module cache update
    without a UI updater, the Settings surface); failure calls
    ``on_sync({"state": "error", "error"})`` and never re-checks (the
    last known state stays the best known state). Neither the sync nor
    the worker raises: an unexpected exception degrades to a bounded
    error. ``on_sync`` runs in the worker thread and must tolerate the
    calling page having unloaded (callers marshal their UI work onto
    the event loop)."""

    def _worker() -> None:
        global sync_in_flight
        selected_provider = secret_store.provider(db)
        if not selected_provider.configured():
            _call_on_sync(on_sync, {
                "state": "error",
                "error": ("no vault API URL configured (Settings)"
                          if selected_provider.key == "vaultwarden"
                          else "credential provider is not configured")})
            return
        if not selected_provider.sync_label:
            _call_on_sync(on_sync, {
                "state": "error",
                "error": "selected provider does not support sync"})
            return
        with lock:
            if sync_in_flight:
                _call_on_sync(on_sync, {
                    "state": "error",
                    "error": "sync already in progress"})
                return
            sync_in_flight = True
        outcome = None
        try:
            outcome = _sync_with_legacy(
                selected_provider, db, time.monotonic() + SYNC_DEADLINE_SECONDS)
        except Exception as e:
            outcome = {"state": "error",
                       "error": f"sync failed ({type(e).__name__})"}
        finally:
            with lock:
                sync_in_flight = False
        _call_on_sync(on_sync, outcome)
        if outcome.get("state") == "ok":
            request_recheck(db, updater=on_recheck)

    threading.Thread(target=_worker, name="provider-sync",
                     daemon=True).start()


def _call_on_sync(on_sync, outcome) -> None:
    """Call the ``on_sync`` callback without letting it break the
    worker (the calling page may have unloaded mid-sync)."""
    if on_sync is not None:
        try:
            on_sync(outcome)
        except Exception:
            pass


def mark_stale() -> None:
    """Mark the cache dirty without any network work.

    For triggers on pages without a pill (onboarding): the next page
    load sees ``dirty`` and re-checks the network parts."""
    global dirty
    with lock:
        dirty = True


def reset_state() -> None:
    """Test hook: clear the hybrid-model cache and flags entirely
    (including the sync flag)."""
    global result, checked_at, checked_at_wall, dirty, in_flight
    global sync_in_flight
    with lock:
        result = None
        checked_at = None
        checked_at_wall = None
        dirty = False
        in_flight = False
        sync_in_flight = False


def setup_provider_line(vault_state: str,
                        provider_label: str = "Vaultwarden") \
        -> tuple[str, str]:
    """The panel's selected credential provider line."""
    label = "Vault" if provider_label == "Vaultwarden" else provider_label
    if vault_state == "unlocked":
        if provider_label != "Vaultwarden":
            return f"{label}: reachable and ready", "text-emerald-400"
        return f"{label}: reachable and unlocked", "text-emerald-400"
    if vault_state == "locked":
        return (f"{label}: locked — unlock it in {provider_label}",
                "text-amber-300")
    if vault_state == "unreachable":
        return (f"{label}: unreachable — the status check failed",
                "text-rose-400")
    if provider_label == "Vaultwarden":
        return "Vault: no API URL configured — set it in Settings", \
            "text-rose-400"
    return f"{label}: not configured — set it in Settings", "text-rose-400"


setup_vault_line = setup_provider_line


def setup_catalog_line(catalog_state: dict) -> tuple[str, str]:
    """The panel's catalog line: (text, css color class)."""
    if catalog_state["state"] == "ok":
        return (f"Catalog: reachable — {catalog_state['count']} recipes",
                "text-emerald-400")
    if catalog_state["state"] == "disabled":
        return "Catalog: disabled in Settings", "text-slate-400"
    return (f"Catalog: unavailable ({catalog_state['error']})",
            "text-rose-400")


def setup_provider_cell(row: dict) -> tuple[str, str]:
    """One task's provider-readiness cell; never show credential values."""
    state = row["vault"]
    label = row.get("provider_label", "Vaultwarden")
    if state == "ok":
        if label == "Vaultwarden":
            return "vault item OK", "text-emerald-400"
        return "credentials ready", "text-emerald-400"
    if state in ("missing", "multiple"):
        if label == "Vaultwarden":
            item_name = f"{row['service']} {row['user'] or ''}".strip()
            if state == "missing":
                return (f"no vault item: create one named exactly "
                        f"'{item_name}'", "text-amber-300")
            return (f"{row['match_count']} vault items match '{item_name}': "
                    "rename so exactly one exists", "text-amber-300")
        if state == "missing":
            return (f"credentials missing in {label}", "text-amber-300")
        return (f"{row['match_count']} credential records match in {label}",
                "text-amber-300")
    if state == "invalid":
        fields = ", ".join(row.get("invalid", []))
        return ("invalid required values" + (f": {fields}" if fields else ""),
                "text-rose-400")
    if state == "locked":
        if label == "Vaultwarden":
            return "vault locked: unlock it in Vaultwarden", "text-amber-300"
        return f"{label} is locked", "text-amber-300"
    if state == "unreachable":
        if label == "Vaultwarden":
            return ("vault unreachable: check the URL in Settings",
                    "text-rose-400")
        return (f"{label} unreachable: check Settings",
                "text-rose-400")
    if label == "Vaultwarden":
        return "vault not configured (Settings)", "text-rose-400"
    return f"{label} not configured (Settings)", "text-rose-400"


setup_vault_cell = setup_provider_cell


def setup_recipe_cell(row: dict) -> tuple[str, str]:
    """One task's recipe cell: (text, css color class). Auto-only: a
    manual task runs without a recipe (the same rule as the
    missing-recipe warning)."""
    if row["recipe"] == "present":
        return "recipe present", "text-emerald-400"
    if row["recipe"] == "manual":
        return "manual task: no recipe needed", "text-slate-400"
    return "recipe missing", "text-amber-300"


def setup_login_cell(row: dict) -> tuple[str, str]:
    """One task's login-block cell: (text, css color class)."""
    if row["login"] == "blocked":
        return "login blocked", "text-rose-400"
    if row["login"] == "pending":
        return "login pending", "text-amber-300"
    return "login ok", "text-emerald-400"


def system_check_summary(result: dict) -> tuple[str, str]:
    """The header pill's summary for a check result: (label, hue).

    ``(label, hue)`` with ``hue`` one of ``"emerald"`` / ``"amber"``
    (the :func:`theme.pill` hue names). Zero issues -> ``("System OK",
    "emerald")``; otherwise ``("N issue(s)", "amber")``. The issue count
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
        if (row["vault"] in ("missing", "multiple", "invalid")
                and result["vault"] == "unlocked"):
            issues += 1
    if issues == 0:
        return "System OK", "emerald"
    return (f"{issues} issue" if issues == 1 else f"{issues} issues",
            "amber")


def render_setup_content(result: dict) -> None:
    """Render the setup check result content into the current slot
    (O4; round 2 D2 fix): the "Check setup" title, the last-checked
    timestamp line (``"Checked HH:MM:SS"``, the hybrid model's
    ``checked_at_wall`` - rendered when a network pass has completed),
    the vault line, the catalog line, and one row per task (vault item
    / recipe / login-block cells; a no-tasks state when there are no
    tasks at all). The persistent panel in ``layout.build_layout``
    swaps this content in place on every completed pass (on an opaque
    ``ui.card`` surface, round 3); the dialog wrapper
    :func:`render_setup_result` keeps the standalone form."""
    ui.label("Check setup").classes("text-h6")
    if checked_at_wall is not None:
        ui.label(f"Checked {checked_at_wall:%H:%M:%S}") \
            .classes("text-slate-400").mark("setup-checked-at")
    vault_text, vault_css = setup_vault_line(result["vault"])
    ui.label(vault_text).classes(f"m-2 {vault_css}") \
        .mark("setup-vault")
    catalog_text, catalog_css = setup_catalog_line(result["catalog"])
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


def render_setup_result(result: dict):
    """The setup check result dialog (O4): a standalone dialog
    wrapping :func:`render_setup_content` on an opaque ``ui.card``
    surface (round 3 - a bare column inside a dialog has no
    background). Returns the dialog."""
    with ui.dialog() as dialog, ui.card().classes("w-[640px]"):
        dialog.open()
        with ui.column().classes("w-full gap-2"):
            render_setup_content(result)
    return dialog
