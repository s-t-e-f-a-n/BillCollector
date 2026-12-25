# -*- coding: utf-8 -*-
"""Unit tests for Wave 1 & Wave 2 non-expert recipe repair UX improvements."""

import json

from billcollector import cli, display, runner
from billcollector.ui.dashboard import _last_run_cell, _plain_outcome_summary
from billcollector.ui.recipes import (
    _format_failure_error,
    _plain_repair_guide,
    _rank_and_group_candidates,
    _semantic_warnings,
    apply_candidate_to_matching_steps,
)


def test_rank_and_group_candidates_uses_real_step_actions_shape():
    candidates = [
        {"n": 1, "role": "link", "name": "Impressum", "locator_type": "get_by_role"},
        {"n": 2, "role": "button", "name": "Login", "locator_type": "locator"},
        {"n": 3, "role": "textbox", "name": "E-Mail", "locator_type": "get_by_id"},
        {"n": 4, "role": "textbox", "name": "E-Mail", "locator_type": "get_by_label"},
        {"n": 5, "role": "link", "name": "Datenschutz", "locator_type": "get_by_role"},
    ]
    real_step = {
        "description": "",
        "locators": [{"locator": "get_by_placeholder", "arguments": {"text": "z. B. meinBenutzername"}}],
        "actions": [{"action": "fill", "arguments": {"value": "{{USERNAME}}"}}],
    }
    primary, secondary = _rank_and_group_candidates(candidates, real_step)
    assert [c["n"] for c in primary] == [4, 2]
    assert {c["n"] for c in secondary} == {1, 3, 5}


def test_apply_candidate_to_matching_steps_uses_real_methods_prefix():
    old_method = {"method": "get_by_placeholder", "arguments": [{"text": "z. B. meinBenutzername"}]}
    new_candidate = {"locatorType": "get_by_label", "arguments": {"text": "E-Mail-Adresse", "exact": True}}
    doc = {
        "services": [
            {
                "serviceName": "nuernberger",
                "steps": [
                    {"step": 1, "methods": [{"method": "goto", "arguments": [{"url": "https://example.test"}]}]},
                    {"step": 2, "methods": [dict(old_method), {"method": "click"}]},
                    {"step": 3, "methods": [dict(old_method), {"method": "fill", "arguments": [{"value": "{{USERNAME}}"}]}]},
                    {"step": 4, "methods": [{"method": "get_by_role", "arguments": [{"role": "button"}, {"name": "Anmelden"}]}, {"method": "click"}]},
                ],
            }
        ]
    }
    updated, count = apply_candidate_to_matching_steps(doc, 2, new_candidate)
    assert updated is not None
    assert count == 2
    steps = updated["services"][0]["steps"]
    assert steps[1]["methods"][0]["method"] == "get_by_label"
    assert steps[1]["methods"][1]["method"] == "click"
    assert steps[2]["methods"][0]["method"] == "get_by_label"
    assert steps[2]["methods"][1]["method"] == "fill"
    assert steps[3]["methods"][0]["method"] == "get_by_role"


def test_semantic_warnings_flags_goto_download_and_post_wait_user_fill():
    doc = {
        "services": [
            {
                "serviceName": "demo",
                "steps": [
                    {"step": 1, "methods": [{"method": "goto", "url": "https://example.test"}]},
                    {"step": 2, "methods": [{"method": "wait_user"}]},
                    {"step": 3, "methods": [{"method": "fill", "arguments": [{"value": "{{PASSWORD}}"}]}]},
                    {
                        "step": 4,
                        "methods": [{"method": "expect_download"}],
                        "steps": [
                            {"step": 5, "methods": [{"method": "goto", "url": "https://example.test/doc"}]}
                        ],
                    },
                ],
            }
        ]
    }
    warnings = _semantic_warnings(doc)
    assert any("wait_user" in w for w in warnings)
    assert any("expect_download" in w for w in warnings)


