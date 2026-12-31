import json
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from billcollector import config, pacing
from billcollector.db import Database


class FakeClock:
    def __init__(self, now=1_000_000):
        self.now = now
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, milliseconds):
        self.sleeps.append(milliseconds)
        self.now += milliseconds


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "bc.db")
    try:
        yield database
    finally:
        database.close()


def test_interval_defaults_environment_settings_and_floors(db, monkeypatch):
    assert pacing.interval_ms(db, "login") == 60_000
    assert pacing.interval_ms(db, "document") == 5_000
    monkeypatch.setenv(pacing.ENV_KEYS["login"], "90")
    monkeypatch.setenv(pacing.ENV_KEYS["document"], "7.5")
    assert pacing.interval_ms(db, "login") == 90_000
    assert pacing.interval_ms(db, "document") == 7_500
    db.set_setting(pacing.SETTING_KEYS["login"], "120")
    assert pacing.interval_ms(db, "login") == 120_000
    db.set_setting(pacing.SETTING_KEYS["login"], "")
    assert pacing.interval_ms(db, "login") == 90_000
    db.set_setting(pacing.SETTING_KEYS["document"], "5.0001")
    assert pacing.interval_ms(db, "document") == 5_001
    for key, value in (
        (pacing.SETTING_KEYS["login"], "59"),
        (pacing.SETTING_KEYS["document"], "4.9"),
        (pacing.SETTING_KEYS["document"], "3600.1"),
        (pacing.SETTING_KEYS["document"], "nan"),
    ):
        db.set_setting(key, value)
        kind = "login" if key == pacing.SETTING_KEYS["login"] else "document"
        with pytest.raises(ValueError):
            pacing.interval_ms(db, kind)


def test_missing_clock_waits_full_interval_then_reserves(db):
    clock = FakeClock()
    pacer = pacing.RequestPacer(db, clock=clock, sleeper=clock.sleep)

    pacer.wait("login", 1_000, 5_000)

    assert clock.sleeps == [1_000]
    assert db.get_request_clock("bourse_direct", "login") == 1_001_000
    pacer.wait("login", 1_000, 5_000)
    assert clock.sleeps == [1_000, 1_000]
    assert db.get_request_clock("bourse_direct", "login") == 1_002_000


def test_early_wakeup_rereads_and_never_dispatches_early(db):
    clock = FakeClock()
    original_sleep = clock.sleep

    def early_sleep(milliseconds):
        if len(clock.sleeps) < 2:
            original_sleep(milliseconds / 2)
        else:
            original_sleep(milliseconds)

    pacer = pacing.RequestPacer(db, clock=clock, sleeper=early_sleep)
    pacer.wait("document", 1_000, 5_000)

    assert clock.sleeps == [500, 250, 250]
    assert db.get_request_clock("bourse_direct", "document") == 1_001_000


def test_deadline_expires_with_zero_dispatch(db):
    clock = FakeClock()
    pacer = pacing.RequestPacer(db, clock=clock, sleeper=clock.sleep)
    dispatched = []

    def protected():
        pacer.wait("document", 5_000, 1_000)
        dispatched.append(clock.now)

    with pytest.raises(pacing.RequestPacingTimeout):
        protected()

    assert dispatched == []
    assert clock.sleeps == [1_000]
    assert db.get_request_clock("bourse_direct", "document") == 1_000_000


def test_compare_and_reserve_is_atomic_and_never_moves_backwards(db, tmp_path):
    path = Path(db.path)
    assert db.reserve_request_clock("bourse_direct", "login", None, 1_000)
    assert not db.reserve_request_clock("bourse_direct", "login", None, 2_000)
    assert not db.reserve_request_clock("bourse_direct", "login", 999, 2_000)
    with pytest.raises(ValueError):
        db.reserve_request_clock("bourse_direct", "login", 1_000, 999)
    assert db.get_request_clock("bourse_direct", "login") == 1_000

    other = Database(path)
    try:
        barrier = threading.Barrier(3)
        results = []

        def reserve():
            connection = Database(path)
            try:
                barrier.wait()
                results.append(connection.reserve_request_clock(
                    "bourse_direct", "login", 1_000, 2_000))
            finally:
                connection.close()

        threads = [threading.Thread(target=reserve) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=10)
        assert sorted(results) == [False, True]
        assert other.get_request_clock("bourse_direct", "login") == 2_000
    finally:
        other.close()


