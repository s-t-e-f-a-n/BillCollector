"""Browser happy-path and failure-matrix tests for the bind_invoice_keys
contract (C3b3c/C3b3d).

The mock portal's public ``bindportal`` site (no session, no login step)
serves listing shapes for the parameter matrix: a table of ``tr`` rows
with a raw row-cell reference, an accordion ``li`` list with a French
month-year period element (cell-selector derivation, text-node join,
expand), and a dynamic listing whose second row is injected after load
(rebind_on_change); plus the failure-matrix pages: a duplicate-key table
(require_unique), and a single row whose reference is one character over
the untrusted-key bound (the end-to-end bound refusal). The direct tests
call the daemon collection code on a real headless Chromium; the
integration tests run the whole recipe through the runner and check the
persisted source keys (happy path) or the structured step error (bound
refusal).
"""

import json
import socket
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import uvicorn

from billcollector import collection, config, runner
from billcollector.db import Database
from billcollector.recipes import load_recipe
from tests.mock_portal.app import create_app

KEY_ATTRIBUTE = "data-bc-invoice-key"
TIMEOUT = 10_000

RECIPE = """\
services:
- serviceName: bindportal
  description: Loopback bind fixture; no login.
  steps:
  - step: 1
    description: Open the bind fixture listing.
    methods:
    - method: goto
      arguments:
      - url: http://127.0.0.1:8787/bindportal/table
  - step: 2
    description: Bind the row reference to every download control.
    methods:
    - method: bind_invoice_keys
      arguments:
      - locator:
          selector: a.svg-link
        key_from:
          row_cell: 1
  - step: 3
    description: Download every bound invoice PDF.
    methods:
    - method: locator
      arguments:
      - selector: a.svg-link
    - method: download_all
      arguments:
      - key_attribute: data-bc-invoice-key
        max_items: 10
        timeout_ms: 30000
        event_window_ms: 5000
        incremental: true
"""


@pytest.fixture
def portal():
    # Bind first so no other test can take the chosen loopback port.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        assert not thread.is_alive()


@pytest.fixture
def page(portal):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        page.route(
            "**/*",
            lambda route: route.continue_()
            if urlsplit(route.request.url).hostname == "127.0.0.1"
            else route.abort(),
        )
        page.set_default_timeout(TIMEOUT)
        yield page
        browser.close()


def url(portal, path):
    return f"http://127.0.0.1:{portal}{path}"


def test_row_cell_raw_bind_binds_every_control(page, portal):
    page.goto(url(portal, "/bindportal/table"))
    keys = collection.bind_invoice_keys(page, {
        "locator": {"selector": "a.svg-link"},
        "key_from": {"row_cell": 1},
    })
    assert keys == ["2026-06", "2026-07"]
    handles = page.locator("a.svg-link").element_handles()
    assert [handle.get_attribute(KEY_ATTRIBUTE) for handle in handles] == keys


def test_cell_selector_text_node_join_and_month_year(page, portal):
    page.goto(url(portal, "/bindportal/list"))
    keys = collection.bind_invoice_keys(page, {
        "locator": {"selector": "a.btn_download"},
        "key_from": {"cell_selector": ".InvoiceInfo-list-item-period"},
        "key_format": "month_year",
    })
    # The first period element splits "février 2026" into two direct text
    # nodes around an <i>; the join (plus NFD stripping) still yields the
    # same key as the single-text-node items.
    assert keys == ["2026-02", "2026-07", "2026-08"]
    handles = page.locator("a.btn_download").element_handles()
    assert [handle.get_attribute(KEY_ATTRIBUTE) for handle in handles] == keys


