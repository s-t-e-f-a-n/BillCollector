# -*- coding: utf-8 -*-
"""Tests for the recipe catalog core (Recipe Library W1).

No network: ``requests.get`` is stubbed (the repo's boundary-test
pattern, cf. ``test_bc_notify.py``). Each test gets a fresh temp DB
(``Database`` against a tmp file) and temp ``RECIPE_DIR`` /
``DATA_DIR`` dirs (the engine's real recipes are never touched);
``RECIPE_SCHEMA`` stays bound to the built-in dir, so the full
``validate_recipe`` gate runs against the real schema.
"""

import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import catalog, config, recipes  # noqa: E402
from billcollector.db import Database  # noqa: E402

pytestmark = pytest.mark.usefixtures('local_portal_policy')

# The editor suite's proven-valid recipe (full gate: schema + the
# login/variable/method/notice contracts).
RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "svc-a"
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

BROKEN = "steps: [unclosed\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _recipe_text(service: str) -> str:
    return RECIPE.replace('"svc-a"', f'"{service}"')


def _entry(service: str = "svc-a", text: str = None) -> dict:
    """A valid index entry for ``service`` (the sha pins ``text``)."""
    if text is None:
        text = _recipe_text(service)
    return {
        "service": service,
        "name": service,
        "description": "Test recipe",
        "sha256": _sha(text),
        "version": "1",
        "origin": "maintainer",
        "updated": "2026-12-09",
    }


def _reviewed_install(db, entry, **kwargs):
    review = catalog.review_recipe(db, entry)
    assert review["ok"], review["error"]
    return catalog.install(db, entry, review=review, **kwargs)


class _Resp:
    """The stubbed ``requests`` response (status + raw bytes)."""

    def __init__(self, status_code: int, body: bytes = b""):
        self.status_code = status_code
        self.content = body
        self.text = body.decode("utf-8", errors="replace")


@pytest.fixture
def db(tmp_path):
    database = Database(path=tmp_path / "catalog.db")
    yield database
    database.close()


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """Temp RECIPE_DIR + DATA_DIR (the cache home); no overlay."""
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "RECIPE_DIR", recipe_dir)
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", None)
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    return recipe_dir


def _stub_get(monkeypatch, handler):
    """Stub ``requests.get`` with ``handler(url)``; returns the call
    list (url, timeout) pairs."""
    calls = []

    def fake(url, timeout=None, **_kwargs):
        calls.append((url, timeout))
        return handler(url)

    monkeypatch.setattr(catalog.requests, "get", fake)
    return calls


def _index_body(entries) -> bytes:
    return json.dumps({"recipes": entries}).encode("utf-8")


def _catalog_handler(url, entries=None):
    """Dispatch the two catalog URLs (index vs. recipe file)."""
    if entries is None:
        entries = [_entry("svc-a")]
    if url.endswith("index.json"):
        return _Resp(200, _index_body(entries))
    return _Resp(200, _recipe_text("svc-a").encode("utf-8"))


# ---- URL resolution ----------------------------------------------------

def test_catalog_enabled_absent_row_is_on(db):
    assert catalog.catalog_enabled(db) is True


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "False "])
def test_catalog_enabled_falsy_rows_are_off(db, value):
    db.set_setting("recipe_catalog_enabled", value)
    assert catalog.catalog_enabled(db) is False


@pytest.mark.parametrize("value", ["1", "true", "yes"])
def test_catalog_enabled_truthy_rows_are_on(db, value):
    db.set_setting("recipe_catalog_enabled", value)
    assert catalog.catalog_enabled(db) is True


def test_catalog_url_disabled_is_none(db):
    db.set_setting("recipe_catalog_enabled", "0")
    assert catalog.catalog_url(db) is None


def test_catalog_url_absent_row_is_default(db):
    assert catalog.catalog_url(db) == catalog.DEFAULT_CATALOG_URL
    assert catalog.COMMIT_SHA_RE.fullmatch(catalog.CATALOG_COMMIT)
    assert catalog.DEFAULT_CATALOG_URL.endswith(
        f"/{catalog.CATALOG_COMMIT}/index.json")
    assert "/main/" not in catalog.DEFAULT_CATALOG_URL


def test_catalog_url_empty_row_is_default(db):
    db.set_setting("recipe_catalog_url", "   ")
    assert catalog.catalog_url(db) == catalog.DEFAULT_CATALOG_URL


