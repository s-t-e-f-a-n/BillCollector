import json
import sqlite3
import sys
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


def order_pattern(direction="desc", anomalies=None, window=None):
    return {
        "direction": direction,
        "anomalies": list(anomalies or ["News and notices"]),
        "window": list(window or ["2026-10-01", "2026-12-01"]),
    }


def compare_order_patterns(stored, observed):
    differences = []
    if (stored["direction"] != "mixed" and observed["direction"] != "mixed"
            and stored["direction"] != observed["direction"]):
        differences.append("direction_flip")
    if sorted(stored["anomalies"]) != sorted(observed["anomalies"]):
        differences.append("anomaly_delta")
    if observed["window"][0] < stored["window"][0]:
        differences.append("out_of_window")
    return differences


def install_order_comparator(monkeypatch, comparator=compare_order_patterns):
    monkeypatch.setitem(
        sys.modules, "billcollector.documents",
        SimpleNamespace(compare_order_pattern=comparator))


def finalize_order_run(db, task_id, observation, outcome="duplicates_only"):
    task_row = db.get_task(task_id)
    stored_json = task_row["date_order_pattern_json"]
    stored = json.loads(stored_json) if stored_json else None
    warnings, pattern = baseline.evaluate_date_order(stored, observation, outcome)
    document = baseline.evidence_document([evidence()])
    document["date_order"] = observation
    fields = {} if pattern is None else {"date_order_pattern_json": pattern}
    run_id = db.create_run(task_id)
    db.finalize_run_baseline(
        run_id, task_id, result="success", ended_at="2026-02-01 00:00:00",
        collection_outcome=outcome, date_from=None,
        evidence_document=document, warnings=warnings, task_fields=fields)
    return run_id


def stored_order_pattern(db, task_id):
    value = db.get_task(task_id)["date_order_pattern_json"]
    return json.loads(value) if value else None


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


def test_date_order_warning_join_aspect_contract():
    assert baseline.DATE_ORDER_WARNING == "date_order_warning"
    assert baseline.DATE_ORDER_WARNING in baseline.WARNING_ORDER
    assert baseline.ACCEPT_FIELDS[baseline.DATE_ORDER_WARNING] == (
        "date_order_pattern_json",)
    assert baseline.ACCEPT_EVIDENCE_FIELDS[baseline.DATE_ORDER_WARNING] == {
        "date_order_pattern_json": "date_order"
    }


@pytest.mark.parametrize("outcome", ["new_documents", "duplicates_only", "proved_empty"])
def test_date_order_initializes_on_every_healthy_outcome(outcome):
    observed = order_pattern()
    assert baseline.evaluate_date_order(None, observed, outcome) == ([], observed)


@pytest.mark.parametrize("outcome", ["failed", "partial", "cancelled"])
def test_date_order_ignores_unhealthy_outcomes(outcome):
    assert baseline.evaluate_date_order(None, order_pattern(), outcome) == ([], None)
    assert baseline.evaluate_date_order(order_pattern(), order_pattern(), outcome) == ([], None)


def test_date_order_is_neutral_without_an_observation():
    assert baseline.evaluate_date_order(
        order_pattern(), None, "duplicates_only") == ([], None)


def test_date_order_handles_malformed_patterns_without_aborting():
    observed = order_pattern()
    malformed_stored = {**order_pattern(), "anomalies": None}
    malformed_observed = {**order_pattern(), "anomalies": None}
    assert baseline.evaluate_date_order(
        malformed_stored, observed, "duplicates_only") == ([], observed)
    assert baseline.evaluate_date_order(
        order_pattern(), malformed_observed, "duplicates_only") == ([], None)


@pytest.mark.parametrize("outcome", ["new_documents", "duplicates_only", "proved_empty"])
def test_date_order_clean_run_advances_the_observation(monkeypatch, outcome):
    install_order_comparator(monkeypatch, lambda _stored, _observed: [])
    stored = order_pattern()
    observed = order_pattern(window=["2026-10-01", "2027-01-01"])
    assert baseline.evaluate_date_order(stored, observed, outcome) == ([], observed)


@pytest.mark.parametrize("differences", [
    ["direction_flip"],
    ["anomaly_delta"],
    ["out_of_window"],
    ["direction_flip", "anomaly_delta", "out_of_window"],
])
def test_date_order_warning_never_advances(monkeypatch, differences):
    install_order_comparator(monkeypatch, lambda _stored, _observed: differences)
    assert baseline.evaluate_date_order(
        order_pattern(), order_pattern(direction="asc"), "new_documents"
    ) == ([baseline.DATE_ORDER_WARNING], None)