def test_concurrent_callers_are_separated_by_the_interval(tmp_path, monkeypatch):
    path = tmp_path / "shared.db"
    Database(path).close()
    barrier = threading.Barrier(3)
    dispatched = []
    reservations = []
    lock = threading.Lock()
    original_reserve = Database.reserve_request_clock

    def logging_reserve(self, provider, kind, expected, new):
        if expected is not None and callable(new):
            candidate = new

            def timestamp():
                value = candidate()
                with lock:
                    reservations.append(value)
                return value
            new = timestamp
        return original_reserve(self, provider, kind, expected, new)

    monkeypatch.setattr(Database, "reserve_request_clock", logging_reserve)

    def caller():
        database = Database(path)
        try:
            pacer = pacing.RequestPacer(database)
            barrier.wait()
            pacer.wait("document", 100, 5_000)
            with lock:
                dispatched.append(time.time() * 1000)
        finally:
            database.close()

    threads = [threading.Thread(target=caller) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)
    assert len(dispatched) == 2
    assert abs(dispatched[1] - dispatched[0]) >= 50
    assert len(reservations) == 2
    assert abs(reservations[1] - reservations[0]) >= 100


def test_timestamp_is_captured_after_write_lock_wait(tmp_path):
    path = tmp_path / "locked.db"
    database = Database(path)
    locker = Database(path)
    try:
        assert database.reserve_request_clock("bourse_direct", "login", None, 1_000)
        locker.conn.execute("BEGIN IMMEDIATE")
        clock = FakeClock(1_000)
        started = threading.Event()
        results = []
        errors = []

        def reserve():
            started.set()
            try:
                results.append(database.reserve_request_clock(
                    "bourse_direct", "login", 1_000, clock))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=reserve)
        thread.start()
        assert started.wait(timeout=5)
        time.sleep(0.05)
        clock.now = 2_000
        locker.conn.commit()
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert errors == []
        assert results == [True]
        assert database.get_request_clock("bourse_direct", "login") == 2_000
    finally:
        locker.close()
        database.close()


def test_legacy_seed_preserves_later_clock_and_higher_interval(db, tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "bourse-direct-rate.json").write_text(
        json.dumps({"at": 1000.1239}), encoding="utf-8")
    (runs / "bourse-direct-document-rate.json").write_text(
        json.dumps({"at": 2000.0001}), encoding="utf-8")
    db.set_setting("login_request_interval_seconds", "120")
    db.set_setting("document_request_interval_seconds", "10")

    pacing.seed_legacy_request_clocks(db, runs)

    assert db.get_setting(pacing.SETTING_KEYS["login"]) == "120"
    assert db.get_setting(pacing.SETTING_KEYS["document"]) == "10"
    assert db.get_request_clock("bourse_direct", "login") == 1_000_124
    assert db.get_request_clock("bourse_direct", "document") == 2_000_001

    db.reserve_request_clock("bourse_direct", "login", 1_000_124, 2_000_000)
    db.set_setting(pacing.SETTING_KEYS["login"], "180")
    db.conn.execute(
        "UPDATE ProviderRequestClock SET last_at_ms=1000000 "
        "WHERE provider='bourse_direct' AND kind='document'")
    db.conn.commit()
    db.set_setting(pacing.SETTING_KEYS["document"], "5")
    pacing.seed_legacy_request_clocks(db, runs)
    assert db.get_setting(pacing.SETTING_KEYS["login"]) == "180"
    assert db.get_request_clock("bourse_direct", "login") == 2_000_000
    assert db.get_setting(pacing.SETTING_KEYS["document"]) == "10"
    assert db.get_request_clock("bourse_direct", "document") == 2_000_001
    snapshot = (
        db.get_setting(pacing.SETTING_KEYS["login"]),
        db.get_setting(pacing.SETTING_KEYS["document"]),
        db.get_request_clock("bourse_direct", "login"),
        db.get_request_clock("bourse_direct", "document"),
    )
    pacing.seed_legacy_request_clocks(db, runs)
    assert snapshot == (
        db.get_setting(pacing.SETTING_KEYS["login"]),
        db.get_setting(pacing.SETTING_KEYS["document"]),
        db.get_request_clock("bourse_direct", "login"),
        db.get_request_clock("bourse_direct", "document"),
    )


