# -*- coding: utf-8 -*-
"""Recipe file handling for the UI (M2 chunk D5.1).

The per-service recipe files stay as git-versioned YAML on disk
(locked decision 7); this module is the UI's clean API over them -
locked decision 5 (no legacy ``BillCollectorCheckRecipe`` import, no
``exit()`` path): load, validate (``yaml.safe_load`` + jsonschema
against ``config.RECIPE_SCHEMA``, structured error text, never
raises), flatten the step tree for the editor's sidebar, the recipe
repair flow's candidate replacement (M3 S2.2: replace the failed
step's locator prefix with a pause-context scan candidate), and save
atomically (a temp file in the same directory + ``os.replace``;
unvalidated text is refused at the write site).
"""

import copy
import hashlib
import os
import re
import tempfile
from pathlib import Path

import jsonschema
import yaml

from . import config
from .login import recipe_uses_login, validate_login_recipe
from .methods import validate_method_recipe
from .notice import validate_notice_recipe
from .recipe_safety import (
    validate_control_words,
    validate_goto_recipe,
    validate_safety_method_surface,
)
from .variables import validate_variable_recipe

#: Integer recipe contract version; bump only when a recipe uses runner
#: capabilities that older BillCollector instances cannot execute.
RECIPE_SCHEMA_VERSION = 2


