# -*- coding: utf-8 -*-
"""Deterministic recipe trainer for manual capture traces (track 2).

Turns a manual session's phase B capture trace (the ``capture_trace.json``
the runner writes to the run data dir) into a recipe YAML proposal for
human review. No LLM in the loop: the mapping is fully deterministic, so
the same trace always trains the same proposal, and the output is gated by
:func:`billcollector.recipes.validate_recipe` (an invalid result is a
reported error; the raw trace stays in the runfiles).

The generated recipe is the semi-automatic intervention shape:
``goto <start URL>``, then a single ``wait_user`` that covers everything
before capture (the challenge, the login), then the mapped capture events,
with the download-triggering step wrapped in ``expect_download``. The start
URL is the session's start URL (the vault item's login URI or the task's
start URL) when the caller supplies one - or records it in the trace
payload - and otherwise falls back to the capture start page (the first
navigation record: the page the user was on when capture started), so the
recipe is self-contained even when the session opened a blank tab.
Captured navigations are replayed as
``goto`` steps: the trace URLs are already sanitized (host + path, no
query tokens) and are stable while the session cookie is valid. Clicks
inside challenge frames belong to the pre-capture phase and are skipped.

The trainer never writes a recipe file: applying the proposal is the
recipe editor's existing save path. The offline codegen helper
(``helpers/BillCollectorCreateRecipe_pw.py``) stays for dev use; for
in-service re-authoring the manual session's capture supersedes its
workflow (same production profile, real downloads, no separate login).
"""

import re
from urllib.parse import urlsplit

from helpers import VARIABLE_LABELS

from . import recipe_yaml
from .login import validate_success
from .login_assembly import build_login_step
from .pagestate import _css_attr_selector
from .recipes import validate_recipe
from .redaction import sanitize_capture_url, sanitize_url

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

# The capture listener truncates a clicked element's text excerpt to this many
# characters (``billcollector.capture._CAPTURE_INSTALLER_JS``). A click whose
# captured text reached the cap targeted a large container, not a real
# control: it is a misclick, dropped as interaction noise.
_CAPTURE_TEXT_CAP = 80


def train_recipe(trace, service, start_url=None, login=None):
    """Deterministic capture trace -> recipe YAML proposal.

    ``trace`` is the parsed ``capture_trace.json`` payload (the runner's
    ``_ManualCapture._write_trace`` shape). Returns ``(ok, error, text)``:
    on success ``text`` is the validated proposal YAML, on failure
    ``error`` is a structured message and ``text`` is None. A malformed
    trace never raises: an untrainable trace is a result. The trace must
    hold at least one download event (a trace without downloads has no
    collection flow to train) and at least one mappable event.

    ``login`` (optional) is a protected-login marker: a dict with a
    ``success`` locator (one of ``login.SUCCESS_KEYS``) and optional positive
    ``max_failures`` / ``timeout_ms`` / ``session_timeout_ms``. When the
    trace holds a login section **and** a marker is supplied, the
    ``wait_user`` login skeleton step is replaced by the assembled phased
    ``login`` block (the shared detection rule); without a marker - or with
    no login section in the trace - the proposal keeps today's ``wait_user``
    step, so the existing flow is a no-change regression. An invalid marker
    is rejected before the proposal is built.

    ``start_url`` resolution: an explicit non-empty ``start_url`` wins;
    otherwise the trace's own ``start_url`` record (the session's start page,
    written by the runner) is used; otherwise the capture start page (the
    first navigation event) is the fallback - see :func:`assemble_events`.
    """
    if not isinstance(trace, dict):
        return False, "trace is not a capture payload", None
    events = trace.get("events")
    if not isinstance(events, list):
        return False, "trace has no events list", None
    if not any(isinstance(e, dict) and e.get("type") == "download" for e in events):
        return False, "trace has no download events", None
    if not (isinstance(start_url, str) and start_url.strip()):
        trace_start = trace.get("start_url")
        if isinstance(trace_start, str) and trace_start.strip():
            start_url = trace_start
    return assemble_events(events, service, start_url, login=login,
                           description_base=(
                               f"Generated from manual capture "
                               f"(run {trace.get('run_id')})"))


