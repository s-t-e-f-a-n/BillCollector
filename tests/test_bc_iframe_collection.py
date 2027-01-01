"""A listing inside an iframe, reached through a dropdown."""

import copy
import json
from types import SimpleNamespace

import pytest
import yaml

from billcollector import collection, runner
from billcollector.recipes import validate_recipe

FRAME = {"method": "frame_locator", "arguments": [{"selector": "#portal"}]}
DOWNLOAD = {"method": "download_all", "arguments": [{
    "key_attribute": "data-ref", "max_items": 10, "timeout_ms": 20_000,
    "event_window_ms": 500, "incremental": True}]}
UNFOLD = {"method": "click_until_absent", "arguments": [{
    "progress_selector": "a", "max_clicks": 5, "timeout_ms": 10_000}]}


def located(selector, *after):
    return [copy.deepcopy(FRAME),
            {"method": "locator",
             "arguments": [{"selector_or_locator": selector}]}, *after]


def select(**arguments):
    return located("select", {"method": "select_option", "arguments": [arguments]})


class _PageState:
    def __init__(self, *_args):
        self.locator_action = None
        self.error_status = None

    def set_locator_action(self, value):
        self.locator_action = value

    def set_error(self, value):
        self.error_status = value


def check(*steps):
    recipe = {"services": [{"serviceName": "framed", "steps": [
        {"step": 1, "methods": [
            {"method": "goto", "arguments": [{"url": "https://example.com/"}]}]},
        *({"step": number, "methods": methods}
          for number, methods in enumerate(steps, 2)),
    ]}]}
    ok, error, _ = validate_recipe(yaml.safe_dump(recipe))
    return ok, str(error)


def test_iframe_recipe_passes_the_full_gate():
    ok, error = check(select(label="Documents", timeout=5000),
                      located("button", UNFOLD), located("a", DOWNLOAD))
    assert ok, error


@pytest.mark.parametrize("arguments", [
    {}, {"label": " "}, {"label": ["Documents"]}, {"value": "2"}, {"index": 1},
    {"label": "Documents", "value": "2"}, {"label": "Documents", "force": True},
    {"label": "Supprimer mon compte"},
])
def test_select_option_takes_only_a_harmless_visible_label(arguments):
    assert not check(select(**arguments))[0]


def test_control_words_are_refused_inside_an_iframe():
    ok, error = check(located("button:text('Supprimer')", {"method": "click"}))
    assert not ok and "control word" in error


@pytest.mark.parametrize("arguments", [[], [{"value": "2"}], [{"label": ""}]])
def test_select_option_is_checked_again_at_dispatch(arguments):
    picked = []
    page = SimpleNamespace(select_option=lambda **kwargs: picked.append(kwargs))
    step = {"step": 1, "methods": [
        {"method": "select_option", "arguments": arguments}]}
    with pytest.raises(runner.StepAbortError):
        runner._process_step(SimpleNamespace(page=page, service="framed"), step)
    assert picked == []


@pytest.mark.parametrize("methods", [
    [FRAME, DOWNLOAD],
    [FRAME, *located("a", DOWNLOAD)],
    located("a", {"method": "replacement_calendar", "arguments": [{}]}),
])
def test_other_iframe_chains_stay_refused(methods):
    with pytest.raises(collection.CollectionError):
        collection.validate_collection_chain(methods)
    assert not check(methods)[0]


def test_legacy_batch_runner_refuses_iframe_collection():
    import BillCollectorServices_pw as batch

    page = SimpleNamespace(
        frame_locator=lambda **_: SimpleNamespace(locator=lambda **_: object()))
    with pytest.raises(batch.StepAbortError, match="legacy batch runner"):
        batch.process_step(SimpleNamespace(page=page, service="framed"),
                           {"step": 1, "methods": located("a", DOWNLOAD)})


def test_legacy_batch_preflight_refuses_iframe_before_browser(monkeypatch):
    import BillCollectorServices_pw as batch

    bcs = SimpleNamespace(yml={"services": [{"serviceName": "framed", "steps": [
        {"step": 1, "methods": located("a", DOWNLOAD)}]}]})

    def forbidden():
        raise AssertionError("legacy preflight must run before browser setup")

    monkeypatch.setattr(batch, "sync_playwright", forbidden)
    monkeypatch.setattr(batch.egress, "EgressProxy", forbidden)
    assert batch.perform_actions(bcs) == ([], True)


