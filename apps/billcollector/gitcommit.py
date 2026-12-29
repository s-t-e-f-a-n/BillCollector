# -*- coding: utf-8 -*-
"""Git auto-commit for UI recipe edits (M2 chunk D5.2) and recipe
publication (Mode A: PRs against the recipes repo).

Locked decision 13: a recipe edit saved in the UI commits exactly the
recipe file (never ``git add -A`` - the repo is a bind mount on the
NAS, single operator, and unrelated dirty files must never be swept
into the commit), with the message ``recipe(<service>): <summary>``.
A no-op save (nothing staged changed) is a success, not an error:
``git commit`` with nothing staged reports "nothing to commit".

Mode A (the Contribute / Push dialog's "Push branch & open PR"
action) is a separate flow that never touches the BillCollector
checkout: it makes an ephemeral shallow clone of the recipes repo
under ``DATA_DIR/contribute/``, writes the gate-checked recipe bytes
plus the ``index.json`` update, runs the app-owned ``catalog_gate.py``
validator against the clone as data (minimal environment, fail closed),
commits with the version trailers, pushes by URL with the ``GITHUB_TOKEN`` env-var
token (redacted from every output - git errors echo push URLs) and
opens the PR through the GitHub REST API (the image ships no
``gh``). The clone is removed in ``finally``.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

import requests
import yaml

from . import catalog, config
from .recipes import RECIPE_SCHEMA_VERSION
from .version import resolve_version

# The repo root: the repository containing apps/ (config.APP_DIR).
REPO_ROOT = config.APP_DIR.parent

# How much of a git failure to surface in the UI (the output tail).
TAIL_CHARS = 2000

# The git commands are fast on a local checkout; the timeout bounds a
# wedged NAS mount from freezing the page handler.
GIT_TIMEOUT = 60

# A network clone of the (small) recipes repo gets a wider bound.
CLONE_TIMEOUT = 120

# The GitHub REST API bounds (the PR create/reuse calls).
GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_TIMEOUT = 30

# The index.json entry key order (the recipes-repo README contract).
INDEX_KEY_ORDER = ("service", "name", "description", "sha256",
                   "version", "origin", "updated", "source")

# One in-flight contribution at a time (D9: two browser tabs, one
# NAS); the second click gets the immediate in-progress message.
_CONTRIBUTE_LOCK = threading.Lock()

# An HTTPS github.com repo URL: https://github.com/<owner>/<repo>
# (an optional ``.git`` suffix and a trailing slash are tolerated).
_GITHUB_REPO_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9._-]+)/"
    r"([A-Za-z0-9._-]+?)(?:\.git)?/?$")


def _tail(text: str, width: int = TAIL_CHARS) -> str:
    text = (text or "").strip()
    return text if len(text) <= width else "…" + text[-width:]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=GIT_TIMEOUT)


def _git_clone(repo_url: str, dest: Path,
               base_branch: str) -> subprocess.CompletedProcess:
    """The shallow single-branch clone of ``repo_url`` into ``dest``."""
    return subprocess.run(
        ["git", "clone", "--depth", "1", "--branch", base_branch,
         repo_url, str(dest)],
        capture_output=True, text=True, timeout=CLONE_TIMEOUT)


def git_commit(paths, message: str, repo=None) -> tuple:
    """Stage exactly ``paths`` and commit them with ``message``.

    Returns ``(ok, output)``: "nothing to commit" (no changes to the
    staged paths) is a success; any other non-zero exit or git failure
    is ``(False, output tail)``. ``repo`` overrides the repo root
    (tests)."""
    repo = Path(repo) if repo is not None else REPO_ROOT
    try:
        added = _git(repo, "add", "--", *[str(p) for p in paths])
        if added.returncode != 0:
            return False, _tail(added.stderr or added.stdout)
        committed = _git(repo, "commit", "-m", message)
        if committed.returncode != 0:
            out = (committed.stderr or "") + (committed.stdout or "")
            if "nothing to commit" in out or "no changes added" in out:
                return True, "nothing to commit"
            return False, _tail(out)
        return True, _tail(committed.stdout or "")
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"git failed: {e}"


def github_token() -> str:
    """The fine-grained PAT for the Contribute push: the container
    environment (root ``.env``, operator-managed), never the Settings
    DB."""
    return os.environ.get("GITHUB_TOKEN", "").strip()


def can_contribute_push(db) -> bool:
    """Whether Mode A (clone + push + REST PR against the recipes
    repo) is available (D10): the ``GITHUB_TOKEN`` env var is set and
    the target repo is resolvable. No binary probe - the image ships
    ``git`` and the pinned ``requests`` dependency, which is all this
    flow needs."""
    return bool(github_token()) \
        and catalog.contribute_repo_for(db) is not None


def redact(text: str, *secrets: str) -> str:
    """Every occurrence of each non-empty secret replaced by ``***``
    (the token must never reach logs or the UI - git errors echo the
    push URL, the main leak vector)."""
    out = text or ""
    for secret in secrets:
        if secret:
            out = out.replace(secret, "***")
    return out


def _verified_date(verified_at: str | None) -> str | None:
    """The ``YYYY-MM-DD`` date prefix of a ``Verified-At`` value.

    The index ``verified_at`` key stores the date while the PR trailer
    keeps the full timestamp; the app passes ``str(run["started_at"])``
    (``YYYY-MM-DD HH:MM:SS``). Returns ``None`` when there is no value or
    no leading date, so a garbage timestamp never reaches the index."""
    if not verified_at:
        return None
    head = str(verified_at).strip()[:10]
    try:
        return datetime.strptime(head, "%Y-%m-%d").strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return None


def _optional_entry_keys(country: str | None,
                         verified_at: str | None,
                         verified_by: str | None) -> dict:
    """The non-``None`` optional index keys (``country`` / ``verified_at``
    / ``verified_by``) in their trailing order, or ``{}`` when none are
    set (the keys stay absent so older apps that ignore extra keys are
    unaffected)."""
    keys = {}
    for key, value in (("country", country),
                       ("verified_at", verified_at),
                       ("verified_by", verified_by)):
        if value is not None:
            keys[key] = value
    return keys


def apply_contribution(index: dict, *, service: str, name: str,
                       description: str, sha256: str,
                       source: str,
                       country: str | None = None,
                       verified_at: str | None = None,
                       verified_by: str | None = None) -> tuple[dict, bool]:
    """The ``index.json`` update for a contribution (pure - the input
    is not modified).

    An existing entry (matched by ``service``) gets the recomputed
    ``sha256``, its ``version`` bumped (int + 1, unparseable counts as
    1) and its ``updated`` date set to today; every other key is
    preserved as-is. A new entry is inserted alphabetically by
    ``service`` with the exact :data:`INDEX_KEY_ORDER` key order,
    ``version`` "1", ``origin`` "community" (D11) and ``source`` set
    to the pushed branch URL (D3). Returns ``(new_index, is_new)``.

    ``country`` / ``verified_at`` / ``verified_by`` are the optional
    catalog keys (the country the service operates in, the date of the
    verified run, and who verified it): each is written only when it is
    ``None``-less, appended after the contract keys, and - on an update -
    left untouched when ``None`` so an older caller can't clear them."""
    recipes_list = [dict(entry)
                    for entry in (index or {}).get("recipes", [])
                    if isinstance(entry, dict)]
    today = datetime.now().strftime("%Y-%m-%d")
    optional = _optional_entry_keys(country, verified_at, verified_by)
    for entry in recipes_list:
        if entry.get("service") == service:
            try:
                bumped = str(int(str(entry.get("version", "1"))) + 1)
            except (TypeError, ValueError):
                bumped = "2"
            entry["sha256"] = sha256
            entry["version"] = bumped
            entry["updated"] = today
            entry.update(optional)
            new_index = dict(index or {})
            new_index["recipes"] = recipes_list
            return new_index, False
    entry = {key: value for key, value in (
        ("service", service),
        ("name", name),
        ("description", description),
        ("sha256", sha256),
        ("version", "1"),
        ("origin", "community"),
        ("updated", today),
        ("source", source),
    )}
    entry.update(optional)
    for pos, existing in enumerate(recipes_list):
        if str(existing.get("service", "")) > service:
            recipes_list.insert(pos, entry)
            break
    else:
        recipes_list.append(entry)
    new_index = dict(index or {})
    new_index["recipes"] = recipes_list
    return new_index, True


