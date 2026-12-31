"""Exercise the declarative dialog action through recipe dispatch and storage."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from playwright.sync_api import sync_playwright

from billcollector import downloads, egress, runner
from billcollector.db import Database
from billcollector.recipes import validate_recipe


HTML = Path(__file__).with_name("fixtures").joinpath("dialog_rows.html").read_bytes()
KEYS = [
    'data-bc-invoice-key=dialog-v1:["A","01"]',
    'data-bc-invoice-key=dialog-v1:["A","02"]',
    'data-bc-invoice-key=dialog-v1:["B","01"]',
    'data-bc-invoice-key=dialog-v1:["B","02"]',
]


def original(group, item):
    bom = b"\xef\xbb\xbf" if group == "B" else b""
    return bom + f"%PDF-1.4\n% synthetic {group}-{item}\n%%EOF\n".encode()


@pytest.fixture
def recipe():
    return yaml.safe_load("""
services:
  - serviceName: synthetic
    steps:
      - step: 1
        methods:
          - method: goto
            arguments: [{url: 'http://127.0.0.1/'}]
      - step: 2
        methods:
          - method: download_dialog_rows
            arguments:
              - rows: {selector: '.offer'}
                row_key: {attribute: data-reference}
                open: {selector: '.details'}
                dialog: {selector: 'dialog[open]'}
                items: {selector: '.invoice'}
                item_key: {cell_selector: 'span'}
                close: {selector: '.dismiss'}
                incremental: true
                allow_repeated_filenames: true
                max_rows: 5
                max_items: 10
                timeout_ms: 30000
                event_window_ms: 180
