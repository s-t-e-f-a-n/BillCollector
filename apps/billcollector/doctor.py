# -*- coding: utf-8 -*-
"""Offline LLM recipe doctor and reusable restricted proposal pipeline.

Given a service recipe and one captured pause context, the pipeline proposes a
leading-locator replacement or a restricted graceful-click insertion through a
local OpenAI-compatible LLM endpoint. Full-recipe output, action/position
changes, download insertions, and download-wrapper changes are rejected.

Design constraints:

- Text/DOM LLM input by default; an optional pause screenshot is sent
  only through the validated local/LAN vision transport.
- Strict-JSON output contract (``fix_type`` step/insert/none).
- Every proposal passes the existing ``validate_recipe`` gate before
  it is shown or written.
- The recipe file is only touched with ``--apply`` (the
  human-approval gate); the default is a dry-run diff on stdout.
- Dev-side only: no daemon import, no protocol change, the daemon is
  unaffected when the LLM endpoint is down or missing.
"""

import base64
import copy
import difflib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
from pathlib import Path
from urllib.parse import urlsplit

import requests
from vault_transport import LOCAL_NETWORKS

from . import config, locators, recipe_yaml, recipes, vault


class LLMKeyError(ValueError):
    pass


def _order_method(method):
    """One method entry with its keys in the recipe's order."""
    if not isinstance(method, dict):
        return method
    ordered = {}
    for key in ("method", "arguments"):
        if key in method:
            ordered[key] = method[key]
    for key in method:
        if key not in ordered:
            ordered[key] = method[key]
    return ordered


def serialize_step(step) -> str:
    """One step as a YAML block (keys in the recipe's order)."""
    ordered = {}
    for key in ("step", "description", "graceful", "methods", "steps",
                "submit", "phases"):
        if key in step:
            ordered[key] = step[key]
    for key in step:
        if key not in ordered:
            ordered[key] = step[key]
    if isinstance(ordered.get("methods"), list):
        ordered["methods"] = [_order_method(m)
                              for m in ordered["methods"]]
    # The catalog's quote style (recipe_yaml): plain keys and
    # structural scalars, double-quoted argument string values - the
    # splice then matches the surrounding file's formatting.
    return recipe_yaml.dump_recipe(ordered)


_STEP_RE = re.compile(r"^(\s*)- step:\s*(\d+)\s*$")


def _top_level_step_blocks(lines):
    """``[(step_number, indent, start, end)]`` of the top-level steps.

    Top level = the smallest ``- step:`` indent in the file (nested
    ``expect_download`` steps are deeper). ``end`` is the index of the
    first line after the block (exclusive): the next top-level step,
    the first shallower line, or EOF."""
    blocks = []
    for index, line in enumerate(lines):
        match = _STEP_RE.match(line)
        if match:
            blocks.append([int(match.group(2)), len(match.group(1)),
                           index, None])
    if not blocks:
        return []
    top = min(block[1] for block in blocks)
    tops = [block for block in blocks if block[1] == top]
    for pos, block in enumerate(tops):
        if pos + 1 < len(tops):
            block[3] = tops[pos + 1][2]
        else:
            end = len(lines)
            for after in range(block[2] + 1, len(lines)):
                line = lines[after]
                if not line.strip():
                    continue
                if len(line) - len(line.lstrip()) < top:
                    end = after
                    break
            block[3] = end
    return [(block[0], block[1], block[2], block[3]) for block in tops]


def replace_step_in_text(text, step_number, fixed_step):
    """Replace the top-level step ``step_number`` block in the raw
    recipe text with the re-serialized ``fixed_step``.

    Only the step's own lines are re-serialized; every other line of
    the file stays byte-identical (minimal review diff). Returns the
    new text, or ``None`` when the step is absent from the top-level
    steps (nested steps are never repaired)."""
    if not isinstance(fixed_step, dict) or not isinstance(
            fixed_step.get("methods"), list):
        return None
    if "step" not in fixed_step:
        fixed_step = {"step": step_number, **fixed_step}
    if fixed_step.get("step") != step_number:
        return None
    lines = text.splitlines()
    blocks = _top_level_step_blocks(lines)
    match = next((block for block in blocks if block[0] == step_number),
                 None)
    if match is None:
        return None
    _number, indent, start, end = match
    dumped = serialize_step(fixed_step).splitlines()
    body = []
    for pos, line in enumerate(dumped):
        if pos == 0:
            body.append(" " * indent + "- " + line)
        else:
            body.append(" " * (indent + 2) + line)
    new_text = "\n".join(lines[:start] + body + lines[end:])
    if text.endswith("\n"):
        new_text += "\n"
    return new_text


