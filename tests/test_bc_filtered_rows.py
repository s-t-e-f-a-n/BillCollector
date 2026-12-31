"""Contract checks for the declarative filtered invoice action."""

import io
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import pytest
import yaml
from playwright.sync_api import sync_playwright

from billcollector.collection import CollectionError
from billcollector.filtered_rows import collect_filtered_rows

from billcollector.recipes import validate_recipe


FIXTURE = Path(__file__).parent / "fixtures" / "filtered_rows.yaml"


@pytest.fixture
def recipe():
    return yaml.safe_load(FIXTURE.read_text())


def test_filtered_rows_is_a_standalone_closed_method(recipe):
    valid, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert valid, error
    step = recipe["services"][0]["steps"][-1]
    step["graceful"] = True
    assert not validate_recipe(yaml.safe_dump(recipe))[0]


def options_of(recipe):
    return recipe["services"][0]["steps"][-1]["methods"][0]["arguments"][0]


@pytest.mark.parametrize("ready", [None, "", " ", "x" * 513, "#delete"])
def test_schema_and_safety_reject_invalid_ready_selector(recipe, ready):
    options_of(recipe)["ready_selector"] = ready
    assert not validate_recipe(yaml.safe_dump(recipe))[0]


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as browser:
            yield browser


@pytest.fixture
def portal(browser, tmp_path):
    contexts = []
    calls = []
    saved = []
    faults = {}
    html = FIXTURE.with_suffix(".html").read_text()
    expected = {
        ("CTR-A", "01"): ("CTR-A_20260115.pdf", b"%PDF-1.4\nfixture one"),
        ("CTR-B", "01"): ("CTR-B_20260120.pdf", b"\xef\xbb\xbf%PDF-1.4\nfixture two"),
        ("CTR-A", "02"): ("CTR-A_20260215.pdf", b"%PDF-1.4\nfixture three"),
    }

    def respond(route):
        url = urlsplit(route.request.url)
        if url.path == "/":
            route.fulfill(content_type="text/html", body=html)
            return
        assert url.path == "/archive"
        args = parse_qs(url.query)
        contract, month = args["contract"][0], args["month"][0]
        calls.append((contract, args["year"][0], month, args["format"][0]))
        name, payload = expected[faults.get((contract, month), (contract, month))]
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr(name, payload)
        route.fulfill(body=stream.getvalue(), headers={
            "Content-Type": "application/zip", "Content-Disposition": 'attachment; filename="invoices.zip"',
        })

    def session():
        context = browser.new_context(accept_downloads=True)
        contexts.append(context)
        context.route("https://fixture.invalid/**", respond)
        page = context.new_page()
        page.goto("https://fixture.invalid/")
        return page

    def save(document, *, source_key):
        path = tmp_path / "captured.pdf"
        document.save_as(path)
        saved.append((source_key, path.read_bytes()))
        return source_key

    yield session, save, calls, saved, faults
    for context in contexts:
        context.close()


KEYS = [
    "data-bc-invoice-key=CTR-A:2026-01-15",
    "data-bc-invoice-key=CTR-B:2026-01-20",
    "data-bc-invoice-key=CTR-A:2026-02-15",
]


@pytest.mark.parametrize("ready", [False, True])
def test_filtered_zip_verifies_exact_keys_and_repeats_zero(portal, recipe, ready):
    session, save, calls, saved, _ = portal
    opts = options_of(recipe)
    if ready:
        opts["ready_selector"] = "#ready"
    page = session()
    assert collect_filtered_rows(page, page.context, save, opts, set()) == KEYS
    assert calls == [("CTR-A", "2026", "01", "PDF"), ("CTR-B", "2026", "01", "PDF"),
                     ("CTR-A", "2026", "02", "PDF")]
    assert saved[1] == (KEYS[1], b"\xef\xbb\xbf%PDF-1.4\nfixture two")
    page = session()
    assert collect_filtered_rows(page, page.context, save, opts, {k.split("=", 1)[1] for k in KEYS}) == []
    assert len(calls) == len(saved) == 3


@pytest.mark.parametrize("fault", ["known-option", "same-month", "invalid-selector", "stale-marker", "duplicate-marker"])
def test_preflight_fault_sends_nothing_even_with_known_rows(portal, recipe, fault):
    session, save, calls, saved, _ = portal
    opts = options_of(recipe)
    page = session()
    if fault == "known-option":
        page.locator('#month option[value="02"]').evaluate("node => node.remove()")
    elif fault == "same-month":
        page.locator(".date").last.evaluate("node => node.textContent = '16/01/2026'")
    else:
        opts["ready_selector"] = "#ready"
        if fault == "invalid-selector":
            opts["ready_selector"] = "["
        elif fault == "stale-marker":
            page.evaluate("window.fixture.staleMarker = true")
            opts["timeout_ms"] = 2500
        elif fault == "duplicate-marker":
            page.locator("#ready").evaluate("node => node.after(node.cloneNode(true))")
    with pytest.raises(CollectionError):
        collect_filtered_rows(page, page.context, save, opts, {"CTR-A:2026-02-15"})
    assert calls == saved == []


def test_stale_zip_stops_without_a_key_or_resubmit_then_resumes(portal, recipe):
    session, save, calls, saved, faults = portal
    opts = options_of(recipe)
    faults[("CTR-B", "01")] = ("CTR-A", "01")
    page = session()
    with pytest.raises(CollectionError, match="ZIP member"):
        collect_filtered_rows(page, page.context, save, opts, set())
    assert len(calls) == 2
    assert [key for key, _ in saved] == KEYS[:1]

    faults.clear()
    page = session()
    assert collect_filtered_rows(page, page.context, save, opts, {"CTR-A:2026-01-15"}) == KEYS[1:]
    assert len(calls) == 4
    assert [key for key, _ in saved] == KEYS


def test_runner_reuses_persisted_keys_on_a_fresh_context(portal, recipe, tmp_path, monkeypatch):
    from billcollector import downloads, runner
    from billcollector.db import Database

    session, _, calls, _, _ = portal
    monkeypatch.setattr(downloads, "CONSUMERS", [])
    path = tmp_path / "test.sqlite"
    for expected in (3, 0):
        db = Database(path)
        try:
            if expected:
                db.set_setting("download_dir", str(tmp_path / "consume"))
                task_id = db.create_task("synthetic", "fixture")
            page = session()
            run = db.create_run(task_id)
            ctx = runner._RunContext(db.get_task(task_id), run, db, False, None, None)
            ctx.page = ctx.bcs.page = page
            ctx.context = page.context
            step = recipe["services"][0]["steps"][-1]
            runner._process_step(ctx.bcs, step, runner._collection_actions(ctx, step))
            assert len(db.list_downloads(run_id=run)) == expected
            assert db.known_source_keys(task_id) == set(KEYS)
            assert ctx.all_items_known is (expected == 0)
        finally:
            db.close()
    assert len(calls) == 3


def test_filtered_evidence_callback_includes_known_items(portal, recipe):
    session, save, _, _, _ = portal
    options = options_of(recipe)
    seen = []
    page = session()
    assert collect_filtered_rows(
        page, page.context, save, options, set(),
        evidence_callback=seen.append,
    ) == KEYS
    known = {key.split("=", 1)[1] for key in KEYS}
    page = session()
    assert collect_filtered_rows(
        page, page.context, save, options, known,
        evidence_callback=seen.append,
    ) == []
    assert len(seen) == 2
    assert [snapshot["candidate_count"] for snapshot in seen] == [3, 3]
    assert seen[0]["row_list_digest"] == seen[1]["row_list_digest"]
