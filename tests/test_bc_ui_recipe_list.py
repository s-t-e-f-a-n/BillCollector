# -*- coding: utf-8 -*-
"""UI tests for the recipe index page (``/recipes``).

Uses ``nicegui.testing.User`` (no browser), the same pattern as the
recipe editor tests: the main file (pytest.ini ``main_file``) builds the
production wiring against a fresh temp DB (``BC_UI_TEST_DB``), and
``config.RECIPE_DIR`` / ``config.RECIPE_EXTRA_DIR`` are pointed at
per-test temp dirs (the repo's recipes are never touched). The seed
covers the badge states: a valid recipe whose newest conclusive run is
a success (verified), a broken YAML file with a failure run (invalid +
failing), a valid recipe with only an interrupted run (unverified -
interrupted is never evidence), a valid recipe that never ran, and a
service with tasks but no recipe file (the flagged row).

Recipe Library W4 (the merged catalog table): the page fetches the
catalog index once per load, so an autouse fixture stubs
``catalog.fetch_index_full`` for every test in the file - the real
fetch is impossible in the suite anyway (the conftest socket guard
allows loopback only) - with the deterministic pre-W7 degraded default
(the built-in URL 404s until the official repo exists, no cache yet).
The W4 tests override the stub per test and cover: a catalog key
without a local file becomes a flagged row (Install offered) whose
handler writes the sha-pinned file and reloads the page; a
sha-differing local file offers Update with the overwrite
confirmation (Cancel keeps the file, Replace overwrites and reloads);
a disabled catalog renders no catalog column/row/state line and never
fetches; a failed fetch keeps the local table intact with the degraded
state line (the fresh-failure and the stale-cache variants); the
``test*`` service files stay hidden; and no Refresh control exists
(the page re-fetches on every load).
"""

import asyncio
import hashlib
import os
import sys
import time
from pathlib import Path

import pytest
from nicegui import ui

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import catalog  # noqa: E402
from billcollector import config  # noqa: E402
from billcollector.db import Database  # noqa: E402
from billcollector.ui import auth  # noqa: E402

GOOD_PASSWORD = "ui-test-pass-1"

def _el(user, marker: str):
    """The single element carrying ``marker`` (the test's find idiom)."""
    (element,) = user.find(marker=marker).elements
    return element


# The editor suite's proven-valid recipe (full gate: schema + the
# login/variable/method/notice contracts).
RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "SERVICE"
  description: "Full happy path."
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
  - step: 2
    description: "Dismiss the cookie banner."
    graceful: true
    methods:
    - method: "get_by_role"
      arguments:
      - role: "button"
      - name: "Reject"
    - method: "click"
"""

# A broken YAML document (the invalid badge's source; the row's
# valid_error carries its first error line).
BROKEN = "steps: [unclosed\n"


def _recipe(service: str) -> str:
    return RECIPE.replace('"SERVICE"', f'"{service}"')


@pytest.fixture
def testdb():
    """A direct connection to the same DB file the main file created."""
    db = Database(path=os.environ["BC_UI_TEST_DB"])
    yield db
    db.close()


async def _login(user, testdb) -> None:
    """Seed the password and authenticate the simulated session."""
    auth.set_password_hash(testdb, auth.hash_password(GOOD_PASSWORD))
    response = await user.http_client.post(
        "/login", data={"password": GOOD_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def _seed_files(tmp_path, monkeypatch, broken=()) -> Path:
    """The temp RECIPE_DIR with one recipe file per seeded service
    (the keys in ``broken`` carry the broken YAML document instead)."""
    import os
    from datetime import datetime

    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", None)
    older_ts = datetime(2026, 10, 1, 8, 0, 0).timestamp()
    for key in ("svc-a", "svc-b", "svc-c", "svc-d"):
        text = BROKEN if key in broken else _recipe(key)
        p = recipe_dir / config.recipe_filename_for(key)
        p.write_text(text, encoding="utf-8")
        os.utime(p, (older_ts, older_ts))
    return recipe_dir


def _seed_tasks(testdb, recipe_dir=None, stamps=None) -> dict:
    """One task per service key plus the file-less svc-e. The evidence
    states come from fixed started_at stamps: svc-a's newest conclusive
    run is a success (the older failure must not win), svc-b a failure,
    svc-c only an interrupted run, svc-d none, svc-e a success.

    Content-strict evidence (D3): each run is stamped with the
    ``recipe_sha256`` of the content it executed - the digest of the
    recipe file (``recipe_dir``) or an explicit ``stamps`` override (the
    overlay test). A run whose stamp no longer matches the current file
    (or that has none) is not evidence for the current content."""
    def _stamp(key):
        if stamps and key in stamps:
            return stamps[key]
        if recipe_dir is not None:
            p = recipe_dir / config.recipe_filename_for(key)
            if p.exists():
                return hashlib.sha256(p.read_bytes()).hexdigest()
        return None

    ids = {}
    for key in ("svc-a", "svc-b", "svc-c", "svc-d", "svc-e"):
        ids[key] = testdb.create_task(key, "user1", enabled=True)
    run_a1 = testdb.create_run(ids["svc-a"])
    testdb.update_run(run_a1, started_at="2026-10-09 08:00:00",
                      ended_at="2026-10-09 08:04:00", result="failure",
                      recipe_sha256=_stamp("svc-a"))
    run_a2 = testdb.create_run(ids["svc-a"])
    testdb.update_run(run_a2, started_at="2026-10-11 08:00:00",
                      ended_at="2026-10-11 08:04:00", result="success",
                      recipe_sha256=_stamp("svc-a"))
    run_b = testdb.create_run(ids["svc-b"])
    testdb.update_run(run_b, started_at="2026-10-10 09:00:00",
                      ended_at="2026-10-10 09:05:00", result="failure",
                      recipe_sha256=_stamp("svc-b"))
    run_c = testdb.create_run(ids["svc-c"])
    testdb.update_run(run_c, started_at="2026-10-10 10:00:00",
                      ended_at="2026-10-10 10:02:00", result="interrupted",
                      recipe_sha256=_stamp("svc-c"))
    run_e = testdb.create_run(ids["svc-e"])
    testdb.update_run(run_e, started_at="2026-10-12 08:00:00",
                      ended_at="2026-10-12 08:03:00", result="success",
                      recipe_sha256=_stamp("svc-e"))
    return {"ids": ids, "run_a1": run_a1, "run_a2": run_a2,
            "run_b": run_b, "run_c": run_c, "run_e": run_e}


def _table_rows(user) -> list[dict]:
    """The recipe index table's rows (the single ui.table on the page)."""
    (table,) = user.find(kind=ui.table).elements
    return table.rows