def _service_entry(document, service):
    if not isinstance(document, dict):
        return None
    services = document.get("services")
    if not isinstance(services, list) or not services:
        return None
    if service is None:
        if len(services) != 1:
            return None
        index = 0
    else:
        matches = [index for index, entry in enumerate(services)
                   if isinstance(entry, dict)
                   and entry.get("serviceName") == service]
        if not matches and len(services) == 1:
            index = 0
        elif len(matches) == 1:
            index = matches[0]
        else:
            return None
    entry = services[index]
    if not isinstance(entry, dict) or not isinstance(entry.get("steps"), list):
        return None
    return index, entry


def _step_nodes(steps):
    for step in steps:
        if not isinstance(step, dict):
            continue
        yield step
        yield from _step_nodes(step.get("steps") or [])
        if isinstance(step.get("submit"), dict):
            yield from _step_nodes([step["submit"]])
        for phase in step.get("phases") or []:
            if not isinstance(phase, dict):
                continue
            yield from _step_nodes(phase.get("steps") or [])
            if isinstance(phase.get("submit"), dict):
                yield from _step_nodes([phase["submit"]])


def _unique_numbers(service):
    numbers = [node.get("step") for node in _step_nodes(service["steps"])]
    if any(isinstance(number, bool) or not isinstance(number, int)
           for number in numbers):
        return False
    return len(numbers) == len(set(numbers))


def _canonical_numbers(service):
    original = list(_step_nodes(service["steps"]))
    canonical_steps = copy.deepcopy(service["steps"])
    recipes._renumber_steps(canonical_steps)
    canonical = list(_step_nodes(canonical_steps))
    return (len(original) == len(canonical)
            and all(old.get("step") == new.get("step")
                    for old, new in zip(original, canonical)))


def _find_target(document, service, pause_number, reason):
    entry = _service_entry(document, service)
    if entry is None:
        return None, "service is missing or ambiguous"
    service_index, service_data = entry
    if not _unique_numbers(service_data):
        return None, "recipe step numbers are missing or duplicated"
    reason = reason or "step_failed"
    single = {"services": [service_data]}
    if reason == "download_failed":
        target_number = recipes.resolve_repair_step_number(
            single, pause_number, reason)
        if target_number is None:
            return None, "download pause has no nested locator repair target"
        found = recipes._find_repair_step(
            single, target_number, include_nested=True)
        if not found or len(found) != 4:
            return None, "download repair target is absent or malformed"
        _service_index, step_index, nested_index, node = found
        if nested_index is None:
            return None, "download replacement must target a nested step"
        wrapper = service_data["steps"][step_index]
        wrapper_methods = [method.get("method")
                           for method in wrapper.get("methods") or []
                           if isinstance(method, dict)]
        if "expect_download" not in wrapper_methods:
            return None, "download target is outside an expect_download wrapper"
        wrapper_number = pause_number
    elif reason == "step_failed":
        target_number = pause_number
        found = recipes._find_repair_step(single, target_number)
        if not found or len(found) != 3:
            return None, "top-level repair target is absent or has no locator prefix"
        _service_index, step_index, node = found
        nested_index = None
        wrapper_number = None
    else:
        return None, f"pause reason {reason!r} is not supported by this pipeline"
    return {
        "service_index": service_index,
        "step_index": step_index,
        "nested_index": nested_index,
        "number": target_number,
        "step": node,
        "wrapper_number": wrapper_number,
        "reason": reason,
    }, None


def _valid_locator_prefix(prefix):
    return locators.valid_locator_prefix(prefix)


def _merged_replacement(target, fixed_step):
    original = target["step"]
    if not isinstance(fixed_step, dict) or not isinstance(
            fixed_step.get("methods"), list):
        return None, "fixed_step must be an object with a methods list"
    number = fixed_step.get("step", target["number"])
    if (isinstance(number, bool) or not isinstance(number, int)
            or number != target["number"]):
        return None, "fixed_step.step does not match the repair target"
    for key, value in fixed_step.items():
        if key in {"step", "methods"}:
            continue
        if key not in original or original[key] != value:
            return None, "replacement may change only the leading locator prefix"
    original_methods = original.get("methods") or []
    fixed_methods = fixed_step["methods"]
    original_prefix = recipes._locator_prefix_len(original)
    fixed_prefix = recipes._locator_prefix_len(fixed_step)
    if original_prefix <= 0 or fixed_prefix <= 0:
        return None, "replacement target has no leading locator prefix"
    if original_methods[original_prefix:] != fixed_methods[fixed_prefix:]:
        return None, "replacement must preserve every trailing action method"
    if not _valid_locator_prefix(fixed_methods[:fixed_prefix]):
        return None, "replacement locator prefix is outside the read-only allowlist"
    merged = copy.deepcopy(original)
    merged["methods"] = copy.deepcopy(fixed_methods)
    return merged, None


def _apply_replacement(document, target, merged):
    new_document = copy.deepcopy(document)
    service = new_document["services"][target["service_index"]]
    if target["nested_index"] is None:
        node = service["steps"][target["step_index"]]
    else:
        node = service["steps"][target["step_index"]]["steps"][
            target["nested_index"]]
    node.clear()
    node.update(copy.deepcopy(merged))
    return new_document