def test_catalog_url_custom_row_wins(db):
    db.set_setting("recipe_catalog_url", "https://host/cat/index.json")
    assert catalog.catalog_url(db) == "https://host/cat/index.json"


# ---- contribute_repo_for ----------------------------------------------

def test_contribute_repo_default_catalog_is_the_official_repo(db):
    assert catalog.contribute_repo_for(db) == (
        "https://github.com/s-t-e-f-a-n/billcollector-recipes.git", "main")


def test_contribute_repo_github_catalog_derives_owner_repo_branch(db):
    db.set_setting("recipe_catalog_url",
                   "https://raw.githubusercontent.com/acme/recipes/dev/"
                   "index.json")
    assert catalog.contribute_repo_for(db) == (
        "https://github.com/acme/recipes.git", "dev")


def test_contribute_repo_pinned_catalog_still_targets_main(db):
    db.set_setting("recipe_catalog_url", catalog.DEFAULT_CATALOG_URL)
    assert catalog.contribute_repo_for(db) == (
        "https://github.com/s-t-e-f-a-n/billcollector-recipes.git", "main")


def test_contribute_repo_override_wins_verbatim(db):
    db.set_setting("recipe_contribute_repo", "https://github.com/me/recipes")
    db.set_setting("recipe_catalog_url",
                   "https://raw.githubusercontent.com/acme/recipes/dev/"
                   "index.json")
    assert catalog.contribute_repo_for(db) == (
        "https://github.com/me/recipes", "main")


@pytest.mark.parametrize("url", [
    "git@github.com:acme/recipes.git",       # SSH: the container has no keys
    "http://github.com/acme/recipes.git",     # plain HTTP
    "https://gitlab.com/acme/recipes.git",    # non-GitHub host
    "https://github.com/acme",                # no repo segment
    "https://github.com/acme/recipes/extra",  # deeper path
])
def test_contribute_repo_unsupported_override_is_none(db, url):
    db.set_setting("recipe_contribute_repo", url)
    assert catalog.contribute_repo_for(db) is None


@pytest.mark.parametrize("url", [
    "/srv/recipes",  # a plain directory of recipe files
    "https://raw.githubusercontent.com/acme/recipes/main/"
    "recipe-pw__examplemobile.yaml",
    "https://example.com/catalog/index.json",  # another host
    "https://raw.githubusercontent.com/acme/recipes/main",  # no index.json
    "https://github.com/acme/recipes.git",  # git URL, not the raw index
])
def test_contribute_repo_unresolvable_catalog_is_none(db, url):
    db.set_setting("recipe_catalog_url", url)
    assert catalog.contribute_repo_for(db) is None


def test_contribute_repo_disabled_catalog_is_none(db):
    db.set_setting("recipe_catalog_enabled", "0")
    assert catalog.contribute_repo_for(db) is None


def test_contribute_repo_blank_override_falls_back_to_the_catalog(db):
    db.set_setting("recipe_contribute_repo", "   ")
    assert catalog.contribute_repo_for(db) == (
        "https://github.com/s-t-e-f-a-n/billcollector-recipes.git", "main")


# ---- fetch_index -------------------------------------------------------

def test_fetch_index_success_writes_cache(db, dirs, monkeypatch):
    url = "https://h/index.json"
    entries = [_entry("svc-a")]
    _stub_get(monkeypatch, lambda u: _Resp(200, _index_body(entries)))
    result, error, fetched_at, stale = catalog.fetch_index_full(url)
    assert error is None
    assert stale is False
    assert [e["service"] for e in result] == ["svc-a"]
    assert fetched_at
    cache_file = dirs.parent / "data" / "recipe_catalog.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8"))
    assert cache["url"] == url
    assert cache["payload"] == {"recipes": entries}
    assert cache["fetched_at"] == fetched_at


def test_fetch_index_contract_pair(db, dirs, monkeypatch):
    url = "https://h/index.json"
    _stub_get(monkeypatch,
              lambda u: _Resp(200, _index_body([_entry("svc-a")])))
    entries, error = catalog.fetch_index(url)
    assert error is None
    assert [e["service"] for e in entries] == ["svc-a"]