def test_plain_outcome_summary_and_failure_error_format_real_dict_errors():
    pc = {
        "step_number": 3,
        "error": {"error": [{"method": "fill", "category": "timeout"}]},
        "step": {
            "description": "",
            "locators": [{"locator": "get_by_placeholder", "arguments": {"text": "z. B. meinBenutzername"}}],
            "actions": [{"action": "fill", "arguments": {"value": "{{USERNAME}}"}}],
        },
    }
    run = {
        "started_at": "2026-12-23 11:15:57",
        "result": "cancelled",
        "collection_outcome": "failed",
        "pause_context": json.dumps(pc),
        "error_message": None,
    }
    assert _plain_outcome_summary(run) == "Step 3 timed out looking for 'z. B. meinBenutzername'"
    assert _last_run_cell(run)[1] == "Step 3 timed out looking for 'z. B. meinBenutzername'"
    assert _format_failure_error(pc["error"]) == "fill timed out (element not found on the page)"
    guide = _plain_repair_guide(3, pc["step"], pc["error"], live=False)
    assert "Step 3 tried to type into 'z. B. meinBenutzername'" in guide
    assert "click Save" in guide


def test_cli_run_accepts_manual_flag():
    args = cli._build_parser().parse_args(["run", "9", "--manual"])
    assert args.command == "run"
    assert args.task_id == 9
    assert args.manual is True


def test_browser_and_x11vnc_flags_present():
    import inspect

    disp_src = inspect.getsource(display)
    run_src = inspect.getsource(runner)
    assert '"-shared"' in disp_src or "'-shared'" in disp_src
    assert "--disable-features=Translate" in run_src
    assert "--disable-save-password-bubble" in run_src


def test_yaml_step_blocks_and_current_step_resolution():
    from billcollector.ui.session import (
        _current_step_number,
        _yaml_scroll_anchor,
        _yaml_step_blocks,
    )

    raw = (
        "$schema: recipe-pw-schema.yaml\n"
        "services:\n"
        "- serviceName: demo\n"
        "  steps:\n"
        "  - step: 1\n"
        "    methods:\n"
        "    - method: goto\n"
        "  - step: 2\n"
        "    methods:\n"
        "    - method: click\n"
        "  - step: 3\n"
        "    methods:\n"
        "    - method: close\n"
    )
    blocks = _yaml_step_blocks(raw)
    assert [b[0] for b in blocks] == [None, 1, 2, 3]
    assert "method: click" in blocks[2][1]

    steps = [{"step": 1}, {"step": 2}, {"step": 3}]
    run_running = {"pause_context": None}
    assert _current_step_number(run_running, steps, []) == 1
    assert _current_step_number(run_running, steps, [{"step_number": 1}]) == 2
    run_paused = {"pause_context": json.dumps({"step_number": 3})}
    assert _current_step_number(run_paused, steps, [{"step_number": 1}], is_waiting=True) == 3
    assert _current_step_number(run_paused, steps, [{"step_number": 1}], is_waiting=False) == 2

    assert _yaml_scroll_anchor(blocks, 1) == 1
    assert _yaml_scroll_anchor(blocks, 2) == 1
    assert _yaml_scroll_anchor(blocks, 3) == 2
    assert _yaml_scroll_anchor(blocks, None) is None


def test_download_failed_resolves_nested_child_step():
    from billcollector.recipes import resolve_repair_step_number

    doc = {
        "services": [{
            "serviceName": "svc",
            "steps": [
                {"step": 1, "methods": [{"method": "goto", "arguments": [{"url": "https://a.test"}]}]},
                {
                    "step": 8,
                    "methods": [{"method": "expect_download"}],
                    "steps": [
                        {
                            "step": 9,
                            "methods": [
                                {"method": "get_by_role", "arguments": [{"role": "link"}, {"name": "Old PDF"}]},
                                {"method": "click"},
                            ],
                        }
                    ],
                },
            ],
        }]
    }
    assert resolve_repair_step_number(doc, 8, "download_failed") == 9
    new_doc, cnt = apply_candidate_to_matching_steps(
        doc,
        9,
        {"locatorType": "get_by_role", "arguments": {"role": "link", "name": "Leistungsabrechnung"}, "first": True},
        include_nested=True,
    )
    assert cnt == 1
    assert new_doc["services"][0]["steps"][1]["steps"][0]["methods"] == [
        {"method": "get_by_role", "arguments": [{"role": "link"}, {"name": "Leistungsabrechnung"}]},
        {"method": "first"},
        {"method": "click"},
    ]


