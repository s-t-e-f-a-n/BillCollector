import copy
import json
from unittest import mock

import pytest

from billcollector import doctor, login_adapt, recipe_yaml, recipes


def _document(service="svc", submit="click", graceful=False):
    steps = [
        {
            "step": 1,
            "description": "Open",
            "methods": [{"method": "goto",
                         "arguments": [{"url": "http://127.0.0.1:8787/"}]}],
        },
        {
            "step": 2,
            "description": "Username",
            "methods": [
                {"method": "get_by_label", "arguments": [{"text": "User"}]},
                {"method": "fill", "arguments": [{"value": "{{USERNAME}}"}]},
            ],
        },
        {
            "step": 3,
            "description": "Password",
            "methods": [
                {"method": "get_by_label", "arguments": [{"text": "Pass"}]},
                {"method": "fill", "arguments": [{"value": "{{PASSWORD}}"}]},
            ],
        },
    ]
    if graceful:
        for step in steps[1:]:
            step["graceful"] = True
    if submit != "terminal":
        if submit == "missing":
            pass
        else:
            if submit == "press":
                action = {"method": "press", "arguments": [{"key": "Enter"}]}
            elif submit == "multi":
                action = None
            else:
                action = {"method": "click"}
            methods = [
                {"method": "get_by_role",
                 "arguments": [{"role": "button"}, {"name": "Log in"}]},
            ]
            if submit == "multi":
                methods.extend([
                    {"method": "click"},
                    {"method": "press", "arguments": [{"key": "Enter"}]},
                ])
            else:
                methods.append(action)
            steps.append({
                "step": 4,
                "description": "Submit",
                "methods": methods,
            })
    if submit != "terminal":
        steps.append({
            "step": 5,
            "description": "Download",
            "methods": [{"method": "expect_download"}],
            "steps": [{
                "step": 6,
                "description": "PDF",
                "methods": [
                    {"method": "get_by_role",
                     "arguments": [{"role": "link"}, {"name": "PDF"}]},
                    {"method": "click"},
                ],
            }],
        })
    return {"services": [{
        "serviceName": service,
        "description": "Login adaptation fixture",
        "steps": steps,
    }]}


def _phased_document():
    return {"services": [{
        "serviceName": "svc",
        "description": "Existing phased login",
        "steps": [
            {
                "step": 1,
                "methods": [{"method": "goto",
                             "arguments": [{"url": "http://127.0.0.1:8787/"}]}],
            },
            {
                "step": 2,
                "description": "Portal login",
                "methods": [{
                    "method": "login",
                    "arguments": [{
                        "success": {"role": "heading", "name": "Account"},
                        "max_failures": 2,
                        "session_timeout_ms": 900,
                    }],
                }],
                "steps": [
                    {
                        "step": 3,
                        "methods": [
                            {"method": "get_by_label",
                             "arguments": [{"text": "User"}]},
                            {"method": "fill",
                             "arguments": [{"value": "{{USERNAME}}"}]},
                        ],
                    },
                    {
                        "step": 4,
                        "methods": [
                            {"method": "get_by_label",
                             "arguments": [{"text": "Pass"}]},
                            {"method": "fill",
                             "arguments": [{"value": "{{PASSWORD}}"}]},
                        ],
                    },
                ],
                "submit": {
                    "step": 5,
                    "methods": [
                        {"method": "get_by_role",
                         "arguments": [{"role": "button"}, {"name": "Log in"}]},
                        {"method": "click"},
                    ],
                },
            },
        ],
    }]}


def _text(document):
    text = recipe_yaml.dump_recipe(document)
    ok, error, _data = recipes.validate_recipe(text)
    assert ok, error
    return text


