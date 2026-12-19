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

The **System** pill (dashboard UI redesign) is the operator's
system-wide setup check: clicking it runs
``setup_check.run_setup_check`` for all tasks in a worker thread,
opens the result panel, and sets the pill to green ``System OK`` or
amber ``N issue(s)`` until the next click (it starts neutral ``System``
- the check is operator-initiated, never automatic). Pages pass their
``db`` for the pill to be clickable; without it the pill renders
inert.
"""

import asyncio

from nicegui import ui

from .. import __is_release__, __version__, __version_note__
from ..db import Database
from .setup_check import (
    render_setup_result,
    run_setup_check,
    system_check_summary,
)
from .theme import apply_theme, pill

MENU_ITEMS = (
    ("Dashboard", "/", "dashboard"),
    ("Tasks", "/tasks", "list"),
    ("Recipes", "/recipes", "code"),
    ("Downloads", "/downloads", "download"),
    ("Settings", "/settings", "settings"),
)


def build_layout(active: str = "", daemon_running: bool = True,
                 db: Database | None = None) -> None:
    """Render the shared header + left menu (call at the top of a page).

    ``active`` is the name of the menu entry for the current page; its
    item is highlighted. ``daemon_running`` feeds the header pill's
    state (the scheduler's ``running`` flag where the page has it in
    scope); it defaults to ``True`` so pages without the scheduler keep
    the active pill. ``db`` (when given) makes the header's **System**
    pill clickable - it runs the system-wide setup check (all tasks)
    and shows the result panel; without it the pill renders inert.
    """
    apply_theme()

    with ui.header().classes(
            "items-center justify-between bg-slate-950 "
            "border-b border-slate-800 shadow-none").mark("header"):
        with ui.row().classes("items-center gap-2"):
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

            # The System pill: the system-wide setup check (all tasks),
            # operator-initiated. It starts neutral; a click runs the
            # check in a worker thread, opens the result panel, and
            # colors the pill green (no issues) or amber (N issues)
            # until the next click.
            system_pill = ui.element("div").classes(
                f"cursor-pointer select-none gap-2 {pill('slate')}") \
                .mark("system-pill").tooltip(
                    "System setup check: vault, catalog, and every "
                    "task's readiness")
            with system_pill:
                ui.html('<span class="inline-block h-2 w-2 rounded-full '
                        'bg-slate-600"></span>')
                system_pill_label = ui.label("System").mark(
                    "system-pill-label")
            setup_dialog = None

            async def on_system_check(_e) -> None:
                """System pill click: run the setup check for ALL tasks
                in a worker thread, open the result panel (one dialog
                at a time), and set the pill's summary color."""
                nonlocal setup_dialog
                if db is None:
                    return
                system_pill.props("loading")
                try:
                    result = await asyncio.to_thread(
                        run_setup_check, db, "All", "All")
                finally:
                    system_pill.props(remove="loading")
                if setup_dialog is not None:
                    setup_dialog.close()
                setup_dialog = render_setup_result(result)
                label, hue = system_check_summary(result)
                system_pill.classes(
                    replace=f"cursor-pointer select-none gap-2 "
                    f"{pill(hue)}")
                system_pill_label.set_text(label)

            if db is not None:
                system_pill.on("click", on_system_check)

    with ui.left_drawer(value=True).classes(
            "border-r border-slate-800 bg-slate-950").style(
                "width: 220px").mark("left-menu"):
        with ui.list().props("dense").classes("w-full p-1"):
            for name, path, icon in MENU_ITEMS:
                item = ui.item()
                if name == active:
                    item.classes(
                        "m-1 rounded-md border border-emerald-500/20 "
                        "bg-emerald-500/10 text-emerald-400")
                else:
                    item.classes(
                        "m-1 rounded-md text-slate-400 "
                        "hover:bg-slate-900 hover:text-slate-200")
                with item:
                    with ui.link(name, path).classes(
                            "w-full items-center gap-2 text-inherit "
                            "no-underline"):
                        ui.icon(icon).classes("text-xl")
                item.mark(f"menu-{name.lower()}")