def test_expand_opens_the_accordion_before_the_bind(page, portal):
    page.goto(url(portal, "/bindportal/list"))
    accordion = page.locator("div.listblock.accordion")
    assert accordion.get_attribute("class") == "listblock accordion closed"
    assert not page.locator("a.btn_download").first.is_visible()
    keys = collection.bind_invoice_keys(page, {
        "locator": {"selector": "a.btn_download"},
        "key_from": {"row_cell": 1},
        "key_format": "month_year",
        "expand": {
            "selector": "div.listblock.accordion.closed",
            "class_from": "closed",
            "class_to": "open",
        },
    })
    assert keys == ["2026-02", "2026-07", "2026-08"]
    assert accordion.get_attribute("class") == "listblock accordion open"
    first = page.locator("a.btn_download").first
    assert first.is_visible()
    assert first.get_attribute(KEY_ATTRIBUTE) == "2026-02"


def test_rebind_on_change_binds_a_row_injected_after_load(page, portal):
    page.goto(url(portal, "/bindportal/dynamic"))
    keys = collection.bind_invoice_keys(page, {
        "locator": {"selector": "a.svg-link"},
        "key_from": {"row_cell": 1},
        "rebind_on_change": True,
    })
    # The initial bind runs before the client-side injection (1000 ms).
    assert keys == ["2026-06"]
    page.wait_for_function(
        "(attribute) => {"
        "  const links = document.querySelectorAll('a.svg-link');"
        "  return links.length >= 2"
        "    && links[1].getAttribute(attribute) === '2026-07';"
        "}",
        arg=KEY_ATTRIBUTE,
        timeout=TIMEOUT,
    )


def test_bind_then_download_all_records_source_keys(portal, tmp_path, monkeypatch):
    path = tmp_path / "recipe.yaml"
    path.write_text(RECIPE.replace("127.0.0.1:8787", f"127.0.0.1:{portal}"))
    ok, error, _, recipe = load_recipe(path)
    assert ok, error
    db = Database(tmp_path / "bind.db")
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    monkeypatch.setattr(config, "PROFILE_ROOT", tmp_path / "profiles")
    db.set_setting("download_dir", str(tmp_path / "downloads"))
    db.set_setting("ntfy_topic", "")
    db.set_setting("pause_deadline_seconds", "2")
    task_id = db.create_task("bindportal", "user1", recipe_file=str(path))
    # No real API call; the recipe has no login step.
    monkeypatch.setattr(runner, "get_totp", lambda url: json.dumps({"data": {"data": "123456"}}))

    def launch(ctx, playwright):
        profile = config.profile_dir_for(ctx.task["service"], ctx.task["user"])
        runner._ensure_pdf_preference(profile)
        runner._clear_stale_history(profile)
        ctx.context = playwright.chromium.launch_persistent_context(str(profile), headless=True)
        ctx.context.route(
            "**/*",
            lambda route: route.continue_()
            if urlsplit(route.request.url).hostname == "127.0.0.1"
            else route.abort(),
        )
        ctx.page = ctx.context.new_page()
        ctx.bcs.page = ctx.page

    monkeypatch.setattr(runner, "_launch_browser", launch)
    try:
        task = db.get_task(task_id)
        run_id = db.create_run(task_id)
        ctx = runner._RunContext(task, run_id, db, False,
                                 {"user": "user1", "password": "user1-pass", "otp": "123456"},
                                 "http://127.0.0.1:9")
        files, aborted, outcome = runner._run_recipe(ctx, recipe)
        assert not aborted and outcome is None
        assert len(files) == 2
        records = db.list_downloads(run_id=run_id)
        assert runner.run_result(not aborted, records, False, outcome) == "success"
        assert {row["source_key"] for row in records} == {
            f"{KEY_ATTRIBUTE}=2026-06", f"{KEY_ATTRIBUTE}=2026-07",
        }
        assert {row["filename"] for row in records} == {
            "invoice_bindportal_2026-06.pdf", "invoice_bindportal_2026-07.pdf",
        }
        assert all(row["duplicate_of_id"] is None for row in records)
        assert all(Path(row["saved_path"]).read_bytes().startswith(b"%PDF") for row in records)
    finally:
        db.close()