def recipe_file_sha256(path) -> str | None:
    """SHA-256 (hex) of the recipe file's raw bytes, or ``None`` when the
    file is missing or unreadable. The content-strict commissioning key
    (D3): the runner stamps this onto ``Run.recipe_sha256`` when a run
    executes the recipe, and the lifecycle states compare the local
    file's digest against the newest conclusive run's stamp and the
    catalog entry's ``sha256`` pin (superseding the old ``st_mtime``
    heuristic)."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _error_location(data, path):
    """Show structural coordinates and recipe identifiers, never argument data."""
    parts = list(path)
    labels = []
    node = data
    for part in [*parts, None]:
        if isinstance(node, dict):
            for key, label, expected in (('serviceName', 'service', str),
                                         ('step', 'step', int), ('method', 'method', str)):
                if key in node:
                    value = node[key] if type(node[key]) is expected else '<invalid>'
                    labels.append(f'{label} {value}')
        if part is None:
            break
        try:
            node = node[part]
        except (TypeError, KeyError, IndexError):
            break
    return ', '.join(labels + ['/'.join(map(str, parts)) or '<root>'])


# The gate error prefix of the goto-first contract check (the recipe
# editor's repair offer matches on it).
GOTO_CONTRACT_ERROR = "invalid goto contract: "
GOTO_POLICY_ERROR = "invalid goto policy: "

# The gate error prefix of the R1 safety contract (closed method
# surface, control words, press keys).
SAFETY_CONTRACT_ERROR = "invalid safety contract: "


def is_goto_contract_error(error) -> bool:
    """Whether a gate error text is the goto-first contract violation
    (the recipe editor's **Prepend goto** repair predicate)."""
    return isinstance(error, str) and error.startswith(GOTO_CONTRACT_ERROR)


def _first_step_is_goto(service) -> bool:
    """Whether a service block's first step begins with a ``goto``
    method (a block without steps, or a first step whose first method
    is anything else, is not goto-first)."""
    steps = service.get("steps") if isinstance(service, dict) else None
    first = steps[0] if isinstance(steps, list) and steps else None
    methods = first.get("methods") if isinstance(first, dict) else None
    return (isinstance(methods, list) and methods
            and isinstance(methods[0], dict)
            and methods[0].get("method") == "goto")


def validate_goto_first_recipe(recipe):
    """Every service block must begin with a ``goto`` step.

    The auto runner opens a blank page (``runner.py``:
    ``ctx.context.new_page()``); the recipe is the only navigation
    source, so the first step of every service block must navigate - a
    ``goto`` elsewhere in the block cannot rescue the earlier steps.
    The contract is independent of method-chain validity, so it holds
    on the ``check_methods=False`` doctor path as well."""
    if not isinstance(recipe, dict):
        return
    for service in recipe.get("services") or []:
        if not isinstance(service, dict):
            continue
        if not _first_step_is_goto(service):
            raise ValueError(
                f"service {service.get('serviceName')}: first step is not "
                "a goto - the run opens a blank page; add a goto to the "
                "service page (the vault item's login URI or the task's "
                "start URL)")


def validate_recipe(text: str, schema_path=None, *, check_methods=True) -> tuple:
    """Parse the YAML ``text`` and validate it against the schema.

    Returns ``(ok, error, data)``; a broken YAML document or a schema
    violation is a result with structured error text, never an
    exception. ``check_methods=False`` permits the offline doctor to read an
    invalid method chain for repair; saves and runs always use the full gate."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        location = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        return False, f"invalid YAML{location}", None
    try:
        with open(schema_path or config.RECIPE_SCHEMA, encoding="utf-8") as f:
            schema = yaml.safe_load(f)
        validator = jsonschema.Draft7Validator(schema)
        errors = sorted(validator.iter_errors(data),
                        key=lambda e: list(e.absolute_path))
    except (OSError, yaml.YAMLError, jsonschema.SchemaError) as e:
        return False, f"cannot load schema: {e}", None
    if errors:
        return False, "; ".join(
            f"{_error_location(data, e.absolute_path)}: "
            f"must satisfy {e.validator}"
            + (f" {e.validator_value}" if e.validator in {"type", "required", "enum", "const"} else "")
            for e in errors), None
    try:
        validate_goto_first_recipe(data)
    except ValueError as e:
        return False, f"{GOTO_CONTRACT_ERROR}{e}", None
    try:
        validate_login_recipe(data)
    except ValueError as e:
        return False, f"invalid login contract: {e}", None
    try:
        validate_variable_recipe(data)
    except ValueError as e:
        return False, f"invalid variable contract: {e}", None
    try:
        validate_goto_recipe(data)
    except ValueError as e:
        return False, f"{GOTO_POLICY_ERROR}{e}", None
    try:
        if check_methods:
            validate_method_recipe(data)
    except ValueError as e:
        return False, f"invalid method contract: {e}", None
    try:
        # The R1 safety contract (closed method surface + control words):
        # independent of the method-chain validity, so it also holds on
        # the check_methods=False doctor path.
        validate_safety_method_surface(data)
        validate_control_words(data)
    except ValueError as e:
        return False, f"{SAFETY_CONTRACT_ERROR}{e}", None
    try:
        validate_notice_recipe(data)
    except ValueError as e:
        return False, f"invalid notice identity contract: {e}", None
    return True, None, data


def load_recipe(path, *, check_methods=True) -> tuple:
    """Load a recipe file: ``(ok, error, text, data)``.

    ``text`` is the raw file content (None when the file cannot be
    read); ``data`` the parsed + validated document (None when the file
    is missing or does not validate)."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return False, f"cannot read recipe: {e}", None, None
    ok, error, data = validate_recipe(text, check_methods=check_methods)
    if not ok:
        return False, error, text, None
    return True, None, text, data


def recipe_login_kind(path) -> str:
    """``"protected"`` when the recipe file at ``path`` uses the phased
    ``login`` method, else ``"legacy"``.

    Used by the dashboard's Login column to report the recipe's
    login-method kind on rows that are not in a budget state
    (blocked/pending). A missing, unreadable or unparsable file is
    ``"legacy"`` (the run itself would fail at the ``validate_recipe``
    gate before vault or browser access, so the display degrades to the
    non-protected label rather than an error). Only the document is read
    (no schema or method validation), so a broken recipe still reports a
    label instead of blanking the column."""
    path = Path(path)
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return "legacy"
    return "protected" if recipe_uses_login(data) else "legacy"


def list_recipe_files() -> list[tuple[str, Path, bool]]:
    """The recipe files on disk, one entry per service key.

    Globs ``RECIPE_PREFIX + '*.yaml'`` in ``config.RECIPE_DIR`` (and in
    ``config.RECIPE_EXTRA_DIR`` when set - an overlay file shadows the
    built-in file of the same key, mirroring ``recipe_path_for``).
    Returns ``(service_key, path, overlay)`` tuples sorted by service
    key: ``service_key`` is the filename minus the prefix and the
    ``.yaml`` suffix, ``overlay`` marks files that come from the extra
    dir."""
    entries: dict[str, tuple[Path, bool]] = {}
    suffix = ".yaml"
    for path in sorted(config.RECIPE_DIR.glob(config.RECIPE_PREFIX + "*.yaml")):
        key = path.name[len(config.RECIPE_PREFIX):-len(suffix)]
        entries[key] = (path, False)
    extra = config.RECIPE_EXTRA_DIR
    if extra is not None:
        for path in sorted(extra.glob(config.RECIPE_PREFIX + "*.yaml")):
            key = path.name[len(config.RECIPE_PREFIX):-len(suffix)]
            entries[key] = (path, True)
    return [(key, entries[key][0], entries[key][1]) for key in sorted(entries)]


def _method_text(method) -> str:
    """One method entry as ``name(k=v, ...)`` for the step-tree sidebar."""
    if not isinstance(method, dict):
        return "?"
    name = method.get("method", "?")
    args = []
    for arg in method.get("arguments") or []:
        if isinstance(arg, dict):
            args.extend(f"{k}={v}" for k, v in arg.items())
    if args:
        return f"{name}({', '.join(args)})"
    return name


def _step_entry(step, depth: int = 0) -> dict:
    """One node of the step tree: number, description, graceful flag,
    the methods (with arguments), and the nested steps (the
    ``expect_download`` body) as ``children``."""
    step = step if isinstance(step, dict) else {}
    return {
        "number": step.get("step"),
        "description": step.get("description") or "",
        "graceful": bool(step.get("graceful")),
        "methods": [_method_text(m) for m in step.get("methods") or []],
        "depth": depth,
        "children": [_step_entry(s, depth + 1) for s in step.get("steps") or []]
                    + ([_step_entry(step["submit"], depth + 1)] if "submit" in step else [])
                    + [_step_entry(phase, depth + 1) for phase in step.get("phases", [])],
    }


def parse_steps(data) -> list:
    """Flatten the recipe's step tree for the editor sidebar (D5.3).

    One entry per step of every service (top-level steps first, nested
    ``expect_download`` steps carried as ``children`` with
    ``depth`` +1); a non-recipe document yields an empty list."""
    if not isinstance(data, dict):
        return []
    steps = []
    for service in data.get("services") or []:
        if not isinstance(service, dict):
            continue
        for step in service.get("steps") or []:
            steps.append(_step_entry(step))
    return steps


# Methods that end a step's locator chain: the element actions
# (click/fill/press), the page-level methods (goto/close), and the
# special step methods (expect_download, wait_user). Everything before
# the first of these is the step's locator prefix - the locator
# methods plus the chain-continuing methods (first, content_frame, ...)
# that still produce the locator (or frame) the actions act on. The
# runner's pause-context heuristic (transform_step_to_json) also calls
# first/content_frame "actions"; for the repair flow they belong to the
# chain, because the candidate is the full locator of the real element
# and replaces the whole chain (decision 7).
_CHAIN_END_METHODS = frozenset({
    "click", "fill", "press", "select_option", "goto", "close",
    "expect_download", "wait_user", "login", "click_until_absent", "download_all",
    "download_filtered_rows", "download_dialog_rows", "download_documents",
})


def _candidate_method_entry(candidate):
    """The recipe method entry of one scan candidate.

    ``{"locatorType": "get_by_role", "arguments": {...}}`` becomes
    ``{"method": "get_by_role", "arguments": [{...}, ...]}`` - one
    single-key dict per argument, in the candidate's key order (the
    recipe's list-of-single-key-dicts method shape). None when the
    candidate is malformed (not a dict, no usable locatorType, or
    arguments that are not a dict)."""
    if not isinstance(candidate, dict):
        return None
    locator_type = candidate.get("locatorType")
    if not isinstance(locator_type, str) or not locator_type:
        return None
    arguments = candidate.get("arguments") or {}
    if not isinstance(arguments, dict):
        return None
    entry = {"method": locator_type}
    if arguments:
        entry["arguments"] = [{key: value} for key, value in arguments.items()]
    return entry


def _locator_prefix_len(step) -> int:
    """The number of leading locator-prefix methods of a step.

    The prefix runs up to (not including) the first chain-ending
    method; 0 means the step has no locator prefix (no methods, or the
    first method ends the chain - goto/close/expect_download/
    wait_user)."""
    count = 0
    for method_entry in step.get("methods") or []:
        name = method_entry.get("method") if isinstance(method_entry, dict) else None
        if name in _CHAIN_END_METHODS:
            break
        count += 1
    return count


def _find_repair_step(recipe_data, step_number, *, include_nested: bool = False):
    """The step ``step_number`` can be candidate-repaired:
    ``(service_index, step_index, nested_index, step)`` when
    ``include_nested=True``, or ``(service_index, step_index, step)``
    when ``include_nested=False`` (default, top-level steps only); None
    otherwise."""
    if not isinstance(recipe_data, dict):
        return None
    if isinstance(step_number, bool) or not isinstance(step_number, int):
        return None
    for service_index, service in enumerate(recipe_data.get("services") or []):
        if not isinstance(service, dict):
            continue
        for step_index, step in enumerate(service.get("steps") or []):
            if not isinstance(step, dict):
                continue
            if step.get("step") == step_number:
                if _locator_prefix_len(step) > 0:
                    if include_nested:
                        return service_index, step_index, None, step
                    return service_index, step_index, step
                return None
            if include_nested:
                for nested_index, child in enumerate(step.get("steps") or []):
                    if isinstance(child, dict) and child.get("step") == step_number:
                        if _locator_prefix_len(child) > 0:
                            return service_index, step_index, nested_index, child
                        return None
    return None


def resolve_repair_step_number(recipe_data, step_number, reason=None):
    """Resolve the repairable step number for a pause.

    For ``step_failed``, returns ``step_number`` if it is a top-level
    repairable step. For ``download_failed``, if ``step_number`` is an
    ``expect_download`` wrapper, returns the first nested child step
    number that carries a locator prefix."""
    if not isinstance(recipe_data, dict):
        return None
    if isinstance(step_number, bool) or not isinstance(step_number, int):
        return None
    if reason == "download_failed":
        for service in recipe_data.get("services") or []:
            if not isinstance(service, dict):
                continue
            for step in service.get("steps") or []:
                if not isinstance(step, dict) or step.get("step") != step_number:
                    continue
                methods = [
                    m.get("method") for m in (step.get("methods") or [])
                    if isinstance(m, dict)
                ]
                if "expect_download" in methods:
                    for child in step.get("steps") or []:
                        if (isinstance(child, dict)
                                and isinstance(child.get("step"), int)
                                and not isinstance(child.get("step"), bool)
                                and _locator_prefix_len(child) > 0):
                            return child["step"]
                return None
        return None
    if _find_repair_step(recipe_data, step_number) is not None:
        return step_number
    return None


def repair_target(recipe_data, step_number):
    """The step a candidate replacement applies to (M3 S2.3) - the
    picker's not-applicable check (decision 7): the top-level step
    ``step_number`` when it carries a locator prefix, else None (a
    non-recipe document, a non-int/missing step number, a step absent
    from the top-level steps - nested ``expect_download`` steps are
    never repaired - or a step with no locator prefix: the goto/close/
    expect_download/wait_user steps). Read-only: the document is never
    mutated."""
    found = _find_repair_step(recipe_data, step_number)
    return found[2] if found is not None else None


def apply_candidate_to_step(recipe_data, step_number, candidate, *,
                            include_nested: bool = False):
    """Replace a step's locator prefix with a scan candidate (M3 S2.2).

    The pure core of the recipe repair flow (decision 7): the step's
    locator prefix - the leading run of methods up to the first
    chain-ending method - is replaced by the candidate's locator as a
    single method entry, and the trailing action methods (click/fill/
    press with their arguments, e.g. ``{{PASSWORD}}``) are kept
    unchanged. The candidate's ``arguments`` dict becomes the recipe's
    list of single-key dicts with its key order preserved. Chain-
    continuing methods (``first``, ``content_frame``, ...) are part of
    the prefix: the candidate is the full locator of the real element,
    so a scoped chain (``get_by_role(main)`` -> ``get_by_role(textbox)``)
    is replaced whole; the operator can still fine-tune the rewritten
    YAML (the advanced path).

    ``recipe_data`` is the parsed recipe document (the ``services``
    list); ``step_number`` the step number; ``candidate`` the scan
    entry's ``locator`` dict (``locatorType`` + ``arguments``).

    Returns a new document (the input is never mutated) or ``None``
    when not applicable (the picker's YAML-path hint): a malformed
    candidate, or the step is not a repair target (see
    :func:`repair_target`)."""
    entry = _candidate_method_entry(candidate)
    if entry is None:
        return None
    found = _find_repair_step(recipe_data, step_number,
                              include_nested=include_nested)
    if found is None:
        return None
    document = copy.deepcopy(recipe_data)
    if include_nested:
        service_index, step_index, nested_index, step = found
        methods = step.get("methods") or []
        if nested_index is None:
            new_step = document["services"][service_index]["steps"][step_index]
        else:
            new_step = document["services"][service_index]["steps"][step_index]["steps"][nested_index]
    else:
        service_index, step_index, step = found
        methods = step.get("methods") or []
        new_step = document["services"][service_index]["steps"][step_index]
    prefix = [entry]
    if isinstance(candidate, dict) and candidate.get("first"):
        prefix.append({"method": "first"})
    new_step["methods"] = prefix + methods[_locator_prefix_len(step):]
    return document


def _renumber_steps(steps) -> None:
    """Renumber a service block's steps in place (the trainer's
    numbering convention): one counter per block, a step numbered
    before its nested ``expect_download`` steps, its ``submit``, and its
    ``phases`` (each phase's steps, then its submit)."""
    counter = {"n": 0}

    def next_number():
        counter["n"] += 1
        return counter["n"]

    def visit(step):
        step["step"] = next_number()
        for child in step.get("steps") or []:
            visit(child)
        if "submit" in step:
            visit(step["submit"])
        for phase in step.get("phases") or []:
            for child in phase.get("steps") or []:
                visit(child)
            if "submit" in phase:
                visit(phase["submit"])

    for step in steps:
        visit(step)


def prepend_goto_step(recipe_data, url) -> dict:
    """Insert a ``goto`` step at the top of every service block that
    does not already begin with one, renumbering all steps (outer and
    nested, the trainer's convention).

    The pure core of the recipe editor's goto repair (sparring-window
    Step 8): the goto-less document (the trainer's no-navigation
    fallback, or an older saved recipe) is made runnable by giving each
    affected block a first navigation to the service page (the vault
    item's login URI or the task's start URL). Blocks that already
    begin with a ``goto`` keep their step (no duplicate) and are only
    renumbered; an empty steps list gets the goto alone.
    ``recipe_data`` is the parsed recipe document; ``url`` the goto
    target (a non-empty string). Returns a new document (the input is
    never mutated), or None when not applicable (a non-recipe document:
    no ``services`` list, a service without a ``steps`` list, or an
    empty ``url``)."""
    if not isinstance(url, str) or not url.strip():
        return None
    if not isinstance(recipe_data, dict):
        return None
    services = recipe_data.get("services")
    if not isinstance(services, list) or not services:
        return None
    for service in services:
        if not isinstance(service, dict) or not isinstance(
                service.get("steps"), list):
            return None
    url = url.strip()
    document = copy.deepcopy(recipe_data)
    for service in document["services"]:
        steps = service["steps"]
        if not _first_step_is_goto(service):
            steps.insert(0, {
                "step": 1,
                "description": f"Open {url}",
                "methods": [{"method": "goto",
                             "arguments": [{"url": url}]}],
            })
        _renumber_steps(steps)
    return document


def save_recipe(path, text: str) -> tuple:
    """Atomically write the recipe file: ``(ok, error)``.

    The text is validated first - unvalidated text is refused (the UI
    always validates, but the refusal keeps the guarantee at the write
    site). The write is a temp file in the same directory +
    ``os.replace`` (atomic on the same filesystem), so the recipe file
    is never left half-written."""
    ok, error, _data = validate_recipe(text)
    if not ok:
        return False, error
    path = Path(path)
    tmp = None
    try:
        # The overlay dir may not exist yet on a first save (it is normally
        # created by config.ensure_dirs); create it as needed.
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                    dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError as e:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False, f"cannot write recipe: {e}"
    return True, None


_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_LONG_DIGITS_RE = re.compile(r"\b\d{9,}\b")
_LITERAL_DATE_RE = re.compile(
    r"\b(?:\d{8}|\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})\b")
_TEMPLATE_VAL_RE = re.compile(r"^\{\{[A-Z0-9_]+\}\}$")


def _step_fills_credentials_doc(step: dict) -> bool:
    cred_vals = {"{{USERNAME}}", "{{PASSWORD}}"}
    for m in (step.get("methods") or []):
        if isinstance(m, dict) and m.get("method") == "fill":
            args = m.get("arguments") or []
            vals = [a.get("value") for a in args if isinstance(a, dict)]
            if any(v in cred_vals for v in vals):
                return True
    return False


def semantic_warnings(doc) -> list[str]:
    """Non-blocking semantic warnings for common recipe pitfalls."""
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
            if "login" not in methods and not step.get("graceful") \
                    and _step_fills_credentials_doc(step):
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


def _iter_all_methods(data):
    if not isinstance(data, dict):
        return
    for svc in data.get("services") or []:
        if not isinstance(svc, dict):
            continue

        def _visit(step):
            if not isinstance(step, dict):
                return
            for m in step.get("methods") or []:
                if isinstance(m, dict):
                    yield step, m
            for child in step.get("steps") or []:
                yield from _visit(child)
            if isinstance(step.get("submit"), dict):
                yield from _visit(step["submit"])
            for phase in step.get("phases") or []:
                if isinstance(phase, dict):
                    for child in phase.get("steps") or []:
                        yield from _visit(child)
                    if isinstance(phase.get("submit"), dict):
                        yield from _visit(phase["submit"])

        for st in svc.get("steps") or []:
            yield from _visit(st)


def sanitization_issues(text: str, data=None) -> list[str]:
    """Scan recipe YAML text and parsed data for PII, hardcoded secrets, or
    literal date stamps in locators."""
    issues: list[str] = []
    if not text:
        return issues
    if _EMAIL_RE.search(text):
        issues.append("Contains an email address")
    if _IBAN_RE.search(text):
        issues.append("Contains an IBAN-like identifier")
    if _LONG_DIGITS_RE.search(text):
        issues.append("Contains a long numeric identifier (9+ digits)")
    if isinstance(data, dict):
        for step, m in _iter_all_methods(data):
            mname = str(m.get("method") or "")
            args = m.get("arguments") or []
            if mname.startswith("get_by_") or mname == "locator":
                for arg in args:
                    if not isinstance(arg, dict):
                        continue
                    for val in arg.values():
                        if isinstance(val, str) and _LITERAL_DATE_RE.search(val):
                            issues.append(
                                f"Step {step.get('step', '?')}: literal date "
                                f"stamp in {mname} locator")
                            break
            if mname == "fill":
                desc = str(step.get("description") or "").lower()
                is_secret_desc = any(
                    kw in desc for kw in ("password", "passwort", "secret", "token", "pin")
                )
                for arg in args:
                    if not isinstance(arg, dict) or "value" not in arg:
                        continue
                    val = str(arg.get("value") or "").strip()
                    if is_secret_desc and val and not _TEMPLATE_VAL_RE.match(val):
                        issues.append(
                            f"Step {step.get('step', '?')}: hardcoded secret "
                            "in fill step (use {{PASSWORD}})")
    return issues


#: Run results that are conclusive evidence about a recipe's content
#: (``interrupted`` and ``cancelled`` are never evidence).
CONCLUSIVE_RESULTS = ("success", "failure", "needs_attention")


def _newest_conclusive_run(db, service):
    """The newest conclusive run of any task of ``service`` (None when there
    is none). ``db.list_runs`` is id-DESC, so the first match is the newest.
    ``service`` is matched by its normalized recipe key (lowercase, spaces
    to underscores - the same normalization as ``recipe_path_for``), so case
    or whitespace variants of the same service resolve to its tasks."""
    key = str(service).lower().replace(" ", "_")
    task_ids = {t["id"] for t in db.list_tasks()
                if str(t["service"]).lower().replace(" ", "_") == key}
    for run in db.list_runs():
        if run["task_id"] in task_ids and run["result"] in CONCLUSIVE_RESULTS:
            return run
    return None


def recipe_lifecycle(db, service, *, local_sha, valid,
                     catalog_entry=None, newest_run=None) -> dict:
    """Content-strict commissioning lifecycle for one recipe (D3).

    Compares the local recipe's SHA-256 (``local_sha``) against the newest
    conclusive run's ``recipe_sha256`` stamp and the catalog entry's
    ``sha256`` pin, superseding the old ``st_mtime`` heuristic. Returns a
    dict with the lifecycle state, its badge label/color, and the newest
    conclusive run as the evidence link. ``newest_run`` may be passed as a
    precomputed run row (``None`` = query the DB) so a caller refreshing
    many recipes can scan the run table once. Precedence (highest first):

    - ``failing``   (rose)   - the local content fails validation, or the
                               newest conclusive run executed exactly this
                               content and did not succeed.
    - ``published`` (green)  - the local content matches the catalog pin
                               (a content-matched clean success run, when
                               present, is the passing evidence).
    - ``verified``  (sky)    - a content-matched clean success run passed
                               the latest edit, but the content differs from
                               the catalog pin (a verified local change).
    - ``modified``  (amber)  - the local content differs from the catalog
                               pin and has no content-matched passing run.
    - ``draft``     (grey)   - a local-only recipe (no catalog pin) with no
                               content-matched passing run.

    ``valid`` must be the local file's schema-validation bool (the
    no-file case is handled by the callers, which do not invoke this)."""
    cat_sha = None
    if isinstance(catalog_entry, dict):
        cat_sha = str(catalog_entry.get("sha256") or "").strip().lower()
        if not cat_sha:
            cat_sha = None

    newest = (newest_run if newest_run is not None
              else _newest_conclusive_run(db, service))
    run_stamp = newest["recipe_sha256"] if newest is not None else None
    run_matches = (local_sha is not None and run_stamp is not None
                   and local_sha == run_stamp)
    run_is_success = newest is not None and newest["result"] == "success"

    # Passing evidence is content-strict and "clean" (matches the
    # contribution gate): the newest conclusive run executed exactly the
    # current local content and succeeded without a pause.
    verified_run_id = None
    if (run_matches and run_is_success
            and newest["pause_reason"] is None):
        verified_run_id = newest["id"]

    matches_pin = (cat_sha is not None and local_sha is not None
                   and local_sha == cat_sha)

    if not valid:
        state = "failing"
    elif run_matches and not run_is_success:
        state = "failing"
    elif verified_run_id is not None:
        state = "published" if matches_pin else "verified"
    elif matches_pin:
        state = "published"
    elif cat_sha is not None:
        state = "modified"
    else:
        state = "draft"

    labels = {
        "draft": ("Draft", "grey"),
        "modified": ("Modified", "amber"),
        "verified": ("Verified", "sky"),
        "published": ("Published", "green"),
        "failing": ("Failing", "red"),
    }
    label, color = labels[state]
    run_date = (newest["started_at"] or "")[:10] if newest is not None else ""
    return {
        "state": state,
        "label": label,
        "color": color,
        "matches_pin": matches_pin,
        "run_matches": run_matches,
        "verified_run_id": verified_run_id,
        "run_id": newest["id"] if newest is not None else None,
        "run_date": run_date,
        "run_result": newest["result"] if newest is not None else None,
    }


def contribution_readiness(db, service: str, path, *,
                           catalog_entry: dict | None = None,
                           text_override: str | None = None) -> dict:
    """Evaluate the 5 mandatory quality gates before a recipe can be
    contributed/pushed upstream. When ``text_override`` is provided,
    schema, semantic, sanitization, and catalog-diff checks run against
    the live editor buffer, while ``verified_run`` requires the buffer to
    match the saved on-disk file."""
    path = Path(path)
    disk_sha: str | None = None
    try:
        disk_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        disk_sha = None

    has_unsaved = False
    if text_override is not None:
        text: str | None = text_override
        ok, error, data = validate_recipe(text_override, check_methods=True)
        local_sha: str | None = hashlib.sha256(
            text_override.encode("utf-8")).hexdigest()
        has_unsaved = disk_sha is None or local_sha != disk_sha
    else:
        ok, error, text, data = load_recipe(path, check_methods=True)
        local_sha = disk_sha

    checks: list[dict] = []

    checks.append({
        "id": "schema",
        "label": "Schema valid",
        "ok": ok,
        "detail": "Valid recipe schema and methods" if ok else (error or "Invalid recipe"),
    })

    warns = semantic_warnings(data) if ok else ["Fix schema errors first"]
    checks.append({
        "id": "semantic",
        "label": "Semantic checks clean",
        "ok": ok and not warns,
        "detail": "No semantic warnings" if (ok and not warns) else warns[0],
    })

    pii = sanitization_issues(text or "", data) if text is not None else ["File unreadable"]
    checks.append({
        "id": "sanitization",
        "label": "Sanitization clean",
        "ok": text is not None and not pii,
        "detail": "No PII, secrets, or literal dates detected" if (text is not None and not pii) else pii[0],
    })

    verified_run_id = None
    verified_at: str | None = None
    verified_ok = False
    if has_unsaved:
        verified_detail = "Unsaved edits — click Save and run a test to verify"
    else:
        verified_detail = ("No clean automatic success run of this exact "
                           "content yet")
        if db is not None and local_sha is not None:
            # Content-strict (D3): the newest conclusive run must have
            # executed exactly the current on-disk content (its
            # recipe_sha256 stamp equals local_sha) and succeeded without a
            # pause. Legacy runs (no stamp) are never evidence.
            run = _newest_conclusive_run(db, service)
            if (run is not None and run["result"] == "success"
                    and run["pause_reason"] is None
                    and run["recipe_sha256"] is not None
                    and run["recipe_sha256"] == local_sha):
                verified_ok = True
                verified_run_id = run["id"]
                verified_at = str(run["started_at"]) if run["started_at"] is not None else None
                verified_detail = f"Verified by clean automatic run #{verified_run_id}"
    checks.append({
        "id": "verified_run",
        "label": "Clean automatic run proof",
        "ok": verified_ok,
        "detail": verified_detail,
    })

    cat_sha = (
        str(catalog_entry.get("sha256") or "").strip().lower()
        if isinstance(catalog_entry, dict) else ""
    )
    diff_neutral = False
    if local_sha is None:
        diff_ok = False
        diff_detail = "Recipe file unreadable"
    elif not cat_sha:
        diff_ok = True
        diff_detail = "New recipe (not yet in upstream catalog)"
    elif local_sha != cat_sha:
        diff_ok = True
        diff_detail = "Differs from upstream catalog"
    else:
        diff_ok = False
        diff_neutral = True
        diff_detail = "Up to date with catalog (no changes to contribute)"
    checks.append({
        "id": "differs_from_catalog",
        "label": "Differs from upstream catalog",
        "ok": diff_ok,
        "neutral": diff_neutral,
        "detail": diff_detail,
    })

    return {
        "ready": all(c["ok"] for c in checks),
        "checks": checks,
        "verified_run_id": verified_run_id,
        "verified_at": verified_at,
        "local_sha256": local_sha,
    }
