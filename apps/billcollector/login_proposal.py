import copy
import difflib
import hashlib
import itertools
import json
from pathlib import Path

from . import config, doctor, login_adapt, recipes
from . import login as login_contract
from .login_assembly import build_login_step


def _error(error, kind="assembly"):
    return {
        "ok": False,
        "status": "error",
        "error": str(error),
        "error_kind": kind,
    }


def _success_from_methods(methods):
    if not isinstance(methods, list) or len(methods) != 1:
        raise ValueError("success marker must be one simple locator")
    entry = methods[0]
    if not isinstance(entry, dict):
        raise ValueError("success marker method must be a dict")
    name = entry.get("method")
    key_by_method = {
        "locator": "selector",
        "get_by_role": "role",
        "get_by_text": "text",
        "get_by_label": "label",
        "get_by_test_id": "test_id",
        "get_by_placeholder": "placeholder",
    }
    if name not in key_by_method:
        raise ValueError(f"unsupported success marker method {name!r}")
    arguments = entry.get("arguments")
    if arguments is None:
        arguments = []
    if not isinstance(arguments, list) or any(
            not isinstance(argument, dict) for argument in arguments):
        raise ValueError("success marker arguments must be dicts")
    kwargs = {}
    for argument in arguments:
        kwargs.update(argument)
    if name == "get_by_label":
        kwargs["label"] = kwargs.pop("text", None)
    elif name == "get_by_placeholder":
        kwargs["placeholder"] = kwargs.pop("text", None)
    success = kwargs
    login_contract.validate_success(success)
    return success


def _marker_success(marker, proposal):
    if marker is None:
        marker = proposal.get("success_locator")
    if marker is None:
        raise ValueError("enter a success marker")
    if isinstance(marker, str):
        raw = marker.strip()
        if not raw:
            raise ValueError("enter a success marker")
        if raw.lower().startswith("role:"):
            parts = raw.split(":", 2)
            if len(parts) != 3 or not parts[1].strip() or not parts[2].strip():
                raise ValueError("the role marker needs the form role:<role>:<name>")
            success = {"role": parts[1].strip(), "name": parts[2].strip()}
        else:
            success = {"selector": raw}
    elif isinstance(marker, dict) and "success" in marker:
        success = copy.deepcopy(marker["success"])
    elif isinstance(marker, dict) and "methods" in marker:
        success = _success_from_methods(marker["methods"])
    else:
        raise ValueError("invalid success marker")
    login_contract.validate_success(success)
    return success


def _current_analysis(recipe_text, service, analysis, proposal):
    current = login_adapt.analyze_legacy_login(recipe_text, service)
    if not current.get("eligible"):
        raise ValueError(current.get("reason") or "manual analysis is required")
    for key in ("span", "preparations", "submit"):
        if current[key] != analysis[key]:
            raise ValueError("recipe changed; analyze and propose again")
    normalized = login_adapt._validate_proposal(proposal, current)
    return current, normalized


def _prepare_step(analysis, entry, graceful_confirmed):
    step = copy.deepcopy(analysis["steps"][str(entry["step"])])
    step["methods"] = copy.deepcopy(entry["methods"])
    if step.get("graceful") is True:
        if not graceful_confirmed:
            raise ValueError("graceful flags require explicit review")
        step.pop("graceful", None)
    return step


def _build_block(analysis, proposal, success, evidence):
    graceful_confirmed = bool(evidence.get("graceful_confirmed"))
    entries = proposal["preparations"]
    if analysis["span"]["kind"] == "terminal_fill":
        entries = entries[:-1]
    preparations = [_prepare_step(analysis, entry, graceful_confirmed)
                    for entry in entries]
    submit = _prepare_step(analysis, proposal["submit"], graceful_confirmed)
    counter = itertools.count(analysis["span"]["start_step"])
    return build_login_step(
        lambda: next(counter), success, preparations, submit)


def _replace_span(document, analysis, login_step):
    new_document = copy.deepcopy(document)
    service = new_document["services"][analysis["service_index"]]
    steps = service["steps"]
    start_number = analysis["span"]["start_step"]
    end_number = analysis["span"]["end_step"]
    starts = [index for index, step in enumerate(steps)
              if step.get("step") == start_number]
    ends = [index for index, step in enumerate(steps)
            if step.get("step") == end_number]
    if len(starts) != 1 or len(ends) != 1 or starts[0] > ends[0]:
        raise ValueError("legacy span is missing or ambiguous")
    start, end = starts[0], ends[0]
    if [step.get("step") for step in steps[start:end + 1]] != \
            analysis["span"]["step_numbers"]:
        raise ValueError("legacy span changed; analyze and propose again")
    steps[start:end + 1] = [login_step]
    recipes._renumber_steps(steps)
    return new_document