def _raw_service_groups(lines, document):
    blocks = _top_level_step_blocks(lines)
    services = document.get("services") or []
    counts = [len(service.get("steps") or []) for service in services]
    if sum(counts) != len(blocks):
        return None
    groups = []
    position = 0
    for count in counts:
        groups.append(blocks[position:position + count])
        position += count
    return groups


def _block_end(lines, start, indent):
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if not line.strip():
            continue
        current = len(line) - len(line.lstrip())
        if current <= indent:
            return index
    return len(lines)


def _raw_target(lines, document, target):
    groups = _raw_service_groups(lines, document)
    if groups is None or target["service_index"] >= len(groups):
        return None
    group = groups[target["service_index"]]
    if target["nested_index"] is None:
        matches = [block for block in group
                   if block[0] == target["number"]]
        if len(matches) != 1:
            return None
        _number, indent, start, _end = matches[0]
        return start, indent, _block_end(lines, start, indent)
    wrappers = [block for block in group
                if block[0] == target["wrapper_number"]]
    if len(wrappers) != 1:
        return None
    wrapper = wrappers[0]
    candidates = []
    for index in range(wrapper[2] + 1, wrapper[3]):
        match = _STEP_RE.match(lines[index])
        if not match or int(match.group(2)) != target["number"]:
            continue
        indent = len(match.group(1))
        if indent > wrapper[1]:
            candidates.append((index, indent))
    if len(candidates) != 1:
        return None
    start, indent = candidates[0]
    return start, indent, _block_end(lines, start, indent)


def _serialize_block(step, indent):
    dumped = serialize_step(step).splitlines()
    body = []
    for position, line in enumerate(dumped):
        if position == 0:
            body.append(" " * indent + "- " + line)
        else:
            body.append(" " * (indent + 2) + line)
    return body


def _finish_text(text, new_document, target, lines):
    new_text = "\n".join(lines)
    if text.endswith("\n"):
        new_text += "\n"
    ok, error, data = recipes.validate_recipe(new_text)
    if not ok:
        return None, None, f"proposed recipe fails validation: {error}"
    if data != new_document:
        return None, None, "proposed recipe splice does not match the validated document"
    service = new_document["services"][target["service_index"]]
    if not _unique_numbers(service):
        return None, None, "proposed recipe contains duplicate step numbers"
    return new_text, new_document, None


def _restricted_step_text(text, document, service, pause, fixed_step):
    target, error = _find_target(
        document, service, pause.get("step_number"),
        pause.get("reason") or "step_failed")
    if error:
        return None, None, error
    merged, error = _merged_replacement(target, fixed_step)
    if error:
        return None, None, error
    new_document = _apply_replacement(document, target, merged)
    raw = _raw_target(text.splitlines(), document, target)
    if raw is None:
        return None, None, "repair target could not be located in the raw recipe"
    start, indent, end = raw
    lines = text.splitlines()
    new_lines = lines[:start] + _serialize_block(merged, indent) + lines[end:]
    return _finish_text(text, new_document, target, new_lines)


def _valid_insert(fixed_step, insert_before):
    if not isinstance(fixed_step, dict) or not isinstance(
            fixed_step.get("methods"), list):
        return "fixed_step must be an object with a methods list"
    if set(fixed_step) - {"step", "description", "graceful", "methods"}:
        return "insert may contain only step, description, graceful, and methods"
    if fixed_step.get("graceful") is not True:
        return "insert must be graceful"
    if "description" in fixed_step and not isinstance(
            fixed_step["description"], str):
        return "insert description must be a string"
    if "step" in fixed_step:
        number = fixed_step["step"]
        if (isinstance(number, bool) or not isinstance(number, int)
                or number != insert_before):
            return "fixed_step.step does not match insert_before"
    methods = fixed_step["methods"]
    if len(methods) < 2 or not _valid_locator_prefix(methods[:-1]):
        return "insert must contain a read-only locator prefix and one click"
    action = methods[-1]
    if not isinstance(action, dict) or action.get("method") != "click":
        return "insert action must be exactly one click"
    if set(action) - {"method", "arguments"} or action.get("arguments"):
        return "insert click does not accept arguments"
    return None