""")


@pytest.fixture
def step(recipe):
    return recipe["services"][0]["steps"][-1]


@pytest.fixture
def options(step):
    return step["methods"][0]["arguments"][0]


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        yield browser


@pytest.fixture
def session(browser, local_portal_policy):
    class Portal(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/":
                payload, mime = HTML, "text/html"
            elif url.path == "/document":
                args = parse_qs(url.query, keep_blank_values=True)
                payload = original(args["group"][0], args["item"][0])
                mime = "application/pdf"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            if mime == "application/pdf":
                self.send_header("Content-Disposition", 'attachment; filename="invoice.pdf"')
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    def loopback_only(host, port, **kwargs):
        if host != "127.0.0.1" or port != server.server_port:
            raise OSError("Only the synthetic portal is permitted")
        return socket.getaddrinfo(host, port, **kwargs)

    with ThreadingHTTPServer(("127.0.0.1", 0), Portal) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        policy = egress.EgressPolicy(resolver=loopback_only)
        with egress.EgressProxy(policy) as proxy:
            contexts = []

            def open_page():
                context = browser.new_context(
                    accept_downloads=True,
                    proxy={"server": proxy.url, "bypass": "<-loopback>"},
                )
                contexts.append(context)
                egress.install_context_egress(context, policy)
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                return page

            try:
                yield open_page
            finally:
                for context in contexts:
                    context.close()
                server.shutdown()
                worker.join()


@pytest.fixture
def invoke(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "CONSUMERS", [])
    db = Database(tmp_path / "test.sqlite")
    db.set_setting("download_dir", str(tmp_path / "consume"))
    task_id = db.create_task("synthetic", "fixture")

    def run(page, step, error=None):
        run_id = db.create_run(task_id)
        ctx = runner._RunContext(db.get_task(task_id), run_id, db, False, None, None)
        ctx.page = ctx.bcs.page = page
        ctx.context = page.context
        if error is None:
            runner._execute_step_with_pause(ctx, step, "synthetic")
        else:
            with pytest.raises(runner.StepAbortError, match=error):
                runner._execute_step_with_pause(ctx, step, "synthetic")
        rows = db.list_downloads(run_id=run_id)
        outcome = runner.derive_outcome(
            error is None, rows, False, all_items_known=ctx.all_items_known,
        )
        return rows, outcome

    try:
        yield run
    finally:
        db.close()


def test_collects_originals_after_auto_close_then_discovers_new_items(recipe, session, step, invoke):
    valid, error, _ = validate_recipe(yaml.safe_dump(recipe))
    assert valid, error
    page = session()
    rows, outcome = invoke(page, step)
    assert outcome == "new_documents"
    assert [row["source_key"] for row in rows] == KEYS
    assert {row["filename"] for row in rows} == {"invoice.pdf"}
    assert len({row["saved_path"] for row in rows}) == 4
    expected = [("A", "01"), ("A", "02"), ("B", "01"), ("B", "02")]
    assert [Path(row["saved_path"]).read_bytes() for row in rows] == [
        original(group, item) for group, item in expected
    ]
    assert page.evaluate("fixture.clicks") == [list(pair) for pair in expected]
    assert page.evaluate("fixture.opens") == ["A", "B", "A", "A", "B", "B"]
    assert page.locator("dialog[open]").count() == 0

    page = session()
    assert invoke(page, step) == ([], "duplicates_only")
    assert page.evaluate("fixture.opens") == ["A", "B"]
    assert page.evaluate("fixture.clicks") == []

    page = session()
    page.evaluate("fixture.offered.A.push('03')")
    rows, outcome = invoke(page, step)
    assert outcome == "new_documents"
    assert [row["source_key"] for row in rows] == ['data-bc-invoice-key=dialog-v1:["A","03"]']
    assert page.evaluate("fixture.clicks") == [["A", "03"]]


@pytest.mark.parametrize("field,value", [
    ("incremental", False),
    ("allow_repeated_filenames", "true"),
    ("timeout_ms", 180),
    ("max_items", 201),
    ("max_rows", 0),
    ("row_key", {"attribute": "data reference"}),
    ("rows", {"selector": "#delete"}),
    ("open", {"selector": "#delete"}),
    ("dialog", {"selector": "#delete"}),
    ("items", {"selector": "#delete"}),
    ("item_key", {"cell_selector": "#delete"}),
    ("close", {"selector": "#delete"}),
    ("steps", []),
])
def test_closed_options_and_selector_safety(recipe, options, field, value):
    options[field] = value
    assert not validate_recipe(yaml.safe_dump(recipe))[0]


@pytest.mark.parametrize("placement", ["chain", "nested", "login", "graceful", "notice_identity"])
def test_action_has_only_one_standalone_step(recipe, step, placement):
    steps = recipe["services"][0]["steps"]
    if placement == "chain":
        step["methods"].insert(0, {"method": "locator", "arguments": [{"selector": "body"}]})
    elif placement == "nested":
        steps[-1] = {"step": 2, "methods": [{"method": "expect_download"}], "steps": [step]}
    elif placement == "login":
        steps[-1] = {
            "step": 2,
            "methods": [{"method": "login"}],
            "phases": [{"submit": step, "success": {"locator": {"selector": "body"}}}],
        }
    elif placement == "graceful":
        step["graceful"] = True
    else:
        step["notice_identity"] = {"query_parameters": ["id"]}
    assert not validate_recipe(yaml.safe_dump(recipe))[0]


def test_batch_refuses_before_browser_start(recipe, caplog):
    from types import SimpleNamespace
    from BillCollectorServices_pw import perform_actions

    assert perform_actions(SimpleNamespace(yml=recipe)) == ([], True)
    assert "download_dialog_rows is unavailable in the legacy batch runner" in caplog.text


def test_key_encoding_trims_only_and_preserves_escapes(session, step, invoke):
    page = session()
    page.evaluate("""([outer, inner]) => {
        document.querySelectorAll('.offer')[1].remove();
        document.querySelector('.offer').dataset.reference = outer;
        fixture.offered.A = [inner, ' CAFÉ ', ' Café '];
    }""", ['  A"\\\u0001\tÉ  ', ' \tB\\ "漢\n字\r '])
    rows, _ = invoke(page, step)
    assert [row["source_key"] for row in rows] == [
        r'data-bc-invoice-key=dialog-v1:["A\"\\\u0001\tÉ","B\\ \"漢\n字"]',
        r'data-bc-invoice-key=dialog-v1:["A\"\\\u0001\tÉ","CAFÉ"]',
        r'data-bc-invoice-key=dialog-v1:["A\"\\\u0001\tÉ","Café"]',
    ]


@pytest.mark.parametrize("mode", ["exact", "component", "encoded"])
def test_key_length_limits_use_characters_of_the_encoded_value(session, step, invoke, mode):
    page = session()
    outer = "é" * (201 if mode == "component" else 200)
    suffix = "zz" if mode == "encoded" else "z"
    inner = "\\" * 147 + suffix
    value = 'dialog-v1:["' + outer + '","' + r'\\' * 147 + suffix + '"]'
    page.evaluate("""([outer, inner]) => {
        document.querySelectorAll('.offer')[1].remove();
        document.querySelector('.offer').dataset.reference = outer;
        fixture.offered.A = [inner];
    }""", [outer, inner])
    if mode == "exact":
        rows, _ = invoke(page, step)
        assert len(value) == 512
        assert [row["source_key"] for row in rows] == ["data-bc-invoice-key=" + value]
    else:
        if mode == "encoded":
            assert len(outer) <= 200 and len(inner) <= 200
            assert len(value) == 513
        reason = "overlong key" if mode == "component" else "exceeds 512"
        assert invoke(page, step, reason) == ([], "failed")
        assert page.evaluate("fixture.clicks") == []


def test_same_content_keeps_all_keys_but_only_publishes_once(session, step, invoke):
    page = session()
    page.evaluate("() => { fixture.onItem = () => fixture.emit('A', '01'); }")
    rows, outcome = invoke(page, step)
    assert outcome == "new_documents"
    assert [row["source_key"] for row in rows] == KEYS
    assert [row["duplicate_of_id"] for row in rows] == [None] + [rows[0]["id"]] * 3
    assert {row["saved_path"] for row in rows} == {rows[0]["saved_path"]}
    page = session()
    assert invoke(page, step) == ([], "duplicates_only")
    assert page.evaluate("fixture.clicks") == []


def test_repeated_filenames_are_rejected_by_default(session, step, options, invoke):
    del options["allow_repeated_filenames"]
    page = session()
    rows, outcome = invoke(page, step, "duplicate suggested filename")
    assert outcome == "partial"
    assert [row["source_key"] for row in rows] == KEYS[:1]
    assert page.evaluate("fixture.clicks") == [["A", "01"], ["A", "02"]]


@pytest.mark.parametrize("mutation,error,opens", [
    ("document.querySelector('.offer').removeAttribute('data-reference')", "missing", 0),
    ("document.querySelector('.offer').dataset.reference = ' B '", "duplicate keys", 0),
    ("document.querySelector('.offer').hidden = true", "offered row", 0),
    ("document.querySelector('.details').remove()", "open control", 0),
    ("document.querySelector('.details').after(document.querySelector('.details').cloneNode())",
     "open control", 0),
    ("fixture.offered.B = ['01', ' 01 ']", "duplicate keys", 2),
    ("fixture.offered.B = ['  ']", "missing", 2),
    ("fixture.offered.B = []", "empty or over", 2),
    ("fixture.onOpen = (g, d) => { if (g === 'B') d.querySelector('.invoice').hidden = true; }",
     "offered item", 2),
    ("fixture.onOpen = (g, d) => { if (g === 'B') d.querySelector('.invoice').disabled = true; }",
     "offered item", 2),
    ("fixture.onOpen = (g, d) => d.querySelector('span').after(d.querySelector('span').cloneNode())",
     "key cell", 1),
    ("fixture.onOpen = (g, d) => d.querySelector('.dismiss').remove()", "close control", 1),
    ("fixture.onOpen = (g, d) => d.querySelector('.dismiss').after(d.querySelector('.dismiss').cloneNode())",
     "close control", 1),
    ("""fixture.onOpen = (g, d) => {
        d.querySelector('.dismiss').remove();
        d.querySelector('.invoice').classList.add('dismiss');
    }""", "close control overlaps", 1),
    ("fixture.onOpen = (g, d) => d.after(d.cloneNode(true))", "dialog is hidden or ambiguous", 1),
    ("fixture.onOpen = (g, d) => d.style.visibility = 'hidden'", "dialog is hidden or ambiguous", 1),
    ("document.querySelector('dialog').showModal()", "already open", 0),
    ("fixture.onClose = () => document.querySelector('.offer').dataset.reference = 'C'",
     "outer inventory drifted", 1),
    ("""fixture.onOpen = (g, d) => {
        if (fixture.opens.length === 3) d.querySelector('span').textContent = 'different';
    }""", "items inventory drifted", 3),
])
def test_preflight_faults_never_dispatch_an_invoice(session, step, invoke, mutation, error, opens):
    page = session()
    page.evaluate("() => { " + mutation + "; }")
    assert invoke(page, step, error) == ([], "failed")
    assert len(page.evaluate("fixture.opens")) == opens
    assert page.evaluate("fixture.clicks") == []


def test_limits_and_actionability_apply_to_known_items(session, step, options, invoke):
    page = session()
    assert invoke(page, step)[1] == "new_documents"

    page = session()
    options["max_rows"] = 1
    assert invoke(page, step, "outer inventory is empty or over") == ([], "failed")
    assert page.evaluate("fixture.opens") == []
    options["max_rows"] = 5

    page = session()
    options["max_items"] = 3
    assert invoke(page, step, "inner inventory is empty or over") == ([], "failed")
    assert page.evaluate("fixture.clicks") == []
    options["max_items"] = 10

    page = session()
    page.evaluate("() => { fixture.onOpen = (g, d) => d.querySelector('.invoice').hidden = true; }")
    assert invoke(page, step, "offered item") == ([], "failed")
    assert page.evaluate("fixture.clicks") == []


def test_drift_after_auto_close_keeps_earlier_commit_without_replay(session, step, invoke):
    page = session()
    page.evaluate("""fixture.onOpen = (g, d) => {
        if (fixture.opens.length === 4) d.querySelector('span').textContent = 'drift';
    }""")
    rows, outcome = invoke(page, step, "items inventory drifted")
    assert outcome == "partial"
    assert [row["source_key"] for row in rows] == KEYS[:1]
    assert page.evaluate("fixture.clicks") == [["A", "01"]]
    assert page.locator("dialog[open]").count() == 0

    page = session()
    rows, outcome = invoke(page, step)
    assert outcome == "new_documents"
    assert [row["source_key"] for row in rows] == KEYS[1:]
    assert page.evaluate("fixture.clicks") == [["A", "02"], ["B", "01"], ["B", "02"]]


@pytest.mark.parametrize("transition", ["open", "reopen", "close"])
def test_transitions_reject_unsolicited_downloads(session, step, invoke, transition):
    page = session()
    page.evaluate("""transition => {
        const late = () => setTimeout(() => fixture.emit('A', '01'), 70);
        if (transition === 'close') fixture.onClose = late;
        else fixture.onOpen = () => {
            if (transition === 'open' || fixture.opens.length === 3) late();
        };
    }""", transition)
    assert invoke(page, step, "unexpected download outside") == ([], "failed")
    assert page.evaluate("fixture.clicks") == []
    assert page.locator("dialog[open]").count() == 0


@pytest.mark.parametrize("delay,error,committed", [
    (100, "produced 2 files", 0),
    (390, "unexpected download outside", 1),
])
def test_full_event_window_and_late_event_guard(session, step, options, invoke, delay, error, committed):
    options["event_window_ms"] = 300
    page = session()
    page.evaluate("""delay => {
        fixture.onItem = (g, i) => {
            fixture.emit(g, i);
            setTimeout(() => fixture.emit(g, 'extra'), delay);
        };
    }""", delay)
    rows, _ = invoke(page, step, error)
    assert [row["source_key"] for row in rows] == KEYS[:committed]
    assert page.evaluate("fixture.clicks") == [["A", "01"]]


@pytest.mark.parametrize("broken_close", [False, True])
def test_missing_event_is_not_replayed_and_cleanup_preserves_primary_error(
    session, step, invoke, broken_close,
):
    page = session()
    page.evaluate("""broken => {
        fixture.autoClose = false;
        fixture.onItem = (g, i) => {
            if (i === '01') fixture.emit(g, i);
            else if (broken) document.querySelector('.dismiss').remove();
        };
    }""", broken_close)
    rows, outcome = invoke(page, step, "produced 0 files")
    assert outcome == "partial"
    assert [row["source_key"] for row in rows] == KEYS[:1]
    assert page.evaluate("fixture.clicks") == [["A", "01"], ["A", "02"]]
    assert page.locator("dialog[open]").count() == int(broken_close)


def test_same_page_action_rejects_popup(session, step, invoke):
    page = session()
    page.evaluate("() => { fixture.onOpen = () => window.open('about:blank'); }")
    assert invoke(page, step, "without popups") == ([], "failed")
    assert page.evaluate("fixture.clicks") == []


def test_deadline_bounds_the_wait_for_a_fresh_dialog(session, step, options, invoke):
    options["timeout_ms"] = 600
    page = session()
    page.evaluate("() => { fixture.onOpen = (g, d) => d.close(); }")
    assert invoke(page, step, "timed out") == ([], "failed")
    assert page.evaluate("fixture.opens") == ["A"]
    assert page.evaluate("fixture.clicks") == []


def test_baseline_evidence_includes_known_items(session, step, invoke, monkeypatch):
    contexts = []
    original = runner._RunContext

    def capture(*args):
        ctx = original(*args)
        contexts.append(ctx)
        return ctx

    monkeypatch.setattr(runner, "_RunContext", capture)
    page = session()
    _, outcome = invoke(page, step)
    assert outcome == "new_documents"
    page = session()
    assert invoke(page, step) == ([], "duplicates_only")
    page = session()
    page.evaluate("fixture.offered.A.push('03')")
    _, outcome = invoke(page, step)
    assert outcome == "new_documents"

    snapshots = [ctx.collection_evidence for ctx in contexts]
    assert len(snapshots) == 3
    assert all(len(items) == 1 for items in snapshots)
    assert [items[0]["candidate_count"] for items in snapshots] == [4, 4, 5]
    assert snapshots[0][0]["row_list_digest"] == snapshots[1][0]["row_list_digest"]
    assert snapshots[1][0]["row_list_digest"] != snapshots[2][0]["row_list_digest"]
