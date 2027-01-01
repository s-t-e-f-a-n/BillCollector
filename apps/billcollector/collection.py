"""Bounded Playwright collection actions used by both recipe runners.

The recipe runners supply already-resolved Playwright locators and a small
download persistence adapter.  This module owns the browser-sensitive rules:
live re-querying, stable item identity, progress proof, hard bounds, popup
capture, and restoration after a download navigates away from the listing.
"""

from __future__ import annotations

import logging
import time
from contextlib import nullcontext
from dataclasses import dataclass

from . import baseline
from .archives import pdf_download
from .interrupt import RunInterrupted

MAX_DOWNLOAD_ITEMS = 200
MAX_PAGINATION_CLICKS = 100
MAX_DOWNLOAD_TIMEOUT_MS = 600_000
MAX_EVENT_WINDOW_MS = 10_000
MAX_BIND_KEY_LENGTH = 200
# The default key attribute of the bind_invoice_keys contract (C3a): a bind
# step that omits key_attribute binds to this, and the recipe gate's
# dangling-bind rule matches a following download_all on the same value.
DEFAULT_BIND_KEY_ATTRIBUTE = "data-bc-invoice-key"
COLLECTION_LOCATOR_METHODS = frozenset({
    "locator", "get_by_role", "get_by_label", "get_by_text",
    "get_by_title", "get_by_placeholder", "get_by_test_id",
})
COLLECTION_ACTION_METHODS = frozenset({
    "click_until_absent", "download_all", "replacement_calendar",
    "bourse_direct", "bind_invoice_keys", "download_filtered_rows", "download_dialog_rows",
    "download_documents",
})

# The actions whose locator may live in an iframe: an optional leading
# frame_locator selects the frame, and the page stays the download owner.
FRAME_COLLECTION_METHODS = frozenset({"click_until_absent", "download_all"})

logger = logging.getLogger(__name__)

_READ_KEYS = """(elements, attribute) => elements.map(
    element => element.getAttribute(attribute))"""
