# -*- coding: utf-8 -*-
"""Unit tests for the offline LLM recipe doctor and restricted pipeline.

Prompt building (text-only), LLM reply parsing (fence/prose
tolerance), surgical step replacement in raw recipe text, restricted
locator replacement and graceful insertion, nested download-wrapper
preservation, pause-context loading, and the full dry-run/apply path
with canned LLM replies against an embedded legacy buhl recipe.

The baseline is embedded (hermetic): the live buhl recipe has moved
on (C7 phased-login conversion), so the doctor tests pin the legacy
document they were written against.
"""

import base64
import copy
import http.server
import json
import os
import socket
import ssl
import sys
import threading
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import cli, config, doctor, recipes  # noqa: E402
from billcollector.db import Database  # noqa: E402

# The legacy buhl recipe as it carried the doctor's step-5 fix (key,
# not value); the tests run against the pre-fix baseline so the
# canned fix still produces a diff.
BUHL_FIXED = """\
$schema: recipe-pw-schema.yaml
services:
- serviceName: buhl
  description: ''
  steps:
  - step: 1
    description: ''
    methods:
    - method: goto
      arguments:
      - url: "https://www.buhl.de/mein-buhlkonto/?buhlparam=1010101"
  - step: 2
    description: ''
    graceful: true
    methods:
    - method: get_by_label
      arguments:
      - text: "Nur technisch notwendige"
    - method: click
  - step: 3
    description: ''
    methods:
    - method: get_by_role
      arguments:
      - role: "textbox"
      - name: "E-Mail-Adresse"
    - method: click
  - step: 4
    description: ''
    methods:
    - method: get_by_role
      arguments:
      - role: "textbox"
      - name: "E-Mail-Adresse"
    - method: fill
      arguments:
      - value: "{{USERNAME}}"
  - step: 5
    description: ''
    methods:
    - method: get_by_role
      arguments:
      - role: "textbox"
      - name: "E-Mail-Adresse"
    - method: press
      arguments:
      - key: "Tab"
  - step: 6
    description: ''
    methods:
    - method: get_by_role
      arguments:
      - role: "textbox"
      - name: "Passwort"
    - method: fill
      arguments:
      - value: "{{PASSWORD}}"
  - step: 7
    description: ''
    methods:
    - method: get_by_role
      arguments:
      - role: "button"
      - name: "Anmelden"
    - method: click
  - step: 8
    description: ''
    methods:
    - method: goto
      arguments:
      - url: "https://www.buhl.de/kundencenter/dokumente"
  - step: 9
    description: ''
    methods:
    - method: expect_download
    steps:
    - step: 10
      description: ''
      methods:
      - method: get_by_label
        arguments:
        - text: "WISO Steuer 2025 herunterladen"
      - method: click
  - step: 11
    description: ''
    methods:
    - method: close
"""
BUHL_TEXT = BUHL_FIXED.replace('      - key: "Tab"', '      - value: "Tab"')

BUHL_FIX = {
    "explanation": "press() takes key, not value.",
    "fix_type": "step",
    "step_number": 5,
    "confidence": "high",
    "fixed_step": {
        "step": 5,
        "description": "",
        "methods": [
            {"method": "get_by_role",
             "arguments": [{"role": "textbox"},
                           {"name": "E-Mail-Adresse"}]},
            {"method": "press", "arguments": [{"key": "Tab"}]},
        ],
    },
}

BUHL_VALID_TEXT = BUHL_FIXED
BUHL_VALID_FIX = copy.deepcopy(BUHL_FIX)
BUHL_VALID_FIX["explanation"] = "Update the failed locator."
BUHL_VALID_FIX["fixed_step"]["methods"][0]["arguments"][1]["name"] = \
    "E-Mail Adresse"


def _pause_file(tmp_path):
    pause = {
        "reason": "step_failed",
        "step_number": 5,
        "error": {"error": [{"method": "press", "category": "other"}]},
        "url": "https://www.buhl.de/mein-buhlkonto/",
        "page_title": "Mein BuhlKonto",
        "step": {"locators": [], "actions": []},
        "elements": [],
        "page_text": "login page",
    }
    path = tmp_path / "buhl_pause.json"
    path.write_text(json.dumps(pause))
    return path


def _canned(tmp_path, fix):
    path = tmp_path / "reply.json"
    path.write_text("```json\n" + json.dumps(fix) + "\n```")
    return path


def _buhl_recipe_dir(tmp_path, monkeypatch):
    # The live buhl recipe no longer ships (Recipe Library W8 slimming),
    # so every orchestrator test pins the embedded baseline in a
    # hermetic recipe dir instead of reading the real one.
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir()
    (recipe_dir / "recipe-pw__buhl.yaml").write_text(BUHL_VALID_TEXT)
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    return recipe_dir


# --- step replacement in raw text -------------------------------------

def test_replace_step_minimal_diff():
    new_text = doctor.replace_step_in_text(BUHL_TEXT, 5,
                                           BUHL_FIX["fixed_step"])
    assert new_text is not None
    old = BUHL_TEXT.splitlines()
    new = new_text.splitlines()
    assert len(old) == len(new)
    changed = [i for i, (a, b) in enumerate(zip(old, new)) if a != b]
    assert len(changed) == 1
    assert old[changed[0]] == '      - value: "Tab"'
    assert new[changed[0]] == '      - key: "Tab"'
    ok, error, _data = recipes.validate_recipe(new_text)
    assert ok, error


