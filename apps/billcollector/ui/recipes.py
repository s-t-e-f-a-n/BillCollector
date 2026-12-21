# -*- coding: utf-8 -*-
"""The per-service recipe editor page (M2 chunk D5.3).

``/recipes/<service>``: a CodeMirror YAML editor that loads the
per-service recipe file (shared by all tasks of the service - shown
explicitly with the service's task list), a read-only step-tree sidebar
(D5.1 ``parse_steps``, re-parsed on edit, a broken YAML document is
marked instead of rendered), **Validate** (inline result, run again on
save), and **Save** = validate -> ``save_recipe`` -> ``git_commit``
with the message ``recipe(<service>): <summary>`` when
``git_commit_enabled`` (the summary is the first changed service
description, else "edited via UI", locked decision 13). After a
successful save the page offers a **Run now** button per task of the
service (the D3 action, one click away).

M3 chunk S2.3 (decision 7): opened with ``?run=<run_id>`` (the
session page's **Repair recipe** link), the editor preloads the
**failure panel** from the run's ``pause_context``: the failure
screenshot (``/runfiles`` URL), the failed step (number, description,
expected locator chain, error), and the candidate rows (n, role, name,
locator type) each with a **Use** button. **Use** replaces the failed
step's locator prefix with the candidate's locator
(``apply_candidate_to_step``) and the editor reloads with the
 rewritten YAML - the operator can fine-tune, then the existing
 Validate -> Save -> git commit flow. Not applicable (the picker is
 disabled with a hint, the YAML path): a non-``step_failed`` pause
 (``wait_user``, ``download_failed``), a missing/corrupt context, a
 context without a step number, or a step the replacement does not
 apply to (no locator prefix, nested ``expect_download`` step).
 D1/D5: while the run is still ``waiting`` with its control socket
 live, each candidate row offers a **Test** button (one ``locator_test``
 request, the result rendered inline: match count + visibility), and a
 liveness line invites testing the candidates against the current page;
 for an ended run the same line states when the candidates were scanned
 (the pause context's ``deadline_at``) and that the live page may have
 changed since.

Manual task mode 3f: opened with ``?proposal=<run_id>`` (the session
page's **Review generated recipe** link), the editor preloads the
session's trained **recipe proposal** (``recipe_proposal.yaml`` in the
run's data dir, written by the session-end trainer when the capture
trace held a download event) with a banner - the editor stays fully
editable (the operator fine-tunes), and the existing Validate -> Save
-> git commit flow activates it. A missing run or a run without a
proposal file shows a hint and the current recipe instead.

C7 proposal review: on the same ``?proposal=<run_id>``, when the run's
capture trace holds a credential-fill login section (the trainer's
shared detection rule), a **protected-login panel** renders above the
proposal: the post-login success marker input (a CSS selector, or
``role:<role>:<name>``) plus an optional ``max_failures``, and a
**Train protected login** action that re-runs the session-end trainer
on the run's trace with the marker (the trace stays in the run's data
dir), writes the validated login-block proposal back to the run's
proposal file, and reloads it into the editor. Without the panel, the
preloaded proposal keeps the manual ``wait_user`` login; saving always
goes through the existing ``save_recipe`` gate.

Goto-first contract (sparring-window Step 8): the gate rejects a
service block whose first step is not a ``goto`` (the auto run opens a
blank page; the recipe is the only navigation source). When
Validate/Save fails with that contract error, the result area offers a
repair: a URL input (prefilled once with the vault item's login URI,
fetched live - the manual session's start-page source - and empty when
the vault cannot be reached) and a **Prepend goto** action that
inserts the goto step at the top of the edited document, renumbers all
steps (outer + nested, the trainer's convention), re-serializes the
editor, and re-runs the gate.

Recipe Library W5 (the pre-install preview stage): when the service
has no local recipe file and the catalog (Recipe Library W1) carries
an entry for it, the page renders the read-only **detailed view** of
the catalog recipe instead of the editor: the entry's name,
description, origin badge, version, ``updated`` and ``source`` link,
the step summary (what the recipe does, in reading order - D5.1
``parse_steps``), the trust note (the recipe runs with the task's
vault credentials - read it before installing), an **Install** action
(the full catalog gate, D4; success reloads the page into the editor)
and a **New task** deep link (``/?new_task=<service>``). The
``?proposal=`` preload is editor-only and never runs for the preview.
 A failed recipe-file fetch renders the error line above the unchanged
 missing-file editor state (the table keeps offering Install); a
 missing entry or a disabled catalog leaves the empty state untouched.

 Recipe Library W6 (the catalog card on the editor): when the service
 has a local recipe file and the catalog carries an entry for it, the
 editor page renders a small **catalog card** under the header row:
 the entry's origin badge, display version, ``updated``, ``source``
 link, and the row state against the local file (``catalog.row_state``
 - installed / update_available, the file exists in this branch). When
 ``update_available``, the card offers an **Update** action with the
 D4 overwrite confirmation (Replace runs the full catalog install gate
 in a worker thread and reloads the page, so the editor shows the
 updated file). One bounded index fetch on page load (the same
 worker-thread trade-off as the /recipes table, W4); a failed fetch, a
 missing entry, or a disabled catalog leave the editor untouched - the
 card adds to it, never replaces it.
 """

import asyncio
import json

import yaml
from fastapi import Request
from nicegui import ui

