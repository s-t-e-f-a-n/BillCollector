import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from billcollector import config, login_adapt, login_proposal, recipes

_SPEC = importlib.util.spec_from_file_location(
    "login_adapt_fixtures", Path(__file__).with_name("test_bc_login_adapt.py"))
_FIXTURES = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_FIXTURES)
_document = _FIXTURES._document
_text = _FIXTURES._text
_valid_fix = _FIXTURES._valid_fix


def _walk(steps):
    for step in steps:
        yield step
        yield from _walk(step.get("steps") or [])
        if isinstance(step.get("submit"), dict):
            yield from _walk([step["submit"]])
        for phase in step.get("phases") or []:
            yield from _walk(phase.get("steps") or [])
            if isinstance(phase.get("submit"), dict):
                yield from _walk([phase["submit"]])


def _assemble(text, service="svc", marker="role:heading:Account", evidence=None):
    analysis = login_adapt.analyze_legacy_login(text, service)
    proposal = _valid_fix(analysis)
    return login_proposal.assemble_login_proposal(
        text, service, analysis, proposal, marker=marker, evidence=evidence)


def test_click_span_builds_valid_block_and_renumbers_tail():
    legacy = _text(_document())
    result = _assemble(legacy)
    assert result["ok"] is True, result["error"]
    assert result["review_only"] is True
    ok, error, document = recipes.validate_recipe(result["new_text"])
    assert ok, error
    steps = document["services"][0]["steps"]
    assert steps[0]["step"] == 1
    login = steps[1]
    assert login["step"] == 2
    assert login["methods"][0]["method"] == "login"
    arguments = login["methods"][0]["arguments"]
    assert arguments[0]["success"] == {"role": "heading", "name": "Account"}
    assert [step["step"] for step in login["steps"]] == [3, 4]
    assert login["submit"]["step"] == 5
    assert login["submit"]["methods"][-1] == {"method": "click"}
    assert steps[2]["step"] == 6
    assert steps[2]["methods"] == [{"method": "expect_download"}]
    assert steps[2]["steps"][0]["step"] == 7
    assert [node["step"] for node in _walk(steps)] == list(range(1, 8))
    assert legacy.split("  - step: 2", 1)[0] == \
        result["new_text"].split("  - step: 2", 1)[0]
    assert "login" in result["diff"]


def test_terminal_fill_uses_password_as_submit_without_duplication():
    legacy = _text(_document(submit="terminal"))
    result = _assemble(legacy)
    assert result["ok"] is True, result["error"]
    _ok, _error, document = recipes.validate_recipe(result["new_text"])
    login = document["services"][0]["steps"][1]
    assert login["step"] == 2
    assert [step["step"] for step in login["steps"]] == [3]
    assert login["steps"][0]["methods"][-1]["arguments"] == [
        {"value": "{{USERNAME}}"}
    ]
    assert login["submit"]["step"] == 4
    assert login["submit"]["methods"][-1]["method"] == "fill"
    assert login["submit"]["methods"][-1]["arguments"] == [
        {"value": "{{PASSWORD}}"}
    ]
    assert [node["step"] for node in _walk(
        document["services"][0]["steps"])] == [1, 2, 3, 4]


def test_graceful_flags_require_confirmation_then_are_removed():
    legacy = _text(_document(graceful=True))
    rejected = _assemble(legacy)
    assert rejected["ok"] is False
    assert "graceful" in rejected["error"]
    result = _assemble(legacy, evidence={"graceful_confirmed": True})
    assert result["ok"] is True, result["error"]
    login = result["login_step"]
    assert "graceful" not in login
    assert all("graceful" not in step for step in login["steps"])
    assert "graceful" not in login["submit"]


def test_stale_span_and_noncanonical_numbering_are_rejected():
    legacy = _text(_document())
    analysis = login_adapt.analyze_legacy_login(legacy)
    proposal = _valid_fix(analysis)
    changed = legacy.replace('name: "Log in"', 'name: "Other"')
    result = login_proposal.assemble_login_proposal(
        changed, "svc", analysis, proposal, marker="role:heading:Account")
    assert result["ok"] is False
    assert "changed" in result["error"]

    noncanonical = legacy.replace("  - step: 6\n", "  - step: 7\n")
    result = _assemble(noncanonical)
    assert result["ok"] is False
    assert "canonical" in result["error"]


def test_activation_evidence_requires_two_states_and_graceful_review():
    analysis = login_adapt.analyze_legacy_login(_text(_document()))
    with pytest.raises(ValueError, match="logged-out absence"):
        login_proposal.activation_evidence(analysis, {})
    evidence = login_proposal.activation_evidence(analysis, {
        "logged_out_absent": True,
        "logged_in_unique_visible": True,
        "semantic_confirmed": True,
    })
    assert evidence["logged_out_absent"] is True
    assert evidence["logged_in_unique_visible"] is True
    assert evidence["semantic_confirmed"] is True

    graceful = login_adapt.analyze_legacy_login(_text(_document(graceful=True)))
    with pytest.raises(ValueError, match="graceful"):
        login_proposal.activation_evidence(graceful, {
            "logged_out_absent": True,
            "logged_in_unique_visible": True,
            "semantic_confirmed": True,
        })
    evidence = login_proposal.activation_evidence(graceful, {
        "logged_out_absent": True,
        "logged_in_unique_visible": True,
        "semantic_confirmed": True,
        "graceful_confirmed": True,
    })
    assert evidence["graceful_confirmed"] is True