def _restricted_insert_text(text, document, service, pause, fixed_step,
                            insert_before):
    reason = pause.get("reason") or "step_failed"
    pause_number = pause.get("step_number")
    if reason != "step_failed":
        return None, None, "insert is allowed only for step_failed"
    if (isinstance(insert_before, bool) or not isinstance(insert_before, int)
            or insert_before != pause_number):
        return None, None, "insert_before must equal the failed top-level step"
    error = _valid_insert(fixed_step, insert_before)
    if error:
        return None, None, error
    target, error = _find_target(document, service, pause_number, reason)
    if error:
        return None, None, error
    service_data = document["services"][target["service_index"]]
    if not _canonical_numbers(service_data):
        return None, None, "insert requires canonical step numbering; renumber manually first"
    new_document = copy.deepcopy(document)
    new_service = new_document["services"][target["service_index"]]
    inserted = copy.deepcopy(fixed_step)
    inserted["step"] = insert_before
    inserted["graceful"] = True
    new_service["steps"].insert(target["step_index"], inserted)
    recipes._renumber_steps(new_service["steps"])
    if inserted.get("step") != insert_before:
        return None, None, "insert renumbering did not preserve insert_before"
    original_nodes = list(_step_nodes(service_data["steps"]))
    new_nodes = [node for node in _step_nodes(new_service["steps"])
                 if node is not inserted]
    if len(original_nodes) != len(new_nodes):
        return None, None, "insert renumbering changed the step tree unexpectedly"
    mapping = {old["step"]: new["step"]
               for old, new in zip(original_nodes, new_nodes)}
    lines = text.splitlines()
    raw = _raw_target(lines, document, target)
    groups = _raw_service_groups(lines, document)
    if raw is None or groups is None:
        return None, None, "insert target could not be located in the raw recipe"
    start, indent, _end = raw
    group = groups[target["service_index"]]
    if not group:
        return None, None, "insert target service has no raw step block"
    service_start = group[0][2]
    service_end = max(block[3] for block in group)
    body = _serialize_block(inserted, indent)
    new_lines = []
    for index, line in enumerate(lines):
        if index == start:
            new_lines.extend(body)
        if service_start <= index < service_end:
            match = _STEP_RE.match(line)
            if match:
                old_number = int(match.group(2))
                new_number = mapping.get(old_number)
                if new_number is not None and new_number != old_number:
                    line = f"{match.group(1)}- step: {new_number}"
        new_lines.append(line)
    return _finish_text(text, new_document, target, new_lines)


def insert_step_in_text(text, insert_before, fixed_step, *, service=None,
                        reason="step_failed"):
    ok, _error, document = recipes.validate_recipe(text, check_methods=False)
    if not ok:
        return None
    pause = {"reason": reason, "step_number": insert_before}
    new_text, _document, error = _restricted_insert_text(
        text, document, service, pause, fixed_step, insert_before)
    return None if error else new_text


# --- pause context ---------------------------------------------------

def load_pause_context(pause=None, from_run=None, db=None):
    """Load one pause context: ``(ok, error, context)``.

    ``pause`` is a JSON file or a directory (the newest
    ``*_pause.json`` wins); ``from_run`` reads ``Run.pause_context``
    by run id from the local DB."""
    if pause:
        path = Path(pause)
        if path.is_dir():
            files = sorted((p for p in path.glob("*_pause.json")
                            if p.is_file()),
                           key=lambda p: p.stat().st_mtime)
            if not files:
                return False, f"no *_pause.json file in {path}", None
            path = files[-1]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return False, f"cannot read pause context {path}: {e}", None
        return _check_pause(data)
    if from_run is not None:
        row = db.get_run(from_run)
        if row is None or not row["pause_context"]:
            return False, f"run {from_run} has no pause context", None
        try:
            data = json.loads(row["pause_context"])
        except json.JSONDecodeError as e:
            return False, f"run {from_run} pause context is not JSON: {e}", None
        return _check_pause(data)
    return False, "one of --pause or --from-run is required", None


def _check_pause(data):
    if (not isinstance(data, dict)
            or not isinstance(data.get("step"), dict)
            or data.get("step_number") is None):
        return False, "pause context is missing the failed step", None
    return True, None, data


# --- prompt ----------------------------------------------------------

_ELEMENT_LINES_CAP = 120
_PAGE_TEXT_CAP = 8000


def _format_locator_summary(loc):
    if isinstance(loc, dict) and isinstance(loc.get("methods"), list):
        parts = []
        for entry in loc["methods"]:
            if not isinstance(entry, dict):
                continue
            m = entry.get("method") or ""
            raw_args = entry.get("arguments") or []
            if not raw_args:
                parts.append(m)
            else:
                arg_parts = []
                for item in raw_args:
                    if isinstance(item, dict):
                        arg_parts.extend(f"{k}={v!r}" for k, v in item.items())
                    else:
                        arg_parts.append(repr(item))
                parts.append(f"{m}({', '.join(arg_parts)})")
        return " |> ".join(parts)
    args = ", ".join(f"{k}={v!r}"
                     for k, v in (loc.get("arguments") or {}).items())
    return f"{loc.get('locatorType')}({args})"