# --- Recipe Library W4 (the merged catalog table) --------------------

# The deterministic fetched_at stamp of the W4 stubs (the state line
# shows its first 10 characters).
FETCHED_AT = "2026-12-10T08:00:00+00:00"


def _entry(key: str, name: str = None, sha: str = None,
           version: str = "1", origin: str = "community",
           country: str = None, verified_at: str = None,
           verified_by: str = None) -> dict:
    """One catalog index entry (Design contract section 2 of the plan),
    with the optional run-evidence keys (country / verified_at /
    verified_by) when given."""
    entry = {
        "service": key,
        "name": name or key.replace("_", " "),
        "sha256": sha or "0" * 64,
        "version": version,
        "origin": origin,
    }
    if country is not None:
        entry["country"] = country
    if verified_at is not None:
        entry["verified_at"] = verified_at
    if verified_by is not None:
        entry["verified_by"] = verified_by
    return entry


def _sha(text: str) -> str:
    """The entry's sha256 pin of ``text`` (the index pins the raw file
    bytes; the written file must match it for the row to read as
    installed)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stub_fetch(monkeypatch, entries=(), error=None,
                fetched_at: str = FETCHED_AT,
                stale: bool = False) -> list:
    """A deterministic ``catalog.fetch_index_full`` for the page load.

    The real fetch is impossible in the suite (the conftest socket
    guard allows loopback only) and the page re-fetches on every load,
    so the autouse fixture below gives every test in the file a stub;
    the W4 tests override it. Returns the list of requested URLs."""
    calls: list = []

    def fake(url, timeout=10):
        calls.append(url)
        return list(entries), error, fetched_at, stale

    monkeypatch.setattr(catalog, "fetch_index_full", fake)
    return calls


def _stub_file_fetch(monkeypatch, text: str) -> list:
    """The install gate's file fetch (``catalog.fetch_recipe_file``):
    returns the given recipe text without a network round trip; the full
    validation gate and the write still run (the sha256 check lives in
    the real fetcher - the W1 unit tests' territory - so the entry's pin
    is set to the text's digest and the written file is asserted to
    match it). Returns the list of requested URLs."""
    calls: list = []

    def fake(url, entry, timeout=15):
        calls.append(url)
        return text, None

    monkeypatch.setattr(catalog, "fetch_recipe_file", fake)
    return calls


@pytest.fixture(autouse=True)
def degraded_catalog(monkeypatch):
    """The pre-W7 state for every test in the file: the built-in URL
    404s until the official repo exists, no cache yet (the W4 tests
    override this stub with their own entries)."""
    return _stub_fetch(monkeypatch, error="fetch failed: HTTP 404")


async def _wait(predicate, message: str, timeout: float = 5.0) -> None:
    """Poll until ``predicate()`` holds: the row-action handlers run
    async (the install in a worker thread, then a background page
    reload), so the test yields control until the effect lands (the
    dashboard's D3.2 pattern)."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.01)


def _state_line(user) -> str:
    """The catalog state line's text (the W4 ``catalog-state`` marker)."""
    (label,) = user.find(marker="catalog-state").elements
    return label.text


async def test_rows_badges_and_evidence(user, testdb, tmp_path, monkeypatch):
    """One row per recipe file (key order) then the file-less service:
    the valid/invalid badges with the first error line, the evidence
    badges (verified / failing / unverified with the run date and the
    ``/runs/<id>`` row target), and the no-recipe-file row."""
    recipe_dir = _seed_files(tmp_path, monkeypatch, broken={"svc-b"})
    seed = _seed_tasks(testdb, recipe_dir)
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    rows = _table_rows(user)
    # Files first (sorted by key), then the no-recipe-file service.
    assert [r["key"] for r in rows] == \
        ["svc-a", "svc-b", "svc-c", "svc-d", "svc-e"]
    by_key = {r["key"]: r for r in rows}

    row_a = by_key["svc-a"]
    assert row_a["name"] == "svc-a"
    assert row_a["link"] == "svc-a"
    assert row_a["tasks"] == 1
    assert row_a["overlay"] is False
    assert row_a["valid"] is True
    # Content-strict lifecycle: a content-matched clean success run of a
    # local-only recipe (no catalog pin) is "verified".
    assert row_a["life_state"] == "verified"
    assert row_a["life_label"] == "Verified"
    assert row_a["life_color"] == "sky"
    assert row_a["life_matches"] is True
    # The newest conclusive run wins: the success over the older failure.
    assert row_a["evidence"] == "verified"
    assert row_a["evidence_color"] == "green"
    assert row_a["evidence_date"] == "2026-10-11"
    assert row_a["evidence_run_id"] == seed["run_a2"]

    row_b = by_key["svc-b"]
    assert row_b["valid"] is False
    assert row_b["valid_error"].startswith("invalid YAML")
    assert row_b["life_state"] == "failing"
    assert row_b["life_label"] == "Failing"
    assert row_b["life_color"] == "red"
    assert row_b["evidence"] == "failing"
    assert row_b["evidence_color"] == "red"
    assert row_b["evidence_date"] == "2026-10-10"
    assert row_b["evidence_run_id"] == seed["run_b"]

    # An interrupted run is never evidence; svc-d never ran. Both are
    # local-only recipes with no content-matched passing run -> "draft".
    assert by_key["svc-c"]["valid"] is True
    assert by_key["svc-c"]["life_state"] == "draft"
    assert by_key["svc-c"]["life_matches"] is False
    assert by_key["svc-c"]["evidence"] == "unverified"
    assert by_key["svc-c"]["evidence_run_id"] is None
    assert by_key["svc-d"]["life_state"] == "draft"
    assert by_key["svc-d"]["evidence"] == "unverified"

    # The file-less service: the flagged row (no link, no validation, no
    # lifecycle state) still carries its evidence from the task's runs.
    row_e = by_key["svc-e"]
    assert row_e["link"] is None
    assert row_e["tasks"] == 1
    assert row_e["valid"] is None
    assert row_e["overlay"] is False
    assert row_e["life_state"] is None
    assert row_e["evidence"] == "verified"
    assert row_e["evidence_run_id"] == seed["run_e"]


async def test_overlay_file_shadows_the_builtin(user, testdb, tmp_path,
                                                monkeypatch):
    """A recipe file in RECIPE_EXTRA_DIR shadows the built-in file of
    the same key: one row for the key (not two), the overlay flag, and
    the validation of the overlay file (the built-in is broken here, so
    a row validating the built-in would be invalid)."""
    import os
    from datetime import datetime

    recipe_dir = _seed_files(tmp_path, monkeypatch, broken={"svc-a"})
    # The run executed the overlay content (the valid recipe), not the
    # broken built-in: stamp it with the overlay's digest.
    _seed_tasks(testdb, recipe_dir,
                stamps={"svc-a": _sha(_recipe("svc-a"))})
    extra = tmp_path / "recipes-extra"
    extra.mkdir()
    overlay_file = extra / config.recipe_filename_for("svc-a")
    overlay_file.write_text(_recipe("svc-a"), encoding="utf-8")
    older_ts = datetime(2026, 10, 1, 8, 0, 0).timestamp()
    os.utime(overlay_file, (older_ts, older_ts))
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", extra)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    rows = _table_rows(user)
    assert [r["key"] for r in rows] == \
        ["svc-a", "svc-b", "svc-c", "svc-d", "svc-e"]
    (row_a,) = (r for r in rows if r["key"] == "svc-a")
    assert row_a["overlay"] is True
    assert row_a["valid"] is True
    assert row_a["life_state"] == "verified"
    assert row_a["evidence"] == "verified"


async def test_empty_table_when_no_files_or_tasks(user, testdb, tmp_path,
                                                  monkeypatch):
    """No recipe files and no tasks: an empty table."""
    recipe_dir = tmp_path / "recipes-empty"
    recipe_dir.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", None)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)
    assert _table_rows(user) == []


async def test_unauthenticated_request_redirects_to_login(user):
    response = await user.http_client.get("/recipes", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/login"


async def test_catalog_key_without_local_file_offers_install(
        user, testdb, tmp_path, monkeypatch):
    """A catalog key with no local file (and no task) becomes a flagged
    row (the no-recipe-file pattern) that offers Install; the install
    handler runs the full catalog gate in a worker thread and writes the
    sha-pinned file."""
    text = _recipe("svc-f")
    _stub_fetch(monkeypatch, entries=[_entry("svc-f", sha=_sha(text))])
    file_calls = _stub_file_fetch(monkeypatch, text)
    _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    assert _state_line(user) == \
        f"Catalog: 1 recipes — updated {FETCHED_AT[:10]}"
    rows = _table_rows(user)
    # The local rows are intact; the catalog key is appended as the
    # flagged row (no link, no tasks, no validation).
    assert [r["key"] for r in rows] == \
        ["svc-a", "svc-b", "svc-c", "svc-d", "svc-e", "svc-f"]
    (row_f,) = (r for r in rows if r["key"] == "svc-f")
    assert row_f["link"] is None
    assert row_f["tasks"] == 0
    assert row_f["valid"] is None
    assert row_f["origin"] == "community"
    assert row_f["version"] == "1"
    assert row_f["state"] == "install"

    # Install routes through the rowaction CustomEvent (the body slot's
    # button dispatches it; see ROW_BODY).
    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "install", "key": "svc-f"})
    path = config.recipe_save_path_for("svc-f")
    assert not path.exists()
    await user.should_see(marker="recipe-install-diff")
    await _wait(lambda: next(iter(user.find(
        marker="recipe-install-confirm").elements)).enabled,
                "catalog review did not enable confirmation")
    user.find(marker="recipe-install-confirm").click()
    await _wait(lambda: path.exists(),
                "reviewed install did not write the recipe file")
    assert path.read_text(encoding="utf-8") == text
    assert hashlib.sha256(path.read_bytes()).hexdigest() == _sha(text)
    assert len(file_calls) == 1

    # The page reloads on success (the simulation cannot run the
    # client-side navigation, so the reload is simulated by re-opening
    # the page): the key is now a local-file row in the installed state.
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)
    (row_f,) = (r for r in _table_rows(user) if r["key"] == "svc-f")
    assert row_f["link"] == "svc-f"
    assert row_f["valid"] is True
    assert row_f["state"] == "installed"