_READ_KEY = "(element, attribute) => element.getAttribute(attribute)"
_VISIBLE_COUNT = """elements => elements.filter(element => {
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden'
        && rect.width > 0 && rect.height > 0;
}).length"""
# The fixed-core key derivation of bind_invoice_keys (C3a): it receives the
# validated options as an evaluate argument and one live control, and
# returns the derived key or null when no key is derivable (it never throws
# on a missing key - the require_key/require_unique refusals are
# Python-side).  The month table is accent-free: the text is NFD-stripped
# before the lookup.
_BIND_DERIVE = r"""(options, element) => {
    const MONTHS = {
        janvier: 1, fevrier: 2, mars: 3, avril: 4, mai: 5, juin: 6,
        juillet: 7, aout: 8, septembre: 9, octobre: 10, novembre: 11,
        decembre: 12
    };
    let text = null;
    if (Object.prototype.hasOwnProperty.call(options.key_from, 'row_cell')) {
        const row = element.closest('tr, li');
        if (row) {
            const n = options.key_from.row_cell;
            const cell = row.tagName === 'TR'
                ? row.cells[n]
                : row.querySelectorAll(':scope > span.col')[n];
            if (cell) {
                text = cell.textContent;
            }
        }
    } else {
        const row = element.closest(options.key_from.row_selector || 'li');
        if (row) {
            const target = row.querySelector(options.key_from.cell_selector);
            if (target) {
                text = Array.from(target.childNodes)
                    .filter(node => node.nodeType === Node.TEXT_NODE)
                    .map(node => node.nodeValue)
                    .join('');
            }
        }
    }
    if (text === null) {
        return null;
    }
    if (options.key_format === 'month_year') {
        const normalized = text.normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .trim()
            .toLowerCase();
        const match = normalized.match(/^([a-z]+)\s+(\d{4})$/);
        if (!match) {
            return null;
        }
        const month = MONTHS[match[1]];
        if (month === undefined) {
            return null;
        }
        return match[2] + '-' + String(month).padStart(2, '0');
    }
    const key = text.trim();
    return key === '' ? null : key;
}"""
# The initial bind: expand, guard (zero controls, incomplete listing),
# derive, and set the key attribute per control (idempotent - set only
# when different; a control without a derivable key stays unbound).
# Returns one entry per control: the derived key or null.
_BIND_INVOICE_KEYS = (
    r"""(elements, options) => {
    const deriveKey = """ + _BIND_DERIVE + r""";
    if (options.expand) {
        for (const element of
                document.querySelectorAll(options.expand.selector)) {
            element.classList.replace(options.expand.class_from,
                options.expand.class_to);
        }
    }
    if (elements.length === 0 && !options.allow_empty) {
        throw new Error('no invoice controls matched the bind locator');
    }
    if (options.incomplete_if
            && document.querySelector(options.incomplete_if)) {
        throw new Error('the bind listing is incomplete');
    }
    return elements.map(element => {
        const key = deriveKey(options, element);
        if (key !== null
                && element.getAttribute(options.key_attribute) !== key) {
            element.setAttribute(options.key_attribute, key);
        }
        return key;
    });
}"""
)
# The re-bind observer install (page scope): it disconnects the previous
# observer and installs a MutationObserver on document.body that
# re-derives and re-sets the keys as the listing mutates.  The re-bind does
# not re-check the zero-controls guard: its loop is a no-op on an empty
# set (the C3a-verified cc_genevois behavior); re-bound keys are validated
# downstream by download_all's snapshot validation.
_BIND_INVOICE_KEYS_REBIND = (
    r"""(args) => {
    const options = {
        key_from: args.key_from,
        key_format: args.key_format,
        key_attribute: args.key_attribute,
    };
    const deriveKey = """ + _BIND_DERIVE + r""";
    const rebind = () => {
        for (const element of document.querySelectorAll(args.selector)) {
            const key = deriveKey(options, element);
            if (key !== null
                    && element.getAttribute(options.key_attribute) !== key) {
                element.setAttribute(options.key_attribute, key);
            }
        }
    };
    const previous = window.__bcBindInvoiceKeysObserver;
    if (previous) {
        previous.disconnect();
    }
    const observer = new MutationObserver(rebind);
    window.__bcBindInvoiceKeysObserver = observer;
    observer.observe(document.body, {childList: true, subtree: true});
    return true;
}"""
)


class CollectionError(RuntimeError):
    """A bounded collection action could not prove safe completion."""


@dataclass(frozen=True)
class PaginationResult:
    """Observable, non-sensitive result of a pagination action."""

    clicks: int
    visible_items: int


def _frame_entry(methods):
    """Return the leading ``frame_locator`` entry of a chain, if any."""
    first = methods[0] if methods else None
    if isinstance(first, dict) and first.get("method") == "frame_locator":
        return first
    return None


def collection_root(page, methods):
    """Return the page, or the frame the chain's locator is resolved in."""
    entry = _frame_entry(methods)
    if entry is None:
        return page
    selector = {key: value for argument in entry.get("arguments") or []
                for key, value in argument.items()}["selector"]
    return page.frame_locator(selector)


def validate_terminal_action(methods, index, name):
    """Require one locator, optionally in one iframe, then one action."""
    if name in ('bourse_direct', 'bind_invoice_keys', 'download_filtered_rows', 'download_dialog_rows',
                'download_documents'):
        if len(methods) != 1 or index != 0:
            raise CollectionError(f"{name} requires one standalone method")
        return
    offset = 1 if (name in FRAME_COLLECTION_METHODS
                   and _frame_entry(methods) is not None) else 0
    if len(methods) != 2 + offset or index != 1 + offset:
        raise CollectionError(
            f"{name} requires exactly one locator method followed by the action"
        )
    locator_entry = methods[offset]
    locator_method = (locator_entry.get("method")
                      if isinstance(locator_entry, dict) else None)
    if locator_method not in COLLECTION_LOCATOR_METHODS:
        raise CollectionError(
            f"{name} requires a page locator; found {locator_method}"
        )


