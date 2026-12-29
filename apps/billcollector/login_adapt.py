import copy
import json

from . import doctor, locators, recipes

_TEMPLATES = {"{{USERNAME}}", "{{PASSWORD}}", "{{OTP}}"}
_PROPOSAL_KEYS = {
    "explanation", "fix_type", "span", "preparations", "submit",
    "success_locator", "uncertainties", "required_inputs",
}


def _unique(strings):
    return list(dict.fromkeys(strings))


def _base(service):
    return {
        "ok": True,
        "status": "manual",
        "eligible": False,
        "reason": None,
        "service": service,
        "service_index": None,
        "span": None,
        "preparations": [],
        "submit": None,
        "steps": {},
        "required_inputs": [],
        "uncertainties": [],
    }


def _manual(service, reason, *, service_index=None):
    result = _base(service)
    result["reason"] = reason
    result["service_index"] = service_index
    return result


def _service_entry(document, service):
    services = document.get("services") if isinstance(document, dict) else None
    if not isinstance(services, list) or not services:
        return None, None, "recipe has no services"
    if service is None:
        if len(services) != 1:
            return None, None, "service is ambiguous in a multi-service recipe"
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
            return None, None, "service is missing or ambiguous"
    entry = services[index]
    if not isinstance(entry, dict) or not isinstance(entry.get("steps"), list):
        return None, None, "service steps are missing or malformed"
    return index, entry, None


def _walk_steps(steps):
    for step in steps:
        if not isinstance(step, dict):
            continue
        yield step
        yield from _walk_steps(step.get("steps") or [])
        if isinstance(step.get("submit"), dict):
            yield from _walk_steps([step["submit"]])
        for phase in step.get("phases") or []:
            if isinstance(phase, dict):
                yield from _walk_steps(phase.get("steps") or [])
                if isinstance(phase.get("submit"), dict):
                    yield from _walk_steps([phase["submit"]])


def _fill_values(entry):
    if not isinstance(entry, dict) or entry.get("method") != "fill":
        return [], None
    arguments = entry.get("arguments")
    if not isinstance(arguments, list) or not arguments:
        return [], "fill arguments are missing or malformed"
    values = []
    for argument in arguments:
        if not isinstance(argument, dict):
            return [], "fill arguments must be dicts"
        if "value" in argument:
            value = argument["value"]
            if not isinstance(value, str):
                return [], "fill value must be a string"
            values.append(value)
    if not values:
        return [], "fill value is missing"
    return values, None


def _method_parts(step):
    methods = step.get("methods")
    if not isinstance(methods, list) or not methods:
        return None, None, "step methods are missing or malformed"
    try:
        prefix = locators.extract_locator_prefix(methods)
    except ValueError as error:
        return None, None, str(error)
    return prefix, methods[len(prefix):], None


def _sanitize_method(entry):
    sanitized = copy.deepcopy(entry)
    if sanitized.get("method") == "fill":
        arguments = sanitized.get("arguments")
        if isinstance(arguments, list):
            for argument in arguments:
                if isinstance(argument, dict) and "value" in argument:
                    value = argument["value"]
                    argument["value"] = (value if value in _TEMPLATES
                                         else "{{REDACTED}}")
    return sanitized


def _sanitize_step(step):
    sanitized = copy.deepcopy(step)
    if isinstance(sanitized.get("methods"), list):
        sanitized["methods"] = [_sanitize_method(entry)
                                for entry in sanitized["methods"]]
    if isinstance(sanitized.get("steps"), list):
        sanitized["steps"] = [_sanitize_step(child)
                              for child in sanitized["steps"]]
    if isinstance(sanitized.get("submit"), dict):
        sanitized["submit"] = _sanitize_step(sanitized["submit"])
    if isinstance(sanitized.get("phases"), list):
        sanitized["phases"] = [_sanitize_step(phase)
                               for phase in sanitized["phases"]]
    return sanitized