def test_replace_step_rejections():
    assert doctor.replace_step_in_text(BUHL_TEXT, 99,
                                       BUHL_FIX["fixed_step"]) is None
    # 10 is a nested expect_download step: never a repair target
    assert doctor.replace_step_in_text(BUHL_TEXT, 10,
                                       BUHL_FIX["fixed_step"]) is None
    mismatch = dict(BUHL_FIX["fixed_step"], step=6)
    assert doctor.replace_step_in_text(BUHL_TEXT, 5, mismatch) is None
    assert doctor.replace_step_in_text(BUHL_TEXT, 5, {"step": 5}) is None
    assert doctor.replace_step_in_text(
        BUHL_TEXT, 5, {"step": 5, "methods": "nope"}) is None


def test_replace_step_missing_number_injected():
    step = {k: v for k, v in BUHL_FIX["fixed_step"].items()
            if k != "step"}
    new_text = doctor.replace_step_in_text(BUHL_TEXT, 5, step)
    assert new_text is not None
    assert "  - step: 5" in new_text


def test_replace_step_graceful_roundtrip():
    step = {
        "step": 2,
        "description": "",
        "graceful": True,
        "methods": [
            {"method": "get_by_label",
             "arguments": [{"text": "Nur technisch notwendige"}]},
            {"method": "click"},
        ],
    }
    new_text = doctor.replace_step_in_text(BUHL_FIXED, 2, step)
    assert new_text is not None
    lines = new_text.splitlines()
    idx = lines.index("  - step: 2")
    assert lines[idx + 1] == "    description: ''"
    assert lines[idx + 2] == "    graceful: true"
    ok, error, _data = recipes.validate_recipe(new_text)
    assert ok, error


def test_replace_step_force_argument_roundtrip():
    step = {
        "step": 2,
        "description": "",
        "graceful": True,
        "methods": [
            {"method": "get_by_label",
             "arguments": [{"text": "Nur technisch notwendige"}]},
            {"method": "click", "arguments": [{"force": True}]},
        ],
    }
    new_text = doctor.replace_step_in_text(BUHL_FIXED, 2, step)
    assert new_text is not None
    old = BUHL_FIXED.splitlines()
    new = new_text.splitlines()
    idx = new.index("  - step: 2")
    assert new[idx + 7] == "    - method: click"
    assert new[idx + 8] == "      arguments:"
    assert new[idx + 9] == "      - force: true"
    assert new[idx + 10] == "  - step: 3"
    # minimal diff: exactly the two argument lines inserted, nothing else
    assert new[:idx + 8] == old[:idx + 8]
    assert new[idx + 10:] == old[idx + 8:]
    assert len(new) == len(old) + 2
    ok, error, _data = recipes.validate_recipe(new_text)
    assert ok, error


# --- LLM reply parsing --------------------------------------------------

def test_parse_llm_response_variants():
    assert doctor.parse_llm_response('{"fix_type": "step"}') == {
        "fix_type": "step"}
    fenced = '```json\n{"fix_type": "step", "note": "a{b}"}\n```'
    assert doctor.parse_llm_response(fenced)["note"] == "a{b}"
    prose = 'Here you go: {"fix_type": "none"} Hope that helps!'
    assert doctor.parse_llm_response(prose)["fix_type"] == "none"
    with pytest.raises(ValueError):
        doctor.parse_llm_response("no json here")
    with pytest.raises(ValueError):
        doctor.parse_llm_response('{"fix_type": "step"')


# --- prompt building ----------------------------------------------------

def test_build_prompt_text_only():
    pause = {
        "step_number": 5,
        "error": {"error": [{"method": "press", "category": "other"}]},
        "url": "https://www.buhl.de/mein-buhlkonto/",
        "page_title": "Mein BuhlKonto",
        "step": {"locators": [], "actions": []},
        "elements": [
            {"n": 1, "role": "textbox", "name": "E-Mail-Adresse",
             "rect": {"x": 441, "y": 225, "w": 383, "h": 56},
             "locator": {"locatorType": "get_by_role",
                         "arguments": {"role": "textbox",
                                       "name": "E-Mail-Adresse"}}},
            {"n": 2, "role": "button", "name": "HiddenThing",
             "rect": {"x": 0, "y": 0, "w": 0, "h": 0},
             "locator": {"locatorType": "get_by_role",
                         "arguments": {"role": "button",
                                       "name": "HiddenThing"}}},
        ],
        "page_text": "x" * 20000,
    }
    system, user = doctor.build_prompt("buhl", pause, BUHL_TEXT)
    assert "SERVICE: buhl" in user
    assert "E-Mail-Adresse" in user
    assert "HiddenThing" not in user  # hidden elements are excluded
    assert "base64" not in system + user
    assert "fix_type" in system
    assert len(user) < 30000  # page text truncated


def test_build_prompt_force_guidance():
    pause = {
        "step_number": 3,
        "error": {},
        "url": "https://example.com",
        "page_title": "t",
        "step": {"locators": [], "actions": []},
        "elements": [],
        "page_text": "",
    }
    system, _user = doctor.build_prompt("svc", pause, BUHL_TEXT)
    assert "force: true" in system
    assert "actionability" in system
    assert "dismiss" in system  # prefer a graceful banner dismiss
    assert "hit testing" in system  # force does not click through overlays


