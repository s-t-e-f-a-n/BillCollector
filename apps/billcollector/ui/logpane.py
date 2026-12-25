# -*- coding: utf-8 -*-
"""The shared run log pane (M2 chunk D4.1c).

Extracted from the dashboard (D2.3) so the task detail page reuses the
exact same behavior: a ``ui.log`` element that shows a run's log file
content once, then follows the orchestrator's live stdout lines (D2.2)
for the selected run only. The pane keeps at most ~2000 lines (spec).

The dashboard (UI redesign) opts in to level-aware views
(``with_levels=True``): besides the all-lines view the pane keeps an
errors-only and a warnings-only view, running counts, and per-view line
lists (the log section's Copy action). Level classification is by
content markers (the pane receives raw runner stdout lines, some of
which carry no level token); an error beats a warning on the same
line. The default single-view behavior is unchanged, so the task
detail page is unaffected.
"""

import re
from pathlib import Path

from nicegui import ui

from ..orchestrator import Orchestrator

# The log pane keeps at most this many lines (spec: ~2000).
LOG_MAX_LINES = 2000

# Structured Python logger prefix: ``%(asctime)s %(name)s %(levelname)s ...``
# When present, the explicit level token is authoritative so a WARNING
# message containing "Client error: 400" is not misclassified as an error.
_STRUCTURED_LEVEL_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+\S+\s+"
    r"(CRITICAL|ERROR|WARNING|WARN|INFO|DEBUG)\b"
)

# Fallback content markers for unstructured stdout lines (case-insensitive;
# error wins over warning).
ERROR_MARKERS = ("error", "traceback", "exception")
WARNING_MARKERS = ("warning",)


def classify_level(line: str) -> str:
    """The level of one log line: ``error`` / ``warning`` / ``info``."""
    match = _STRUCTURED_LEVEL_RE.match(line)
    if match:
        level = match.group(1)
        if level in ("CRITICAL", "ERROR"):
            return "error"
        if level in ("WARNING", "WARN"):
            return "warning"
        return "info"
    low = line.lower()
    if any(marker in low for marker in ERROR_MARKERS):
        return "error"
    if any(marker in low for marker in WARNING_MARKERS):
        return "warning"
    return "info"


class LogPane:
    """A ``ui.log`` pane that follows one run at a time.

    With ``with_levels`` the pane keeps three views - all lines, errors
    only, warnings only (the latter two hidden until selected via
    :meth:`set_view`) - plus running counts and per-view line lists;
    the default single view keeps today's behavior exactly.
    """

    def __init__(self, orchestrator: Orchestrator,
                 max_lines: int = LOG_MAX_LINES,
                 with_levels: bool = False) -> None:
        self.orchestrator = orchestrator
        self.selected_run_id = None
        self.with_levels = with_levels
        self.log = ui.log(max_lines=max_lines).classes("w-full h-64")
        if with_levels:
            self.log_error = ui.log(max_lines=max_lines).classes(
                "hidden w-full h-64")
            self.log_warning = ui.log(max_lines=max_lines).classes(
                "hidden w-full h-64")
            self.views = {"all": self.log, "error": self.log_error,
                          "warning": self.log_warning}
            self.lines = {"all": [], "error": [], "warning": []}
            self.error_count = 0
            self.warning_count = 0
            self._max_lines = max_lines
        orchestrator.add_log_subscriber(self._on_line)

    def follow(self, run) -> None:
        """Follow ``run`` (a Run row, or None): show its log file
        content, then the live lines of that run only."""
        self.selected_run_id = run["id"] if run is not None else None
        self.log.clear()
        if self.with_levels:
            self.log_error.clear()
            self.log_warning.clear()
            self.lines = {"all": [], "error": [], "warning": []}
            self.error_count = 0
            self.warning_count = 0
        if run is not None and run["log_path"]:
            path = Path(run["log_path"])
            if path.exists():
                for line in path.read_text(encoding="utf-8",
                                           errors="replace").splitlines():
                    self._push(line)

    def set_view(self, name: str) -> None:
        """Show one of the level views (``all`` / ``error`` /
        ``warning``) and hide the others (with_levels mode only)."""
        for view, log_el in self.views.items():
            if view == name:
                log_el.classes(remove="hidden")
            else:
                log_el.classes("hidden")

    def _push(self, line: str) -> None:
        """One line into the active view(s); in levels mode also into
        the classified view (counts + per-view lists, trimmed)."""
        self.log.push(line)
        if not self.with_levels:
            return
        self.lines["all"].append(line)
        level = classify_level(line)
        if level == "error":
            self.log_error.push(line)
            self.lines["error"].append(line)
            self.error_count += 1
        elif level == "warning":
            self.log_warning.push(line)
            self.lines["warning"].append(line)
            self.warning_count += 1
        for lines in self.lines.values():
            while len(lines) > self._max_lines:
                lines.pop(0)

    def _on_line(self, task_id: int, run_id, line: str) -> None:
        """Live lines (D2.2) for the followed run only."""
        if run_id is not None and run_id == self.selected_run_id:
            self._push(line)

    def close(self) -> None:
        """Unregister the subscriber (call on client disconnect)."""
        self.orchestrator.remove_log_subscriber(self._on_line)