def build_prompt(service, pause, recipe_text):
    """The (system, user) prompt pair; call_llm attaches any optional image."""
    step = pause.get("step") or {}
    reason = pause.get("reason") or "step_failed"
    ok, _error, document = recipes.validate_recipe(
        recipe_text, check_methods=False)
    target_number = None
    if ok:
        target, _target_error = _find_target(
            document, service, pause.get("step_number"), reason)
        if target is not None:
            target_number = target["number"]
    visible = [e for e in pause.get("elements") or []
               if isinstance(e, dict)
               and isinstance(e.get("rect"), dict)
               and e["rect"].get("w", 0) > 0]
    element_lines = []
    for e in visible[:_ELEMENT_LINES_CAP]:
        rect = e["rect"]
        loc = e.get("locator") or {}
        element_lines.append(
            f"{e.get('n')}: {e.get('role')} | {e.get('name')} "
            f"| {int(rect.get('x', 0))},{int(rect.get('y', 0))},"
            f"{int(rect.get('w', 0))},{int(rect.get('h', 0))} "
            f"| {_format_locator_summary(loc)}")
    page_text = (pause.get("page_text") or "")[:_PAGE_TEXT_CAP]
    error = json.dumps(pause.get("error"), ensure_ascii=False)
    system = (
        "You are the repair doctor of BillCollector, a Playwright-based "
        "bill collection daemon. Recipes are YAML documents whose steps "
        "chain Playwright method calls (locators then one action) that "
        "drive a headless browser per service. A run failed at one step "
        "and paused; you get the failing step, the failure category, and "
        "a snapshot of the page at failure time. Propose the minimal "
        "corrected step.\n"
        "Method vocabulary (Playwright sync API as used by the runner): "
        "locators get_by_id, get_by_role, get_by_label, get_by_text, get_by_title, "
        "get_by_placeholder, get_by_test_id, locator; chain-continuing "
        "filter, first, nth, last, content_frame; actions click, fill, press; "
        "page-level goto, close; expect_download wraps the download "
        "steps. A step is {step, description, methods} plus an optional "
        "\"graceful\": true flag: a graceful step gets one attempt and "
        "its failure does not abort the run - use it for conditional UI "
        "such as a cookie-consent banner that only appears until its "
        "choice is stored. Each method is "
        "{method, arguments} where arguments is a list of single-key "
        "dicts, e.g. {role: button}, {name: Login}, {value: "
        "\"{{PASSWORD}}\"}, {key: Tab}, {selector: \"#login\"}. "
        "Placeholders {{USERNAME}} {{PASSWORD}} {{OTP}} must be kept "
        "verbatim; date variables {{TODAY}}, {{DATE_TO}}, {{DATE_FROM}} "
        "and {{TODAY-Nd}}/{{TODAY+Nd}} (optionally with a |%d/%m/%Y style "
        "format suffix) also appear verbatim inside argument strings - "
        "preserve them, never replace them with literal dates. press takes "
        "key (not value); fill takes value; goto "
        "takes url. click, fill and press also accept {force: true} in "
        "arguments - the runner forwards it to the Playwright call and "
        "it skips the actionability checks; the event is still "
        "dispatched at the element's point and routed by normal hit "
        "testing, so force does not click through an interactive "
        "overlay. When a covering banner or dialog is visible in the "
        "snapshot, prefer a graceful step that dismisses it first; use "
        "force: true only when the target is present, visible, and no "
        "covering overlay is identifiable.\n"
        "Reply with exactly one JSON object and nothing else:\n"
        "{\"explanation\": \"at most two sentences\", "
        "\"fix_type\": \"step\" | \"insert\" | \"none\", "
        "\"step_number\": <pause step int or null>, "
        "\"insert_before\": <failed top-level step int or null>, "
        "\"fixed_step\": <restricted step object or null>}\n"
        "fix_type step replaces only the leading locator prefix of the "
        "repair target. step_number must equal PAUSE STEP NUMBER and "
        "fixed_step.step must equal REPAIR TARGET STEP NUMBER. Every "
        "trailing method and every non-method field must remain deep-equal "
        "to the original. For download_failed, replace only a nested "
        "child's locator prefix inside the existing expect_download "
        "wrapper; never change the wrapper or its trailing actions.\n"
        "fix_type insert is allowed only for step_failed. insert_before "
        "must equal PAUSE STEP NUMBER. fixed_step may contain only step, "
        "description, graceful and methods; graceful must be true; methods "
        "must be a read-only locator prefix followed by exactly one click "
        "without arguments. Never append, choose another position, add "
        "nested steps, or insert for download_failed.\n"
        "fix_type none means no restricted fix exists; fixed_step is null "
        "and the explanation says what a human must do. Full-recipe or "
        "fixed_recipe output, new actions, changed trailing actions, and "
        "arbitrary positions are forbidden. Prefer a locator present in "
        "the snapshot and preserve all placeholders verbatim.")
    user = (
        f"SERVICE: {service}\n"
        f"PAUSE REASON: {reason}\n"
        f"PAUSE STEP NUMBER: {pause.get('step_number')}\n"
        f"REPAIR TARGET STEP NUMBER: {target_number}\n"
        f"ERROR: {error}\n"
        f"PAGE URL: {pause.get('url')}\n"
        f"PAGE TITLE: {pause.get('page_title')}\n\n"
        f"FAILING STEP (JSON):\n"
        f"{json.dumps(step, ensure_ascii=False, indent=1)}\n\n"
        f"CURRENT RECIPE (YAML):\n---\n{recipe_text}---\n\n"
        f"PAGE ELEMENTS AT FAILURE (visible, "
        f"{len(visible)} total, first {_ELEMENT_LINES_CAP} shown):\n"
        + ("\n".join(element_lines) if element_lines else "(none)")
        + f"\n\nPAGE TEXT (truncated to {_PAGE_TEXT_CAP} chars):\n"
        + page_text
    )
    return system, user


