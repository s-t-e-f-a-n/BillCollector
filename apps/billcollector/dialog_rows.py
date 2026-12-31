"""Bounded incremental collection from native controls in same-page dialogs."""

from contextlib import contextmanager, ExitStack
import json
import re
import time

from playwright.sync_api import Error as PlaywrightError

from . import baseline
from . import collection
from .collection import CollectionError
from .interrupt import RunInterrupted


_SELECTOR_FIELDS = ("rows", "open", "dialog", "items", "item_key", "close")
_VALUE_PREFIX = "dialog-v1:"
_MAX_VALUE_LENGTH = 512

# Native CSS everywhere, including scoped controls. Count every match before
# checking visibility. A selection carries the exact element to be clicked.
_SCAN = """([options, scope, index, panel, expected, limit]) => {
    const visible = node => {
        const rect = node.getBoundingClientRect();
        return node.isConnected && rect.width > 0 && rect.height > 0 &&
            getComputedStyle(node).visibility === 'visible';
    };
    const matches = (root, field) => root.querySelectorAll(options[field].selector);
    const unique = nodes => nodes.length === 1 ? nodes[0] : null;
    const native = node => node && visible(node) &&
        !node.matches(':disabled') && !node.closest('[aria-disabled="true"], [inert]') &&
        (node instanceof HTMLAnchorElement && node.hasAttribute('href') ||
            (node instanceof HTMLButtonElement || node instanceof HTMLInputElement) &&
            ['button', 'submit'].includes(node.type));

    let target = null;
    let keys = [];
    if (scope === 'rows') {
        if (index !== null && matches(document, 'dialog').length)
            return {error: 'dialog already open'};
        const rows = matches(document, 'rows');
        if (!rows.length || rows.length > limit) return {error: 'outer inventory is empty or over its bound'};
        const openers = new Set();
        for (const row of rows) {
            const opener = unique(matches(row, 'open'));
            if (!visible(row) || !native(opener) || openers.has(opener))
                return {error: 'offered row or open control is unavailable or ambiguous'};
            openers.add(opener);
            if (keys.length === index) target = opener;
            keys.push(row.getAttribute(options.row_key.attribute));
        }
    } else {
        const dialogs = matches(document, 'dialog');
        if (dialogs.length > 1 || dialogs.length === 1 && !visible(dialogs[0]))
            return {error: 'dialog is hidden or ambiguous'};
        const current = dialogs[0];
        if (panel && (current ? current !== panel : visible(panel)))
            return {error: 'dialog was replaced or no longer matches'};
        if (scope === 'dialog') return {target: current || null, keys};
        if (!panel || !current) return {error: 'dialog disappeared'};
        if (scope === 'close') {
            target = unique(matches(panel, 'close'));
            if (!native(target)) return {error: 'close control is unavailable or ambiguous'};
            if (Array.from(matches(panel, 'items')).some(item =>
                item.contains(target) || target.contains(item)))
                return {error: 'close control overlaps an invoice control'};
        } else {
            const items = matches(panel, 'items');
            if (!items.length || items.length > limit)
                return {error: 'inner inventory is empty or over its bound'};
            for (const item of items) {
                const label = unique(item.querySelectorAll(options.item_key.cell_selector));
                if (!native(item) || !label || !visible(label))
                    return {error: 'offered item or key cell is unavailable or ambiguous'};
                if (keys.length === index) target = item;
                keys.push(label.textContent);
            }
        }
    }
    if (expected && target !== expected) return {error: 'selected control was replaced'};
    return {keys, target};
}"""


def selectors(options):
    """Expose the complete selector surface to the recipe safety gate."""
    if isinstance(options, dict):
        for name in _SELECTOR_FIELDS:
            field = options.get(name)
            if isinstance(field, dict):
                key = "cell_selector" if name == "item_key" else "selector"
                if isinstance(field.get(key), str):
                    yield field[key]


def validate_options(options):
    """Cross-field checks after the declarative argument schema."""
    if not isinstance(options, dict) or options.get("incremental") is not True:
        raise CollectionError("download_dialog_rows requires incremental: true")
    if not isinstance(options.get("allow_repeated_filenames", False), bool):
        raise CollectionError("allow_repeated_filenames must be a boolean")
    timeout = collection._positive_int(options, "timeout_ms", maximum=collection.MAX_DOWNLOAD_TIMEOUT_MS)
    event = collection._positive_int(options, "event_window_ms", maximum=collection.MAX_EVENT_WINDOW_MS)
    for name in ("max_rows", "max_items"):
        collection._positive_int(options, name, maximum=collection.MAX_DOWNLOAD_ITEMS)
    if event >= timeout:
        raise CollectionError("event_window_ms must be less than timeout_ms")
    attribute = options.get("row_key", {}).get("attribute", "")
    if not isinstance(attribute, str) or not re.fullmatch(r"[a-zA-Z_:][a-zA-Z0-9_:.-]{0,127}", attribute):
        raise CollectionError("row_key.attribute must be a valid attribute name")


