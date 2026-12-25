# -*- coding: utf-8 -*-
"""Recipe index page (``/recipes``).

One row per recipe file: the service name (link to the recipe editor),
the task count, an amber **overlay** badge when the file comes from the
recipe overlay dir (``BC_RECIPE_EXTRA_DIR``), a **valid**/**invalid**
badge (the tooltip carries the first error line), a **State** badge - the
content-strict commissioning lifecycle (D3): grey **Draft**, amber
**Modified**, sky **Verified**, green **Published** or red **Failing**,
derived from the local recipe's SHA-256 against the newest conclusive
run's ``recipe_sha256`` stamp and the catalog's sha256 pin - and the
**Last evidence** badge: the newest *conclusive* run of any task of the
service (``success``/``failure``/``needs_attention`` - ``interrupted`` and
``cancelled`` are never evidence) as green **verified** or red
**failing** with the run date, linked to the run's session page
(``/runs/<run_id>``) only when that run executed the current content (a
matching ``recipe_sha256`` stamp); otherwise grey **unverified**. Services
that have tasks but no recipe file get a flagged row (red **no recipe
file** badge, task count, no link).

The community catalog (Recipe Library W4) merges into the same table -
no new page, no new nav item: the catalog index is fetched once per
page load (a bounded 10 s fetch in a worker thread; the page re-fetches
on every load, so there is no Refresh control), and two columns appear
when the catalog is enabled: **Catalog** (the entry's origin badge
``community``/``maintainer`` + display version) and **Action**
(``Install`` when the local file is missing, ``Update`` with an
overwrite confirmation when it differs from the index's sha256 pin, and
a **New task** link - catalog rows only - that deep-links to
``/?new_task=<service>``). A local-file row gains the catalog columns
when its key is in the index; a catalog key without a local file
becomes a flagged row (the no-recipe-file pattern, Install offered)
even when no task exists. A disabled catalog (or the column-less state
it implies) and a failed fetch both render the local table intact - a
failed fetch adds the degraded state line
("Catalog unavailable (…)" / the stale-cache note) instead of the
"Catalog: N recipes — updated …" line (the D3 hard guarantee). The
``test*`` services (the local mock portal's regression recipes) are
hidden from the table; the editor routes ``/recipes/test*`` keep
working by direct URL.

Polling trade-off: the ~2 s refresh re-reads the State and Last evidence
columns (content-strict, D3). The file list, the validation state and the
catalog index are computed once on page load - recipe files change through
the editor (which revalidates on save) or git, and a page refresh
revalidates.
"""

import asyncio

from fastapi import Request
from nicegui import ui

from .. import catalog
from ..db import Database
from ..recipes import (CONCLUSIVE_RESULTS, list_recipe_files, load_recipe,
                       recipe_file_sha256, recipe_lifecycle)
from .auth import require_auth
from .format import table_column
from .layout import build_layout

# The DB poll interval of the page refresh (the dashboard's ~2 s).
REFRESH_INTERVAL = 2.0

BASE_COLUMNS = [
    table_column("recipe", "Recipe"),
    table_column("tasks", "Tasks", align="right", mono=True),
    table_column("overlay", "Overlay"),
    table_column("valid", "Valid"),
    table_column("state", "State"),
    table_column("evidence", "Last evidence"),
]

# The catalog columns (Recipe Library W4), appended when the catalog is
# enabled; a disabled catalog renders the table without them.
CATALOG_COLUMNS = [
    table_column("catalog", "Catalog"),
    table_column("action", "Action", align="right"),
]

