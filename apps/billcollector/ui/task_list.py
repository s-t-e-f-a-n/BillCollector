# -*- coding: utf-8 -*-
"""Legacy ``/tasks`` route redirecting to the unified Dashboard (``/``)."""

from fastapi import Request
from nicegui import ui

from ..db import Database
from ..scheduler import TaskScheduler
from .auth import require_auth


def register_task_index(db: Database, scheduler: TaskScheduler) -> None:
    """Register the ``/tasks`` redirect to ``/``."""

    @ui.page("/tasks", title="Tasks")
    def task_index(request: Request) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        ui.navigate.to("/")