def train_recipe_candidates(trace, service, start_url=None, login=None):
    """Deterministic capture trace -> self-describing candidate rows per step.

    Shares the assembly core with :func:`train_recipe` so step numbers and
    top rungs cannot drift from the proposal YAML. Returns
    ``(ok, error, candidates)``.
    """
    if not isinstance(trace, dict):
        return False, "trace is not a capture payload", None
    events = trace.get("events")
    if not isinstance(events, list):
        return False, "trace has no events list", None
    if not any(isinstance(e, dict) and e.get("type") == "download" for e in events):
        return False, "trace has no download events", None
    if not (isinstance(start_url, str) and start_url.strip()):
        trace_start = trace.get("start_url")
        if isinstance(trace_start, str) and trace_start.strip():
            start_url = trace_start
    ok, error, _text, candidates = _assemble_core(
        events, service, start_url, login=login,
        description_base=f"Generated from manual capture (run {trace.get('run_id')})")
    if not ok:
        return False, error, None
    return True, None, candidates


def assemble_events(events, service, start_url=None, login=None,
                    description_base="Generated from a capture"):
    """The shared capture-events -> validated-recipe-YAML assembly core.

    Used by the manual-capture trainer (:func:`train_recipe`) and the offline
    codegen helper's value-safe recorder (the same event shape, one trainer
    maps both). Maps the events to items, detects the login section (when a
    ``login`` marker is supplied), builds the step list (with the assembled
    protected-login block when a section is found), and gates the result
    through :func:`billcollector.recipes.validate_recipe`. Returns
    ``(ok, error, text)``: on success ``text`` is the validated proposal
    YAML; on failure ``error`` is a structured message and ``text`` is
    None. A malformed stream never raises: an untrainable stream is a
    result. ``description_base`` is the provenance prefix of the proposal's
    service description (the caller decides: manual capture vs. the
    recorder); the "review, then save to activate" suffix and the skip
    notes are appended here.

    The ``goto`` skeleton uses ``start_url`` when it is non-empty and
    otherwise falls back to the capture start page (the first replayable
    navigation record, via :func:`_attach_url`), so a recipe trained from
    a session that opened a blank tab still navigates to the page the
    capture began on; a fallback in use is noted in the service
    description. A leading mapped ``goto`` that only arrives at that
    fallback start page is dropped - the skeleton ``goto`` replays it, so
    the recipe navigates there exactly once.
    """
    ok, error, text, _candidates = _assemble_core(
        events, service, start_url, login=login,
        description_base=description_base)
    return ok, error, text


def _assemble_core(events, service, start_url=None, login=None,
                   description_base="Generated from a capture"):
    key = _service_key(service)
    if not key:
        return False, "no service name for the recipe", None, None
    items, notes = _map_events(events, key)
    if not items:
        return False, "trace has no mappable events (all skipped)", None, None
    effective_start = start_url
    if not (isinstance(effective_start, str) and effective_start.strip()):
        effective_start = _attach_url(events)
        if effective_start is not None:
            notes.append("start URL from the capture start page (no "
                         "session start URL)")
            while (items and items[0]["kind"] == "goto"
                   and items[0].get("origin_click") is None
                   and items[0].get("url") == effective_start):
                items.pop(0)  # the skeleton goto replays this navigation
    if not items:
        return False, "trace has no mappable events (all skipped)", None, None
    login_section = None
    if login is not None:
        ok, error = _validate_login_marker(login)
        if not ok:
            return False, error, None, None
        login_section = _find_login_section(items)
        if login_section is None:
            notes.append("login marker supplied but the trace has no "
                         "credential fill; keeping the wait_user login step")
    attach_url = _attach_url(events)
    effective_start_url = (
        sanitize_capture_url(effective_start)
        if isinstance(effective_start, str) and effective_start.strip()
        else None
    )
    has_credential_fills = any(_is_credential_fill(item) for item in items)
    needs_wait_user = False
    if login_section is None:
        if login is not None:
            needs_wait_user = True
        elif (not has_credential_fills
              and effective_start_url and attach_url
              and effective_start_url != attach_url):
            needs_wait_user = True
    candidates = []
    steps = _build_steps(items, key, effective_start,
                         login=login if login_section is not None else None,
                         login_section=login_section,
                         candidates=candidates,
                         include_wait_user=needs_wait_user)
    description = f"{description_base} - review, then save to activate"
    doc = {
        "$schema": "recipe-pw-schema.yaml",
        "services": [{"serviceName": key, "description": description,
                      "steps": steps}],
    }
    text = recipe_yaml.dump_recipe(doc)
    ok, error, _ = validate_recipe(text)
    if not ok:
        return False, f"generated recipe does not validate: {error}", None, None
    return True, None, text, candidates