# Custom row body: the cells carry links, badges and a tooltip, so they
# render through the QTable body slot (the same runtime-compiler
# constraints as the dashboard's ROW_BODY: no <template v-slot> wrapper,
# no module scope - colors and labels are resolved on the Python side).
# The links are native <a> elements, NOT q-link: NiceGUI's bundled Quasar
# UMD build does not export QLink, so a q-link in a runtime-compiled
# template renders as an inert custom element (no link behavior, no
# hover affordance).
#
# Action cell (Recipe Library W4): the Install/Update buttons are
# runtime-compiled slot content, so a click cannot call a Python handler
# directly - the button dispatches a bubbling DOM ``rowaction``
# CustomEvent (``detail`` = the payload) on itself, and
# ``table.on("rowaction", ...)`` below lands on the q-table root (the
# dashboard's ROW_BODY contract). ``.stop`` keeps the click from
# reaching the row.
ROW_BODY = """
<q-tr :props="props">
  <q-td v-for="col in props.cols" :key="col.name" :props="{ ...props, col: col }">
    <template v-if="col.name === 'recipe'">
      <a v-if="props.row.link" :href="'/recipes/' + props.row.link"
         class="no-underline text-sky-400">{{ props.row.name }}</a>
      <span v-else class="inline-flex items-center gap-1">
        {{ props.row.name }}
        <q-badge color="red" outline>no recipe file</q-badge>
      </span>
    </template>
    <template v-else-if="col.name === 'overlay'">
      <q-badge v-if="props.row.overlay" color="amber" outline>overlay</q-badge>
    </template>
    <template v-else-if="col.name === 'valid'">
      <q-badge v-if="props.row.valid === null" color="grey" outline>—</q-badge>
      <q-badge v-else :color="props.row.valid ? 'green' : 'red'" outline>
        {{ props.row.valid ? 'valid' : 'invalid' }}
        <q-tooltip v-if="!props.row.valid">{{ props.row.valid_error }}</q-tooltip>
      </q-badge>
    </template>
    <template v-else-if="col.name === 'state'">
      <q-badge v-if="props.row.life_label" :color="props.row.life_color" outline>
        {{ props.row.life_label }}
      </q-badge>
      <span v-else class="text-slate-400">—</span>
    </template>
    <template v-else-if="col.name === 'evidence'">
      <a v-if="props.row.evidence_run_id"
         :href="'/runs/' + props.row.evidence_run_id"
         class="no-underline inline-flex items-center gap-1">
        <q-badge :color="props.row.evidence_color" outline>{{ props.row.evidence }}</q-badge>
        <span class="text-xs font-mono">{{ props.row.evidence_date }}</span>
      </a>
      <q-badge v-else color="grey" outline>unverified</q-badge>
    </template>
    <template v-else-if="col.name === 'catalog'">
      <span v-if="props.row.origin" class="inline-flex items-center gap-1">
        <q-badge :color="props.row.origin === 'community' ? 'teal' : 'blue'" outline>
          {{ props.row.origin }}
        </q-badge>
        <span v-if="props.row.version" class="text-xs font-mono">v{{ props.row.version }}</span>
      </span>
      <span v-else class="text-slate-400">—</span>
    </template>
    <template v-else-if="col.name === 'action'">
      <span v-if="props.row.origin" class="inline-flex items-center gap-2">
        <q-btn v-if="props.row.state === 'install'" size="sm" color="primary"
               @click.stop="$event.currentTarget.dispatchEvent(new CustomEvent('rowaction', {detail: {action: 'install', key: props.row.key}, bubbles: true}))">Install</q-btn>
        <q-btn v-else-if="props.row.state === 'update_available'" size="sm"
               @click.stop="$event.currentTarget.dispatchEvent(new CustomEvent('rowaction', {detail: {action: 'update', key: props.row.key, name: props.row.name}, bubbles: true}))">Update</q-btn>
        <span v-else-if="props.row.state === 'incompatible'" class="inline-flex items-center gap-1">
          <q-badge color="grey" outline>{{ props.row.compat_reason || 'Incompatible' }}</q-badge>
          <q-btn size="sm" outline disable>Update</q-btn>
        </span>
        <a :href="'/?new_task=' + props.row.key" class="no-underline text-sky-400 text-xs">New task</a>
      </span>
      <span v-else class="text-slate-400">—</span>
    </template>
    <span v-else-if="col.name === 'tasks' && props.row.tasks === 0"
          :class="col.mono ? 'font-mono' : ''" class="text-slate-400">0</span>
    <span v-else :class="col.mono ? 'font-mono' : ''">{{ props.row[col.name] }}</span>
  </q-td>
</q-tr>
"""


def _task_keys(tasks: list[dict]) -> dict[str, list[dict]]:
    """Group the tasks by recipe service key (lowercase, spaces ->
    underscores - the same normalization as ``recipe_path_for``)."""
    grouped: dict[str, list[dict]] = {}
    for task in tasks:
        key = task["service"].lower().replace(" ", "_")
        grouped.setdefault(key, []).append(task)
    return grouped