from .. import catalog, config, gitcommit
from ..control import ControlClient, ControlError
from ..db import Database
from ..login import validate_success
from ..orchestrator import Orchestrator
from ..recipes import (apply_candidate_to_step, is_goto_contract_error,
                        load_recipe, parse_steps, prepend_goto_step,
                        repair_target, save_recipe, validate_recipe)
from ..runner import MANUAL_PROPOSAL_FILENAME, MANUAL_TRACE_FILENAME
from ..trainer import train_recipe, trace_has_login_section
from ..vault import fetch_credentials
from .auth import require_auth
from .layout import build_layout
from .runfiles import runfile_url
from .session import control_sock_alive, run_state

# The truthy spellings of the git_commit_enabled setting (a TEXT value).
_TRUTHY = ("1", "true", "yes", "on")


def _commit_summary(old_data, new_data) -> str:
    """The commit summary (locked decision 13): the first changed
    service description (a new service counts as changed), else
    "edited via UI"."""
    old = {}
    if isinstance(old_data, dict):
        for s in old_data.get("services") or []:
            if isinstance(s, dict):
                old[s.get("serviceName")] = s.get("description") or ""
    if isinstance(new_data, dict):
        for s in new_data.get("services") or []:
            if not isinstance(s, dict):
                continue
            desc = s.get("description") or ""
            if old.get(s.get("serviceName")) != desc:
                return desc or "edited via UI"
    return "edited via UI"


def failure_panel_data(run) -> dict:
    """The failure panel data (M3 S2.3), parsed from
    ``Run.pause_context``: the pause's ``reason``, the failed step's
    ``step_number`` and parsed step info (description, the expected
    locator chain), the error, the screenshot's ``/runfiles`` URL, and
    the candidate rows (n, role, name, locator type + the raw
    ``locator`` dict for ``apply_candidate_to_step``).

    ``context`` is None when the column is empty or the JSON is
    corrupt (the panel renders its hint instead); the row's other
    fields degrade to None / [] so a broken context never kills the
    editor."""
    context = None
    if run is not None and run["pause_context"]:
        try:
            context = json.loads(run["pause_context"])
        except (TypeError, ValueError):
            context = None
    if not isinstance(context, dict):
        context = None
    if context is None:
        return {"context": None, "reason": None, "step_number": None,
                "step": None, "error": None, "locator_probe": None,
                "deadline_at": None, "shot_url": None, "candidates": []}
    step = context.get("step")
    shot = context.get("screenshot")
    shot_path = shot.get("path") if isinstance(shot, dict) else None
    candidates = []
    for el in context.get("elements") or []:
        if not isinstance(el, dict):
            continue
        locator = el.get("locator")
        if not isinstance(locator, dict):
            continue
        candidates.append({
            "n": el.get("n"),
            "role": el.get("role"),
            "name": el.get("name"),
            "locator_type": locator.get("locatorType"),
            "locator": locator,
        })
    return {
        "context": context,
        "reason": context.get("reason"),
        "step_number": context.get("step_number"),
        "step": step if isinstance(step, dict) else None,
        "error": context.get("error"),
        "locator_probe": context.get("locator_probe"),
        "deadline_at": context.get("deadline_at"),
        "shot_url": runfile_url(shot_path),
        "candidates": candidates,
    }


def protected_login_panel_data(run, service) -> dict:
    """The protected-login panel's visibility data (C7 proposal
    review), read from the run's capture trace.

    The panel is offered only when the run's ``capture_trace.json``
    maps to items holding a credential-fill login section (the
    trainer's shared detection rule, ``trace_has_login_section``):
    that is the case where the preloaded ``wait_user`` proposal can be
    upgraded to the phased ``login`` block. A missing or unparsable
    trace - or a trace without a login section - yields no panel
    (``{"has_login_section": False}``), never an error."""
    if run is None:
        return {"has_login_section": False}
    trace_path = config.RUN_DIR / str(run["id"]) / MANUAL_TRACE_FILENAME
    try:
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"has_login_section": False}
    return {"has_login_section": trace_has_login_section(trace, service)}


def parse_marker_input(raw):
    """The panel's success-marker input into a login marker.

    ``raw`` is the terminal-free equivalent of the helper's prompt: a
    ``role:<role>:<name>`` value yields a role + name marker, anything
    else a CSS selector. Returns ``(login, error)``: ``login`` is the
    marker dict (``{"success": {...}}``) or None, ``error`` a string
    (the empty input is an error - the Train action requires a
    marker). The parsed marker is validated with
    ``login.validate_success`` before it is returned."""
    raw = (raw or "").strip()
    if not raw:
        return None, "enter a success marker"
    if raw.lower().startswith("role:"):
        parts = raw.split(":", 2)
        if len(parts) != 3 or not parts[1].strip() or not parts[2].strip():
            return None, "the role marker needs the form role:<role>:<name>"
        success = {"role": parts[1].strip(), "name": parts[2].strip()}
    else:
        success = {"selector": raw}
    try:
        validate_success(success)
    except ValueError as error:
        return None, str(error)
    return {"success": success}, None


def _locator_text(entry) -> str:
    """One expected-locator entry of the pause context's parsed step
    (``{"locator": name, "arguments": {...}}``) as ``name(k=v, ...)`` -
    the step-tree sidebar's method format (the failure panel's expected
    locator chain, M3 S2.3)."""
    if not isinstance(entry, dict):
        return "?"
    name = entry.get("locator", "?")
    args = entry.get("arguments") or {}
    if isinstance(args, dict) and args:
        return f"{name}({', '.join(f'{k}={v}' for k, v in args.items())})"
    return name