def _keys(values):
    keys = tuple(value.strip() if value is not None else "" for value in values)
    if any(not key or len(key) > collection.MAX_BIND_KEY_LENGTH for key in keys):
        raise CollectionError("offered inventory contains a missing or overlong key")
    if len(set(keys)) != len(keys):
        raise CollectionError("offered inventory contains duplicate keys")
    return keys


def _source_key(outer, inner):
    value = _VALUE_PREFIX + json.dumps([outer, inner], ensure_ascii=False, separators=(",", ":"))
    if len(value) > _MAX_VALUE_LENGTH:
        raise CollectionError("stored dialog key value exceeds 512 characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise CollectionError("stored dialog key is not valid Unicode text") from None
    return collection.source_key(collection.DEFAULT_BIND_KEY_ATTRIBUTE, value)


def _dispose(handle):
    try:
        handle.dispose()
    except PlaywrightError:
        # A detached or closed browser target may have released the handle.
        return


class _Events:
    """Monitor the action from the first inspection through final cleanup."""

    def __init__(self, page, context, listeners):
        self.unexpected = False
        self.new_page = False
        self.navigated = False
        self.window = None
        self.end = 0

        def listen(emitter, name, handler):
            emitter.on(name, handler)
            listeners.callback(emitter.remove_listener, name, handler)

        def download(document):
            if self.window is None or time.monotonic() >= self.end:
                self.unexpected = True
            else:
                self.window.append(document)

        def unexpected_download(_document):
            self.unexpected = True

        def popup(other):
            self.new_page = True
            listen(other, "download", unexpected_download)

        def navigation(frame):
            if frame == page.main_frame:
                self.navigated = True

        for other in context.pages:
            if other != page:
                listen(other, "download", unexpected_download)
        listen(page, "download", download)
        listen(context, "page", popup)
        listen(page, "framenavigated", navigation)

    def check(self):
        if self.unexpected:
            raise CollectionError("unexpected download outside the invoice click window")
        if self.new_page or self.navigated:
            raise CollectionError("dialog collection requires the original page without popups")


class _DialogCollection:
    def __init__(self, page, options, events):
        self.page = page
        self.options = options
        self.events = events
        self.deadline = time.monotonic() + options["timeout_ms"] / 1000
        self.event_ms = options["event_window_ms"]
        self.panel = None
        self.opening = False
        self.closing = False

    def remaining(self):
        left = collection._remaining_ms(self.deadline)
        if left <= 0:
            raise CollectionError("dialog invoice action timed out")
        return left

    @contextmanager
    def scan(self, scope, index=None, expected=None, *, limit=None):
        self.remaining()
        result = self.page.evaluate_handle(
            _SCAN, [self.options, scope, index, self.panel, expected, limit],
        )
        try:
            error, keys = result.evaluate("result => [result.error, result.keys]")
            if error:
                raise CollectionError(error)
            yield _keys(keys), result
        finally:
            _dispose(result)

    @contextmanager
    def control(self, scope, index=None, expected_keys=None, *, limit=None, timeout=None,
                cleanup=False):
        if timeout is None:
            timeout = self.remaining
        with self.scan(scope, index, limit=limit) as (keys, result):
            if expected_keys is not None and keys != expected_keys:
                raise CollectionError(f"{scope} inventory drifted")
            handle = result.get_property("target")
            try:
                target = handle.as_element()
                if target is None:
                    raise CollectionError("selected dialog control disappeared")
                target.click(trial=True, timeout=timeout())
                with self.scan(scope, index, target, limit=limit) as (current, _):
                    if current != keys:
                        raise CollectionError(f"{scope} inventory drifted")
                if not cleanup:
                    self.events.check()
                yield target
            finally:
                _dispose(handle)

    def rows(self, expected=None):
        with self.scan("rows", limit=self.options["max_rows"]) as (keys, _):
            if expected is not None and keys != expected:
                raise CollectionError("outer inventory drifted")
            return keys

    def items(self, limit, expected=None):
        with self.scan("items", limit=limit) as (keys, _):
            if expected is not None and keys != expected:
                raise CollectionError("inner inventory drifted")
            return keys

    def visible_dialog(self, *, acquire=False):
        with self.scan("dialog") as (_, result):
            handle = result.get_property("target")
            target = handle.as_element()
            if acquire and target is not None:
                self.panel = target
            else:
                _dispose(handle)
            return target is not None

    def reset_dialog(self):
        if self.panel is not None:
            _dispose(self.panel)
        self.panel = None
        self.opening = False
        self.closing = False

    def wait_dialog(self, *, opening, cleanup=False):
        while self.visible_dialog(acquire=opening) != opening:
            if not cleanup:
                self.events.check()
            self.page.wait_for_timeout(min(25, self.remaining()))
        if not cleanup:
            self.events.check()

    def observe(self, until, *, cleanup=False):
        while time.monotonic() < until:
            if not cleanup:
                self.events.check()
            wait = max(1, int((until - time.monotonic()) * 1000))
            self.page.wait_for_timeout(min(25, wait, self.remaining()))
        if not cleanup:
            self.events.check()

    def quiet(self, *, cleanup=False):
        if self.remaining() <= self.event_ms:
            raise CollectionError("dialog invoice action timed out before the quiet window")
        self.observe(time.monotonic() + self.event_ms / 1000, cleanup=cleanup)

    def open(self, index, rows):
        with self.control("rows", index, rows, limit=self.options["max_rows"]) as target:
            self.opening = True
            target.click(timeout=self.remaining())
        self.wait_dialog(opening=True)
        self.quiet()
        if not self.visible_dialog():
            raise CollectionError("dialog disappeared after opening")
        self.rows(rows)

    def close(self, *, cleanup=False, expected_items=None):
        if self.opening and self.panel is None:
            self.visible_dialog(acquire=True)
        if self.visible_dialog():
            if not self.closing:
                with self.control("close", cleanup=cleanup) as target:
                    if expected_items is not None:
                        self.items(self.options["max_items"], expected_items)
                    if not cleanup:
                        self.events.check()
                    self.closing = True
                    target.click(timeout=self.remaining())
            self.wait_dialog(opening=False, cleanup=cleanup)
            self.quiet(cleanup=cleanup)
            if self.visible_dialog():
                raise CollectionError("dialog reopened after closing")
        self.reset_dialog()

    def download(self, index, items, key, save_download, count, position):
        def available():
            return collection._require_event_budget(self.deadline, count, position, self.event_ms)

        observed = []
        with self.control("items", index, items, limit=self.options["max_items"],
                          timeout=available) as target:
            click_timeout = available()
            self.events.end = self.deadline
            self.events.window = observed
            try:
                target.click(timeout=click_timeout)
                until = time.monotonic() + self.event_ms / 1000
                if until >= self.deadline:
                    raise CollectionError("dialog invoice action timed out during the event window")
                self.events.end = until
                self.observe(until)
            finally:
                self.events.window = None
        self.events.check()
        if len(observed) != 1:
            raise CollectionError(f"invoice click produced {len(observed)} files; expected one")
        self.remaining()
        return save_download(observed[0], source_key=key)

    def collect(self, save_download, known_keys, *, evidence_callback=None):
        rows = self.rows()
        inventory = []
        snapshots = []
        offered = 0
        for row_index, outer in enumerate(rows):
            self.open(row_index, rows)
            limit = self.options["max_items"] - offered
            items = self.items(limit)
            keys = tuple(_source_key(outer, inner) for inner in items)
            for index in range(len(items)):
                with self.control("items", index, items, limit=limit):
                    pass
            snapshot = None
            if evidence_callback is not None:
                snapshot = baseline.capture(
                    self.page.locator(self.options["dialog"]["selector"]).locator(
                        self.options["items"]["selector"]), items)
            self.close(expected_items=items)
            self.rows(rows)
            inventory.append((items, keys))
            if snapshot is not None:
                snapshots.append(snapshot)
            offered += len(items)

        if evidence_callback is not None:
            evidence_callback(baseline.combine(snapshots))
        count = sum(key not in known_keys for _, keys in inventory for key in keys)
        records = []
        for row_index, (items, keys) in enumerate(inventory):
            pending = [(index, key) for index, key in enumerate(keys) if key not in known_keys]
            for index, key in pending:
                collection._require_event_budget(self.deadline, count, len(records), self.event_ms)
                if not self.visible_dialog():
                    self.reset_dialog()
                    self.open(row_index, rows)
                self.rows(rows)
                records.append(self.download(index, items, key, save_download, count, len(records)))
                # Keep the listener outside the click window while late events
                # from this click can still arrive, including after auto-close.
                self.quiet()
                self.rows(rows)
            if pending:
                self.close()
                self.rows(rows)
        self.events.check()
        self.remaining()
        return records

    def cleanup(self):
        try:
            self.close(cleanup=True)
        except PlaywrightError:
            raise CollectionError("dialog browser cleanup failed") from None


def collect_dialog_rows(page, context, save_download, options, known_keys,
                        *, evidence_callback=None):
    """Inventory all rows before clicking any invoice and persist only completed keys."""
    validate_options(options)
    listeners = ExitStack()
    primary = None
    action = None
    try:
        events = _Events(page, context, listeners)
        action = _DialogCollection(page, options, events)
        page.evaluate("selectors => selectors.forEach(s => document.querySelector(s))",
                      list(selectors(options)))
        return action.collect(
            save_download, known_keys, evidence_callback=evidence_callback)
    except PlaywrightError:
        primary = CollectionError("dialog browser control or deadline failed")
        raise primary from None
    except BaseException as error:
        primary = error
        raise
    finally:
        try:
            if (action is not None and action.opening and not action.events.navigated
                    and not isinstance(primary, RunInterrupted)):
                collection._cleanup_preserving(
                    primary, "dialog cleanup", action.cleanup,
                )
        finally:
            try:
                if action is not None:
                    action.reset_dialog()
            finally:
                collection._cleanup_preserving(primary, "dialog listener removal", listeners.close)