async def test_install_review_flags_vault_host_mismatch(
        user, testdb, tmp_path, monkeypatch):
    text = _recipe("svc-f")
    _stub_fetch(monkeypatch, entries=[_entry("svc-f", sha=_sha(text))])
    _stub_file_fetch(monkeypatch, text)
    _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)
    testdb.create_task("svc-f", "user1", enabled=True)
    from billcollector.ui import catalog_review
    monkeypatch.setattr(
        catalog_review, "vault_login_uris",
        lambda *_args: ("https://portal.example/",))
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)
    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "install", "key": "svc-f"})
    await user.should_see(marker="catalog-review-warning")
    warnings = user.find(marker="catalog-review-warning").elements
    assert any("127.0.0.1" in warning.text
               and "portal.example" in warning.text for warning in warnings)
    path = config.recipe_save_path_for("svc-f")
    assert not path.exists()
    user.find(marker="recipe-install-cancel").click()
    assert not path.exists()


async def test_update_confirmation_replaces_the_local_file(
        user, testdb, tmp_path, monkeypatch):
    """A local file that differs from the index's sha pin offers Update;
    the diff review is explicit - Cancel keeps the local file, and Replace
    writes only the reviewed pinned content."""
    new_text = _recipe("svc-a").replace("Full happy path.",
                                        "Full happy path, updated.")
    _stub_fetch(monkeypatch, entries=[_entry("svc-a", sha=_sha(new_text),
                                             version="2")])
    file_calls = _stub_file_fetch(monkeypatch, new_text)
    recipe_dir = _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)
    original = (recipe_dir / config.recipe_filename_for("svc-a")).read_text(
        encoding="utf-8")

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    (row_a,) = (r for r in _table_rows(user) if r["key"] == "svc-a")
    assert row_a["origin"] == "community"
    assert row_a["version"] == "2"
    assert row_a["state"] == "update_available"

    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "update", "key": "svc-a", "name": "svc-a"})
    await user.should_see(marker="recipe-update-message")
    (message,) = user.find(marker="recipe-update-message").elements
    assert "Replace the local recipe for svc-a?" in message.text

    # Cancel keeps the local file; the preceding fetch is the diff review.
    # (The dialog's close itself is not assertable: Dialog.close sets
    # value=False, which the browserless ElementFilter does not model as
    # hidden - the file and the fetch call count are the contract.)
    user.find(marker="recipe-update-cancel").click()
    assert (recipe_dir / config.recipe_filename_for("svc-a")).read_text(
        encoding="utf-8") == original
    assert len(file_calls) == 1

    # Re-offer from a fresh page (the closed dialog's buttons would
    # still match the marker in the simulation): Replace overwrites,
    # and the row reads installed after the reload.
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)
    user.find(kind=ui.table).trigger(
        "rowaction", {"action": "update", "key": "svc-a", "name": "svc-a"})
    await user.should_see(marker="recipe-update-diff")
    await _wait(lambda: next(iter(user.find(
        marker="recipe-update-confirm").elements)).enabled,
                "update review did not enable confirmation")
    user.find(marker="recipe-update-confirm").click()
    path = config.recipe_save_path_for("svc-a")
    await _wait(lambda: path.read_text(encoding="utf-8") == new_text,
                "Replace did not overwrite the local recipe file")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == _sha(new_text)
    assert len(file_calls) == 2

    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)
    (row_a,) = (r for r in _table_rows(user) if r["key"] == "svc-a")
    assert row_a["state"] == "installed"


