"""Bounded invoice collection through a native filter form."""

from dataclasses import dataclass
from datetime import datetime
import re
import time

from playwright.sync_api import Error as PlaywrightError

from . import baseline
from . import collection
from .archives import pdf_download
from .collection import CollectionError

_DATE_FORMATS = {
    "DD/MM/YYYY": "%d/%m/%Y",
    "DD.MM.YYYY": "%d.%m.%Y",
    "YYYY-MM-DD": "%Y-%m-%d",
}

_READ_ROWS = """options => {
    const rows = document.querySelectorAll(options.rows.selector);
    if (!rows.length || rows.length > options.max_items) return null;
    const visible = node => node.getClientRects().length > 0 &&
        getComputedStyle(node).visibility === 'visible';
    const cell = (row, selector) => {
        const nodes = row.querySelectorAll(selector);
        return nodes.length === 1 && visible(nodes[0])
            ? nodes[0].textContent.trim().slice(0, 201) : null;
    };
    return Array.from(rows, row => [visible(row),
        cell(row, options.contract.cell_selector),
        cell(row, options.billing_date.cell_selector)]);
}"""

# Observe the transition before changing a control, including a brief reset
# during select_option/fill. Only the portal owns the marker semantics.
_WATCH_READY = """selector => {
    let absent = false;
    let ambiguous = false;
    const read = () => {
        const nodes = document.querySelectorAll(selector);
        ambiguous ||= nodes.length > 1;
        const node = nodes[0];
        const ready = nodes.length === 1 && node.getClientRects().length > 0 &&
            getComputedStyle(node).visibility === 'visible';
        absent ||= !ready;
        return {ready, fresh: ready && absent, ambiguous};
    };
    read();
    const observer = new MutationObserver(read);
    observer.observe(document.documentElement, {
        subtree: true, childList: true, attributes: true
    });
    return {read, close: () => observer.disconnect()};
}"""

_CONTROL = """([selector, mode]) => {
    const matches = document.querySelectorAll(selector);
    if (matches.length !== 1) return null;
    const node = matches[0];
    if (!node.getClientRects().length ||
        getComputedStyle(node).visibility !== 'visible' ||
        node.matches(':disabled,[aria-disabled=true]')) return null;
    if (mode === 'select') {
        return node instanceof HTMLSelectElement && !node.multiple ? node : null;
    }
    if (mode === 'input') {
        return node instanceof HTMLInputElement &&
            ['text', 'search', 'number'].includes(node.type) ? node : null;
    }
    return (node instanceof HTMLButtonElement ||
        node instanceof HTMLInputElement) && ['button', 'submit'].includes(node.type)
        ? node : null;
}"""

_READ_VALUES = """(submit, [options, values]) => {
    const matches = document.querySelectorAll(options.submit.selector);
    if (matches.length !== 1 || matches[0] !== submit) return false;
    if (options.ready_selector) {
        const markers = document.querySelectorAll(options.ready_selector);
        if (markers.length !== 1 || !markers[0].getClientRects().length ||
            getComputedStyle(markers[0]).visibility !== 'visible') return false;
    }
    return options.filters.every((field, index) => {
        const controls = document.querySelectorAll(field.selector);
        return controls.length === 1 && controls[0].value === values[index]
            && !controls[0].matches(':disabled,[aria-disabled=true]');
    });
}"""


@dataclass(frozen=True)
class Invoice:
    contract: str
    date: datetime

    @property
    def key(self):
        return f"{self.contract}:{self.date.date().isoformat()}"


def selectors(options):
    """Expose the complete selector surface to the recipe safety gate."""
    if not isinstance(options, dict):
        return
    for field in ("rows", "contract", "billing_date", "submit"):
        target = options.get(field)
        if isinstance(target, dict):
            selector = target.get("selector", target.get("cell_selector"))
            if isinstance(selector, str):
                yield selector
    filters = options.get("filters")
    if isinstance(filters, list):
        for field in filters:
            if isinstance(field, dict) and isinstance(field.get("selector"), str):
                yield field["selector"]
    if isinstance(options.get("ready_selector"), str):
        yield options["ready_selector"]