# --- pause context loading ----------------------------------------------

def test_load_pause_context_file_and_dir(tmp_path):
    pause = {"step": {}, "step_number": 1, "error": {}}
    (tmp_path / "svc_pause.json").write_text(json.dumps(pause))
    ok, _err, ctx = doctor.load_pause_context(
        pause=str(tmp_path / "svc_pause.json"))
    assert ok and ctx["step_number"] == 1
    ok, _err, ctx = doctor.load_pause_context(pause=str(tmp_path))
    assert ok and ctx == pause


def test_load_pause_context_errors(tmp_path):
    (tmp_path / "bad_pause.json").write_text("{}")
    ok, err, _ctx = doctor.load_pause_context(
        pause=str(tmp_path / "bad_pause.json"))
    assert not ok and "step" in err
    ok, err, _ctx = doctor.load_pause_context(
        pause=str(tmp_path / "missing.json"))
    assert not ok and "cannot read" in err
    ok, err, _ctx = doctor.load_pause_context()
    assert not ok


def test_load_pause_context_from_db(tmp_path, monkeypatch):
    db = Database(path=tmp_path / "bc.db")
    db.conn.execute(
        "INSERT INTO Run (id, task_id, result) VALUES (?, ?, 'paused')",
        (1, 1))
    db.conn.commit()
    ctx = {"step": {}, "step_number": 2, "error": {}}
    db.conn.execute(
        "UPDATE Run SET pause_context = ? WHERE id = 1",
        (json.dumps(ctx),))
    db.conn.commit()
    ok, _err, got = doctor.load_pause_context(from_run=1, db=db)
    assert ok and got == ctx
    ok, err, _got = doctor.load_pause_context(from_run=99, db=db)
    assert not ok


# --- orchestrator: dry run / apply / error paths -------------------------

def test_run_doctor_dry_run(tmp_path, monkeypatch, capsys):
    recipe_dir = _buhl_recipe_dir(tmp_path, monkeypatch)
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           llm_response=str(_canned(tmp_path, BUHL_VALID_FIX)))
    out = capsys.readouterr().out
    assert rc == 0
    assert '- name: "E-Mail Adresse"' in out
    assert "dry run" in out
    assert (recipe_dir / "recipe-pw__buhl.yaml").read_text(
        encoding="utf-8") == BUHL_VALID_TEXT


def test_run_doctor_apply(tmp_path, monkeypatch, capsys):
    recipe_dir = _buhl_recipe_dir(tmp_path, monkeypatch)
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           llm_response=str(_canned(tmp_path, BUHL_VALID_FIX)),
                           apply=True)
    out = capsys.readouterr().out
    assert rc == 0
    assert "saved" in out
    new = (recipe_dir / "recipe-pw__buhl.yaml").read_text(encoding="utf-8")
    assert '- name: "E-Mail Adresse"' in new
    ok, error, _data = recipes.validate_recipe(new)
    assert ok, error


def test_run_doctor_out_file(tmp_path, monkeypatch):
    recipe_dir = _buhl_recipe_dir(tmp_path, monkeypatch)
    out_file = tmp_path / "proposed.yaml"
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           llm_response=str(_canned(tmp_path, BUHL_VALID_FIX)),
                           out=str(out_file))
    assert rc == 0
    assert '- name: "E-Mail Adresse"' in out_file.read_text(encoding="utf-8")
    assert (recipe_dir / "recipe-pw__buhl.yaml").read_text(
        encoding="utf-8") == BUHL_VALID_TEXT


def test_run_doctor_no_in_place_fix(tmp_path, monkeypatch, capsys):
    _buhl_recipe_dir(tmp_path, monkeypatch)
    fix = {"explanation": "portal flow changed", "fix_type": "none"}
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           llm_response=str(_canned(tmp_path, fix)))
    assert rc == 1
    assert "no in-place fix" in capsys.readouterr().out


def test_run_doctor_no_endpoint(tmp_path, monkeypatch):
    _buhl_recipe_dir(tmp_path, monkeypatch)
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           llm_url="", llm_model="")
    assert rc == 2


def test_run_doctor_invalid_proposal(tmp_path, monkeypatch, capsys):
    _buhl_recipe_dir(tmp_path, monkeypatch)
    bad = {"explanation": "x", "fix_type": "recipe",
           "fixed_recipe": "services: [unclosed"}
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           llm_response=str(_canned(tmp_path, bad)))
    assert rc == 2
    assert "validation" in capsys.readouterr().out


def test_run_doctor_bad_reply(tmp_path, monkeypatch, capsys):
    _buhl_recipe_dir(tmp_path, monkeypatch)
    path = tmp_path / "reply.txt"
    path.write_text("I cannot help with that.")
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           llm_response=str(path))
    assert rc == 2
    assert "parse" in capsys.readouterr().out


def test_run_doctor_prompt_file(tmp_path, monkeypatch):
    _buhl_recipe_dir(tmp_path, monkeypatch)
    prompt = tmp_path / "prompt.txt"
    rc = doctor.run_doctor("buhl", pause=str(_pause_file(tmp_path)),
                           prompt_file=str(prompt))
    assert rc == 0
    text = prompt.read_text(encoding="utf-8")
    assert "# SYSTEM PROMPT" in text
    assert "# USER PROMPT" in text
    assert "SERVICE: buhl" in text


