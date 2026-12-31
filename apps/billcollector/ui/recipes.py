# -*- coding: utf-8 -*-
"""The per-service recipe editor page (M2 chunk D5.3).

``/recipes/<service>``: a CodeMirror YAML editor that loads the
per-service recipe file (shared by all tasks of the service - shown
explicitly with the service's task list), a read-only step-tree sidebar
(D5.1 ``parse_steps``, re-parsed on edit, a broken YAML document is
marked instead of rendered), **Validate** (inline result, run again on
save), and **Save** = validate -> ``save_recipe`` (writes the local
recipe file only; it never commits - publishing is the explicit,
quality-gated **Contribute / Push** action). After a successful save
the page offers a **Run now** button per task of the service (the D3
action, one click away).

M3 chunk S2.3 (decision 7): opened with ``?run=<run_id>`` (the
session page's **Repair recipe** link), the editor preloads the
**failure panel** from the run's ``pause_context``: the failure
screenshot (``/runfiles`` URL), the failed step (number, description,
expected locator chain, error), and the candidate rows (n, role, name,
locator type) each with a **Use** button. **Use** replaces the failed
step's locator prefix with the candidate's locator
(``apply_candidate_to_step``) and the editor reloads with the
 rewritten YAML - the operator can fine-tune, then the existing
 Validate -> Save -> git commit flow. Not applicable (the picker is
 disabled with a hint, the YAML path): a non-``step_failed`` pause
 (``wait_user``, ``download_failed``), a missing/corrupt context, a
 context without a step number, or a step the replacement does not
 apply to (no locator prefix, nested ``expect_download`` step).
 D1/D5: while the run is still ``waiting`` with its control socket
 live, each candidate row offers a **Test** button (one ``locator_test``
 request, the result rendered inline: match count + visibility), and a
 liveness line invites testing the candidates against the current page;
 for an ended run the same line states when the candidates were scanned
 (the pause context's ``deadline_at``) and that the live page may have
 changed since.

Manual task mode 3f: opened with ``?proposal=<run_id>`` (the session
page's **Review generated recipe** link), the editor preloads the
session's trained **recipe proposal** (``recipe_proposal.yaml`` in the
run's data dir, written by the session-end trainer when the capture
trace held a download event) with a banner - the editor stays fully
editable (the operator fine-tunes), and the existing Validate -> Save
-> git commit flow activates it. A missing run or a run without a
proposal file shows a hint and the current recipe instead.

C7 proposal review: on the same ``?proposal=<run_id>``, when the run's
capture trace holds a credential-fill login section (the trainer's
shared detection rule), a **protected-login panel** renders above the
proposal: the post-login success marker input (a CSS selector, or
``role:<role>:<name>``) plus an optional ``max_failures``, and a
**Train protected login** action that re-runs the session-end trainer
on the run's trace with the marker (the trace stays in the run's data
dir), writes the validated login-block proposal back to the run's
proposal file, and reloads it into the editor. Without the panel, the
preloaded proposal keeps the manual ``wait_user`` login; saving always
goes through the existing ``save_recipe`` gate.

Goto-first contract (sparring-window Step 8): the gate rejects a
service block whose first step is not a ``goto`` (the auto run opens a
blank page; the recipe is the only navigation source). When
Validate/Save fails with that contract error, the result area offers a
repair: a URL input (prefilled once with the vault item's login URI,
fetched live - the manual session's start-page source - and empty when
the vault cannot be reached) and a **Prepend goto** action that
inserts the goto step at the top of the edited document, renumbers all
steps (outer + nested, the trainer's convention), re-serializes the
editor, and re-runs the gate.

Recipe Library W5 (the pre-install preview stage): when the service
has no local recipe file and the catalog (Recipe Library W1) carries
an entry for it, the page renders the read-only **detailed view** of
the catalog recipe instead of the editor: the entry's name,
description, origin badge, version, ``updated`` and ``source`` link,
the step summary (what the recipe does, in reading order - D5.1
``parse_steps``), the trust note (the recipe runs with the task's
vault credentials - read it before installing), an **Install** action
(opens the shared diff review; only its explicit confirmation writes and
reloads the page into the editor) and a **New task** deep link (``/?new_task=<service>``). The
``?proposal=`` preload is editor-only and never runs for the preview.
 A failed recipe-file fetch renders the error line above the unchanged
 missing-file editor state (the table keeps offering Install); a
 missing entry or a disabled catalog leaves the empty state untouched.

 Recipe Library W6 (the catalog card on the editor): when the service
 has a local recipe file and the catalog carries an entry for it, the
 editor page renders a small **catalog card** under the header row:
 the entry's origin badge, display version, ``updated``, ``source``
 link, and the row state against the local file (``catalog.row_state``
 - installed / update_available, the file exists in this branch). When
 ``update_available``, the card offers an **Update** action with the
 shared diff review (only explicit confirmation writes and reloads the
 page, so the editor shows the reviewed file). One bounded index fetch on page load (the same
 worker-thread trade-off as the /recipes table, W4); a failed fetch, a
 missing entry, or a disabled catalog leave the editor untouched - the
 card adds to it, never replaces it.
 """

import asyncio
import copy
import difflib
import json
import re
from datetime import datetime

import yaml
from fastapi import Request
from nicegui import ui
from nicegui.core import get_loop

from .. import catalog, config, doctor, gitcommit, iso_countries, recipe_yaml
from .. import recipes as recipe_mod
from .. import version as bc_version
from ..control import ControlClient, ControlError
from ..db import Database
from ..login import validate_success
from ..locators import extract_locator_prefix, prepare_probe_candidate
from ..orchestrator import Orchestrator
from ..recipes import (apply_candidate_to_step, is_goto_contract_error,
                        load_recipe, parse_steps, prepend_goto_step,
                        resolve_repair_step_number, save_recipe,
                        validate_recipe)
from ..runner import MANUAL_PROPOSAL_FILENAME, MANUAL_TRACE_FILENAME
from ..trainer import train_recipe, trace_has_login_section
from ..secrets import CredentialProviderError
from .auth import require_auth
from .catalog_review import open_review, vault_login_uris
from .layout import build_layout
from .runfiles import runfile_url
from .session import control_sock_alive, run_state
from .theme import ACTION_ICONS

_FOOTER_LINK_KEYWORDS = (
    "impressum", "datenschutz", "privacy", "agb", "faq", "cookie",
    "kontakt", "rechtliche hinweise", "nutzungsbedingungen",
    "barrierefreiheit", "legal", "terms",
)

_LOCATOR_PRIORITY = {
    "get_by_label": 0,
    "get_by_placeholder": 1,
    "get_by_role": 2,
    "get_by_test_id": 3,
    "get_by_id": 4,
    "get_by_text": 5,
    "locator": 6,
}

_CLICK_LOCATOR_PRIORITY = {
    "get_by_role": 0,
    "get_by_label": 1,
    "get_by_text": 2,
    "get_by_placeholder": 3,
    "get_by_test_id": 4,
    "get_by_id": 5,
    "locator": 6,
}

_LOCATOR_REASONS = {
    "get_by_label": "Matches by visible field label — resilient to layout changes",
    "get_by_placeholder": "Matches by field placeholder text",
    "get_by_role": "Matches by semantic role and name — resilient to layout changes",
    "get_by_test_id": "Matches by stable test ID attribute",
    "get_by_id": "Matches by element ID",
    "get_by_text": "Matches by visible text",
    "locator": "Matches by CSS selector — may break on layout changes",
}

_DATE_OR_PDF_RE = re.compile(
    r"(\b\d{8}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{2}\.\d{2}\.\d{4}\b|\.pdf\b)",
    re.IGNORECASE,
)


def _recommendation_reason(locator_type: str | None) -> str:
    return _LOCATOR_REASONS.get(
        str(locator_type or ""),
        "Matches this element on the page",
    )


def generalize_download_candidate(cand: dict) -> tuple[dict, str] | None:
    """Detect date- or filename-stamped download link labels and return a
    stable ``(locator_dict, stable_label)`` pair using ``first: True``.

    Returns ``None`` when the candidate does not look like a date- or
    PDF-stamped link."""
    if not isinstance(cand, dict):
        return None
    name = str(cand.get("name") or "").strip()
    if not name or not _DATE_OR_PDF_RE.search(name):
        return None
    # Strip trailing filename segments (e.g. 20261125_Leistungsabrechnung.pdf)
    cleaned = re.sub(r"\S+\.pdf\b", "", name, flags=re.IGNORECASE)
    # Strip standalone date stamps
    cleaned = re.sub(
        r"\b(?:\d{8}|\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})\b", "", cleaned)
    # Split on common separators and pick the most descriptive remaining segment
    parts = [
        p.strip(" -–—_:·|/")
        for p in re.split(r"[–—|·]|(?:\s-\s)", cleaned)
    ]
    parts = [
        p for p in parts
        if p and p.lower() not in {"pdf", "pdf laden", "download", "herunterladen"}
    ]
    stable = max(parts, key=len) if parts else cleaned.strip(" -–—_:·|/")
    if len(stable) < 3:
        return None
    role = str(cand.get("role") or "link").strip().lower() or "link"
    locator = {
        "locatorType": "get_by_role",
        "arguments": {"role": role, "name": stable},
        "first": True,
    }
    return locator, stable

_FILL_ROLES = frozenset({"textbox", "searchbox", "combobox", "spinbutton"})
_CLICK_ROLES = frozenset({"button", "link", "menuitem", "tab", "checkbox", "radio"})


def _extract_step_action(step: dict | None) -> str:
    """Return the primary action name ('fill', 'click', ...) for a pause step."""
    if not isinstance(step, dict):
        return ""
    actions = step.get("actions")
    if isinstance(actions, list):
        for act in actions:
            if isinstance(act, dict) and act.get("action"):
                return str(act["action"]).strip().lower()
    if step.get("action"):
        return str(step["action"]).strip().lower()
    desc = str(step.get("description") or "").lower()
    if "fill" in desc or "enter" in desc or "type" in desc:
        return "fill"
    if "click" in desc or "press" in desc or "submit" in desc:
        return "click"
    return ""


def _format_failure_error(error) -> str:
    """Format a pause-context error (plain string or structured dict) cleanly."""
    if error is None:
        return ""
    if isinstance(error, dict):
        items = error.get("error")
        if isinstance(items, list) and items:
            first = items[0]
            if isinstance(first, dict):
                method = str(first.get("method") or "step").strip()
                category = str(first.get("category") or "failed").strip()
                if category == "timeout":
                    return f"{method} timed out (element not found on the page)"
                return f"{method} failed ({category})"
        return str(error)
    return str(error).strip()


def _plain_repair_guide(
    step_number: int | None,
    step: dict | None,
    error,
    *,
    live: bool,
) -> str:
    """Plain-English 1-2 sentence explanation of what failed and what to do."""
    step_txt = f"Step {step_number}" if step_number is not None else "This step"
    action = _extract_step_action(step)
    target = ""
    if isinstance(step, dict):
        locs = step.get("locators") or []
        if isinstance(locs, list) and locs and isinstance(locs[0], dict):
            args = locs[0].get("arguments") or {}
            if isinstance(args, dict):
                target = str(
                    args.get("text") or args.get("name") or args.get("selector") or ""
                ).strip()
    if action == "fill":
        what = f"{step_txt} tried to type into"
        kind = "matching input field"
    elif action == "click":
        what = f"{step_txt} tried to click"
        kind = "matching button or link"
    else:
        what = f"{step_txt} looked for"
        kind = "matching element"
    target_part = f" '{target}'" if target else " a page element"
    next_step = "Save & Resume Run" if live else "Save"
    return (
        f"{what}{target_part}, which wasn't found on the page. "
        f"Pick the {kind} below (best matches first), then click {next_step}."
    )


def _rank_and_group_candidates(
    candidates: list[dict],
    step: dict | None,
) -> tuple[list[dict], list[dict]]:
    """Group duplicate locators for the same (role, name) element (keeping
    the best locator in primary and moving alternates to the collapsible
    secondary list), rank by the failed step's expected role and locator
    stability, and separate low-signal footer links and CSS selectors."""
    if not candidates:
        return [], []
    action = _extract_step_action(step)
    prio_map = (
        _CLICK_LOCATOR_PRIORITY if action == "click" else _LOCATOR_PRIORITY
    )
    grouped: dict[tuple[str, str], list[tuple[int, dict]]] = {}
    order: list[tuple[str, str]] = []
    for cand in candidates:
        role = str(cand.get("role") or "").strip().lower()
        name = str(cand.get("name") or "").strip()
        key = (role, name.lower())
        prio = prio_map.get(str(cand.get("locator_type") or ""), 99)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append((prio, cand))

    best_per_element: list[dict] = []
    alternates: list[dict] = []
    for k in order:
        items = sorted(grouped[k], key=lambda item: (item[0], item[1].get("n", 0)))
        best_per_element.append(items[0][1])
        for _p, alt in items[1:]:
            alternates.append(alt)

    expected_roles: frozenset[str] = frozenset()
    if action == "fill":
        expected_roles = _FILL_ROLES
    elif action == "click":
        expected_roles = _CLICK_ROLES

    primary: list[dict] = []
    secondary: list[dict] = []
    for cand in best_per_element:
        role = str(cand.get("role") or "").strip().lower()
        name_l = str(cand.get("name") or "").strip().lower()
        if role == "link" and any(kw in name_l for kw in _FOOTER_LINK_KEYWORDS):
            secondary.append(cand)
        else:
            primary.append(cand)
    secondary.extend(alternates)

    primary.sort(
        key=lambda c: (
            0 if (not expected_roles
                  or str(c.get("role") or "").strip().lower() in expected_roles)
            else 1,
            prio_map.get(str(c.get("locator_type") or ""), 99),
            c.get("n", 0),
        )
    )
    return primary, secondary


def _format_step_list(step_numbers: list[int]) -> str:
    if not step_numbers:
        return "step"
    if len(step_numbers) == 1:
        return f"Step {step_numbers[0]}"
    if len(step_numbers) == 2:
        return f"Steps {step_numbers[0]} and {step_numbers[1]}"
    return "Steps " + ", ".join(str(n) for n in step_numbers[:-1]) + f", and {step_numbers[-1]}"