def validate_collection_chain(methods):
    """Preflight every collection action before any recipe method executes."""
    for index, entry in enumerate(methods):
        if not isinstance(entry, dict):
            continue
        name = entry.get("method")
        if name in COLLECTION_ACTION_METHODS:
            validate_terminal_action(methods, index, name)


def _positive_int(options, name, *, maximum):
    value = options.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CollectionError(f"{name} must be an integer")
    if value < 1 or value > maximum:
        raise CollectionError(f"{name} must be between 1 and {maximum}")
    return value


def _options(options, *, names):
    if not isinstance(options, dict):
        raise CollectionError("action options must be one object")
    unknown = sorted(set(options) - set(names))
    if unknown:
        raise CollectionError(f"unknown action options: {', '.join(unknown)}")
    return options


def _control_state(control):
    """Return ``absent``, ``hidden`` or ``visible`` for one live control."""
    count = control.count()
    if count == 0:
        return "absent"
    if count != 1:
        raise CollectionError(
            f"pagination control matched {count} elements; expected one"
        )
    return "visible" if control.first.is_visible() else "hidden"


def _visible_count(locator):
    return int(locator.evaluate_all(_VISIBLE_COUNT))


def click_until_absent(page, control, options, *, root=None):
    """Click a live pager until it is absent or hidden.

    ``progress_selector`` identifies rows whose visible count must increase
    after every click.  A visible disabled control is not completion:
    Playwright waits for actionability up to ``timeout_ms``.  ``max_clicks``
    is a hard budget for this invocation.  ``root`` is the frame that holds
    the rows when they are in an iframe; the default is the page.
    """
    options = _options(
        options,
        names={"progress_selector", "max_clicks", "timeout_ms"},
    )
    selector = options.get("progress_selector")
    if not isinstance(selector, str) or not selector.strip():
        raise CollectionError("progress_selector must be a non-empty string")
    max_clicks = _positive_int(
        options, "max_clicks", maximum=MAX_PAGINATION_CLICKS
    )
    timeout_ms = _positive_int(options, "timeout_ms", maximum=120_000)
    progress = (page if root is None else root).locator(selector)
    clicks = 0
    total_deadline = time.monotonic() + timeout_ms / 1000

    while True:
        state = _control_state(control)
        current = _visible_count(progress)
        if state != "visible":
            return PaginationResult(clicks=clicks, visible_items=current)
        if clicks >= max_clicks:
            raise CollectionError(
                "pagination limit reached while the control remained visible "
                f"after {clicks} clicks"
            )

        before = current
        remaining = _remaining_ms(total_deadline)
        if remaining == 0:
            raise CollectionError(
                f"pagination timeout expired after {clicks} clicks"
            )
        try:
            control.first.click(timeout=remaining)
        except RunInterrupted:
            raise
        except Exception as error:
            if _control_state(control) != "visible":
                return PaginationResult(
                    clicks=clicks, visible_items=_visible_count(progress)
                )
            raise CollectionError(
                "pagination control stayed visible but was not actionable "
                f"after {clicks} clicks"
            ) from error
        clicks += 1

        while True:
            state = _control_state(control)
            current = _visible_count(progress)
            if state != "visible":
                return PaginationResult(clicks=clicks, visible_items=current)
            if current > before:
                break
            if _remaining_ms(total_deadline) == 0:
                raise CollectionError(
                    "pagination made no visible progress "
                    f"before the total timeout after click {clicks}: "
                    f"count stayed at {before}"
                )
            page.wait_for_timeout(50)


def _snapshot(locator, key_attribute):
    keys = locator.evaluate_all(_READ_KEYS, key_attribute)
    return tuple(keys)