def _locator_probe_text(probe):
    """The failure panel's diagnostic line for a failing-locator probe.

    ``{"matches": int|None, "visible": bool|None}`` yields a line only
    for the three diagnostic cases (0 matches, an ambiguous strict-mode
    match, and one hidden match); a clean single visible match or a
    failed/missing probe yields None.
    """
    if not isinstance(probe, dict):
        return None
    matches = probe.get("matches")
    if isinstance(matches, bool) or not isinstance(matches, int):
        return None
    if matches == 0:
        return "Probe: no element matches the failing locator"
    if matches == 1:
        if probe.get("visible") is False:
            return "Probe: matched element is hidden/off-screen"
        return None
    if matches > 1:
        return "Probe: ambiguous (strict mode) — disambiguate"
    return None


def _liveness_text(state: str, deadline_at) -> str:
    """The failure panel's staleness / liveness line (D5): a live run
    invites testing the candidates against the current page; an ended
    one states when the candidates were scanned (the pause context's
    ``deadline_at``) and that the live page may have changed since."""
    if state == "waiting":
        return ("Run is live — test the candidates against the current "
                "page before applying.")
    if isinstance(deadline_at, str) and deadline_at.strip():
        return (f"Candidates were scanned at {deadline_at.strip()}; the "
                "live page may have changed since — verify with a run "
                "before saving.")
    return ("The live page may have changed since the pause — verify "
            "with a run before saving.")


def control_client(sock_path: str) -> ControlClient:
    """The failure panel's control client (one short-lived connection
    per request); patched in tests (the session page's client factory
    pattern)."""
    return ControlClient(sock_path)


def send_action(sock_path: str, action: str, **args) -> dict:
    """One blocking control request for the failure panel (the
    candidate's **Test** action)."""
    return control_client(sock_path).request(action, **args)


def _vault_login_url(db: Database, service: str, tasks: list) -> str:
    """The vault item's login URI of the service's first task with a
    user (the manual session's start-page source,
    ``vault.fetch_credentials`` live), or ``""`` when it cannot be
    resolved (no such task, no vault API URL, or a vault failure - the
    repair input degrades to an empty manual entry, never an error)."""
    task = next((t for t in tasks if t["user"]), None)
    if task is None:
        return ""
    api_url, _ = config.vault_settings(db)
    if not api_url:
        return ""
    try:
        credentials = fetch_credentials(api_url, service, task["user"])
    except Exception:
        return ""
    url = credentials.get("url") if isinstance(credentials, dict) else None
    return str(url).strip() if url else ""


def _render_step(container, entry) -> None:
    """One step-tree node (and its nested children): the step line
    (graceful steps flagged) and one line per method."""
    indent = "    " * entry["depth"]
    title = f"#{entry['number'] or '?'} {entry['description'] or '—'}"
    if entry["graceful"]:
        title += " (graceful)"
    with container:
        ui.label(indent + title).classes("text-slate-300")
        for method in entry["methods"]:
            ui.label(indent + "  " + method).classes(
                "text-slate-400 text-xs font-mono")
    for child in entry["children"]:
        _render_step(container, child)


def _render_catalog_preview(db: Database, entry: dict, text: str,
                            service: str, path, tasks,
                            system_pill=None) -> None:
    """The pre-install preview stage (Recipe Library W5): the
    read-only view of the catalog recipe of a service without a local
    file - the entry's name, description, origin badge, version,
    ``updated`` and ``source`` link, the step summary (what the recipe
    does, in reading order - D5.1 ``parse_steps`` with the editor
    sidebar's renderer), the trust note, the **Install** action (the
    full catalog gate, D4; success reloads the page into the editor),
    and the **New task** deep link (``/?new_task=<service>``).
    ``system_pill`` (the layout handle) gets a local-only refresh after
    a successful install (the recipe presence changed, round 2 D2b
    trigger matrix); ``None`` skips it."""
    with ui.card().classes("w-full border border-slate-800") \
            .mark("recipe-preview"):
        with ui.row().classes("w-full items-center gap-3"):
            ui.label(f"Recipe: {service}").classes("text-h6")
            ui.label(f"{path.name} (missing)").classes("text-slate-400")
        ui.label(str(entry.get("name") or service.replace("_", " "))) \
            .classes("text-h6").mark("recipe-preview-name")
        description = str(entry.get("description") or "").strip()
        if description:
            ui.label(description).classes("text-slate-300") \
                .mark("recipe-preview-description")
        with ui.row().classes("w-full items-center gap-2"):
            origin = str(entry.get("origin") or "community")
            ui.badge(origin,
                     color="teal" if origin == "community" else "blue") \
                .mark("recipe-preview-origin")
            version = str(entry.get("version") or "")
            if version:
                ui.label(f"v{version}").classes("font-mono text-xs") \
                    .mark("recipe-preview-version")
            updated = str(entry.get("updated") or "")
            if updated:
                ui.label(f"updated {updated}").classes("text-slate-400") \
                    .mark("recipe-preview-updated")
            source = str(entry.get("source") or "").strip()
            if source:
                ui.link("source", source).classes("text-sky-400") \
                    .mark("recipe-preview-source")
        ui.label("What this recipe does:").classes("text-subtitle1")
        steps_body = ui.column().classes("w-full gap-1 text-sm") \
            .mark("recipe-preview-steps")
        with steps_body:
            try:
                steps = parse_steps(yaml.safe_load(text))
            except yaml.YAMLError:
                steps = None
            if steps:
                for step in steps:
                    _render_step(steps_body, step)
            else:
                ui.label("(the recipe file could not be parsed; the "
                         "install runs the full validation gate)") \
                    .classes("text-amber-300")
        if tasks:
            ui.label("Tasks: " + ", ".join(
                f"{t['service']} / {t['user'] or '—'}" for t in tasks
            )).classes("text-slate-400")
        vault_targets = (", ".join(
            f"{t['service']} {t['user'] or '—'}" for t in tasks)
            if tasks else service)
        ui.label(
            "Trust note: this recipe runs with the task's vault "
            f"credentials for {vault_targets} — read it before "
            "installing."
        ).classes("text-amber-300").mark("recipe-preview-trust")

        async def on_install(_e=None) -> None:
            """The preview's **Install** (D4): the full catalog install
            gate (fetch + validate + write) in a worker thread;
            success reloads the page into the editor (the file exists
            now), failure notifies with the first error line (nothing
            written)."""
            ok, error = await asyncio.to_thread(catalog.install, db, entry)
            if ok:
                # The recipe file exists now: the pill's local state
                # (recipe presence) changed (local only, no network).
                if system_pill is not None:
                    system_pill.refresh_local()
                ui.navigate.to(f"/recipes/{service}")
            else:
                ui.notify((error or "").split("\n")[0] or "install failed",
                          type="negative")

        with ui.row().classes("w-full items-center gap-2"):
            install_btn = ui.button("Install", icon="download") \
                .props("color=primary").mark("recipe-install")
            ui.link("New task", f"/?new_task={service}") \
                .classes("text-sky-400").mark("recipe-new-task")
            install_btn.on("click", on_install)