def apply_candidate_to_matching_steps(
    doc,
    step_number: int | None,
    locator: dict,
    *,
    include_nested: bool = False,
) -> tuple[dict | None, int]:
    """Replace the failed step's locator prefix AND every other step in the
    same service whose leading locator methods match the failed step's old
    locator prefix. Returns ``(new_doc, replaced_count)``."""
    updated, step_numbers = _apply_candidate_with_step_numbers(
        doc, step_number, locator, include_nested=include_nested)
    return updated, len(step_numbers)


def _apply_candidate_with_step_numbers(
    doc,
    step_number: int | None,
    locator: dict,
    *,
    include_nested: bool = False,
) -> tuple[dict | None, list[int]]:
    if not isinstance(doc, dict) or step_number is None:
        return None, []
    services = doc.get("services")
    if not isinstance(services, list):
        return None, []
    replacement_entry = recipe_mod._candidate_method_entry(locator)
    if replacement_entry is None:
        return None, []
    prefix = [replacement_entry]
    if isinstance(locator, dict) and locator.get("first"):
        prefix.append({"method": "first"})

    target_service_idx = None
    old_prefix = None
    for si, svc in enumerate(services):
        if not isinstance(svc, dict):
            continue
        for st in svc.get("steps") or []:
            if not isinstance(st, dict):
                continue
            if st.get("step") == step_number:
                plen = recipe_mod._locator_prefix_len(st)
                if plen > 0:
                    target_service_idx = si
                    old_prefix = (st.get("methods") or [])[:plen]
                break
            if include_nested:
                for child in st.get("steps") or []:
                    if isinstance(child, dict) and child.get("step") == step_number:
                        plen = recipe_mod._locator_prefix_len(child)
                        if plen > 0:
                            target_service_idx = si
                            old_prefix = (child.get("methods") or [])[:plen]
                        break
                if target_service_idx is not None:
                    break
        if target_service_idx is not None:
            break

    if target_service_idx is None or not old_prefix:
        new_doc = apply_candidate_to_step(
            doc, step_number, locator, include_nested=include_nested)
        return (new_doc, [step_number]) if new_doc is not None else (None, [])

    updated = copy.deepcopy(doc)
    steps = updated["services"][target_service_idx].get("steps") or []
    changed: list[int] = []
    for st in steps:
        if not isinstance(st, dict):
            continue
        plen = recipe_mod._locator_prefix_len(st)
        methods = st.get("methods") or []
        if plen > 0 and methods[:plen] == old_prefix:
            st["methods"] = copy.deepcopy(prefix) + list(methods[plen:])
            if isinstance(st.get("step"), int):
                changed.append(st["step"])
        if include_nested:
            for child in st.get("steps") or []:
                if not isinstance(child, dict):
                    continue
                cplen = recipe_mod._locator_prefix_len(child)
                cmethods = child.get("methods") or []
                if cplen > 0 and cmethods[:cplen] == old_prefix:
                    child["methods"] = copy.deepcopy(prefix) + list(cmethods[cplen:])
                    if isinstance(child.get("step"), int):
                        changed.append(child["step"])
    if not changed:
        return None, []
    return updated, changed


def failure_panel_data(run) -> dict:
    """The failure panel data (M3 S2.3), parsed from
    ``Run.pause_context``: the pause's ``reason``, the failed step's
    ``step_number`` and parsed step info (description, the expected
    locator chain), the error, the screenshot's ``/runfiles`` URL, and
    the candidate rows (n, role, name, locator type + the raw
    ``locator`` dict for ``apply_candidate_to_step``).

    ``context`` is None when the column is empty or the JSON is
    corrupt (the panel renders its hint instead); the row's other
    fields degrade to None / [] so a broken context never kills the
    editor."""
    context = None
    if run is not None and run["pause_context"]:
        try:
            context = json.loads(run["pause_context"])
        except (TypeError, ValueError):
            context = None
    if not isinstance(context, dict):
        context = None
    if context is None:
        return {"context": None, "reason": None, "step_number": None,
                "step": None, "error": None, "locator_probe": None,
                "deadline_at": None, "shot_url": None, "candidates": []}
    step = context.get("step")
    shot = context.get("screenshot")
    shot_path = shot.get("path") if isinstance(shot, dict) else None
    candidates = []
    for el in context.get("elements") or []:
        if not isinstance(el, dict):
            continue
        locator = el.get("locator")
        if not isinstance(locator, dict):
            continue
        candidates.append({
            "n": el.get("n"),
            "role": el.get("role"),
            "name": el.get("name"),
            "locator_type": locator.get("locatorType"),
            "locator": locator,
            "rect": el.get("rect") if isinstance(el.get("rect"), dict) else None,
        })
    return {
        "context": context,
        "reason": context.get("reason"),
        "step_number": context.get("step_number"),
        "step": step if isinstance(step, dict) else None,
        "error": context.get("error"),
        "locator_probe": context.get("locator_probe"),
        "deadline_at": context.get("deadline_at"),
        "shot_url": runfile_url(shot_path),
        "candidates": candidates,
    }


def protected_login_panel_data(run, service) -> dict:
    """The protected-login panel's visibility data (C7 proposal
    review), read from the run's capture trace.

    The panel is offered only when the run's ``capture_trace.json``
    maps to items holding a credential-fill login section (the
    trainer's shared detection rule, ``trace_has_login_section``):
    that is the case where the preloaded ``wait_user`` proposal can be
    upgraded to the phased ``login`` block. A missing or unparsable
    trace - or a trace without a login section - yields no panel
    (``{"has_login_section": False}``), never an error."""
    if run is None:
        return {"has_login_section": False}
    trace_path = config.RUN_DIR / str(run["id"]) / MANUAL_TRACE_FILENAME
    try:
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"has_login_section": False}
    return {"has_login_section": trace_has_login_section(trace, service)}


def parse_marker_input(raw):
    """The panel's success-marker input into a login marker.

    ``raw`` is the terminal-free equivalent of the helper's prompt: a
    ``role:<role>:<name>`` value yields a role + name marker, anything
    else a CSS selector. Returns ``(login, error)``: ``login`` is the
    marker dict (``{"success": {...}}``) or None, ``error`` a string
    (the empty input is an error - the Train action requires a
    marker). The parsed marker is validated with
    ``login.validate_success`` before it is returned."""
    raw = (raw or "").strip()
    if not raw:
        return None, "enter a success marker"
    if raw.lower().startswith("role:"):
        parts = raw.split(":", 2)
        if len(parts) != 3 or not parts[1].strip() or not parts[2].strip():
            return None, "the role marker needs the form role:<role>:<name>"
        success = {"role": parts[1].strip(), "name": parts[2].strip()}
    else:
        success = {"selector": raw}
    try:
        validate_success(success)
    except ValueError as error:
        return None, str(error)
    return {"success": success}, None


def _step_fills_credentials(step: dict) -> bool:
    cred_vals = {"{{USERNAME}}", "{{PASSWORD}}"}
    for m in (step.get("methods") or []):
        if isinstance(m, dict) and m.get("method") == "fill":
            args = m.get("arguments") or []
            vals = [a.get("value") for a in args if isinstance(a, dict)]
            if any(v in cred_vals for v in vals):
                return True
    return False


def mark_legacy_login_steps_graceful(doc) -> tuple[dict | None, list[int]]:
    """Mark top-level legacy credential-fill steps (and any preceding/matching
    click step sharing the same locator prefix) outside a ``login`` block as
    ``graceful: true``. Returns ``(updated_doc, updated_step_numbers)``."""
    if not isinstance(doc, dict):
        return None, []
    services = doc.get("services")
    if not isinstance(services, list):
        return None, []
    updated = copy.deepcopy(doc)
    changed: list[int] = []
    for svc in updated.get("services") or []:
        if not isinstance(svc, dict):
            continue
        steps = svc.get("steps") or []
        cred_prefixes = []
        for st in steps:
            if not isinstance(st, dict):
                continue
            methods = [m.get("method") for m in (st.get("methods") or [])
                       if isinstance(m, dict)]
            if "login" in methods:
                continue
            if _step_fills_credentials(st):
                plen = recipe_mod._locator_prefix_len(st)
                if plen > 0:
                    cred_prefixes.append((st.get("methods") or [])[:plen])
        for st in steps:
            if not isinstance(st, dict) or st.get("graceful"):
                continue
            methods = [m.get("method") for m in (st.get("methods") or [])
                       if isinstance(m, dict)]
            if "login" in methods:
                continue
            plen = recipe_mod._locator_prefix_len(st)
            prefix = (st.get("methods") or [])[:plen] if plen > 0 else None
            if _step_fills_credentials(st) or (prefix and prefix in cred_prefixes):
                st["graceful"] = True
                if isinstance(st.get("step"), int):
                    changed.append(st["step"])
    if not changed:
        return None, []
    return updated, changed


def _semantic_warnings(doc) -> list[str]:
    """Non-blocking semantic warnings for common generated-recipe pitfalls."""
    warnings: list[str] = []
    if not isinstance(doc, dict):
        return warnings
    cred_vals = {"{{USERNAME}}", "{{PASSWORD}}", "{{OTP}}"}
    for svc in doc.get("services") or []:
        if not isinstance(svc, dict):
            continue
        steps = svc.get("steps") or []
        saw_wait_user = False
        has_unprotected_login = False
        for step in steps:
            if not isinstance(step, dict):
                continue
            step_no = step.get("step", "?")
            methods = [m.get("method") for m in (step.get("methods") or [])
                       if isinstance(m, dict)]
            for entry in step.get("methods") or []:
                if not isinstance(entry, dict) \
                        or entry.get("method") != "download_documents":
                    continue
                options = {}
                for argument in entry.get("arguments") or []:
                    if isinstance(argument, dict):
                        options.update(argument)
                documents = options.get("documents")
                intent = options.get("intent")
                if not isinstance(documents, dict) or not isinstance(intent, dict) \
                        or intent.get("sort_by", "date") != "date":
                    continue
                fields = documents.get("fields")
                date = fields.get("date") if isinstance(fields, dict) else None
                has_format = isinstance(date, dict) \
                    and isinstance(date.get("format"), str) \
                    and bool(date["format"].strip())
                if not has_format:
                    warnings.append(
                        f"Step {step_no}: rows whose day and month are both ≤ 12 "
                        "(e.g. `03/04/2027`) fail closed at runtime "
                        "(`date_parse_failed`); unambiguous numerics are inferred "
                        "(D2). Set `documents.fields.date.format` for strict behavior")
            if "login" not in methods and not step.get("graceful") \
                    and _step_fills_credentials(step):
                has_unprotected_login = True
            if "expect_download" in methods:
                nested = step.get("steps") or []
                nested_methods = [
                    m.get("method")
                    for ns in nested if isinstance(ns, dict)
                    for m in (ns.get("methods") or [])
                    if isinstance(m, dict)
                ]
                if nested_methods and set(nested_methods) == {"goto"}:
                    warnings.append(
                        f"Step {step_no}: expect_download wraps only a goto "
                        "— most portals require clicking a download link.")
            if "wait_user" in methods:
                saw_wait_user = True
                continue
            if saw_wait_user and "fill" in methods:
                for m in (step.get("methods") or []):
                    if isinstance(m, dict) and m.get("method") == "fill":
                        args = m.get("arguments") or []
                        vals = [a.get("value") for a in args
                                if isinstance(a, dict)]
                        if any(v in cred_vals for v in vals):
                            warnings.append(
                                f"Step {step_no}: credential fill follows "
                                "wait_user — if you already logged in "
                                "manually, this step may time out.")
                            break
            if "goto" in methods or "click" in methods:
                saw_wait_user = False
        if has_unprotected_login:
            warnings.append(
                "Login steps may fail when the browser profile is already "
                "signed in — mark them graceful: true or wrap them in a "
                "login block.")
    return warnings


def _locator_text(entry) -> str:
    """One expected-locator entry of the pause context's parsed step
    (``{"locator": name, "arguments": {...}}``) as ``name(k=v, ...)`` -
    the step-tree sidebar's method format (the failure panel's expected
    locator chain, M3 S2.3)."""
    if not isinstance(entry, dict):
        return "?"
    name = entry.get("locator", "?")
    args = entry.get("arguments") or {}
    if isinstance(args, dict) and args:
        return f"{name}({', '.join(f'{k}={v}' for k, v in args.items())})"
    return name


def _locator_probe_text(probe):
    """The failure panel's diagnostic line for a failing-locator probe.

    ``{"matches": int|None, "visible": bool|None}`` yields a line only
    for the three diagnostic cases (0 matches, an ambiguous strict-mode
    match, and one hidden match); a clean single visible match or a
    failed/missing probe yields None.
    """
    if not isinstance(probe, dict):
        return None
    matches = probe.get("matches")
    if isinstance(matches, bool) or not isinstance(matches, int):
        return None
    if matches == 0:
        return "Probe: no element matches the failing locator"
    if matches == 1:
        if probe.get("visible") is False:
            return "Probe: matched element is hidden/off-screen"
        return None
    if matches > 1:
        return "Probe: ambiguous (strict mode) — disambiguate"
    return None


def _liveness_text(state: str, deadline_at) -> str:
    """The failure panel's staleness / liveness line (D5): a live run
    invites testing the candidates against the current page; an ended
    one states when the candidates were scanned (the pause context's
    ``deadline_at``) and that the live page may have changed since."""
    if state == "waiting":
        return ("Run is live — test the candidates against the current "
                "page before applying.")
    if isinstance(deadline_at, str) and deadline_at.strip():
        return (f"Candidates were scanned at {deadline_at.strip()}; the "
                "live page may have changed since — verify with a run "
                "before saving.")
    return ("The live page may have changed since the pause — verify "
            "with a run before saving.")


def control_client(sock_path: str) -> ControlClient:
    """The failure panel's control client (one short-lived connection
    per request); patched in tests (the session page's client factory
    pattern)."""
    return ControlClient(sock_path)


def send_action(sock_path: str, action: str, **args) -> dict:
    """One blocking control request for the failure panel (the
    candidate's **Test** action)."""
    return control_client(sock_path).request(action, **args)


def _provider_login_url(db: Database, service: str, tasks: list) -> str:
    """Return the selected provider's first login URI for manual prefill."""
    try:
        uris = vault_login_uris(db, service, tasks)
    except CredentialProviderError:
        return ""
    return uris[0] if uris else ""