def test_run_doctor_missing_recipe(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "RECIPE_DIR", tmp_path)
    rc = doctor.run_doctor("ghost", pause=str(_pause_file(tmp_path)))
    assert rc == 3


def test_build_prompt_vocabulary_includes_get_by_id_and_filter():
    pause = {"step": {}, "elements": [], "page_text": "", "error": {}}
    system, _user = doctor.build_prompt("buhl", pause, BUHL_TEXT)
    assert "get_by_id" in system
    assert "filter" in system


def test_build_prompt_renders_methods_chain_locator():
    chain_loc = {"methods": [
        {"method": "get_by_role",
         "arguments": [{"role": "link"}, {"name": "PDF"}, {"exact": True}]},
        {"method": "filter", "arguments": [{"has_text": "Rechnung Juli"}]},
        {"method": "first"},
    ]}
    summary = doctor._format_locator_summary(chain_loc)
    assert summary == (
        "get_by_role(role='link', name='PDF', exact=True) "
        "|> filter(has_text='Rechnung Juli') |> first"
    )
    pause_with_chain = {
        "step": {}, "page_text": "", "error": {},
        "elements": [{
            "n": 1, "role": "link", "name": "PDF",
            "rect": {"x": 10, "y": 20, "w": 50, "h": 18},
            "locator": chain_loc,
        }],
    }
    _system, user = doctor.build_prompt("buhl", pause_with_chain, BUHL_TEXT)
    assert summary in user


def _pause_context(reason="step_failed", number=5):
    return {
        "reason": reason,
        "step_number": number,
        "step": {},
        "error": {},
        "elements": [],
        "page_text": "",
    }


def _insert_fix(number=5):
    return {
        "explanation": "Dismiss the covering banner.",
        "fix_type": "insert",
        "insert_before": number,
        "fixed_step": {
            "step": number,
            "description": "Dismiss banner",
            "graceful": True,
            "methods": [
                {"method": "get_by_role",
                 "arguments": [{"role": "button"}, {"name": "Accept"}]},
                {"method": "click"},
            ],
        },
    }


def test_propose_fix_structured_result_without_printing(capsys):
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(BUHL_VALID_FIX))
    assert result["ok"] is True
    assert result["fix_type"] == "step"
    assert result["error"] is None
    assert result["new_text"] != BUHL_VALID_TEXT
    assert 'E-Mail Adresse' in result["diff"]
    assert capsys.readouterr().out == ""
    ok, error, _data = recipes.validate_recipe(result["new_text"])
    assert ok, error


def test_insert_step_minimal_diff_and_tail_renumber():
    new_text = doctor.insert_step_in_text(
        BUHL_VALID_TEXT, 5, _insert_fix()["fixed_step"])
    assert new_text is not None
    old_lines = BUHL_VALID_TEXT.splitlines()
    new_lines = new_text.splitlines()
    anchor = old_lines.index("  - step: 5")
    assert new_lines[:anchor] == old_lines[:anchor]
    ok, error, data = recipes.validate_recipe(new_text)
    assert ok, error
    steps = data["services"][0]["steps"]
    assert [node["step"] for node in doctor._step_nodes(steps)] == \
        list(range(1, 13))
    assert steps[4]["description"] == "Dismiss banner"
    assert steps[4]["graceful"] is True
    assert steps[4]["methods"][-1] == {"method": "click"}
    assert steps[5]["step"] == 6
    assert steps[9]["step"] == 10
    assert steps[9]["methods"] == [{"method": "expect_download"}]
    assert steps[9]["steps"][0]["step"] == 11
    assert steps[10]["step"] == 12


def test_insert_rejections():
    fixed = _insert_fix()["fixed_step"]
    assert doctor.insert_step_in_text(BUHL_VALID_TEXT, None, fixed) is None
    assert doctor.insert_step_in_text(
        BUHL_VALID_TEXT, 5, fixed, reason="download_failed") is None
    non_graceful = copy.deepcopy(fixed)
    non_graceful["graceful"] = False
    assert doctor.insert_step_in_text(
        BUHL_VALID_TEXT, 5, non_graceful) is None
    wrong_action = copy.deepcopy(fixed)
    wrong_action["methods"][-1] = {"method": "fill", "arguments": [{"value": "x"}]}
    assert doctor.insert_step_in_text(
        BUHL_VALID_TEXT, 5, wrong_action) is None
    forced = copy.deepcopy(fixed)
    forced["methods"][-1] = {"method": "click", "arguments": [{"force": True}]}
    assert doctor.insert_step_in_text(BUHL_VALID_TEXT, 5, forced) is None
    nested = copy.deepcopy(fixed)
    nested["steps"] = []
    assert doctor.insert_step_in_text(BUHL_VALID_TEXT, 5, nested) is None
    missing = _insert_fix(99)["fixed_step"]
    assert doctor.insert_step_in_text(BUHL_VALID_TEXT, 99, missing) is None


def test_insert_position_must_match_pause():
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(number=5),
        llm_response=json.dumps(_insert_fix(6)))
    assert result["ok"] is False
    assert "insert_before" in result["error"]


