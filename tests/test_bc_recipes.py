# -*- coding: utf-8 -*-
"""Unit tests for the recipe file API (M2 chunk D5.4).

``validate_recipe`` (valid / schema violation / broken YAML),
``parse_steps`` (nested ``expect_download`` steps, graceful flag,
methods with arguments), ``save_recipe`` (atomic replace, no partial
file on failure, unvalidated text refused), and
``apply_candidate_to_step`` (M3 S2.2: the repair flow's candidate
replacement - the locator prefix replaced, the actions kept, the
not-applicable steps rejected). Validation runs against the real
schema (``config.RECIPE_SCHEMA``).
"""

import copy
import os
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config, recipes  # noqa: E402

pytestmark = pytest.mark.usefixtures('local_portal_policy')

VALID = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "testhappy"
  description: "Full happy path."
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
  - step: 2
    description: "Dismiss the cookie banner."
    graceful: true
    methods:
    - method: "get_by_role"
      arguments:
      - role: "button"
      - name: "Reject"
    - method: "click"
"""

NESTED = """\
services:
- serviceName: "svc"
  steps:
  - step: 1
    description: "one"
    methods:
    - method: "goto"
      arguments:
      - url: "http://x/"
  - step: 2
    description: "two"
    graceful: true
    methods:
    - method: "expect_download"
    steps:
    - step: 1
      description: "inner"
      methods:
      - method: "click"
        arguments:
        - selector: "#invoice"
"""

# A recipe that opts into the phased login method (the "protected"
# kind of the dashboard's Login column).
PROTECTED = """\
services:
- serviceName: "testhappy"
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
  - step: 2
    description: "Phased login."
    methods:
    - method: "login"
      arguments:
      - success:
          selector: "#account"
    steps:
    - step: 21
      methods:
      - method: "locator"
        arguments:
        - selector: "#password"
      - method: "fill"
        arguments:
        - value: "synthetic-password"
    submit:
      step: 22
      methods:
      - method: "locator"
        arguments:
        - selector: "#submit"
      - method: "click"
"""


REPAIR = """\
services:
- serviceName: "testhappy"
  description: "Happy path with a changed login button."
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
  - step: 2
    description: "Fill the password field (title locator)."
    methods:
    - method: "get_by_title"
      arguments:
      - text: "Password"
    - method: "fill"
      arguments:
      - value: "{{PASSWORD}}"
  - step: 3
    description: "Scoped chain (main -> textbox)."
    methods:
    - method: "get_by_role"
      arguments:
      - role: "main"
    - method: "get_by_role"
      arguments:
      - role: "textbox"
      - name: "E-mail address"
    - method: "click"
    - method: "fill"
      arguments:
      - value: "{{USERNAME}}"
  - step: 4
    description: "Click the first invoice row."
    methods:
    - method: "get_by_text"
      arguments:
      - text: "Invoice dated"
    - method: "first"
    - method: "click"
  - step: 5
    description: "Close the popup in the iframe."
    methods:
    - method: "locator"
      arguments:
      - selector: "iframe#popup-frame"
    - method: "content_frame"
    - method: "get_by_label"
      arguments:
      - text: "Close popup"
    - method: "click"
  - step: 6
    description: "Download the invoice."
    methods:
    - method: "expect_download"
    steps:
    - step: 99
      description: "inner"
      methods:
      - method: "get_by_role"
        arguments:
        - role: "link"
        - name: "Invoice"
        - exact: true
      - method: "first"
      - method: "click"
  - step: 7
    description: "Close the page."
    methods:
    - method: "close"
  - step: 8
    description: "Wait for the operator."
    methods:
    - method: "wait_user"
      arguments:
      - prompt: "act"