async def test_disabled_catalog_hides_the_catalog_columns_and_never_fetches(
        user, testdb, tmp_path, monkeypatch, degraded_catalog):
    """A disabled catalog renders the plain local table: no catalog or
    action columns, no state line, and no index fetch at all."""
    testdb.set_setting("recipe_catalog_enabled", "0")
    _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    from billcollector.ui.recipe_list import BASE_COLUMNS
    (table,) = user.find(kind=ui.table).elements
    assert [c["name"] for c in table.columns] == \
        [c["name"] for c in BASE_COLUMNS]
    await user.should_not_see(marker="catalog-state")
    assert degraded_catalog == []
    for row in _table_rows(user):
        assert row["origin"] is None
        assert row["state"] is None


async def test_fetch_failure_keeps_the_local_table(
        user, testdb, tmp_path, monkeypatch, degraded_catalog):
    """A fresh fetch failure (no cache yet - the pre-W7 default, the
    autouse stub's 404) keeps the local table intact and shows the
    degraded state line; the page re-fetches on every load (the reason
    there is no Refresh control)."""
    _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    assert degraded_catalog == [catalog.DEFAULT_CATALOG_URL]
    assert _state_line(user) == \
        "Catalog unavailable (fetch failed: HTTP 404)"
    rows = _table_rows(user)
    assert [r["key"] for r in rows] == \
        ["svc-a", "svc-b", "svc-c", "svc-d", "svc-e"]
    for row in rows:
        assert row["origin"] is None

    await user.open("/recipes")
    assert degraded_catalog == [catalog.DEFAULT_CATALOG_URL,
                                catalog.DEFAULT_CATALOG_URL]