def test_download_nested_replacement_preserves_wrapper():
    fixed = {
        "step": 10,
        "description": "",
        "methods": [
            {"method": "get_by_label", "arguments": [{"text": "New download"}]},
            {"method": "click"},
        ],
    }
    reply = {
        "explanation": "Update the nested download locator.",
        "fix_type": "step",
        "step_number": 9,
        "fixed_step": fixed,
    }
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context("download_failed", 9),
        llm_response=json.dumps(reply))
    assert result["ok"] is True, result["error"]
    ok, error, data = recipes.validate_recipe(result["new_text"])
    assert ok, error
    wrapper = data["services"][0]["steps"][8]
    assert wrapper["step"] == 9
    assert wrapper["methods"] == [{"method": "expect_download"}]
    child = wrapper["steps"][0]
    assert child["step"] == 10
    assert child["methods"][0]["arguments"] == [{"text": "New download"}]
    assert child["methods"][-1] == {"method": "click"}


def test_download_insert_and_action_changes_are_rejected():
    download_pause = _pause_context("download_failed", 9)
    inserted = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, download_pause,
        llm_response=json.dumps(_insert_fix(9)))
    assert inserted["ok"] is False
    assert "step_failed" in inserted["error"]
    changed_action = copy.deepcopy(BUHL_VALID_FIX)
    changed_action["step_number"] = 9
    changed_action["fixed_step"] = {
        "step": 10,
        "description": "",
        "methods": [
            {"method": "get_by_label", "arguments": [{"text": "Download"}]},
            {"method": "fill", "arguments": [{"value": "x"}]},
        ],
    }
    replaced = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, download_pause,
        llm_response=json.dumps(changed_action))
    assert replaced["ok"] is False
    assert "trailing action" in replaced["error"]


def test_restricted_step_rejects_action_prefix_and_position_changes():
    action = copy.deepcopy(BUHL_VALID_FIX)
    action["fixed_step"]["methods"][-1] = {"method": "click"}
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(action))
    assert result["ok"] is False
    assert "trailing action" in result["error"]
    prefix = copy.deepcopy(BUHL_VALID_FIX)
    prefix["fixed_step"]["methods"][0] = {"method": "evaluate"}
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(prefix))
    assert result["ok"] is False
    assert "allowlist" in result["error"]
    position = copy.deepcopy(BUHL_VALID_FIX)
    position["step_number"] = 6
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(position))
    assert result["ok"] is False
    assert "step_number" in result["error"]


def test_noncanonical_insert_numbering_is_rejected():
    noncanonical = BUHL_VALID_TEXT.replace("  - step: 11\n", "  - step: 12\n")
    result = doctor.propose_fix(
        "buhl", noncanonical, _pause_context(),
        llm_response=json.dumps(_insert_fix()))
    assert result["ok"] is False
    assert "canonical" in result["error"]


def test_prompt_contains_restricted_insert_and_download_contract():
    system, user = doctor.build_prompt(
        "buhl", _pause_context("download_failed", 9), BUHL_VALID_TEXT)
    assert '"insert"' in system
    assert "full-recipe" in system.lower() or "full-recipe" in system
    assert "download_failed" in system
    assert "PAUSE STEP NUMBER: 9" in user
    assert "REPAIR TARGET STEP NUMBER: 10" in user


def test_run_doctor_insert_dry_run(tmp_path, monkeypatch, capsys):
    recipe_dir = _buhl_recipe_dir(tmp_path, monkeypatch)
    rc = doctor.run_doctor(
        "buhl", pause=str(_pause_file(tmp_path)),
        llm_response=str(_canned(tmp_path, _insert_fix())))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "graceful: true" in out
    assert "dry run" in out
    assert (recipe_dir / "recipe-pw__buhl.yaml").read_text(
        encoding="utf-8") == BUHL_VALID_TEXT


def test_unknown_and_irrelevant_proposal_fields_are_rejected():
    unknown = copy.deepcopy(BUHL_VALID_FIX)
    unknown["unexpected"] = True
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(unknown))
    assert result["ok"] is False
    assert "unknown proposal fields" in result["error"]
    irrelevant = copy.deepcopy(BUHL_VALID_FIX)
    irrelevant["insert_before"] = 5
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(irrelevant))
    assert result["ok"] is False
    assert "insert_before" in result["error"]


def test_single_service_alias_and_noop_rejection():
    aliased = doctor.propose_fix(
        "alias", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(BUHL_VALID_FIX))
    assert aliased["ok"] is True, aliased["error"]
    _ok, _error, data = recipes.validate_recipe(BUHL_VALID_TEXT)
    noop = copy.deepcopy(BUHL_VALID_FIX)
    noop["fixed_step"] = copy.deepcopy(data["services"][0]["steps"][4])
    result = doctor.propose_fix(
        "buhl", BUHL_VALID_TEXT, _pause_context(),
        llm_response=json.dumps(noop))
    assert result["ok"] is False
    assert "does not change" in result["error"]


def _multi_service_text():
    other = BUHL_VALID_TEXT.replace("serviceName: buhl", "serviceName: other", 1)
    header, first_services = BUHL_VALID_TEXT.split("services:\n", 1)
    _other_header, other_services = other.split("services:\n", 1)
    return header + "services:\n" + first_services + "\n" + other_services