@pytest.mark.parametrize("status", [404, 500])
def test_fetch_index_http_error(db, dirs, monkeypatch, status):
    _stub_get(monkeypatch, lambda u: _Resp(status, b"nope"))
    entries, error, fetched_at, stale = catalog.fetch_index_full(
        "https://h/index.json")
    assert entries == []
    assert error is not None
    assert f"HTTP {status}" in error
    assert fetched_at is None
    assert stale is False


def test_fetch_index_network_error(db, dirs, monkeypatch):
    def boom(url, timeout=None, **_kwargs):
        raise requests.ConnectionError("timed out")

    monkeypatch.setattr(catalog.requests, "get", boom)
    entries, error, fetched_at, stale = catalog.fetch_index_full(
        "https://h/index.json")
    assert entries == []
    assert error is not None
    assert "ConnectionError" in error
    assert fetched_at is None
    assert stale is False


def test_fetch_index_bad_json(db, dirs, monkeypatch):
    _stub_get(monkeypatch, lambda u: _Resp(200, b"not json {"))
    entries, error, *_ = catalog.fetch_index_full("https://h/index.json")
    assert entries == []
    assert "JSON" in error


def test_fetch_index_unexpected_shape(db, dirs, monkeypatch):
    _stub_get(monkeypatch, lambda u: _Resp(200, b"[1, 2, 3]"))
    entries, error, *_ = catalog.fetch_index_full("https://h/index.json")
    assert entries == []
    assert "format" in error


def test_fetch_index_drops_entries_without_service_or_sha(
        db, dirs, monkeypatch):
    payload = {"recipes": [
        _entry("svc-a"),
        {"service": "no-sha"},
        {"sha256": "no-service"},
        "junk",
    ]}
    _stub_get(monkeypatch,
              lambda u: _Resp(200, json.dumps(payload).encode("utf-8")))
    entries, error, *_ = catalog.fetch_index_full("https://h/index.json")
    assert error is None
    assert [e["service"] for e in entries] == ["svc-a"]


def test_fetch_index_failed_serves_stale_cache(db, dirs, monkeypatch):
    url = "https://h/index.json"
    _stub_get(monkeypatch,
              lambda u: _Resp(200, _index_body([_entry("svc-a")])))
    _entries, _error, fetched_at, stale = catalog.fetch_index_full(url)
    assert stale is False
    monkeypatch.setattr(catalog.requests, "get",
                        lambda u, timeout=None, **_kwargs: _Resp(500, b"down"))
    entries, error, fetched_at2, stale = catalog.fetch_index_full(url)
    assert stale is True
    assert error is not None
    assert [e["service"] for e in entries] == ["svc-a"]
    assert fetched_at2 == fetched_at


def test_fetch_index_cache_is_url_scoped(db, dirs, monkeypatch):
    _stub_get(monkeypatch,
              lambda u: _Resp(200, _index_body([_entry("svc-a")])))
    catalog.fetch_index_full("https://h/a.json")
    monkeypatch.setattr(catalog.requests, "get",
                        lambda u, timeout=None, **_kwargs: _Resp(404, b"no"))
    entries, error, fetched_at, stale = catalog.fetch_index_full(
        "https://h/b.json")
    assert entries == []
    assert error is not None
    assert fetched_at is None
    assert stale is False


def test_fetch_index_corrupt_cache_is_ignored(db, dirs, monkeypatch):
    (dirs.parent / "data" / "recipe_catalog.json").write_text(
        "{broken", encoding="utf-8")
    monkeypatch.setattr(catalog.requests, "get",
                        lambda u, timeout=None, **_kwargs: _Resp(500, b"down"))
    entries, error, fetched_at, stale = catalog.fetch_index_full(
        "https://h/index.json")
    assert entries == []
    assert error is not None
    assert fetched_at is None
    assert stale is False


# ---- cached_index ------------------------------------------------------

def test_cached_index_returns_the_cached_payload(db, dirs):
    url = "https://h/index.json"
    payload = {"recipes": [{"service": "svc-a"}]}
    catalog._write_cache(url, payload, "2026-12-25T00:00:00Z")
    assert catalog.cached_index(url) == payload


def test_cached_index_is_url_scoped(db, dirs):
    catalog._write_cache("https://h/a.json", {"recipes": []}, "now")
    assert catalog.cached_index("https://h/b.json") is None