async def test_stale_cache_is_served_with_the_note(user, testdb, tmp_path,
                                                   monkeypatch):
    """A failed fetch with a cache for the URL serves the stale entries
    (the table merges them as usual) with the stale-cache note in the
    state line."""
    text = _recipe("svc-f")
    _stub_fetch(monkeypatch, entries=[_entry("svc-f", sha=_sha(text))],
                error="fetch failed: HTTP 500", stale=True)
    _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    assert _state_line(user) == \
        "Catalog: 1 recipes (stale cache — fetch failed: HTTP 500)"
    (row_f,) = (r for r in _table_rows(user) if r["key"] == "svc-f")
    assert row_f["state"] == "install"


async def test_test_services_are_hidden_from_the_table(user, testdb,
                                                       tmp_path,
                                                       monkeypatch):
    """The local mock portal's regression recipes (the ``test*``
    services) stay out of the table (the filter is in the page function,
    not in ``list_recipe_files``, so the editor routes /recipes/test*
    keep working by direct URL)."""
    recipe_dir = _seed_files(tmp_path, monkeypatch)
    (recipe_dir / config.recipe_filename_for("testfoo")).write_text(
        _recipe("testfoo"), encoding="utf-8")
    _seed_tasks(testdb)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    assert [r["key"] for r in _table_rows(user)] == \
        ["svc-a", "svc-b", "svc-c", "svc-d", "svc-e"]


