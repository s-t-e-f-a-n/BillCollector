# -*- coding: utf-8 -*-
"""Shared layout for the daemon UI (M2 chunk D2).

A flat header - app icon + name + version chip on the left, a
"Daemon active" pill (pulsing emerald dot) and a **System** pill on
the right - and a left menu (Dashboard, Tasks, Recipes, Downloads,
Settings - each with a Material icon) that highlights the page
currently open. Every protected page calls :func:`build_layout` first,
so all pages share one frame (locked decision 14) and the dark theme
(:func:`apply_theme`) applied here.

The version chip's hover tooltip explains the resolved version string
(release tag / commits ahead / bare hash / dev, from
``__version_note__``); the daemon pill's tooltip carries the scheduler
state and the version string. The chip is neutral (slate) for an exact
release tag and amber for any deviation, so a non-release build is
visibly one.

The **System** pill (dashboard UI round 2, D2b) is the operator's
system-wide setup check: a click opens (or reopens) the result panel
immediately with the last known result (``setup_check.local_refresh``)
or a "no check yet — running now" placeholder while the cache is
empty, and always kicks a bounded background re-check
(``setup_check.request_recheck``, skip-if-busy). The click never
awaits the network: on completion the updater re-renders the panel
while it is still open (tracked via the dialog's ``value`` - a close
arrives as ``False``) and sets the pill to green ``System OK`` or
amber ``N issue(s)`` (a pass that errors resets it to the neutral
``System``); the pill keeps its current label until the pass
completes (the check is operator-initiated, never automatic). Pages
 pass their ``db`` for the pill to be clickable; without it the pill
 renders inert and :func:`build_layout` returns a no-op handle.

 The pill also reflects page loads (the D2b trigger matrix): on any
 page load with a ``db``, the last known state is applied immediately
 (the last-known summary - no "Checking…" flash while the cache is
 warm) or the "Checking…" state is shown while the cache is still
 empty, and a bounded background re-check is kicked only when the
 cache is empty, dirty, or older than ``setup_check.STALE_AFTER``
 seconds.

  The left menu is collapsible (dashboard UI round 2, D6): a
 ``chevron_left`` button in the header, left of the app icon, toggles
 the drawer between 176 px (labels visible) and 64 px (icons centered,
 labels hidden, each item carrying a tooltip with its page name). The
 choice is read from ``app.storage.user["sidebar_collapsed"]`` at layout
 build (default expanded) and written back on every toggle, so a page
 reload keeps it. Round 3 (D7): the drawer uses the native Quasar box
 (the ``nicegui-drawer`` container class is removed - it adds 16 px of
 padding) and the menu items zero their horizontal padding (``!px-0``),
 so the rows span the drawer width and the full labels fit at 176/64 px.
"""

import asyncio
import json
import time
from collections.abc import Callable
from datetime import datetime

from nicegui import app as nicegui_app
from nicegui import ui

from .. import __is_release__, __version__, __version_note__
from .. import secrets as secret_store
from ..db import Database
from . import setup_check
from .setup_check import (
    local_refresh,
    render_setup_content,
    request_recheck,
    request_sync,
    system_check_summary,
)
from .theme import apply_theme, pill

MENU_ITEMS = (
    ("Dashboard", "/", "dashboard"),
    ("Recipes", "/recipes", "code"),
    ("Downloads", "/downloads", "download"),
    ("Settings", "/settings", "settings"),
)


class _SystemPill:
    """The header's System pill handle (round 2, D2b).

    Exposes the pill's update primitives to the hook pages (the
    page-load wiring and the trigger-matrix hooks): ``refresh_local()``
    applies a fresh local state (no network), ``request_recheck()``
    kicks one bounded network pass (skip-if-busy), and
    ``apply_state(result)`` applies a check result (panel re-render
    while open + pill summary; a ``None`` result resets the pill to
    neutral). All methods are no-ops for the handle returned by a page
    without a ``db``."""

    def __init__(self, refresh_local: Callable[[], None] | None = None,
                 request_recheck: Callable[[], None] | None = None,
                 apply_state: Callable[[dict | None], None] | None =
                 None) -> None:
        self._refresh_local = refresh_local
        self._request_recheck = request_recheck
        self._apply_state = apply_state

    def refresh_local(self) -> None:
        """Apply the fresh local state (no network)."""
        if self._refresh_local is not None:
            self._refresh_local()

    def request_recheck(self) -> None:
        """Kick one bounded network pass (skip-if-busy)."""
        if self._request_recheck is not None:
            self._request_recheck()

    def apply_state(self, result: dict | None) -> None:
        """Apply a check result to the panel and the pill."""
        if self._apply_state is not None:
            self._apply_state(result)