def test_cached_index_rejects_a_non_object_payload(db, dirs):
    url = "https://h/index.json"
    catalog._write_cache(url, [1, 2, 3], "now")
    assert catalog.cached_index(url) is None


def test_cached_index_no_cache_or_empty_url_is_none(db, dirs):
    assert catalog.cached_index("https://h/none.json") is None
    assert catalog.cached_index(None) is None
    assert catalog.cached_index("") is None


# ---- raw_url -----------------------------------------------------------

def test_raw_url_strips_index_json_and_uses_convention():
    url = catalog.raw_url(catalog.DEFAULT_CATALOG_URL, "My Utility")
    assert url == (
        "https://raw.githubusercontent.com/s-t-e-f-a-n/"
        f"billcollector-recipes/{catalog.CATALOG_COMMIT}/"
        "recipe-pw__my_utility.yaml")


def test_raw_url_base_without_index_json():
    assert catalog.raw_url("https://host/cat/", "svc") == \
        "https://host/cat/recipe-pw__svc.yaml"
    assert catalog.raw_url("https://host/cat", "svc") == \
        "https://host/cat/recipe-pw__svc.yaml"


# ---- fetch_recipe_file ---------------------------------------------------

def test_fetch_recipe_file_sha_ok(monkeypatch):
    entry = _entry("svc-a")
    _stub_get(monkeypatch,
              lambda u: _Resp(200, _recipe_text("svc-a").encode("utf-8")))
    text, error = catalog.fetch_recipe_file(catalog.DEFAULT_CATALOG_URL,
                                            entry)
    assert error is None
    assert text == _recipe_text("svc-a")


def test_fetch_recipe_file_sha_mismatch(monkeypatch):
    entry = _entry("svc-a")
    entry["sha256"] = "0" * 64
    _stub_get(monkeypatch,
              lambda u: _Resp(200, _recipe_text("svc-a").encode("utf-8")))
    text, error = catalog.fetch_recipe_file(catalog.DEFAULT_CATALOG_URL,
                                            entry)
    assert text is None
    assert "sha256 mismatch" in error


def test_fetch_recipe_file_http_error(monkeypatch):
    entry = _entry("svc-a")
    _stub_get(monkeypatch, lambda u: _Resp(404, b"missing"))
    text, error = catalog.fetch_recipe_file(catalog.DEFAULT_CATALOG_URL,
                                            entry)
    assert text is None
    assert "HTTP 404" in error


def test_catalog_fetches_refuse_redirects(db, dirs, monkeypatch):
    calls = []

    def redirect(url, timeout=None, **kwargs):
        calls.append(kwargs)
        return _Resp(302, b"redirect")

    monkeypatch.setattr(catalog.requests, "get", redirect)
    _entries, error, _fetched, _stale = catalog.fetch_index_full(
        catalog.DEFAULT_CATALOG_URL)
    assert "HTTP 302" in error
    text, file_error = catalog.fetch_recipe_file(
        catalog.DEFAULT_CATALOG_URL, _entry("svc-a"))
    assert text is None
    assert "HTTP 302" in file_error
    assert len(calls) == 2
    assert all(call.get("allow_redirects") is False for call in calls)