def test_date_order_persistence_sequence(tmp_path, monkeypatch):
    install_order_comparator(monkeypatch)
    db = Database(tmp_path / "date-order.sqlite")
    task_id = db.create_task("svc", "user")
    original = order_pattern()
    flipped = order_pattern(direction="asc")

    initialize_run = finalize_order_run(db, task_id, original)
    assert json.loads(db.get_run(initialize_run)["warnings_json"]) == []
    assert stored_order_pattern(db, task_id) == original

    db.update_task(
        task_id, last_candidate_count=7, last_dom_fingerprint="keep-dom",
        row_list_digest="keep-rows", last_new_doc_at="2020-01-01 00:00:00")
    first_flip = finalize_order_run(db, task_id, flipped)
    assert json.loads(db.get_run(first_flip)["warnings_json"]) == [
        baseline.DATE_ORDER_WARNING]
    assert stored_order_pattern(db, task_id) == original

    repeated_flip = finalize_order_run(db, task_id, flipped)
    assert json.loads(db.get_run(repeated_flip)["warnings_json"]) == [
        baseline.DATE_ORDER_WARNING]
    assert stored_order_pattern(db, task_id) == original

    accepted = db.accept_baseline_warning(
        task_id, repeated_flip, baseline.DATE_ORDER_WARNING)
    assert accepted["warnings"] == []
    assert json.loads(db.get_run(repeated_flip)["warnings_json"]) == []
    assert stored_order_pattern(db, task_id) == flipped
    task_row = db.get_task(task_id)
    assert task_row["last_candidate_count"] == 7
    assert task_row["last_dom_fingerprint"] == "keep-dom"
    assert task_row["row_list_digest"] == "keep-rows"
    assert task_row["last_new_doc_at"] == "2020-01-01 00:00:00"
    events = db.list_baseline_events(task_id)
    assert len(events) == 1
    assert events[0]["warning"] == baseline.DATE_ORDER_WARNING
    assert events[0]["run_id"] == repeated_flip
    assert baseline.evaluate_date_order(flipped, flipped, "duplicates_only") == (
        [], flipped)

    flip_back = finalize_order_run(db, task_id, original)
    assert json.loads(db.get_run(flip_back)["warnings_json"]) == [
        baseline.DATE_ORDER_WARNING]
    assert stored_order_pattern(db, task_id) == flipped

    transient_revert = finalize_order_run(db, task_id, flipped)
    assert json.loads(db.get_run(transient_revert)["warnings_json"]) == []
    assert stored_order_pattern(db, task_id) == flipped
    assert len(db.list_baseline_events(task_id)) == 1

    addition = order_pattern(
        direction="asc", window=["2026-10-01", "2027-01-01"])
    new_month = finalize_order_run(db, task_id, addition)
    assert json.loads(db.get_run(new_month)["warnings_json"]) == []
    assert stored_order_pattern(db, task_id) == addition
    assert len(db.list_baseline_events(task_id)) == 1
    db.close()


def test_date_order_accept_requires_top_level_evidence_and_latest_run(tmp_path):
    db = Database(tmp_path / "date-order-accept.sqlite")
    task_id = db.create_task("svc", "user")
    run_id = db.create_run(task_id)
    document = baseline.evidence_document([evidence()])
    db.finalize_run_baseline(
        run_id, task_id, result="success", ended_at="2026-02-01 00:00:00",
        collection_outcome="duplicates_only", date_from=None,
        evidence_document=document, warnings=[baseline.DATE_ORDER_WARNING],
        task_fields={})
    with pytest.raises(ValueError, match="date_order"):
        db.accept_baseline_warning(task_id, run_id, baseline.DATE_ORDER_WARNING)
    assert json.loads(db.get_run(run_id)["warnings_json"]) == [
        baseline.DATE_ORDER_WARNING]
    assert db.list_baseline_events(task_id) == []

    document["date_order"] = order_pattern(direction="asc")
    db.update_run(run_id, baseline_evidence_json=json.dumps(document))
    db.create_run(task_id)
    with pytest.raises(ValueError, match="latest"):
        db.accept_baseline_warning(task_id, run_id, baseline.DATE_ORDER_WARNING)
    assert db.list_baseline_events(task_id) == []
    db.close()


@pytest.mark.parametrize("snapshot_count", [0, 2])
def test_date_order_accept_is_independent_of_phase1_snapshot_count(
        tmp_path, snapshot_count):
    db = Database(tmp_path / f"date-order-accept-{snapshot_count}.sqlite")
    task_id = db.create_task("svc", "user")
    run_id = db.create_run(task_id)
    document = baseline.evidence_document(
        [evidence() for _index in range(snapshot_count)])
    observed = order_pattern(direction="asc")
    document["date_order"] = observed
    db.finalize_run_baseline(
        run_id, task_id, result="success", ended_at="2026-02-01 00:00:00",
        collection_outcome="duplicates_only", date_from=None,
        evidence_document=document,
        warnings=["drift_warning", baseline.DATE_ORDER_WARNING],
        task_fields={})

    result = db.accept_baseline_warning(
        task_id, run_id, baseline.DATE_ORDER_WARNING)
    assert result["warnings"] == ["drift_warning"]
    assert stored_order_pattern(db, task_id) == observed
    assert len(db.list_baseline_events(task_id)) == 1
    with pytest.raises(ValueError, match="one evaluated snapshot"):
        db.accept_baseline_warning(task_id, run_id, "drift_warning")
    assert len(db.list_baseline_events(task_id)) == 1
    db.close()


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
    assert baseline_ui.status({"warnings_json": '["date_order_warning"]',
                               "baseline_evidence_json": None}) == (
                                   "date_order_warning", "orange")
    clean_order = {
        "warnings_json": "[]",
        "collection_outcome": "duplicates_only",
        "baseline_evidence_json": json.dumps({
            "evaluated": False,
            "reason": "no_bounded_collection",
            "snapshots": [],
            "date_order": order_pattern(),
        }),
    }
    assert baseline_ui.status(clean_order) == ("duplicates_only", "green")
    assert baseline_ui.note(clean_order) == "Phase 1 baseline not evaluated"
    neutral = {"warnings_json": "[]",
               "baseline_evidence_json": json.dumps({"evaluated": False})}
    assert baseline_ui.status(neutral) == ("baseline not evaluated", "grey")
    neutral_order = {
        "warnings_json": "[]",
        "baseline_evidence_json": json.dumps({
            "evaluated": False, "snapshots": [], "date_order": None,
        }),
    }
    assert baseline_ui.status(neutral_order) == ("baseline not evaluated", "grey")
    assert baseline_ui.note(neutral_order) == "baseline not evaluated"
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
