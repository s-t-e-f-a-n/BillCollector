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


def _resolve_get_by_id(target, kwargs):
    fn = getattr(target, "get_by_id", None)
    if callable(fn):
        return fn(**kwargs)
    id_val = kwargs.get("id")
    if not isinstance(id_val, str) or not id_val:
        raise ValueError("get_by_id requires a non-empty string id")
    escaped = id_val.replace("\\", "\\\\").replace("'", "\\'")
    return target.locator(f"[id='{escaped}']")


def _locator_from_methods(page, methods):
    if not isinstance(methods, list) or not methods:
        raise ValueError("candidate methods must be a non-empty list")
    current = page
    for entry in methods:
        if not isinstance(entry, dict):
            raise ValueError("method entry must be a dict")
        method_name = entry.get("method")
        if not isinstance(method_name, str) or not method_name or method_name.startswith("_"):
            raise ValueError("method entry has invalid method name")
        arguments = entry.get("arguments")
        if arguments is None:
            arguments = []
        if not isinstance(arguments, list):
            raise ValueError("method arguments must be a list")
        if method_name == "get_by_id":
            if not all(isinstance(a, dict) for a in arguments):
                raise ValueError("method arguments must be a list of dicts")
            kwargs = {}
            for d in arguments:
                kwargs.update(d)
            current = _resolve_get_by_id(current, kwargs)
            continue
        attr = getattr(current, method_name, None)
        if attr is None:
            raise ValueError(f"unsupported method {method_name!r}")
        if callable(attr):
            if arguments and all(isinstance(a, dict) for a in arguments):
                kwargs = {}
                for d in arguments:
                    kwargs.update(d)
                current = attr(**kwargs)
            elif not arguments:
                current = attr()
            else:
                current = attr(*arguments)
        else:
            if arguments:
                raise ValueError(f"property {method_name!r} does not accept arguments")
            current = attr
    return current


def locator_from_candidate(page, candidate):
    """Map one pause candidate dict to a Playwright locator.

    Accepts either the chain ``{"methods": [...]}`` form (one recipe step's
    ``methods:`` list) or the legacy ``{"locatorType", "arguments"}`` form.
    Carrying both keys is ambiguous and raises ``ValueError``.
    """
    if not isinstance(candidate, dict):
        raise ValueError("candidate must be a dict")
    has_type = "locatorType" in candidate and candidate.get("locatorType") is not None
    has_methods = "methods" in candidate and candidate.get("methods") is not None
    if has_type and has_methods:
        raise ValueError("candidate cannot specify both locatorType and methods")
    if has_methods:
        return _locator_from_methods(page, candidate["methods"])
    locator_type = candidate.get("locatorType")
    if not isinstance(locator_type, str) or not locator_type:
        raise ValueError("candidate locatorType is missing")
    arguments = candidate.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise ValueError("candidate arguments must be a dict")
    if locator_type == "get_by_id":
        return _resolve_get_by_id(page, arguments)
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
