# -*- coding: utf-8 -*-
"""Shared Playwright locator resolution for pause-context candidates.

The pause context stores candidates as ``{"locatorType", "arguments"}``
dicts. This module maps those dicts to live Playwright locators and probes
them (``count`` + ``is_visible``) so the UI can verify a candidate against
the paused page without acting on it.
"""

from . import recipe_safety
from .interrupt import RunInterrupted

PROBE_LOCATOR_METHODS = recipe_safety.LOCATOR_METHODS
PROBE_CHAIN_METHODS = frozenset({
    "first", "last", "nth", "filter", "get", "content_frame",
    "frame_locator",
})
PROBE_METHODS = PROBE_LOCATOR_METHODS | PROBE_CHAIN_METHODS
_TERMINAL_METHODS = ((recipe_safety.SAFETY_METHOD_ALLOWLIST - PROBE_METHODS)
                     | recipe_safety.PLAYWRIGHT_RESERVED
                     | recipe_safety.RESERVED_METHODS)


def validate_probe_methods(methods):
    if not isinstance(methods, list) or not methods:
        raise ValueError("candidate methods must be a non-empty list")
    names = []
    for entry in methods:
        if not isinstance(entry, dict):
            raise ValueError("method entry must be a dict")
        name = entry.get("method")
        if not isinstance(name, str) or not name or name.startswith("_"):
            raise ValueError("method entry has invalid method name")
        arguments = entry.get("arguments")
        if arguments is not None and not isinstance(arguments, list):
            raise ValueError("method arguments must be a list")
        if name not in PROBE_METHODS:
            raise ValueError(f"method {name!r} is not allowed for read-only probes")
        names.append(name)
    if names[0] not in PROBE_LOCATOR_METHODS:
        raise ValueError("probe chain must start with a locator method")
    return methods


def extract_locator_prefix(methods):
    if not isinstance(methods, list) or not methods:
        raise ValueError("candidate methods must be a non-empty list")
    prefix = []
    for entry in methods:
        if not isinstance(entry, dict):
            raise ValueError("method entry must be a dict")
        name = entry.get("method")
        if not isinstance(name, str) or not name or name.startswith("_"):
            raise ValueError("method entry has invalid method name")
        if name in PROBE_METHODS:
            prefix.append(entry)
            continue
        if name in _TERMINAL_METHODS:
            break
        raise ValueError(f"method {name!r} is not allowed in a locator prefix")
    return validate_probe_methods(prefix)


def valid_locator_prefix(methods):
    try:
        validate_probe_methods(methods)
        return True
    except ValueError:
        return False


def prepare_probe_candidate(candidate):
    if not isinstance(candidate, dict):
        raise ValueError("candidate must be a dict")
    has_type = "locatorType" in candidate and candidate.get("locatorType") is not None
    has_methods = "methods" in candidate and candidate.get("methods") is not None
    if has_type and has_methods:
        raise ValueError("candidate cannot specify both locatorType and methods")
    if has_methods:
        return {"methods": extract_locator_prefix(candidate["methods"])}
    if not has_type:
        raise ValueError("candidate locatorType or methods is missing")
    return candidate


_GET_BY_TYPES = frozenset({
    "get_by_role",
    "get_by_text",
    "get_by_label",
    "get_by_title",
    "get_by_id",
})


def _resolve_get_by_id(target, kwargs):
    try:
        fn = target.get_by_id
    except AttributeError:
        fn = None
    if callable(fn):
        return fn(**kwargs)
    id_val = kwargs.get("id")
    if not isinstance(id_val, str) or not id_val:
        raise ValueError("get_by_id requires a non-empty string id")
    escaped = id_val.replace("\\", "\\\\").replace("'", "\\'")
    return target.locator(f"[id='{escaped}']")


def _arguments(entry):
    arguments = entry.get("arguments")
    if arguments is None:
        arguments = []
    if arguments and all(isinstance(argument, dict) for argument in arguments):
        kwargs = {}
        for argument in arguments:
            kwargs.update(argument)
        return [], kwargs
    return arguments, {}


def _property_or_call(attribute, args, kwargs, name):
    if callable(attribute):
        return attribute(*args, **kwargs)
    if args or kwargs:
        raise ValueError(f"property {name!r} does not accept arguments")
    return attribute


def _locator_from_methods(page, methods):
    validate_probe_methods(methods)
    current = page
    for entry in methods:
        name = entry["method"]
        if name == "get_by_id":
            arguments = entry.get("arguments") or []
            if not all(isinstance(argument, dict) for argument in arguments):
                raise ValueError("method arguments must be a list of dicts")
            kwargs = {}
            for argument in arguments:
                kwargs.update(argument)
            current = _resolve_get_by_id(current, kwargs)
            continue
        args, kwargs = _arguments(entry)
        if name == "locator":
            current = current.locator(*args, **kwargs)
        elif name == "get_by_role":
            current = current.get_by_role(*args, **kwargs)
        elif name == "get_by_label":
            current = current.get_by_label(*args, **kwargs)
        elif name == "get_by_text":
            current = current.get_by_text(*args, **kwargs)
        elif name == "get_by_title":
            current = current.get_by_title(*args, **kwargs)
        elif name == "get_by_placeholder":
            current = current.get_by_placeholder(*args, **kwargs)
        elif name == "get_by_test_id":
            current = current.get_by_test_id(*args, **kwargs)
        elif name == "first":
            current = _property_or_call(current.first, args, kwargs, name)
        elif name == "last":
            current = _property_or_call(current.last, args, kwargs, name)
        elif name == "nth":
            current = current.nth(*args, **kwargs)
        elif name == "filter":
            current = current.filter(*args, **kwargs)
        elif name == "get":
            current = _property_or_call(current.get, args, kwargs, name)
        elif name == "content_frame":
            current = _property_or_call(current.content_frame, args, kwargs, name)
        elif name == "frame_locator":
            current = current.frame_locator(*args, **kwargs)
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
        if locator_type == "get_by_role":
            return page.get_by_role(**arguments)
        if locator_type == "get_by_text":
            return page.get_by_text(**arguments)
        if locator_type == "get_by_label":
            return page.get_by_label(**arguments)
        return page.get_by_title(**arguments)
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