# --- LLM -------------------------------------------------------------

def _vision_targets(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.fragment):
            raise ValueError
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if port == 0:
            raise ValueError
        host = parts.hostname.encode("idna").decode("ascii")
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = sorted(
            {ipaddress.ip_address(info[4][0]) for info in infos},
            key=lambda address: (address.version, int(address)),
        )
        if not addresses or any(
                not any(address in network for network in LOCAL_NETWORKS)
                for address in addresses):
            raise ValueError
        default_port = 443 if parts.scheme == "https" else 80
        header_host = f"[{host}]" if ":" in host else host
        host_header = (header_host if port == default_port
                       else f"{header_host}:{port}")
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        return [{
            "address": str(address),
            "port": port,
            "scheme": parts.scheme,
            "host_header": host_header,
            "server_hostname": host,
            "path": path,
        } for address in addresses]
    except (OSError, TypeError, ValueError):
        raise ValueError(
            "vision endpoint must be a valid local/LAN HTTP(S) URL "
            "without userinfo") from None


def validate_vision_endpoint(url):
    _vision_targets(url)


def vision_image_url(pause_ctx):
    shot = pause_ctx.get("screenshot")
    if not isinstance(shot, dict):
        return None
    data = shot.get("data")
    if data is None:
        return None
    if not isinstance(data, str) or not data:
        raise ValueError("pause screenshot data must be base64 text")
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        raise ValueError("pause screenshot is not valid base64") from None
    if not raw:
        raise ValueError("pause screenshot is empty")
    mime = shot.get("mime") or shot.get("content_type") or "image/png"
    if not isinstance(mime, str) or not re.fullmatch(
            r"image/[A-Za-z0-9.+-]+", mime):
        raise ValueError("pause screenshot has an invalid media type")
    return f"data:{mime};base64,{data}"


def _validate_image_url(image_url):
    if not isinstance(image_url, str) or not image_url.startswith("data:image/"):
        raise ValueError("vision image must be a data:image URL")
    try:
        header, data = image_url.split(",", 1)
        if not header.endswith(";base64"):
            raise ValueError
        raw = base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        raise ValueError("vision image must be base64 data") from None
    if not raw:
        raise ValueError("vision image is empty")


def _http_response(response, url):
    result = requests.Response()
    result.status_code = response.status
    result.reason = response.reason
    result.headers = dict(response.getheaders())
    result._content = response.read()
    result.url = url
    result.encoding = "utf-8"
    result.request = requests.PreparedRequest()
    result.request.method = "POST"
    result.request.url = url
    return result


def _post_vision_json(url, payload, headers, timeout):
    targets = _vision_targets(url)
    last_error = None
    for target in targets:
        connection = None
        raw_socket = None
        try:
            if target["scheme"] == "https":
                context = ssl.create_default_context()
                connection = http.client.HTTPSConnection(
                    target["address"], target["port"],
                    timeout=timeout, context=context)
                raw_socket = socket.create_connection(
                    (target["address"], target["port"]), timeout=timeout)
                connection.sock = context.wrap_socket(
                    raw_socket,
                    server_hostname=target["server_hostname"],
                )
            else:
                connection = http.client.HTTPConnection(
                    target["address"], target["port"], timeout=timeout)
            request_headers = {
                **headers,
                "Host": target["host_header"],
                "Accept": "application/json",
                "Connection": "close",
            }
            connection.request(
                "POST", target["path"],
                body=json.dumps(payload).encode("utf-8"),
                headers=request_headers,
            )
            response = _http_response(connection.getresponse(), url)
            if 300 <= response.status_code < 400:
                raise ValueError("vision redirects are refused")
            return response
        except (OSError, ssl.SSLError, http.client.HTTPException) as error:
            last_error = error
        finally:
            if connection is not None:
                connection.close()
            if raw_socket is not None:
                raw_socket.close()
    raise requests.exceptions.ConnectionError(
        f"vision endpoint connection failed: {last_error}")


