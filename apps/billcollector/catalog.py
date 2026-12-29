# -*- coding: utf-8 -*-
"""The community recipe catalog (Recipe Library W1).

The discovery/install layer of the recipe library: the
``index.json`` of the official ``billcollector-recipes`` repo (or of
any self-hosted catalog source - recipe file URLs are derived from the
catalog URL, so a plain directory of files works too) lists the
available recipes with a sha256 pin each. The default index and recipe
URLs use one reviewed, immutable commit SHA.

API (Design contract section 3 of
``.kilo/plans/1796796611393-community-recipe-library-phase1.md``):

- :data:`DEFAULT_CATALOG_URL` - the built-in catalog source.
- :func:`catalog_enabled` / :func:`catalog_url` - the Settings rows
  (``recipe_catalog_enabled`` / ``recipe_catalog_url``); both keys are
  deliberately absent from ``config.DEFAULT_SETTINGS`` (absent row =
  default behavior, the documented vault-key pattern).
- :func:`fetch_index` / :func:`fetch_index_full` - a bounded (10 s)
  GET + defensive parse; a failed fetch serves the stale cache
  (``DATA_DIR/recipe_catalog.json``), flagged stale.
- :func:`contribute_repo_for` - the Contribute / Push PR target
  (``(git_url, base_branch)``), derived from the catalog URL for the
  official GitHub shape or the ``recipe_contribute_repo`` override;
  ``None`` when Mode A is unavailable (self-hosted / plain-dir /
  disabled catalogs).
- :func:`raw_url` / :func:`fetch_recipe_file` - the recipe file URL
  derived from the catalog base + the engine filename convention; the
  sha256 pin is verified against the raw file bytes.
- :func:`review_recipe` / :func:`install` - fetch + the full
  ``recipes.validate_recipe`` gate + an explicit diff review; manual writes
  require the reviewed text and re-check every hash at write time. The local
  write never commits - publishing is the editor's explicit, quality-gated
  Contribute / Push action.
- :func:`seed_missing` - the D6 startup auto-seed (missing files only, never
  overwrites), restricted to full-SHA raw-GitHub catalog URLs.
- :func:`row_state` - install / installed / update_available.

Every entry point fails soft: a tuple result, never an exception to
the caller; the local recipe table renders regardless of the catalog
state (the D3 hard guarantee).
"""

import difflib
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

from . import config, recipe_safety, recipes, version

logger = logging.getLogger(__name__)

CATALOG_COMMIT = "a3093d9d2109c52b34ef4b8df255a0dbd277785f"
DEFAULT_CATALOG_URL = (
    "https://raw.githubusercontent.com/s-t-e-f-a-n/"
    f"billcollector-recipes/{CATALOG_COMMIT}/index.json"
)
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")

# The index fetch is a 10 s bound, the per-file fetch a 15 s bound
# (page-load-only and worker-thread trade-off, documented in the UI).
INDEX_TIMEOUT = 10
FILE_TIMEOUT = 15

# The falsy spellings of the recipe_catalog_enabled setting (TEXT).
_FALSEY = ("0", "false")


def catalog_enabled(db) -> bool:
    """Whether the recipe catalog is on (D3: on by default).

    The ``recipe_catalog_enabled`` Settings row is deliberately absent
    from ``config.DEFAULT_SETTINGS``: absent row -> on; ``"0"`` /
    ``"false"`` (case-insensitive) -> off; any other value -> on."""
    value = db.get_setting("recipe_catalog_enabled")
    if value is None:
        return True
    return str(value).strip().lower() not in _FALSEY


def catalog_url(db):
    """The effective catalog URL: ``None`` when the catalog is
    disabled, the ``recipe_catalog_url`` row when it holds a
    non-empty value, else :data:`DEFAULT_CATALOG_URL`.

    Both catalog keys are deliberately absent from
    ``config.DEFAULT_SETTINGS`` (absent row = default behavior): the
    Settings Save writes every FIELDS key, so an empty stored URL must
    mean "default", not "disabled"."""
    if not catalog_enabled(db):
        return None
    value = db.get_setting("recipe_catalog_url")
    if value is not None and str(value).strip():
        return str(value).strip()
    return DEFAULT_CATALOG_URL


# An HTTPS github.com repo URL: https://github.com/<owner>/<repo>
# (an optional ``.git`` suffix and trailing slash are tolerated).
_GITHUB_REPO_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9._-]+)/"
    r"([A-Za-z0-9._-]+?)(?:\.git)?/?$")