def test_artifact_round_trip_is_proposal_only_and_hash_checked(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    active = tmp_path / "recipe-pw__svc.yaml"
    legacy = _text(_document())
    active.write_text(legacy, encoding="utf-8")
    result = _assemble(legacy)
    paths = login_proposal.write_login_proposal(
        active, result, evidence={"logged_out_absent": True},
        marker_input="role:heading:Account")
    assert active.read_text(encoding="utf-8") == legacy
    assert paths["yaml"].is_file()
    assert paths["json"].is_file()
    sidecar = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert sidecar["review_only"] is True
    assert sidecar["original_sha256"] == hashlib.sha256(
        legacy.encode()).hexdigest()
    assert sidecar["proposal_sha256"] == hashlib.sha256(
        result["new_text"].encode()).hexdigest()

    loaded = login_proposal.read_login_proposal(active, legacy)
    assert loaded["ok"] is True
    assert loaded["new_text"] == result["new_text"]
    assert loaded["marker_input"] == "role:heading:Account"
    assert loaded["evidence"] == {"logged_out_absent": True}
    assert loaded["review_only"] is True

    login_proposal.delete_login_proposal(active)
    assert not paths["yaml"].exists()
    assert not paths["json"].exists()
    assert active.read_text(encoding="utf-8") == legacy


def test_artifact_stale_and_marker_mismatch_are_rejected(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    active = tmp_path / "recipe-pw__svc.yaml"
    legacy = _text(_document())
    active.write_text(legacy, encoding="utf-8")
    result = _assemble(legacy)
    paths = login_proposal.write_login_proposal(active, result)

    active.write_text(legacy + "\n# changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="stale"):
        login_proposal.read_login_proposal(
            active, active.read_text(encoding="utf-8"))

    active.write_text(legacy, encoding="utf-8")
    sidecar = json.loads(paths["json"].read_text(encoding="utf-8"))
    sidecar["marker"] = {"role": "heading", "name": "Other"}
    paths["json"].write_text(json.dumps(sidecar), encoding="utf-8")
    with pytest.raises(ValueError, match="marker does not match"):
        login_proposal.read_login_proposal(active, legacy)


def test_artifact_write_rejects_literal_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    active = tmp_path / "recipe-pw__svc.yaml"
    legacy = _text(_document())
    active.write_text(legacy, encoding="utf-8")
    result = _assemble(legacy)
    result["document"]["services"][0]["steps"][1]["steps"][1]["methods"][-1][
        "arguments"][0]["value"] = "literal-secret"
    result["new_text"] = result["new_text"].replace(
        "{{PASSWORD}}", "literal-secret")
    with pytest.raises(ValueError, match="literal credential"):
        login_proposal.write_login_proposal(active, result)
    assert not login_proposal.proposal_paths(active)[0].exists()
    assert not login_proposal.proposal_paths(active)[1].exists()


def test_artifact_write_rejects_document_text_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    active = tmp_path / "recipe-pw__svc.yaml"
    legacy = _text(_document())
    active.write_text(legacy, encoding="utf-8")
    result = _assemble(legacy)
    result["new_text"] = result["new_text"].replace(
        "{{PASSWORD}}", "literal-secret")
    with pytest.raises(ValueError, match="does not match"):
        login_proposal.write_login_proposal(active, result)
    assert not login_proposal.proposal_paths(active)[0].exists()


def test_artifact_read_rejects_corrupt_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    active = tmp_path / "recipe-pw__svc.yaml"
    legacy = _text(_document())
    active.write_text(legacy, encoding="utf-8")
    result = _assemble(legacy)
    paths = login_proposal.write_login_proposal(active, result)
    sidecar = json.loads(paths["json"].read_text(encoding="utf-8"))
    sidecar.pop("proposal")
    paths["json"].write_text(json.dumps(sidecar), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid login adaptation artifact"):
        login_proposal.read_login_proposal(active, legacy)


def test_multi_service_assembly_changes_only_target_service():
    first = _document("svc")
    second = _document("other")
    multi = {"services": first["services"] + second["services"]}
    legacy = _text(multi)
    result = _assemble(legacy, service="other")
    assert result["ok"] is True, result["error"]
    _ok, _error, before = recipes.validate_recipe(legacy)
    _ok, _error, after = recipes.validate_recipe(result["new_text"])
    assert after["services"][0] == before["services"][0]
    assert after["services"][1] != before["services"][1]
    assert after["services"][1]["steps"][1]["methods"][0]["method"] == "login"


def test_marker_methods_must_fit_phased_success_contract():
    legacy = _text(_document())
    analysis = login_adapt.analyze_legacy_login(legacy)
    proposal = _valid_fix(analysis)
    proposal["success_locator"] = {
        "methods": [{"method": "get_by_title", "arguments": [{"text": "Account"}]}],
        "evidence_state": "unknown",
    }
    result = login_proposal.assemble_login_proposal(
        legacy, "svc", analysis, proposal)
    assert result["ok"] is False
    assert "unsupported success marker" in result["error"]