def analyze_legacy_login(recipe_text, service=None):
    ok, error, document = recipes.validate_recipe(
        recipe_text, check_methods=False)
    if not ok:
        return {
            "ok": False,
            "status": "error",
            "eligible": False,
            "reason": error,
            "error_kind": "recipe",
        }
    service_index, service_data, error = _service_entry(document, service)
    if error:
        return _manual(service, error)
    service = service_data.get("serviceName", service)
    steps = service_data["steps"]
    numbers = [step.get("step") for step in _walk_steps(steps)]
    if any(isinstance(number, bool) or not isinstance(number, int)
           for number in numbers) or len(numbers) != len(set(numbers)):
        return _manual(service, "step numbers are missing or duplicated",
                       service_index=service_index)
    for step in steps:
        for entry in step.get("methods") or []:
            if isinstance(entry, dict) and entry.get("method") == "login":
                return _manual(
                    service,
                    "recipe already uses phased login; use the phased repair panel",
                    service_index=service_index,
                )
    for service_entry in document.get("services") or []:
        for step in _walk_steps(service_entry.get("steps") or []):
            for entry in step.get("methods") or []:
                values, value_error = _fill_values(entry)
                if value_error:
                    return _manual(service, value_error,
                                   service_index=service_index)
                for value in values:
                    if value not in _TEMPLATES:
                        return _manual(
                            service,
                            "literal credential values require manual re-authoring",
                            service_index=service_index,
                        )
                    if value == "{{OTP}}":
                        return _manual(
                            service,
                            "OTP and multi-phase flows require manual authoring",
                            service_index=service_index,
                        )
    credentials = []
    for index, step in enumerate(steps):
        for entry in step.get("methods") or []:
            values, _value_error = _fill_values(entry)
            for value in values:
                if value in {"{{USERNAME}}", "{{PASSWORD}}"}:
                    credentials.append((index, value))
    usernames = [index for index, value in credentials
                 if value == "{{USERNAME}}"]
    passwords = [index for index, value in credentials
                 if value == "{{PASSWORD}}"]
    if len(usernames) != 1 or len(passwords) != 1:
        return _manual(
            service,
            "expected exactly one username and one password fill",
            service_index=service_index,
        )
    username_index = usernames[0]
    password_index = passwords[0]
    if password_index != username_index + 1:
        return _manual(
            service,
            "username and password fills are not adjacent or are out of order",
            service_index=service_index,
        )
    for index, expected in ((username_index, "{{USERNAME}}"),
                            (password_index, "{{PASSWORD}}")):
        _prefix, trailing, parts_error = _method_parts(steps[index])
        if parts_error:
            return _manual(service, parts_error, service_index=service_index)
        if len(trailing) != 1:
            return _manual(
                service,
                "credential preparation must end in exactly one fill",
                service_index=service_index,
            )
        values, value_error = _fill_values(trailing[0])
        if value_error or values != [expected]:
            return _manual(
                service,
                "credential preparation has an unsupported fill chain",
                service_index=service_index,
            )
    required_inputs = [
        "Provide logged-out-absent and logged-in-visible success-marker "
        "evidence; AI output alone is not proof."
    ]
    uncertainties = []
    submit_index = password_index + 1
    if submit_index < len(steps):
        _prefix, trailing, parts_error = _method_parts(steps[submit_index])
        if parts_error:
            methods = steps[submit_index].get("methods") or []
            terminal = (methods[-1].get("method")
                        if methods and isinstance(methods[-1], dict) else None)
            if terminal not in {"click", "press", "fill"}:
                return _manual(
                    service,
                    "no unambiguous click or Enter submit follows the password fill",
                    service_index=service_index,
                )
            return _manual(service, parts_error, service_index=service_index)
        if len(trailing) != 1:
            return _manual(
                service,
                "submit must contain exactly one terminal action",
                service_index=service_index,
            )
        action = trailing[0]
        if action.get("method") == "click":
            kind = "click"
        elif (action.get("method") == "press"
              and action.get("arguments") == [{"key": "Enter"}]):
            kind = "press_enter"
        else:
            return _manual(
                service,
                "no unambiguous click or Enter submit follows the password fill",
                service_index=service_index,
            )
        required_inputs.append(
            "Confirm exactly one submission; the password fill may also be "
            "input-triggered."
        )
        uncertainties.append(
            "A separate submit can duplicate an input-triggered password fill."
        )
    else:
        submit_index = password_index
        kind = "terminal_fill"
        required_inputs.append(
            "Confirm that the password fill submits the form and provide "
            "two-state success-marker evidence."
        )
        uncertainties.append(
            "Input-triggered submission cannot be proven from YAML alone."
        )
    span_steps = steps[username_index:submit_index + 1]
    if any(any(key in step for key in ("steps", "submit", "phases"))
           for step in span_steps):
        return _manual(
            service,
            "nested login spans require manual authoring",
            service_index=service_index,
        )
    if any(step.get("graceful") is True for step in span_steps):
        required_inputs.append(
            "Review graceful flags: phased login preparations and submit "
            "cannot be graceful."
        )
    preparations = []
    for index, role in ((username_index, "username"),
                        (password_index, "password")):
        step = _sanitize_step(steps[index])
        preparations.append({
            "step": step["step"],
            "role": role,
            "methods": step["methods"],
        })
    submit_step = _sanitize_step(steps[submit_index])
    result = _base(service)
    result.update({
        "status": "eligible",
        "eligible": True,
        "service_index": service_index,
        "span": {
            "start_step": span_steps[0]["step"],
            "end_step": span_steps[-1]["step"],
            "step_numbers": [step["step"] for step in span_steps],
            "kind": kind,
        },
        "preparations": preparations,
        "submit": {
            "step": submit_step["step"],
            "kind": kind,
            "methods": submit_step["methods"],
        },
        "steps": {str(step["step"]): step for step in
                  (_sanitize_step(item) for item in span_steps)},
        "required_inputs": _unique(required_inputs),
        "uncertainties": _unique(uncertainties),
    })
    return result


