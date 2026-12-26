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

A filter bar narrows the row set (Phase 3 item 4): a case-insensitive
search on the service name/key, an origin select on the row's file origin
(``pinned`` = the file's content matches the catalog sha256 pin,
``overlay`` = the file comes from the recipe overlay dir, ``local`` = a
plain local file) and the lifecycle state select. The file-less rows
(flagged task / catalog-only) have neither a file origin nor a lifecycle
state, so a specific origin or state hides them; the ~2 s poll re-applies
the filters as the states change. A row click opens the right-hand
inspector drawer (the dashboard Quick-Detail idiom): the lifecycle state
with its explanation, the last evidence (the ``/runs/<id>`` link only for
a content-matched run), the service's tasks, the validation result, the
catalog entry and the local file - read-only, since the Install/Update/New
task actions stay in the table's Action column.
"""

import asyncio

from fastapi import Request
from nicegui import ui

from .. import catalog, config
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

# The filter bar's option lists (Phase 3 item 4): the origin filter's
# values are the row's file origins (the file-less rows have none and
# drop out of every specific origin), the state filter's values the five
# lifecycle states (the file-less rows have no lifecycle state).
ORIGIN_FILTERS = ["all", "pinned", "overlay", "local"]
STATE_FILTERS = ["all", "draft", "modified", "verified", "published",
                 "failing"]

# The inspector's one-line explanation per lifecycle state (the
# recipe_lifecycle precedence in plain language).
LIFECYCLE_EXPLANATIONS = {
    "draft": ("Local-only recipe: no content-matched passing run yet."),
    "modified": ("The local content differs from the catalog pin and "
                 "has no content-matched passing run."),
    "verified": ("A content-matched clean success run passed; the content "
                 "differs from the catalog pin."),
    "published": ("The local content matches the catalog pin."),
    "failing": ("The local content fails validation, or the newest "
                "conclusive run executed this content and did not "
                "succeed."),
}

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
#
# Row click (Phase 3 item 4): Quasar's q-table only emits its own
# rowClick on the default body rendering - with this custom body slot
# the row never gets the click binding (the dashboard's ROW_BODY
# contract) - so the tr dispatches a bubbling DOM ``rowclick``
# CustomEvent (``detail`` = the row's key), bound below with the same
# bare-``detail`` js_handler. The row's <a> links are guarded out of the
# dispatch (a link click navigates; it must not also open the
# inspector); the action buttons already stop their clicks.
ROW_BODY = """
<q-tr :props="props"
      :class="[props.row.selected ? 'bg-sky-500/15 ring-1 ring-inset ring-sky-400/50' : '', 'cursor-pointer']"
      @click="!$event.target.closest('a') && $event.currentTarget.dispatchEvent(new CustomEvent('rowclick', {detail: {key: props.row.key}, bubbles: true}))">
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
        "file_origin": None,
        "country": None,
        "verified_date": None,
        "verified_by": None,
        "verified_stale": False,
        "selected": False,
    }
    if entry is not None:
        row["origin"] = entry.get("origin") or "community"
        row["version"] = str(entry.get("version") or "")
        row["country"] = (str(entry.get("country") or "").strip().upper()
                          or None)
        v_date, v_stale = catalog.verified_age(entry)
        row["verified_date"] = v_date
        row["verified_stale"] = v_stale
        if v_date:
            row["verified_by"] = str(entry.get("verified_by") or "community")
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

        # The country filter's options: the distinct ISO codes the catalog
        # entries carry (the index is fetched once per page load, so the
        # list is static for the page's lifetime); an empty catalog yields
        # no filter at all.
        countries = sorted({str(e.get("country") or "").strip().upper()
                            for e in by_key.values()} - {""})
        country_select = None

        # ---- Filter bar (Phase 3 item 4) --------------------------------
        # The dashboard toolbar idiom for the row set: a case-insensitive
        # name/key search, an origin select (the row's file origin -
        # pinned/overlay/local, computed per poll in refresh_evidence)
        # and the lifecycle state select. The file-less rows (flagged
        # task / catalog-only) have neither a file origin nor a lifecycle
        # state, so a specific origin or state hides them.
        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
            search_input = ui.input(label="Search").props(
                "dense outlined clearable").classes("w-56") \
                .mark("recipe-filter-search")
            origin_select = ui.select(ORIGIN_FILTERS, value="all",
                                      label="Origin").classes("w-36") \
                .mark("recipe-filter-origin")
            state_select = ui.select(STATE_FILTERS, value="all",
                                     label="State").classes("w-36") \
                .mark("recipe-filter-state")
            if countries:
                country_select = ui.select(
                    ["all"] + countries, value="all",
                    label="Country").classes("w-36") \
                    .mark("recipe-filter-country")

        # ---- Inspector right drawer (Phase 3 item 4) --------------------
        # A row click (ROW_BODY's rowclick CustomEvent; the row's links
        # are guarded out and the action buttons stop their clicks)
        # opens the row's details: the lifecycle state with its
        # explanation, the last evidence, the service's tasks, the
        # validation result, the catalog entry and the local file. Like
        # the dashboard's Quick-Detail drawer, it re-renders on the ~2 s
        # poll only when the row's state changed (the sig guard).
        inspector_drawer = ui.right_drawer(
            value=False, fixed=False, elevated=True) \
            .props("overlay bordered width=420") \
            .classes("bg-slate-900 border-l border-slate-800 p-4") \
            .mark("recipe-inspector")
        inspector_state = {"key": None, "sig": None}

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

        def render_inspector(force: bool = False) -> None:
            """The drawer content for the open row (the sig guard skips
            the ~2 s poll's re-render while the row's state is
            unchanged). Read-only on purpose: the Install/Update/New
            task actions stay in the table's Action column."""
            key = inspector_state["key"]
            if key is None:
                return
            row = next((r for r in rows if r["key"] == key), None)
            if row is None:
                close_inspector()
                return
            sig = (row["life_state"], row["life_label"], row["evidence"],
                   row["evidence_date"], row["evidence_run_id"], row["valid"],
                   row["state"], row["compat_reason"])
            if not force and sig == inspector_state["sig"]:
                return
            inspector_state["sig"] = sig
            inspector_drawer.clear()
            with inspector_drawer, ui.column().classes("w-full gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(row["name"]).classes(
                        "text-base font-semibold text-slate-100") \
                        .mark("recipe-inspector-title")
                    ui.button(icon="close", on_click=close_inspector) \
                        .props("flat dense round") \
                        .mark("recipe-inspector-close")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    if row["life_label"]:
                        ui.badge(row["life_label"], color=row["life_color"]) \
                            .mark("recipe-inspector-state")
                    if row["overlay"]:
                        ui.badge("overlay", color="amber")
                    if row["file_origin"] == "pinned":
                        ui.badge("pinned", color="teal")
                    if row["origin"]:
                        ui.badge(
                            row["origin"],
                            color="teal" if row["origin"] == "community"
                            else "blue")
                        if row["version"]:
                            ui.label(f"v{row['version']}") \
                                .classes("text-xs font-mono")
                    if row["country"]:
                        ui.badge(row["country"], color="indigo") \
                            .props("outline") \
                            .mark("recipe-inspector-country")
                    if row["verified_date"]:
                        ui.label(
                            f"verified {row['verified_date']} by "
                            f"{row['verified_by']}"
                            + (" — not re-verified in a while"
                               if row["verified_stale"] else "")
                        ).classes(
                            "text-amber-300 text-xs"
                            if row["verified_stale"]
                            else "text-xs text-slate-400") \
                            .mark("recipe-inspector-verified")
                ui.label(LIFECYCLE_EXPLANATIONS.get(
                    row["life_state"],
                    "No local recipe file: the lifecycle state is "
                    "undefined (create the recipe in the editor or "
                    "install it from the catalog).")).classes(
                    "text-xs text-slate-400").mark("recipe-inspector-expl")
                if row["link"]:
                    ui.link("Open editor", f"/recipes/{row['link']}") \
                        .classes("text-sky-400 hover:text-sky-300 text-xs") \
                        .mark("recipe-inspector-editor")
                ui.label("Last evidence").classes(
                    "text-xs font-semibold text-slate-300")
                if row["evidence_run_id"]:
                    with ui.row().classes("items-center gap-2"):
                        ui.badge(row["evidence"],
                                 color=row["evidence_color"], outline=True)
                        ui.link(f"{row['evidence_date']} — open run",
                                f"/runs/{row['evidence_run_id']}") \
                            .classes("text-sky-400 text-xs") \
                            .mark("recipe-inspector-evidence")
                else:
                    ui.badge("unverified", color="grey", outline=True)
                if (row["evidence"] == "failing"
                        and row["file_origin"] == "pinned" and row["link"]):
                    ui.label(
                        "The catalog-pinned recipe's newest run failed: "
                        "re-record it in the editor (Test run / Re-record), "
                        "then Contribute/Push to re-verify this catalog "
                        "entry.").classes("text-amber-300 text-xs") \
                        .mark("recipe-inspector-rerecord-hint")
                ui.label(f"Tasks ({row['tasks']})").classes(
                    "text-xs font-semibold text-slate-300")
                for task in grouped.get(key, []):
                    ui.label(
                        f"{task['user'] or '—'} · cron "
                        f"{task['cron'] or '—'} · "
                        f"{'enabled' if task['enabled'] else 'disabled'}"
                    ).classes("text-xs text-slate-400 font-mono") \
                        .mark("recipe-inspector-task")
                ui.label("Validation").classes(
                    "text-xs font-semibold text-slate-300")
                if row["valid"] is None:
                    ui.label("—").classes("text-xs text-slate-400")
                elif row["valid"]:
                    ui.label("valid").classes("text-xs text-emerald-300") \
                        .mark("recipe-inspector-validation")
                else:
                    ui.label(f"invalid: {row['valid_error']}") \
                        .classes("text-xs text-rose-300") \
                        .mark("recipe-inspector-validation")
                if row["origin"]:
                    ui.label("Catalog").classes(
                        "text-xs font-semibold text-slate-300")
                    state_note = {
                        "install": ("available in the catalog (Install in "
                                    "the table's Action column)"),
                        "installed": ("the local file matches the catalog "
                                      "pin"),
                        "update_available": ("a newer version is available "
                                             "in the catalog (Update in "
                                             "the table's Action column)"),
                        "incompatible": (row["compat_reason"]
                                         or "incompatible with this "
                                         "version"),
                    }.get(row["state"], row["state"] or "—")
                    ui.label(state_note).classes("text-xs text-slate-400") \
                        .mark("recipe-inspector-catalog")
                ui.label("File").classes(
                    "text-xs font-semibold text-slate-300")
                if paths_by_key.get(key):
                    ui.label(config.recipe_filename_for(key)
                             + (" (overlay)" if row["overlay"] else "")) \
                        .classes("text-xs text-slate-400 font-mono") \
                        .mark("recipe-inspector-file")
                else:
                    ui.label("no local recipe file").classes(
                        "text-xs text-slate-400") \
                        .mark("recipe-inspector-file")

        def close_inspector() -> None:
            inspector_state["key"] = None
            inspector_state["sig"] = None
            inspector_drawer.hide()
            for row in rows:
                row["selected"] = False
            apply_filters()

        def apply_filters() -> None:
            """Narrow the table's row set to the filter bar's selection
            (the full row list stays in ``rows``; only the displayed
            list changes, so the ~2 s poll re-applies the filters as the
            states change)."""
            q = (search_input.value or "").strip().lower()
            origin = origin_select.value or "all"
            state = state_select.value or "all"
            ctry = ((country_select.value if country_select else "all")
                    or "all")
            table.rows = [
                row for row in rows
                if (not q or q in row["name"].lower()
                    or q in row["key"].lower())
                and (origin == "all" or row["file_origin"] == origin)
                and (state == "all" or row["life_state"] == state)
                and (ctry == "all" or row["country"] == ctry)]

        def refresh_evidence() -> None:
            """DB poll (~2 s): re-read the State, Last evidence and file
            origin columns (content-strict, D3), keep the inspector
            drawer's row in sync, and re-apply the filter bar."""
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
                    # The origin filter's per-row file origin: an overlay
                    # file wins (an intentional override), else pinned
                    # (the content matches the catalog sha256 pin), else
                    # a plain local file.
                    row["file_origin"] = ("overlay" if row["overlay"]
                                          else "pinned" if lc["matches_pin"]
                                          else "local")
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
                else:
                    row["file_origin"] = None
                    if newest is not None:
                        # No local recipe file (flagged-task /
                        # catalog-only row): the commissioning lifecycle
                        # is undefined, but the service's run is still its
                        # evidence - there is no local content to gate it
                        # against.
                        ok = newest["result"] == "success"
                        row["evidence"] = "verified" if ok else "failing"
                        row["evidence_color"] = "green" if ok else "red"
                        row["evidence_date"] = (newest["started_at"] or "")[:10]
                        row["evidence_run_id"] = newest["id"]
            selected = inspector_state["key"] if inspector_drawer.value \
                else None
            for row in rows:
                row["selected"] = (row["key"] == selected)
            if inspector_state["key"] is not None and inspector_drawer.value:
                render_inspector()
            apply_filters()

        columns = BASE_COLUMNS + (CATALOG_COLUMNS if url is not None else [])
        table = ui.table(columns=columns, rows=rows).classes("w-full")
        table.add_slot("body", ROW_BODY)
        refresh_evidence()
        ui.timer(REFRESH_INTERVAL, refresh_evidence)

        search_input.on_value_change(lambda _e: apply_filters())
        origin_select.on_value_change(lambda _e: apply_filters())
        state_select.on_value_change(lambda _e: apply_filters())
        if country_select is not None:
            country_select.on_value_change(lambda _e: apply_filters())

        def on_row_click(e) -> None:
            """A row click opens the inspector drawer (ROW_BODY's
            rowclick CustomEvent; the bare-detail js_handler, the same
            contract as the rowaction buttons and the dashboard's
            Quick-Detail rowclick). Clicking the already-open row again
            closes the drawer."""
            detail = e.args if isinstance(e.args, dict) else {}
            key = detail.get("key")
            if key is None:
                return
            if inspector_state["key"] == key and inspector_drawer.value:
                close_inspector()
                return
            inspector_state["key"] = key
            inspector_state["sig"] = None
            render_inspector(force=True)
            inspector_drawer.show()
            # Highlight the selected row immediately (the ~2 s poll
            # re-asserts the flag; without this the highlight lags a
            # poll behind the click).
            for row in rows:
                row["selected"] = (row["key"] == key)
            apply_filters()

        table.on("rowclick", on_row_click,
                 js_handler="(event) => emit(event.detail)")

        def _on_key(e) -> None:
            if e.action.keydown and e.key.escape and inspector_drawer.value:
                close_inspector()

        ui.keyboard(on_key=_on_key)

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