def _page_load_recheck_due() -> bool:
    """The trigger matrix's page-load row (round 2, D2b): a bounded
    background network pass is due at page load only when the cache is
    empty, dirty, or older than ``STALE_AFTER`` seconds. Read under the
    state machine's lock (state transitions and cache reads only -
    never held during network I/O)."""
    with setup_check.lock:
        if setup_check.result is None:
            return True
        if setup_check.dirty:
            return True
        return (time.monotonic() - setup_check.checked_at
                > setup_check.STALE_AFTER)


def build_layout(active: str = "", daemon_running: bool = True,
                 db: Database | None = None) -> _SystemPill:
    """Render the shared header + left menu (call at the top of a page).

    ``active`` is the name of the menu entry for the current page; its
    item is highlighted. ``daemon_running`` feeds the header pill's
    state (the scheduler's ``running`` flag where the page has it in
    scope); it defaults to ``True`` so pages without the scheduler keep
    the active pill. ``db`` (when given) makes the header's **System**
    pill clickable - a click opens the panel immediately with the last
    known result and kicks the background re-check (the D2b click
    contract); without it the pill renders inert. Returns the page's
    :class:`_SystemPill` handle (a no-op handle without ``db``).
    """
    apply_theme()
    # The check-completion updater marshals its UI work from the worker
    # thread onto this event loop (every page handler - sync or async -
    # runs on the loop, so the loop is always running at layout build);
    # the client is captured here because the marshaled callback runs
    # without a slot context of its own and has to re-enter the page's
    # UI slot by name.
    loop = asyncio.get_running_loop()
    client = ui.context.client

    # Collapsible sidebar (round 2 D6): the state is read from the
    # per-browser-session user storage at layout build (default
    # expanded) and written back on every toggle.
    collapsed = bool(nicegui_app.storage.user.get("sidebar_collapsed",
                                                  False))

    with ui.header().classes(
            "items-center justify-between bg-slate-950 "
            "border-b border-slate-800 shadow-none").mark("header"):
        with ui.row().classes("items-center gap-2"):
            sidebar_toggle = ui.button(icon="chevron_left").props(
                "flat dense").mark("sidebar-toggle")
            with sidebar_toggle:
                toggle_tip = ui.tooltip(
                    "Expand menu" if collapsed else "Collapse menu")
            ui.icon("receipt_long").classes("text-xl text-emerald-400")
            ui.label("BillCollector").classes(
                "text-lg font-semibold text-slate-100")
            chip_text = "text-slate-400" if __is_release__ else "text-amber-400"
            ui.label(__version__).classes(
                f"rounded bg-slate-800 px-1.5 py-0.5 font-mono "
                f"text-[10px] {chip_text}").tooltip(__version_note__)
        with ui.row().classes("items-center gap-2"):
            with ui.element("div").classes(
                    f"flex items-center gap-2 "
                    f"{pill('emerald' if daemon_running else 'slate')}") \
                    .tooltip(
                        f"Scheduler {'active' if daemon_running else 'stopped'}"
                        f" - BillCollector {__version__}"):
                ui.html('<span class="inline-block h-2 w-2 rounded-full '
                        'animate-pulse bg-emerald-500"></span>'
                        if daemon_running else
                        '<span class="inline-block h-2 w-2 rounded-full '
                        'bg-slate-600"></span>')
                ui.label("Daemon active"
                         if daemon_running else "Daemon stopped")

            if db is not None:
                active_pill = ui.element("div").classes(
                    f"flex items-center cursor-pointer select-none gap-2 "
                    f"{pill('sky')}") \
                    .mark("active-sessions-pill") \
                    .tooltip("Active runs — click to open session")
                with active_pill:
                    active_dot = ui.html(
                        '<span class="inline-block h-2 w-2 rounded-full '
                        'bg-sky-400"></span>')
                    active_count = ui.label("").mark("active-sessions-count")
                    active_menu = ui.menu().mark("active-sessions-menu")
                active_pill.on("click", active_menu.open)
                active_pill.set_visibility(False)
                active_sig = {"sig": None}

                def _refresh_active_sessions() -> None:
                    active_runs = db.list_active_runs()
                    waiting_runs = db.list_waiting_runs()
                    n_waiting = len(waiting_runs)
                    n_active = len(active_runs)
                    waiting_ids = {r["id"] for r in waiting_runs}
                    sig = tuple(
                        (r["id"], r["task_id"], r["id"] in waiting_ids)
                        for r in active_runs)
                    if sig == active_sig["sig"]:
                        return
                    active_sig["sig"] = sig
                    if n_active == 0:
                        active_pill.set_visibility(False)
                        active_menu.clear()
                        return
                    if n_waiting > 0:
                        hue = "amber"
                        dot_cls = "bg-amber-400 animate-pulse"
                        label = f"{n_waiting} Waiting"
                    else:
                        hue = "sky"
                        dot_cls = "bg-sky-400 animate-pulse"
                        label = f"{n_active} Running"
                    active_pill.classes(
                        replace=f"flex items-center cursor-pointer "
                                f"select-none gap-2 {pill(hue)}")
                    active_dot.set_content(
                        f'<span class="inline-block h-2 w-2 rounded-full '
                        f'{dot_cls}"></span>')
                    active_count.set_text(label)
                    active_pill.set_visibility(True)
                    active_menu.clear()
                    with active_menu:
                        for r in active_runs:
                            t = (db.get_task(r["task_id"])
                                 if r["task_id"] is not None else None)
                            if t is not None:
                                t_label = (f"{t['service']} / "
                                           f"{t['user'] or '—'}")
                            else:
                                t_label = "(deleted)"
                            rid = r["id"]
                            ui.menu_item(
                                f"Run {rid} · {t_label}",
                                on_click=lambda _e=None, rid=rid:
                                    ui.navigate.to(f"/runs/{rid}"),
                            ).mark(f"active-session-item-{rid}")

                _refresh_active_sessions()
                ui.timer(2.0, _refresh_active_sessions)

            with ui.element("form").props('method="post" action="/logout"'):
                ui.button("Sign out", icon="logout") \
                    .props('type="submit" flat dense').mark("logout-button")

            # The System pill: the system-wide setup check (all tasks),
            # operator-initiated (round 2, D2b). It starts neutral; a
            # click opens (or reopens) the panel immediately with the
            # last known result (or a "no check yet" placeholder while
            # the cache is empty) and kicks a bounded background
            # re-check (skip-if-busy). The click never awaits the
            # network: on completion the updater re-renders the panel
            # while it is still open and colors the pill green (no
            # issues) or amber (N issues); a pass that errors resets
            # the pill to the neutral "System".
            system_pill = ui.element("div").classes(
                f"flex items-center cursor-pointer select-none gap-2 "
                f"{pill('slate')}") \
                .mark("system-pill").tooltip(
                    "System setup check: vault, catalog, and every "
                    "task's readiness")
            with system_pill:
                ui.html('<span class="inline-block h-2 w-2 rounded-full '
                        'bg-slate-600"></span>')
                system_pill_label = ui.label("System").mark(
                    "system-pill-label")

            if db is not None:
                setup_dialog = None
                setup_content = None
                sync_btn = None
                sync_status = None
                shown_sig = None
                shown_pill = None
                panel_open = False
                placeholder_shown = False

                def _on_sync_click(_e=None) -> None:
                    """Run the selected provider's optional sync action."""
                    sync_label = secret_store.provider(db).sync_label or "provider"
                    sync_subject = ("Vault" if sync_label == "Sync vault"
                                    else sync_label)
                    sync_btn.disable()
                    sync_status.set_text(
                        f"Syncing {sync_subject.lower()}…") \
                        .classes("text-xs text-amber-300")

                    def apply_sync(outcome) -> None:
                        try:
                            with client:
                                sync_btn.enable()
                                if outcome.get("state") == "ok":
                                    stamp = datetime.now() \
                                        .strftime("%H:%M:%S")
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
                                 on_recheck=_schedule_state)

                def _open_panel() -> None:
                    """Open (or lazily create) the persistent result
                    panel (round 2, D2 fix): one dialog for the page's
                    lifetime, marked ``setup-dialog``; its content
                    column is swapped in place, never recreated (no
                    close/delete/re-open flash). The column sits on an
                    opaque ``ui.card`` surface (round 3) - a bare column
                    inside a dialog has no background, so the page
                    shows through the text. The **Sync vault** row is
                    part of the card, above the swapped content column,
                    so it survives every in-place re-render (the
                    content swap clears only the column's children).
                    The dialog's ``value`` is its open flag - a
                    user-initiated close arrives as a value change to
                    False - which tracks ``panel_open`` for the
                    completion re-render."""
                    nonlocal setup_dialog, setup_content, sync_btn, \
                        sync_status, panel_open
                    if setup_dialog is None:
                        with ui.dialog() as setup_dialog:
                            setup_dialog.mark("setup-dialog")
                            with ui.card().classes("w-[640px]"):
                                with ui.row().classes(
                                        "w-full items-center gap-3"):
                                    sync_label = \
                                        secret_store.provider(db).sync_label
                                    sync_btn = ui.button(
                                        sync_label or "Sync provider", icon="sync") \
                                        .props("flat dense no-caps") \
                                        .mark("setup-sync-btn")
                                    with sync_btn:
                                        ui.tooltip(
                                            "Run the provider's sync action; "
                                            "a new setup check follows")
                                    sync_status = ui.label("").classes(
                                        "text-xs") \
                                        .mark("setup-sync-status")
                                setup_content = ui.column().classes(
                                    "w-full gap-2")

                        def on_panel_value(e) -> None:
                            nonlocal panel_open
                            panel_open = bool(e.value)

                        setup_dialog.on_value_change(on_panel_value)
                        sync_btn.on("click", _on_sync_click)
                    current_sync_label = \
                        secret_store.provider(db).sync_label
                    sync_btn.visible = bool(current_sync_label)
                    if current_sync_label:
                        sync_btn.set_text(current_sync_label)
                    setup_dialog.open()
                    panel_open = True

                def _render_content(outcome: dict | None) -> None:
                    """Swap the panel's content in place: delete the
                    content column's children and render ``outcome``
                    (or the "no check yet" placeholder while the cache
                    is empty). The placeholder carries no ``setup-*``
                    result markers, so a poll waiting for the
                    completion re-render keeps waiting."""
                    _open_panel()
                    for child in list(setup_content.default_slot.children):
                        child.delete()
                    with setup_content:
                        if outcome is None:
                            ui.label("Check setup").classes("text-h6")
                            ui.label(
                                "No check yet — running now"
                            ).classes("m-2 text-slate-400")
                        else:
                            render_setup_content(outcome)

                def _content_signature(outcome: dict) -> str:
                    """The panel-content signature (round 2, D2 change
                    guard): the result's JSON plus the last-checked
                    wall-clock timestamp - the "Checked HH:MM:SS"
                    line's source, which advances on every completed
                    pass (an errored one included), so a fresh pass
                    always re-renders an open panel."""
                    with setup_check.lock:
                        wall = setup_check.checked_at_wall
                    return (json.dumps(outcome, sort_keys=True,
                                       default=str)
                            + "|" + (wall.isoformat() if wall else ""))

                def _apply_state(outcome: dict | None) -> None:
                    """Apply a completed pass (or an error reset) to the
                    panel and the pill. Runs on the event loop (the
                    worker-thread completion path marshals here); the
                    element updates are wrapped because the kicking
                    page may have unloaded mid-check (the cache update
                    in request_recheck happens either way). The D2
                    change guard skips redundant work: the panel is
                    re-rendered in place only when the content
                    signature changed, and the pill only when its
                    summary changed."""
                    nonlocal shown_sig, shown_pill, placeholder_shown
                    try:
                        with client:
                            if outcome is not None:
                                sig = _content_signature(outcome)
                                if panel_open and sig != shown_sig:
                                    _render_content(outcome)
                                    shown_sig = sig
                                    placeholder_shown = False
                                label, hue = system_check_summary(outcome)
                            else:
                                label, hue = "System", "slate"
                            if (label, hue) != shown_pill:
                                system_pill.classes(
                                    replace="flex items-center "
                                    "cursor-pointer select-none gap-2 "
                                    f"{pill(hue)}")
                                system_pill_label.set_text(label)
                                shown_pill = (label, hue)
                    except Exception:
                        pass

                def _schedule_state(outcome: dict | None) -> None:
                    """The request_recheck updater: it runs in the
                    worker thread, so marshal the panel/pill update
                    onto the page's event loop."""
                    loop.call_soon_threadsafe(_apply_state, outcome)

                def on_system_check(_e) -> None:
                    """System pill click (round 2, D2 fix): open (or
                    reopen) the panel immediately with the last known
                    result (or the "no check yet" placeholder while the
                    cache is empty) and kick one bounded background
                    re-check (skip-if-busy). The click never awaits the
                    network: on completion the updater re-renders the
                    panel while it is still open and sets the pill's
                    summary (a pass that errors resets the pill to
                    neutral). A re-click with unchanged content
                    renders nothing - ``open()`` is a no-op on the
                    already-open dialog (one open, no flash)."""
                    nonlocal shown_sig, placeholder_shown
                    _open_panel()
                    outcome = local_refresh(db)
                    if outcome is not None:
                        sig = _content_signature(outcome)
                        if sig != shown_sig:
                            _render_content(outcome)
                            shown_sig = sig
                            placeholder_shown = False
                    elif not placeholder_shown:
                        _render_content(None)
                        placeholder_shown = True
                        shown_sig = None
                    request_recheck(db, updater=_schedule_state)

                def _refresh_local() -> None:
                    """The handle's local refresh (no network): re-apply
                    the fresh local state to the panel (while open) and
                    the pill; a still-empty cache is left as-is."""
                    outcome = local_refresh(db)
                    if outcome is not None:
                        _apply_state(outcome)

                system_pill.on("click", on_system_check)
                handle = _SystemPill(
                    refresh_local=_refresh_local,
                    request_recheck=lambda: request_recheck(
                        db, updater=_schedule_state),
                    apply_state=_apply_state)

                # Page load (round 2, D2b trigger matrix): the pill
                # shows the last known summary immediately (no
                # "Checking…" flash while the cache is warm) or the
                # "Checking…" state while the cache is empty, and one
                # bounded background re-check is kicked only when the
                # cache is empty, dirty, or older than STALE_AFTER; the
                # completion updater above re-applies the result on top.
                load_outcome = local_refresh(db)
                if load_outcome is not None:
                    _apply_state(load_outcome)
                else:
                    system_pill_label.set_text("Checking…")
                if _page_load_recheck_due():
                    request_recheck(db, updater=_schedule_state)
            else:
                handle = _SystemPill()

    drawer = ui.left_drawer(value=True).classes(
        "border-r border-slate-800 bg-slate-950").mark("left-menu")
    # The NiceGUI container class adds 16 px padding that leaves no room
    # for the labels (round 3, D7); drop it for a plain Quasar drawer box.
    drawer.classes(remove="nicegui-drawer")
    menu_items: list[tuple[str, ui.item, ui.link, ui.label,
                           ui.tooltip]] = []

    def apply_sidebar(state: bool) -> None:
        """Apply the collapsed/expanded drawer state (round 2 D6):
        64 px with centered icons, hidden labels, and the per-item
        name tooltips when collapsed; 176 px with labels when
        expanded. The active-item highlight is untouched. The width
        is a Quasar prop (a Number, unitless): assigning it directly
        in the element's props dict is what the drawer component
        actually consumes - an inline ``style`` width would not."""
        drawer.props["width"] = 64 if state else 176
        for _name, _item, link, label, tip in menu_items:
            if state:
                label.classes("hidden")
                link.classes("justify-center")
                tip.props(remove="disable")
            else:
                label.classes(remove="hidden")
                link.classes(remove="justify-center")
                tip.props("disable")

    def on_sidebar_toggle(_e) -> None:
        """Sidebar toggle click (round 2 D6): flip the collapsed
        state, persist it to the user storage, and re-apply it to the
        drawer and the menu items."""
        nonlocal collapsed
        collapsed = not collapsed
        nicegui_app.storage.user["sidebar_collapsed"] = collapsed
        toggle_tip.set_text(
            "Expand menu" if collapsed else "Collapse menu")
        apply_sidebar(collapsed)

    sidebar_toggle.on("click", on_sidebar_toggle)

    with drawer:
        with ui.list().props("dense").classes("w-full p-1"):
            for name, path, icon in MENU_ITEMS:
                item = ui.item()
                if name == active:
                    item.classes(
                        "m-1 rounded-md border border-emerald-500/20 "
                        "bg-emerald-500/10 text-emerald-400 !px-0")
                else:
                    item.classes(
                        "m-1 rounded-md text-slate-400 "
                        "hover:bg-slate-900 hover:text-slate-200 !px-0")
                with item:
                    item_tip = ui.tooltip(name)
                    link = ui.link(target=path).classes(
                        "w-full flex flex-nowrap items-center gap-2 "
                        "text-inherit no-underline")
                    with link:
                        ui.icon(icon).classes("text-xl shrink-0")
                        label = ui.label(name).classes(
                            "min-w-0 whitespace-nowrap overflow-hidden "
                            "text-ellipsis")
                item.mark(f"menu-{name.lower()}")
                menu_items.append((name, item, link, label, item_tip))

    apply_sidebar(collapsed)
    return handle