@pytest.mark.parametrize("arguments", [[], [{"value": "2"}], [{"label": ""}]])
def test_legacy_select_option_is_checked_at_dispatch(monkeypatch, arguments):
    import BillCollectorServices_pw as batch

    monkeypatch.setattr(batch, "PageState", _PageState)
    picked = []
    page = SimpleNamespace(select_option=lambda **kwargs: picked.append(kwargs))
    step = {"step": 1, "methods": [
        {"method": "select_option", "arguments": arguments}]}
    with pytest.raises(batch.StepAbortError):
        batch.process_step(SimpleNamespace(page=page, service="framed"), step)
    assert picked == []


def test_legacy_select_option_dispatches_and_classifies_valid_label(monkeypatch):
    import BillCollectorServices_pw as batch

    monkeypatch.setattr(batch, "PageState", _PageState)
    picked = []
    page = SimpleNamespace(select_option=lambda **kwargs: picked.append(kwargs))
    step = {"step": 1, "methods": [
        {"method": "select_option", "arguments": [{"label": "Documents"}]}]}
    state = batch.process_step(SimpleNamespace(page=page, service="framed"), step)
    assert picked == [{"label": "Documents"}]
    payload = json.loads(state.locator_action)
    assert payload["locators"] == []
    assert payload["actions"] == [{
        "action": "select_option", "arguments": {"label": "Documents"}}]


PORTAL = """
<select onchange="document.querySelector('main').hidden = false">
  <option>Account</option><option>Documents</option></select>
<main hidden>%s</main>
<script>
for (const link of document.querySelectorAll('a')) link.onclick = event => {
  event.preventDefault();
  const file = document.createElement('a');
  file.href = URL.createObjectURL(new Blob(['%%PDF-' + link.dataset.ref]));
  file.download = link.dataset.ref + '.pdf';
  file.click();
};
</script>""" % "".join(
    f"<section><button onclick=\"this.nextElementSibling.hidden = false;"
    f"this.remove()\">{ref}</button><div hidden>"
    f"<a href='#' data-ref='{ref}'>{ref}</a></div></section>"
    for ref in ("101", "102", "103"))


def test_folded_iframe_listing_is_collected_once():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_context(accept_downloads=True).new_page()
        page.set_default_timeout(10_000)
        # The outer page has no matching row: only the frame may be searched.
        page.set_content("<button>outer</button><iframe id='portal'></iframe>")
        page.locator("#portal").evaluate("(e, html) => { e.srcdoc = html; }", PORTAL)
        bcs = SimpleNamespace(page=page, service="framed")
        done = set()

        def unfold_action(step):
            return {"click_until_absent": lambda locator, options:
                    collection.click_until_absent(
                        page, locator, options,
                        root=collection.collection_root(page, step["methods"]))}

        def download(locator, options):
            names.extend(collection.download_all(
                page, page.context, locator,
                lambda item, source_key=None: item.suggested_filename,
                options, completed_keys=done, keyed_save=True))

        names = []
        runner._process_step(bcs, {"step": 1, "methods": select(label="Documents")})
        unfold = {"step": 2, "methods": located(":nth-match(button, 1)", UNFOLD)}
        runner._process_step(bcs, unfold, unfold_action(unfold))
        collect = {"step": 3, "methods": located("a", DOWNLOAD)}
        runner._process_step(bcs, collect, {"download_all": download})
        runner._process_step(bcs, collect, {"download_all": download})
        assert names == ["101.pdf", "102.pdf", "103.pdf"]
        browser.close()


def test_runner_resolves_progress_in_the_frame(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        runner.collection, "click_until_absent",
        lambda page, control, options, *, root=None: seen.update(root=root))
    page = SimpleNamespace(frame_locator=lambda selector: ("frame", selector))
    for methods, root in ((located("button", UNFOLD), ("frame", "#portal")),
                          (located("button", UNFOLD)[1:], page)):
        runner._collection_actions(SimpleNamespace(page=page), {"methods": methods})[
            "click_until_absent"](object(), {})
        assert seen["root"] == root