"""

CAND_ROLE = {"locatorType": "get_by_role",
             "arguments": {"role": "button", "name": "Sign in", "exact": True}}
CAND_TEXT = {"locatorType": "get_by_text",
             "arguments": {"text": "Sign in", "exact": True}}


def _repair_data():
    ok, error, data = recipes.validate_recipe(REPAIR)
    assert ok is True, error
    return data


def test_validate_recipe_accepts_a_valid_recipe():
    ok, error, data = recipes.validate_recipe(VALID)
    assert ok is True
    assert error is None
    assert data["services"][0]["serviceName"] == "testhappy"
    assert len(data["services"][0]["steps"]) == 2


def test_validate_recipe_reports_a_schema_violation_with_a_path():
    bad = VALID.replace("- step: 1\n", '- step: "two"\n')
    ok, error, data = recipes.validate_recipe(bad)
    assert ok is False
    assert data is None
    assert "services/0/steps/0/step" in error
    assert "integer" in error


def test_validate_recipe_reports_broken_yaml():
    ok, error, data = recipes.validate_recipe("services: [unclosed")
    assert ok is False
    assert data is None
    assert "invalid YAML" in error


def test_validate_recipe_rejects_an_empty_document():
    ok, error, data = recipes.validate_recipe("")
    assert ok is False
    assert data is None
    assert error


def test_load_recipe_roundtrip(tmp_path):
    path = tmp_path / "recipe-pw__testhappy.yaml"
    path.write_text(VALID, encoding="utf-8")
    ok, error, text, data = recipes.load_recipe(path)
    assert ok is True
    assert error is None
    assert text == VALID
    assert data["services"][0]["steps"][1]["graceful"] is True


def test_load_recipe_missing_file():
    ok, error, text, data = recipes.load_recipe("/nonexistent/recipe.yaml")
    assert ok is False
    assert text is None
    assert data is None
    assert error


def test_load_recipe_invalid_file_keeps_the_text(tmp_path):
    path = tmp_path / "recipe.yaml"
    path.write_text("services: [broken", encoding="utf-8")
    ok, error, text, data = recipes.load_recipe(path)
    assert ok is False
    assert text == "services: [broken"
    assert data is None
    assert "invalid YAML" in error


def test_parse_steps_flat_and_nested():
    ok, error, data = recipes.validate_recipe(NESTED)
    assert ok is True
    steps = recipes.parse_steps(data)
    assert len(steps) == 2

    first = steps[0]
    assert first["number"] == 1
    assert first["description"] == "one"
    assert first["graceful"] is False
    assert first["depth"] == 0
    assert first["methods"] == ["goto(url=http://x/)"]
    assert first["children"] == []

    second = steps[1]
    assert second["graceful"] is True
    assert second["methods"] == ["expect_download"]
    (child,) = second["children"]
    assert child["number"] == 1
    assert child["description"] == "inner"
    assert child["depth"] == 1
    assert child["methods"] == ["click(selector=#invoice)"]
    assert child["children"] == []


def test_parse_steps_empty_documents():
    assert recipes.parse_steps(None) == []
    assert recipes.parse_steps({}) == []
    assert recipes.parse_steps({"services": []}) == []


def test_save_recipe_replaces_the_file(tmp_path):
    path = tmp_path / "recipe.yaml"
    path.write_text(VALID, encoding="utf-8")
    new = VALID.replace("Full happy path.", "Full happy path. (edited)")
    ok, error = recipes.save_recipe(path, new)
    assert ok is True
    assert error is None
    assert path.read_text(encoding="utf-8") == new
    assert list(tmp_path.glob("*.tmp")) == []


def test_save_recipe_refuses_unvalidated_text(tmp_path):
    path = tmp_path / "recipe.yaml"
    path.write_text(VALID, encoding="utf-8")
    ok, error = recipes.save_recipe(path, "services: [broken")
    assert ok is False
    assert error
    assert path.read_text(encoding="utf-8") == VALID


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses permissions")
def test_save_recipe_no_partial_file_on_write_failure(tmp_path):
    path = tmp_path / "recipe.yaml"
    path.write_text(VALID, encoding="utf-8")
    os.chmod(tmp_path, 0o555)
    try:
        ok, error = recipes.save_recipe(path, VALID.replace(
            "Full happy path.", "Full happy path. (edited)"))
        assert ok is False
        assert error
    finally:
        os.chmod(tmp_path, 0o755)
    assert path.read_text(encoding="utf-8") == VALID
    assert list(tmp_path.glob("*.tmp")) == []


def test_apply_candidate_replaces_the_prefix_and_keeps_the_actions():
    data = _repair_data()
    out = recipes.apply_candidate_to_step(data, 2, CAND_ROLE)
    assert out is not None
    methods = out["services"][0]["steps"][1]["methods"]
    assert methods == [
        {"method": "get_by_role",
         "arguments": [{"role": "button"}, {"name": "Sign in"},
                       {"exact": True}]},
        {"method": "fill", "arguments": [{"value": "{{PASSWORD}}"}]},
    ]
    # the rest of the step is untouched
    assert out["services"][0]["steps"][1]["step"] == 2
    assert out["services"][0]["steps"][1]["description"] == \
        "Fill the password field (title locator)."
    # the rest of the document is untouched
    assert out["services"][0]["steps"][2] == data["services"][0]["steps"][2]


def test_apply_candidate_does_not_mutate_the_input():
    data = _repair_data()
    snapshot = copy.deepcopy(data)
    out = recipes.apply_candidate_to_step(data, 2, CAND_ROLE)
    assert out is not None
    assert data == snapshot


def test_apply_candidate_method_entry_shape_and_key_order():
    data = _repair_data()
    out = recipes.apply_candidate_to_step(data, 2, CAND_ROLE)
    (entry,) = out["services"][0]["steps"][1]["methods"][:1]
    assert entry["method"] == "get_by_role"
    # one single-key dict per argument, in the candidate's key order
    assert entry["arguments"] == [
        {"role": "button"}, {"name": "Sign in"}, {"exact": True}]
    out = recipes.apply_candidate_to_step(
        data, 2, {"locatorType": "get_by_role",
                  "arguments": {"name": "Sign in", "role": "button",
                                "exact": True}})
    (entry,) = out["services"][0]["steps"][1]["methods"][:1]
    assert entry["arguments"] == [
        {"name": "Sign in"}, {"role": "button"}, {"exact": True}]


def test_apply_candidate_get_by_text():
    data = _repair_data()
    out = recipes.apply_candidate_to_step(data, 2, CAND_TEXT)
    methods = out["services"][0]["steps"][1]["methods"]
    assert methods[0] == {"method": "get_by_text",
                          "arguments": [{"text": "Sign in"}, {"exact": True}]}
    assert methods[1] == {"method": "fill",
                          "arguments": [{"value": "{{PASSWORD}}"}]}


def test_apply_candidate_replaces_a_scoped_chain_whole():
    data = _repair_data()
    out = recipes.apply_candidate_to_step(data, 3, CAND_ROLE)
    methods = out["services"][0]["steps"][2]["methods"]
    # the whole chain (get_by_role(main) -> get_by_role(textbox)) is
    # replaced by the single candidate; both actions keep their
    # arguments
    assert methods == [
        {"method": "get_by_role",
         "arguments": [{"role": "button"}, {"name": "Sign in"},
                       {"exact": True}]},
        {"method": "click"},
        {"method": "fill", "arguments": [{"value": "{{USERNAME}}"}]},
    ]


def test_apply_candidate_replaces_chain_continuations():
    data = _repair_data()
    # first: the chain continuation is part of the prefix
    out = recipes.apply_candidate_to_step(data, 4, CAND_TEXT)
    methods = out["services"][0]["steps"][3]["methods"]
    assert methods == [
        {"method": "get_by_text",
         "arguments": [{"text": "Sign in"}, {"exact": True}]},
        {"method": "click"},
    ]
    # content_frame: the iframe chain is replaced whole
    out = recipes.apply_candidate_to_step(data, 5, CAND_ROLE)
    methods = out["services"][0]["steps"][4]["methods"]
    assert methods == [
        {"method": "get_by_role",
         "arguments": [{"role": "button"}, {"name": "Sign in"},
                       {"exact": True}]},
        {"method": "click"},
    ]


def test_apply_candidate_candidate_without_arguments():
    data = _repair_data()
    out = recipes.apply_candidate_to_step(data, 4,
                                          {"locatorType": "get_by_test_id"})
    methods = out["services"][0]["steps"][3]["methods"]
    assert methods[0] == {"method": "get_by_test_id"}
    assert "arguments" not in methods[0]
    assert methods[1] == {"method": "click"}


def test_apply_candidate_rejects_a_goto_step():
    data = _repair_data()
    assert recipes.apply_candidate_to_step(data, 1, CAND_ROLE) is None


def test_apply_candidate_rejects_a_missing_step():
    data = _repair_data()
    assert recipes.apply_candidate_to_step(data, 99, CAND_ROLE) is None


def test_apply_candidate_rejects_nested_steps():
    data = _repair_data()
    # the expect_download step itself has no locator prefix ...
    assert recipes.apply_candidate_to_step(data, 6, CAND_ROLE) is None
    # ... and the nested step (number 99, top-level only search) is
    # never repaired (decision 7: the YAML path)
    assert recipes.apply_candidate_to_step(data, 99, CAND_ROLE) is None


def test_apply_candidate_rejects_close_and_wait_user_steps():
    data = _repair_data()
    assert recipes.apply_candidate_to_step(data, 7, CAND_ROLE) is None
    assert recipes.apply_candidate_to_step(data, 8, CAND_ROLE) is None


def test_apply_candidate_rejects_malformed_candidates():
    data = _repair_data()
    for bad in (None, "get_by_role", [], {},
                {"locatorType": 42}, {"locatorType": ""},
                {"arguments": {"role": "button"}},
                {"locatorType": "get_by_role", "arguments": ["role", "x"]},
                {"locatorType": "get_by_role", "arguments": "role"}):
        assert recipes.apply_candidate_to_step(data, 2, bad) is None, bad


def test_apply_candidate_rejects_non_recipe_documents():
    for bad in (None, {}, [], {"services": []}, {"services": "nope"}):
        assert recipes.apply_candidate_to_step(bad, 2, CAND_ROLE) is None, bad


def test_apply_candidate_rejects_non_integer_step_numbers():
    data = _repair_data()
    for bad in ("2", None, 2.0, [2]):
        assert recipes.apply_candidate_to_step(data, bad, CAND_ROLE) is None, bad


def test_apply_candidate_rewritten_document_validates():
    data = _repair_data()
    for step_number, candidate in ((2, CAND_ROLE), (3, CAND_ROLE),
                                   (4, CAND_TEXT), (5, CAND_ROLE)):
        out = recipes.apply_candidate_to_step(data, step_number, candidate)
        assert out is not None
        ok, error, _parsed = recipes.validate_recipe(yaml.safe_dump(out))
        assert ok is True, error


# --- Goto-first contract (sparring-window Step 8) ----------------------

# A service block whose first step is not a goto (a goto later in the
# block cannot rescue it: the run opens a blank page and the recipe is
# the only navigation source).
NO_GOTO_FIRST = """\
services:
- serviceName: "testhappy"
  description: "A block whose first step is not a goto."
  steps:
  - step: 1
    description: "Click the sign-in link."
    methods:
    - method: "get_by_role"
      arguments:
      - role: "link"
      - name: "Sign in"
    - method: "click"
  - step: 2
    description: "Open the service page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
