# -*- coding: utf-8 -*-
"""Tests for the codegen helper's -t translation (offline; no portal).

The -t path of ``BillCollectorCreateRecipe_pw.py`` translates an existing
Playwright codegen file into a BillCollector recipe YAML: the interactive
fill mapping (credential values become the mapped variables) with the
residual-credential scan (a surviving literal aborts the translation), the
shared login split (a credential-fill section plus a success marker becomes
the phased ``login`` block), the global step renumbering, and the recipe
validation gate before the YAML is written. The fixture streams are
vodafone-style (consent click + credential fills + submit + post-login +
download); the interactive prompts are replaced (no terminal in the suite).
"""

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
HELPERS_DIR = REPO_ROOT / "apps" / "helpers"

for _path in (str(HELPERS_DIR), str(REPO_ROOT / "apps")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import BillCollectorCreateRecipe_pw as helper  # noqa: E402
from billcollector.recipes import validate_recipe  # noqa: E402


# A vodafone-style codegen stream: the login page (the goto-first start,
# the recipe gate requires it), the download trigger (wrapped in
# expect_download), a consent click, the credential fills, the submit
# click, and the post-login navigation to the invoices.
FIXTURE_CODE = '''page.goto("https://meinvodafone.example/login")
with page.expect_download() as download1:
    page.get_by_role("button", name="Herunterladen").click()
page.get_by_role("button", name="Zustimmen").click()
page.locator("#username").fill("user123")
page.locator("#password").fill("secret456")
page.get_by_role("button", name="Anmelden").click()
page.get_by_role("link", name="Rechnungen").click()
'''

FIXTURE_NO_CREDENTIALS = '''page.goto("https://meinvodafone.example")
with page.expect_download() as download1:
    page.get_by_role("button", name="Herunterladen").click()
page.get_by_role("button", name="Zustimmen").click()
'''

FIXTURE_TERMINAL_FILL = '''page.goto("https://meinvodafone.example/login")
page.locator("#username").fill("user123")
page.locator("#password").fill("secret456")
'''


def _setup(tmp_path, monkeypatch, code=FIXTURE_CODE, service="kabeldeutschland"):
    """Point the helper's code/recipe dirs at a temp area, write the code
    file (and a copy of the schema next to the output), and auto-accept the
    fill mapping (the keyword-map suggestion). Returns the expected output
    path."""
    code_dir = tmp_path / ".code"
    code_dir.mkdir()
    (code_dir / f"{service}.py").write_text(code, encoding="utf-8")
    recipes_dir = tmp_path / "recipes"
    recipes_dir.mkdir()
    schema_src = REPO_ROOT / "apps" / "recipes_playwright" / "recipe-pw-schema.yaml"
    (recipes_dir / "recipe-pw-schema.yaml").write_text(
        schema_src.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(helper, "RECIPES_PLAYWRIGHT_CODE_DIR", str(code_dir))
    monkeypatch.setattr(helper, "RECIPES_PLAYWRIGHT_DIR", str(recipes_dir))
    monkeypatch.setattr(helper, "RECIPES_PLAYWRIGHT_SCHEMA_FILE",
                        str(recipes_dir / "recipe-pw-schema.yaml"))
    monkeypatch.setattr(helper, "get_user_choice",
                        lambda argument, suggested: suggested or "{{USERNAME}}")
    return recipes_dir / f"recipe-pw__{service}.yaml"


def _all_step_numbers(steps):
    """Every step number in document order (top-level, nested, submit)."""
    numbers = []

    def visit(step_list):
        for step in step_list:
            numbers.append(step["step"])
            if "steps" in step:
                visit(step["steps"])
            if "submit" in step:
                numbers.append(step["submit"]["step"])

    visit(steps)
    return numbers


def test_vodafone_stream_splits_into_protected_login(tmp_path, monkeypatch):
    output = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(helper, "_prompt_login_marker",
                        lambda: {"success": {"selector": "#account-menu"}})
    helper.playwright_python_to_yaml("kabeldeutschland")

    assert output.exists()
    text = output.read_text(encoding="utf-8")
    ok, error, data = validate_recipe(text)
    assert ok, error
    steps = data["services"][0]["steps"]
    terminals = [s["methods"][-1]["method"] for s in steps]
    # The section (fills + submit click) is replaced by the login block;
    # the goto-first start and the download trigger stay before the consent
    # click, the post-login click after.
    assert terminals == ["goto", "expect_download", "click", "login", "click"]
    login = next(s for s in steps if s["methods"][0]["method"] == "login")
    assert login["methods"][0]["arguments"][0] == \
        {"success": {"selector": "#account-menu"}}
    assert [p["methods"][-1]["method"] for p in login["steps"]] == \
        ["fill", "fill"]
    assert [p["methods"][-1]["arguments"][0]["value"]
            for p in login["steps"]] == ["{{USERNAME}}", "{{PASSWORD}}"]
    assert login["submit"]["methods"][-1]["method"] == "click"
    # The numbering is global and sequential across the nesting.
    numbers = _all_step_numbers(steps)
    assert numbers == list(range(1, len(numbers) + 1))


def test_terminal_fill_submit_is_assembled(tmp_path, monkeypatch):
    output = _setup(tmp_path, monkeypatch, code=FIXTURE_TERMINAL_FILL)
    monkeypatch.setattr(helper, "_prompt_login_marker",
                        lambda: {"success": {"role": "link", "name": "Mein Account"}})
    helper.playwright_python_to_yaml("kabeldeutschland")

    assert output.exists()
    ok, error, data = validate_recipe(output.read_text(encoding="utf-8"))
    assert ok, error
    steps = data["services"][0]["steps"]
    login = next(s for s in steps if s["methods"][0]["method"] == "login")
    # No click after the fills: the last credential fill is the submit
    # (input-triggered submission).
    assert [p["methods"][-1]["method"] for p in login["steps"]] == ["fill"]
    assert login["steps"][0]["methods"][-1]["arguments"][0]["value"] == \
        "{{USERNAME}}"
    assert login["submit"]["methods"][-1]["method"] == "fill"
    assert login["submit"]["methods"][-1]["arguments"][0]["value"] == \
        "{{PASSWORD}}"


def test_no_credentials_keeps_flat_legacy_steps(tmp_path, monkeypatch):
    output = _setup(tmp_path, monkeypatch, code=FIXTURE_NO_CREDENTIALS)
    prompted = []
    monkeypatch.setattr(helper, "_prompt_login_marker",
                        lambda: prompted.append(1))
    helper.playwright_python_to_yaml("kabeldeutschland")

    assert output.exists()
    ok, error, data = validate_recipe(output.read_text(encoding="utf-8"))
    assert ok, error
    methods = [m["method"] for s in data["services"][0]["steps"]
               for m in s["methods"]]
    assert "login" not in methods
    assert "fill" not in methods
    assert prompted == []  # no marker prompt without a credential fill


def test_marker_skip_keeps_flat_steps_with_variables(tmp_path, monkeypatch):
    output = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(helper, "_prompt_login_marker", lambda: None)
    helper.playwright_python_to_yaml("kabeldeutschland")

    assert output.exists()
    ok, error, data = validate_recipe(output.read_text(encoding="utf-8"))
    assert ok, error
    methods = [m["method"] for s in data["services"][0]["steps"]
               for m in s["methods"]]
    assert "login" not in methods  # the flat (legacy) login steps stay
    values = [m["arguments"][0]["value"] for s in data["services"][0]["steps"]
              for m in s["methods"] if m["method"] == "fill"]
    assert values == ["{{USERNAME}}", "{{PASSWORD}}"]


def test_residual_scan_aborts_on_surviving_literal(tmp_path, monkeypatch):
    output = _setup(tmp_path, monkeypatch)
    code_path = Path(helper.RECIPES_PLAYWRIGHT_CODE_DIR) / "kabeldeutschland.py"
    # Simulate the Ctrl-C skip: the fill keeps its original literal.
    monkeypatch.setattr(helper, "get_user_choice",
                        lambda argument, suggested: argument)
    monkeypatch.setattr(helper, "_prompt_login_marker",
                        lambda: pytest.fail("no marker prompt expected"))
    with pytest.raises(SystemExit):
        helper.playwright_python_to_yaml("kabeldeutschland")

    assert not output.exists()  # the YAML is never written
    # The scan reports but does not scrub: the literal stays for the user.
    assert "user123" in code_path.read_text(encoding="utf-8")


def test_translation_is_idempotent_on_mapped_file(tmp_path, monkeypatch):
    mapped = (FIXTURE_CODE.replace('user123', '{{USERNAME}}')
              .replace('secret456', '{{PASSWORD}}'))
    output = _setup(tmp_path, monkeypatch, code=mapped)
    monkeypatch.setattr(helper, "get_user_choice",
                        lambda argument, suggested: pytest.fail(
                            "no prompt expected on an already-mapped file"))
    monkeypatch.setattr(helper, "_prompt_login_marker", lambda: None)
    helper.playwright_python_to_yaml("kabeldeutschland")

    assert output.exists()
    ok, error, _ = validate_recipe(output.read_text(encoding="utf-8"))
    assert ok, error


def test_unbuildable_block_is_not_written(tmp_path, monkeypatch):
    # The submit step's locator chain is a button filled like a field: the
    # builder's own validation must reject the block before the YAML is
    # written (an unbuildable block is a reported error, never a recipe).
    output = _setup(tmp_path, monkeypatch)
    def _unbuildable(*args, **kwargs):
        raise ValueError("unbuildable login block")

    monkeypatch.setattr(helper, "build_login_step", _unbuildable)
    monkeypatch.setattr(helper, "_prompt_login_marker",
                        lambda: {"success": {"selector": "#account-menu"}})
    with pytest.raises(SystemExit):
        helper.playwright_python_to_yaml("kabeldeutschland")
    assert not output.exists()