def _display_name(key: str, grouped: dict[str, list[dict]]) -> str:
    """The Task table's ``service`` string when some task maps to the
    key, else the key with underscores shown as spaces."""
    if key in grouped:
        return grouped[key][0]["service"]
    return key.replace("_", " ")


def _row(key: str, name: str, link, tasks: int, overlay: bool, valid,
         valid_error: str, entry) -> dict:
    """One merged table row: the local-file / flagged-task fields plus,
    when ``entry`` (the catalog entry for the key) is not None, the
    catalog cell - the entry's origin + display version and the row
    state against the local file (``install`` / ``installed`` /
    ``update_available``)."""
    row = {
        "key": key,
        "name": name,
        "link": link,
        "tasks": tasks,
        "overlay": overlay,
        "valid": valid,
        "valid_error": valid_error,
        "life_label": None,
        "life_color": None,
        "life_state": None,
        "life_matches": False,
        "evidence": "unverified",
        "evidence_color": "grey",
        "evidence_date": "",
        "evidence_run_id": None,
        "origin": None,
        "version": None,
        "state": None,
        "compat_reason": None,
    }
    if entry is not None:
        row["origin"] = entry.get("origin") or "community"
        row["version"] = str(entry.get("version") or "")
        row["state"] = catalog.row_state(entry)
        _compat, compat_reason = catalog.is_entry_compatible(entry)
        row["compat_reason"] = compat_reason
    return row


def _validate(path) -> tuple[bool, str]:
    """The file's validation state: ``(ok, first error line)`` via the
    full gate (``load_recipe`` with ``check_methods=True``)."""
    ok, error, _text, _data = load_recipe(path)
    return (ok, (error or "").split("\n")[0])


