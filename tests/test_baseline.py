import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright

from billcollector import baseline, runner
from billcollector.db import Database
from billcollector.ui import baseline as baseline_ui


def evidence(count=2, dom="dom", rows="rows"):
    return {
        "candidate_count": count,
        "dom_fingerprint": dom,
        "row_list_digest": rows,
    }


def task(**overrides):
    value = {
        "last_candidate_count": 2,
        "last_dom_fingerprint": "dom",
        "row_list_digest": "rows",
        "last_new_doc_at": "2026-01-01 00:00:00",
        "stale_after_days": 40,
    }
    value.update(overrides)
    return value


def test_row_digest_normalizes_unicode_whitespace_and_order():
    composed = baseline.row_list_digest([" Café ", "A"])
    decomposed = baseline.row_list_digest(["A", "Cafe\u0301"])
    assert composed == decomposed
    assert baseline.row_list_digest(["A", "B"]) == baseline.row_list_digest(["B", "A"])
    assert baseline.row_list_digest(["A", "B"], limit=1) != baseline.row_list_digest(["B", "A"], limit=1)


def test_dom_fingerprint_tracks_structure_not_dynamic_text():
    row = {
        "tag": "A",
        "parent": "DIV",
        "sibling": 0,
        "classes": ["invoice"],
        "children": ["SPAN"],
    }
    assert baseline.dom_fingerprint([row]) == baseline.dom_fingerprint([dict(row)])
    assert baseline.dom_fingerprint([row]) != baseline.dom_fingerprint([
        dict(row, classes=["invoice", "redesigned"])
    ])
    assert baseline.dom_fingerprint([row]) != baseline.dom_fingerprint([
        dict(row, children=["SPAN", "BUTTON"])
    ])


