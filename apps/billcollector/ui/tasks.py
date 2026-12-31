# -*- coding: utf-8 -*-
"""Task management for the daemon UI (M2 chunk D3.3).

Task CRUD lives on the dashboard as dialogs (no separate page in M2): the
toolbar **Add task** button opens the create dialog (service, user, cron
defaulting to ``0 0 1 * *``, enabled switch, a **Mode** select
(``auto``/``manual``; manual mode runs a user-driven browser session -
manual task mode - and hides the recipe requirement behind a
"not required" label and shows the optional **Start URL** input), and a
row **Edit** button opens the same dialog for an existing task
(service/user read-only, cron + enabled + mode + start URL editable -
the enabled switch is the enable/disable toggle). The per-service recipe
file is derived from the service, shown read-only, and a missing file
warns but does not block creation (locked decision 9; the warning is
suppressed for manual mode, which needs no recipe). Both render their content in a fixed-width
card, since a bare ``q-dialog`` floats its children over the
darkened backdrop where the fields are barely readable. Every change
goes through
``db.create_task`` / ``db.update_task`` + ``scheduler.sync_task`` (the
single task-change hook, C7.1). There is no task deletion in M2:
disabling is the off switch.
"""

import math

from nicegui import ui

from .. import config
from ..db import Database
from ..scheduler import TaskScheduler, cron_trigger

# The cron a new task gets (locked decision 9).
DEFAULT_CRON = "0 0 1 * *"


def _valid_cron(cron: str) -> bool:
    """True when the string parses as a 5-field crontab expression
    (the same parser APScheduler uses for the job trigger)."""
    try:
        cron_trigger(cron)
        return True
    except ValueError:
        return False