def test_multi_service_replacement_changes_only_target_service():
    result = doctor.propose_fix(
        "other", _multi_service_text(), _pause_context(),
        llm_response=json.dumps(BUHL_VALID_FIX))
    assert result["ok"] is True, result["error"]
    _ok, _error, data = recipes.validate_recipe(result["new_text"])
    first = data["services"][0]["steps"][4]["methods"][0]["arguments"][1]
    second = data["services"][1]["steps"][4]["methods"][0]["arguments"][1]
    assert first == {"name": "E-Mail-Adresse"}
    assert second == {"name": "E-Mail Adresse"}


def test_multi_service_insert_renumbers_only_target_service():
    original = _multi_service_text()
    _ok, _error, before = recipes.validate_recipe(original)
    result = doctor.propose_fix(
        "other", original, _pause_context(),
        llm_response=json.dumps(_insert_fix()))
    assert result["ok"] is True, result["error"]
    _ok, _error, after = recipes.validate_recipe(result["new_text"])
    first_before = [node["step"] for node in doctor._step_nodes(
        before["services"][0]["steps"])]
    first_after = [node["step"] for node in doctor._step_nodes(
        after["services"][0]["steps"])]
    second_after = [node["step"] for node in doctor._step_nodes(
        after["services"][1]["steps"])]
    assert first_after == first_before
    assert second_after == list(range(1, 13))


def test_resolve_llm_api_key_environment(monkeypatch):
    monkeypatch.setenv("BC_LLM_API_KEY", "environment-key")
    assert doctor.resolve_llm_api_key(None, "environment") == "environment-key"
    monkeypatch.delenv("BC_LLM_API_KEY")
    assert doctor.resolve_llm_api_key(None, "environment") is None


def test_resolve_llm_api_key_vault_exports_effective_url(monkeypatch):
    db = mock.Mock()
    monkeypatch.setattr(doctor.config, "vault_settings",
                        lambda _db: ("http://vault.local:6100", "vault-host"))
    fetch = mock.Mock(return_value="vault-key")
    monkeypatch.setattr(doctor.vault, "fetch_llm_api_key", fetch)
    monkeypatch.delenv("BW_API_URL", raising=False)
    monkeypatch.delenv("BW_API_HOST", raising=False)
    assert doctor.resolve_llm_api_key(db, "vault") == "vault-key"
    fetch.assert_called_once_with("http://vault.local:6100")
    assert os.environ["BW_API_URL"] == "http://vault.local:6100"
    assert os.environ["BW_API_HOST"] == "vault-host"


def test_vault_failure_never_falls_back_to_environment(monkeypatch):
    monkeypatch.setenv("BC_LLM_API_KEY", "environment-key")
    monkeypatch.setattr(doctor.config, "vault_settings",
                        lambda _db: ("http://vault.local:6100", ""))
    monkeypatch.setattr(
        doctor.vault, "fetch_llm_api_key",
        mock.Mock(side_effect=doctor.vault.VaultAPIError("locked")))
    with pytest.raises(doctor.LLMKeyError, match="locked"):
        doctor.resolve_llm_api_key(mock.Mock(), "vault")
    monkeypatch.setattr(doctor.config, "vault_settings", lambda _db: ("", ""))
    with pytest.raises(doctor.LLMKeyError, match="URL is not set"):
        doctor.resolve_llm_api_key(mock.Mock(), "vault")
    with pytest.raises(doctor.LLMKeyError, match="environment or vault"):
        doctor.resolve_llm_api_key(mock.Mock(), "other")


def _run_cli_doctor(monkeypatch, argv, settings):
    db = mock.Mock()
    monkeypatch.setattr(cli.config, "load_env", lambda: None)
    monkeypatch.setattr(cli.config, "ensure_dirs", lambda: None)
    monkeypatch.setattr(cli, "Database", lambda: db)

    def effective_settings(_db, **overrides):
        merged = dict(settings)
        merged.update({key: value for key, value in overrides.items()
                       if value is not None})
        if bool(merged["url"]) != bool(merged["model"]):
            raise ValueError("llm_url and llm_model must be set together")
        return merged
    monkeypatch.setattr(cli.config, "llm_settings", effective_settings)
    run = mock.Mock(return_value=0)
    resolve = mock.Mock(return_value="resolved-key")
    monkeypatch.setattr(doctor, "run_doctor", run)
    monkeypatch.setattr(doctor, "resolve_llm_api_key", resolve)
    rc = cli.main(argv)
    return rc, run, resolve, db


def test_cli_doctor_uses_settings_and_resolved_key(monkeypatch):
    settings = {
        "url": "http://settings-llm:11434/v1",
        "model": "settings-model",
        "timeout": 42,
        "key_source": "vault",
        "vision": False,
    }
    rc, run, resolve, db = _run_cli_doctor(
        monkeypatch, ["doctor", "buhl"], settings)
    assert rc == 0
    kwargs = run.call_args.kwargs
    assert kwargs["llm_url"] == settings["url"]
    assert kwargs["llm_model"] == settings["model"]
    assert kwargs["timeout"] == 42
    assert kwargs["llm_api_key"] == "resolved-key"
    resolve.assert_called_once_with(db, "vault")