def _raw_splice(text, document, new_document, analysis, login_step):
    lines = text.splitlines()
    base = {
        "service_index": analysis["service_index"],
        "nested_index": None,
    }
    start_target = {**base, "number": analysis["span"]["start_step"]}
    end_target = {**base, "number": analysis["span"]["end_step"]}
    start_raw = doctor._raw_target(lines, document, start_target)
    end_raw = doctor._raw_target(lines, document, end_target)
    if start_raw is None or end_raw is None:
        raise ValueError("legacy span could not be located in the raw recipe")
    start, indent, _start_end = start_raw
    end_start, end_indent, end = end_raw
    if indent != end_indent or start > end_start:
        raise ValueError("legacy span has inconsistent raw indentation")
    groups = doctor._raw_service_groups(lines, document)
    if groups is None:
        raise ValueError("recipe services could not be located in the raw recipe")
    group = groups[analysis["service_index"]]
    if not group:
        raise ValueError("legacy span service has no raw steps")
    service_start = group[0][2]
    service_end = max(block[3] for block in group)
    end_number = analysis["span"]["end_step"]
    body = doctor._serialize_block(login_step, indent)
    new_lines = []
    for index, line in enumerate(lines):
        if index == start:
            new_lines.extend(body)
        if start <= index < end:
            continue
        if service_start <= index < service_end:
            match = doctor._STEP_RE.match(line)
            if match:
                old_number = int(match.group(2))
                if old_number > end_number:
                    line = f"{match.group(1)}- step: {old_number + 1}"
        new_lines.append(line)
    target = {"service_index": analysis["service_index"]}
    return doctor._finish_text(text, new_document, target, new_lines)


def _assert_no_literal_credentials(document):
    for service in document.get("services") or []:
        for step in login_adapt._walk_steps(service.get("steps") or []):
            for entry in step.get("methods") or []:
                values, error = login_adapt._fill_values(entry)
                if error:
                    return error
                for value in values:
                    if value not in login_adapt._TEMPLATES:
                        return "literal credential values are not allowed in proposals"
                    if value == "{{OTP}}":
                        return "OTP and multi-phase flows are not allowed in this proposal"
    return None


def assemble_login_proposal(recipe_text, service, analysis, proposal,
                            marker=None, evidence=None):
    try:
        ok, error, document = recipes.validate_recipe(
            recipe_text, check_methods=False)
        if not ok:
            return _error(error, "recipe")
        current, normalized = _current_analysis(
            recipe_text, service, analysis, proposal)
        service_data = document["services"][current["service_index"]]
        if not doctor._canonical_numbers(service_data):
            return _error(
                "canonical step numbering is required; renumber manually first")
        success = _marker_success(marker, normalized)
        login_step = _build_block(current, normalized, success, evidence or {})
        new_document = _replace_span(document, current, login_step)
        new_text, new_document, splice_error = _raw_splice(
            recipe_text, document, new_document, current, login_step)
        if splice_error:
            return _error(splice_error, "validation")
        privacy_error = _assert_no_literal_credentials(new_document)
        if privacy_error:
            return _error(privacy_error, "privacy")
        name = f"{service}.yaml"
        diff = "\n".join(difflib.unified_diff(
            recipe_text.splitlines(), new_text.splitlines(),
            fromfile=f"a/{name}", tofile=f"b/{name}", lineterm=""))
        return {
            "ok": True,
            "status": "proposal",
            "new_text": new_text,
            "document": new_document,
            "diff": diff,
            "login_step": login_step,
            "analysis": current,
            "proposal": normalized,
            "marker": success,
            "review_only": True,
        }
    except ValueError as error:
        return _error(error)


def activation_evidence(analysis, evidence):
    required = (
        "logged_out_absent",
        "logged_in_unique_visible",
        "semantic_confirmed",
    )
    if any(evidence.get(key) is not True for key in required):
        raise ValueError(
            "logged-out absence, exactly-one-visible logged-in evidence, "
            "and semantic confirmation are required")
    if any(step.get("graceful") is True
           for step in analysis["steps"].values()) and \
            evidence.get("graceful_confirmed") is not True:
        raise ValueError("graceful flags require explicit review")
    return {
        "logged_out_absent": True,
        "logged_in_unique_visible": True,
        "semantic_confirmed": True,
        "graceful_confirmed": bool(evidence.get("graceful_confirmed")),
    }


def proposal_paths(save_path):
    base = config.RUN_DIR / "proposals" / save_path.stem
    return (base.with_suffix(".login.yaml"),
            base.with_suffix(".login.json"))