def register_recipe_index(db: Database) -> None:
    """Register the recipe index page (``/recipes``)."""

    @ui.page("/recipes", title="Recipes")
    async def recipe_index(request: Request) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        build_layout(active="Recipes", db=db)

        ui.label("Recipes").classes("text-h5 font-bold")

        # The test* services are the local mock portal's regression
        # recipes (development-only): they stay out of the table (the
        # editor routes /recipes/test* keep working by direct URL). The
        # filter is here, not in list_recipe_files (other callers want
        # the full list).
        files = [f for f in list_recipe_files()
                 if not f[0].startswith("test")]
        grouped = _task_keys(db.list_tasks())

        # The catalog index is fetched once per page load in a worker
        # thread (the bounded 10 s fetch must not block the event loop);
        # the page re-fetches on every load, so there is no Refresh
        # control. A disabled catalog (url None) renders the plain local
        # table without the catalog columns; a failed fetch renders it
        # too, plus the degraded state line (the D3 hard guarantee).
        url = catalog.catalog_url(db)
        entries: list[dict] = []
        cat_error: str | None = None
        fetched_at: str | None = None
        if url is not None:
            entries, cat_error, fetched_at, _stale = await asyncio.to_thread(
                catalog.fetch_index_full, url)
        by_key = {str(e["service"]): e for e in entries}

        if url is not None:
            if cat_error is None:
                state_text = (f"Catalog: {len(entries)} recipes — "
                              f"updated {fetched_at[:10]}")
            elif entries:
                state_text = (f"Catalog: {len(entries)} recipes "
                              f"(stale cache — {cat_error})")
            else:
                state_text = f"Catalog unavailable ({cat_error})"
            ui.label(state_text).classes("text-slate-400") \
                .mark("catalog-state")

        # File list, display names and validation: once on page load (the
        # polling trade-off, see the module docstring).
        rows = []
        for key, path, overlay in files:
            valid, valid_error = _validate(path)
            rows.append(_row(
                key, _display_name(key, grouped), _display_name(key, grouped),
                len(grouped.get(key, [])), overlay, valid, valid_error,
                by_key.get(key) if url is not None else None))
        file_keys = {key for key, _p, _o in files}
        for key in sorted(set(grouped) - file_keys):
            rows.append(_row(
                key, _display_name(key, grouped), None, len(grouped[key]),
                False, None, "",
                by_key.get(key) if url is not None else None))
        # Catalog keys without a local file become flagged rows even when
        # no task exists (the discovery case: the recipe is offered
        # before the task).
        if url is not None:
            for key in sorted(set(by_key) - file_keys - set(grouped)):
                entry = by_key[key]
                rows.append(_row(
                    key, str(entry.get("name") or key.replace("_", " ")),
                    None, 0, False, None, "", entry))

        paths_by_key = {key: path for key, path, _o in files}

        def _newest_by_key(keys: set[str]) -> dict[str, dict]:
            """The newest conclusive run per service key, in one pass over
            the task and run tables (``list_runs`` is id-DESC, so the first
            hit per key wins)."""
            key_to_ids: dict[str, set[int]] = {}
            for t in db.list_tasks():
                k = str(t["service"]).lower().replace(" ", "_")
                if k in keys:
                    key_to_ids.setdefault(k, set()).add(t["id"])
            found: dict[str, dict] = {}
            for run in db.list_runs():
                if run["result"] not in CONCLUSIVE_RESULTS:
                    continue
                for k, ids in key_to_ids.items():
                    if k not in found and run["task_id"] in ids:
                        found[k] = run
            return found

        def refresh_evidence() -> None:
            """DB poll (~2 s): re-read the State and Last evidence columns
            (content-strict, D3)."""
            newest_by_key = _newest_by_key({row["key"] for row in rows})
            for row in rows:
                path = paths_by_key.get(row["key"])
                newest = newest_by_key.get(row["key"])
                if path is not None:
                    lc = recipe_lifecycle(
                        db, row["name"],
                        local_sha=recipe_file_sha256(path),
                        valid=row["valid"],
                        catalog_entry=by_key.get(row["key"]),
                        newest_run=newest)
                    row["life_label"] = lc["label"]
                    row["life_color"] = lc["color"]
                    row["life_state"] = lc["state"]
                    row["life_matches"] = lc["run_matches"]
                    if lc["run_matches"]:
                        ok = lc["run_result"] == "success"
                        row["evidence"] = "verified" if ok else "failing"
                        row["evidence_color"] = "green" if ok else "red"
                        row["evidence_date"] = lc["run_date"]
                        row["evidence_run_id"] = lc["run_id"]
                    else:
                        row["evidence"] = "unverified"
                        row["evidence_color"] = "grey"
                        row["evidence_date"] = ""
                        row["evidence_run_id"] = None
                elif newest is not None:
                    # No local recipe file (flagged-task / catalog-only
                    # row): the commissioning lifecycle is undefined, but
                    # the service's run is still its evidence - there is no
                    # local content to gate it against.
                    ok = newest["result"] == "success"
                    row["evidence"] = "verified" if ok else "failing"
                    row["evidence_color"] = "green" if ok else "red"
                    row["evidence_date"] = (newest["started_at"] or "")[:10]
                    row["evidence_run_id"] = newest["id"]
            table.rows = rows

        columns = BASE_COLUMNS + (CATALOG_COLUMNS if url is not None else [])
        table = ui.table(columns=columns, rows=rows).classes("w-full")
        table.add_slot("body", ROW_BODY)
        refresh_evidence()
        ui.timer(REFRESH_INTERVAL, refresh_evidence)

        async def on_row_action(e) -> None:
            """The Action cell's buttons (the body slot dispatches the
            bubbling rowaction CustomEvent; see ROW_BODY): Install runs
            the full catalog install gate in a worker thread and reloads
            the page on success (failure: the first error line in a
            notify, nothing written); Update first asks for the
            overwrite confirmation (D4)."""
            detail = e.args if isinstance(e.args, dict) else {}
            action = detail.get("action")
            key = str(detail.get("key") or "")
            entry = by_key.get(key)
            if action not in ("install", "update") or entry is None:
                return

            async def do_install() -> None:
                ok, error = await asyncio.to_thread(catalog.install, db, entry)
                if ok:
                    ui.navigate.to("/recipes")
                else:
                    ui.notify((error or "").split("\n")[0] or "install failed",
                              type="negative")

            if action == "install":
                await do_install()
                return
            name = str(detail.get("name") or key)
            with ui.dialog() as confirm, ui.card().classes("w-96"):
                ui.label(f"Replace the local recipe for {name}? Local "
                         "edits will be overwritten.").classes("text-h6") \
                    .mark("recipe-update-message")
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button("Cancel", on_click=confirm.close) \
                        .props("flat").mark("recipe-update-cancel")
                    replace_btn = ui.button("Replace") \
                        .props("color=primary").mark("recipe-update-confirm")
            confirm.open()
            replace_btn.on("click", lambda _e: do_install())

        table.on("rowaction", on_row_action,
                 js_handler="(event) => emit(event.detail)")