def test_generalize_download_candidate_strips_date_and_pdf():
    from billcollector.ui.recipes import generalize_download_candidate

    cand = {
        "n": 7,
        "role": "link",
        "name": "PDF laden – Leistungsabrechnung – 20261125_Leistungsabrechnung.pdf",
        "locator_type": "get_by_role",
    }
    res = generalize_download_candidate(cand)
    assert res is not None
    loc, label = res
    assert label == "Leistungsabrechnung"
    assert loc == {
        "locatorType": "get_by_role",
        "arguments": {"role": "link", "name": "Leistungsabrechnung"},
        "first": True,
    }
    assert generalize_download_candidate({"role": "button", "name": "Sign in"}) is None


def test_warm_session_login_warning_and_graceful_helper():
    from billcollector.recipes import semantic_warnings
    from billcollector.ui.recipes import mark_legacy_login_steps_graceful

    doc = {
        "services": [{
            "serviceName": "svc",
            "steps": [
                {"step": 1, "methods": [{"method": "goto", "arguments": [{"url": "https://a.test"}]}]},
                {
                    "step": 2,
                    "methods": [
                        {"method": "get_by_label", "arguments": [{"text": "Email"}]},
                        {"method": "click"},
                    ],
                },
                {
                    "step": 3,
                    "methods": [
                        {"method": "get_by_label", "arguments": [{"text": "Email"}]},
                        {"method": "fill", "arguments": [{"value": "{{USERNAME}}"}]},
                    ],
                },
            ],
        }]
    }
    warns = semantic_warnings(doc)
    assert any("already signed in" in w for w in warns)
    updated, changed = mark_legacy_login_steps_graceful(doc)
    assert changed == [2, 3]
    assert updated["services"][0]["steps"][1]["graceful"] is True
    assert updated["services"][0]["steps"][2]["graceful"] is True
    assert semantic_warnings(updated) == []


def test_contribution_readiness_enforces_all_five_gates(tmp_path):
    from billcollector.db import Database
    from billcollector.recipes import contribution_readiness, recipe_file_sha256

    db = Database(tmp_path / "bc.db")
    tid = db.create_task("svc", "alice", "recipe-pw__svc.yaml")
    p = tmp_path / "recipe-pw__svc.yaml"

    clean_yaml = (
        '$schema: "recipe-pw-schema.yaml"\n'
        "services:\n"
        "  - serviceName: svc\n"
        "    steps:\n"
        "      - step: 1\n"
        "        description: Open\n"
        "        methods:\n"
        "          - method: goto\n"
        "            arguments:\n"
        '              - url: "https://portal.example/"\n'
    )
    p.write_text(clean_yaml, encoding="utf-8")
    r0 = contribution_readiness(db, "svc", p)
    assert r0["ready"] is False
    assert {c["id"]: c["ok"] for c in r0["checks"]}["verified_run"] is False

    rid1 = db.create_run(tid)
    db.update_run(rid1, pause_reason="step_failed", pause_context="{}", result="success")
    r1 = contribution_readiness(db, "svc", p)
    assert r1["ready"] is False
    assert {c["id"]: c["ok"] for c in r1["checks"]}["verified_run"] is False

    # D3 content-strict model: the runner stamps the recipe digest it
    # executes onto the run; a clean success is evidence only for that
    # exact content (mtime is no longer evidence).
    rid2 = db.create_run(tid, recipe_sha256=recipe_file_sha256(p))
    db.update_run(rid2, result="success")
    r2 = contribution_readiness(db, "svc", p)
    assert r2["ready"] is True
    assert r2["verified_run_id"] == rid2

    r3 = contribution_readiness(db, "svc", p, catalog_entry={"sha256": r2["local_sha256"]})
    assert r3["ready"] is False
    assert {c["id"]: c["ok"] for c in r3["checks"]}["differs_from_catalog"] is False

    p.write_text(clean_yaml + "# contact: alice@realdomain.de\n", encoding="utf-8")
    r4 = contribution_readiness(db, "svc", p)
    assert r4["ready"] is False
    assert {c["id"]: c["ok"] for c in r4["checks"]}["sanitization"] is False