async def test_no_refresh_control_on_the_page(user, testdb, tmp_path,
                                              monkeypatch):
    """The page carries no Refresh control: the index is re-fetched on
    every load, so a manual refresh would be redundant."""
    _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)
    await user.should_not_see(content="Refresh")


def test_row_links_use_native_anchors():
    """The row body's links must be native <a> elements, not q-link.

    The browserless User simulation never compiles the client template, so
    it cannot catch an unresolved Quasar component: NiceGUI's bundled
    Quasar UMD does not export QLink, and a q-link in the runtime-compiled
    body slot rendered as an inert custom element in the browser (no link
    behavior, no hover affordance).
    """
    from billcollector.ui.recipe_list import ROW_BODY

    assert "<q-link" not in ROW_BODY
    # The service-name link (editor) and the evidence link (run page).
    assert ROW_BODY.count("<a v-if=") == 2
    assert "'/recipes/' + props.row.link" in ROW_BODY
    assert "'/runs/' + props.row.evidence_run_id" in ROW_BODY


async def test_modified_recipe_clears_verified_badge(user, testdb, tmp_path,
                                                     monkeypatch):
    """Editing a recipe file after its last conclusive run changes its
    content, so the run's ``recipe_sha256`` stamp no longer matches the
    current file: the stale verified badge drops and the row shows
    unverified until the new content is run again (content-strict, D3)."""
    recipe_dir = _seed_files(tmp_path, monkeypatch)
    # Stamps run_a2 with the original svc-a digest; editing the file below
    # changes the digest, so the run is no longer evidence for it.
    _seed_tasks(testdb, recipe_dir)
    (recipe_dir / config.recipe_filename_for("svc-a")).write_text(
        _recipe("svc-a") + "\n", encoding="utf-8")
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    rows = _table_rows(user)
    (row_a,) = (r for r in rows if r["key"] == "svc-a")
    assert row_a["valid"] is True
    assert row_a["life_state"] == "draft"
    assert row_a["life_matches"] is False
    assert row_a["evidence"] == "unverified"
    assert row_a["evidence_date"] == ""


# --- Phase 3 item 4 (filter bar + inspector drawer) ------------------

async def test_filter_bar_narrows_the_rows(user, testdb, tmp_path,
                                           monkeypatch):
    """The filter bar narrows the displayed rows: a case-insensitive
    name/key search, the lifecycle state select, and the file-origin
    select (no catalog here: the file rows read ``local``, the file-less
    flagged row has neither an origin nor a state and drops out of every
    specific filter)."""
    recipe_dir = _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb, recipe_dir)
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    search = _el(user, "recipe-filter-search")
    origin = _el(user, "recipe-filter-origin")
    state = _el(user, "recipe-filter-state")

    assert [r["file_origin"] for r in _table_rows(user)] == \
        ["local", "local", "local", "local", None]

    search.set_value("svc-c")
    assert [r["key"] for r in _table_rows(user)] == ["svc-c"]
    search.set_value("")

    state.set_value("failing")
    assert [r["key"] for r in _table_rows(user)] == ["svc-b"]
    state.set_value("draft")
    assert [r["key"] for r in _table_rows(user)] == ["svc-c", "svc-d"]

    origin.set_value("local")
    assert [r["key"] for r in _table_rows(user)] == \
        ["svc-c", "svc-d"]
    state.set_value("all")
    assert [r["key"] for r in _table_rows(user)] == \
        ["svc-a", "svc-b", "svc-c", "svc-d"]

    origin.set_value("pinned")
    assert _table_rows(user) == []

    origin.set_value("all")
    state.set_value("all")
    assert [r["key"] for r in _table_rows(user)] == \
        ["svc-a", "svc-b", "svc-c", "svc-d", "svc-e"]


async def test_filter_origin_pinned_needs_the_catalog_pin(
        user, testdb, tmp_path, monkeypatch):
    """A local file whose content matches the catalog's sha256 pin reads
    ``pinned`` file origin and the Published lifecycle state, and both
    filters narrow the table to exactly that row."""
    text = _recipe("svc-a")
    _stub_fetch(monkeypatch, entries=[_entry("svc-a", sha=_sha(text))])
    recipe_dir = _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb, recipe_dir)

    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    rows = {r["key"]: r for r in _table_rows(user)}
    assert rows["svc-a"]["file_origin"] == "pinned"
    assert rows["svc-a"]["life_state"] == "published"
    assert rows["svc-b"]["file_origin"] == "local"

    origin = _el(user, "recipe-filter-origin")
    origin.set_value("pinned")
    assert [r["key"] for r in _table_rows(user)] == ["svc-a"]

    origin.set_value("all")
    state = _el(user, "recipe-filter-state")
    state.set_value("published")
    assert [r["key"] for r in _table_rows(user)] == ["svc-a"]