def open_task_dialog(db: Database, scheduler: TaskScheduler, refresh,
                     task_id: int | None = None,
                     service: str | None = None,
                     on_saved=None) -> None:
    """Open the create dialog (``task_id`` None) or the edit dialog.

    The content renders in a fixed-width card: a bare ``q-dialog`` floats
    its children over the darkened backdrop, where the labelled fields
    are barely readable and their widths collapse, so the card gives
    them a solid, roomy surface. ``refresh`` re-renders the dashboard
    table so the change is visible without waiting for the ~2 s poll.
    ``service`` (create dialog only) prefills the service input (the
    recipe catalog's "New task" deep link); the recipe-label auto-update
    covers the rest. ``on_saved`` is an optional no-arg callback invoked
    after a successful create/update (before ``refresh()``) - the
    round 2 D2b trigger-matrix hook (the caller passes its layout
    handle's ``request_recheck``)."""
    task = db.get_task(task_id) if task_id is not None else None

    with ui.context.client.content:
        drawer = ui.right_drawer(value=True, fixed=False, elevated=True) \
            .props("overlay bordered width=420") \
            .classes("bg-slate-900 border-l border-slate-800 p-4") \
            .mark("task-drawer")
    closed = {"done": False}

    def close_drawer() -> None:
        if closed["done"]:
            return
        closed["done"] = True
        drawer.hide()
        drawer.delete()

    drawer.on_value_change(lambda e: close_drawer() if not e.value else None)

    with drawer, ui.column().classes("w-full gap-3"):
        if task is None:
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("New task").classes("text-h6")
                ui.button(icon="close", on_click=close_drawer) \
                    .props("flat dense round")
            ui.label("The recipe is shared by all tasks of a service "
                     "(per-service recipe file).").classes("text-slate-400")
            service_input = ui.input(label="Service", value=service) \
                .classes("w-full").mark("task-service")
            user_input = ui.input(label="User").classes("w-full") \
                .mark("task-user")
            cron_input = ui.input(label="Cron", value=DEFAULT_CRON) \
                .classes("w-full").mark("task-cron")
            enabled_switch = ui.switch("Enabled").mark("task-enabled")
            mode_select = ui.select(
                ["auto", "manual"], value="auto", label="Mode") \
                .classes("w-full").mark("task-mode")
            start_url_input = ui.input(label="Start URL (optional)") \
                .classes("w-full").mark("task-start-url")
            recipe_label = ui.label().classes("w-full text-slate-400") \
                .mark("task-recipe")
        else:
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(f"Edit task: {task['service']} / {task['user'] or '—'}"
                         ).classes("text-h6")
                ui.button(icon="close", on_click=close_drawer) \
                    .props("flat dense round")
            service_input = None
            user_input = None
            cron_input = ui.input(label="Cron",
                                   value=task["cron"] or DEFAULT_CRON) \
                .classes("w-full").mark("task-cron")
            enabled_switch = ui.switch("Enabled",
                                       value=bool(task["enabled"])) \
                .mark("task-enabled")
            mode_select = ui.select(
                ["auto", "manual"], value=task["mode"] or "auto",
                label="Mode").classes("w-full").mark("task-mode")
            start_url_input = ui.input(
                label="Start URL (optional)",
                value=task["start_url"] or "") \
                .classes("w-full").mark("task-start-url")
            recipe_label = ui.label().classes("w-full text-slate-400") \
                .mark("task-recipe")

        def update_recipe_label(_e=None) -> None:
            service = (service_input.value if service_input is not None
                       else task["service"])
            if not service:
                recipe_label.text = "Recipe (shared): —"
                return
            path = config.recipe_path_for(service)
            if (mode_select.value or "auto") == "manual":
                recipe_label.text = (
                    f"Recipe (shared): {path.name} "
                    "(not required for manual mode)")
                return
            state = "" if path.exists() else " (missing)"
            recipe_label.text = f"Recipe (shared): {path.name}{state}"

        def update_manual_fields(_e=None) -> None:
            """The Start URL only applies to manual mode (the session
            start page; the vault item URL wins, then a blank tab)."""
            start_url_input.set_visibility(
                (mode_select.value or "auto") == "manual")
            update_recipe_label()

        if service_input is not None:
            service_input.on_value_change(update_recipe_label)
        mode_select.on_value_change(update_manual_fields)
        update_manual_fields()

        window_input = ui.number(
            "Date window (inclusive days)",
            value=task["date_window_days"] if task is not None else 90,
            min=1, step=1,
        ).mark("task-date-window")
        stale_input = ui.number(
            "Stale after days (blank = NULL, 0 = disabled)",
            value=(task["stale_after_days"]
                   if task is not None else 40),
            min=0, step=1,
        ).mark("task-stale-after-days")

        with ui.row().classes("w-full justify-end items-center gap-2"):
            ui.button("Cancel", on_click=close_drawer).props("flat")
            save_btn = ui.button("Save").mark("task-save").props("color=primary")

        def on_save() -> None:
            cron = (cron_input.value or "").strip() or None
            enabled = bool(enabled_switch.value)
            mode = (mode_select.value or "auto").strip()
            start_url = (start_url_input.value or "").strip() or None
            window = window_input.value
            if (isinstance(window, bool) or not isinstance(window, (int, float))
                    or not math.isfinite(window) or window < 1
                    or window != int(window)):
                ui.notify("Date window must be a positive integer", type="negative")
                return
            window = int(window)
            raw_stale = stale_input.value
            if raw_stale is None or raw_stale == "":
                stale_after_days = None
            elif (isinstance(raw_stale, bool)
                    or not isinstance(raw_stale, (int, float))
                    or not math.isfinite(raw_stale) or raw_stale < 0
                    or raw_stale != int(raw_stale)):
                ui.notify(
                    "Stale after days must be blank or a non-negative integer",
                    type="negative")
                return
            else:
                stale_after_days = int(raw_stale)
            if cron is not None and not _valid_cron(cron):
                ui.notify(f"Invalid cron expression: {cron!r}", type="negative")
                return
            if task is None:
                service = (service_input.value or "").strip()
                if not service:
                    ui.notify("Service is required", type="negative")
                    return
                user = (user_input.value or "").strip()
                if db.get_task_by_service_user(service, user) is not None:
                    ui.notify(f"Task {service} / {user or '—'} already exists",
                              type="warning")
                    return
                recipe = config.recipe_path_for(service)
                # recipe_file left NULL: the runner resolves the
                # overlay-aware path at run time.
                new_id = db.create_task(
                    service, user,
                    enabled=enabled, cron=cron, date_window_days=window,
                    profile_dir=str(config.profile_dir_for(service, user)),
                    mode=mode, start_url=start_url,
                    stale_after_days=stale_after_days)
                scheduler.sync_task(new_id)
                ui.notify(f"Task {service} / {user or '—'} created")
                # Manual tasks run without a recipe (the session is the
                # authoring path), so the missing-recipe warning is
                # auto-only.
                if mode != "manual" and not recipe.exists():
                    ui.notify(f"Recipe file {recipe.name} is missing: the run "
                              "will fail until a recipe exists", type="warning")
            else:
                db.update_task(task_id, cron=cron, enabled=int(enabled),
                               date_window_days=window, mode=mode,
                               start_url=start_url,
                               stale_after_days=stale_after_days)
                scheduler.sync_task(task_id)
                ui.notify(f"Task {task['service']} / {task['user'] or '—'} "
                          "updated")
            if on_saved is not None:
                on_saved()
            refresh()
            close_drawer()

        save_btn.on("click", on_save)