@pytest.mark.parametrize("count", [0, 1, 4, 12])
def test_card_listing_collects_every_card_once(page, portal, count):
    # Cards without tr/li, link or unique attribute; any number of them.
    page.goto(url(portal, "/bindportal/table"))
    names = [f"2026-{n + 1:02d}" for n in range(count)]
    page.set_content("<main>" + "".join(
        f"<x-card><span class='name'>{name}</span>"
        f"<button onclick=\"location.href="
        f"'{url(portal, '/bindportal/download/' + name)}'\">view</button></x-card>"
        for name in names) + "</main>")
    bind = {
        "locator": {"selector": "x-card button"},
        "key_from": {"cell_selector": ".name", "row_selector": "x-card"},
        "allow_empty": True,
    }
    assert collection.bind_invoice_keys(page, bind) == names

    done = set()

    def collect():
        return collection.download_all(
            page, page.context, page.locator("x-card button"),
            lambda download, source_key=None: download.suggested_filename,
            {"key_attribute": KEY_ATTRIBUTE, "max_items": 200,
             "timeout_ms": 30_000, "event_window_ms": 1000,
             "incremental": True, "allow_empty": True},
            completed_keys=done, keyed_save=True)

    assert collect() == [f"invoice_bindportal_{name}.pdf" for name in names]
    assert done == set(names)
    assert collect() == []


def test_empty_listing_without_allow_empty_still_fails(page):
    page.set_content("<main></main>")
    with pytest.raises(collection.CollectionError, match="no invoice controls"):
        collection.bind_invoice_keys(page, {
            "locator": {"selector": "x-card button"},
            "key_from": {"cell_selector": ".name", "row_selector": "x-card"},
        })


# ---------------------------------------------------------------------------
# Failure matrix (C3b3d): the contract's refusals, end-to-end in the browser.
# ---------------------------------------------------------------------------

def test_incomplete_if_fails_when_a_hidden_item_is_present(page, portal):
    page.goto(url(portal, "/bindportal/list"))
    with pytest.raises(collection.CollectionError,
                       match="the bind listing is incomplete"):
        collection.bind_invoice_keys(page, {
            "locator": {"selector": "a.btn_download"},
            "key_from": {"row_cell": 1},
            "key_format": "month_year",
            "incomplete_if": {"selector": "li.invoice-item.visually-hidden"},
        })


def test_incomplete_if_passes_when_nothing_matches(page, portal):
    # The table page has no hidden item: the same guard is a no-op.
    page.goto(url(portal, "/bindportal/table"))
    keys = collection.bind_invoice_keys(page, {
        "locator": {"selector": "a.svg-link"},
        "key_from": {"row_cell": 1},
        "incomplete_if": {"selector": "li.invoice-item.visually-hidden"},
    })
    assert keys == ["2026-06", "2026-07"]


def test_require_key_fails_when_no_key_is_derivable(page, portal):
    # row_cell 5 is beyond the 3 table cells: no cell, no derivable key.
    page.goto(url(portal, "/bindportal/table"))
    with pytest.raises(collection.CollectionError,
                       match="bind_invoice_keys control 1 of 2 has no derivable key"):
        collection.bind_invoice_keys(page, {
            "locator": {"selector": "a.svg-link"},
            "key_from": {"row_cell": 5},
        })


def test_require_key_false_leaves_the_control_unbound(page, portal):
    page.goto(url(portal, "/bindportal/table"))
    keys = collection.bind_invoice_keys(page, {
        "locator": {"selector": "a.svg-link"},
        "key_from": {"row_cell": 5},
        "require_key": False,
    })
    assert keys == []
    handles = page.locator("a.svg-link").element_handles()
    assert all(handle.get_attribute(KEY_ATTRIBUTE) is None for handle in handles)


