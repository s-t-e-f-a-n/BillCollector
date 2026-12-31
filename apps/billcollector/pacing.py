import json
import math
import os
import time
from pathlib import Path

from . import config

PROVIDER = "bourse_direct"
KINDS = ("login", "document")
SETTING_KEYS = {
    "login": "bourse_direct_login_interval_seconds",
    "document": "bourse_direct_document_interval_seconds",
}
ENV_KEYS = {
    "login": "BC_BOURSE_DIRECT_LOGIN_INTERVAL_SECONDS",
    "document": "BC_BOURSE_DIRECT_DOCUMENT_INTERVAL_SECONDS",
}
DEFAULT_INTERVAL_MS = {"login": 60_000, "document": 5_000}
MIN_INTERVAL_MS = {"login": 60_000, "document": 5_000}
MAX_INTERVAL_MS = 3_600_000
LEGACY_SETTING_KEYS = {
    "login": "login_request_interval_seconds",
    "document": "document_request_interval_seconds",
}
LEGACY_MIN_INTERVAL_MS = {"login": 60_000, "document": 100}
LEGACY_FILENAMES = {
    "login": "bourse-direct-rate.json",
    "document": "bourse-direct-document-rate.json",
}


class RequestPacingTimeout(TimeoutError):
    pass


def _validate_kind(kind):
    if kind not in KINDS:
        raise ValueError("unknown request clock kind")


def _parse_milliseconds(value, kind, minimum_ms, default_ms=None):
    if value is None or (isinstance(value, str) and not value.strip()):
        if default_ms is not None:
            return default_ms
        raise ValueError("interval is required")
    if isinstance(value, bool):
        raise ValueError("interval must be numeric")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise ValueError("interval must be numeric") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("interval must be finite and positive")
    milliseconds = int(math.ceil(seconds * 1000))
    if milliseconds < minimum_ms or milliseconds > MAX_INTERVAL_MS:
        raise ValueError("interval is outside the allowed range")
    return milliseconds


def _format_milliseconds(milliseconds):
    if milliseconds % 1000 == 0:
        return str(milliseconds // 1000)
    return f"{milliseconds / 1000:.3f}".rstrip("0").rstrip(".")


def interval_ms(db, kind, environ=None):
    _validate_kind(kind)
    stored = db.get_setting(SETTING_KEYS[kind]) if db is not None else None
    if stored is not None and str(stored).strip():
        raw = stored
    else:
        source = os.environ if environ is None else environ
        raw = source.get(ENV_KEYS[kind])
        if raw is None or not str(raw).strip():
            return DEFAULT_INTERVAL_MS[kind]
    try:
        return _parse_milliseconds(raw, kind, MIN_INTERVAL_MS[kind])
    except ValueError:
        raise ValueError(f"invalid {SETTING_KEYS[kind]}") from None


def normalize_interval(kind, value):
    _validate_kind(kind)
    try:
        return _format_milliseconds(
            _parse_milliseconds(value, kind, MIN_INTERVAL_MS[kind]))
    except ValueError:
        return None


def format_interval_ms(milliseconds):
    return _format_milliseconds(milliseconds)


def interval_display(db, kind):
    try:
        return format_interval_ms(interval_ms(db, kind))
    except ValueError:
        stored = db.get_setting(SETTING_KEYS[kind]) if db is not None else None
        if stored is not None and str(stored).strip():
            return str(stored)
        return os.environ.get(ENV_KEYS[kind], "")


def _legacy_interval_ms(db, kind):
    raw = db.get_setting(LEGACY_SETTING_KEYS[kind]) if db is not None else None
    try:
        return _parse_milliseconds(
            raw, kind, LEGACY_MIN_INTERVAL_MS[kind], DEFAULT_INTERVAL_MS[kind])
    except ValueError:
        raise ValueError(f"invalid legacy {LEGACY_SETTING_KEYS[kind]}") from None


def _read_legacy_reservation(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or set(value) != {"at"}:
            return None
        timestamp = value["at"]
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
            return None
        if not math.isfinite(timestamp) or timestamp < 0:
            return None
        return int(math.ceil(timestamp * 1000))
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError, OverflowError):
        return None


class RequestPacer:
    def __init__(self, db, *, clock=None, sleeper=None):
        self.db = db
        self.clock = clock or (lambda: time.time() * 1000)
        self.sleeper = sleeper or (lambda milliseconds: time.sleep(milliseconds / 1000))

    def _now(self):
        return int(math.ceil(self.clock()))

    def wait(self, kind, interval_ms, timeout_ms):
        _validate_kind(kind)
        if isinstance(interval_ms, bool) or not isinstance(interval_ms, int) or interval_ms < 0:
            raise ValueError("interval_ms must be a non-negative integer")
        if (isinstance(timeout_ms, bool) or not isinstance(timeout_ms, (int, float))
                or not math.isfinite(timeout_ms) or timeout_ms < 0):
            raise ValueError("timeout_ms must be finite and non-negative")
        deadline = self.clock() + timeout_ms
        while True:
            now = self._now()
            if now >= deadline:
                raise RequestPacingTimeout("request pacing deadline expired before dispatch")
            last_at = self.db.get_request_clock(PROVIDER, kind)
            if last_at is None:
                if self.db.reserve_request_clock(PROVIDER, kind, None, self._now):
                    last_at = self.db.get_request_clock(PROVIDER, kind)
                    target = last_at + interval_ms
                else:
                    continue
            else:
                target = max(now, last_at + interval_ms)
            now = self._now()
            if target > now:
                remaining = deadline - now
                if remaining <= 0:
                    raise RequestPacingTimeout("request pacing deadline expired before dispatch")
                self.sleeper(min(target - now, remaining))
                continue
            if now >= deadline:
                raise RequestPacingTimeout("request pacing deadline expired before dispatch")
            if self.db.reserve_request_clock(PROVIDER, kind, last_at, self._now):
                return

    def seed(self, kind, candidate_ms):
        _validate_kind(kind)
        if (isinstance(candidate_ms, bool) or not isinstance(candidate_ms, int)
                or candidate_ms < 0):
            raise ValueError("candidate_ms must be a non-negative integer")
        while True:
            current = self.db.get_request_clock(PROVIDER, kind)
            if current is not None and current >= candidate_ms:
                return False
            if self.db.reserve_request_clock(PROVIDER, kind, current, candidate_ms):
                return True


def wait_for_candidate(ctx, kind, timeout_ms):
    if getattr(ctx, "bourse_direct_candidate", None) is None:
        return False
    pacer = getattr(ctx, "_request_pacer", None)
    if pacer is None:
        pacer = RequestPacer(ctx.db)
        ctx._request_pacer = pacer
    pacer.wait(kind, interval_ms(ctx.db, kind), timeout_ms)
    return True


def seed_legacy_request_clocks(db, runs_dir=None):
    directory = Path(runs_dir) if runs_dir is not None else config.RUN_DIR
    pacer = RequestPacer(db)
    results = {}
    for kind in KINDS:
        legacy_setting = db.get_setting(LEGACY_SETTING_KEYS[kind])
        path = directory / LEGACY_FILENAMES[kind]
        if ((legacy_setting is None or not str(legacy_setting).strip())
                and not path.exists()):
            results[kind] = False
            continue
        legacy_ms = _legacy_interval_ms(db, kind)
        official_ms = interval_ms(db, kind)
        if legacy_ms > official_ms:
            db.set_setting(SETTING_KEYS[kind], _format_milliseconds(legacy_ms))
        candidate = _read_legacy_reservation(path)
        results[kind] = candidate is not None and pacer.seed(kind, candidate)
    return results