def test_cli_explicit_flags_win_including_empty_key(monkeypatch):
    settings = {
        "url": "http://settings-llm:11434/v1",
        "model": "",
        "timeout": 42,
        "key_source": "vault",
        "vision": False,
    }
    rc, run, resolve, _db = _run_cli_doctor(monkeypatch, [
        "doctor", "buhl",
        "--llm-url", "http://flag-llm:11434/v1",
        "--llm-model", "flag-model",
        "--llm-api-key", "",
        "--timeout", "9",
    ], settings)
    assert rc == 0
    kwargs = run.call_args.kwargs
    assert kwargs["llm_url"] == "http://flag-llm:11434/v1"
    assert kwargs["llm_model"] == "flag-model"
    assert kwargs["llm_api_key"] == ""
    assert kwargs["timeout"] == 9
    resolve.assert_not_called()


def test_cli_offline_modes_do_not_resolve_a_key(monkeypatch, tmp_path):
    settings = {
        "url": "http://settings-llm:11434/v1",
        "model": "settings-model",
        "timeout": 42,
        "key_source": "vault",
        "vision": False,
    }
    for option, name in (("--prompt-file", "prompt.txt"),
                         ("--llm-response", "reply.json")):
        with monkeypatch.context() as context:
            rc, run, resolve, _db = _run_cli_doctor(context, [
                "doctor", "buhl", option, str(tmp_path / name),
            ], settings)
            assert rc == 0
            assert run.call_args.kwargs["llm_api_key"] is None
            resolve.assert_not_called()


def test_cli_invalid_settings_return_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(cli.config, "load_env", lambda: None)
    monkeypatch.setattr(cli.config, "ensure_dirs", lambda: None)
    monkeypatch.setattr(cli, "Database", lambda: mock.Mock())
    monkeypatch.setattr(cli.config, "llm_settings",
                        mock.Mock(side_effect=ValueError("bad settings")))
    run = mock.Mock()
    monkeypatch.setattr(doctor, "run_doctor", run)
    assert cli.main(["doctor", "buhl"]) == 2
    assert "doctor: bad settings" in capsys.readouterr().err
    run.assert_not_called()


def test_vision_endpoint_allows_only_exact_local_networks():
    for url in (
        "http://127.0.0.1:8000/v1",
        "http://192.168.1.20:8000/v1",
        "http://10.0.0.2:8000/v1",
        "http://172.16.0.2:8000/v1",
        "http://[::1]:8000/v1",
        "http://[fc00::1]:8000/v1",
    ):
        doctor.validate_vision_endpoint(url)
    assert doctor._vision_targets("http://[::1]:8000/v1")[0][
        "host_header"] == "[::1]:8000"
    assert doctor._vision_targets("http://[::1]/v1")[0][
        "host_header"] == "[::1]"
    for url in (
        "http://8.8.8.8/v1",
        "http://100.64.0.1/v1",
        "http://169.254.169.254/v1",
        "http://[fe80::1]/v1",
        "ftp://127.0.0.1/v1",
        "http://user:pass@127.0.0.1/v1",
    ):
        with pytest.raises(ValueError):
            doctor.validate_vision_endpoint(url)


def test_vision_endpoint_rejects_mixed_dns_answers(monkeypatch):
    def answers(host, port, *, type):
        return [
            (socket.AF_INET, 0, 0, "", ("127.0.0.1", port)),
            (socket.AF_INET, 0, 0, "", ("8.8.8.8", port)),
        ]

    monkeypatch.setattr(doctor.socket, "getaddrinfo", answers)
    with pytest.raises(ValueError, match="local/LAN"):
        doctor.validate_vision_endpoint("http://llm.local/v1")


def test_vision_image_url_validates_pause_data():
    encoded = base64.b64encode(b"png").decode()
    assert doctor.vision_image_url({
        "screenshot": {"data": encoded},
    }) == f"data:image/png;base64,{encoded}"
    assert doctor.vision_image_url({"screenshot": {}}) is None
    with pytest.raises(ValueError, match="base64"):
        doctor.vision_image_url({"screenshot": {"data": "not base64!"}})
    with pytest.raises(ValueError, match="media type"):
        doctor.vision_image_url({
            "screenshot": {"data": encoded, "mime": "text/plain"},
        })


def test_call_llm_multimodal_uses_validated_vision_transport(monkeypatch):
    image_url = "data:image/png;base64," + base64.b64encode(b"png").decode()
    response = mock.Mock()
    response.json.return_value = {
        "choices": [{"message": {"content": "ok"}}],
    }
    post = mock.Mock(return_value=response)
    text_post = mock.Mock(side_effect=AssertionError("text transport used"))
    monkeypatch.setattr(doctor, "_post_vision_json", post)
    monkeypatch.setattr(doctor.requests, "post", text_post)
    result = doctor.call_llm(
        "http://127.0.0.1:9999/v1", "model", "system", "user",
        api_key="secret", timeout=7, image_url=image_url)
    assert result == "ok"
    url, payload, headers, timeout = post.call_args.args
    assert url.endswith("/chat/completions")
    assert timeout == 7
    assert headers["Authorization"] == "Bearer secret"
    content = payload["messages"][1]["content"]
    assert content[0] == {"type": "text", "text": "user"}
    assert content[1] == {
        "type": "image_url", "image_url": {"url": image_url},
    }
    text_post.assert_not_called()


def test_call_llm_rejects_invalid_image_before_transport(monkeypatch):
    post = mock.Mock()
    monkeypatch.setattr(doctor, "_post_vision_json", post)
    with pytest.raises(ValueError, match="data:image"):
        doctor.call_llm(
            "http://127.0.0.1:9999/v1", "model", "system", "user",
            image_url="https://example.com/image.png")
    with pytest.raises(ValueError, match="base64"):
        doctor.call_llm(
            "http://127.0.0.1:9999/v1", "model", "system", "user",
            image_url="data:image/png;base64,not-base64!")
    post.assert_not_called()