def call_llm(base_url, model, system, user, api_key=None, timeout=120,
             image_url=None):
    """One OpenAI-compatible chat completion; returns the message text.

    ``base_url`` may be given with or without the /chat/completions
    suffix (Ollama /v1, vLLM, LM Studio, ...). ``image_url`` selects
    multimodal input and pinned local/LAN transport with no proxies or
    redirects; HTTPS keeps SNI and certificate verification."""
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    user_content = user
    if image_url is not None:
        _validate_image_url(image_url)
        user_content = [
            {"type": "text", "text": user},
            {"type": "image_url", "image_url": {"url": image_url}},
        ]
    payload = {"model": model, "temperature": 0,
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": user_content}]}
    if image_url is not None:
        response = _post_vision_json(url, payload, headers, timeout)
    else:
        response = requests.post(url, json=payload, headers=headers,
                                 timeout=timeout)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


def resolve_llm_api_key(db, key_source=None):
    if key_source is None:
        key_source = config.llm_settings(db)["key_source"]
    if key_source == "environment":
        return os.environ.get("BC_LLM_API_KEY") or None
    if key_source != "vault":
        raise LLMKeyError("llm_key_source must be environment or vault")
    api_url, api_host = config.vault_settings(db)
    if not api_url:
        raise LLMKeyError("vault API URL is not set")
    os.environ["BW_API_URL"] = api_url
    os.environ["BW_API_HOST"] = api_host
    try:
        return vault.fetch_llm_api_key(api_url)
    except vault.VaultAPIError as error:
        raise LLMKeyError(str(error)) from None


def parse_llm_response(text):
    """The JSON object of a model reply (fence- and prose-tolerant).

    Raises ValueError when no complete object is present."""
    t = str(text).strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    start = t.find("{")
    if start < 0:
        raise ValueError("no JSON object in LLM reply")
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(t)):
        c = t[i]
        if in_string:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(t[start:i + 1])
    raise ValueError("unbalanced JSON object in LLM reply")


# --- orchestrator ----------------------------------------------------

def _result(ok, *, fix_type=None, explanation="", confidence=None,
            new_text=None, diff="", error=None, error_kind=None,
            raw_reply=None, fixed_step=None):
    return {
        "ok": ok,
        "fix_type": fix_type,
        "explanation": explanation,
        "confidence": confidence,
        "new_text": new_text,
        "diff": diff,
        "error": error,
        "error_kind": error_kind,
        "raw_reply": raw_reply,
        "fixed_step": fixed_step,
    }


def _error_result(error, kind, *, explanation="", confidence=None,
                  raw_reply=None):
    return _result(False, explanation=explanation, confidence=confidence,
                   error=error, error_kind=kind, raw_reply=raw_reply)


def propose_fix(service, recipe_text, pause_ctx, llm_url=None,
                llm_model=None, llm_api_key=None, timeout=120,
                llm_response=None, recipe_name=None, image_url=None):
    ok, error, document = recipes.validate_recipe(
        recipe_text, check_methods=False)
    if not ok:
        return _error_result(error, "recipe")
    if not isinstance(pause_ctx, dict):
        return _error_result("pause context must be an object", "pause")
    system, user = build_prompt(service, pause_ctx, recipe_text)
    if llm_response is None:
        if not llm_url or not llm_model:
            return _error_result(
                "no LLM endpoint - set --llm-url/--llm-model or "
                "BC_LLM_URL/BC_LLM_MODEL (or use --prompt-file to inspect "
                "the prompt, --llm-response for a canned reply)", "usage")
        try:
            reply = call_llm(llm_url, llm_model, system, user,
                             api_key=llm_api_key, timeout=timeout,
                             image_url=image_url)
        except (requests.RequestException, KeyError, ValueError) as error:
            return _error_result(f"LLM call failed: {error}", "llm")
    else:
        reply = str(llm_response)
    try:
        fix = parse_llm_response(reply)
    except (ValueError, json.JSONDecodeError) as error:
        return _error_result(f"cannot parse LLM reply: {error}", "parse",
                             raw_reply=reply)
    if not isinstance(fix, dict):
        return _error_result("LLM reply must be a JSON object", "parse",
                             raw_reply=reply)
    fix_type = fix.get("fix_type")
    explanation = str(fix.get("explanation") or "").strip()
    confidence = fix.get("confidence")
    if fix_type == "recipe" or "fixed_recipe" in fix:
        return _error_result(
            "proposed recipe fails validation: full-recipe output is rejected",
            "validation", explanation=explanation, confidence=confidence)
    allowed = {"explanation", "fix_type", "confidence", "step_number",
               "insert_before", "fixed_step"}
    unknown = set(fix) - allowed
    if unknown:
        return _error_result(
            f"unknown proposal fields: {sorted(unknown)!r}", "proposal",
            explanation=explanation, confidence=confidence)
    if fix_type == "none":
        if any(fix.get(key) is not None
               for key in ("step_number", "insert_before", "fixed_step")):
            return _error_result(
                "fix_type none cannot carry a step or position", "proposal",
                explanation=explanation, confidence=confidence)
        return _result(True, fix_type="none", explanation=explanation,
                       confidence=confidence)
    if fix_type not in {"step", "insert"}:
        return _error_result(
            f"unknown fix_type {fix_type!r} (expected step/insert/none)",
            "proposal", explanation=explanation, confidence=confidence)
    if fix_type == "step" and fix.get("insert_before") is not None:
        return _error_result(
            "step proposals cannot carry insert_before", "proposal",
            explanation=explanation, confidence=confidence)
    if fix_type == "insert" and fix.get("step_number") is not None:
        return _error_result(
            "insert proposals cannot carry step_number", "proposal",
            explanation=explanation, confidence=confidence)
    fixed_step = fix.get("fixed_step")
    if fix_type == "step":
        step_number = fix.get("step_number", pause_ctx.get("step_number"))
        if step_number != pause_ctx.get("step_number"):
            return _error_result(
                "step_number must equal the pause step number", "proposal",
                explanation=explanation, confidence=confidence)
        new_text, _new_document, error = _restricted_step_text(
            recipe_text, document, service, pause_ctx, fixed_step)
    else:
        new_text, _new_document, error = _restricted_insert_text(
            recipe_text, document, service, pause_ctx, fixed_step,
            fix.get("insert_before"))
    if error:
        kind = ("validation" if error.startswith(
            "proposed recipe fails validation:") else "proposal")
        return _error_result(error, kind, explanation=explanation,
                             confidence=confidence)
    if new_text == recipe_text:
        return _error_result("proposal does not change the recipe", "proposal",
                             explanation=explanation, confidence=confidence)
    name = recipe_name or f"{service}.yaml"
    diff = "\n".join(difflib.unified_diff(
        recipe_text.splitlines(), new_text.splitlines(),
        fromfile=f"a/{name}", tofile=f"b/{name}", lineterm=""))
    return _result(True, fix_type=fix_type, explanation=explanation,
                   confidence=confidence, new_text=new_text, diff=diff,
                   fixed_step=copy.deepcopy(fixed_step))


