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
import os
import tempfile
from pathlib import Path

import jsonschema
import yaml

from . import config
from .login import recipe_uses_login, validate_login_recipe
from .methods import validate_method_recipe
from .notice import validate_notice_recipe
from .recipe_safety import validate_control_words, validate_safety_method_surface
from .variables import validate_variable_recipe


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
    "click", "fill", "press", "goto", "close",
    "expect_download", "wait_user", "login", "click_until_absent", "download_all",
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


def _find_repair_step(recipe_data, step_number):
    """The top-level step ``step_number`` can be candidate-repaired:
    ``(service_index, step_index, step)``; None otherwise (a non-recipe
    document, a non-int step number, the number missing from the
    top-level steps - nested ``expect_download`` steps are never
    repaired - or a step with no locator prefix). The first step with
    the number decides, so a prefix-less step is never skipped for a
    later same-numbered step."""
    if not isinstance(recipe_data, dict):
        return None
    if isinstance(step_number, bool) or not isinstance(step_number, int):
        return None
    for service_index, service in enumerate(recipe_data.get("services") or []):
        if not isinstance(service, dict):
            continue
        for step_index, step in enumerate(service.get("steps") or []):
            if isinstance(step, dict) and step.get("step") == step_number:
                if _locator_prefix_len(step) > 0:
                    return service_index, step_index, step
                return None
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


def apply_candidate_to_step(recipe_data, step_number, candidate):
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
    list); ``step_number`` the top-level step number (the pause
    context's ``step_number``); ``candidate`` the scan entry's
    ``locator`` dict (``locatorType`` + ``arguments``).

    Returns a new document (the input is never mutated) or ``None``
    when not applicable (the picker's YAML-path hint): a malformed
    candidate, or the step is not a repair target (see
    :func:`repair_target`)."""
    entry = _candidate_method_entry(candidate)
    if entry is None:
        return None
    found = _find_repair_step(recipe_data, step_number)
    if found is None:
        return None
    service_index, step_index, step = found
    methods = step.get("methods") or []
    document = copy.deepcopy(recipe_data)
    new_step = document["services"][service_index]["steps"][step_index]
    new_step["methods"] = [entry] + methods[_locator_prefix_len(step):]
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