def validate_options(options):
    """Cross-field checks after the declarative argument schema."""
    if not isinstance(options, dict):
        raise CollectionError("download_filtered_rows requires one argument object")
    timeout = collection._positive_int(options, "timeout_ms", maximum=600_000)
    event = collection._positive_int(options, "event_window_ms", maximum=10_000)
    collection._positive_int(options, "max_items", maximum=200)
    if event >= timeout:
        raise CollectionError("event_window_ms must be less than timeout_ms")
    filters = options.get("filters", [])
    targets = [field["selector"] for field in filters]
    if len(set(targets)) != len(targets):
        raise CollectionError("filter selectors must be distinct")
    bindings = {field.get("from") for field in filters}
    if not {"contract", "year"} <= bindings or len({"month", "month_2d"} & bindings) != 1:
        raise CollectionError("filters require a contract, year and exactly one month binding")


def _rows(page, options):
    rows = page.evaluate(_READ_ROWS, options)
    if rows is None:
        raise CollectionError("offered invoice list is empty or over its bound")
    invoices = []
    periods = set()
    for visible, contract, text in rows:
        if not visible or not contract or len(contract) > 160 or ":" in contract or not text:
            raise CollectionError("offered invoice row has no unambiguous identity")
        date_format = _DATE_FORMATS[options["billing_date"]["format"]]
        try:
            date = datetime.strptime(text, date_format)
            if date.strftime(date_format) != text:
                raise ValueError
        except ValueError:
            raise CollectionError("offered invoice date is invalid") from None
        period = (contract, date.year, date.month)
        if period in periods:
            raise CollectionError("multiple offered invoices share a contract month")
        periods.add(period)
        invoices.append(Invoice(contract, date))
    return invoices


def _control(page, selector, mode):
    handle = page.evaluate_handle(_CONTROL, [selector, mode])
    element = handle.as_element()
    if element is None:
        handle.dispose()
        raise CollectionError("filter form control is unavailable or ambiguous")
    return element


def _set_value(handle, mode, value, timeout):
    try:
        if mode == "select":
            count_options = (
                "(node, value) => Array.from(node.options).filter(option => "
                "option.value === value && !option.matches(':disabled')).length"
            )
            if handle.evaluate(count_options, value) > 1:
                raise CollectionError("filter option is ambiguous")
            # Playwright waits for a dependent option within the action budget.
            handle.select_option(value, timeout=timeout)
            if handle.evaluate(count_options, value) != 1:
                raise CollectionError("filter option is missing or ambiguous")
        else:
            handle.fill(value, timeout=timeout)
            handle.evaluate("node => node.blur()")
    except PlaywrightError:
        raise CollectionError("filter option could not be applied") from None


def _values(options, invoice):
    fields = {
        "contract": invoice.contract,
        "year": invoice.date.strftime("%Y"),
        "month": str(invoice.date.month),
        "month_2d": invoice.date.strftime("%m"),
    }
    if "month_names" in options:
        fields["month"] = options["month_names"][invoice.date.month - 1]
    return [fields[f["from"]] if "from" in f else f["value"] for f in options["filters"]]