def _valid_fix(analysis):
    return {
        "explanation": "Convert the clean legacy span.",
        "fix_type": "login_proposal",
        "span": {
            "start_step": analysis["span"]["start_step"],
            "end_step": analysis["span"]["end_step"],
        },
        "preparations": copy.deepcopy(analysis["preparations"]),
        "submit": copy.deepcopy(analysis["submit"]),
        "success_locator": {
            "methods": [{
                "method": "get_by_role",
                "arguments": [{"role": "heading"}, {"name": "Account"}],
            }],
            "evidence_state": "unknown",
        },
        "uncertainties": [],
        "required_inputs": [],
    }


def test_clean_click_span_is_eligible_and_sanitized():
    analysis = login_adapt.analyze_legacy_login(_text(_document()))
    assert analysis["ok"] is True
    assert analysis["status"] == "eligible"
    assert analysis["eligible"] is True
    assert analysis["span"] == {
        "start_step": 2,
        "end_step": 4,
        "step_numbers": [2, 3, 4],
        "kind": "click",
    }
    assert [entry["role"] for entry in analysis["preparations"]] == [
        "username", "password",
    ]
    assert analysis["submit"]["kind"] == "click"
    assert set(analysis["steps"]) == {"2", "3", "4"}
    assert any("logged-out-absent" in item
               for item in analysis["required_inputs"])
    assert any("exactly one submission" in item
               for item in analysis["required_inputs"])
    assert analysis["uncertainties"]
    assert "expect_download" not in json.dumps(analysis["steps"])


def test_press_enter_and_terminal_fill_spans():
    press = login_adapt.analyze_legacy_login(_text(_document(submit="press")))
    assert press["eligible"] is True
    assert press["span"]["kind"] == "press_enter"
    terminal = login_adapt.analyze_legacy_login(
        _text(_document(submit="terminal")))
    assert terminal["eligible"] is True
    assert terminal["span"]["kind"] == "terminal_fill"
    assert terminal["span"]["end_step"] == 3
    assert any("password fill submits" in item
               for item in terminal["required_inputs"])


def test_graceful_span_requires_review_not_silent_removal():
    analysis = login_adapt.analyze_legacy_login(
        _text(_document(graceful=True)))
    assert analysis["eligible"] is True
    assert any("graceful" in item for item in analysis["required_inputs"])
    assert analysis["steps"]["2"]["graceful"] is True
    assert analysis["steps"]["3"]["graceful"] is True


def test_nested_legacy_span_requires_manual_authoring():
    document = _document()
    document["services"][0]["steps"][1]["steps"] = [{
        "step": 9,
        "methods": [
            {"method": "get_by_role", "arguments": [{"role": "button"}]},
            {"method": "click"},
        ],
    }]
    analysis = login_adapt.analyze_legacy_login(_text(document))
    assert analysis["status"] == "manual"
    assert "nested login spans" in analysis["reason"]


@pytest.mark.parametrize("kind,reason", [
    ("missing", "no unambiguous click or Enter submit"),
    ("multi", "submit must contain exactly one terminal action"),
])
def test_ambiguous_submit_falls_back_to_manual(kind, reason):
    analysis = login_adapt.analyze_legacy_login(_text(_document(submit=kind)))
    assert analysis["status"] == "manual"
    assert analysis["eligible"] is False
    assert reason in analysis["reason"]


def test_otp_existing_phased_and_literal_values_fall_back_without_leaks():
    otp = _document()
    otp["services"][0]["steps"][2]["methods"][-1]["arguments"][0]["value"] = \
        "{{OTP}}"
    analysis = login_adapt.analyze_legacy_login(_text(otp))
    assert analysis["status"] == "manual"
    assert "OTP" in analysis["reason"]

    phased = login_adapt.analyze_legacy_login(_text(_phased_document()))
    assert phased["status"] == "manual"
    assert "already uses phased login" in phased["reason"]

    literal = _document()
    literal["services"][0]["steps"][2]["methods"][-1]["arguments"][0]["value"] = \
        "literal-secret"
    analysis = login_adapt.analyze_legacy_login(_text(literal))
    assert analysis["status"] == "manual"
    assert "literal credential values" in analysis["reason"]
    assert "literal-secret" not in json.dumps(analysis)