def preview_yaml(events, service, start_url=None) -> str:
    """Best-effort live YAML preview from a partial capture event list.

    Unlike :func:`train_recipe`, does not require a download event or full
    schema validation, so the session page can show the recipe YAML
    developing step by step after each user action."""
    key = _service_key(service)
    if not key or not isinstance(events, list) or not events:
        return ""
    try:
        items, _notes = _map_events(events, key)
        effective_start = start_url
        if not (isinstance(effective_start, str) and effective_start.strip()):
            effective_start = _attach_url(events)
            if effective_start is not None:
                while (items and items[0]["kind"] == "goto"
                       and items[0].get("origin_click") is None
                       and items[0].get("url") == effective_start):
                    items.pop(0)
        attach_url = _attach_url(events)
        effective_start_url = (
            sanitize_capture_url(effective_start)
            if isinstance(effective_start, str) and effective_start.strip()
            else None
        )
        has_credential_fills = any(_is_credential_fill(item) for item in items)
        needs_wait_user = (
            not has_credential_fills
            and bool(effective_start_url)
            and bool(attach_url)
            and effective_start_url != attach_url
        )
        steps = _build_steps(
            items, key, effective_start, include_wait_user=needs_wait_user)
        doc = {
            "$schema": "recipe-pw-schema.yaml",
            "services": [{
                "serviceName": key,
                "description": "Live capture preview",
                "steps": steps,
            }],
        }
        return recipe_yaml.dump_recipe(doc)
    except Exception:
        return ""


def trace_has_login_section(trace, service):
    """Whether the trace maps to items holding a credential-fill login
    section (the shared detection rule of :func:`assemble_events`).

    ``trace`` is the parsed capture-trace payload (the runner's
    ``capture_trace.json`` or the recorder's sidecar - anything with an
    ``events`` list); ``service`` feeds the mapping's prompts. The
    proposal review panel's visibility predicate and the value-safe
    recorder's marker-prompt gate. A malformed trace is False, never an
    error."""
    events = trace.get("events") if isinstance(trace, dict) else None
    if not isinstance(events, list):
        return False
    items, _notes = _map_events(events, _service_key(service) or service)
    return _find_login_section(items) is not None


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


def _el_summary(el):
    return {
        "tag": _clean_text(el.get("tag")).lower() or None,
        "role": _clean_text(el.get("role")) or None,
        "name": _clean_text(el.get("name")) or None,
        "label": _clean_text(el.get("label")) or None,
        "text": _clean_text(el.get("text")) or None,
    }


def _same_role_count(page_elements, role):
    if not page_elements or not role:
        return 0
    count = 0
    for entry in page_elements:
        if not isinstance(entry, dict):
            continue
        loc = entry.get("locator")
        if isinstance(loc, dict) and loc.get("locatorType") not in (None, "get_by_role"):
            continue
        if _clean_text(entry.get("role")) == role:
            count += 1
    return count


def _click_ladder(el, page_elements=None):
    """Full structural-first locator ladder for a click.

    Returns a list of ``(rung_tag, methods_list)`` tuples in priority order:
    ``get_by_id`` -> ``a[href='...']`` (links only) -> ``get_by_role``
    (expanded to ``filter(has_text)`` + ``first`` when ``page_elements``
    contains multiple same-role elements) -> ``get_by_label`` ->
    ``get_by_text``.
    """
    ladder = []
    el_id = _clean_text(el.get("id"))
    tag = _clean_text(el.get("tag")).lower()
    role = _clean_text(el.get("role"))
    name = _clean_text(el.get("name"))
    label = _clean_text(el.get("label"))
    text = _clean_text(el.get("text"))
    href = _clean_text(el.get("href"))

    if el_id:
        ladder.append(("structural_id", [
            {"method": "get_by_id", "arguments": [{"id": el_id}]},
        ]))
    if (tag == "a" or role == "link") and href:
        clean_href = sanitize_url(href)
        if clean_href and not clean_href.lower().startswith("javascript:"):
            ladder.append(("structural_href", [
                {"method": "locator",
                 "arguments": [{"selector": _css_attr_selector(clean_href)}]},
            ]))
    if role in _CLICK_ROLES and name:
        base_role = {"method": "get_by_role",
                     "arguments": [{"role": role}, {"name": name},
                                   {"exact": True}]}
        if _same_role_count(page_elements, role) > 1:
            has_text = text or name
            ladder.append(("disambiguation", [
                base_role,
                {"method": "filter", "arguments": [{"has_text": has_text}]},
                {"method": "first"},
            ]))
        else:
            ladder.append(("role", [base_role]))
    if label:
        ladder.append(("label", [
            {"method": "get_by_label",
             "arguments": [{"text": label}, {"exact": True}]},
        ]))
    if text:
        ladder.append(("text", [
            {"method": "get_by_text",
             "arguments": [{"text": text}, {"exact": True}]},
        ]))
    return ladder


