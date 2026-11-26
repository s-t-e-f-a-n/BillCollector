# -*- coding: utf-8 -*-
"""Deterministic recipe trainer for manual capture traces (track 2).

Turns a manual session's phase B capture trace (the ``capture_trace.json``
the runner writes to the run data dir) into a recipe YAML proposal for
human review. No LLM in the loop: the mapping is fully deterministic, so
the same trace always trains the same proposal, and the output is gated by
:func:`billcollector.recipes.validate_recipe` (an invalid result is a
reported error; the raw trace stays in the runfiles).

The generated recipe is the semi-automatic intervention shape:
``goto <start URL>`` (when the session had one), then a single
``wait_user`` that covers everything before capture (the challenge, the
login), then the mapped capture events, with the download-triggering step
wrapped in ``expect_download``. Captured navigations are replayed as
``goto`` steps: the trace URLs are already sanitized (host + path, no
query tokens) and are stable while the session cookie is valid. Clicks
inside challenge frames belong to the pre-capture phase and are skipped.

The trainer never writes a recipe file: applying the proposal is the
recipe editor's existing save path. The offline codegen helper
(``helpers/BillCollectorCreateRecipe_pw.py``) stays for dev use; for
in-service re-authoring the manual session's capture supersedes its
workflow (same production profile, real downloads, no separate login).
"""

import yaml
from urllib.parse import urlsplit

from helpers import VARIABLE_LABELS

from .recipes import validate_recipe
from .redaction import sanitize_url

# Clicks/changes/navigations inside the challenge frame belong to the
# pre-capture phase and are not replayed: the challenge is passed again
# per run through the ``wait_user`` login step.
_CHALLENGE_MARKER = "challenges.cloudflare.com"

# ARIA roles that carry a name and are valid ``get_by_role`` arguments
# (a subset of Playwright's ``get_by_role`` role literals).
_CLICK_ROLES = frozenset({
    "button", "checkbox", "combobox", "link", "menuitem", "option",
    "radio", "switch", "tab", "textbox",
})

# Schemes a ``goto`` step can replay (the trace URLs are already
# sanitized to host + path; about:/chrome-error:/blob: are not pages).
_GOTO_SCHEMES = frozenset({"http", "https"})


def train_recipe(trace, service, start_url=None):
    """Deterministic capture trace -> recipe YAML proposal.

    ``trace`` is the parsed ``capture_trace.json`` payload (the runner's
    ``_ManualCapture._write_trace`` shape). Returns ``(ok, error, text)``:
    on success ``text`` is the validated proposal YAML, on failure
    ``error`` is a structured message and ``text`` is None. A malformed
    trace never raises: an untrainable trace is a result. The trace must
    hold at least one download event (a trace without downloads has no
    collection flow to train) and at least one mappable event.
    """
    if not isinstance(trace, dict):
        return False, "trace is not a capture payload", None
    events = trace.get("events")
    if not isinstance(events, list):
        return False, "trace has no events list", None
    if not any(isinstance(e, dict) and e.get("type") == "download" for e in events):
        return False, "trace has no download events", None
    key = _service_key(service)
    if not key:
        return False, "no service name for the recipe", None
    items, notes = _map_events(events, key)
    if not items:
        return False, "trace has no mappable events (all skipped)", None
    steps = _build_steps(items, key, start_url)
    description = (f"Generated from manual capture (run {trace.get('run_id')}) "
                   "- review, then save to activate")
    if notes:
        description += "; " + "; ".join(notes[:5])
        if len(notes) > 5:
            description += f"; {len(notes) - 5} more"
    doc = {
        "$schema": "recipe-pw-schema.yaml",
        "services": [{"serviceName": key, "description": description,
                      "steps": steps}],
    }
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True,
                          default_flow_style=False)
    ok, error, _ = validate_recipe(text)
    if not ok:
        return False, f"generated recipe does not validate: {error}", None
    return True, None, text


def _service_key(service):
    """The recipe service key: normalized like the recipe file names."""
    if not isinstance(service, str):
        return ""
    return service.strip().lower().replace(" ", "_")


def _clean_text(value):
    """One captured metadata string as recipe text: whitespace-collapsed
    and non-empty. Text with variable delimiters is rejected (the variable
    gate would fail on it) so the candidate falls through to the next."""
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split()).strip()
    if not value or "{{" in value or "}}" in value:
        return ""
    return value