def test_nonadjacent_duplicate_and_multi_service_analysis():
    document = _document()
    steps = document["services"][0]["steps"]
    steps.insert(2, {
        "step": 9,
        "description": "Consent",
        "methods": [{"method": "get_by_role",
                     "arguments": [{"role": "button"}]},
                    {"method": "click"}],
    })
    analysis = login_adapt.analyze_legacy_login(_text(document))
    assert analysis["status"] == "manual"
    assert "not adjacent" in analysis["reason"]

    duplicate = _document()
    duplicate["services"][0]["steps"].insert(1, copy.deepcopy(
        duplicate["services"][0]["steps"][1]))
    analysis = login_adapt.analyze_legacy_login(_text(duplicate))
    assert analysis["status"] == "manual"
    assert "duplicated" in analysis["reason"]

    first = _document("svc")
    second = _document("other")
    second["services"][0]["steps"][2]["methods"][-1]["arguments"][0]["value"] = \
        "other-secret"
    multi = {"services": first["services"] + second["services"]}
    analysis = login_adapt.analyze_legacy_login(_text(multi))
    assert analysis["status"] == "manual"
    assert "ambiguous" in analysis["reason"]
    selected = login_adapt.analyze_legacy_login(_text(multi), "svc")
    assert selected["status"] == "manual"
    assert "literal credential values" in selected["reason"]
    with pytest.raises(ValueError, match="manual analysis"):
        login_adapt.build_login_adaptation_prompt(selected)
    assert "other-secret" not in json.dumps(selected)
    other = login_adapt.analyze_legacy_login(_text(multi), "other")
    assert other["status"] == "manual"
    assert "other-secret" not in json.dumps(other)


def test_manual_literal_never_calls_llm(monkeypatch):
    document = _document()
    document["services"][0]["steps"][2]["methods"][-1]["arguments"][0]["value"] = \
        "literal-secret"
    call = mock.Mock()
    monkeypatch.setattr(doctor, "call_llm", call)
    result = login_adapt.propose_login_adaptation(
        "svc", _text(document), llm_url="http://llm.local/v1",
        llm_model="model")
    assert result["ok"] is True
    assert result["status"] == "manual"
    assert result["proposal"] is None
    assert result["raw_reply"] is None
    assert "literal-secret" not in json.dumps(result)
    call.assert_not_called()


def test_literal_in_later_fill_argument_cannot_hide_behind_template():
    document = _document()
    arguments = document["services"][0]["steps"][2]["methods"][-1]["arguments"]
    arguments.append({"value": "literal-secret"})
    result = login_adapt.analyze_legacy_login(recipe_yaml.dump_recipe(document))
    assert result["status"] in {"manual", "error"}
    assert result["eligible"] is False
    assert "literal-secret" not in json.dumps(result)


def test_canned_proposal_success_and_prefix_improvement(capsys):
    text = _text(_document())
    analysis = login_adapt.analyze_legacy_login(text)
    fix = _valid_fix(analysis)
    fix["preparations"][0]["methods"][0] = {
        "method": "get_by_id", "arguments": [{"id": "username"}],
    }
    result = login_adapt.propose_login_adaptation(
        "svc", text, llm_response=json.dumps(fix))
    assert result["ok"] is True
    assert result["status"] == "proposal"
    assert result["proposal"]["fix_type"] == "login_proposal"
    assert result["proposal"]["preparations"][0]["methods"][0]["method"] == \
        "get_by_id"
    assert result["proposal"]["preparations"][0]["methods"][-1] == \
        analysis["preparations"][0]["methods"][-1]
    assert result["proposal"]["success_locator"]["evidence_state"] == "unknown"
    assert any("logged-out-absent" in item
               for item in result["proposal"]["required_inputs"])
    assert result["raw_reply"] is None
    assert capsys.readouterr().out == ""