def test_evaluate_all_warning_conditions_and_boundaries():
    now = datetime(2026, 2, 15)
    changed = evidence(count=3, dom="new-dom", rows="new-rows")
    assert baseline.evaluate_baseline(task(), changed, now) == [
        "drift_warning", "redesign_warning", "stale"
    ]
    exact_threshold = task(last_new_doc_at=(now - timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S"))
    assert baseline.evaluate_baseline(exact_threshold, evidence(), now) == []
    decreased = evidence(count=1)
    assert baseline.evaluate_baseline(task(last_new_doc_at=now.strftime("%Y-%m-%d %H:%M:%S")), decreased, now) == []
    assert baseline.evaluate_baseline(task(stale_after_days=0), changed, now) == [
        "drift_warning", "redesign_warning"
    ]
    assert baseline.evaluate_baseline(task(stale_after_days=None), changed, now) == [
        "drift_warning", "redesign_warning"
    ]
    assert baseline.evaluate_baseline({}, changed, now) == []


def test_evaluate_accepts_sqlite_rows():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT 2 AS last_candidate_count, 'dom' AS last_dom_fingerprint, "
            "'rows' AS row_list_digest, NULL AS last_new_doc_at, "
            "40 AS stale_after_days"
        ).fetchone()
        assert baseline.evaluate_baseline(row, evidence(), datetime(2026, 2, 15)) == []
    finally:
        connection.close()


def test_advancement_only_advances_allowed_fields():
    ended = "2026-02-01 00:00:00"
    assert baseline.advancement("new_documents", evidence(), [], ended) == {
        "last_new_doc_at": ended,
        "last_candidate_count": 2,
        "last_dom_fingerprint": "dom",
        "row_list_digest": "rows",
    }
    assert baseline.advancement("new_documents", evidence(), ["drift_warning"], ended) == {
        "last_new_doc_at": ended
    }
    assert baseline.advancement("duplicates_only", evidence(), [], ended) == {}
    assert baseline.advancement("duplicates_only", evidence(), ["stale"], ended) == {}


def test_evidence_document_marks_neutral_snapshot_counts():
    assert baseline.evidence_document([])["reason"] == "no_bounded_collection"
    multiple = baseline.evidence_document([evidence(), evidence()])
    assert multiple["evaluated"] is False
    assert multiple["reason"] == "multiple_bounded_actions"
    single = baseline.evidence_document([evidence()])
    assert single["evaluated"] is True
    assert single["snapshots"] == [evidence()]


def test_unsupported_structure_readback_is_neutral():
    class Locator:
        def evaluate_all(self, _script, _argument):
            return ["one"]

    snapshot = baseline.capture(Locator(), ["one"])
    assert snapshot["supported"] is False
    document = baseline.evidence_document([baseline.public_evidence(snapshot)])
    assert document["evaluated"] is False
    assert document["reason"] == "unsupported_evidence"


def test_migration_finalization_and_accept_aspects(tmp_path):
    db = Database(tmp_path / "baseline.sqlite")
    task_id = db.create_task("svc", "user")
    assert db.get_task(task_id)["stale_after_days"] == 40
    db.update_task(task_id, stale_after_days=None)
    assert db.get_task(task_id)["stale_after_days"] is None
    db.update_task(task_id, stale_after_days=0)
    assert db.get_task(task_id)["stale_after_days"] == 0
    with pytest.raises(ValueError):
        db.update_task(task_id, stale_after_days=-1)
    with pytest.raises(ValueError):
        db.update_task(task_id, stale_after_days=True)

    run_id = db.create_run(task_id)
    db.set_run_vnc_password(run_id, "secret")
    snapshot = evidence(count=3, dom="new-dom", rows="new-rows")
    document = baseline.evidence_document([snapshot])
    ended = "2026-02-01 00:00:00"
    fields = baseline.advancement("new_documents", snapshot, [], ended)
    db.finalize_run_baseline(
        run_id, task_id, result="success", ended_at=ended,
        collection_outcome="new_documents", date_from="2026-01-01",
        evidence_document=document, warnings=[], task_fields=fields)
    assert db.get_run_vnc_password(run_id) is None
    assert db.get_task(task_id)["last_candidate_count"] == 3
    assert json.loads(db.get_run(run_id)["baseline_evidence_json"])["evaluated"] is True

    db.update_task(
        task_id,
        last_candidate_count=2,
        last_dom_fingerprint="dom",
        row_list_digest="rows",
        last_new_doc_at="2020-01-01 00:00:00",
    )
    warning_run = db.create_run(task_id)
    warning_document = baseline.evidence_document([snapshot])
    db.finalize_run_baseline(
        warning_run, task_id, result="success", ended_at=ended,
        collection_outcome="duplicates_only", date_from="2026-01-01",
        evidence_document=warning_document,
        warnings=["drift_warning", "redesign_warning", "stale"],
        task_fields={})
    assert db.get_task(task_id)["last_candidate_count"] == 2

    result = db.accept_baseline_warning(task_id, warning_run, "drift_warning")
    accepted = db.get_task(task_id)
    assert accepted["last_candidate_count"] == 3
    assert accepted["row_list_digest"] == "new-rows"
    assert accepted["last_dom_fingerprint"] == "dom"
    assert accepted["last_new_doc_at"] == "2020-01-01 00:00:00"
    assert result["warnings"] == ["redesign_warning", "stale"]
    db.accept_baseline_warning(task_id, warning_run, "redesign_warning")
    assert db.get_task(task_id)["last_dom_fingerprint"] == "new-dom"
    assert db.get_task(task_id)["last_candidate_count"] == 3
    db.accept_baseline_warning(task_id, warning_run, "stale")
    assert db.get_task(task_id)["last_new_doc_at"] != "2020-01-01 00:00:00"
    assert db.get_run(warning_run)["warnings_json"] == "[]"
    assert len(db.list_baseline_events(task_id)) == 3
    with pytest.raises(ValueError, match="not active"):
        db.accept_baseline_warning(task_id, warning_run, "stale")
    with pytest.raises(ValueError, match="latest"):
        db.accept_baseline_warning(task_id, run_id, "drift_warning")
    db.close()

    reopened = Database(tmp_path / "baseline.sqlite")
    reopened.close()
    reopened = Database(tmp_path / "baseline.sqlite")
    assert reopened.get_task(task_id)["last_candidate_count"] == 3
    reopened.close()


def test_guarded_migration_adds_baseline_schema_to_old_database(tmp_path):
    path = tmp_path / "old.sqlite"
    db = Database(path)
    task_id = db.create_task("svc", "user")
    db.create_run(task_id)
    db.close()
    raw = sqlite3.connect(path)
    raw.execute("DROP TABLE BaselineEvent")
    for column in ("last_new_doc_at", "last_candidate_count",
                   "last_dom_fingerprint", "row_list_digest", "stale_after_days"):
        raw.execute(f"ALTER TABLE Task DROP COLUMN {column}")
    for column in ("baseline_evidence_json", "warnings_json"):
        raw.execute(f"ALTER TABLE Run DROP COLUMN {column}")
    raw.commit()
    raw.close()

    migrated = Database(path)
    task = migrated.get_task(task_id)
    assert task["stale_after_days"] == 40
    assert task["last_candidate_count"] is None
    assert task["last_dom_fingerprint"] is None
    assert task["row_list_digest"] is None
    run = migrated.list_runs(task_id)[0]
    assert run["baseline_evidence_json"] is None
    assert run["warnings_json"] == "[]"
    assert migrated.list_baseline_events(task_id) == []
    migrated.close()
    migrated = Database(path)
    migrated.close()


def test_finalization_marks_zero_and_multiple_snapshots_neutral(tmp_path):
    db = Database(tmp_path / "neutral.sqlite")
    task_id = db.create_task("svc", "user")
    ctx = SimpleNamespace()
    document, warnings, fields = runner._baseline_finalization(
        db, task_id, ctx, "duplicates_only", "2026-02-01 00:00:00")
    assert document["reason"] == "no_bounded_collection"
    assert warnings == [] and fields == {}
    ctx.collection_evidence = [evidence(), evidence()]
    document, warnings, fields = runner._baseline_finalization(
        db, task_id, ctx, "duplicates_only", "2026-02-01 00:00:00")
    assert document["reason"] == "multiple_bounded_actions"
    assert warnings == [] and fields == {}
    db.close()


def test_ui_baseline_status_and_malformed_json():
    assert baseline_ui.status({"warnings_json": "[]", "baseline_evidence_json": None,
                               "collection_outcome": "duplicates_only"}) == (
                                   "duplicates_only", "green")
    assert baseline_ui.status({"warnings_json": '["stale"]',
                               "baseline_evidence_json": None}) == ("stale", "deep-orange")
    assert baseline_ui.status({"warnings_json": '["drift_warning"]',
                               "baseline_evidence_json": None}) == (
                                   "drift_warning", "orange")
    neutral = {"warnings_json": "[]",
               "baseline_evidence_json": json.dumps({"evaluated": False})}
    assert baseline_ui.status(neutral) == ("baseline not evaluated", "grey")
    assert baseline_ui.warnings({"warnings_json": "not-json"}) == []
    assert baseline_ui.evidence({"baseline_evidence_json": "not-json"}) is None


def test_dom_capture_aligns_visible_labels_and_excludes_dynamic_ids():
    fixture = Path(__file__).with_name("fixtures") / "dialog_rows.html"
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        page = browser.new_page()
        page.goto(fixture.as_uri())
        page.locator(".offer .details").first.click()
        locator = page.locator("dialog .invoice")
        labels = locator.all_text_contents()
        first = baseline.capture(locator, labels)
        assert first["candidate_count"] == 2
        assert set(baseline.public_evidence(first)) == {
            "candidate_count", "dom_fingerprint", "row_list_digest"
        }
        original_dom = first["dom_fingerprint"]
        locator.first.evaluate("element => element.id = 'dynamic-id'")
        assert baseline.capture(locator, labels)["dom_fingerprint"] == original_dom
        locator.first.evaluate("element => element.classList.add('redesigned')")
        assert baseline.capture(locator, labels)["dom_fingerprint"] != original_dom
        page.locator(".dismiss").click()
        page.locator(".offer .details").nth(1).click()
        second = baseline.capture(locator, locator.all_text_contents())
        combined = baseline.combine([first, second])
        assert combined["candidate_count"] == 4
        assert set(combined) == {"candidate_count", "dom_fingerprint", "row_list_digest"}
        browser.close()