def _validate_snapshot(keys, max_items, allow_empty=False):
    count = len(keys)
    if count == 0 and not allow_empty:
        raise CollectionError("download list is empty")
    if count > max_items:
        raise CollectionError(
            f"download list has {count} items; recipe limit is {max_items}"
        )
    if any(not isinstance(key, str) or not key.strip() for key in keys):
        raise CollectionError("download list contains an empty item key")
    if len(set(keys)) != count:
        raise CollectionError("download list contains duplicate item keys")


def _restore_listing(page, listing_url, timeout_ms):
    if page.url == listing_url:
        return
    page.go_back(wait_until="domcontentloaded", timeout=timeout_ms)
    if page.url != listing_url:
        raise CollectionError("download listing could not be restored")


def _dispose_best_effort(target):
    """Dispose without replacing a shutdown signal with cleanup failure."""
    try:
        target.dispose()
    except Exception:
        return False
    return True


def _remaining_ms(deadline):
    return max(0, int((deadline - time.monotonic()) * 1000))


def _require_event_budget(deadline, count, index, event_window_ms):
    remaining = _remaining_ms(deadline)
    required = (count - index) * event_window_ms
    if required >= remaining:
        raise CollectionError(
            "timeout_ms must leave more than "
            f"{required} ms for the remaining {count - index} "
            f"event windows after {index} of {count} items; "
            f"only {remaining} ms remain"
        )
    return remaining - required


def _cleanup_preserving(primary_error, description, action):
    """Run cleanup without replacing an exception from the main operation."""
    try:
        action()
    except RunInterrupted:
        raise
    except Exception:
        if primary_error is None:
            raise
        logger.warning(
            "%s failed while preserving the primary collection error",
            description,
            exc_info=True,
        )


def _download_one(page, context, target, save_download, index, count,
                  total_deadline, event_window_ms, *, budget_index=None,
                  budget_count=None):
    listing_url = page.url
    observed = []
    popups = []

    def on_download(download):
        observed.append(download)

    def on_page(new_page):
        popups.append(new_page)
        new_page.on("download", on_download)

    interrupted = False
    primary_error = None
    page.on("download", on_download)
    context.on("page", on_page)
    try:
        if budget_index is None:
            budget_index = index
        if budget_count is None:
            budget_count = count
        click_timeout = _require_event_budget(
            total_deadline, budget_count, budget_index, event_window_ms
        )
        target.click(timeout=click_timeout)
        full_event_deadline = time.monotonic() + event_window_ms / 1000
        deadline = min(total_deadline, full_event_deadline)
        # Observe the full recipe-provided window. Ending shortly after the
        # first event can assign a delayed second event to the next control.
        while time.monotonic() < deadline:
            if len(observed) > 1:
                break
            remaining = max(1, int((deadline - time.monotonic()) * 1000))
            page.wait_for_timeout(min(50, remaining))
        if len(observed) <= 1 and deadline < full_event_deadline:
            raise CollectionError(
                "download_all browser timeout expired during the event window "
                f"for item {index + 1} of {count}"
            )
        if len(observed) != 1:
            raise CollectionError(
                f"download item {index + 1} of {count} produced "
                f"{len(observed)} files; expected one"
            )
        return save_download(observed[0])
    except RunInterrupted:
        interrupted = True
        raise
    except Exception as error:
        primary_error = error
        raise
    finally:
        if interrupted:
            # Browser teardown belongs to the runner after a shutdown signal.
            # Best-effort listener removal must not replace RunInterrupted.
            for emitter, event, callback in (
                (page, "download", on_download),
                (context, "page", on_page),
            ):
                try:
                    emitter.remove_listener(event, callback)
                except Exception:
                    interrupted = True
        else:
            _cleanup_preserving(
                primary_error,
                "page download-listener removal",
                lambda: page.remove_listener("download", on_download),
            )
            _cleanup_preserving(
                primary_error,
                "context page-listener removal",
                lambda: context.remove_listener("page", on_page),
            )
            for popup in popups:
                if not popup.is_closed():
                    _cleanup_preserving(
                        primary_error, "popup close", popup.close
                    )
            if page.url != listing_url:
                def restore_listing():
                    remaining = _remaining_ms(total_deadline)
                    if remaining == 0:
                        raise CollectionError(
                            "download_all browser timeout expired before "
                            "restoring the listing"
                        )
                    _restore_listing(page, listing_url, remaining)

                _cleanup_preserving(
                    primary_error, "listing restoration", restore_listing
                )