def _prepare(page, options, values, time_left):
    fields = options["filters"]
    ready = options.get("ready_selector")
    watcher = None
    changed = False
    try:
        if ready is not None:
            watcher = page.evaluate_handle(_WATCH_READY, ready)
        for field, value in zip(fields, values):
            handle = _control(page, field["selector"], field["control"])
            if handle.input_value(timeout=time_left()) == value:
                continue
            if watcher is not None and changed:
                watcher.evaluate("watcher => watcher.close()")
                watcher.dispose()
                watcher = None
                watcher = page.evaluate_handle(_WATCH_READY, ready)
            changed = True
            _set_value(handle, field["control"], value, time_left())
        if watcher is not None:
            while True:
                left = time_left()
                state = watcher.evaluate("watcher => watcher.read()")
                if state["ambiguous"]:
                    raise CollectionError("filter form readiness marker is ambiguous")
                if state["ready"] and (not changed or state["fresh"]):
                    break
                page.wait_for_timeout(min(25, left))

        submit = _control(page, options["submit"]["selector"], "submit")
        time_left()
        if not submit.evaluate(_READ_VALUES, [options, values]):
            raise CollectionError("filter form selection or readiness drifted")
        return submit
    finally:
        if watcher is not None:
            try:
                watcher.evaluate("watcher => watcher.close()")
            finally:
                watcher.dispose()


def _verify_member(filename, invoice):
    """Match complete, independent contract and date tokens in a PDF basename."""
    tokens = filename[:-4].split("_")
    contracts = [index for index, token in enumerate(tokens) if token == invoice.contract]
    if len(contracts) != 1:
        raise CollectionError("ZIP member does not prove the selected invoice")
    contract = contracts[0]
    dates = [
        index for index, token in enumerate(tokens)
        if index != contract and re.fullmatch(r"[0-9]{8}", token)
    ]
    if dates != [contract + 1] or tokens[dates[0]] != invoice.date.strftime("%Y%m%d"):
        raise CollectionError("ZIP member does not prove the selected invoice")


def collect_filtered_rows(page, context, save_download, options, known_keys,
                          *, evidence_callback=None):
    """Preflight all offered rows, then submit only pending, proved rows."""
    validate_options(options)
    deadline = time.monotonic() + options["timeout_ms"] / 1000
    event = options["event_window_ms"]

    def remaining():
        left = collection._remaining_ms(deadline)
        if left <= 0:
            raise CollectionError("filtered invoice action timed out")
        return left

    try:
        # Validate native CSS before any browser interaction with the form.
        page.evaluate("selectors => selectors.forEach(s => document.querySelector(s))",
                      list(selectors(options)))
        invoices = _rows(page, options)
        if evidence_callback is not None:
            labels = [invoice.key for invoice in invoices]
            snapshot = baseline.capture(
                page.locator(options["rows"]["selector"]), labels)
            evidence_callback(baseline.public_evidence(snapshot))
        fields = options["filters"]
        initial = [_control(page, field["selector"], field["control"]).input_value(timeout=remaining())
                   for field in fields]
        pending = [invoice for invoice in invoices if invoice.key not in known_keys]
        records = []
        primary_error = None

        def restore():
            for field, value in zip(fields, initial):
                control = _control(page, field["selector"], field["control"])
                if control.input_value(timeout=remaining()) != value:
                    _set_value(control, field["control"], value, remaining())

        try:
            for invoice in invoices:
                _prepare(page, options, _values(options, invoice), remaining)
                if _rows(page, options) != invoices:
                    raise CollectionError("offered invoice list changed during preflight")

            for index, invoice in enumerate(pending):
                def available():
                    return collection._require_event_budget(deadline, len(pending), index, event)

                values = _values(options, invoice)
                target = _prepare(page, options, values, available)
                if _rows(page, options) != invoices:
                    raise CollectionError("offered invoice list changed before submit")
                if not target.evaluate(_READ_VALUES, [options, values]):
                    raise CollectionError("filter form selection or readiness drifted before submit")

                def save(download):
                    with pdf_download(download) as document:
                        _verify_member(document.suggested_filename, invoice)
                        return save_download(
                            document,
                            source_key=collection.source_key(collection.DEFAULT_BIND_KEY_ATTRIBUTE, invoice.key),
                        )

                records.append(collection._download_one(
                    page, context, target, save, index, len(pending), deadline, event
                ))
        except BaseException as error:
            primary_error = error
            raise
        finally:
            collection._cleanup_preserving(primary_error, "filter restoration", restore)
    except PlaywrightError:
        raise CollectionError("filtered invoice form did not complete") from None
    return records