def test_legacy_seed_keeps_higher_environment_and_ignores_bad_files(
        db, tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "bourse-direct-rate.json").write_text("not-json", encoding="utf-8")
    (runs / "bourse-direct-document-rate.json").write_text(
        json.dumps({"at": True}), encoding="utf-8")
    db.set_setting("document_request_interval_seconds", "10")
    monkeypatch.setenv(pacing.ENV_KEYS["document"], "20")

    pacing.seed_legacy_request_clocks(db, runs)

    assert db.get_setting(pacing.SETTING_KEYS["document"]) is None
    assert pacing.interval_ms(db, "document") == 20_000
    assert db.get_request_clock("bourse_direct", "login") is None
    assert db.get_request_clock("bourse_direct", "document") is None


def test_database_initialization_seeds_legacy_files_idempotently(tmp_path):
    path = tmp_path / "old.db"
    Database(path).close()
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "bourse-direct-rate.json").write_text(
        json.dumps({"at": 1234.5678}), encoding="utf-8")
    connection = sqlite3.connect(path)
    connection.execute(
        "INSERT INTO Settings(key, value) VALUES (?, ?)",
        ("login_request_interval_seconds", "90"))
    connection.commit()
    connection.close()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(config, "RUN_DIR", runs)
    try:
        first = Database(path)
        try:
            assert first.get_setting(pacing.SETTING_KEYS["login"]) == "90"
            assert first.get_request_clock("bourse_direct", "login") == 1_234_568
        finally:
            first.close()
        second = Database(path)
        try:
            assert second.get_setting(pacing.SETTING_KEYS["login"]) == "90"
            assert second.get_request_clock("bourse_direct", "login") == 1_234_568
        finally:
            second.close()
    finally:
        monkeypatch.undo()


def test_candidate_capability_reads_interval_at_use_time_and_bypasses_others(
        db, monkeypatch):
    calls = []

    class Pacer:
        def wait(self, kind, interval_ms, timeout_ms):
            calls.append((kind, interval_ms, timeout_ms))

    ctx = SimpleNamespace(
        db=db, bourse_direct_candidate=object(), _request_pacer=Pacer())
    monkeypatch.setenv(pacing.ENV_KEYS["login"], "90")
    assert pacing.wait_for_candidate(ctx, "login", 1000) is True
    db.set_setting(pacing.SETTING_KEYS["login"], "120")
    assert pacing.wait_for_candidate(ctx, "login", 1000) is True
    assert [call[1] for call in calls] == [90_000, 120_000]
    ctx.bourse_direct_candidate = None
    assert pacing.wait_for_candidate(ctx, "login", 1000) is False
    assert len(calls) == 2


def test_invalid_primitive_arguments_are_rejected(db):
    pacer = pacing.RequestPacer(db, clock=FakeClock(), sleeper=lambda _ms: None)
    with pytest.raises(ValueError):
        pacing.interval_ms(db, "other")
    with pytest.raises(ValueError):
        pacer.wait("document", -1, 100)
    with pytest.raises(ValueError):
        pacer.wait("document", 100, -1)
    with pytest.raises(pacing.RequestPacingTimeout):
        pacer.wait("document", 100, 0)