def source_key(key_attribute, key):
    """Persisted identity of one keyed item for incremental collection."""
    return f"{key_attribute}={key}"


def download_all(page, context, locator, save_download, options,
                 *, completed_keys=None, before_download=None, deadline=None,
                 keyed_save=False, evidence_callback=None):
    """Download every item from one stable, explicitly keyed locator.

    The initial ordered key set is the contract for the whole action.  The
    list is re-read after every click and the selected element handle is
    checked immediately before use, so re-rendering is supported but shrink,
    reorder, replacement and ambiguous controls fail closed.  Successfully
    persisted records remain committed when a later item fails.  With
    ``allow_empty`` an empty listing completes as an empty result (and serves
    as the run's empty proof, C4); without it the empty listing fails closed.

    Incremental collection requires a keyed persistence adapter. It receives
    source_key as a keyword; completed_keys contains already persisted keys.
    """
    options = _options(
        options,
        names={
            "key_attribute", "max_items", "timeout_ms", "event_window_ms",
            "allow_empty", "incremental", "unpack",
        },
    )
    incremental = options.get("incremental", False)
    if not isinstance(incremental, bool):
        raise CollectionError("incremental must be a boolean")
    if incremental and not keyed_save:
        raise CollectionError("incremental is not supported by this runner")
    if "unpack" in options and options["unpack"] != "pdf":
        raise CollectionError("unpack must be pdf when supplied")
    key_attribute = options.get("key_attribute")
    if not isinstance(key_attribute, str) or not key_attribute.strip():
        raise CollectionError("key_attribute must be a non-empty string")
    allow_empty = options.get("allow_empty", False)
    if not isinstance(allow_empty, bool):
        raise CollectionError("allow_empty must be a boolean")
    max_items = _positive_int(
        options, "max_items", maximum=MAX_DOWNLOAD_ITEMS
    )
    timeout_ms = _positive_int(
        options, "timeout_ms", maximum=MAX_DOWNLOAD_TIMEOUT_MS
    )
    event_window_ms = _positive_int(
        options, "event_window_ms", maximum=MAX_EVENT_WINDOW_MS
    )
    if event_window_ms >= timeout_ms:
        raise CollectionError("event_window_ms must be less than timeout_ms")
    total_deadline = time.monotonic() + timeout_ms / 1000
    if deadline is not None:
        total_deadline = min(total_deadline, deadline)

    keys = _snapshot(locator, key_attribute)
    _validate_snapshot(keys, max_items, allow_empty=allow_empty)
    if evidence_callback is not None:
        evidence_callback(baseline.public_evidence(baseline.capture(locator, keys)))
    if not keys:
        return []
    if completed_keys is None:
        completed_keys = set()
    records = []
    count = len(keys)
    pending = [
        (index, key) for index, key in enumerate(keys)
        if key not in completed_keys
    ]
    pending_count = len(pending)
    if pending_count:
        _require_event_budget(
            total_deadline, pending_count, 0, event_window_ms
        )
    for pending_index, (index, expected_key) in enumerate(pending):
        _require_event_budget(
            total_deadline, pending_count, pending_index, event_window_ms
        )
        while _snapshot(locator, key_attribute) != keys:
            if _remaining_ms(total_deadline) == 0:
                raise CollectionError(
                    f"download list changed after {index} of {count} items "
                    "until the browser timeout expired"
                )
            page.wait_for_timeout(50)

        handle_timeout = _require_event_budget(
            total_deadline, pending_count, pending_index, event_window_ms
        )
        target = locator.nth(index).element_handle(
            timeout=handle_timeout
        )
        if target is None:
            raise CollectionError(
                f"download item {index + 1} of {count} disappeared"
            )
        interrupted = False
        primary_error = None
        try:
            if target.evaluate(_READ_KEY, key_attribute) != expected_key:
                raise CollectionError(
                    f"download list changed after {index} of {count} items"
                )
            if before_download is not None:
                before_download()

            def save_completed(download):
                prepared = (pdf_download(download) if options.get("unpack") == "pdf"
                            else nullcontext(download))
                with prepared as document:
                    if incremental:
                        record = save_download(
                            document, source_key=source_key(key_attribute, expected_key)
                        )
                    else:
                        record = save_download(document)
                completed_keys.add(expected_key)
                return record

            records.append(
                _download_one(
                    page,
                    context,
                    target,
                    save_completed,
                    index,
                    count,
                    total_deadline,
                    event_window_ms,
                    budget_index=pending_index,
                    budget_count=pending_count,
                )
            )
        except RunInterrupted:
            interrupted = True
            raise
        except Exception as error:
            primary_error = error
            raise
        finally:
            if interrupted:
                _dispose_best_effort(target)
            else:
                _cleanup_preserving(
                    primary_error, "element-handle disposal", target.dispose
                )
    return records