def derive_contribution_meta(recipe_bytes: bytes,
                             service: str) -> tuple[str, str]:
    """The ``index.json`` ``name`` / ``description`` derivation for a
    contribution from the recipe bytes.

    ``name`` is the first service block's ``serviceName`` (falling back
    to ``service``); ``description`` is the top-level ``description``
    or the first block's, stripped. Safe (no raise, empty derivation)
    on unreadable or invalid YAML."""
    try:
        data = yaml.safe_load(recipe_bytes.decode("utf-8")) or {}
    except (UnicodeDecodeError, yaml.YAMLError):
        return service, ""
    services = data.get("services") if isinstance(data, dict) else None
    first = (services[0] if isinstance(services, list) and services
             and isinstance(services[0], dict) else {})
    name = str(first.get("serviceName") or service)
    description = str(
        (data.get("description") if isinstance(data, dict) else None)
        or first.get("description") or "").strip()
    return name, description


def _run_catalog_gate(clone: Path) -> tuple[bool, str]:
    """Run the trusted app validator against clone data, fail closed.

    No contributor script is executed. The scrubbed environment contains no
    tokens, proxy variables or Python user-site customization, and the trusted
    repository root is the working directory.
    """
    script = REPO_ROOT / "apps" / "billcollector" / "catalog_gate.py"
    if not script.is_file():
        return False, "catalog gate unavailable: app validator is missing"
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(REPO_ROOT),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONPATH": str(REPO_ROOT / "apps"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONSAFEPATH": "1",
    }
    try:
        res = subprocess.run(
            [sys.executable, str(script), "--root", str(clone)],
            capture_output=True, text=True, timeout=GIT_TIMEOUT, env=env,
            cwd=str(REPO_ROOT))
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"catalog gate failed: {e}"
    out = ((res.stdout or "") + (res.stderr or "")).strip()
    return res.returncode == 0, _tail(out)