def test_require_unique_fails_on_a_duplicate_key(page, portal):
    page.goto(url(portal, "/bindportal/duplicate"))
    with pytest.raises(collection.CollectionError,
                       match="bind_invoice_keys control 2 of 2 bound a duplicate key"):
        collection.bind_invoice_keys(page, {
            "locator": {"selector": "a.svg-link"},
            "key_from": {"row_cell": 1},
        })


def test_require_unique_false_allows_duplicate_keys(page, portal):
    page.goto(url(portal, "/bindportal/duplicate"))
    keys = collection.bind_invoice_keys(page, {
        "locator": {"selector": "a.svg-link"},
        "key_from": {"row_cell": 1},
        "require_unique": False,
    })
    assert keys == ["2026-06", "2026-06"]


def test_zero_controls_fails(page, portal):
    page.goto(url(portal, "/bindportal/table"))
    with pytest.raises(collection.CollectionError,
                       match="no invoice controls matched the bind locator"):
        collection.bind_invoice_keys(page, {
            "locator": {"selector": "a.not-present"},
            "key_from": {"row_cell": 1},
        })


def test_long_key_fails_the_run_with_the_structured_bound_error(portal, tmp_path, monkeypatch):
    # End-to-end untrusted-key bound (C3a contract): the fixture page serves
    # a 201-character reference in the row cell; the fixed-core JS derives
    # it, the Python-side validation refuses it, and the run ends before any
    # download. A non-graceful step failure pauses the run (reason
    # step_failed, C5.4); with the 2 s pause deadline and no operator the
    # pause aborts as "timeout" (needs_attention). The structured error is
    # persisted on the bind step's PageStatus row before the pause.
    text = RECIPE.replace("127.0.0.1:8787", f"127.0.0.1:{portal}") \
                 .replace("/bindportal/table", "/bindportal/longkey")
    path = tmp_path / "recipe.yaml"
    path.write_text(text)
    ok, error, _, recipe = load_recipe(path)
    assert ok, error
    db = Database(tmp_path / "bind.db")
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "runs")
    monkeypatch.setattr(config, "PROFILE_ROOT", tmp_path / "profiles")
    db.set_setting("download_dir", str(tmp_path / "downloads"))
    db.set_setting("ntfy_topic", "")
    db.set_setting("pause_deadline_seconds", "2")
    task_id = db.create_task("bindportal", "user1", recipe_file=str(path))
    # No real API call; the recipe has no login step.
    monkeypatch.setattr(runner, "get_totp", lambda url: json.dumps({"data": {"data": "123456"}}))

    def launch(ctx, playwright):
        profile = config.profile_dir_for(ctx.task["service"], ctx.task["user"])
        runner._ensure_pdf_preference(profile)
        runner._clear_stale_history(profile)
        ctx.context = playwright.chromium.launch_persistent_context(str(profile), headless=True)
        ctx.context.route(
            "**/*",
            lambda route: route.continue_()
            if urlsplit(route.request.url).hostname == "127.0.0.1"
            else route.abort(),
        )
        ctx.page = ctx.context.new_page()
        ctx.bcs.page = ctx.page

    monkeypatch.setattr(runner, "_launch_browser", launch)
    try:
        task = db.get_task(task_id)
        run_id = db.create_run(task_id)
        ctx = runner._RunContext(task, run_id, db, False,
                                 {"user": "user1", "password": "user1-pass", "otp": "123456"},
                                 "http://127.0.0.1:9")
        files, aborted, outcome = runner._run_recipe(ctx, recipe)
        assert aborted and outcome == "timeout"
        assert files == []
        records = db.list_downloads(run_id=run_id)
        assert records == []
        assert runner.run_result(not aborted, records, False, outcome) == "needs_attention"
        status = {row["step_number"]: row for row in db.list_page_status(run_id)}
        bind_error = json.loads(status[2]["error"])
        assert bind_error == {
            "error": [{
                "method": "bind_invoice_keys",
                "message": ("bind_invoice_keys control 1 of 1 returned a key "
                            "of 201 characters; the bound is 200"),
            }],
        }
    finally:
        db.close()