def _vault_login_url(db: Database, service: str, tasks: list) -> str:
    return _provider_login_url(db, service, tasks)


def _render_step(container, entry) -> None:
    """One step-tree node (and its nested children): the step line
    (graceful steps flagged) and one line per method."""
    indent = "    " * entry["depth"]
    title = f"#{entry['number'] or '?'} {entry['description'] or '—'}"
    if entry["graceful"]:
        title += " (graceful)"
    with container:
        ui.label(indent + title).classes("text-slate-300")
        for method in entry["methods"]:
            ui.label(indent + "  " + method).classes(
                "text-slate-400 text-xs font-mono")
    for child in entry["children"]:
        _render_step(container, child)


def _render_catalog_preview(db: Database, entry: dict, text: str,
                            service: str, path, tasks,
                            system_pill=None) -> None:
    """The pre-install preview stage (Recipe Library W5): the
    read-only view of the catalog recipe of a service without a local
    file - the entry's name, description, origin badge, version,
    ``updated`` and ``source`` link, the step summary (what the recipe
    does, in reading order - D5.1 ``parse_steps`` with the editor
    sidebar's renderer), the trust note, the **Install** action (the
    full catalog gate, D4; success reloads the page into the editor),
    and the **New task** deep link (``/?new_task=<service>``).
    ``system_pill`` (the layout handle) gets a local-only refresh after
    a successful install (the recipe presence changed, round 2 D2b
    trigger matrix); ``None`` skips it."""
    with ui.card().classes("w-full border border-slate-800") \
            .mark("recipe-preview"):
        with ui.row().classes("w-full items-center gap-3"):
            ui.label(f"Recipe: {service}").classes("text-h6")
            ui.label(f"{path.name} (missing)").classes("text-slate-400")
        ui.label(str(entry.get("name") or service.replace("_", " "))) \
            .classes("text-h6").mark("recipe-preview-name")
        description = str(entry.get("description") or "").strip()
        if description:
            ui.label(description).classes("text-slate-300") \
                .mark("recipe-preview-description")
        with ui.row().classes("w-full items-center gap-2"):
            origin = str(entry.get("origin") or "community")
            ui.badge(origin,
                     color="teal" if origin == "community" else "blue") \
                .mark("recipe-preview-origin")
            version = str(entry.get("version") or "")
            if version:
                ui.label(f"v{version}").classes("font-mono text-xs") \
                    .mark("recipe-preview-version")
            updated = str(entry.get("updated") or "")
            if updated:
                ui.label(f"updated {updated}").classes("text-slate-400") \
                    .mark("recipe-preview-updated")
            source = str(entry.get("source") or "").strip()
            if source:
                ui.link("source", source).classes("text-sky-400") \
                    .mark("recipe-preview-source")
            country = str(entry.get("country") or "").strip().upper()
            if country:
                ui.badge(country, color="indigo").props("outline") \
                    .mark("recipe-preview-country")
            v_date, v_stale = catalog.verified_age(entry)
            if v_date:
                ui.label(
                    f"verified {v_date} by "
                    f"{str(entry.get('verified_by') or 'community')}"
                    + (" — not re-verified in a while" if v_stale else "")
                ).classes("text-amber-300 text-xs" if v_stale
                          else "text-xs text-slate-400") \
                    .mark("recipe-preview-verified")
        ui.label("What this recipe does:").classes("text-subtitle1")
        steps_body = ui.column().classes("w-full gap-1 text-sm") \
            .mark("recipe-preview-steps")
        with steps_body:
            try:
                steps = parse_steps(yaml.safe_load(text))
            except yaml.YAMLError:
                steps = None
            if steps:
                for step in steps:
                    _render_step(steps_body, step)
            else:
                ui.label("(the recipe file could not be parsed; the "
                         "install runs the full validation gate)") \
                    .classes("text-amber-300")
        if tasks:
            ui.label("Tasks: " + ", ".join(
                f"{t['service']} / {t['user'] or '—'}" for t in tasks
            )).classes("text-slate-400")
        vault_targets = (", ".join(
            f"{t['service']} {t['user'] or '—'}" for t in tasks)
            if tasks else service)
        ui.label(
            "Trust note: this recipe runs with the task's vault "
            f"credentials for {vault_targets} — read it before "
            "installing."
        ).classes("text-amber-300").mark("recipe-preview-trust")

        async def on_install(_e=None) -> None:
            def installed() -> None:
                if system_pill is not None:
                    system_pill.refresh_local()
                ui.navigate.to(f"/recipes/{service}")

            await open_review(
                db, entry, tasks, installed,
                confirm_marker="recipe-install-confirm",
                cancel_marker="recipe-install-cancel",
                diff_marker="recipe-install-diff",
                message_marker="recipe-install-message")

        with ui.row().classes("w-full items-center gap-2"):
            install_btn = ui.button("Install", icon="download") \
                .props("color=primary").mark("recipe-install")
            ui.link("New task", f"/?new_task={service}") \
                .classes("text-sky-400").mark("recipe-new-task")
            install_btn.on("click", on_install)


def _render_catalog_card(db: Database, entry: dict, service: str,
                         system_pill=None):
    """The catalog card on the editor (Recipe Library W6): for a
    service whose local recipe file exists and which the catalog index
    carries, a compact side-by-side card under the header row - Catalog
    metadata and Update action on the left, Quality Checker / Contribute
    section on the right. Returns the Quality Checker's ``refresh``
    callback."""
    origin = str(entry.get("origin") or "community")
    state = catalog.row_state(entry)
    _compat, compat_reason = catalog.is_entry_compatible(entry)
    with ui.card().classes("w-full border border-slate-800 py-2 px-3") \
            .mark("recipe-catalog-card"):
        with ui.row().classes("w-full items-start gap-4 flex-nowrap"):
            with ui.column().classes("shrink-0 gap-1 min-w-[200px] max-w-[320px]"):
                ui.label("Catalog").classes("text-subtitle2 text-slate-200")
                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    ui.badge(origin,
                             color="teal" if origin == "community" else "blue") \
                        .mark("recipe-catalog-origin")
                    version = str(entry.get("version") or "")
                    if version:
                        ui.label(f"v{version}").classes("font-mono text-xs") \
                            .mark("recipe-catalog-version")
                    updated = str(entry.get("updated") or "")
                    if updated:
                        ui.label(f"updated {updated}").classes("text-xs text-slate-400") \
                            .mark("recipe-catalog-updated")
                    source = str(entry.get("source") or "").strip()
                    if source:
                        ui.link("source", source).classes("text-xs text-sky-400") \
                            .mark("recipe-catalog-source")
                    country = str(entry.get("country") or "").strip().upper()
                    if country:
                        ui.badge(country, color="indigo").props("outline") \
                            .mark("recipe-catalog-country")
                    v_date, v_stale = catalog.verified_age(entry)
                    if v_date:
                        ui.label(
                            f"verified {v_date} by "
                            f"{str(entry.get('verified_by') or 'community')}"
                            + (" — not re-verified in a while" if v_stale else "")
                        ).classes("text-amber-300 text-xs" if v_stale
                                  else "text-xs text-slate-400") \
                            .mark("recipe-catalog-verified")
                    if state == "incompatible":
                        ui.badge(compat_reason or "Incompatible", color="grey") \
                            .props("outline") \
                            .mark("recipe-catalog-state")
                    else:
                        ui.label("Installed" if state == "installed"
                                 else "Update available").classes("text-xs text-slate-400") \
                            .mark("recipe-catalog-state")

                if state == "incompatible":
                    ui.button("Update", icon="system_update_alt") \
                        .props("dense no-caps outline disable") \
                        .classes("self-start mt-1") \
                        .mark("recipe-catalog-update")
                elif state == "update_available":
                    async def on_update(_e=None) -> None:
                        def updated() -> None:
                            if system_pill is not None:
                                system_pill.refresh_local()
                            ui.navigate.to(f"/recipes/{service}")

                        await open_review(
                            db, entry, None, updated,
                            confirm_marker="recipe-catalog-update-confirm",
                            cancel_marker="recipe-catalog-update-cancel",
                            diff_marker="recipe-catalog-update-diff",
                            message_marker="recipe-catalog-update-message",
                            message=(f"Replace the local recipe for {service}? "
                                     "Local edits will be overwritten."))

                    with ui.row().classes("w-full items-center mt-1"):
                        ui.button("Update", icon="refresh") \
                            .props("dense no-caps color=primary") \
                            .mark("recipe-catalog-update") \
                            .on("click", on_update)

            with ui.column().classes("flex-1 min-w-0 border-l border-slate-800 pl-4"):
                refresh_contribute = _render_contribute_section(
                    db, service, entry=entry)

    return refresh_contribute