def write_login_proposal(save_path, result, evidence=None, marker_input="",
                         legacy_text=None):
    if not result.get("ok") or not result.get("review_only"):
        raise ValueError("only a review-only login proposal can be persisted")
    ok, error, document = recipes.validate_recipe(result["new_text"])
    if not ok:
        raise ValueError(f"login adaptation proposal is invalid: {error}")
    if document != result["document"]:
        raise ValueError("proposal document does not match proposal text")
    privacy_error = _assert_no_literal_credentials(document)
    if privacy_error:
        raise ValueError(privacy_error)
    if legacy_text is None:
        try:
            legacy_text = save_path.read_text(encoding="utf-8")
        except OSError:
            legacy_text = ""
    original_sha = hashlib.sha256(legacy_text.encode("utf-8")).hexdigest()
    proposal_sha = hashlib.sha256(
        result["new_text"].encode("utf-8")).hexdigest()
    sidecar = {
        "review_only": True,
        "service": result["analysis"]["service"],
        "legacy_text": legacy_text,
        "original_sha256": original_sha,
        "proposal_sha256": proposal_sha,
        "analysis": result["analysis"],
        "proposal": result["proposal"],
        "marker": result["marker"],
        "marker_input": marker_input,
        "evidence": evidence or {},
    }
    yaml_path, json_path = proposal_paths(save_path)
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    yaml_tmp = yaml_path.with_suffix(yaml_path.suffix + ".tmp")
    json_tmp = json_path.with_suffix(json_path.suffix + ".tmp")
    try:
        yaml_tmp.write_text(result["new_text"], encoding="utf-8")
        json_tmp.write_text(
            json.dumps(sidecar, ensure_ascii=False, indent=2),
            encoding="utf-8")
        json_tmp.replace(json_path)
        yaml_tmp.replace(yaml_path)
    finally:
        yaml_tmp.unlink(missing_ok=True)
        json_tmp.unlink(missing_ok=True)
    return {"yaml": yaml_path, "json": json_path}


def _document_marker(document, service):
    for service_entry in document.get("services") or []:
        if service_entry.get("serviceName") != service:
            continue
        for step in service_entry.get("steps") or []:
            for entry in step.get("methods") or []:
                if not isinstance(entry, dict) or entry.get("method") != "login":
                    continue
                options = {}
                for argument in entry.get("arguments") or []:
                    if isinstance(argument, dict):
                        options.update(argument)
                return options.get("success")
    raise ValueError("proposal has no phased login marker")


def _read_login_proposal(save_path, active_text):
    yaml_path, json_path = proposal_paths(save_path)
    if not yaml_path.is_file() or not json_path.is_file():
        raise ValueError("no login adaptation proposal exists")
    try:
        sidecar = json.loads(json_path.read_text(encoding="utf-8"))
        new_text = yaml_path.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:
        raise ValueError(f"login adaptation proposal is unreadable: {error}") from None
    if sidecar.get("review_only") is not True:
        raise ValueError("login adaptation artifact is not review-only")
    legacy_text = sidecar.get("legacy_text")
    if not isinstance(legacy_text, str):
        raise ValueError("login adaptation artifact has no legacy text")
    original_sha = hashlib.sha256(legacy_text.encode("utf-8")).hexdigest()
    active_sha = hashlib.sha256(active_text.encode("utf-8")).hexdigest()
    proposal_sha = hashlib.sha256(new_text.encode("utf-8")).hexdigest()
    if (sidecar.get("original_sha256") != original_sha
            or sidecar.get("original_sha256") != active_sha
            or sidecar.get("proposal_sha256") != proposal_sha):
        raise ValueError("login adaptation proposal is stale; create a new proposal")
    analysis = login_adapt.analyze_legacy_login(
        legacy_text, sidecar.get("service"))
    if not analysis.get("eligible"):
        raise ValueError("login adaptation legacy span is no longer eligible")
    proposal = login_adapt._validate_proposal(sidecar["proposal"], analysis)
    ok, error, document = recipes.validate_recipe(new_text)
    if not ok:
        raise ValueError(f"login adaptation proposal is invalid: {error}")
    privacy_error = _assert_no_literal_credentials(document)
    if privacy_error:
        raise ValueError(privacy_error)
    if sidecar.get("marker") != _document_marker(
            document, sidecar.get("service")):
        raise ValueError("login adaptation marker does not match the proposal")
    diff = "\n".join(difflib.unified_diff(
        legacy_text.splitlines(), new_text.splitlines(),
        fromfile="a/legacy.yaml", tofile="b/proposal.yaml", lineterm=""))
    return {
        "ok": True,
        "status": "proposal",
        "new_text": new_text,
        "document": document,
        "diff": diff,
        "analysis": analysis,
        "proposal": proposal,
        "marker": sidecar.get("marker"),
        "marker_input": sidecar.get("marker_input", ""),
        "evidence": sidecar.get("evidence") or {},
        "legacy_text": legacy_text,
        "review_only": True,
    }


def read_login_proposal(save_path, active_text):
    try:
        return _read_login_proposal(save_path, active_text)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"invalid login adaptation artifact: {error}") from None


def delete_login_proposal(save_path):
    for path in proposal_paths(save_path):
        Path(path).unlink(missing_ok=True)