# The official catalog URL shape: the raw.githubusercontent.com index
# of a GitHub repo (one branch segment).
_RAW_GITHUB_INDEX_RE = re.compile(
    r"^https://raw\.githubusercontent\.com/([A-Za-z0-9._-]+)/"
    r"([A-Za-z0-9._-]+)/([^/]+)/index\.json$")


def _github_repo_url(url: str) -> bool:
    """Whether ``url`` is an HTTPS github.com repo URL (the only PR
    target shape the container can push - no SSH keys, no ``gh``)."""
    return _GITHUB_REPO_URL_RE.match(str(url).strip()) is not None


def contribute_repo_for(db):
    """The Contribute / Push PR target as ``(git_url, base_branch)``,
    or ``None`` when Mode A is unavailable.

    The optional ``recipe_contribute_repo`` Settings row (an HTTPS
    git URL; deliberately absent from ``config.DEFAULT_SETTINGS``)
    wins verbatim - no branch, so the base branch is ``main``.  A
    non-GitHub or non-HTTPS override is rejected (``None``).  With no
    override the target is derived from the effective catalog URL: the
    ``raw.githubusercontent.com/<owner>/<repo>/<branch>/index.json``
    shape maps to ``https://github.com/<owner>/<repo>.git`` on
    ``<branch>``.  Anything else (a plain directory of recipe files,
    another host, a disabled catalog, an unparseable URL) returns
    ``None`` - such deployments keep Mode B (copy-paste) only."""
    override = db.get_setting("recipe_contribute_repo")
    if override is not None and str(override).strip():
        url = str(override).strip()
        if not _github_repo_url(url):
            return None
        return url, "main"
    url = catalog_url(db)
    if url is None:
        return None
    match = _RAW_GITHUB_INDEX_RE.match(str(url).strip())
    if match is None:
        return None
    owner, repo, branch = match.groups()
    if COMMIT_SHA_RE.fullmatch(branch):
        branch = "main"
    return f"https://github.com/{owner}/{repo}.git", branch


def cache_path() -> Path:
    """The catalog cache file (``DATA_DIR/recipe_catalog.json``)."""
    return config.DATA_DIR / "recipe_catalog.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# A catalog ``verified_at`` older than this many days is "stale" (the
# portal may have changed since the last verified run): the UI shows an
# amber note, it is never a hard block.
VERIFIED_STALE_DAYS = 180


def verified_age(entry: dict) -> tuple[str | None, bool]:
    """The ``(verified_at, stale)`` pair for a catalog entry.

    ``verified_at`` is the entry's ``YYYY-MM-DD`` date (``None`` when the
    key is missing or not a date); ``stale`` is True when that date is
    more than :data:`VERIFIED_STALE_DAYS` days in the past in the daemon's
    local date zone. Missing and invalid values both yield ``(None, False)`` -
    a recipe without evidence is simply unverified, not stale."""
    value = entry.get("verified_at")
    if not isinstance(value, str):
        return None, False
    try:
        when = datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError:
        return None, False
    age_days = (datetime.now().date() - when.date()).days
    return when.strftime("%Y-%m-%d"), age_days > VERIFIED_STALE_DAYS