def _label_of(el):
    """The element's human-readable identity (for step descriptions)."""
    for key in ("name", "label", "text"):
        value = _clean_text(el.get(key))
        if value:
            return value
    return ""


def _variable_for(label):
    """The credential variable of a field label via the codegen helper's
    keyword map (``VARIABLE_LABELS``); None when no keyword matches."""
    label = _clean_text(label)
    if not label:
        return None
    lowered = label.casefold()
    for variable, keywords in VARIABLE_LABELS.items():
        if any(keyword in lowered for keyword in keywords):
            return variable
    return None


def _click_methods(el):
    """Locator candidate for a click (the pagestate scan's candidate
    priorities: role + name, then label, then text), or None when no
    candidate can be formed."""
    role = _clean_text(el.get("role"))
    name = _clean_text(el.get("name"))
    label = _clean_text(el.get("label"))
    text = _clean_text(el.get("text"))
    if role in _CLICK_ROLES and name:
        return [{"method": "get_by_role",
                 "arguments": [{"role": role}, {"name": name},
                               {"exact": True}]}]
    if label:
        return [{"method": "get_by_label",
                 "arguments": [{"text": label}, {"exact": True}]}]
    if text:
        return [{"method": "get_by_text",
                 "arguments": [{"text": text}, {"exact": True}]}]
    return None


def _fill_locator(el):
    """Locator candidate for a filled field (label, then the textbox role
    with its accessible name), or None when no candidate can be formed."""
    label = _clean_text(el.get("label"))
    name = _clean_text(el.get("name"))
    tag = _clean_text(el.get("tag")).lower()
    if label:
        return [{"method": "get_by_label",
                 "arguments": [{"text": label}, {"exact": True}]}]
    if tag in ("input", "textarea") and name:
        return [{"method": "get_by_role",
                 "arguments": [{"role": "textbox"}, {"name": name},
                               {"exact": True}]}]
    return None


def _goto_url(url):
    """A sanitized trace URL as a ``goto`` target, or None when it is not
    replayable (empty, unparseable, or a non-http scheme)."""
    url = url.strip() if isinstance(url, str) else ""
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in _GOTO_SCHEMES or not parts.netloc:
        return None
    return url


def _map_events(events, service):
    """Map the trace events (chronological) to recipe items.

    Returns ``(items, notes)``: each item is a dict with ``kind`` (goto /
    click / fill / waituser) plus the material for its step (a wrapped
    item is the trigger of a download, wrapped in ``expect_download``);
    ``notes`` are the short skip reasons for the proposal's service
    description.
    """
    items = []
    notes = []
    produced = []
    for i, event in enumerate(events):
        index = None
        if not isinstance(event, dict):
            notes.append("malformed event skipped")
        else:
            etype = event.get("type")
            if etype == "navigation":
                index = _map_navigation(i, event, events, produced, items, notes)
            elif etype == "click":
                index = _map_click(event, items, notes)
            elif etype == "change":
                index = _map_change(event, service, items, notes)
            elif etype == "download":
                _mark_download_trigger(items, service)
            else:
                notes.append("unknown event skipped")
        produced.append(index)
    return items, notes


def _map_navigation(i, event, events, produced, items, notes):
    """One navigation record. The attach-time record (index 0) is the page
    the user was on when capture started: the ``wait_user`` login step
    covers it. A later navigation replaces the click that triggered it
    (the sanitized URL is stable while the session cookie is valid) or
    stands alone as a ``goto`` step."""
    if i == 0:
        return None
    url = _goto_url(event.get("url"))
    if url is None:
        notes.append("navigation skipped (no replayable URL)")
        return None
    if _CHALLENGE_MARKER in url:
        notes.append("challenge navigation skipped")
        return None
    previous = events[i - 1]
    if isinstance(previous, dict) and previous.get("type") == "click":
        index = produced[i - 1]
        if index is not None:
            item = items[index]
            if item["kind"] == "click":
                if item["wrapped"]:
                    return None  # download trigger: the navigation is its side effect
                items[index] = {"kind": "goto", "url": url, "wrapped": False}
                return index
    items.append({"kind": "goto", "url": url, "wrapped": False})
    return len(items) - 1