def test_none_proposal_preserves_required_inputs():
    text = _text(_document())
    result = login_adapt.propose_login_adaptation(
        "svc", text,
        llm_response=json.dumps({
            "explanation": "A human must confirm the portal flow.",
            "fix_type": "none",
            "uncertainties": ["Portal-specific uncertainty"],
            "required_inputs": ["Human evidence"],
        }))
    assert result["ok"] is True
    assert result["status"] == "none"
    assert result["proposal"]["fix_type"] == "none"
    assert "Portal-specific uncertainty" in result["proposal"]["uncertainties"]
    assert "Human evidence" in result["proposal"]["required_inputs"]
    assert any("logged-out-absent" in item
               for item in result["proposal"]["required_inputs"])


@pytest.mark.parametrize("mutation,message", [
    (lambda fix: fix.update({"fixed_recipe": "services: []"}),
     "unknown proposal fields"),
    (lambda fix: fix["span"].update({"end_step": 99}), "span must match"),
    (lambda fix: fix["preparations"].reverse(), "step or role"),
    (lambda fix: fix["submit"].update({"kind": "terminal_fill"}),
     "submit step or kind"),
    (lambda fix: fix["success_locator"].update(
        {"evidence_state": "logged_in_visible"}), "evidence_state"),
    (lambda fix: fix["success_locator"].update(
        {"methods": [{"method": "click"}]}), "read-only probes"),
    (lambda fix: fix.update({"unexpected": True}), "unknown proposal fields"),
])
def test_invalid_proposals_are_rejected(mutation, message):
    analysis = login_adapt.analyze_legacy_login(_text(_document()))
    fix = _valid_fix(analysis)
    mutation(fix)
    with pytest.raises(ValueError, match=message):
        login_adapt._validate_proposal(fix, analysis)


def test_terminal_action_change_is_rejected():
    analysis = login_adapt.analyze_legacy_login(_text(_document()))
    fix = _valid_fix(analysis)
    fix["preparations"][0]["methods"][-1] = {"method": "click"}
    with pytest.raises(ValueError, match="terminal actions"):
        login_adapt._validate_proposal(fix, analysis)


def test_none_with_structure_is_rejected():
    analysis = login_adapt.analyze_legacy_login(_text(_document()))
    with pytest.raises(ValueError, match="cannot carry"):
        login_adapt._validate_proposal({
            "fix_type": "none",
            "span": analysis["span"],
        }, analysis)


def test_raw_reply_is_suppressed_even_when_model_leaks_a_literal():
    text = _text(_document())
    analysis = login_adapt.analyze_legacy_login(text)
    fix = _valid_fix(analysis)
    fix["preparations"][0]["methods"][-1]["arguments"][0]["value"] = \
        "literal-secret"
    result = login_adapt.propose_login_adaptation(
        "svc", text, llm_response=json.dumps(fix))
    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["raw_reply"] is None
    assert "literal-secret" not in json.dumps(result)


def test_missing_endpoint_is_usage_error_but_manual_needs_no_endpoint(monkeypatch):
    call = mock.Mock()
    monkeypatch.setattr(doctor, "call_llm", call)
    result = login_adapt.propose_login_adaptation("svc", _text(_document()))
    assert result["ok"] is False
    assert result["error_kind"] == "usage"
    manual = login_adapt.propose_login_adaptation(
        "svc", _text(_document(submit="missing")))
    assert manual["ok"] is True
    assert manual["status"] == "manual"
    call.assert_not_called()


def test_llm_call_error_is_structured(monkeypatch):
    monkeypatch.setattr(
        doctor, "call_llm",
        mock.Mock(side_effect=doctor.requests.ConnectionError("boom")))
    result = login_adapt.propose_login_adaptation(
        "svc", _text(_document()), llm_url="http://llm.local/v1",
        llm_model="model")
    assert result["ok"] is False
    assert result["error_kind"] == "llm"
    assert "LLM call failed" in result["error"]
    assert result["raw_reply"] is None