def test_contribution_readiness_text_override_reflects_live_fixes(tmp_path):
    from billcollector.db import Database
    from billcollector.recipes import contribution_readiness
    from billcollector.ui.recipes import mark_legacy_login_steps_graceful
    import yaml

    db = Database(tmp_path / "bc.db")
    db.create_task("svc", "alice", "recipe-pw__svc.yaml")
    p = tmp_path / "recipe-pw__svc.yaml"

    legacy_yaml = (
        '$schema: "recipe-pw-schema.yaml"\n'
        "services:\n"
        "  - serviceName: svc\n"
        "    steps:\n"
        "      - step: 1\n"
        "        description: Open\n"
        "        methods:\n"
        "          - method: goto\n"
        "            arguments:\n"
        '              - url: "https://portal.example/"\n'
        "      - step: 2\n"
        "        description: Fill password\n"
        "        methods:\n"
        "          - method: locator\n"
        "            arguments:\n"
        '              - selector: "#pw"\n'
        "          - method: fill\n"
        "            arguments:\n"
        '              - value: "{{PASSWORD}}"\n'
    )
    p.write_text(legacy_yaml, encoding="utf-8")

    before = contribution_readiness(db, "svc", p)
    before_map = {c["id"]: c for c in before["checks"]}
    assert before_map["semantic"]["ok"] is False

    updated, _steps = mark_legacy_login_steps_graceful(yaml.safe_load(legacy_yaml))
    live_yaml = yaml.safe_dump(updated, sort_keys=False, width=4096)

    after = contribution_readiness(db, "svc", p, text_override=live_yaml)
    after_map = {c["id"]: c for c in after["checks"]}
    assert after_map["schema"]["ok"] is True
    assert after_map["semantic"]["ok"] is True
    assert after_map["sanitization"]["ok"] is True
    assert after_map["verified_run"]["ok"] is False
    assert "Unsaved edits" in after_map["verified_run"]["detail"]
    assert after["ready"] is False


def test_contribute_recipe_pr_transports_version_trailers(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from pathlib import Path

    from billcollector import gitcommit

    recorded = {}

    def fake_git_clone(repo_url, dest, base_branch="main"):
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "index.json").write_text(
            json.dumps({"recipes": [{"service": "svc", "sha256": "old"}]}),
            encoding="utf-8")
        (dest / "tools").mkdir()
        (dest / "tools" / "validate_catalog.py").write_text("pass\n",
                                                           encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def fake_git(repo, *args):
        recorded.setdefault("git", []).append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def fake_commit(paths, msg, repo=None):
        recorded["commit_msg"] = msg
        return True, "ok"

    def fake_gate_run(cmd, **kwargs):
        recorded["gate_cmd"] = cmd
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    class _Resp:
        def __init__(self, status, payload):
            self.status_code = status
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    def fake_get(url, **kwargs):
        recorded["get"] = kwargs
        return _Resp(404, [])

    def fake_post(url, **kwargs):
        recorded["post"] = kwargs
        return _Resp(201, {"html_url": "https://github.com/o/r/pull/1"})

    import requests as _requests
    monkeypatch.setattr(gitcommit, "requests", SimpleNamespace(
        get=fake_get, post=fake_post,
        RequestException=_requests.RequestException))
    monkeypatch.setenv("GITHUB_TOKEN", "SECRET-TOKEN")
    monkeypatch.setattr(gitcommit.config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(gitcommit, "_git_clone", fake_git_clone)
    monkeypatch.setattr(gitcommit, "_git", fake_git)
    monkeypatch.setattr(gitcommit, "git_commit", fake_commit)
    monkeypatch.setattr(gitcommit.subprocess, "run", fake_gate_run)

    p = tmp_path / "recipe-pw__svc.yaml"
    p.write_text("services: []\n", encoding="utf-8")
    ok, out = gitcommit.contribute_recipe_pr(
        "svc", p, 42,
        verified_at="2026-12-24 10:00:00",
        bc_version="v0.9-6-g7d1f848",
        schema_version=1,
        repo_url="https://github.com/o/r.git",
        base_branch="main",
    )
    assert ok is True
    assert "pull/1" in out
    assert "SECRET-TOKEN" not in out
    assert "BillCollector-Version: v0.9-6-g7d1f848" in recorded["commit_msg"]
    assert "Recipe-Schema: 1" in recorded["commit_msg"]
    assert "Verified-At: 2026-12-24 10:00:00" in recorded["commit_msg"]
    pr_body = recorded["post"]["json"]["body"]
    assert "BillCollector-Version: v0.9-6-g7d1f848" in pr_body
    assert "Recipe-Schema: 1" in pr_body
    assert "Verified-At: 2026-12-24 10:00:00" in pr_body
    assert recorded["post"]["json"]["base"] == "main"
    assert recorded["post"]["headers"]["Authorization"] == "Bearer SECRET-TOKEN"