def _click_methods(el, page_elements=None):
    ladder = _click_ladder(el, page_elements=page_elements)
    return ladder[0][1] if ladder else None


def _fill_ladder(el):
    """Full structural-first locator ladder for a filled field.

    Returns a list of ``(rung_tag, methods_list)`` tuples in priority order:
    ``get_by_id`` -> ``get_by_label`` -> ``get_by_role('textbox')``.
    """
    ladder = []
    el_id = _clean_text(el.get("id"))
    label = _clean_text(el.get("label"))
    name = _clean_text(el.get("name"))
    tag = _clean_text(el.get("tag")).lower()
    if el_id:
        ladder.append(("structural_id", [
            {"method": "get_by_id", "arguments": [{"id": el_id}]},
        ]))
    if label:
        ladder.append(("label", [
            {"method": "get_by_label",
             "arguments": [{"text": label}, {"exact": True}]},
        ]))
    if tag in ("input", "textarea") and name:
        ladder.append(("textbox", [
            {"method": "get_by_role",
             "arguments": [{"role": "textbox"}, {"name": name},
                           {"exact": True}]},
        ]))
    return ladder


def _fill_locator(el):
    ladder = _fill_ladder(el)
    return ladder[0][1] if ladder else None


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


def _attach_url(events):
    """The capture start page: the first replayable, non-challenge
    navigation URL in the stream, or None.

    A capture session can attach on a blank tab, or land on the service
    page as its first action; either way the first real navigation is the
    page the flow began on (the index-0 record :func:`_map_navigation`
    skips as the attach-time page). Non-replayable URLs (about:blank,
    unparseable) and challenge pages are not usable start pages, so the
    scan continues past them.
    """
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "navigation":
            continue
        url = event.get("url")
        if isinstance(url, str) and _CHALLENGE_MARKER in url:
            continue
        target = _goto_url(url)
        if target is not None:
            return target
    return None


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
    last_nav_elements = None
    for i, event in enumerate(events):
        index = None
        if not isinstance(event, dict):
            notes.append("malformed event skipped")
        else:
            etype = event.get("type")
            if etype == "navigation":
                if isinstance(event.get("elements"), list):
                    last_nav_elements = event["elements"]
                index = _map_navigation(i, event, events, produced, items, notes)
            elif etype == "click":
                index = _map_click(event, items, notes,
                                   page_elements=last_nav_elements)
            elif etype == "change":
                index = _map_change(event, service, items, notes)
            elif etype == "download":
                _mark_download_trigger(items, service)
            else:
                notes.append("unknown event skipped")
        produced.append(index)
    return items, notes


_OAUTH_PATH_RE = re.compile(
    r"/(oauth2?|oidc|authorize|saml|sso)(/|$)", re.IGNORECASE)
_OAUTH_QUERY_RE = re.compile(
    r"(^|&)(response_type|redirect_uri|client_id|scope=openid)=", re.IGNORECASE)