def _render_catalog_card(db: Database, entry: dict, service: str,
                         system_pill=None) -> None:
    """The catalog card on the editor (Recipe Library W6): for a
    service whose local recipe file exists and which the catalog index
    carries, a small card under the header row - the entry's origin
    badge, display version, ``updated``, ``source`` link, and the row
    state against the local file (``catalog.row_state``; the file
    exists in this branch, so only ``installed`` /
    ``update_available`` occur). When ``update_available``, an
    **Update** action asks the D4 overwrite confirmation first
    (Replace runs the full catalog install gate in a worker thread and
    reloads the page, so the editor shows the updated file; a failed
    install notifies with the first error line, nothing written). The
    card adds to the editor, never replaces it. ``system_pill`` (the
    layout handle) gets a local-only refresh after a successful update
    (round 2 D2b trigger matrix); ``None`` skips it."""
    origin = str(entry.get("origin") or "community")
    state = catalog.row_state(entry)
    with ui.card().classes("w-full border border-slate-800") \
            .mark("recipe-catalog-card"):
        ui.label("Catalog").classes("text-h6")
        with ui.row().classes("w-full items-center gap-2"):
            ui.badge(origin,
                     color="teal" if origin == "community" else "blue") \
                .mark("recipe-catalog-origin")
            version = str(entry.get("version") or "")
            if version:
                ui.label(f"v{version}").classes("font-mono text-xs") \
                    .mark("recipe-catalog-version")
            updated = str(entry.get("updated") or "")
            if updated:
                ui.label(f"updated {updated}").classes("text-slate-400") \
                    .mark("recipe-catalog-updated")
            source = str(entry.get("source") or "").strip()
            if source:
                ui.link("source", source).classes("text-sky-400") \
                    .mark("recipe-catalog-source")
            ui.label("Installed" if state == "installed"
                     else "Update available").classes("text-slate-400") \
                .mark("recipe-catalog-state")

        if state == "update_available":
            def on_update(_e=None) -> None:
                """The **Update** action (D4): the overwrite
                confirmation first (the app cannot tell an upstream
                update from a local edit - both show as a sha256
                mismatch); **Replace** then runs the full catalog
                install gate in a worker thread and reloads the page
                on success (the editor shows the updated file), a
                failure notifies with the first error line (nothing
                written)."""
                with ui.dialog() as confirm, ui.card().classes("w-96"):
                    ui.label(f"Replace the local recipe for {service}? "
                             "Local edits will be overwritten.") \
                        .classes("text-h6") \
                        .mark("recipe-catalog-update-message")
                    with ui.row().classes("w-full justify-end gap-2"):
                        ui.button("Cancel", on_click=confirm.close) \
                            .props("flat") \
                            .mark("recipe-catalog-update-cancel")
                        replace_btn = ui.button("Replace") \
                            .props("color=primary") \
                            .mark("recipe-catalog-update-confirm")

                async def do_update() -> None:
                    ok, error = await asyncio.to_thread(
                        catalog.install, db, entry)
                    if ok:
                        # The local file changed: the pill's local state
                        # (recipe presence) is refreshed (local only, no
                        # network).
                        if system_pill is not None:
                            system_pill.refresh_local()
                        ui.navigate.to(f"/recipes/{service}")
                    else:
                        ui.notify((error or "").split("\n")[0]
                                  or "update failed", type="negative")

                replace_btn.on("click", lambda _e: do_update())
                confirm.open()

            with ui.row().classes("w-full items-center"):
                ui.button("Update", icon="refresh") \
                    .props("color=primary").mark("recipe-catalog-update") \
                    .on("click", on_update)