def _read_cache(url):
    """The cached ``(payload, fetched_at)`` for exactly ``url``, or
    ``(None, None)``: a missing or corrupt cache file, or a cache of
    another source, is no cache."""
    try:
        raw = json.loads(cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(raw, dict) or raw.get("url") != url:
        return None, None
    return raw.get("payload"), raw.get("fetched_at")


def _write_cache(url, payload, fetched_at) -> None:
    try:
        cache_path().parent.mkdir(parents=True, exist_ok=True)
        cache_path().write_text(
            json.dumps({"url": url, "fetched_at": fetched_at,
                        "payload": payload}),
            encoding="utf-8")
    except (OSError, TypeError, ValueError):
        logger.warning("catalog cache write failed", exc_info=True)


def _parse_entries(payload):
    """The entry list of a fetched index payload, or ``None`` for an
    unexpected top-level shape (a JSON object with a ``recipes``
    list).

    An entry is a dict carrying a non-empty ``service`` and a
    non-empty ``sha256``; entries without both are dropped and unknown
    extra keys are tolerated (the index is community data, the app's
    install gate is authoritative)."""
    if not isinstance(payload, dict):
        return None
    items = payload.get("recipes")
    if not isinstance(items, list):
        return None
    entries = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            service = config.validate_service_key(item.get("service"))
        except ValueError:
            continue
        if (service.strip() and str(item.get("sha256") or "").strip()):
            entries.append(item)
    return entries


def _fetch_fresh(url, timeout=INDEX_TIMEOUT, deadline=None):
    """One bounded GET + defensive parse: ``(entries, error,
    fetched_at)`` - on success ``error`` is None; on any failure the
    entries are ``[]`` and ``fetched_at`` is None.

    ``deadline`` (monotonic seconds, optional) is the setup-check bound:
    the fetch is skipped entirely once the deadline has passed (``error``
    is ``"check timed out"``); otherwise the request timeout is capped at
    the remaining budget. The default ``None`` keeps the unbounded fetch
    (the install/seed path is untouched)."""
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return [], "check timed out", None
        timeout = min(timeout, remaining)
    try:
        response = requests.get(url, timeout=timeout, allow_redirects=False)
    except requests.RequestException as e:
        return [], f"fetch failed: {type(e).__name__}: {e}", None
    if response.status_code != 200:
        return [], f"fetch failed: HTTP {response.status_code}", None
    try:
        payload = json.loads(response.text)
    except ValueError:
        return [], "index is not valid JSON", None
    entries = _parse_entries(payload)
    if entries is None:
        return [], ("unexpected index format (want an object with a "
                    "'recipes' list)"), None
    fetched_at = _now()
    _write_cache(url, payload, fetched_at)
    return entries, None, fetched_at


def fetch_index_full(url, timeout=INDEX_TIMEOUT, deadline=None):
    """GET the catalog index at ``url`` and parse it defensively.

    Returns ``(entries, error, fetched_at, stale)``: on a fresh
    success ``error`` is None and ``stale`` is False; when the fetch
    fails and a cache for exactly this URL exists, the cached entries
    are served with ``stale`` True and the fetch ``error``; otherwise
    the entries are ``[]``. Never raises to the caller.

    ``deadline`` (monotonic seconds, optional) is the setup-check bound,
    passed to the fetch: a deadline that has already passed reports the
    fetch as ``"check timed out"``."""
    entries, error, fetched_at = _fetch_fresh(url, timeout, deadline=deadline)
    if error is None:
        return entries, None, fetched_at, False
    payload, cached_at = _read_cache(url)
    if payload is not None:
        cached_entries = _parse_entries(payload)
        if cached_entries is not None:
            return cached_entries, error, cached_at, True
    return [], error, None, False


def fetch_index(url, timeout=INDEX_TIMEOUT):
    """The contract pair of :func:`fetch_index_full`:
    ``(entries, error)``."""
    entries, error, _fetched_at, _stale = fetch_index_full(url, timeout)
    return entries, error


def index_min_contributing_version(url) -> str | None:
    """Return the optional top-level ``min_contributing_version`` from the
    cached catalog index for ``url``, or ``None`` when absent."""
    if not url:
        return None
    payload, _fetched_at = _read_cache(url)
    if not isinstance(payload, dict):
        return None
    val = str(payload.get("min_contributing_version") or "").strip()
    return val or None


def cached_index(url) -> dict | None:
    """Return the cached top-level ``index.json`` payload for exactly
    ``url``, or ``None``: no cache, a cache of another source, or a
    non-object payload. The public accessor behind the Contribute dialog's
    index-entry preview (the fetch layer is the only writer)."""
    if not url:
        return None
    payload, _fetched_at = _read_cache(url)
    return payload if isinstance(payload, dict) else None


def is_entry_compatible(
    entry: dict,
    *,
    current_version: str | None = None,
    current_schema: int = recipes.RECIPE_SCHEMA_VERSION,
) -> tuple[bool, str | None]:
    """Return ``(True, None)`` if ``entry`` can run on this BillCollector
    instance, or ``(False, reason)`` when ``min_billcollector`` or
    ``schema_version`` exceeds the local instance."""
    if not isinstance(entry, dict):
        return True, None
    min_bc = str(entry.get("min_billcollector") or "").strip()
    if min_bc:
        cur = current_version if current_version is not None else version.resolve_version()
        if not version.version_satisfies(cur, min_bc):
            return False, f"Requires BillCollector >= {min_bc}"
    raw_schema = entry.get("schema_version")
    if raw_schema is not None:
        try:
            req_schema = int(raw_schema)
        except (TypeError, ValueError):
            req_schema = current_schema
        if req_schema > current_schema:
            return False, f"Requires recipe schema v{req_schema}"
    return True, None


def raw_url(catalog_url, service) -> str:
    """The recipe file URL of ``service`` under the catalog source:
    the catalog URL's base (a trailing ``index.json`` is stripped) +
    the engine's conventional filename, so a self-hosted catalog
    source works, not just GitHub raw."""
    base = str(catalog_url)
    if base.endswith("index.json"):
        base = base[: -len("index.json")]
    if not base.endswith("/"):
        base += "/"
    return base + config.recipe_filename_for(service)


def fetch_recipe_file(catalog_url, entry, timeout=FILE_TIMEOUT):
    """GET the recipe file of ``entry`` and verify its sha256 pin.

    Returns ``(text, error)``; the digest is computed over the raw
    file bytes (the index pins the bytes). Shared by the install and
    the detail-view preview. Never raises to the caller."""
    try:
        service = config.validate_service_key(entry.get("service"))
    except (AttributeError, ValueError):
        return None, "invalid service key"
    url = raw_url(catalog_url, service)
    try:
        response = requests.get(url, timeout=timeout, allow_redirects=False)
    except requests.RequestException as e:
        return None, f"fetch failed: {type(e).__name__}: {e}"
    if response.status_code != 200:
        return None, f"fetch failed: HTTP {response.status_code}"
    data = response.content
    digest = hashlib.sha256(data).hexdigest()
    expected = str(entry.get("sha256") or "").strip()
    if digest != expected:
        return None, (f"sha256 mismatch: index {expected[:12] or '<empty>'} "
                      f"vs file {digest[:12]}")
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError as e:
        return None, f"recipe file is not valid UTF-8: {e}"


def catalog_revision(url) -> str | None:
    """Return the full commit SHA of a raw-GitHub index URL, if pinned."""
    match = _RAW_GITHUB_INDEX_RE.match(str(url or ""))
    if match and COMMIT_SHA_RE.fullmatch(match.group(3)):
        return match.group(3)
    return None


def is_pinned_catalog_url(url) -> bool:
    return catalog_revision(url) is not None


def _hostname(url) -> str | None:
    try:
        host = urlsplit(str(url)).hostname
        return host.rstrip(".").lower() if host else None
    except ValueError:
        return None


def _host_warnings(data, vault_uris) -> list[str]:
    vault_hosts = {host for host in
                   (_hostname(uri) for uri in vault_uris) if host}
    if not vault_hosts:
        return ["vault item URI unavailable; goto host match not checked"]
    warnings = set()
    for _service, _step, url in recipe_safety.iter_goto_urls(data):
        host = _hostname(url)
        if host and host not in vault_hosts:
            warnings.add(
                f"goto host {host} differs from vault item URI host(s): "
                + ", ".join(sorted(vault_hosts)))
    return sorted(warnings)


def review_recipe(db, entry, *, vault_uris=()) -> dict:
    """Fetch and validate a recipe and build its explicit review record."""
    url = catalog_url(db)
    review = {
        "ok": False,
        "error": None,
        "catalog_url": url,
        "entry_sha256": str(entry.get("sha256") or "").strip(),
        "text": None,
        "recipe_sha256": None,
        "local_sha256": None,
        "destination_sha256": None,
        "diff": [],
        "host_warnings": [],
        "pinned": is_pinned_catalog_url(url),
        "revision": catalog_revision(url),
    }
    if url is None:
        review["error"] = "catalog disabled"
        return review
    try:
        service = config.validate_service_key(entry.get("service"))
    except ValueError:
        review["error"] = "invalid service key"
        return review
    compat, reason = is_entry_compatible(entry)
    if not compat:
        review["error"] = reason
        return review
    local_path = config.recipe_path_for(service)
    destination = config.recipe_save_path_for(service)
    review["local_sha256"] = recipes.recipe_file_sha256(local_path)
    review["destination_sha256"] = recipes.recipe_file_sha256(destination)
    if ((local_path.exists() and review["local_sha256"] is None)
            or (destination.exists() and review["destination_sha256"] is None)):
        review["error"] = "local recipe is unreadable; review again"
        return review
    try:
        local_text = (local_path.read_text(encoding="utf-8")
                      if local_path.exists() else "")
    except OSError:
        review["error"] = "local recipe is unreadable; review again"
        return review
    text, error = fetch_recipe_file(url, entry)
    if error is not None:
        review["error"] = error
        return review
    review["text"] = text
    review["recipe_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    review["diff"] = list(difflib.unified_diff(
        local_text.splitlines(), text.splitlines(),
        fromfile="local", tofile="catalog", lineterm=""))
    ok, gate_error, data = recipes.validate_recipe(text)
    if not ok:
        review["error"] = f"validation failed: {gate_error}"
        return review
    review["host_warnings"] = _host_warnings(data, vault_uris)
    review["ok"] = True
    return review