def _render_contribute_section(db: Database, service: str,
                               entry: dict | None = None):
    """Quality-gated recipe contribution checklist and Contribute / Push
    button (Wave 3). Renders into a clearable container and returns a
    ``refresh(text_override=None)`` callback so live editor fixes update
    the checklist immediately."""
    container = ui.column().classes("w-full gap-1.5")

    def refresh(text_override: str | None = None) -> None:
        effective_path = config.recipe_path_for(service)
        readiness = recipe_mod.contribution_readiness(
            db, service, effective_path, catalog_entry=entry,
            text_override=text_override)
        container.clear()
        with container:
            def on_contribute(_e=None) -> None:
                local_text = ""
                try:
                    local_text = effective_path.read_text(encoding="utf-8")
                except OSError:
                    local_text = ""
                run_id = readiness["verified_run_id"]
                verified_at = readiness.get("verified_at")
                cur_bc = bc_version.resolve_version()
                schema_ver = recipe_mod.RECIPE_SCHEMA_VERSION
                trailers = [
                    f"BillCollector-Version: {cur_bc}",
                    f"Recipe-Schema: {schema_ver}",
                ]
                if verified_at:
                    trailers.append(f"Verified-At: {verified_at}")
                local_note = f" (local #{run_id})" if run_id is not None else ""
                mode_a = gitcommit.can_contribute_push(db)
                target = catalog.contribute_repo_for(db)
                filename = config.recipe_filename_for(service)
                local_sha = readiness["local_sha256"]
                if verified_at and local_sha:
                    trailers.append(f"Verified-Recipe-Sha256: {local_sha}")
                is_new = not (
                    isinstance(entry, dict)
                    and str(entry.get("sha256") or "").strip())
                name, description = gitcommit.derive_contribution_meta(
                    local_text.encode("utf-8"), service)
                idx = (catalog.cached_index(catalog.catalog_url(db))
                       or {"recipes": []})
                source_url = \
                    "https://github.com/s-t-e-f-a-n/billcollector-recipes"
                if target is not None:
                    parsed = gitcommit._github_owner_repo(target[0])
                    if parsed is not None:
                        source_url = (
                            f"https://github.com/{parsed[0]}/{parsed[1]}/tree/"
                            f"recipe/{gitcommit._sanitize_branch_service(service)}-"
                            f"{datetime.now().strftime('%Y%m%d')}")
                preview_country = (
                    iso_countries.normalize_country(entry.get("country"))
                    if isinstance(entry, dict) else None)
                new_idx, _is_new_idx = gitcommit.apply_contribution(
                    idx, service=service, name=name, description=description,
                    sha256=local_sha or "", source=source_url,
                    country=preview_country,
                    verified_at=gitcommit._verified_date(verified_at),
                    verified_by=("community" if verified_at else None))
                idx_entry = next(
                    (e for e in new_idx.get("recipes", [])
                     if e.get("service") == service), None)
                title = (f"recipe({service}): add recipe" if is_new
                         else f"recipe({service}): update recipe")
                pr_summary = (
                    f"{title}\n\n"
                    f"- Verified clean automatic run{local_note}\n"
                    "- All 5 quality gates passed (schema, semantic, sanitization, "
                    "automatic run proof, catalog diff).\n"
                    f"- Recipe file: {filename}\n"
                )
                if local_sha:
                    pr_summary += f"- Recipe sha256: {local_sha}\n"
                pr_summary += "\n" + "\n".join(trailers) + "\n"
                repo_url = (
                    str(entry.get("source") or "").strip()
                    if isinstance(entry, dict) else ""
                ) or "https://github.com/s-t-e-f-a-n/billcollector-recipes"
                min_contrib = catalog.index_min_contributing_version(
                    catalog.catalog_url(db))
                contrib_outdated = bool(
                    min_contrib and not bc_version.version_satisfies(cur_bc, min_contrib)
                )

                with ui.dialog() as dlg, ui.card().classes("w-[40rem] max-w-[92vw]"):
                    ui.label(f"Contribute recipe: {service}").classes("text-h6") \
                        .mark("recipe-contribute-dialog-title")
                    if contrib_outdated:
                        ui.label(
                            f"This BillCollector version ({cur_bc}) is below the recipe "
                            f"repo's minimum contributing version ({min_contrib}) — "
                            "please upgrade before pushing."
                        ).classes("text-xs text-amber-300 bg-amber-950/60 border "
                                  "border-amber-700 rounded px-2 py-1.5 w-full") \
                            .mark("recipe-contribute-version-warning")
                    if mode_a and target is not None:
                        target_label = gitcommit.github_repo_label(target[0])
                        with ui.row().classes("w-full items-center gap-1.5"):
                            ui.label("Pushes to:").classes(
                                "text-xs text-slate-400")
                            ui.link(
                                target_label or target[0],
                                target[0].removesuffix(".git"), new_tab=True,
                            ).classes("text-sky-400 text-xs") \
                                .mark("recipe-contribute-target")
                    ui.label("PR summary (redacted, ready to copy):").classes(
                        "text-xs text-slate-400")
                    ui.textarea(value=pr_summary).props("readonly outlined autogrow") \
                        .classes("w-full font-mono text-xs") \
                        .mark("recipe-contribute-summary")
                    ui.label("Sanitized recipe YAML:").classes("text-xs text-slate-400")
                    ui.code(local_text, language="yaml").classes(
                        "w-full max-h-60 overflow-auto text-xs") \
                        .mark("recipe-contribute-preview")
                    if local_sha and idx_entry is not None:
                        ui.label(
                            "index.json entry — add it, or replace the existing "
                            f"`{service}` entry (keep valid JSON). For a manual "
                            "PR set `source` to the URL of the branch you open."
                        ).classes("text-xs text-slate-400")
                        ui.code(json.dumps(idx_entry, indent=2, ensure_ascii=False),
                                language="json").classes(
                            "w-full max-h-40 overflow-auto text-xs") \
                            .mark("recipe-contribute-index-entry")
                    if mode_a and target is not None:
                        with ui.row().classes("w-full items-center gap-3"):
                            country_select = ui.select(
                                ["(unset)"] + list(iso_countries.ISO_COUNTRY_CODES),
                                value=preview_country or "(unset)",
                                label="Country",
                            ).props("outlined dense").classes(
                                "text-xs min-w-[7rem]"
                            ).mark("recipe-contribute-country")
                            ui.label(
                                "Please select the country where this portal "
                                "operates so other users can find it in the "
                                "catalog."
                            ).classes("text-xs text-slate-400 flex-1") \
                                .mark("recipe-contribute-country-hint")
                    status_lbl = ui.label("").classes("text-xs text-slate-300") \
                        .mark("recipe-contribute-status")
                    hint_lbl = ui.label("").classes(
                        "text-xs text-slate-400 w-full") \
                        .mark("recipe-contribute-hint")
                    if mode_a and target is not None:
                        confirm_row = (ui.row().classes(
                            "w-full items-center gap-2 text-xs text-amber-200")
                            .mark("recipe-contribute-confirm-row"))
                        confirm_row.visible = False
                        with confirm_row:
                            ui.label("Open this PR now?")
                            ui.space()
                            ui.button(
                                "Cancel",
                                on_click=lambda _e=None: setattr(
                                    confirm_row, "visible", False),
                            ).props("flat no-caps dense")
                            confirm_btn = ui.button(
                                "Confirm push", icon="upload",
                            ).props("no-caps color=primary dense") \
                                .mark("recipe-contribute-confirm")

                    with ui.row().classes("w-full justify-end gap-2 items-center"):
                        ui.link("Open repository", repo_url, new_tab=True) \
                            .classes("text-sky-400 text-sm") \
                            .mark("recipe-contribute-repo-link")
                        ui.space()
                        if mode_a and target is not None:
                            phase_text = {
                                "cloning": "Cloning…",
                                "validating": "Validating…",
                                "pushing": "Pushing & opening PR…",
                            }

                            async def _set_status(text: str) -> None:
                                status_lbl.set_text(text)

                            def _on_progress(phase: str) -> None:
                                try:
                                    asyncio.run_coroutine_threadsafe(
                                        _set_status(phase_text.get(phase, phase)),
                                        get_loop())
                                except RuntimeError:
                                    pass  # the event loop stopped mid-push

                            def _push_worker() -> tuple[bool, str]:
                                check = recipe_mod.contribution_readiness(
                                    db, service, effective_path,
                                    catalog_entry=entry)
                                if not check["ready"]:
                                    return False, (
                                        "the quality gates no longer pass - "
                                        "fix the editor, then push again")
                                raw_country = country_select.value
                                country = (
                                    None if not raw_country
                                    or raw_country == "(unset)"
                                    else iso_countries.normalize_country(
                                        raw_country))
                                return gitcommit.contribute_recipe_pr(
                                    service, effective_path, run_id,
                                    verified_at=verified_at,
                                    country=country,
                                    bc_version=cur_bc,
                                    schema_version=schema_ver,
                                    repo_url=target[0],
                                    base_branch=target[1],
                                    on_progress=_on_progress,
                                )

                            def _hint_for(tail: str) -> str:
                                low = (tail or "").lower()
                                if ("403" in low or "access denied" in low
                                        or "not authorized" in low
                                        or "permission" in low):
                                    return (
                                        "This token lacks write access to the "
                                        "recipes repo. Request write access "
                                        "(see doc/RECIPE_AUTHORING.md, "
                                        "\"Publishing a verified recipe\") or "
                                        "use the copy-paste Mode B above.")
                                if ("401" in low or "authentication" in low
                                        or "bad credentials" in low):
                                    return ("Check the GITHUB_TOKEN value in "
                                            "the root .env.")
                                if ("timed out" in low or "timeout" in low
                                        or "resolve" in low
                                        or "connection" in low):
                                    return "Network/timeout — safe to retry."
                                return ""

                            async def _do_push(_ev=None) -> None:
                                push_btn.disable()
                                confirm_btn.disable()
                                status_lbl.set_text("Re-checking quality gates…")
                                ok_p, out_p = await asyncio.to_thread(_push_worker)
                                if ok_p:
                                    status_lbl.set_text(f"PR opened: {out_p}")
                                    hint_lbl.set_text(
                                        "What happens next: the repo's CI runs "
                                        "the catalog gate; a maintainer reviews; "
                                        "on merge the recipe ships in the next "
                                        "catalog release with your credit "
                                        f"preserved (origin: community). Track it: {out_p}.")
                                    ui.notify("Recipe PR created", type="positive")
                                else:
                                    status_lbl.set_text(f"Push failed: {out_p}")
                                    hint_lbl.set_text(_hint_for(out_p))
                                    ui.notify("Push failed", type="negative")
                                    push_btn.enable()
                                    confirm_btn.enable()

                            def _on_push_clicked(_e=None) -> None:
                                confirm_row.visible = True

                            push_btn = ui.button(
                                "Push branch & open PR", icon="upload",
                                on_click=_on_push_clicked,
                            ).props("no-caps color=primary") \
                                .mark("recipe-contribute-push")
                            push_btn.tooltip(
                                "One-click: adds/updates the recipe + index.json, "
                                "runs the repo's CI gate, pushes a branch and "
                                "opens a PR. Needs a GITHUB_TOKEN with write "
                                "access.")
                            confirm_btn.on("click", _do_push)
                        ui.button("Close", on_click=dlg.close).props("flat no-caps")
                dlg.open()

            with ui.row().classes("w-full items-center gap-2"):
                ui.label("Contribute to catalog").classes("text-subtitle2 text-slate-200")
                ui.space()
                btn = ui.button(
                    "Contribute / Push", icon="publish", on_click=on_contribute,
                ).props("dense no-caps color=primary").mark("recipe-contribute-btn")
                if not readiness["ready"]:
                    btn.disable()

            with ui.element("div").classes(
                    "w-full grid grid-cols-1 md:grid-cols-2 gap-x-4 gap-y-0.5") \
                    .mark("recipe-contribute-checklist"):
                for chk in readiness["checks"]:
                    if chk["ok"]:
                        icon = "check_circle"
                        color = "text-emerald-400"
                        text_color = "text-slate-300"
                    elif chk.get("neutral"):
                        icon = "info"
                        color = "text-slate-400"
                        text_color = "text-slate-400"
                    else:
                        icon = "cancel"
                        color = "text-rose-400"
                        text_color = "text-rose-300"
                    full_text = f"{chk['label']}: {chk['detail']}"
                    with ui.row().classes("items-center gap-1.5 text-xs flex-nowrap min-w-0") \
                            .mark(f"recipe-contribute-check-{chk['id']}"):
                        ui.icon(icon).classes(f"{color} shrink-0 text-sm")
                        lbl = ui.label(full_text).classes(f"truncate {text_color}")
                        lbl.tooltip(full_text)

    refresh(None)
    return refresh