async def test_country_filter_verified_badges_and_rerecord_hint(
        user, testdb, tmp_path, monkeypatch):
    """The optional catalog evidence keys (run-evidence tiers 3/4):
    entries with ``country`` feed the Country filter select (the distinct
    codes, sorted) and the rows; the inspector shows the country badge
    and the verified date (amber + the stale note past the 180-day
    threshold); and a pinned recipe whose newest conclusive run failed
    offers the re-record and re-contribute hint."""
    from datetime import datetime, timedelta

    recent = (datetime.now().date() - timedelta(days=30)).strftime("%Y-%m-%d")
    text_a = _recipe("svc-a")
    _stub_fetch(monkeypatch, entries=[
        _entry("svc-a", sha=_sha(text_a), country="US",
               verified_at="2026-01-01"),  # stale
        _entry("svc-b", sha=_sha(BROKEN), country="DE",
               verified_at=recent),
    ])
    recipe_dir = _seed_files(tmp_path, monkeypatch, broken={"svc-b"})
    _seed_tasks(testdb, recipe_dir)
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    rows = {r["key"]: r for r in _table_rows(user)}
    assert rows["svc-a"]["country"] == "US"
    assert rows["svc-a"]["verified_date"] == "2026-01-01"
    assert rows["svc-a"]["verified_stale"] is True
    assert rows["svc-b"]["country"] == "DE"
    assert rows["svc-b"]["verified_stale"] is False
    assert rows["svc-b"]["file_origin"] == "pinned"
    assert rows["svc-c"]["country"] is None

    country = _el(user, "recipe-filter-country")
    assert country.options == ["all", "DE", "US"]
    country.set_value("US")
    assert [r["key"] for r in _table_rows(user)] == ["svc-a"]
    country.set_value("DE")
    assert [r["key"] for r in _table_rows(user)] == ["svc-b"]
    country.set_value("all")

    table = user.find(kind=ui.table)
    # The stale verified date in the inspector (svc-a).
    table.trigger("rowclick", {"key": "svc-a"})
    await user.should_see(marker="recipe-inspector-verified")
    assert _el(user, "recipe-inspector-country").text == "US"
    assert _el(user, "recipe-inspector-verified").text == \
        "verified 2026-01-01 by community — not re-verified in a while"

    # The fresh verified date + the Tier-4 re-record hint (svc-b).
    table.trigger("rowclick", {"key": "svc-b"})
    await user.should_see(marker="recipe-inspector-rerecord-hint")
    assert _el(user, "recipe-inspector-country").text == "DE"
    assert _el(user, "recipe-inspector-verified").text == \
        f"verified {recent} by community"


def test_row_body_dispatches_rowclick_and_guards_links():
    """The row body must dispatch a bubbling rowclick CustomEvent (the
    row key in ``detail``) for the inspector drawer, and must not
    dispatch it for clicks on the row's <a> links (a link click
    navigates; it must not also open the inspector). The selected row is
    highlighted through the row's ``selected`` flag."""
    from billcollector.ui.recipe_list import ROW_BODY

    assert "CustomEvent('rowclick'" in ROW_BODY
    assert "detail: {key: props.row.key}" in ROW_BODY
    assert "$event.target.closest('a')" in ROW_BODY
    assert "props.row.selected" in ROW_BODY