def _install_review(url, entry, review, *, overwrite=True):
    try:
        service = config.validate_service_key(entry.get("service"))
    except ValueError:
        return False, "invalid service key"
    compat, reason = is_entry_compatible(entry)
    if not compat:
        return False, reason
    if (not isinstance(review, dict) or review.get("catalog_url") != url
            or review.get("entry_sha256") != str(entry.get("sha256") or "").strip()):
        return False, "catalog changed; review again"
    text = review.get("text")
    if not isinstance(text, str):
        return False, "catalog review required; no file written"
    digest = hashlib.sha256(text.encode()).hexdigest()
    if digest != str(entry.get("sha256") or "").strip():
        return False, "catalog changed; review again"
    local_path = config.recipe_path_for(service)
    destination = config.recipe_save_path_for(service)
    if (recipes.recipe_file_sha256(local_path) != review.get("local_sha256")
            or recipes.recipe_file_sha256(destination)
            != review.get("destination_sha256")):
        return False, "local recipe changed; review again"
    ok, gate_error, _data = recipes.validate_recipe(text)
    if not ok:
        return False, f"validation failed: {gate_error}"
    tmp = destination.with_name(destination.name + ".tmp")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        if overwrite:
            os.replace(tmp, destination)
        else:
            try:
                os.link(tmp, destination)
            except FileExistsError:
                return False, "local recipe already exists"
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False, f"cannot write recipe file: {e}"
    return True, None


