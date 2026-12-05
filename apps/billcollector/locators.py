# -*- coding: utf-8 -*-
"""Shared Playwright locator resolution for pause-context candidates.

The pause context stores candidates as ``{"locatorType", "arguments"}``
dicts. This module maps those dicts to live Playwright locators and probes
them (``count`` + ``is_visible``) so the UI can verify a candidate against
the paused page without acting on it.
"""

from .interrupt import RunInterrupted

_GET_BY_TYPES = frozenset({
    "get_by_role",
    "get_by_text",
    "get_by_label",
    "get_by_title",
    "get_by_id",
})


def locator_from_candidate(page, candidate):
    """Map one pause candidate dict to a Playwright locator.

    ``get_by_*`` candidates call the matching ``page.get_by_*`` method with
    the candidate arguments as keyword arguments; ``locator`` candidates use
    ``arguments["selector"]``. Anything else raises ``ValueError`` (the UI
    surfaces that as a notify, never a crash).
    """
    if not isinstance(candidate, dict):
        raise ValueError("candidate must be a dict")
    locator_type = candidate.get("locatorType")
    if not isinstance(locator_type, str) or not locator_type:
        raise ValueError("candidate locatorType is missing")
    arguments = candidate.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise ValueError("candidate arguments must be a dict")
    if locator_type in _GET_BY_TYPES:
        return getattr(page, locator_type)(**arguments)
    if locator_type == "locator":
        selector = arguments.get("selector")
        if not isinstance(selector, str) or not selector:
            raise ValueError("locator candidate needs a selector")
        return page.locator(selector)
    raise ValueError(f"unsupported locator type {locator_type!r}")


def probe(page, candidate):
    """Resolve one candidate on the live page without acting on it.

    Returns ``{"matches": int, "visible": bool}`` on success and
    ``{"matches": None, "visible": None}`` when the probe itself fails (a
    failed probe must not kill the pause). A shutdown signal
    (``RunInterrupted``) always propagates.
    """
    try:
        locator = locator_from_candidate(page, candidate)
        matches = int(locator.count())
        visible = locator.first.is_visible()
        return {"matches": matches, "visible": bool(visible)}
    except RunInterrupted:
        raise
    except Exception:
        return {"matches": None, "visible": None}