def create_pr(owner: str, repo: str, branch: str, base_branch: str,
              title: str, body: str, token: str) -> tuple[bool, str]:
    """Open (or reuse) the PR for ``branch`` via the GitHub REST API
    (D7: no ``gh`` binary in the image). An existing open PR for the
    head is reused (idempotent retry); otherwise a new one is created
    on ``base_branch``. Returns ``(True, html_url)`` or
    ``(False, tail)`` - every requests failure becomes a tail, never
    a traceback."""
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "BillCollector",
    }
    try:
        found = requests.get(
            url, headers=headers,
            params={"state": "open", "head": f"{owner}:{branch}"},
            timeout=GITHUB_API_TIMEOUT)
        if found.status_code == 200:
            pulls = found.json()
            if isinstance(pulls, list) and pulls:
                return True, str(pulls[0].get("html_url", ""))
        created = requests.post(
            url, headers=headers,
            json={"title": title, "head": branch,
                  "base": base_branch, "body": body},
            timeout=GITHUB_API_TIMEOUT)
        if created.status_code in (200, 201):
            data = created.json()
            if isinstance(data, dict) and data.get("html_url"):
                return True, str(data["html_url"])
        return False, _tail(
            f"status {created.status_code}: {created.text}")
    except requests.RequestException as e:
        return False, f"PR API failed: {e}"