def install(db, entry, *, review=None, allow_pinned_seed=False, overwrite=True):
    """Write only a current reviewed recipe, or an allowed pinned seed.

    Manual callers must supply :func:`review_recipe`'s record. Startup seeding
    may omit it only for a raw-GitHub URL pinned to a full commit SHA. The
    entry, catalog URL, local/destination hashes and full validation gate are
    checked again at write time. Returns ``(ok, error)`` and never commits.
    """
    url = catalog_url(db)
    if url is None:
        return False, "catalog disabled"
    try:
        config.validate_service_key(entry.get("service"))
    except ValueError:
        return False, "invalid service key"
    compat, reason = is_entry_compatible(entry)
    if not compat:
        return False, reason
    if review is None:
        if not allow_pinned_seed or not is_pinned_catalog_url(url):
            return False, "catalog review required; no file written"
        review = review_recipe(db, entry)
        if not review["ok"]:
            return False, review["error"]
    return _install_review(url, entry, review, overwrite=overwrite)


def seed_missing(db) -> int:
    """The D6 startup auto-seed: install the catalog recipe of every
    task service whose local recipe file is missing.

    Returns the seeded count. A disabled or unreachable catalog seeds
    nothing; a failed fetch still seeds from the stale cache; every
    per-entry failure is logged and skipped. Never raises, never
    blocks startup, never overwrites an existing file."""
    seeded = 0
    try:
        services = []
        for task in db.list_tasks():
            key = task["service"].lower().replace(" ", "_")
            if key not in services:
                services.append(key)
        url = catalog_url(db)
        if url is None:
            return 0
        if not is_pinned_catalog_url(url):
            logger.warning("auto-seed disabled for an unpinned catalog; "
                           "review manual installs instead")
            return 0
        entries, error, _fetched_at, stale = fetch_index_full(url)
        if error is not None and not entries:
            logger.info("auto-seed: catalog unavailable (%s)", error)
            return 0
        if error is not None:
            logger.warning("auto-seed: catalog fetch failed, using the "
                           "stale cache (%s)", error)
        by_key = {str(e["service"]): e for e in entries}
        for key in services:
            entry = by_key.get(key)
            if entry is None:
                continue
            if config.recipe_path_for(key).exists():
                continue
            ok, ierror = install(db, entry, overwrite=False,
                                 allow_pinned_seed=True)
            if ok:
                seeded += 1
                logger.info("auto-seed: installed %s from the catalog%s",
                            key, " (stale cache)" if stale else "")
            else:
                logger.warning("auto-seed: %s skipped (%s)", key, ierror)
    except Exception:
        logger.warning("auto-seed aborted", exc_info=True)
    return seeded


def row_state(entry) -> str:
    """The install state of ``entry`` against the local recipe file:
    ``incompatible`` (exceeds local BillCollector or recipe schema version),
    ``install`` (the local ``config.recipe_path_for`` file is
    missing), ``installed`` (the file's sha256 equals the pin), or
    ``update_available`` (the file exists but differs - the app cannot
    tell an upstream update from a local edit; the update
    confirmation carries the warning)."""
    compat, _reason = is_entry_compatible(entry)
    if not compat:
        return "incompatible"
    path = config.recipe_path_for(str(entry["service"]))
    if not path.exists():
        return "install"
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "update_available"
    if digest == str(entry.get("sha256") or "").strip():
        return "installed"
    return "update_available"