def register_recipe_editor(db: Database, orchestrator: Orchestrator) -> None:
    """Register the recipe editor page (``/recipes/<service>``)."""

    @ui.page("/recipes/{service}", title="Recipe editor")
    async def recipe_page(request: Request, service: str) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        system_pill = build_layout(active="Recipes", db=db)

        path = config.recipe_path_for(service)
        # UI edits are written to the overlay save path (a save of a built-in
        # service shadows it); the editor still loads the effective path.
        save_path = config.recipe_save_path_for(service)
        _ok, _error, text, old_data = load_recipe(path)
        state = "" if path.exists() else " (missing)"
        tasks = [t for t in db.list_tasks() if t["service"] == service]

        # ---- Recipe Library W5: the pre-install preview stage ----------
        # No local file + a catalog entry: render the read-only preview
        # of the catalog recipe (the detailed view, the pre-install
        # comprehension stage) and return before the editor (the
        # proposal preload is editor-only and must not run here). The
        # fetches run in worker threads (the bounded 10 s index + 15 s
        # file, user-initiated navigation). A failed file fetch falls
        # through to the unchanged missing-file editor state plus the
        # error line (the table keeps offering Install); a missing
        # entry or a disabled catalog leaves the empty state untouched.
        preview_error = None
        if not path.exists():
            url = catalog.catalog_url(db)
            if url is not None:
                entries, _index_error = await asyncio.to_thread(
                    catalog.fetch_index, url)
                key = service.lower().replace(" ", "_")
                entry = next((e for e in entries
                              if str(e["service"]) == key), None)
                if entry is not None:
                    preview_text, preview_error = await asyncio.to_thread(
                        catalog.fetch_recipe_file, url, entry)
                    if preview_error is None:
                        _render_catalog_preview(db, entry, preview_text,
                                                service, path, tasks,
                                                system_pill)
                        return
        if preview_error is not None:
            ui.label(f"Catalog recipe fetch failed: {preview_error}") \
                .classes("text-rose-400").mark("recipe-preview-error")

        # ---- Proposal preload (?proposal=<run_id>, manual mode 3f) ------
        proposal_param = request.query_params.get("proposal")
        try:
            proposal_run_id = int(proposal_param) \
                if proposal_param is not None else None
        except (TypeError, ValueError):
            proposal_run_id = None
        proposal_run = db.get_run(proposal_run_id) \
            if proposal_run_id is not None else None
        proposal_text = None
        proposal_hint = None
        if proposal_run_id is not None and proposal_run is None:
            proposal_hint = (f"No run with id {proposal_run_id} "
                             "exists; the recipe below is the current "
                             "one.")
        elif proposal_run is not None:
            proposal_path = config.RUN_DIR / str(proposal_run_id) \
                / MANUAL_PROPOSAL_FILENAME
            if proposal_path.is_file():
                try:
                    proposal_text = proposal_path.read_text(
                        encoding="utf-8")
                except OSError:
                    proposal_hint = ("The generated recipe proposal "
                                     "could not be read; the recipe "
                                     "below is the current one.")
            else:
                proposal_hint = (
                    "No generated recipe proposal for this run (the "
                    "session trace had no download event to train "
                    "from); the recipe below is the current one.")

        with ui.row().classes("w-full items-center gap-3"):
            ui.label(f"Recipe: {service}").classes("text-h6")
            ui.label(f"{path.name}{state}").classes("text-slate-400")
        ui.label("The recipe is shared by all tasks of this service."
                 ).classes("text-slate-400")
        if tasks:
            task_list = ", ".join(
                f"{t['service']} / {t['user'] or '—'}" for t in tasks)
            ui.label(f"Tasks: {task_list}").classes("text-slate-400") \
                .mark("recipe-tasks")

        # ---- Recipe Library W6: the catalog card (editor flow) ------------
        # Local file + a catalog entry: the small catalog card under the
        # header row (the entry's origin badge, version, updated, source
        # link and the row state; an Update action with the D4 overwrite
        # confirmation when update_available). One bounded index fetch on
        # page load in a worker thread (the same trade-off as the
        # /recipes table, W4); a failed fetch or a missing entry leaves
        # the editor untouched (the D3 hard guarantee). The preview
        # branch (W5) owns the no-file state and returns before this.
        if path.exists():
            url = catalog.catalog_url(db)
            if url is not None:
                entries, _index_error = await asyncio.to_thread(
                    catalog.fetch_index, url)
                key = service.lower().replace(" ", "_")
                entry = next((e for e in entries
                              if str(e["service"]) == key), None)
                if entry is not None:
                    _render_catalog_card(db, entry, service, system_pill)

        if proposal_text is not None:
            ui.label(
                f"Generated from run {proposal_run_id} — review, then "
                "save to activate").classes("text-emerald-400") \
                .mark("recipe-proposal-banner")
        elif proposal_hint is not None:
            ui.label(proposal_hint).classes("text-slate-400") \
                .mark("recipe-proposal-hint")

        # ---- Protected-login panel (?proposal=, C7 review) ---------------
        login_panel = (protected_login_panel_data(proposal_run, service)
                       if proposal_run is not None else None)
        if login_panel is not None and login_panel["has_login_section"]:
            with ui.card().classes(
                    "w-full border border-slate-800 bg-sky-500/10") \
                    .mark("recipe-login-panel"):
                ui.label(
                    f"Protected login (run {proposal_run_id})").classes(
                        "text-sky-300 text-h6") \
                    .mark("recipe-login-panel-title")
                ui.label(
                    "The session trace holds a credential login. Give a "
                    "post-login success marker - an element visible ONLY "
                    "when logged in (absent on the logged-out login "
                    "page) - to assemble the phased login block; without "
                    "it the proposal keeps the manual wait_user login."
                ).classes("text-slate-400")
                with ui.row().classes("w-full items-center gap-2"):
                    marker_input = ui.input(
                        "Success marker",
                        placeholder="#account-menu or role:link:Mein "
                                    "Account").classes(
                            "flex-grow font-mono").mark(
                                "recipe-login-marker")
                    failures_input = ui.number(
                        "Max failures (optional)", value=None, min=1) \
                        .classes("w-40").mark("recipe-login-failures")
                    train_btn = ui.button("Train protected login") \
                        .props("no-caps dense color=primary") \
                        .mark("recipe-login-train")

            def on_train(_e=None) -> None:
                """The panel's Train action (C7 review): re-run the
                session-end trainer on the run's trace with the given
                success marker (and optional max_failures); the
                validated login-block proposal replaces the editor
                content and is written back to the run's proposal file
                (the review link stays current). Saving still goes
                through the existing Validate -> Save gate."""
                login, error = parse_marker_input(marker_input.value)
                if error is not None:
                    set_result(f"invalid success marker: {error}", False)
                    return
                raw_failures = failures_input.value
                if raw_failures not in (None, ""):
                    try:
                        max_failures = int(raw_failures)
                    except (TypeError, ValueError):
                        set_result("max failures must be a positive "
                                   "integer", False)
                        return
                    if max_failures < 1:
                        set_result("max failures must be a positive "
                                   "integer", False)
                        return
                    login["max_failures"] = max_failures
                trace_path = (config.RUN_DIR / str(proposal_run_id)
                              / MANUAL_TRACE_FILENAME)
                try:
                    trace = json.loads(
                        trace_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    set_result(
                        "the run's capture trace is missing or "
                        "unreadable; the protected-login panel needs it",
                        False)
                    return
                task = db.get_task(proposal_run["task_id"])
                # The session's own start page (recorded in the trace by
                # the runner, vault login URI or task start URL) wins over
                # the task row's value, so the retrained proposal matches
                # the session-end trainer; the task value covers legacy
                # traces without a start_url record.
                trace_start = trace.get("start_url")
                if isinstance(trace_start, str) and trace_start.strip():
                    start_url = trace_start
                else:
                    start_url = (task["start_url"]
                                 if task is not None else None)
                ok, error, text = train_recipe(trace, service, start_url,
                                               login=login)
                if not ok:
                    set_result(f"training failed: {error}", False)
                    return
                try:
                    (config.RUN_DIR / str(proposal_run_id)
                     / MANUAL_PROPOSAL_FILENAME).write_text(
                         text, encoding="utf-8")
                except OSError:
                    pass  # the editor still carries the new proposal
                editor.value = text
                render_tree()
                set_result(
                    "The protected-login proposal is loaded - review, "
                    "then Validate and Save.", True)

            train_btn.on("click", on_train)

        # ---- Failure panel (?run=<run_id>, M3 S2.3, decision 7) ----------
        run_param = request.query_params.get("run")
        try:
            run_id = int(run_param) if run_param is not None else None
        except (TypeError, ValueError):
            run_id = None
        repair_run = db.get_run(run_id) if run_id is not None else None
        panel = (failure_panel_data(repair_run)
                 if repair_run is not None else None)
        repair_hint = None
        if panel is not None:
            if panel["context"] is None:
                repair_hint = ("No usable pause context for this run; "
                               "edit the YAML below.")
            elif panel["reason"] != "step_failed":
                repair_hint = (
                    f"This pause is a "
                    f"{panel['reason'] or 'pause without a reason'}, "
                    "not a step failure; the candidate picker does not "
                    "apply - edit the YAML below.")
            elif repair_target(old_data, panel["step_number"]) is None:
                repair_hint = ("The failed step cannot be "
                               "candidate-repaired (missing from the "
                               "recipe, a nested step, or no locator "
                               "prefix); edit the YAML below.")
            elif not panel["candidates"]:
                repair_hint = ("No candidate elements in the pause "
                               "context; edit the YAML below.")

        def on_use(candidate: dict) -> None:
            """The candidate row's **Use** (M3 S2.3, decision 7): the
            editor's current YAML is parsed and the failed step's
            locator prefix is replaced with the candidate's locator
            (``apply_candidate_to_step``); the editor reloads with the
            rewritten YAML (the operator can fine-tune - the advanced
            path), then the existing Validate -> Save flow applies."""
            try:
                doc = yaml.safe_load(editor.value)
            except yaml.YAMLError as e:
                set_result(f"invalid YAML in the editor: {str(e).strip()}",
                           False)
                return
            new_doc = apply_candidate_to_step(doc, panel["step_number"],
                                              candidate["locator"])
            if new_doc is None:
                set_result("The candidate does not apply to the current "
                           "editor content; edit the YAML directly.",
                           False)
                return
            editor.value = yaml.safe_dump(new_doc, sort_keys=False,
                                          width=4096, allow_unicode=True)
            render_tree()
            set_result(f"Step {panel['step_number']} locator replaced with "
                       f"{candidate['locator_type']}; review, then "
                       "Validate and Save.", True)

        async def on_test(candidate: dict, result_label) -> None:
            """The candidate row's **Test** (D1): one blocking
            ``locator_test`` request in a worker thread; the result
            renders inline in the row (counts and a boolean only - the
            response is redaction-safe). A dead channel or a failed
            request degrades to a grey inline note, never a crash."""
            run_row = db.get_run(run_id)
            if run_row is None or not run_row["control_sock"]:
                ui.notify("Test: no live control channel",
                          type="warning")
                return
            try:
                payload = await asyncio.to_thread(
                    send_action, run_row["control_sock"], "locator_test",
                    locator=candidate["locator"])
            except ControlError as e:
                result_label.set_text(f"test failed: {e}")
                result_label.classes(replace="text-sm text-slate-400")
                return
            matches = payload.get("matches")
            visible = payload.get("visible")
            if isinstance(matches, bool) or not isinstance(matches, int):
                result_label.set_text("test failed: no result")
                result_label.classes(replace="text-sm text-slate-400")
            elif matches == 0:
                result_label.set_text("0 matches")
                result_label.classes(replace="text-sm text-red-400")
            elif matches == 1:
                if visible:
                    result_label.set_text("1 match, visible")
                    result_label.classes(replace="text-sm text-green-400")
                else:
                    result_label.set_text("1 match, hidden")
                    result_label.classes(replace="text-sm text-amber-300")
            else:
                result_label.set_text(f"{matches} matches (ambiguous)")
                result_label.classes(replace="text-sm text-amber-300")

        if panel is not None:
            live = run_state(repair_run, control_sock_alive(repair_run)) \
                == "waiting"
            step_no = panel["step_number"]
            step_label = f"Step {step_no if step_no is not None else '?'}"
            if panel["step"] is not None and panel["step"].get("description"):
                step_label += f": {panel['step']['description']}"
            with ui.card().classes(
                    "w-full border border-slate-800 bg-rose-500/10") \
                    .mark("recipe-failure"):
                ui.label(f"Failure (run {repair_run['id']})") \
                    .classes("text-rose-300 text-h6") \
                    .mark("recipe-failure-title")
                if panel["shot_url"]:
                    ui.image(panel["shot_url"]).classes("max-h-[24rem]") \
                        .mark("recipe-failure-shot")
                if panel["step"] is not None:
                    ui.label(step_label).classes("text-rose-300") \
                        .mark("recipe-failure-step")
                    for loc in panel["step"].get("locators") or []:
                        ui.label(_locator_text(loc)).classes(
                            "text-sm font-mono text-slate-300") \
                            .mark("recipe-failure-locator")
                if panel["error"]:
                    ui.label(f"Error: {panel['error']}").classes(
                        "text-rose-400").mark("recipe-failure-error")
                probe_text = _locator_probe_text(panel["locator_probe"])
                if probe_text:
                    ui.label(probe_text).classes(
                        "text-rose-400").mark("recipe-failure-locator-probe")
                ui.label(_liveness_text("waiting" if live else "ended",
                                        panel["deadline_at"])) \
                    .classes("text-amber-300" if live else "text-slate-400") \
                    .mark("recipe-liveness")
                if repair_hint:
                    ui.label(repair_hint).classes("text-slate-400") \
                        .mark("recipe-repair-hint")
                for cand in panel["candidates"]:
                    with ui.row().classes("items-center gap-2") \
                            .mark("recipe-candidate-row"):
                        ui.label(
                            f"{cand['n']} · {cand['role']} · "
                            f"{cand['name']} ({cand['locator_type']})"
                        ).classes("text-sm").mark("recipe-candidate")
                        use_btn = ui.button(icon="check").props("no-caps dense") \
                            .mark(f"recipe-use-{cand['n']}")
                        with use_btn:
                            ui.tooltip("Use this candidate's locator")
                        test_btn = ui.button(icon="science") \
                            .props("no-caps dense") \
                            .mark(f"recipe-test-{cand['n']}")
                        with test_btn:
                            ui.tooltip("Resolve this candidate on the "
                                       "live page")
                        test_label = ui.label("").classes("text-sm") \
                            .mark(f"recipe-test-result-{cand['n']}")
                        if live:
                            test_btn.on("click",
                                        lambda _e, c=cand, t=test_label:
                                            on_test(c, t))
                        else:
                            test_btn.disable()
                        if repair_hint is None:
                            use_btn.on("click",
                                       lambda _e, c=cand: on_use(c))
                        else:
                            use_btn.disable()

        with ui.row().classes("w-full gap-4 items-start"):
            with ui.column().classes("w-72 shrink-0 gap-2"):
                ui.label("Step tree").classes("text-subtitle1")
                tree_body = ui.column().classes("w-full gap-1 text-sm")
            with ui.column().classes("flex-grow items-start gap-2"):
                # The proposal (manual mode 3f) preloads over the
                # current recipe; the editor stays fully editable
                # either way.
                editor = ui.codemirror(
                    value=proposal_text if proposal_text is not None
                    else text or "",
                    language="YAML"
                ).classes("w-full h-[480px]").mark("recipe-editor")
                editor.set_theme("oneDark")
                result_label = ui.label().mark("recipe-result")
                # The goto-first repair offer (Step 8): shown only while
                # the gate fails with the goto contract error.
                goto_card = ui.card().classes(
                    "w-full border border-slate-800 bg-amber-500/10") \
                    .mark("recipe-goto-repair")
                with goto_card:
                    ui.label("Missing goto").classes(
                        "text-amber-300 text-h6") \
                        .mark("recipe-goto-repair-title")
                    ui.label(
                        "The first step of a service block must be a "
                        "goto (the run opens a blank page). Enter the "
                        "service page URL - the vault item's login URI "
                        "is prefilled - to prepend it as step 1."
                    ).classes("text-slate-400")
                    with ui.row().classes("w-full items-center gap-2"):
                        goto_url_input = ui.input(
                            "Goto URL",
                            placeholder="https://portal.example/login") \
                            .classes("flex-grow font-mono") \
                            .mark("recipe-goto-url")
                        goto_btn = ui.button("Prepend goto") \
                            .props("no-caps dense color=primary") \
                            .mark("recipe-goto-prepend")
                goto_card.visible = False
                # Icon actions (hover tooltips carry the action text).
                with ui.row().classes("gap-2"):
                    validate_btn = ui.button(icon="check_circle") \
                        .mark("recipe-validate")
                    with validate_btn:
                        ui.tooltip("Validate recipe")
                    save_btn = ui.button(icon="save").mark("recipe-save") \
                        .props("color=primary")
                    with save_btn:
                        ui.tooltip("Save (validates first)")
                run_section = ui.column().classes("w-full")

        def render_tree() -> None:
            """Re-parse the editor content into the step-tree sidebar;
            a YAML parse failure is marked instead of rendered."""
            tree_body.clear()
            with tree_body:
                try:
                    doc = yaml.safe_load(editor.value)
                except yaml.YAMLError as e:
                    ui.label(f"(YAML parse error: {str(e).strip()})").classes(
                        "text-rose-400").mark("recipe-tree-error")
                    return
                steps = parse_steps(doc)
                if not steps:
                    ui.label("(no steps)").classes("text-slate-400")
                    return
                for step in steps:
                    _render_step(tree_body, step)

        def set_result(message: str, ok: bool) -> None:
            result_label.text = message
            result_label.classes(
                replace="text-emerald-400" if ok else "text-rose-400")

        def show_goto_repair(show: bool) -> None:
            """The goto-first repair offer's visibility (Step 8): shown
            only while the gate fails with the goto contract error. When
            it appears, the URL input is prefilled once with the vault
            item's login URI (fetched live; an unreachable vault leaves
            the input empty for a manual entry) - a cleared or edited
            input is never overwritten."""
            if not show:
                goto_card.visible = False
                return
            if not (goto_url_input.value or "").strip():
                url = _vault_login_url(db, service, tasks)
                if url:
                    goto_url_input.value = url
            goto_card.visible = True

        def on_validate(_e=None) -> None:
            ok, error, _data = validate_recipe(editor.value)
            set_result("Valid." if ok else error, ok)
            show_goto_repair(not ok and is_goto_contract_error(error))

        def on_prepend_goto(_e=None) -> None:
            """The **Prepend goto** repair action (Step 8): the edited
            document is parsed, each service block that does not begin
            with a goto gets the goto step at the top (all steps
            renumbered, outer + nested, the trainer's convention), the
            editor reloads with the rewritten YAML, and the gate is
            re-run. The input is never mutated; a URL-less or
            non-recipe document is an inline error."""
            url = (goto_url_input.value or "").strip()
            if not url:
                set_result("enter the service page URL to prepend the "
                           "goto", False)
                return
            try:
                doc = yaml.safe_load(editor.value)
            except yaml.YAMLError as e:
                set_result(f"invalid YAML in the editor: {str(e).strip()}",
                           False)
                return
            new_doc = prepend_goto_step(doc, url)
            if new_doc is None:
                set_result("the edited document is not a recipe with "
                           "service steps; edit the YAML directly.", False)
                return
            editor.value = yaml.safe_dump(new_doc, sort_keys=False,
                                          width=4096, allow_unicode=True)
            render_tree()
            ok, error, _data = validate_recipe(editor.value)
            set_result("Valid." if ok else error, ok)
            show_goto_repair(not ok and is_goto_contract_error(error))

        def build_run_section() -> None:
            """After a successful save: one run button per task of the
            service (the D3 action, one click away): a play icon plus the
            username as the label (data, not a verb)."""
            run_section.clear()
            current = [t for t in db.list_tasks() if t["service"] == service]
            if not current:
                return
            with run_section:
                ui.label("Run now:").classes("text-subtitle1")
                with ui.row().classes("gap-2"):
                    for task in current:
                        btn = ui.button(task["user"] or "—",
                                        icon="play_arrow").mark("recipe-run-now")

                        async def on_run(_e=None, tid=task["id"],
                                         label=task["user"] or "—") -> None:
                            started = await orchestrator.start_run(tid)
                            if not started:
                                ui.notify(
                                    f"{label}: not started (already "
                                    "running/waiting?)", type="warning")

                        btn.on("click", on_run)

        def on_save(_e=None) -> None:
            """Save = validate -> save_recipe -> git_commit (when
            enabled). Validation failure writes nothing."""
            ok, error, new_data = validate_recipe(editor.value)
            if not ok:
                set_result(error, False)
                show_goto_repair(is_goto_contract_error(error))
                ui.notify("Recipe does not validate; nothing saved",
                          type="negative")
                return
            show_goto_repair(False)
            ok, error = save_recipe(save_path, editor.value)
            if not ok:
                set_result(error, False)
                ui.notify(error, type="negative")
                return
            summary = _commit_summary(old_data, new_data)
            if (db.get_setting("git_commit_enabled") or "").strip().lower() \
                    in _TRUTHY:
                ok, out = gitcommit.git_commit(
                    [str(save_path)], f"recipe({service}): {summary}")
                if ok:
                    set_result(f"Saved and committed: {summary}.", True)
                else:
                    set_result(f"Saved, but git commit failed: {out}", False)
                    ui.notify(f"Git commit failed: {out}", type="negative")
                    return
            else:
                set_result(f"Saved {save_path.name}.", True)
            render_tree()
            build_run_section()

        editor.on_value_change(render_tree)
        validate_btn.on("click", on_validate)
        save_btn.on("click", on_save)
        goto_btn.on("click", on_prepend_goto)
        render_tree()