def run_doctor(service, pause=None, from_run=None, db=None,
               llm_url=None, llm_model=None, llm_api_key=None,
               prompt_file=None, llm_response=None, out=None,
               apply=False, timeout=120):
    """The doctor CLI body; returns the process exit code.

    0 fix produced (applied with --apply); 1 the LLM says no in-place
    fix exists; 2 usage / LLM / parse / validation error; 3 recipe or
    pause-context load error."""
    path = config.recipe_path_for(service)
    ok, error, recipe_text, _recipe_data = recipes.load_recipe(
        path, check_methods=False)
    if not ok:
        print(f"doctor: {error}")
        return 3
    ok, error, pause_ctx = load_pause_context(pause, from_run, db)
    if not ok:
        print(f"doctor: {error}")
        return 3
    if prompt_file:
        system, user = build_prompt(service, pause_ctx, recipe_text)
        Path(prompt_file).write_text(
            f"# SYSTEM PROMPT\n{system}\n\n# USER PROMPT\n{user}\n",
            encoding="utf-8")
        print(f"doctor: prompt written to {prompt_file}")
        return 0
    reply = None
    if llm_response:
        reply = Path(llm_response).read_text(encoding="utf-8")
    elif not llm_url or not llm_model:
        print("doctor: no LLM endpoint - set --llm-url/--llm-model "
              "or BC_LLM_URL/BC_LLM_MODEL (or use --prompt-file to "
              "inspect the prompt, --llm-response for a canned "
              "reply)")
        return 2
    result = propose_fix(
        service, recipe_text, pause_ctx, llm_url=llm_url,
        llm_model=llm_model, llm_api_key=llm_api_key, timeout=timeout,
        llm_response=reply, recipe_name=path.name)
    if result["explanation"]:
        print(f"doctor: {result['explanation']}")
    if result["confidence"]:
        print(f"doctor: confidence: {result['confidence']}")
    if not result["ok"]:
        if result["error_kind"] == "parse":
            print(f"doctor: {result['error']}\n--- reply ---\n"
                  f"{result['raw_reply']}")
        else:
            print(f"doctor: {result['error']}")
        return 3 if result["error_kind"] in {"recipe", "pause"} else 2
    if result["fix_type"] == "none":
        print("doctor: no in-place fix - the portal flow changed beyond a "
              "step edit (re-author with the codegen helper, or rescue "
              "the run via Copilot/noVNC and fix the recipe by hand)")
        return 1
    new_text = result["new_text"]
    for line in result["diff"].splitlines():
        print(line)
    if apply:
        ok, error = recipes.save_recipe(path, new_text)
        if not ok:
            print(f"doctor: save failed: {error}")
            return 2
        print(f"doctor: saved {path}")
    elif out:
        Path(out).write_text(new_text, encoding="utf-8")
        print(f"doctor: proposed recipe written to {out} "
              f"(recipe file untouched)")
    else:
        print("doctor: dry run - recipe file untouched (use --apply to "
              f"write {path})")
    return 0