def test_vision_http_transport_pins_loopback_and_ignores_proxy(monkeypatch):
    captured = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers["Content-Length"])
            captured["body"] = self.rfile.read(length)
            captured["host"] = self.headers["Host"]
            captured["authorization"] = self.headers.get("Authorization")
            payload = json.dumps({
                "choices": [{"message": {"content": "ok"}}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
        port = server.server_address[1]
        image_url = "data:image/png;base64," + base64.b64encode(b"png").decode()
        result = doctor.call_llm(
            f"http://127.0.0.1:{port}/v1", "model", "system", "user",
            api_key="secret", timeout=5, image_url=image_url)
        assert result == "ok"
        assert captured["host"] == f"127.0.0.1:{port}"
        assert captured["authorization"] == "Bearer secret"
        payload = json.loads(captured["body"])
        assert payload["messages"][1]["content"][1]["image_url"]["url"] == image_url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_vision_redirect_is_refused_without_retry(monkeypatch):
    raw = mock.Mock(status=302, reason="Found")
    raw.getheaders.return_value = [("Location", "http://8.8.8.8/")]
    raw.read.return_value = b""
    connection = mock.Mock()
    connection.getresponse.return_value = raw
    factory = mock.Mock(return_value=connection)
    monkeypatch.setattr(doctor.http.client, "HTTPConnection", factory)
    monkeypatch.setattr(doctor, "_vision_targets", lambda _url: [
        {"address": "127.0.0.1", "port": 80, "scheme": "http",
         "host_header": "llm.local", "server_hostname": "llm.local",
         "path": "/v1/chat/completions"},
        {"address": "127.0.0.2", "port": 80, "scheme": "http",
         "host_header": "llm.local", "server_hostname": "llm.local",
         "path": "/v1/chat/completions"},
    ])
    with pytest.raises(ValueError, match="redirects"):
        doctor._post_vision_json(
            "http://llm.local/v1", {"model": "model"}, {}, 5)
    assert factory.call_count == 1
    connection.close.assert_called_once()


def test_vision_https_preserves_sni_and_default_certificate_verification(monkeypatch):
    real_context = ssl.create_default_context()
    context = mock.Mock(wraps=real_context)
    context.check_hostname = real_context.check_hostname
    context.verify_mode = real_context.verify_mode
    wrapped_socket = mock.Mock()
    context.wrap_socket = mock.Mock(return_value=wrapped_socket)
    raw_socket = mock.Mock()
    raw_response = mock.Mock(status=200, reason="OK")
    raw_response.getheaders.return_value = []
    raw_response.read.return_value = b'{"choices": []}'
    connection = mock.Mock()
    connection.getresponse.return_value = raw_response
    factory = mock.Mock(return_value=connection)
    monkeypatch.setattr(doctor.ssl, "create_default_context", lambda: context)
    monkeypatch.setattr(doctor.socket, "create_connection",
                        mock.Mock(return_value=raw_socket))
    monkeypatch.setattr(doctor.http.client, "HTTPSConnection", factory)
    monkeypatch.setattr(doctor, "_vision_targets", lambda _url: [{
        "address": "127.0.0.1", "port": 443, "scheme": "https",
        "host_header": "llm.local", "server_hostname": "llm.local",
        "path": "/v1/chat/completions",
    }])

    response = doctor._post_vision_json(
        "https://llm.local/v1", {"model": "model"},
        {"Authorization": "Bearer secret"}, 5)
    assert response.status_code == 200
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED
    context.wrap_socket.assert_called_once_with(
        raw_socket, server_hostname="llm.local")
    factory.assert_called_once_with(
        "127.0.0.1", 443, timeout=5, context=context)
    assert connection.sock is wrapped_socket
    request_headers = connection.request.call_args.kwargs["headers"]
    assert request_headers["Host"] == "llm.local"
    assert request_headers["Authorization"] == "Bearer secret"
    connection.close.assert_called_once()
    raw_socket.close.assert_called_once()


def test_vision_https_wrap_failure_closes_raw_socket(monkeypatch):
    context = mock.Mock()
    context.wrap_socket = mock.Mock(side_effect=ssl.SSLError("handshake"))
    raw_socket = mock.Mock()
    connection = mock.Mock()
    factory = mock.Mock(return_value=connection)
    monkeypatch.setattr(doctor.ssl, "create_default_context", lambda: context)
    monkeypatch.setattr(doctor.socket, "create_connection",
                        mock.Mock(return_value=raw_socket))
    monkeypatch.setattr(doctor.http.client, "HTTPSConnection", factory)
    monkeypatch.setattr(doctor, "_vision_targets", lambda _url: [{
        "address": "127.0.0.1", "port": 443, "scheme": "https",
        "host_header": "llm.local", "server_hostname": "llm.local",
        "path": "/v1/chat/completions",
    }])
    with pytest.raises(doctor.requests.exceptions.ConnectionError):
        doctor._post_vision_json(
            "https://llm.local/v1", {"model": "model"}, {}, 5)
    connection.close.assert_called_once()
    raw_socket.close.assert_called_once()