def _map_click(event, items, notes):
    """One click event: a click step from the element metadata, skipped
    inside challenge frames, deduplicated when repeated (double-click)."""
    el = event.get("el")
    if not isinstance(el, dict):
        notes.append("click skipped (malformed element)")
        return None
    if _CHALLENGE_MARKER in (el.get("url") or ""):
        notes.append("challenge-frame click skipped")
        return None
    methods = _click_methods(el)
    if methods is None:
        notes.append(f"click on <{el.get('tag') or '?'}> skipped (no locator candidate)")
        return None
    if items and items[-1]["kind"] == "click" and items[-1]["methods"] == methods:
        return len(items) - 1  # double-click: the first identical step stays
    items.append({"kind": "click", "methods": methods, "wrapped": False,
                  "label": _label_of(el)})
    return len(items) - 1


def _map_change(event, service, items, notes):
    """One change event. A text field whose label matches a credential
    keyword becomes a ``fill`` with the variable; any other field becomes
    a ``wait_user`` review step (its value is never captured, by design).
    Non-text changes (select, checkbox) carry no replayable value and are
    skipped."""
    el = event.get("el")
    if not isinstance(el, dict):
        notes.append("change skipped (malformed element)")
        return None
    if _CHALLENGE_MARKER in (el.get("url") or ""):
        return None
    tag = _clean_text(el.get("tag")).lower()
    if tag not in ("input", "textarea"):
        notes.append(f"change on <{tag or '?'}> skipped (value not replayable)")
        return None
    label = _clean_text(el.get("label")) or _clean_text(el.get("name"))
    variable = _variable_for(el.get("label"))
    locator = _fill_locator(el)
    if variable is not None and locator is not None:
        items.append({"kind": "fill", "methods": locator,
                      "value": variable, "label": label})
    else:
        target = label or "the unlabeled form field"
        items.append({"kind": "waituser",
                      "prompt": f"{service}: fill {target} manually, then resume"})
    return len(items) - 1


def _mark_download_trigger(items, service):
    """Wrap the step that triggered a download in ``expect_download``:
    the nearest preceding click, or the ``goto`` whose page load
    auto-downloads. An intervening user action (fill / wait_user) ends
    the search; with no candidate, a manual ``wait_user`` trigger is
    emitted instead."""
    for index in range(len(items) - 1, -1, -1):
        item = items[index]
        if item["kind"] in ("fill", "waituser"):
            return
        if item["kind"] in ("click", "goto") and not item.get("wrapped"):
            item["wrapped"] = True
            return
    items.append({"kind": "waituser",
                  "prompt": f"{service}: trigger the download manually, then resume"})


def _build_steps(items, service, start_url):
    """The step list: the ``goto`` + ``wait_user`` skeleton, the mapped
    items, and the closing ``close`` (step numbers continue through the
    ``expect_download`` nesting, as in the shipped recipes)."""
    steps = []
    counter = {"n": 0}

    def step_number():
        counter["n"] += 1
        return counter["n"]

    url = sanitize_url(start_url) if isinstance(start_url, str) and start_url.strip() else None
    if url:
        steps.append({"step": step_number(), "description": f"Open {url}",
                      "methods": [{"method": "goto",
                                   "arguments": [{"url": url}]}]})
    steps.append({"step": step_number(),
                  "description": "Manual login (pass any challenge).",
                  "methods": [{"method": "wait_user", "arguments": [{
                      "prompt": (f"{service}: log in manually (pass any "
                                 "challenge), then resume")}]}]})
    for item in items:
        if item["kind"] == "goto":
            methods = [{"method": "goto", "arguments": [{"url": item["url"]}]}]
            description = f"Navigate to {item['url']}"
        elif item["kind"] == "click":
            methods = item["methods"] + [{"method": "click"}]
            description = f"Click {item['label']}" if item["label"] else "Click"
        elif item["kind"] == "fill":
            label = item["label"] or "the field"
            steps.append({"step": step_number(),
                          "description": f"Fill {label}: {item['value']}",
                          "methods": item["methods"] + [{
                              "method": "fill",
                              "arguments": [{"value": item["value"]}]}]})
            continue
        else:  # waituser
            steps.append({"step": step_number(), "description": item["prompt"],
                          "methods": [{"method": "wait_user",
                                       "arguments": [{"prompt": item["prompt"]}]}]})
            continue
        if item.get("wrapped"):
            outer_step = step_number()
            inner = {"step": step_number(),
                     "description": description, "methods": methods}
            steps.append({"step": outer_step,
                          "description": "Download the document.",
                          "methods": [{"method": "expect_download"}],
                          "steps": [inner]})
        else:
            steps.append({"step": step_number(),
                          "description": description, "methods": methods})
    steps.append({"step": step_number(), "description": "Close the page.",
                  "methods": [{"method": "close"}]})
    return steps