def build_login_adaptation_prompt(analysis):
    if not analysis.get("eligible"):
        raise ValueError("manual analysis is required before prompting")
    system = (
        "Assist only with single-phase legacy-to-phased login adaptation. "
        "Reply with exactly one JSON object and no other text. Allowed keys: "
        "explanation, fix_type, span, preparations, submit, success_locator, "
        "uncertainties, required_inputs. fix_type is login_proposal or none. "
        "span has only start_step and end_step and must match the analysis. "
        "preparations contains exactly username then password entries with "
        "only step, role, methods. submit has only step, kind, methods and "
        "must match the analysis. Methods may change only the leading "
        "read-only locator prefix; every terminal action and argument value "
        "must remain deep-equal. success_locator has only methods and "
        "evidence_state; evidence_state must be \"unknown\" until a human "
        "provides two-state proof. uncertainties and required_inputs are "
        "string lists and must preserve the analysis inputs. No YAML, full "
        "recipe, literal credentials, OTP, multi-phase flow, new steps, new "
        "actions, arbitrary positions, or authentication claims."
    )
    payload = {
        "service": analysis["service"],
        "span": analysis["span"],
        "preparations": analysis["preparations"],
        "submit": analysis["submit"],
        "steps": analysis["steps"],
        "required_inputs": analysis["required_inputs"],
        "uncertainties": analysis["uncertainties"],
    }
    user = ("Sanitized single-phase analysis (no credential values):\n"
            + json.dumps(payload, ensure_ascii=False, indent=2))
    return system, user


def _string_list(value, name):
    if not isinstance(value, list) or any(not isinstance(item, str)
                                         for item in value):
        raise ValueError(f"{name} must be a list of strings")
    return value


def _validate_methods(original, proposed):
    if not isinstance(proposed, list):
        raise ValueError("methods must be a list")
    original_prefix = locators.extract_locator_prefix(original)
    proposed_prefix = locators.extract_locator_prefix(proposed)
    if original[len(original_prefix):] != proposed[len(proposed_prefix):]:
        raise ValueError("terminal actions and argument values must be preserved")
    locators.validate_probe_methods(proposed_prefix)