def _is_oauth_or_sso_url(url: str) -> bool:
    """True for OAuth2 / OIDC / SAML / SSO authorization redirect URLs that
    carry single-use state/nonce and cannot be replayed directly via goto."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return bool(
        _OAUTH_PATH_RE.search(parts.path or "")
        or _OAUTH_QUERY_RE.search(parts.query or "")
    )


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
    if _is_oauth_or_sso_url(url):
        # OAuth2/OIDC/SSO authorization endpoints require fresh state/nonce
        # from the triggering click; never replay them directly via goto.
        notes.append("oauth/sso navigation skipped")
        return None
    prev_nav_url = None
    for j in range(i - 1, -1, -1):
        prev_ev = events[j]
        if isinstance(prev_ev, dict) and prev_ev.get("type") == "navigation":
            prev_nav_url = _goto_url(prev_ev.get("url"))
            if prev_nav_url is not None:
                break
    if prev_nav_url is not None and url == prev_nav_url:
        # Same-URL SPA/hash navigation (e.g. SAP UI5 #/invoices): keep any
        # triggering click instead of replacing it with a goto that would
        # reload the app's home route.
        return None
    previous = events[i - 1]
    if isinstance(previous, dict) and previous.get("type") == "click":
        index = produced[i - 1]
        if index is not None:
            item = items[index]
            if item["kind"] == "click":
                if item["wrapped"]:
                    return None  # download trigger: the navigation is its side effect
                if index > 0 and items[index - 1]["kind"] == "fill":
                    return None  # form submit click (e.g. login): keep the click, drop redirect goto
                # The navigation is the click's side effect: replay it as a
                # goto, but keep the originating click (``origin_click``) so
                # the login-section rule can recognise a submit click that
                # triggered the navigation (the click, not the fill, submits).
                items[index] = {"kind": "goto", "url": url, "wrapped": False,
                                "origin_click": item}
                return index
    items.append({"kind": "goto", "url": url, "wrapped": False})
    return len(items) - 1


_AUTO_GRACEFUL_RE = re.compile(
    r"(usercentrics|cookie|consent|onetrust|didomi|akzeptieren|zustimmen|"
    r"accept\s+all|schlie(?:ß|ss)en|dismiss|\bclose\b)",
    re.IGNORECASE,
)
_CLOSE_GLYPHS = frozenset({"x", "×", "✕", "✖"})


def _is_auto_graceful_click(el) -> bool:
    """True for clicks that look like optional cookie/consent banners or
    modal/dialog close buttons so they automatically get ``graceful: true``."""
    if not isinstance(el, dict):
        return False
    for key in ("id", "text", "name", "label", "aria_label", "ariaLabel",
                "title", "testid"):
        val = el.get(key)
        if not isinstance(val, str):
            continue
        cleaned = val.strip()
        if not cleaned:
            continue
        if cleaned.lower() in _CLOSE_GLYPHS:
            return True
        if _AUTO_GRACEFUL_RE.search(cleaned):
            return True
    return False


def _map_click(event, items, notes, page_elements=None):
    """One click event: a click step from the element metadata, skipped
    inside challenge frames, deduplicated when repeated (double-click).

    Interaction noise is dropped silently (it is never a standalone step and
    the full trail stays in the sidecar/runfiles): a field-focus click
    (clicking into an ``input``/``textarea`` only focuses it - the value
    interaction is the subsequent ``change``) and a container misclick (a click
    whose captured text hit the truncation cap, i.e. a large container, not a
    real control)."""
    el = event.get("el")
    if not isinstance(el, dict):
        notes.append("click skipped (malformed element)")
        return None
    if _CHALLENGE_MARKER in (el.get("url") or ""):
        notes.append("challenge-frame click skipped")
        return None
    if _clean_text(el.get("tag")).lower() in ("input", "textarea"):
        return None  # field-focus click: the following change is the step
    ladder = _click_ladder(el, page_elements=page_elements)
    if not ladder:
        notes.append(f"click on <{el.get('tag') or '?'}> skipped (no locator candidate)")
        return None
    methods = ladder[0][1]
    if methods[0]["method"] == "get_by_text" and \
            len(_clean_text(el.get("text"))) >= _CAPTURE_TEXT_CAP:
        return None  # container misclick: truncated text, not a real control
    if items and items[-1]["kind"] == "click" and items[-1]["methods"] == methods:
        if event.get("graceful") is True:
            items[-1]["graceful"] = True
        return len(items) - 1  # double-click: the first identical step stays
    explicit_graceful = event.get("graceful")
    is_graceful = (
        bool(explicit_graceful)
        if explicit_graceful is not None
        else _is_auto_graceful_click(el)
    )
    items.append({"kind": "click", "methods": methods,
                  "alternatives": [m for _tag, m in ladder],
                  "ladder": ladder, "el": _el_summary(el),
                  "wrapped": False, "label": _label_of(el),
                  "graceful": is_graceful})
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
    ladder = _fill_ladder(el)
    if variable is not None and ladder:
        items.append({"kind": "fill", "methods": ladder[0][1],
                      "alternatives": [m for _tag, m in ladder],
                      "ladder": ladder, "el": _el_summary(el),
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


# Fill values that mark a credential field (the codegen helper's variable map
# produces these); a run of them plus the submit is the login section.
_CREDENTIAL_VALUES = frozenset({"{{USERNAME}}", "{{PASSWORD}}", "{{OTP}}"})


def _is_credential_fill(item):
    return item["kind"] == "fill" and item.get("value") in _CREDENTIAL_VALUES


def _find_login_section(items):
    """The login section of a mapped item stream, per the shared rule.

    Returns ``(start, end, preparations, submit)`` where the section covers
    ``items[start:end]`` (the submit included): it spans the credential fills
    (which may be interleaved with other items) and ends at the first click
    after the last credential fill (that click is the submit). A ``goto`` that
    replaced such a click (it carries the ``origin_click``) counts as that
    click - the submit triggered the navigation. When nothing follows the last
    fill that is a click or an origin navigation (a plain navigation, or a
    user action), the last credential fill is the terminal-fill submit
    (input-triggered submission) and the other fills are the preparations.
    None when the stream holds no credential fill."""
    fill_indices = [i for i, item in enumerate(items)
                    if _is_credential_fill(item)]
    if not fill_indices:
        return None
    start = fill_indices[0]
    last_fill = fill_indices[-1]
    preparations = [items[i] for i in fill_indices]
    for j in range(last_fill + 1, len(items)):
        item = items[j]
        if item["kind"] == "click":
            return start, j + 1, preparations, item
        if item["kind"] == "goto" and item.get("origin_click") is not None:
            return start, j + 1, preparations, item["origin_click"]
        break
    return start, last_fill + 1, preparations[:-1], items[last_fill]


def _validate_login_marker(login):
    """Check the caller-supplied login marker before building the proposal.

    ``login`` must be a dict with a ``success`` locator that passes
    ``login.validate_success``; the optional ``max_failures`` /
    ``timeout_ms`` / ``session_timeout_ms`` entries must be positive
    integers. Returns ``(ok, error)`` - an invalid marker is a reported
    error before the proposal is built (the builder re-checks on assembly).
    """
    if not isinstance(login, dict) or not isinstance(login.get("success"), dict):
        return False, ("the login marker must be a dict with a 'success' "
                       "locator (selector, or role + name)")
    try:
        validate_success(login["success"])
    except ValueError as error:
        return False, f"invalid login success marker: {error}"
    for key in ("max_failures", "timeout_ms", "session_timeout_ms"):
        if key in login:
            value = login[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                return False, f"login {key} must be a positive integer"
    return True, None


def _login_block(preparations, submit, login, step_number):
    """The assembled protected-login step for a detected login section.

    ``preparations`` are the credential-fill items, ``submit`` the submit
    item (a click, or the terminal fill for input-triggered submission),
    and ``login`` the validated marker dict (``success`` + optional budget
    options). The items are converted to step dicts and handed to the shared
    builder, which numbers them (from the caller's shared counter) and
    self-validates the block."""
    prep_steps = []
    for item in preparations:
        label = item["label"] or "the field"
        prep_steps.append({
            "description": f"Fill {label} for the login.",
            "methods": item["methods"] + [{
                "method": "fill",
                "arguments": [{"value": item["value"]}]}]})
    if submit["kind"] == "click":
        submit_step = {"description": "Submit the login form.",
                       "methods": submit["methods"] + [{"method": "click"}]}
    else:  # terminal fill (input-triggered submission)
        label = submit["label"] or "the field"
        submit_step = {
            "description": f"Fill {label} to submit the login.",
            "methods": submit["methods"] + [{
                "method": "fill",
                "arguments": [{"value": submit["value"]}]}]}
    return build_login_step(
        step_number,
        success=login["success"],
        preparations=prep_steps,
        submit=submit_step,
        max_failures=login.get("max_failures"),
        timeout_ms=login.get("timeout_ms"),
        session_timeout_ms=login.get("session_timeout_ms"))


def _record_candidates(candidates, step_num, item):
    if candidates is None:
        return
    ladder = item.get("ladder") or []
    el_meta = item.get("el") or {}
    for rung_tag, rung_methods in ladder:
        candidates.append({
            "step": step_num,
            "rung": rung_tag,
            "source": "trainer",
            "methods": rung_methods,
            "el": el_meta,
        })


def _append_item_steps(steps, items, step_number, candidates=None):
    """Append the mapped items as steps (the trainer's step mapping core).

    ``goto``/``click`` items become plain steps (a ``wrapped`` item is the
    download trigger, wrapped in ``expect_download``); ``fill`` and
    ``waituser`` items become their own steps. Step numbers come from the
    caller's shared counter."""
    for item in items:
        if item["kind"] == "goto":
            methods = [{"method": "goto", "arguments": [{"url": item["url"]}]}]
            description = f"Navigate to {item['url']}"
        elif item["kind"] == "click":
            methods = item["methods"] + [{"method": "click"}]
            description = f"Click {item['label']}" if item["label"] else "Click"
        elif item["kind"] == "fill":
            label = item["label"] or "the field"
            n = step_number()
            fill_step = {
                "step": n,
                "description": f"Fill {label}: {item['value']}",
                "methods": item["methods"] + [{
                    "method": "fill",
                    "arguments": [{"value": item["value"]}],
                }],
            }
            if item.get("graceful"):
                fill_step["graceful"] = True
            steps.append(fill_step)
            _record_candidates(candidates, n, item)
            continue
        else:  # waituser
            steps.append({"step": step_number(), "description": item["prompt"],
                          "methods": [{"method": "wait_user",
                                       "arguments": [{"prompt": item["prompt"]}]}]})
            continue
        if item.get("wrapped"):
            outer_step = step_number()
            inner_step = step_number()
            inner = {"step": inner_step,
                     "description": description, "methods": methods}
            steps.append({"step": outer_step,
                          "description": "Download the document.",
                          "methods": [{"method": "expect_download"}],
                          "steps": [inner]})
            if item["kind"] == "click":
                _record_candidates(candidates, inner_step, item)
        else:
            n = step_number()
            step_obj = {"step": n, "description": description, "methods": methods}
            if item.get("graceful"):
                step_obj["graceful"] = True
            steps.append(step_obj)
            if item["kind"] == "click":
                _record_candidates(candidates, n, item)


def _build_steps(items, service, start_url, login=None, login_section=None,
                 candidates=None, include_wait_user=True):
    """The step list: the ``goto`` skeleton, the mapped items, and the
    closing ``close`` (step numbers continue through the ``expect_download``
    nesting, as in the shipped recipes).

    With a ``login_section`` (a detected login section plus a validated
    ``login`` marker), the ``wait_user`` is replaced by the assembled
    protected-login block: the pre-section items stay before it, the
    post-section items after it. Otherwise, ``wait_user`` is emitted only
    when ``include_wait_user`` is True (pre-capture manual login/challenge
    occurred before capture attached)."""
    steps = []
    counter = {"n": 0}

    def step_number():
        counter["n"] += 1
        return counter["n"]

    url = sanitize_capture_url(start_url) if isinstance(start_url, str) and start_url.strip() else None
    if url:
        steps.append({"step": step_number(), "description": f"Open {url}",
                      "methods": [{"method": "goto",
                                   "arguments": [{"url": url}]}]})
    if login_section is not None:
        start, end, preparations, submit = login_section
        _append_item_steps(steps, items[:start], step_number, candidates=candidates)
        steps.append(_login_block(preparations, submit, login, step_number))
        _append_item_steps(steps, items[end:], step_number, candidates=candidates)
    else:
        if include_wait_user:
            steps.append({"step": step_number(),
                          "description": "Manual login (pass any challenge).",
                          "methods": [{"method": "wait_user", "arguments": [{
                              "prompt": (f"{service}: log in manually (pass any "
                                         "challenge), then resume")}]}]})
        _append_item_steps(steps, items, step_number, candidates=candidates)
    steps.append({"step": step_number(), "description": "Close the page.",
                  "methods": [{"method": "close"}]})
    return steps