def bind_invoice_keys(page, options):
    """Bind a stable derived invoice key to every control of one locator.

    The fixed-core JS expands, guards and derives the keys in-page and sets
    them as the ``key_attribute`` DOM attribute; the YAML values reach the
    page only as evaluate arguments, never interpolated into the JS.  The
    derived keys are untrusted portal-DOM data (the C3a untrusted-input
    contract): they are validated here - str, non-empty after trim, bounded
    length - before they may reach the DOM attribute and the ``source_key``
    DB identity; they are never a file path.  ``rebind_on_change`` installs
    a page-level MutationObserver that re-derives and re-sets the keys as
    the listing mutates.  The returned keys are the bound keys only.
    """
    options = _options(
        options,
        names={
            "locator", "key_from", "key_format", "key_attribute",
            "require_key", "require_unique", "rebind_on_change",
            "expand", "incomplete_if", "allow_empty",
        },
    )
    locator = options.get("locator")
    if not isinstance(locator, dict) or set(locator) - {"selector"}:
        raise CollectionError("locator must be a selector object")
    selector = locator.get("selector")
    if not isinstance(selector, str) or not selector.strip():
        raise CollectionError("locator.selector must be a non-empty string")
    key_from = options.get("key_from")
    if not isinstance(key_from, dict) \
            or sum(key in key_from for key in ("row_cell", "cell_selector")) \
            != 1:
        raise CollectionError(
            "key_from must define exactly one of row_cell and cell_selector"
        )
    if "row_cell" in key_from:
        row_cell = key_from["row_cell"]
        if isinstance(row_cell, bool) or not isinstance(row_cell, int):
            raise CollectionError("key_from.row_cell must be an integer")
        if row_cell < 0:
            raise CollectionError("key_from.row_cell must be at least 0")
    else:
        cell_selector = key_from["cell_selector"]
        if not isinstance(cell_selector, str) or not cell_selector.strip():
            raise CollectionError(
                "key_from.cell_selector must be a non-empty string"
            )
    if "row_selector" in key_from:
        row_selector = key_from["row_selector"]
        if "cell_selector" not in key_from or not isinstance(row_selector, str) \
                or not row_selector.strip():
            raise CollectionError(
                "key_from.row_selector must be a non-empty string next to "
                "cell_selector"
            )
    key_format = options.get("key_format", "raw")
    if key_format not in ("raw", "month_year"):
        raise CollectionError("key_format must be raw or month_year")
    key_attribute = options.get("key_attribute", DEFAULT_BIND_KEY_ATTRIBUTE)
    if not isinstance(key_attribute, str) or not key_attribute.strip():
        raise CollectionError("key_attribute must be a non-empty string")
    require_key = options.get("require_key", True)
    if not isinstance(require_key, bool):
        raise CollectionError("require_key must be a boolean")
    require_unique = options.get("require_unique", True)
    if not isinstance(require_unique, bool):
        raise CollectionError("require_unique must be a boolean")
    rebind_on_change = options.get("rebind_on_change", False)
    if not isinstance(rebind_on_change, bool):
        raise CollectionError("rebind_on_change must be a boolean")
    allow_empty = options.get("allow_empty", False)
    if not isinstance(allow_empty, bool):
        raise CollectionError("allow_empty must be a boolean")
    expand = options.get("expand")
    if expand is not None:
        if not isinstance(expand, dict) \
                or set(expand) - {"selector", "class_from", "class_to"}:
            raise CollectionError(
                "expand must be a class replacement object"
            )
        for field in ("selector", "class_from", "class_to"):
            value = expand.get(field)
            if not isinstance(value, str) or not value.strip():
                raise CollectionError(
                    f"expand.{field} must be a non-empty string"
                )
    incomplete_selector = None
    if "incomplete_if" in options:
        guard = options["incomplete_if"]
        if not isinstance(guard, dict) or set(guard) - {"selector"}:
            raise CollectionError("incomplete_if must be a selector object")
        incomplete_selector = guard.get("selector")
        if not isinstance(incomplete_selector, str) \
                or not incomplete_selector.strip():
            raise CollectionError(
                "incomplete_if.selector must be a non-empty string"
            )

    js_options = {
        "key_from": key_from,
        "key_format": key_format,
        "key_attribute": key_attribute,
        "expand": expand,
        "incomplete_if": incomplete_selector,
    }
    if allow_empty:
        js_options["allow_empty"] = True
    controls = page.locator(selector)
    try:
        entries = controls.evaluate_all(_BIND_INVOICE_KEYS, js_options)
    except RunInterrupted:
        raise
    except Exception as error:
        raise CollectionError(
            f"bind_invoice_keys could not bind the controls in the page: "
            f"{error}"
        ) from error
    if not isinstance(entries, list):
        raise CollectionError(
            "bind_invoice_keys returned an unexpected result from the page"
        )

    bound = []
    seen = set()
    total = len(entries)
    for index, entry in enumerate(entries):
        if entry is None:
            if require_key:
                raise CollectionError(
                    f"bind_invoice_keys control {index + 1} of {total} "
                    "has no derivable key"
                )
            continue
        if not isinstance(entry, str):
            raise CollectionError(
                f"bind_invoice_keys control {index + 1} of {total} "
                "returned a key that is not a string"
            )
        key = entry.strip()
        if not key:
            if require_key:
                raise CollectionError(
                    f"bind_invoice_keys control {index + 1} of {total} "
                    "has no derivable key"
                )
            continue
        if len(key) > MAX_BIND_KEY_LENGTH:
            raise CollectionError(
                f"bind_invoice_keys control {index + 1} of {total} "
                f"returned a key of {len(key)} characters; the bound is "
                f"{MAX_BIND_KEY_LENGTH}"
            )
        if require_unique and key in seen:
            raise CollectionError(
                f"bind_invoice_keys control {index + 1} of {total} "
                "bound a duplicate key"
            )
        seen.add(key)
        bound.append(key)

    if rebind_on_change:
        rebind_args = {
            "selector": selector,
            "key_from": key_from,
            "key_format": key_format,
            "key_attribute": key_attribute,
        }
        try:
            page.evaluate(_BIND_INVOICE_KEYS_REBIND, rebind_args)
        except RunInterrupted:
            raise
        except Exception as error:
            raise CollectionError(
                f"bind_invoice_keys could not install the rebind observer: "
                f"{error}"
            ) from error
    return bound