def _validate_proposal(fix, analysis):
    if not isinstance(fix, dict):
        raise ValueError("proposal must be a JSON object")
    unknown = set(fix) - _PROPOSAL_KEYS
    if unknown:
        raise ValueError(f"unknown proposal fields: {sorted(unknown)!r}")
    explanation = fix.get("explanation", "")
    if not isinstance(explanation, str):
        raise ValueError("explanation must be a string")
    uncertainties = _string_list(fix.get("uncertainties", []), "uncertainties")
    required_inputs = _string_list(
        fix.get("required_inputs", []), "required_inputs")
    fix_type = fix.get("fix_type")
    if fix_type == "none":
        if any(fix.get(key) is not None
               for key in ("span", "preparations", "submit", "success_locator")):
            raise ValueError("fix_type none cannot carry a proposal structure")
        return {
            "fix_type": "none",
            "explanation": explanation,
            "uncertainties": _unique(analysis["uncertainties"] + uncertainties),
            "required_inputs": _unique(analysis["required_inputs"] + required_inputs),
        }
    if fix_type != "login_proposal":
        raise ValueError("fix_type must be login_proposal or none")
    span = fix.get("span")
    if (not isinstance(span, dict)
            or set(span) != {"start_step", "end_step"}
            or span["start_step"] != analysis["span"]["start_step"]
            or span["end_step"] != analysis["span"]["end_step"]):
        raise ValueError("span must match the analyzed legacy span")
    preparations = fix.get("preparations")
    if not isinstance(preparations, list) or len(preparations) != 2:
        raise ValueError("preparations must contain username and password")
    normalized_preparations = []
    for proposed, original in zip(preparations, analysis["preparations"]):
        if (not isinstance(proposed, dict)
                or set(proposed) != {"step", "role", "methods"}
                or proposed["step"] != original["step"]
                or proposed["role"] != original["role"]):
            raise ValueError("preparation step or role does not match the analysis")
        _validate_methods(original["methods"], proposed["methods"])
        normalized_preparations.append(copy.deepcopy(proposed))
    submit = fix.get("submit")
    original_submit = analysis["submit"]
    if (not isinstance(submit, dict)
            or set(submit) != {"step", "kind", "methods"}
            or submit["step"] != original_submit["step"]
            or submit["kind"] != original_submit["kind"]):
        raise ValueError("submit step or kind does not match the analysis")
    _validate_methods(original_submit["methods"], submit["methods"])
    success_locator = fix.get("success_locator")
    if success_locator is not None:
        if (not isinstance(success_locator, dict)
                or set(success_locator) != {"methods", "evidence_state"}
                or success_locator["evidence_state"] != "unknown"):
            raise ValueError("success_locator evidence_state must be unknown")
        locators.validate_probe_methods(success_locator["methods"])
        success_locator = copy.deepcopy(success_locator)
    return {
        "fix_type": "login_proposal",
        "explanation": explanation,
        "span": copy.deepcopy(span),
        "preparations": normalized_preparations,
        "submit": copy.deepcopy(submit),
        "success_locator": success_locator,
        "uncertainties": _unique(analysis["uncertainties"] + uncertainties),
        "required_inputs": _unique(analysis["required_inputs"] + required_inputs),
    }


def _result(status, analysis, *, proposal=None, error=None,
            error_kind=None, raw_reply=None, ok=True):
    return {
        "ok": ok,
        "status": status,
        "analysis": analysis,
        "proposal": proposal,
        "error": error,
        "error_kind": error_kind,
        "raw_reply": raw_reply,
    }


def propose_login_adaptation(service, recipe_text, llm_url=None,
                             llm_model=None, llm_api_key=None, timeout=120,
                             llm_response=None):
    analysis = analyze_legacy_login(recipe_text, service)
    if not analysis.get("ok"):
        return _result("error", analysis, error=analysis.get("reason"),
                       error_kind=analysis.get("error_kind", "recipe"), ok=False)
    if not analysis["eligible"]:
        return _result("manual", analysis)
    system, user = build_login_adaptation_prompt(analysis)
    if llm_response is None:
        if not llm_url or not llm_model:
            return _result(
                "error", analysis,
                error="no LLM endpoint - set llm_url and llm_model or use "
                      "llm_response for a canned reply",
                error_kind="usage", ok=False)
        try:
            reply = doctor.call_llm(
                llm_url, llm_model, system, user,
                api_key=llm_api_key, timeout=timeout)
        except (doctor.requests.RequestException, KeyError, ValueError) as error:
            return _result("error", analysis, error=f"LLM call failed: {error}",
                           error_kind="llm", ok=False)
    else:
        reply = str(llm_response)
    try:
        fix = doctor.parse_llm_response(reply)
        proposal = _validate_proposal(fix, analysis)
    except (ValueError, json.JSONDecodeError) as error:
        return _result("error", analysis, error=str(error),
                       error_kind="proposal", ok=False)
    status = "none" if proposal["fix_type"] == "none" else "proposal"
    return _result(status, analysis, proposal=proposal)