"""

# A service block without any steps (the schema allows the empty list;
# the contract requires the goto).
EMPTY_STEPS = """\
services:
- serviceName: "testhappy"
  steps: []
"""


def test_validate_recipe_rejects_a_block_that_is_not_goto_first():
    ok, error, data = recipes.validate_recipe(NO_GOTO_FIRST)
    assert ok is False
    assert data is None
    assert error.startswith(recipes.GOTO_CONTRACT_ERROR)
    assert "first step is not a goto" in error
    assert "testhappy" in error


def test_validate_recipe_rejects_a_block_without_steps():
    ok, error, data = recipes.validate_recipe(EMPTY_STEPS)
    assert ok is False
    assert data is None
    assert error.startswith(recipes.GOTO_CONTRACT_ERROR)


def test_validate_recipe_goto_contract_holds_on_the_doctor_path():
    # check_methods=False (the doctor's method-chain skip): the contract
    # is independent of method validity and still applies.
    ok, error, data = recipes.validate_recipe(NO_GOTO_FIRST,
                                              check_methods=False)
    assert ok is False
    assert data is None
    assert error.startswith(recipes.GOTO_CONTRACT_ERROR)


def test_goto_contract_error_predicate_matches_only_the_contract():
    assert recipes.is_goto_contract_error(
        recipes.GOTO_CONTRACT_ERROR + "service x: first step is not a goto")
    assert not recipes.is_goto_contract_error("schema violation")
    assert not recipes.is_goto_contract_error("invalid YAML: broken")
    assert not recipes.is_goto_contract_error(None)
    assert not recipes.is_goto_contract_error(42)


def test_prepend_goto_inserts_the_goto_and_renumbers():
    data = _repair_data()
    steps = data["services"][0]["steps"]
    steps.pop(0)  # drop the goto: the block no longer begins with one
    url = "http://127.0.0.1:8787/happy/"
    out = recipes.prepend_goto_step(data, url)
    assert out is not None
    # the input was never mutated
    assert len(data["services"][0]["steps"]) == 7
    assert data["services"][0]["steps"][0]["step"] == 2
    new_steps = out["services"][0]["steps"]
    (goto,) = new_steps[0]["methods"]
    assert goto == {"method": "goto", "arguments": [{"url": url}]}
    assert new_steps[0]["description"] == f"Open {url}"
    # one shared counter per block: the top-level steps keep their
    # relative order, the nested expect_download step lands after its
    # wrapper (the trainer's numbering convention)
    assert [s["step"] for s in new_steps] == [1, 2, 3, 4, 5, 6, 8, 9]
    assert [c["step"] for c in new_steps[5]["steps"]] == [7]
    # the repair is runnable: the full gate passes
    ok, error, _parsed = recipes.validate_recipe(yaml.safe_dump(out))
    assert ok is True, error


def test_prepend_goto_keeps_an_existing_goto_without_a_duplicate():
    data = _repair_data()
    original_goto = copy.deepcopy(data["services"][0]["steps"][0])
    out = recipes.prepend_goto_step(data, "http://other/")
    assert out is not None
    steps = out["services"][0]["steps"]
    assert steps[0] == original_goto  # the existing goto kept (no new step)
    assert len(steps) == 8
    assert [s["step"] for s in steps] == [1, 2, 3, 4, 5, 6, 8, 9]
    assert [c["step"] for c in steps[5]["steps"]] == [7]


def test_prepend_goto_fills_an_empty_steps_list():
    doc = {"services": [{"serviceName": "testhappy", "steps": []}]}
    out = recipes.prepend_goto_step(doc, "http://x/")
    assert out is not None
    steps = out["services"][0]["steps"]
    assert len(steps) == 1
    assert steps[0]["step"] == 1
    assert steps[0]["methods"] == [
        {"method": "goto", "arguments": [{"url": "http://x/"}]}]
    ok, error, _parsed = recipes.validate_recipe(yaml.safe_dump(out))
    assert ok is True, error


def test_prepend_goto_does_not_mutate_the_input():
    data = _repair_data()
    snapshot = copy.deepcopy(data)
    out = recipes.prepend_goto_step(data, "http://x/")
    assert out is not None
    assert data == snapshot


def test_prepend_goto_rejects_inapplicable_documents_and_urls():
    data = _repair_data()
    for url in ("", "   ", None, 42):
        assert recipes.prepend_goto_step(data, url) is None, url
    for bad in (None, 42, [], {}, {"services": []}, {"services": "nope"},
                {"services": [{"serviceName": "x"}]},
                {"services": [{"serviceName": "x", "steps": "nope"}]},
                {"services": [{"serviceName": "x"},
                              {"serviceName": "y", "steps": []}]}):
        assert recipes.prepend_goto_step(bad, "http://x/") is None, bad


def test_prepend_goto_repairs_each_block_independently():
    doc = {
        "services": [
            {"serviceName": "alpha",
             "steps": [{"step": 1,
                        "methods": [{"method": "goto",
                                     "arguments":
                                     [{"url": "http://a/"}]}]}]},
            {"serviceName": "beta",
             "steps": [{"step": 1,
                        "methods": [{"method": "click"}]}]},
        ],
    }
    out = recipes.prepend_goto_step(doc, "http://beta/")
    assert out is not None
    alpha, beta = out["services"]
    # the goto-first block keeps its step and URL
    assert alpha["steps"][0]["methods"][0]["arguments"] == \
        [{"url": "http://a/"}]
    # the goto-less block gets the new goto as step 1, the rest renumbered
    assert beta["steps"][0]["methods"] == [
        {"method": "goto", "arguments": [{"url": "http://beta/"}]}]
    assert beta["steps"][1]["step"] == 2


# --- Recipe overlay (BC_RECIPE_EXTRA_DIR) -----------------------------

def test_recipe_path_for_uses_built_in_when_overlay_unset(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", None)
    built_in = tmp_path / "builtin"
    built_in.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    assert config.recipe_path_for("Winsim") == \
        built_in / "recipe-pw__winsim.yaml"


def test_recipe_path_for_prefers_a_present_shadow(tmp_path, monkeypatch):
    built_in = tmp_path / "builtin"
    extra = tmp_path / "extra"
    built_in.mkdir()
    extra.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)
    # No shadow present -> built-in resolves even though the overlay is set.
    assert config.recipe_path_for("Winsim") == \
        built_in / "recipe-pw__winsim.yaml"
    # A shadow present -> the extra path wins.
    (extra / "recipe-pw__winsim.yaml").write_text(VALID, encoding="utf-8")
    assert config.recipe_path_for("Winsim") == \
        extra / "recipe-pw__winsim.yaml"


def test_validate_recipe_ignores_a_schema_file_in_the_overlay(
        tmp_path, monkeypatch):
    # A schema file inside the overlay must be ignored: validation always uses
    # the built-in config.RECIPE_SCHEMA (the contract is core-owned).
    extra = tmp_path / "extra"
    extra.mkdir()
    # A deliberately broken schema in the overlay; if it were ever used, the
    # valid recipe below would fail to validate against it.
    (extra / "recipe-pw-schema.yaml").write_text(
        "type: object\nrequired: [does-not-exist]\n", encoding="utf-8")
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)
    ok, error, _data = recipes.validate_recipe(VALID)
    assert ok is True, error


def test_recipe_save_path_for_targets_the_overlay_when_set(
        tmp_path, monkeypatch):
    built_in = tmp_path / "builtin"
    extra = tmp_path / "extra"
    built_in.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)
    # A save of a built-in service shadows it (lands in the overlay).
    assert config.recipe_save_path_for("Winsim") == \
        extra / "recipe-pw__winsim.yaml"


def test_recipe_save_path_for_falls_back_to_built_in_when_unset(
        tmp_path, monkeypatch):
    built_in = tmp_path / "builtin"
    built_in.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", None)
    assert config.recipe_save_path_for("Winsim") == \
        built_in / "recipe-pw__winsim.yaml"


def test_save_recipe_creates_the_overlay_dir_as_needed(
        tmp_path, monkeypatch):
    extra = tmp_path / "does-not-exist-yet"
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)
    save_path = config.recipe_save_path_for("Winsim")
    ok, error = recipes.save_recipe(save_path, VALID)
    assert ok is True, error
    assert save_path.read_text(encoding="utf-8") == VALID


def test_resolve_recipe_path_unstored_uses_overlay_aware_path(
        tmp_path, monkeypatch):
    built_in = tmp_path / "builtin"
    extra = tmp_path / "extra"
    built_in.mkdir()
    extra.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)
    # A new task (stored NULL) resolves the overlay-aware path: with a shadow
    # present the shadow wins.
    (extra / "recipe-pw__winsim.yaml").write_text(VALID, encoding="utf-8")
    assert config.resolve_recipe_path(None, "Winsim") == \
        str(extra / "recipe-pw__winsim.yaml")
    (extra / "recipe-pw__winsim.yaml").unlink()
    assert config.resolve_recipe_path(None, "Winsim") == \
        str(built_in / "recipe-pw__winsim.yaml")


def test_resolve_recipe_path_stale_built_in_snapshot_lets_shadow_win(
        tmp_path, monkeypatch):
    # An old task still carries the built-in default path in recipe_file; a
    # shadow added later must win (the runner's run-time resolution).
    built_in = tmp_path / "builtin"
    extra = tmp_path / "extra"
    built_in.mkdir()
    extra.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)
    built_in_path = built_in / "recipe-pw__winsim.yaml"
    built_in_path.write_text(VALID, encoding="utf-8")
    stale = str(built_in_path)
    (extra / "recipe-pw__winsim.yaml").write_text(VALID, encoding="utf-8")
    assert config.resolve_recipe_path(stale, "Winsim") == \
        str(extra / "recipe-pw__winsim.yaml")
    # Without a shadow the built-in default still resolves (same as before).
    (extra / "recipe-pw__winsim.yaml").unlink()
    assert config.resolve_recipe_path(stale, "Winsim") == stale


def test_resolve_recipe_path_explicit_override_still_wins(
        tmp_path, monkeypatch):
    built_in = tmp_path / "builtin"
    extra = tmp_path / "extra"
    built_in.mkdir()
    extra.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", built_in)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)
    custom = tmp_path / "custom" / "recipe-pw__winsim.yaml"
    custom.parent.mkdir()
    custom.write_text(VALID, encoding="utf-8")
    # A non-default stored path that exists wins over the overlay.
    assert config.resolve_recipe_path(str(custom), "Winsim") == str(custom)
    # A non-default stored path that does not exist falls back.
    missing = tmp_path / "custom" / "nope.yaml"
    assert config.resolve_recipe_path(str(missing), "Winsim") == \
        str(built_in / "recipe-pw__winsim.yaml")


def test_recipe_extra_dir_none_when_env_unset_or_blank(monkeypatch):
    monkeypatch.delenv("BC_RECIPE_EXTRA_DIR", raising=False)
    assert config._recipe_extra_dir() is None
    monkeypatch.setenv("BC_RECIPE_EXTRA_DIR", "   ")
    assert config._recipe_extra_dir() is None


def test_recipe_extra_dir_reads_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BC_RECIPE_EXTRA_DIR", str(tmp_path / "overlay"))
    assert config._recipe_extra_dir() == tmp_path / "overlay"


@pytest.mark.parametrize('service', [
    '', '.', '..', ' .. ', '../outside', 'foo/../bar', '/tmp/outside',
    'foo/bar', 'foo\\bar', '..\\outside', 'bad\0name', 'C:outside',
    'bad.dot', 'bad!name', 'üser',
])
def test_generated_recipe_paths_reject_unsafe_service_names(
        service, tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'RECIPE_DIR', tmp_path / 'recipes')
    monkeypatch.setattr(config, 'RECIPE_EXTRA_DIR', None)
    monkeypatch.setattr(config, 'PROFILE_ROOT', tmp_path / 'profiles')
    for path_for in (config.recipe_filename_for, config.recipe_path_for,
                     config.recipe_builtin_path_for, config.recipe_save_path_for):
        with pytest.raises(ValueError):
            path_for(service)
    with pytest.raises(ValueError):
        config.profile_dir_for(service, 'user')


@pytest.mark.parametrize('user', [
    '.', '..', ' .. ', '../outside', '/tmp/outside', 'foo/bar',
    'foo\\bar', '..\\outside', 'bad\0name', 'C:outside',
])
def test_profile_dir_rejects_unsafe_user_names(user, tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'PROFILE_ROOT', tmp_path / 'profiles')
    with pytest.raises(ValueError):
        config.profile_dir_for('service', user)


def test_generated_paths_reject_symlink_escapes(tmp_path, monkeypatch):
    recipes = tmp_path / 'recipes'
    profiles = tmp_path / 'profiles'
    outside = tmp_path / 'outside'
    recipes.mkdir()
    profiles.mkdir()
    outside.mkdir()
    monkeypatch.setattr(config, 'RECIPE_DIR', recipes)
    monkeypatch.setattr(config, 'RECIPE_EXTRA_DIR', None)
    monkeypatch.setattr(config, 'PROFILE_ROOT', profiles)
    recipe_name = config.recipe_filename_for('svc')
    (recipes / recipe_name).symlink_to(outside / 'recipe.yaml')
    (profiles / 'svc_user').symlink_to(outside, target_is_directory=True)
    for path_for in (config.recipe_path_for, config.recipe_builtin_path_for,
                     config.recipe_save_path_for):
        with pytest.raises(ValueError):
            path_for('svc')
    with pytest.raises(ValueError):
        config.profile_dir_for('svc', 'user')


def test_profile_dir_preserves_valid_name_normalization(tmp_path, monkeypatch):
    root = tmp_path / 'profiles'
    monkeypatch.setattr(config, 'PROFILE_ROOT', root)
    assert config.profile_dir_for('My Service', 'User Name') == \
        root / 'my_service_user_name'


def test_profile_dir_sanitizes_unsafe_user_characters_stably(
        tmp_path, monkeypatch):
    root = tmp_path / 'profiles'
    monkeypatch.setattr(config, 'PROFILE_ROOT', root)
    users = ['user@example.com', 'bad!name', 'üser', 'bad.dot']
    paths = [config.profile_dir_for('service', user) for user in users]
    assert len(set(paths)) == len(users)
    for user, path in zip(users, paths):
        assert path.parent == root
        assert config.SERVICE_KEY_RE.fullmatch(path.name)
        assert path == config.profile_dir_for('service', user)
        assert len(path.name.rsplit('-', 1)[-1]) == 12


# --- Login-method kind (the dashboard's Login column) -----------------

def test_recipe_login_kind_reports_protected_for_a_login_method_file(tmp_path):
    # A valid recipe that opts into the phased login method reads
    # "protected".
    assert recipes.validate_recipe(PROTECTED)[0] is True
    path = tmp_path / "recipe-pw__winsim.yaml"
    path.write_text(PROTECTED, encoding="utf-8")
    assert recipes.recipe_login_kind(path) == "protected"


def test_recipe_login_kind_reports_legacy_for_a_legacy_file(tmp_path):
    # A recipe without the phased login method reads "legacy".
    path = tmp_path / "recipe-pw__winsim.yaml"
    path.write_text(VALID, encoding="utf-8")
    assert recipes.recipe_login_kind(path) == "legacy"


def test_recipe_login_kind_degrades_to_legacy_on_missing_or_broken_files(tmp_path):
    # A missing, unparsable or non-recipe file degrades to the non-
    # protected label (the run itself would fail the validate gate
    # before vault or browser access).
    assert recipes.recipe_login_kind(tmp_path / "missing.yaml") == "legacy"
    broken = tmp_path / "broken.yaml"
    broken.write_text("services: [unclosed", encoding="utf-8")
    assert recipes.recipe_login_kind(broken) == "legacy"
    scalar = tmp_path / "scalar.yaml"
    scalar.write_text("just a string\n", encoding="utf-8")
    assert recipes.recipe_login_kind(scalar) == "legacy"


def test_download_documents_ends_the_locator_chain():
    download = {'method': 'download_documents', 'arguments': [{}]}
    step = {'methods': [
        {'method': 'locator', 'arguments': [{'selector': '.rows'}]},
        download,
        {'method': 'click'},
    ]}
    assert recipes._locator_prefix_len(step) == 1
    assert recipes._locator_prefix_len({'methods': [download]}) == 0


def test_select_option_ends_the_locator_chain():
    select = {'method': 'select_option', 'arguments': [{'label': 'Documents'}]}
    step = {'methods': [
        {'method': 'locator', 'arguments': [{'selector': 'select'}]},
        select,
    ]}
    assert recipes._locator_prefix_len(step) == 1
    assert recipes._locator_prefix_len({'methods': [select]}) == 0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