def register_recipe_editor(db: Database, orchestrator: Orchestrator) -> None:
    """Register the recipe editor page (``/recipes/<service>``)."""

    @ui.page("/recipes/{service}", title="Recipe editor")
    async def recipe_page(request: Request, service: str) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        system_pill = build_layout(active="Recipes", db=db)

        path = config.recipe_path_for(service)
        # UI edits are written to the overlay save path (a save of a built-in
        # service shadows it); the editor still loads the effective path.
        save_path = config.recipe_save_path_for(service)
        _ok, _error, text, old_data = load_recipe(path)
        state = "" if path.exists() else " (missing)"
        tasks = [t for t in db.list_tasks() if t["service"] == service]

        # ---- Recipe Library W5: the pre-install preview stage ----------
        # No local file + a catalog entry: render the read-only preview
        # of the catalog recipe (the detailed view, the pre-install
        # comprehension stage) and return before the editor (the
        # proposal preload is editor-only and must not run here). The
        # fetches run in worker threads (the bounded 10 s index + 15 s
        # file, user-initiated navigation). A failed file fetch falls
        # through to the unchanged missing-file editor state plus the
        # error line (the table keeps offering Install); a missing
        # entry or a disabled catalog leaves the empty state untouched.
        preview_error = None
        if not path.exists():
            url = catalog.catalog_url(db)
            if url is not None:
                entries, _index_error = await asyncio.to_thread(
                    catalog.fetch_index, url)
                key = service.lower().replace(" ", "_")
                entry = next((e for e in entries
                              if str(e["service"]) == key), None)
                if entry is not None:
                    preview_text, preview_error = await asyncio.to_thread(
                        catalog.fetch_recipe_file, url, entry)
                    if preview_error is None:
                        _render_catalog_preview(db, entry, preview_text,
                                                service, path, tasks,
                                                system_pill)
                        return
        if preview_error is not None:
            ui.label(f"Catalog recipe fetch failed: {preview_error}") \
                .classes("text-rose-400").mark("recipe-preview-error")

        # ---- Proposal preload (?proposal=<run_id>, manual mode 3f) ------
        proposal_param = request.query_params.get("proposal")
        try:
            proposal_run_id = int(proposal_param) \
                if proposal_param is not None else None
        except (TypeError, ValueError):
            proposal_run_id = None
        proposal_run = db.get_run(proposal_run_id) \
            if proposal_run_id is not None else None
        proposal_text = None
        proposal_hint = None
        if proposal_run_id is not None and proposal_run is None:
            proposal_hint = (f"No run with id {proposal_run_id} "
                             "exists; the recipe below is the current "
                             "one.")
        elif proposal_run is not None:
            proposal_path = config.RUN_DIR / str(proposal_run_id) \
                / MANUAL_PROPOSAL_FILENAME
            if proposal_path.is_file():
                try:
                    proposal_text = proposal_path.read_text(
                        encoding="utf-8")
                except OSError:
                    proposal_hint = ("The generated recipe proposal "
                                     "could not be read; the recipe "
                                     "below is the current one.")
            else:
                proposal_hint = (
                    "No generated recipe proposal for this run (the "
                    "session trace had no download event to train "
                    "from); the recipe below is the current one.")

        # The catalog entry for this recipe - used by the content-strict
        # lifecycle State badge (D3) below and the catalog card further
        # down: one bounded index fetch on page load (the same trade-off as
        # the /recipes table). No local file => no lifecycle (the missing
        # file renders the empty state; the preview branch returned early).
        entry = None
        local_sha = recipe_mod.recipe_file_sha256(path) if path.exists() else None
        if path.exists():
            _url = catalog.catalog_url(db)
            if _url is not None:
                _entries, _index_error = await asyncio.to_thread(
                    catalog.fetch_index, _url)
                _key = service.lower().replace(" ", "_")
                entry = next((e for e in _entries
                              if str(e["service"]) == _key), None)

        with ui.row().classes("w-full items-center gap-3"):
            ui.label(f"Recipe: {service}").classes("text-h6")
            if path.exists():
                _lc = recipe_mod.recipe_lifecycle(
                    db, service,
                    local_sha=local_sha,
                    valid=_ok, catalog_entry=entry)
                ui.badge(_lc["label"], color=_lc["color"]) \
                    .props("outline").mark("recipe-state-badge")
            ui.label(f"{path.name}{state}").classes("text-slate-400")
        ui.label("The recipe is shared by all tasks of this service."
                  ).classes("text-slate-400")
        if tasks:
            task_list = ", ".join(
                f"{t['service']} / {t['user'] or '—'}" for t in tasks)
            ui.label(f"Tasks: {task_list}").classes("text-slate-400") \
                .mark("recipe-tasks")

        # ---- Recipe Library W6: the catalog card (editor flow) ------------
        # Local file + a catalog entry: the small catalog card under the
        # header row (the entry's origin badge, version, updated, source
        # link and the row state; an Update action with the D4 overwrite
        # confirmation when update_available). One bounded index fetch on
        # page load in a worker thread (the same trade-off as the
        # /recipes table, W4); a failed fetch or a missing entry leaves
        # the editor untouched (the D3 hard guarantee). The preview
        # branch (W5) owns the no-file state and returns before this.
        def _noop_refresh(_text_override: str | None = None) -> None:
            return None

        refresh_contribute = _noop_refresh
        if path.exists():
            if entry is not None:
                refresh_contribute = _render_catalog_card(
                    db, entry, service, system_pill)
            else:
                with ui.card().classes("w-full border border-slate-800 py-2 px-3") \
                        .mark("recipe-contribute-card"):
                    refresh_contribute = _render_contribute_section(
                        db, service, entry=None)

        if proposal_text is not None:
            ui.label(
                f"Generated from run {proposal_run_id} — review, then "
                "save to activate").classes("text-emerald-400") \
                .mark("recipe-proposal-banner")
        elif proposal_hint is not None:
            ui.label(proposal_hint).classes("text-slate-400") \
                .mark("recipe-proposal-hint")

        # ---- Protected-login panel (?proposal=, C7 review) ---------------
        login_panel = (protected_login_panel_data(proposal_run, service)
                       if proposal_run is not None else None)
        if login_panel is not None and login_panel["has_login_section"]:
            with ui.card().classes(
                    "w-full border border-slate-800 bg-sky-500/10") \
                    .mark("recipe-login-panel"):
                ui.label(
                    f"Protected login (run {proposal_run_id})").classes(
                        "text-sky-300 text-h6") \
                    .mark("recipe-login-panel-title")
                ui.label(
                    "The session trace holds a credential login. Give a "
                    "post-login success marker - an element visible ONLY "
                    "when logged in (absent on the logged-out login "
                    "page) - to assemble the phased login block; without "
                    "it the proposal keeps the manual wait_user login."
                ).classes("text-slate-400")
                with ui.row().classes("w-full items-center gap-2"):
                    marker_input = ui.input(
                        "Success marker",
                        placeholder="#account-menu or role:link:Mein "
                                    "Account").classes(
                            "flex-grow font-mono").mark(
                                "recipe-login-marker")
                    failures_input = ui.number(
                        "Max failures (optional)", value=None, min=1) \
                        .classes("w-40").mark("recipe-login-failures")
                    train_btn = ui.button("Train protected login") \
                        .props("no-caps dense color=primary") \
                        .mark("recipe-login-train")

            def on_train(_e=None) -> None:
                """The panel's Train action (C7 review): re-run the
                session-end trainer on the run's trace with the given
                success marker (and optional max_failures); the
                validated login-block proposal replaces the editor
                content and is written back to the run's proposal file
                (the review link stays current). Saving still goes
                through the existing Validate -> Save gate."""
                login, error = parse_marker_input(marker_input.value)
                if error is not None:
                    set_result(f"invalid success marker: {error}", False)
                    return
                raw_failures = failures_input.value
                if raw_failures not in (None, ""):
                    try:
                        max_failures = int(raw_failures)
                    except (TypeError, ValueError):
                        set_result("max failures must be a positive "
                                   "integer", False)
                        return
                    if max_failures < 1:
                        set_result("max failures must be a positive "
                                   "integer", False)
                        return
                    login["max_failures"] = max_failures
                trace_path = (config.RUN_DIR / str(proposal_run_id)
                              / MANUAL_TRACE_FILENAME)
                try:
                    trace = json.loads(
                        trace_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    set_result(
                        "the run's capture trace is missing or "
                        "unreadable; the protected-login panel needs it",
                        False)
                    return
                task = db.get_task(proposal_run["task_id"])
                # The session's own start page (recorded in the trace by
                # the runner, vault login URI or task start URL) wins over
                # the task row's value, so the retrained proposal matches
                # the session-end trainer; the task value covers legacy
                # traces without a start_url record.
                trace_start = trace.get("start_url")
                if isinstance(trace_start, str) and trace_start.strip():
                    start_url = trace_start
                else:
                    start_url = (task["start_url"]
                                 if task is not None else None)
                ok, error, text = train_recipe(trace, service, start_url,
                                               login=login)
                if not ok:
                    set_result(f"training failed: {error}", False)
                    return
                try:
                    (config.RUN_DIR / str(proposal_run_id)
                     / MANUAL_PROPOSAL_FILENAME).write_text(
                         text, encoding="utf-8")
                except OSError:
                    pass  # the editor still carries the new proposal
                editor.value = text
                set_result(
                    "The protected-login proposal is loaded - review, "
                    "then Validate and Save.", True)
                refresh_contribute(editor.value)
                refresh_proposal_diff_ref["fn"]()

            train_btn.on("click", on_train)

        # ---- Failure panel (?run=<run_id>, M3 S2.3, decision 7) ----------
        run_param = request.query_params.get("run")
        try:
            run_id = int(run_param) if run_param is not None else None
        except (TypeError, ValueError):
            run_id = None
        repair_run = db.get_run(run_id) if run_id is not None else None
        panel = (failure_panel_data(repair_run)
                 if repair_run is not None else None)
        repair_hint = None
        target_step_no = None
        if panel is not None:
            if panel["context"] is None:
                repair_hint = ("No usable pause context for this run; "
                               "edit the YAML below.")
            elif panel["reason"] not in ("step_failed", "download_failed"):
                repair_hint = (
                    f"This pause is a "
                    f"{panel['reason'] or 'pause without a reason'}, "
                    "not a step failure; the candidate picker does not "
                    "apply - edit the YAML below.")
            else:
                target_step_no = resolve_repair_step_number(
                    old_data, panel["step_number"], panel["reason"])
                if target_step_no is None:
                    repair_hint = ("The failed step cannot be "
                                   "candidate-repaired (missing from the "
                                   "recipe, a nested step, or no locator "
                                   "prefix); edit the YAML below.")
                elif not panel["candidates"]:
                    repair_hint = ("No candidate elements in the pause "
                                   "context; edit the YAML below.")
        ai_panel_eligible = bool(
            panel is not None
            and panel["context"] is not None
            and panel["reason"] in ("step_failed", "download_failed")
            and target_step_no is not None
            and repair_run is not None
            and run_state(repair_run, control_sock_alive(repair_run)) == "waiting"
        )

        def on_use(candidate: dict, *, locator_override: dict | None = None) -> None:
            """The candidate row's **Use** (M3 S2.3, decision 7): the
            editor's current YAML is parsed and the failed step's
            locator prefix (and any matching steps in the same service)
            is replaced with the candidate's locator."""
            try:
                doc = yaml.safe_load(editor.value)
            except yaml.YAMLError as e:
                set_result(f"invalid YAML in the editor: {str(e).strip()}",
                           False)
                return
            loc = locator_override if locator_override is not None else candidate["locator"]
            include_nested = panel is not None and panel["reason"] == "download_failed"
            step_no = target_step_no if target_step_no is not None else panel["step_number"]
            new_doc, changed_steps = _apply_candidate_with_step_numbers(
                doc, step_no, loc, include_nested=include_nested)
            if new_doc is None:
                set_result("The candidate does not apply to the current "
                           "editor content; edit the YAML directly.",
                           False)
                return
            editor.value = recipe_yaml.dump_recipe(new_doc)
            is_live = (
                repair_run is not None
                and run_state(repair_run, control_sock_alive(repair_run)) == "waiting"
            )
            next_action = "Save & Resume Run" if is_live else "Save"
            msg = f"Updated {_format_step_list(changed_steps)} — click {next_action}."
            set_result(msg, True)
            refresh_contribute(editor.value)
            ui.notify(msg, type="positive")

        async def on_test(candidate: dict, result_label, row_el=None) -> None:
            """The candidate row's **Test** (D1): one blocking
            ``locator_test`` request in a worker thread; the result
            renders inline in the row (counts and a boolean only - the
            response is redaction-safe). A dead channel or a failed
            request degrades to a grey inline note, never a crash."""
            run_row = db.get_run(run_id)
            if run_row is None or not run_row["control_sock"]:
                ui.notify("Test: no live control channel",
                          type="warning")
                return
            try:
                locator = prepare_probe_candidate(candidate["locator"])
                payload = await asyncio.to_thread(
                    send_action, run_row["control_sock"], "locator_test",
                    locator=locator)
            except (ControlError, ValueError) as e:
                result_label.set_text(f"test failed: {e}")
                result_label.classes(replace="text-sm text-slate-400")
                return
            matches = payload.get("matches")
            visible = payload.get("visible")
            if isinstance(matches, bool) or not isinstance(matches, int):
                result_label.set_text("test failed: no result")
                result_label.classes(replace="text-sm text-slate-400")
            elif matches == 0:
                result_label.set_text("No match on current page")
                result_label.classes(replace="text-sm text-rose-400")
                if row_el is not None:
                    row_el.classes(add="opacity-50")
            elif matches == 1:
                if visible:
                    result_label.set_text("Matches 1 element")
                    result_label.classes(replace="text-sm text-emerald-400")
                else:
                    result_label.set_text("Matches 1 element (hidden)")
                    result_label.classes(replace="text-sm text-amber-300")
                if row_el is not None:
                    row_el.classes(remove="opacity-50")
            else:
                result_label.set_text(f"Matches {matches} elements (uses first)")
                result_label.classes(replace="text-sm text-amber-300")
                if row_el is not None:
                    row_el.classes(remove="opacity-50")

        retry_btn = None
        retry_state = {"used": False, "busy": False}

        def _render_failure_panel() -> None:
            nonlocal retry_btn
            live = run_state(repair_run, control_sock_alive(repair_run)) \
                == "waiting"
            step_no = panel["step_number"]
            step_label = f"Step {step_no if step_no is not None else '?'}"
            if panel["step"] is not None and panel["step"].get("description"):
                step_label += f": {panel['step']['description']}"
            with ui.card().classes(
                    "w-full border border-slate-800 bg-rose-500/10") \
                    .mark("recipe-failure"):
                ui.label(f"Failure (run {repair_run['id']})") \
                    .classes("text-rose-300 text-h6") \
                    .mark("recipe-failure-title")
                if repair_hint is None and panel["candidates"]:
                    ui.label(
                        _plain_repair_guide(
                            step_no, panel["step"], panel["error"], live=live)
                    ).classes(
                        "text-sm text-slate-100 bg-slate-900/60 border "
                        "border-slate-700 rounded px-3 py-2 w-full"
                    ).mark("recipe-repair-guide")
                shot_img = None
                if panel["shot_url"]:
                    shot_img = ui.image(panel["shot_url"]) \
                        .classes("max-h-[24rem] cursor-crosshair") \
                        .mark("recipe-failure-shot")
                    if panel["candidates"]:
                        ui.label(
                            "Tip: click an element on the screenshot to "
                            "highlight its candidate below."
                        ).classes("text-xs text-slate-400")
                if panel["step"] is not None:
                    ui.label(step_label).classes("text-rose-300") \
                        .mark("recipe-failure-step")
                    for loc in panel["step"].get("locators") or []:
                        ui.label(_locator_text(loc)).classes(
                            "text-sm font-mono text-slate-300") \
                            .mark("recipe-failure-locator")
                if panel["error"]:
                    ui.label(
                        f"Error: {_format_failure_error(panel['error'])}"
                    ).classes("text-rose-400").mark("recipe-failure-error")
                probe_text = _locator_probe_text(panel["locator_probe"])
                if probe_text:
                    ui.label(probe_text).classes(
                        "text-rose-400").mark("recipe-failure-locator-probe")
                ui.label(_liveness_text("waiting" if live else "ended",
                                        panel["deadline_at"])) \
                    .classes("text-amber-300" if live else "text-slate-400") \
                    .mark("recipe-liveness")
                if repair_hint:
                    ui.label(repair_hint).classes("text-slate-400") \
                        .mark("recipe-repair-hint")
                if panel["reason"] == "login_failed" and live:
                    retry_btn = ui.button(
                        "Retry once", icon="replay") \
                        .props("no-caps dense outline color=warning") \
                        .mark("recipe-retry-login")
                    with retry_btn:
                        ui.tooltip(
                            "One explicitly confirmed retry; budget and "
                            "portal idempotency are not guaranteed")
                cand_rows: list[tuple] = []
                show_all_state = {"open": False}
                primary_cands, footer_cands = _rank_and_group_candidates(
                    panel["candidates"], panel["step"])
                collapse_secondary = len(panel["candidates"]) > 5

                def _apply_cand_visibility(q: str) -> None:
                    q_l = (q or "").strip().lower()
                    for row_el, hay, is_footer, _cand, _btn in cand_rows:
                        if q_l:
                            row_el.set_visibility(q_l in hay)
                        else:
                            row_el.set_visibility(
                                not is_footer or not collapse_secondary
                                or show_all_state["open"])

                if panel["candidates"]:
                    cand_filter = ui.input(
                        placeholder="Filter candidates (e.g. E-Mail, "
                                    "Passwort, textbox)...",
                    ).props("dense outlined clearable").classes("w-full max-w-md") \
                        .mark("recipe-candidate-filter")

                    def _filter_candidates(e) -> None:
                        _apply_cand_visibility(e.value or "")

                    cand_filter.on_value_change(_filter_candidates)

                action_kind = _extract_step_action(panel["step"])
                expected_roles = (
                    _FILL_ROLES if action_kind == "fill"
                    else (_CLICK_ROLES if action_kind == "click" else frozenset())
                )
                auto_verify_targets: list[tuple[dict, object, object]] = []
                recommended_shown = {"done": False}

                def _render_cand_row(cand: dict, *, is_footer: bool) -> None:
                    cand_text = (
                        f"{cand['n']} · {cand['role']} · "
                        f"{cand['name']} ({cand['locator_type']})"
                    )
                    role_match = (
                        not is_footer
                        and (not expected_roles
                             or str(cand.get("role") or "").strip().lower() in expected_roles)
                    )
                    is_recommended = role_match and not recommended_shown["done"]
                    if is_recommended:
                        recommended_shown["done"] = True
                    with ui.row().classes(
                            "items-center gap-2 rounded px-2 py-1 flex-wrap"
                            + (" bg-emerald-500/10 border border-emerald-500/30"
                               if is_recommended else "")) \
                            .mark("recipe-candidate-row") as crow:
                        if is_footer and collapse_secondary:
                            crow.set_visibility(False)
                        if is_recommended:
                            ui.badge("Recommended", color="positive") \
                                .props("outline") \
                                .mark("recipe-candidate-recommended")
                        ui.label(cand_text).classes("text-sm") \
                            .mark("recipe-candidate")
                        if is_recommended:
                            ui.label(_recommendation_reason(cand.get("locator_type"))) \
                                .classes("text-xs text-emerald-300") \
                                .mark("recipe-candidate-reason")
                        use_btn = ui.button("Use", icon="check") \
                            .props("no-caps dense color=primary") \
                            .mark(f"recipe-use-{cand['n']}")
                        with use_btn:
                            ui.tooltip("Replace the failed step (and matching steps) with this element")
                        gen = generalize_download_candidate(cand)
                        if gen is not None and repair_hint is None:
                            gen_loc, gen_label = gen
                            newest_btn = ui.button(
                                "Use newest match", icon="auto_awesome",
                            ).props("no-caps dense outline color=positive") \
                                .mark(f"recipe-use-newest-{cand['n']}")
                            with newest_btn:
                                ui.tooltip(
                                    f"Matches the newest {gen_label} link on future runs."
                                )
                            newest_btn.on(
                                "click",
                                lambda _e, c=cand, gl=gen_loc: on_use(
                                    c, locator_override=gl),
                            )
                        test_btn = ui.button("Test", icon="science") \
                            .props("no-caps dense" + (" outline" if live else " flat")) \
                            .mark(f"recipe-test-{cand['n']}")
                        with test_btn:
                            ui.tooltip("Verify on the live page (available while paused)")
                        test_label = ui.label("").classes("text-sm") \
                            .mark(f"recipe-test-result-{cand['n']}")
                        cand_rows.append((crow, cand_text.lower(), is_footer, cand, use_btn))
                        if not is_footer and len(auto_verify_targets) < 3:
                            auto_verify_targets.append((cand, test_label, crow))
                        if live:
                            test_btn.on("click",
                                        lambda _e, c=cand, t=test_label, r=crow:
                                            on_test(c, t, r))
                        else:
                            test_btn.disable()
                        if repair_hint is None:
                            use_btn.on("click",
                                       lambda _e, c=cand: on_use(c))
                        else:
                            use_btn.disable()

                for cand in primary_cands:
                    _render_cand_row(cand, is_footer=False)
                if footer_cands and collapse_secondary:
                    toggle_btn = ui.button(
                        f"More options ({len(footer_cands)})",
                        icon="expand_more",
                    ).props("no-caps flat dense size=sm") \
                        .mark("recipe-candidate-show-all")

                    def _toggle_footer(_e=None) -> None:
                        show_all_state["open"] = not show_all_state["open"]
                        toggle_btn.set_text(
                            "Hide more options"
                            if show_all_state["open"]
                            else f"More options ({len(footer_cands)})"
                        )
                        _apply_cand_visibility("")

                    toggle_btn.on("click", _toggle_footer)
                for cand in footer_cands:
                    _render_cand_row(cand, is_footer=True)

                if live and auto_verify_targets:
                    async def _auto_verify_top() -> None:
                        run_row = db.get_run(run_id)
                        if run_row is None or not run_row["control_sock"]:
                            return
                        for c, lbl, crow in auto_verify_targets:
                            try:
                                await on_test(c, lbl, crow)
                            except Exception:
                                pass

                    ui.timer(0.1, _auto_verify_top, once=True)

                if shot_img is not None and cand_rows:
                    def _on_shot_click(e) -> None:
                        args = e.args if isinstance(e.args, dict) else {}
                        ox = args.get("x")
                        oy = args.get("y")
                        if ox is None or oy is None:
                            return
                        best = None
                        best_btn = None
                        best_area = float("inf")
                        for row_el, _hay, _is_f, c, ubtn in cand_rows:
                            rect = c.get("rect")
                            if not isinstance(rect, dict):
                                continue
                            rx = rect.get("x", 0)
                            ry = rect.get("y", 0)
                            rw = rect.get("w", rect.get("width", 0))
                            rh = rect.get("h", rect.get("height", 0))
                            if rw <= 0 or rh <= 0:
                                continue
                            if rx <= ox <= rx + rw and ry <= oy <= ry + rh:
                                area = rw * rh
                                if area < best_area:
                                    best_area = area
                                    best = row_el
                                    best_btn = ubtn
                        for row_el, _hay, _is_f, _c, ubtn in cand_rows:
                            row_el.classes(remove="bg-sky-500/25 ring-1 ring-sky-400")
                            ubtn.classes(remove="ring-2 ring-emerald-400")
                        if best is not None:
                            best.set_visibility(True)
                            best.classes(add="bg-sky-500/25 ring-1 ring-sky-400")
                            if best_btn is not None:
                                best_btn.classes(add="ring-2 ring-emerald-400")
                            ui.run_javascript(
                                f"document.getElementById('c{best.id}')"
                                "?.scrollIntoView({behavior:'smooth',block:'center'})"
                            )

                    shot_img.on(
                        "click",
                        _on_shot_click,
                        js_handler=(
                            "(e) => {"
                            " const img = e.currentTarget.querySelector('img') || e.target;"
                            " if (!img || !img.clientWidth || !img.naturalWidth) return;"
                            " const r = img.getBoundingClientRect();"
                            " const sx = img.naturalWidth / r.width;"
                            " const sy = img.naturalHeight / r.height;"
                            " emit({x: (e.clientX - r.left) * sx, y: (e.clientY - r.top) * sy});"
                            "}"
                        ),
                    )

        has_repair = panel is not None
        has_proposal = proposal_text is not None
        has_catalog_diff = (
            entry is not None
            and path.exists()
            and local_sha != entry.get("sha256")
        )
        has_split = has_repair or has_proposal or has_catalog_diff
        refresh_proposal_diff_ref = {"fn": _noop_refresh}

        if has_split:
            split_outer = ui.element("div").classes(
                "w-full grid grid-cols-1 lg:grid-cols-12 gap-4 items-start"
            ).mark("recipe-split-view")
        else:
            split_outer = ui.column().classes("w-full min-w-0 items-start gap-2")

        with split_outer:
            left_col = ui.column().classes(
                "w-full min-w-0 items-start gap-2"
                + (" lg:col-span-7" if has_split else "")
            )
            with left_col:
                # The proposal (manual mode 3f) preloads over the
                # current recipe; the editor stays fully editable
                # either way.
                editor = ui.codemirror(
                    value=proposal_text if proposal_text is not None
                    else text or "",
                    language="YAML"
                ).classes("w-full h-[calc(100vh-22rem)] min-h-[220px] max-h-[480px]").mark("recipe-editor")
                editor.set_theme("oneDark")
                result_label = ui.label().mark("recipe-result")
                warnings_box = ui.column().classes("w-full gap-1") \
                    .mark("recipe-warnings")
                ai_state = {
                    "active": False,
                    "proposal_current": False,
                    "busy": False,
                    "generation": 0,
                    "recipe_valid": False,
                    "probes_valid": False,
                    "locators": [],
                    "pause_context": None,
                    "control_sock": None,
                    "setting_editor": False,
                }
                try:
                    ai_settings = config.llm_settings(db)
                    ai_config_error = None
                except ValueError as error:
                    ai_settings = None
                    ai_config_error = str(error)
                ai_evidence = ui.label(
                    "AI evidence on Ask AI: current recipe + pause text/DOM "
                    "only; no screenshot. External endpoints receive this "
                    "evidence; use a local/LAN endpoint for sensitive portals."
                ).classes("text-xs text-slate-400").mark("recipe-ai-evidence")
                ai_evidence.visible = ai_panel_eligible
                ai_review = ui.card().classes(
                    "w-full border border-slate-700 bg-sky-500/5"
                ).mark("recipe-ai-review")
                with ai_review:
                    ai_explanation = ui.label("").classes(
                        "text-sm text-slate-200").mark("recipe-ai-explanation")
                    ai_diff = ui.textarea(value="").props(
                        "readonly outlined autogrow").classes(
                        "w-full font-mono text-xs").mark("recipe-ai-diff")
                    ai_reprobe = ui.button(
                        "Re-run probes", icon="science") \
                        .props("no-caps dense outline color=primary") \
                        .mark("recipe-ai-reprobe")
                    ai_probe_box = ui.column().classes(
                        "w-full gap-1").mark("recipe-ai-probes")
                ai_review.visible = False
                # The goto-first repair offer (Step 8): shown only while
                # the gate fails with the goto contract error.
                goto_card = ui.card().classes(
                    "w-full border border-slate-800 bg-amber-500/10") \
                    .mark("recipe-goto-repair")
                with goto_card:
                    ui.label("Missing goto").classes(
                        "text-amber-300 text-h6") \
                        .mark("recipe-goto-repair-title")
                    ui.label(
                        "The first step of a service block must be a "
                        "goto (the run opens a blank page). Enter the "
                        "service page URL - the vault item's login URI "
                        "is prefilled - to prepend it as step 1."
                    ).classes("text-slate-400")
                    with ui.row().classes("w-full items-center gap-2"):
                        goto_url_input = ui.input(
                            "Goto URL",
                            placeholder="https://portal.example/login") \
                            .classes("flex-grow font-mono") \
                            .mark("recipe-goto-url")
                        goto_btn = ui.button("Prepend goto") \
                            .props("no-caps dense color=primary") \
                            .mark("recipe-goto-prepend")
                goto_card.visible = False
                with ui.row().classes("gap-2 items-center flex-wrap"):
                    adapt_login_btn = ui.button(
                        "Adapt login", icon="account_circle") \
                        .props("no-caps dense outline color=primary") \
                        .mark("recipe-adapt-login")
                    adapt_login_btn.visible = path.exists()
                    adapt_login_btn.on(
                        "click", lambda: ui.navigate.to(f"/login-adapt/{service}"))
                    ask_btn = ui.button(
                        "Ask AI", icon="auto_awesome") \
                        .props("no-caps dense outline color=primary") \
                        .mark("recipe-ask-ai")
                    with ask_btn:
                        ui.tooltip(
                            "On-demand proposal only; review the diff and "
                            "verify every proposed locator before resuming")
                    ask_btn.visible = ai_panel_eligible
                    validate_btn = ui.button("Validate", icon="check_circle") \
                        .props("no-caps").mark("recipe-validate")
                    with validate_btn:
                        ui.tooltip("Validate recipe")
                    save_btn = ui.button("Save", icon="save") \
                        .props("no-caps color=primary").mark("recipe-save")
                    with save_btn:
                        ui.tooltip("Save (validates first)")
                    save_resume_btn = None
                    if repair_run is not None and control_sock_alive(repair_run):
                        save_resume_btn = ui.button(
                            "Save & Resume Run", icon=ACTION_ICONS["resume"],
                        ).props("no-caps color=positive") \
                            .mark("recipe-save-resume")
                    ai_evidence_default = ai_evidence.text

                    def _ai_show_evidence(text, *, error=False):
                        ai_evidence.set_text(text)
                        ai_evidence.classes(replace=(
                            "text-xs text-rose-400" if error
                            else "text-xs text-slate-400"))

                    def _update_ai_gate():
                        configured = bool(
                            ai_settings is not None
                            and ai_settings["url"]
                            and ai_settings["model"]
                            and ai_config_error is None
                        )
                        ask_btn.set_enabled(
                            ai_panel_eligible and configured
                            and not ai_state["busy"])
                        ai_reprobe.set_enabled(
                            ai_state["active"] and not ai_state["busy"])
                        ready = (ai_state["proposal_current"]
                                 and ai_state["recipe_valid"]
                                 and ai_state["probes_valid"])
                        if save_resume_btn is not None:
                            save_resume_btn.set_enabled(
                                not ai_state["busy"]
                                and (not ai_state["active"] or ready))
                        if retry_btn is not None:
                            retry_btn.set_enabled(
                                not retry_state["used"]
                                and not retry_state["busy"]
                                and not ai_state["busy"]
                                and (not ai_state["active"] or ready))

                    def _clear_ai_probes(reason):
                        ai_state["generation"] += 1
                        ai_state["recipe_valid"] = False
                        ai_state["probes_valid"] = False
                        ai_state["locators"] = []
                        if ai_state["busy"]:
                            ai_state["busy"] = False
                            editor.enable()
                        ai_probe_box.clear()
                        if reason:
                            with ai_probe_box:
                                ui.label(reason).classes(
                                    "text-xs text-slate-400") \
                                    .mark("recipe-ai-probe-status")
                        _update_ai_gate()

                    def _reset_ai(reason):
                        ai_state["proposal_current"] = False
                        _clear_ai_probes(reason)
                        ai_review.visible = False
                        ai_diff.value = ""
                        ai_explanation.set_text("")
                        _ai_show_evidence(reason or ai_evidence_default)

                    def _ensure_ai_run_current():
                        row = db.get_run(run_id)
                        current = bool(
                            row is not None
                            and row["control_sock"] == ai_state["control_sock"]
                            and (row["pause_context"] or "")
                            == (ai_state["pause_context"] or "")
                            and run_state(row, control_sock_alive(row)) == "waiting"
                        )
                        if not current:
                            _reset_ai(
                                "Run or pause context changed; ask AI again")
                            return None
                        return row

                    def _on_editor_change(_e=None):
                        expected = ai_state.get("expected_editor_value")
                        if expected is not None and editor.value == expected:
                            ai_state["expected_editor_value"] = None
                            return
                        ai_state["expected_editor_value"] = None
                        if ai_state["active"]:
                            _clear_ai_probes(
                                "Editor changed; re-run probes before resuming")

                    def _set_editor_text(text):
                        ai_state["expected_editor_value"] = text
                        editor.value = text

                    def _ai_target_candidate(document):
                        target, error = doctor._find_target(
                            document, service, panel["step_number"],
                            panel["reason"])
                        if error:
                            raise ValueError(error)
                        prefix = extract_locator_prefix(
                            target["step"].get("methods") or [])
                        return {"methods": prefix}

                    async def _probe_ai_locators(_e=None):
                        if not ai_state["active"] or ai_state["busy"]:
                            return
                        row = _ensure_ai_run_current()
                        if row is None:
                            return
                        _clear_ai_probes("Probing the current proposal…")
                        generation = ai_state["generation"]
                        ai_state["busy"] = True
                        editor.disable()
                        _update_ai_gate()
                        try:
                            ok, error, document = validate_recipe(editor.value)
                            ai_state["recipe_valid"] = ok
                            if not ok:
                                raise ValueError(error)
                            candidate = _ai_target_candidate(document)
                            payload = await asyncio.to_thread(
                                send_action, row["control_sock"],
                                "locator_test", locator=candidate)
                            if generation != ai_state["generation"]:
                                return
                            if _ensure_ai_run_current() is None:
                                return
                            matches = payload.get("matches")
                            visible = payload.get("visible")
                            ai_probe_box.clear()
                            if (type(matches) is int and matches == 1
                                    and visible is True):
                                ai_state["locators"] = [candidate]
                                ai_state["probes_valid"] = True
                                with ai_probe_box:
                                    ui.label(
                                        "Locator 1: exactly one visible match"
                                    ).classes("text-xs text-emerald-400") \
                                        .mark("recipe-ai-probe-1")
                                set_result(
                                    "Proposed locator verified; review the "
                                    "diff, then Save & Resume.", True)
                            else:
                                ai_state["locators"] = []
                                ai_state["probes_valid"] = False
                                with ai_probe_box:
                                    ui.label(
                                        f"Locator 1: expected exactly one "
                                        f"visible match (matches={matches}, "
                                        f"visible={visible})"
                                    ).classes("text-xs text-rose-400") \
                                        .mark("recipe-ai-probe-1")
                                set_result(
                                    "Save & Resume is locked until every "
                                    "proposed locator has exactly one visible "
                                    "match.", False)
                        except (ControlError, ValueError) as error:
                            if generation != ai_state["generation"]:
                                return
                            ai_state["locators"] = []
                            ai_state["probes_valid"] = False
                            ai_probe_box.clear()
                            with ai_probe_box:
                                ui.label(f"Probe failed: {error}").classes(
                                    "text-xs text-rose-400") \
                                    .mark("recipe-ai-probe-error")
                            set_result(f"Probe failed: {error}", False)
                        finally:
                            if generation == ai_state["generation"]:
                                ai_state["busy"] = False
                                editor.enable()
                                _update_ai_gate()

                    async def on_ask_ai(_e=None):
                        nonlocal ai_settings, ai_config_error
                        if ai_state["busy"]:
                            return
                        try:
                            ai_settings = config.llm_settings(db)
                            ai_config_error = None
                        except ValueError as error:
                            ai_settings = None
                            ai_config_error = str(error)
                            _ai_show_evidence(str(error), error=True)
                            _update_ai_gate()
                            return
                        if not ai_settings["url"] or not ai_settings["model"]:
                            _ai_show_evidence(
                                "Configure LLM base URL and model in Settings "
                                "before using Ask AI.", error=True)
                            _update_ai_gate()
                            return
                        row = db.get_run(run_id)
                        if (not ai_panel_eligible or row is None
                                or not row["control_sock"]
                                or run_state(row, control_sock_alive(row))
                                != "waiting"):
                            _reset_ai(
                                "Open a live step or download pause before "
                                "using Ask AI.")
                            return
                        try:
                            pause_ctx = json.loads(row["pause_context"] or "")
                            if not isinstance(pause_ctx, dict):
                                raise ValueError(
                                    "pause context must be a JSON object")
                            image_url = None
                            evidence_text = ai_evidence_default
                            if ai_settings["vision"]:
                                try:
                                    image_url = doctor.vision_image_url(pause_ctx)
                                    if image_url is None:
                                        raise ValueError(
                                            "pause has no screenshot data")
                                    doctor.validate_vision_endpoint(
                                        ai_settings["url"])
                                    evidence_text = (
                                        "AI evidence: recipe + pause text/DOM "
                                        "+ screenshot. Endpoint validated "
                                        "local/LAN; screenshot will be sent."
                                    )
                                except ValueError as error:
                                    image_url = None
                                    evidence_text = (
                                        "AI evidence: recipe + pause text/DOM "
                                        f"only; screenshot not sent ({error})."
                                    )
                            ai_state["evidence_text"] = evidence_text
                            _ai_show_evidence(
                                evidence_text,
                                error=bool(ai_settings["vision"])
                                and image_url is None,
                            )
                            api_key = doctor.resolve_llm_api_key(
                                db, ai_settings["key_source"])
                        except ValueError as error:
                            _ai_show_evidence(str(error), error=True)
                            set_result(str(error), False)
                            return
                        _clear_ai_probes("Contacting the configured LLM…")
                        generation = ai_state["generation"]
                        ai_state["busy"] = True
                        ai_state["pause_context"] = row["pause_context"] or ""
                        ai_state["control_sock"] = row["control_sock"]
                        editor.disable()
                        _update_ai_gate()
                        proceed_to_probe = False
                        try:
                            result = await asyncio.wait_for(
                                asyncio.to_thread(
                                    doctor.propose_fix,
                                    service,
                                    editor.value,
                                    pause_ctx,
                                    llm_url=ai_settings["url"],
                                    llm_model=ai_settings["model"],
                                    llm_api_key=api_key,
                                    timeout=ai_settings["timeout"],
                                    recipe_name=save_path.name,
                                    image_url=image_url,
                                ),
                                timeout=ai_settings["timeout"] + 5,
                            )
                            if generation != ai_state["generation"]:
                                return
                            if not result["ok"]:
                                message = result["error"] or "AI proposal failed"
                                set_result(message, False)
                                _ai_show_evidence(message, error=True)
                                return
                            if result["fix_type"] == "none":
                                set_result(
                                    result["explanation"]
                                    or "No restricted AI fix is available.",
                                    False,
                                )
                                return
                            _set_editor_text(result["new_text"])
                            ai_state["active"] = True
                            ai_state["proposal_current"] = True
                            ai_state["recipe_valid"] = True
                            ai_explanation.set_text(
                                result["explanation"] or "AI proposal")
                            ai_diff.value = result["diff"]
                            ai_review.visible = True
                            _ai_show_evidence(
                                ai_state.get("evidence_text")
                                or ai_evidence_default)
                            set_result(
                                "AI proposal loaded; verifying the proposed "
                                "locator…", True)
                            refresh_contribute(editor.value)
                            proceed_to_probe = True
                        except TimeoutError:
                            if generation == ai_state["generation"]:
                                message = (
                                    "AI request timed out; the recipe was not "
                                    "changed")
                                set_result(message, False)
                                _ai_show_evidence(message, error=True)
                        except (ControlError, ValueError) as error:
                            if generation == ai_state["generation"]:
                                set_result(f"AI failed: {error}", False)
                                _ai_show_evidence(str(error), error=True)
                        finally:
                            if generation == ai_state["generation"]:
                                ai_state["busy"] = False
                                editor.enable()
                                _update_ai_gate()
                        if proceed_to_probe:
                            await _probe_ai_locators()

                    editor.on_value_change(_on_editor_change)
                    ask_btn.on("click", on_ask_ai)
                    ai_reprobe.on("click", _probe_ai_locators)
                    if ai_config_error:
                        _ai_show_evidence(ai_config_error, error=True)
                    _update_ai_gate()
                    service_tasks = [
                        t for t in db.list_tasks() if t["service"] == service
                    ]
                    if service_tasks:
                        target_task = service_tasks[0]
                        if repair_run is not None:
                            for t in service_tasks:
                                if t["id"] == repair_run["task_id"]:
                                    target_task = t
                                    break

                        selected_tid = {"id": target_task["id"]}

                        async def on_test_run(_e=None) -> None:
                            tid = selected_tid["id"]
                            prev_runs = db.list_runs(tid)
                            prev_id = prev_runs[0]["id"] if prev_runs else 0
                            started = await orchestrator.start_run(tid)
                            if not started:
                                ui.notify(
                                    "Not started (already running/waiting?)",
                                    type="warning")
                                return
                            ui.notify("Run started", type="positive")
                            for _ in range(25):
                                cur_runs = db.list_runs(tid)
                                if cur_runs and cur_runs[0]["id"] > prev_id:
                                    ui.navigate.to(f"/runs/{cur_runs[0]['id']}")
                                    return
                                await asyncio.sleep(0.1)

                        async def start_rerecord(
                                tid=None,
                                reset_profile: bool = False) -> None:
                            tid = selected_tid["id"] if tid is None else tid
                            prev_runs = db.list_runs(tid)
                            prev_id = prev_runs[0]["id"] if prev_runs else 0
                            kwargs = {"manual": True}
                            if reset_profile:
                                kwargs["reset_profile"] = True
                            started = await orchestrator.start_run(
                                tid, **kwargs)
                            if not started:
                                ui.notify(
                                    "Not started (already running/waiting?)",
                                    type="warning")
                                return
                            ui.notify(
                                "Manual capture started — finish the "
                                "session to review the proposal",
                                type="positive")
                            for _ in range(25):
                                cur_runs = db.list_runs(tid)
                                if cur_runs and cur_runs[0]["id"] > prev_id:
                                    ui.navigate.to(f"/runs/{cur_runs[0]['id']}")
                                    return
                                await asyncio.sleep(0.1)

                        def on_rerecord(_e=None) -> None:
                            tid = selected_tid["id"]
                            with ui.dialog() as dlg, ui.card().classes(
                                    "w-[28rem] bg-slate-900 border "
                                    "border-slate-700 gap-3") \
                                    .mark("recipe-rerecord-dialog"):
                                ui.label("Capture recipe").classes(
                                    "text-h6 text-slate-100")
                                ui.label(
                                    "Starts a manual browser session for this "
                                    "task. Click Start capture in the session "
                                    "before navigating and downloading."
                                ).classes("text-sm text-slate-300")
                                reset_switch = ui.switch(
                                    "Reset browser profile", value=False
                                ).mark("recipe-rerecord-reset-profile")
                                ui.label(
                                    "Optional: wipes the shared browser "
                                    "profile before launch. This drops the "
                                    "persisted login that automatic runs rely "
                                    "on; your new login will be saved back to "
                                    "the same profile."
                                ).classes("text-xs text-slate-400") \
                                    .mark("recipe-rerecord-reset-hint")
                                with ui.row().classes(
                                        "w-full justify-end gap-2 mt-2"):
                                    ui.button(
                                        "Cancel", on_click=dlg.close
                                    ).props("no-caps flat") \
                                        .mark("recipe-rerecord-cancel")

                                    async def _confirm(_e=None) -> None:
                                        do_reset = bool(reset_switch.value)
                                        dlg.close()
                                        await start_rerecord(
                                            tid=tid, reset_profile=do_reset)

                                    ui.button(
                                        "Start capture",
                                        icon="fiber_manual_record",
                                        on_click=_confirm,
                                    ).props("no-caps color=primary") \
                                        .mark("recipe-rerecord-confirm")
                            dlg.open()

                        run_arrow_btn = ui.button(
                            icon=ACTION_ICONS["run"],
                            on_click=on_test_run,
                        ).props("outline").mark("recipe-test-run")
                        with run_arrow_btn:
                            ui.tooltip("Run")
                        if any((t["user"] or "").strip() for t in service_tasks):
                            user_options = {
                                t["id"]: (t["user"] or "—")
                                for t in service_tasks
                            }
                            ui.select(
                                user_options,
                                value=target_task["id"],
                                on_change=lambda e: selected_tid.__setitem__(
                                    "id", e.value),
                            ).props("dense outlined options-dense") \
                                .classes("min-w-[10rem]") \
                                .mark("recipe-run-user")
                        ui.button(
                            "Capture", icon="fiber_manual_record",
                            on_click=on_rerecord,
                        ).props("no-caps outline").mark("recipe-rerecord")
                    delete_target = (
                        save_path if save_path.exists()
                        else (path if path.exists() else None)
                    )
                    if delete_target is not None:
                        def on_delete_recipe(_e=None,
                                             target=delete_target) -> None:
                            with ui.dialog() as dlg, ui.card().classes(
                                    "w-[26rem] bg-slate-900 border "
                                    "border-slate-700 gap-3") \
                                    .mark("recipe-delete-dialog"):
                                ui.label(f"Delete recipe '{service}'?").classes(
                                    "text-h6 text-slate-100")
                                ui.label(
                                    f"Removes the local recipe file "
                                    f"({target.name}). Tasks using this "
                                    f"service are kept, but automatic runs "
                                    f"will need a recipe again."
                                ).classes("text-sm text-slate-300")
                                with ui.row().classes(
                                        "w-full justify-end gap-2 mt-2"):
                                    ui.button(
                                        "Cancel", on_click=dlg.close
                                    ).props("no-caps flat") \
                                        .mark("recipe-delete-cancel")

                                    def _confirm_delete(_e=None) -> None:
                                        dlg.close()
                                        try:
                                            target.unlink(missing_ok=True)
                                        except OSError as exc:
                                            ui.notify(
                                                f"Delete failed: {exc}",
                                                type="negative")
                                            return
                                        ui.notify(
                                            f"Deleted {target.name}",
                                            type="positive")
                                        ui.navigate.to("/recipes")

                                    ui.button(
                                        "Delete", icon="delete",
                                        on_click=_confirm_delete,
                                    ).props("no-caps color=negative") \
                                        .mark("recipe-delete-confirm")
                            dlg.open()

                        ui.space()
                        ui.button(
                            "Delete", icon="delete",
                            on_click=on_delete_recipe,
                        ).props("no-caps outline color=negative") \
                            .mark("recipe-delete")
                run_section = ui.column().classes("w-full")

            if has_split:
                default_tab = (
                    "repair" if has_repair
                    else ("proposal" if has_proposal else "catalog")
                )
                with ui.column().classes(
                    "w-full min-w-0 lg:col-span-5 gap-2"
                ).mark("recipe-split-right"):
                    with ui.tabs().classes("w-full").props(
                        "dense no-caps align=left"
                    ).mark("recipe-split-tabs") as split_tabs:
                        if has_repair:
                            ui.tab("repair", label="Repair", icon="build") \
                                .mark("recipe-tab-repair")
                        if has_proposal:
                            ui.tab("proposal", label="Proposal Diff",
                                   icon="difference") \
                                .mark("recipe-tab-proposal")
                        if has_catalog_diff:
                            ui.tab("catalog", label="Catalog Diff",
                                   icon="compare_arrows") \
                                .mark("recipe-tab-catalog")

                    with ui.tab_panels(split_tabs, value=default_tab).classes(
                        "w-full bg-transparent"
                    ).props("animated=false").mark("recipe-split-panels"):
                        if has_repair:
                            with ui.tab_panel("repair").classes("p-0"):
                                _render_failure_panel()

                        if has_proposal:
                            with ui.tab_panel("proposal").classes("p-0"):
                                with ui.card().classes(
                                    "w-full border border-slate-800 gap-2"
                                ).mark("recipe-proposal-diff-panel"):
                                    ui.label(
                                        f"Proposal (run {proposal_run_id}) "
                                        f"vs {path.name}"
                                        if path.exists()
                                        else f"New recipe proposal (run {proposal_run_id})"
                                    ).classes("text-sm font-medium text-emerald-300")
                                    proposal_diff_box = ui.column().classes(
                                        "w-full gap-1"
                                    )

                                    def _render_proposal_diff(_e=None) -> None:
                                        proposal_diff_box.clear()
                                        base_text = text or ""
                                        cur_text = editor.value or ""
                                        diff_lines = list(difflib.unified_diff(
                                            base_text.splitlines(),
                                            cur_text.splitlines(),
                                            fromfile=(path.name if path.exists()
                                                      else "(none)"),
                                            tofile=f"proposal (run {proposal_run_id})",
                                            lineterm="",
                                        ))
                                        with proposal_diff_box:
                                            if not path.exists():
                                                ui.label(
                                                    "No local recipe on disk yet — "
                                                    "saving will create it."
                                                ).classes("text-xs text-slate-400")
                                            if diff_lines:
                                                added = sum(
                                                    1 for ln in diff_lines
                                                    if ln.startswith("+")
                                                    and not ln.startswith("+++")
                                                )
                                                removed = sum(
                                                    1 for ln in diff_lines
                                                    if ln.startswith("-")
                                                    and not ln.startswith("---")
                                                )
                                                ui.label(
                                                    f"+{added} / -{removed} lines"
                                                ).classes("text-xs text-slate-400")
                                                ui.code(
                                                    "\n".join(diff_lines[:120]),
                                                    language="diff",
                                                ).classes(
                                                    "w-full text-xs overflow-auto "
                                                    "max-h-[26rem]"
                                                ).mark("recipe-proposal-diff")
                                            else:
                                                ui.label(
                                                    "No differences from saved recipe."
                                                ).classes("text-xs text-slate-400")

                                    refresh_proposal_diff_ref["fn"] = _render_proposal_diff
                                    _render_proposal_diff()
                                    editor.on_value_change(
                                        lambda _e: _render_proposal_diff()
                                    )

                        if has_catalog_diff:
                            with ui.tab_panel("catalog").classes("p-0"):
                                with ui.card().classes(
                                    "w-full border border-slate-800 gap-2"
                                ).mark("recipe-catalog-diff-panel"):
                                    with ui.row().classes(
                                        "w-full items-center justify-between gap-2"
                                    ):
                                        ui.label(
                                            f"Catalog ({entry.get('version') or 'latest'}) "
                                            f"vs {path.name}"
                                        ).classes("text-sm font-medium text-sky-300")
                                        cat_diff_btn = ui.button(
                                            "Load diff", icon="difference",
                                        ).props("no-caps dense flat size=sm") \
                                            .mark("recipe-catalog-diff-load")
                                    cat_diff_box = ui.column().classes(
                                        "w-full gap-1"
                                    )

                                    async def _load_catalog_diff(_e=None) -> None:
                                        cat_diff_btn.disable()
                                        cat_diff_box.clear()
                                        with cat_diff_box:
                                            ui.label("Loading catalog diff…") \
                                                .classes("text-xs text-slate-400")
                                        cat_text = entry.get("yaml") or None
                                        cat_err = None
                                        if cat_text is None:
                                            cat_url = catalog.catalog_url(db)
                                            if cat_url is None:
                                                cat_diff_box.clear()
                                                with cat_diff_box:
                                                    ui.label("Catalog is disabled.") \
                                                        .classes("text-xs text-slate-400")
                                                cat_diff_btn.enable()
                                                return
                                            cat_text, cat_err = await asyncio.to_thread(
                                                catalog.fetch_recipe_file, cat_url, entry)
                                        cat_diff_box.clear()
                                        with cat_diff_box:
                                            if cat_err is not None or cat_text is None:
                                                ui.label(
                                                    f"Could not load catalog recipe: {cat_err}"
                                                ).classes("text-xs text-rose-400")
                                            else:
                                                diff_lines = list(difflib.unified_diff(
                                                    cat_text.splitlines(),
                                                    (editor.value or "").splitlines(),
                                                    fromfile="catalog",
                                                    tofile=path.name,
                                                    lineterm="",
                                                ))
                                                if diff_lines:
                                                    added = sum(
                                                        1 for ln in diff_lines
                                                        if ln.startswith("+")
                                                        and not ln.startswith("+++")
                                                    )
                                                    removed = sum(
                                                        1 for ln in diff_lines
                                                        if ln.startswith("-")
                                                        and not ln.startswith("---")
                                                    )
                                                    ui.label(
                                                        f"+{added} / -{removed} lines vs catalog"
                                                    ).classes("text-xs text-slate-400")
                                                    ui.code(
                                                        "\n".join(diff_lines[:120]),
                                                        language="diff",
                                                    ).classes(
                                                        "w-full text-xs overflow-auto "
                                                        "max-h-[26rem]"
                                                    ).mark("recipe-catalog-diff-code")
                                                else:
                                                    ui.label(
                                                        "No line differences from catalog."
                                                    ).classes("text-xs text-slate-400")
                                        cat_diff_btn.set_text("Refresh diff")
                                        cat_diff_btn.enable()

                                    cat_diff_btn.on("click", _load_catalog_diff)

        def set_result(message: str, ok: bool) -> None:
            result_label.text = message
            result_label.classes(
                replace="text-emerald-400" if ok else "text-rose-400")

        def show_goto_repair(show: bool) -> None:
            """The goto-first repair offer's visibility (Step 8): shown
            only while the gate fails with the goto contract error. When
            it appears, the URL input is prefilled once with the vault
            item's login URI (fetched live; an unreachable vault leaves
            the input empty for a manual entry) - a cleared or edited
            input is never overwritten."""
            if not show:
                goto_card.visible = False
                return
            if not (goto_url_input.value or "").strip():
                url = _vault_login_url(db, service, tasks)
                if url:
                    goto_url_input.value = url
            goto_card.visible = True

        def render_warnings(doc) -> None:
            warnings_box.clear()
            warns = _semantic_warnings(doc)
            if not warns:
                return
            with warnings_box:
                for w in warns:
                    ui.label(f"Warning: {w}").classes(
                        "text-xs text-amber-300") \
                        .mark("recipe-warning-item")
                updated_login, login_steps = mark_legacy_login_steps_graceful(doc)
                if updated_login is not None and login_steps:
                    def _on_mark_graceful(_e=None, udoc=updated_login,
                                          steps_changed=login_steps) -> None:
                        editor.value = recipe_yaml.dump_recipe(udoc)
                        ok2, err2, data2 = validate_recipe(editor.value)
                        set_result(
                            f"Marked {_format_step_list(steps_changed)} graceful."
                            if ok2 else err2,
                            ok2,
                        )
                        render_warnings(data2 if ok2 else None)
                        refresh_contribute(editor.value)

                    ui.button(
                        "Mark login steps graceful",
                        icon="shield",
                        on_click=_on_mark_graceful,
                    ).props("no-caps dense outline color=warning") \
                        .mark("recipe-mark-login-graceful")

        def on_validate(_e=None) -> None:
            ok, error, data = validate_recipe(editor.value)
            set_result("Valid." if ok else error, ok)
            if ai_state["active"]:
                ai_state["recipe_valid"] = ok
                _update_ai_gate()
            render_warnings(data if ok else None)
            refresh_contribute(editor.value)
            show_goto_repair(not ok and is_goto_contract_error(error))

        def on_prepend_goto(_e=None) -> None:
            """The **Prepend goto** repair action (Step 8): the edited
            document is parsed, each service block that does not begin
            with a goto gets the goto step at the top (all steps
            renumbered, outer + nested, the trainer's convention), the
            editor reloads with the rewritten YAML, and the gate is
            re-run. The input is never mutated; a URL-less or
            non-recipe document is an inline error."""
            url = (goto_url_input.value or "").strip()
            if not url:
                set_result("enter the service page URL to prepend the "
                           "goto", False)
                return
            try:
                doc = yaml.safe_load(editor.value)
            except yaml.YAMLError as e:
                set_result(f"invalid YAML in the editor: {str(e).strip()}",
                           False)
                return
            new_doc = prepend_goto_step(doc, url)
            if new_doc is None:
                set_result("the edited document is not a recipe with "
                           "service steps; edit the YAML directly.", False)
                return
            editor.value = recipe_yaml.dump_recipe(new_doc)
            ok, error, _data = validate_recipe(editor.value)
            set_result("Valid." if ok else error, ok)
            refresh_contribute(editor.value)
            show_goto_repair(not ok and is_goto_contract_error(error))

        def build_run_section() -> None:
            run_section.clear()

        def on_save(_e=None, *, preserve_ai=False) -> bool:
            """Save = validate -> save_recipe (the local recipe file only;
            it never commits - publishing is the explicit quality-gated
            Contribute / Push action). Validation failure writes nothing."""
            ok, error, new_data = validate_recipe(editor.value)
            if not ok:
                set_result(error, False)
                render_warnings(None)
                show_goto_repair(is_goto_contract_error(error))
                ui.notify("Recipe does not validate; nothing saved",
                          type="negative")
                return False
            show_goto_repair(False)
            render_warnings(new_data)
            ok, error = save_recipe(save_path, editor.value)
            if not ok:
                set_result(error, False)
                ui.notify(error, type="negative")
                return False
            set_result(f"Saved {save_path.name}.", True)
            if not preserve_ai and ai_state["active"]:
                _clear_ai_probes(
                    "Recipe saved; re-run probes before Save & Resume")
            build_run_section()
            refresh_contribute(None)
            return True

        async def on_save_and_resume(_e=None) -> None:
            if ai_state["active"]:
                if (ai_state["busy"] or not ai_state["proposal_current"]
                        or not ai_state["recipe_valid"]
                        or not ai_state["probes_valid"]
                        or not ai_state["locators"]):
                    set_result(
                        "Validate and verify every proposed locator before "
                        "Save & Resume.", False)
                    return
                if _ensure_ai_run_current() is None:
                    return
            if not on_save(preserve_ai=ai_state["active"]):
                return
            if repair_run is None or not repair_run["control_sock"]:
                return
            if ai_state["active"]:
                row = _ensure_ai_run_current()
                if row is None:
                    return
                try:
                    expected_hash = recipe_mod.recipe_file_sha256(save_path)
                    await asyncio.to_thread(
                        send_action, row["control_sock"], "resume_verified",
                        expected_recipe_sha256=expected_hash,
                        locators=ai_state["locators"])
                except (ControlError, OSError, ValueError) as e:
                    _clear_ai_probes(
                        "Verified resume was rejected; re-run probes")
                    ui.notify(
                        f"Saved, but verified resume failed: {e}",
                        type="warning")
                    return
            else:
                try:
                    await asyncio.to_thread(
                        send_action, repair_run["control_sock"], "resume")
                except ControlError as e:
                    ui.notify(f"Saved, but resume failed: {e}", type="warning")
                    return
            ui.notify("Saved and resumed run")
            ui.navigate.to(f"/runs/{repair_run['id']}")

        async def on_retry_login(_e=None) -> None:
            if retry_btn is None or retry_state["busy"] or ai_state["busy"]:
                return
            if retry_state["used"]:
                set_result("Retry once was already used for this run", False)
                return

            def _current(row):
                return bool(
                    row is not None
                    and row["control_sock"] == repair_run["control_sock"]
                    and (row["pause_context"] or "")
                    == (repair_run["pause_context"] or "")
                    and run_state(row, control_sock_alive(row)) == "waiting"
                )

            row = db.get_run(run_id)
            if not _current(row):
                retry_btn.set_enabled(False)
                set_result("Run or pause context changed; retry is unavailable", False)
                return
            if ai_state["active"]:
                if (not ai_state["proposal_current"]
                        or not ai_state["recipe_valid"]
                        or not ai_state["probes_valid"]
                        or not ai_state["locators"]):
                    set_result(
                        "Validate and verify every proposed locator before "
                        "Retry once.", False)
                    return
                if _ensure_ai_run_current() is None:
                    return
            try:
                active_text = save_path.read_text(encoding="utf-8")
            except OSError as error:
                set_result(str(error), False)
                return
            dialog_editor_value = editor.value
            diff = "\n".join(difflib.unified_diff(
                active_text.splitlines(), dialog_editor_value.splitlines(),
                fromfile="a/active.yaml", tofile="b/editor.yaml", lineterm=""))
            task = db.get_task(repair_run["task_id"])
            warning = (
                f"Login failures used: {task['login_failures']} / "
                f"{task['login_failure_limit']}. The remaining budget is an "
                "estimate, not a guarantee. BillCollector cannot prove portal "
                "idempotency: this retry may duplicate the login action or "
                "contribute to account lockout."
            )
            if task["login_pending_run_id"] is not None:
                warning += (" Another run may own an unresolved attempt; the "
                            "runner will enforce ownership and budget.")
            dialog = ui.dialog().mark("recipe-retry-dialog")
            with dialog, ui.card():
                ui.label("Retry login once?").classes("text-h6")
                ui.label(warning).classes(
                    "text-sm text-amber-300").mark("recipe-retry-warning")
                ui.label(
                    "Exactly one retry is allowed for this run. After any "
                    "failure, the rest of the run is verify-only."
                ).classes("text-xs text-slate-400").mark("recipe-retry-budget")
                ui.textarea(value=diff).props(
                    "readonly outlined autogrow").classes(
                    "w-full font-mono text-xs").mark("recipe-retry-diff")
                with ui.row().classes("gap-2"):
                    ui.button("Cancel", on_click=lambda: dialog.close()) \
                        .props("no-caps dense flat").mark("recipe-retry-cancel")
                    confirm = ui.button(
                        "Retry once", icon="replay") \
                        .props("no-caps dense color=warning") \
                        .mark("recipe-retry-login-confirm")

            async def _confirm(_e=None) -> None:
                dialog.close()
                if retry_state["busy"]:
                    return
                if editor.value != dialog_editor_value:
                    set_result("Editor changed; open Retry once again", False)
                    return
                retry_state["busy"] = True
                _update_ai_gate()
                try:
                    if not on_save(preserve_ai=ai_state["active"]):
                        return
                    fresh = db.get_run(run_id)
                    if not _current(fresh):
                        set_result(
                            "Run or pause context changed; retry is unavailable",
                            False)
                        return
                    expected_hash = recipe_mod.recipe_file_sha256(save_path)
                    response = await asyncio.to_thread(
                        send_action, fresh["control_sock"], "resume_login",
                        expected_recipe_sha256=expected_hash, mode="retry")
                    if response.get("verified"):
                        message = ("Retry submitted and login proven"
                                   if response.get("submitted")
                                   else "Login already proven; no retry submit needed")
                        ui.notify(message, type="positive")
                        ui.navigate.to(f"/runs/{run_id}")
                    else:
                        retry_state["used"] = True
                        retry_btn.set_enabled(False)
                        set_result(
                            response.get("error") or "Retry was not proven", False)
                except ControlError as error:
                    response = getattr(error, "response", {}) or {}
                    if response.get("outcome") == "login_blocked":
                        ui.navigate.to(f"/runs/{run_id}")
                    else:
                        if (response.get("retry_used")
                                or "already used" in str(error)):
                            retry_state["used"] = True
                            retry_btn.set_enabled(False)
                        set_result(f"Retry failed: {error}", False)
                except (OSError, ValueError) as error:
                    set_result(f"Retry failed: {error}", False)
                finally:
                    retry_state["busy"] = False
                    _update_ai_gate()

            confirm.on("click", _confirm)
            dialog.open()

        if retry_btn is not None:
            retry_btn.on("click", on_retry_login)
        validate_btn.on("click", on_validate)
        save_btn.on("click", on_save)
        if save_resume_btn is not None:
            save_resume_btn.on("click", on_save_and_resume)
        goto_btn.on("click", on_prepend_goto)
        if proposal_text is not None:
            _ok, _err, _pdata = validate_recipe(editor.value)
            if _ok:
                render_warnings(_pdata)