async def test_row_click_opens_the_inspector_drawer(
        user, testdb, tmp_path, monkeypatch):
    """A row click opens the inspector drawer: the row's name, its
    lifecycle state with the one-line explanation, the last evidence
    (the /runs/<id> link for a content-matched run), the service's
    tasks, the validation result and the local file. Switching rows
    re-renders the drawer; clicking the open row again closes it."""
    from billcollector.ui.recipe_list import LIFECYCLE_EXPLANATIONS

    recipe_dir = _seed_files(tmp_path, monkeypatch, broken={"svc-b"})
    seed = _seed_tasks(testdb, recipe_dir)
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    table = user.find(kind=ui.table)
    drawer = _el(user, "recipe-inspector")
    assert drawer.value is False

    table.trigger("rowclick", {"key": "svc-a"})
    await user.should_see(marker="recipe-inspector-title")
    assert drawer.value is True
    assert _el(user, "recipe-inspector-title").text == "svc-a"
    assert _el(user, "recipe-inspector-state").text == "Verified"
    assert _el(user, "recipe-inspector-expl").text == \
        LIFECYCLE_EXPLANATIONS["verified"]
    assert _el(user, "recipe-inspector-editor")._props["href"] == \
        "/recipes/svc-a"
    assert _el(user, "recipe-inspector-evidence")._props["href"] == \
        f"/runs/{seed['run_a2']}"
    assert _el(user, "recipe-inspector-task").text == \
        "user1 · cron — · enabled"
    assert _el(user, "recipe-inspector-validation").text == "valid"
    assert _el(user, "recipe-inspector-file").text == \
        config.recipe_filename_for("svc-a")
    (row_a,) = (r for r in _table_rows(user) if r["key"] == "svc-a")
    assert row_a["selected"] is True

    # A different row re-renders the drawer (svc-b: invalid + failing).
    table.trigger("rowclick", {"key": "svc-b"})
    assert _el(user, "recipe-inspector-title").text == "svc-b"
    assert _el(user, "recipe-inspector-state").text == "Failing"
    assert _el(user, "recipe-inspector-validation").text.startswith(
        "invalid: ")

    # Clicking the open row again closes the drawer and clears the
    # selection highlight.
    table.trigger("rowclick", {"key": "svc-b"})
    assert drawer.value is False
    for row in _table_rows(user):
        assert row["selected"] is False


async def test_inspector_close_button_and_escape(
        user, testdb, tmp_path, monkeypatch):
    """The drawer's close button and the Escape key both close it."""
    _seed_files(tmp_path, monkeypatch)
    _seed_tasks(testdb)
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    table = user.find(kind=ui.table)
    drawer = _el(user, "recipe-inspector")

    table.trigger("rowclick", {"key": "svc-a"})
    assert drawer.value is True
    user.find(marker="recipe-inspector-close").click()
    assert drawer.value is False

    table.trigger("rowclick", {"key": "svc-a"})
    assert drawer.value is True
    user.find(kind=ui.keyboard).trigger("key", {
        "action": "keydown", "repeat": False, "altKey": False,
        "ctrlKey": False, "metaKey": False, "shiftKey": False,
        "key": "Escape", "code": "Escape", "location": 0})
    assert drawer.value is False


async def test_inspector_fileless_row_shows_the_no_file_note(
        user, testdb, tmp_path, monkeypatch):
    """The flagged file-less row's inspector: no lifecycle state, no
    validation, no editor link - the undefined-state note and the
    no-local-file note instead, with the service's run as its evidence."""
    _seed_files(tmp_path, monkeypatch)
    seed = _seed_tasks(testdb)
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    user.find(kind=ui.table).trigger("rowclick", {"key": "svc-e"})
    await user.should_see(marker="recipe-inspector-title")
    assert _el(user, "recipe-inspector-title").text == "svc-e"
    assert _el(user, "recipe-inspector-expl").text.startswith(
        "No local recipe file")
    assert _el(user, "recipe-inspector-file").text == \
        "no local recipe file"
    assert _el(user, "recipe-inspector-evidence")._props["href"] == \
        f"/runs/{seed['run_e']}"
    await user.should_not_see(marker="recipe-inspector-state")
    await user.should_not_see(marker="recipe-inspector-editor")
    await user.should_not_see(marker="recipe-inspector-validation")


async def test_inspector_re_renders_when_the_row_changes(
        user, testdb, tmp_path, monkeypatch):
    """With the drawer open, the ~2 s poll re-renders it when the row's
    state changes (the sig guard): a content-matched clean success run
    flips the draft row to Verified and adds the evidence link."""
    recipe_dir = _seed_files(tmp_path, monkeypatch)
    ids = _seed_tasks(testdb, recipe_dir)
    await _login(user, testdb)
    await user.open("/recipes")
    await user.should_see(kind=ui.table, retries=10)

    table = user.find(kind=ui.table)
    table.trigger("rowclick", {"key": "svc-d"})
    await user.should_see(marker="recipe-inspector-title")
    assert _el(user, "recipe-inspector-state").text == "Draft"
    await user.should_not_see(marker="recipe-inspector-evidence")

    # A clean success run of the current content lands while the drawer
    # is open; the next ~2 s poll re-renders it.
    run = testdb.create_run(ids["ids"]["svc-d"])
    digest = hashlib.sha256(
        (recipe_dir / config.recipe_filename_for("svc-d")).read_bytes()
    ).hexdigest()
    testdb.update_run(run, started_at="2026-10-13 08:00:00",
                      ended_at="2026-10-13 08:03:00", result="success",
                      recipe_sha256=digest)
    await _wait(lambda: _el(user, "recipe-inspector-state").text
                == "Verified", "the inspector did not re-render on the "
           "poll", timeout=6.0)
    assert _el(user, "recipe-inspector-evidence")._props["href"] == \
        f"/runs/{run}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