def _github_owner_repo(repo_url: str):
    """``(owner, repo)`` parsed from an HTTPS github.com repo URL
    (the ``.git`` suffix and a trailing slash are tolerated), or
    ``None`` for any other URL."""
    match = _GITHUB_REPO_URL_RE.match(str(repo_url).strip())
    return (match.group(1), match.group(2)) if match else None


def github_repo_label(repo_url: str) -> str | None:
    """The ``<owner>/<repo>`` display form of an HTTPS github.com
    repository URL (the Contribute dialog's target label), or
    ``None`` for any other URL."""
    match = _GITHUB_REPO_URL_RE.match(str(repo_url).strip())
    return f"{match.group(1)}/{match.group(2)}" if match else None


def _sanitize_branch_service(service: str) -> str:
    """The service name in its branch-safe form (lowercase, every
    other character an underscore)."""
    return re.sub(r"[^a-z0-9_-]", "_", str(service).lower())


def _push_url(repo_url: str, token: str) -> str:
    """The HTTPS push URL with the token injected (pushed by URL, no
    ``remote add`` - the token never lands in ``.git/config``)."""
    return str(repo_url).replace(
        "https://", f"https://x-access-token:{token}@", 1)


def contribute_recipe_pr(
    service: str,
    path,
    run_id: int | None,
    *,
    verified_at: str | None = None,
    country: str | None = None,
    verified_by: str | None = None,
    bc_version: str | None = None,
    schema_version: int | None = None,
    repo_url: str,
    base_branch: str = "main",
    on_progress=None,
) -> tuple[bool, str]:
    """Publish the gate-checked recipe of ``service`` as a PR against
    the recipes repo (Mode A).

    Shallow-clones the target into an ephemeral dir under
    ``DATA_DIR/contribute/`` (always removed in ``finally``), writes
the exact recipe bytes plus the ``index.json`` update, runs the app-owned
catalog gate, commits ``recipe(<service>):
    add|update recipe`` with the version trailers, pushes by URL with
    the env-var token and opens the PR through the REST API. Returns
    ``(True, PR url)`` - or, when the push landed but the PR call
    failed, ``(True, branch url + tail)`` (D7) - and
    ``(False, redacted tail)`` for any blocked step. ``run_id`` is
    accepted for the call-site contract (the bare local run id no
    longer reaches upstream text); ``on_progress`` optionally reports
    the phase (``cloning`` / ``validating`` / ``pushing``).

    When ``verified_at`` is set (a clean verified run exists), the commit
    and PR body carry both evidence trailers - ``Verified-At: <timestamp>``
    and ``Verified-Recipe-Sha256: <sha>`` (the sha of the recipe bytes
    being pushed) - so the recipes repo's ``pr-evidence-gate`` reports
    ``verified`` for the PR. ``country`` / ``verified_at`` (stored as its
    ``YYYY-MM-DD`` date) / ``verified_by`` are written to the index entry
    when provided (the optional catalog keys). A ``verified_at`` claim is
    by construction a clean community run (the ``verified_run`` gate is
    mandatory), so ``verified_by`` defaults to ``"community"`` when it is
    set and ``verified_by`` is left unset."""
    if verified_at and verified_by is None:
        verified_by = "community"
    token = github_token()
    if not token:
        return False, (
            "GitHub token not configured: set GITHUB_TOKEN in the root "
            ".env and recreate the container")
    if not _CONTRIBUTE_LOCK.acquire(blocking=False):
        return False, "a contribution is already in progress"
    clone_dir = None
    try:
        owner_repo = _github_owner_repo(repo_url)
        if owner_repo is None:
            return False, (
                "unsupported contribute repo URL (HTTPS github.com "
                f"only): {repo_url}")
        owner, repo = owner_repo
        stamp = datetime.now()
        branch = (f"recipe/{_sanitize_branch_service(service)}-"
                  f"{stamp.strftime('%Y%m%d')}")
        branch_url = f"https://github.com/{owner}/{repo}/tree/{branch}"

        clone_dir = config.DATA_DIR / "contribute" / (
            f"{_sanitize_branch_service(service)}-"
            f"{stamp.strftime('%Y%m%d%H%M%S')}")
        clone_dir.parent.mkdir(parents=True, exist_ok=True)
        if on_progress is not None:
            on_progress("cloning")
        cloned = _git_clone(repo_url, clone_dir, base_branch)
        if cloned.returncode != 0:
            return False, redact(_tail(cloned.stderr or cloned.stdout), token)

        co = _git(clone_dir, "checkout", "-B", branch)
        if co.returncode != 0:
            return False, redact(_tail(co.stderr or co.stdout), token)

        recipe_src = Path(path)
        try:
            recipe_bytes = recipe_src.read_bytes()
        except OSError as e:
            return False, f"recipe file unreadable: {e}"
        filename = config.recipe_filename_for(service)
        (clone_dir / filename).write_bytes(recipe_bytes)

        try:
            index = json.loads(
                (clone_dir / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            return False, f"index.json unreadable in the clone: {e}"
        try:
            yaml.safe_load(recipe_bytes.decode("utf-8"))
        except yaml.YAMLError as e:
            return False, f"recipe is not valid YAML: {e}"
        name, description = derive_contribution_meta(recipe_bytes, service)

        sha = hashlib.sha256(recipe_bytes).hexdigest()
        new_index, is_new = apply_contribution(
            index, service=service, name=name, description=description,
            sha256=sha, source=branch_url,
            country=country,
            verified_at=_verified_date(verified_at),
            verified_by=verified_by)
        (clone_dir / "index.json").write_text(
            json.dumps(new_index, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")

        if on_progress is not None:
            on_progress("validating")
        gate_ok, gate_out = _run_catalog_gate(clone_dir)
        if not gate_ok:
            return False, redact(f"catalog gate failed: {gate_out}", token)

        resolved_bc = bc_version or resolve_version()
        resolved_schema = (schema_version if schema_version is not None
                           else RECIPE_SCHEMA_VERSION)
        trailers = [
            f"BillCollector-Version: {resolved_bc}",
            f"Recipe-Schema: {resolved_schema}",
        ]
        if verified_at:
            trailers.append(f"Verified-At: {verified_at}")
            trailers.append(f"Verified-Recipe-Sha256: {sha}")
        trailer_block = "\n".join(trailers)
        subject = (f"recipe({service}): add recipe" if is_new
                   else f"recipe({service}): update recipe")
        commit_msg = f"{subject}\n\n{trailer_block}"
        pr_body = (
            f"Automated recipe contribution for `{service}`.\n\n"
            "Quality gates (all passing): schema, semantic, sanitization, "
            "verified run, differs from catalog.\n\n"
            f"{trailer_block}"
        )
        ok, out = git_commit([filename, "index.json"], commit_msg,
                             repo=clone_dir)
        if not ok:
            return False, redact(out, token)

        if on_progress is not None:
            on_progress("pushing")
        pushed = _git(clone_dir, "push", _push_url(repo_url, token), branch)
        if pushed.returncode != 0:
            return False, redact(
                _tail(pushed.stderr or pushed.stdout), token)

        pr_ok, pr_out = create_pr(owner, repo, branch, base_branch,
                                  subject, pr_body, token)
        if pr_ok:
            return True, redact(pr_out, token)
        return True, redact(f"{branch_url}\nPR creation failed: {pr_out}",
                            token)
    except (OSError, subprocess.SubprocessError,
            requests.RequestException) as e:
        return False, redact(f"contribute failed: {e}", token)
    finally:
        if clone_dir is not None:
            shutil.rmtree(clone_dir, ignore_errors=True)
        _CONTRIBUTE_LOCK.release()