def test_fetch_recipe_file_network_error(monkeypatch):
    entry = _entry("svc-a")

    def boom(url, timeout=None, **_kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(catalog.requests, "get", boom)
    text, error = catalog.fetch_recipe_file(catalog.DEFAULT_CATALOG_URL,
                                            entry)
    assert text is None
    assert "ConnectionError" in error


# ---- row_state -----------------------------------------------------------

def test_row_state_missing_file_is_install(dirs):
    assert catalog.row_state(_entry("svc-a")) == "install"


def test_row_state_matching_sha_is_installed(dirs):
    (dirs / config.recipe_filename_for("svc-a")).write_text(
        _recipe_text("svc-a"), encoding="utf-8")
    assert catalog.row_state(_entry("svc-a")) == "installed"


def test_row_state_differing_sha_is_update_available(dirs):
    (dirs / config.recipe_filename_for("svc-a")).write_text(
        _recipe_text("svc-a") + "# local edit\n", encoding="utf-8")
    assert catalog.row_state(_entry("svc-a")) == "update_available"


# ---- install -------------------------------------------------------------

def test_install_writes_overlay_when_configured(db, dirs, tmp_path,
                                                monkeypatch):
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", overlay)
    _stub_get(monkeypatch,
              lambda u: _Resp(200, _recipe_text("svc-a").encode("utf-8")))
    ok, error = _reviewed_install(db, _entry("svc-a"))
    assert ok and error is None
    written = overlay / config.recipe_filename_for("svc-a")
    assert written.read_text(encoding="utf-8") == _recipe_text("svc-a")
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_install_writes_builtin_path_without_overlay(db, dirs, monkeypatch):
    _stub_get(monkeypatch,
              lambda u: _Resp(200, _recipe_text("svc-a").encode("utf-8")))
    ok, error = _reviewed_install(db, _entry("svc-a"))
    assert ok and error is None
    written = dirs / config.recipe_filename_for("svc-a")
    assert written.read_text(encoding="utf-8") == _recipe_text("svc-a")


def test_install_invalid_recipe_writes_nothing(db, dirs, monkeypatch):
    entry = {"service": "svc-a", "sha256": _sha(BROKEN)}
    _stub_get(monkeypatch, lambda u: _Resp(200, BROKEN.encode("utf-8")))
    review = catalog.review_recipe(db, entry)
    assert not review["ok"]
    assert "validation failed" in review["error"]
    ok, error = catalog.install(db, entry, review=review)
    assert not ok
    assert "validation failed" in error
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_install_requires_an_explicit_review(db, dirs, monkeypatch):
    calls = _stub_get(monkeypatch, lambda u: _Resp(
        200, _recipe_text("svc-a").encode("utf-8")))
    ok, error = catalog.install(db, _entry("svc-a"))
    assert not ok
    assert "review required" in error
    assert calls == []
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_install_rejects_a_stale_local_review(db, dirs, monkeypatch):
    _stub_get(monkeypatch, lambda u: _Resp(
        200, _recipe_text("svc-a").encode("utf-8")))
    entry = _entry("svc-a")
    review = catalog.review_recipe(db, entry)
    path = dirs / config.recipe_filename_for("svc-a")
    path.write_text("# concurrent local edit\n", encoding="utf-8")
    ok, error = catalog.install(db, entry, review=review)
    assert not ok
    assert "local recipe changed" in error
    assert path.read_text(encoding="utf-8") == "# concurrent local edit\n"


def test_install_rejects_a_stale_catalog_review(db, dirs, monkeypatch):
    _stub_get(monkeypatch, lambda u: _Resp(
        200, _recipe_text("svc-a").encode("utf-8")))
    entry = _entry("svc-a")
    review = catalog.review_recipe(db, entry)
    entry["sha256"] = "0" * 64
    ok, error = catalog.install(db, entry, review=review)
    assert not ok
    assert "catalog changed" in error
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_review_flags_goto_host_mismatch_and_records_diff(db, dirs, monkeypatch):
    _stub_get(monkeypatch, lambda u: _Resp(
        200, _recipe_text("svc-a").encode("utf-8")))
    review = catalog.review_recipe(
        db, _entry("svc-a"), vault_uris=("https://portal.example/",))
    assert review["ok"], review["error"]
    assert review["diff"]
    assert any("127.0.0.1" in warning and "portal.example" in warning
               for warning in review["host_warnings"])
    matching = catalog.review_recipe(
        db, _entry("svc-a"), vault_uris=("http://127.0.0.1:8787/",))
    assert matching["host_warnings"] == []


def test_install_disabled_catalog_fetches_nothing(db, dirs, monkeypatch):
    db.set_setting("recipe_catalog_enabled", "0")
    calls = _stub_get(monkeypatch,
                      lambda u: _Resp(200,
                                      _recipe_text("svc-a").encode("utf-8")))
    ok, error = catalog.install(db, _entry("svc-a"))
    assert not ok
    assert "disabled" in error
    assert calls == []


# ---- seed_missing --------------------------------------------------------

def test_seed_missing_installs_missing_task_recipe(db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 1
    written = dirs / config.recipe_filename_for("svc-a")
    assert written.read_text(encoding="utf-8") == _recipe_text("svc-a")


def test_seed_missing_skips_an_unpinned_custom_catalog(db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    db.set_setting("recipe_catalog_url", "https://example.com/index.json")
    calls = _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 0
    assert calls == []
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_seed_missing_allows_a_custom_full_sha_catalog(db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    db.set_setting(
        "recipe_catalog_url",
        f"https://raw.githubusercontent.com/acme/recipes/{'a' * 40}/index.json")
    _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 1
    assert (dirs / config.recipe_filename_for("svc-a")).exists()


def test_seed_missing_leaves_existing_file_untouched(db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    path = dirs / config.recipe_filename_for("svc-a")
    path.write_text("# local content\n", encoding="utf-8")
    _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 0
    assert path.read_text(encoding="utf-8") == "# local content\n"


def test_seed_missing_leaves_edited_overlay_untouched(
        db, dirs, tmp_path, monkeypatch):
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    monkeypatch.setattr(config, "RECIPE_EXTRA_DIR", overlay)
    db.create_task("svc-a", "user1", enabled=True)
    path = overlay / config.recipe_filename_for("svc-a")
    path.write_text("# edited overlay\n", encoding="utf-8")
    calls = _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 0
    assert path.read_text(encoding="utf-8") == "# edited overlay\n"
    assert not any(not url.endswith("index.json") for url, _timeout in calls)


def test_seed_missing_does_not_overwrite_a_file_created_during_fetch(
        db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    path = dirs / config.recipe_filename_for("svc-a")
    _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    original_fetch = catalog.fetch_recipe_file

    def racing_fetch(url, entry):
        result = original_fetch(url, entry)
        path.write_text("# concurrent local edit\n", encoding="utf-8")
        return result

    monkeypatch.setattr(catalog, "fetch_recipe_file", racing_fetch)
    assert catalog.seed_missing(db) == 0
    assert path.read_text(encoding="utf-8") == "# concurrent local edit\n"


def test_seed_missing_disabled_catalog_seeds_nothing(db, dirs, monkeypatch):
    db.set_setting("recipe_catalog_enabled", "0")
    db.create_task("svc-a", "user1", enabled=True)
    calls = _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 0
    assert calls == []
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_seed_missing_catalog_down_seeds_nothing(db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)

    def boom(url, timeout=None, **_kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(catalog.requests, "get", boom)
    assert catalog.seed_missing(db) == 0
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_seed_missing_service_not_in_index(db, dirs, monkeypatch):
    db.create_task("svc-z", "user1", enabled=True)
    _stub_get(monkeypatch,
              lambda u: _catalog_handler(u, entries=[_entry("svc-a")]))
    assert catalog.seed_missing(db) == 0
    assert not (dirs / config.recipe_filename_for("svc-z")).exists()


def test_seed_missing_dedupes_tasks_of_one_service(db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    db.create_task("svc-a", "user2", enabled=True)
    calls = _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 1
    file_calls = [c for c in calls if not c[0].endswith("index.json")]
    assert len(file_calls) == 1


def test_seed_missing_stale_index_cache_file_fetch_down(
        db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    _stub_get(monkeypatch, lambda u: _catalog_handler(u))
    assert catalog.seed_missing(db) == 1
    (dirs / config.recipe_filename_for("svc-a")).unlink()

    def boom(url, timeout=None, **_kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(catalog.requests, "get", boom)
    # The index is served from the stale cache, but the recipe file
    # fetch still hits the (down) catalog: the entry is logged and
    # skipped, nothing raises, nothing is written.
    assert catalog.seed_missing(db) == 0
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_seed_missing_per_entry_failure_skips_and_continues(
        db, dirs, monkeypatch):
    db.create_task("svc-a", "user1", enabled=True)
    db.create_task("svc-b", "user1", enabled=True)

    def handler(url):
        if url.endswith("index.json"):
            return _Resp(200, _index_body(
                [_entry("svc-a"), _entry("svc-b")]))
        if url.endswith(config.recipe_filename_for("svc-a")):
            return _Resp(200, _recipe_text("svc-a").encode("utf-8"))
        return _Resp(404, b"missing")

    _stub_get(monkeypatch, handler)
    assert catalog.seed_missing(db) == 1
    assert (dirs / config.recipe_filename_for("svc-a")).exists()
    assert not (dirs / config.recipe_filename_for("svc-b")).exists()


# ---- compatibility gating ------------------------------------------------

def test_is_entry_compatible_and_row_state_incompatible(dirs, monkeypatch):
    entry = _entry("svc-a")
    entry["min_billcollector"] = "9.9.0"
    ok, reason = catalog.is_entry_compatible(entry, current_version="v0.9")
    assert ok is False
    assert "9.9.0" in (reason or "")

    monkeypatch.setattr(catalog.version, "resolve_version", lambda: "v0.9")
    assert catalog.row_state(entry) == "incompatible"

    schema_entry = _entry("svc-b")
    schema_entry["schema_version"] = 99
    ok2, reason2 = catalog.is_entry_compatible(schema_entry, current_version="v0.9")
    assert ok2 is False
    assert "v99" in (reason2 or "")
    assert catalog.row_state(schema_entry) == "incompatible"


def test_catalog_accepts_current_schema_and_refuses_the_next(dirs):
    current = _entry("svc-current")
    current["schema_version"] = recipes.RECIPE_SCHEMA_VERSION
    ok, reason = catalog.is_entry_compatible(current, current_version="v0.9")
    assert ok and reason is None

    future = _entry("svc-future")
    future["schema_version"] = recipes.RECIPE_SCHEMA_VERSION + 1
    ok, reason = catalog.is_entry_compatible(future, current_version="v0.9")
    assert not ok
    assert f"v{recipes.RECIPE_SCHEMA_VERSION + 1}" in (reason or "")


def test_install_refuses_incompatible_entry(db, dirs, monkeypatch):
    entry = _entry("svc-a")
    entry["min_billcollector"] = "9.9.0"
    monkeypatch.setattr(catalog.version, "resolve_version", lambda: "v0.9")
    ok, err = catalog.install(db, entry)
    assert ok is False
    assert "9.9.0" in (err or "")
    assert not (dirs / config.recipe_filename_for("svc-a")).exists()


def test_index_min_contributing_version(dirs, monkeypatch):
    body = json.dumps({
        "min_contributing_version": "0.9.0",
        "recipes": [_entry("svc-a")],
    }).encode("utf-8")
    _stub_get(monkeypatch, lambda u: _Resp(200, body))
    entries, err, _ts, _stale = catalog.fetch_index_full(catalog.DEFAULT_CATALOG_URL)
    assert err is None and len(entries) == 1
    assert catalog.index_min_contributing_version(catalog.DEFAULT_CATALOG_URL) == "0.9.0"


# -- verified_age (the recipe run-evidence staleness helper) -----------------

def test_verified_age_missing_or_invalid_is_unverified():
    assert catalog.verified_age({}) == (None, False)
    assert catalog.verified_age({"verified_at": None}) == (None, False)
    assert catalog.verified_age({"verified_at": "garbage"}) == (None, False)
    assert catalog.verified_age({"verified_at": 123}) == (None, False)


def test_verified_age_fresh_is_not_stale():
    recent = (datetime.now().date() - timedelta(days=30)).strftime("%Y-%m-%d")
    assert catalog.verified_age({"verified_at": recent}) == (recent, False)


def test_verified_age_stale_past_the_threshold(monkeypatch):
    local_now = datetime(2026, 6, 30, 23, 30)
    utc_now = datetime(2026, 7, 1, 0, 30, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return utc_now if tz is not None else local_now

    monkeypatch.setattr(catalog, "datetime", FixedDateTime)
    today = local_now.date()
    stale_date = (today - timedelta(
        days=catalog.VERIFIED_STALE_DAYS + 1)).strftime("%Y-%m-%d")
    assert catalog.verified_age({"verified_at": stale_date}) == \
        (stale_date, True)
    # Exactly at the threshold it is still fresh (strictly older wins).
    boundary = (today - timedelta(
        days=catalog.VERIFIED_STALE_DAYS)).strftime("%Y-%m-%d")
    assert catalog.verified_age({"verified_at": boundary}) == (boundary, False)


@pytest.mark.parametrize('service', [
    'Uppercase', 'bad.dot', 'bad!name', '../outside', 'üser',
])
def test_catalog_entries_reject_noncanonical_service_keys(service):
    payload = {'recipes': [{'service': service, 'sha256': 'a' * 64}]}
    assert catalog._parse_entries(payload) == []


def test_catalog_entries_accept_canonical_service_keys():
    payload = {'recipes': [
        {'service': 'costco_online', 'sha256': 'a' * 64},
        {'service': 'my service-2', 'sha256': 'b' * 64},
    ]}
    assert len(catalog._parse_entries(payload)) == 2
