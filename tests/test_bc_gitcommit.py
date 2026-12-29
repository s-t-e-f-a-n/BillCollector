# -*- coding: utf-8 -*-
"""Unit tests for the recipe git auto-commit (M2 chunk D5.4).

``git_commit`` is exercised in a real temp git repo (local identity,
no global config touched): a commit lands with the exact message; a
second no-op commit succeeds without a new commit; a dirty unrelated
file is never swept in (only the recipe file is staged/committed).
"""

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import catalog_gate, config, gitcommit  # noqa: E402

pytestmark = pytest.mark.usefixtures('local_portal_policy')

RECIPE_NAME = "recipe-pw__testhappy.yaml"

RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "testhappy"
  description: "Full happy path."
  steps:
  - step: 1
    description: "Open the mock site landing page."
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/happy/"
"""


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A real temp git repo with the recipe file committed."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "ui@test.local")
    _git(repo, "config", "user.name", "UI Test")
    recipe = repo / RECIPE_NAME
    recipe.write_text(RECIPE, encoding="utf-8")
    _git(repo, "add", "--", RECIPE_NAME)
    _git(repo, "commit", "-m", "initial recipe")
    return {"repo": repo, "recipe": recipe}


def test_commit_lands_with_the_exact_message(repo):
    recipe: Path = repo["recipe"]
    recipe.write_text(RECIPE.replace("Full happy path.",
                                     "Edited happy path."), encoding="utf-8")
    ok, out = gitcommit.git_commit(
        [recipe], "recipe(testhappy): Edited happy path.", repo=repo["repo"])
    assert ok is True, out
    assert _git(repo["repo"], "log", "-1", "--pretty=%s") == \
        "recipe(testhappy): Edited happy path."
    assert _git(repo["repo"], "status", "--porcelain") == ""


def test_noop_commit_succeeds_without_a_new_commit(repo):
    ok, out = gitcommit.git_commit(
        [repo["recipe"]], "recipe(testhappy): edited via UI", repo=repo["repo"])
    assert ok is True, out
    assert "nothing to commit" in out
    assert _git(repo["repo"], "rev-list", "--count", "HEAD") == "1"
    assert _git(repo["repo"], "log", "-1", "--pretty=%s") == "initial recipe"


def test_only_the_recipe_file_is_committed_with_a_dirty_repo(repo):
    recipe: Path = repo["recipe"]
    other = repo["repo"] / "other.txt"
    other.write_text("unrelated", encoding="utf-8")
    recipe.write_text(RECIPE.replace("Full happy path.",
                                     "Edited happy path."), encoding="utf-8")
    ok, out = gitcommit.git_commit(
        [recipe], "recipe(testhappy): Edited happy path.", repo=repo["repo"])
    assert ok is True, out
    committed = _git(repo["repo"], "show", "--name-only", "--pretty=")
    assert committed == RECIPE_NAME
    status = _git(repo["repo"], "status", "--porcelain")
    assert "other.txt" in status  # still dirty, never committed


def test_missing_repo_fails_cleanly(tmp_path):
    ok, out = gitcommit.git_commit([tmp_path / "x.yaml"], "m",
                                   repo=tmp_path / "no-repo")
    assert ok is False
    assert out


# ---------------------------------------------------------------------------
# Mode A: contribute_recipe_pr (clone + index update + gate + push + REST PR)
# ---------------------------------------------------------------------------

TOKEN = "SECRET-TOKEN"
CONTRIB_URL = "https://github.com/acme/recipes.git"

CLONE_GATE_STUB = 'raise RuntimeError("contributor validator executed")\n'


def _recipe_text(service):
    return RECIPE.replace("testhappy", service).replace(
        "http://127.0.0.1:8787/happy/", "https://example.com/")


class _SettingsDB:
    """Minimal ``get_setting`` stub for the catalog resolution."""

    def __init__(self, settings=None):
        self._settings = dict(settings or {})

    def get_setting(self, key):
        return self._settings.get(key)


def test_can_contribute_push_requires_token_and_resolvable_repo(monkeypatch):
    db = _SettingsDB({"recipe_catalog_url":
                      "https://raw.githubusercontent.com/acme/recipes/"
                      "dev/index.json"})
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert gitcommit.can_contribute_push(db) is False
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    assert gitcommit.can_contribute_push(db) is True
    # A plain directory catalog has no PR target: Mode B only.
    assert gitcommit.can_contribute_push(
        _SettingsDB({"recipe_catalog_url": "/srv/recipes"})) is False


def test_github_token_strips_and_defaults_empty(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "  abc  ")
    assert gitcommit.github_token() == "abc"
    monkeypatch.delenv("GITHUB_TOKEN")
    assert gitcommit.github_token() == ""


def test_push_url_injects_the_token():
    assert (gitcommit._push_url("https://github.com/acme/recipes.git", "tok")
            == "https://x-access-token:tok@github.com/acme/recipes.git")


def test_redact_replaces_every_occurrence():
    assert gitcommit.redact(f"a{TOKEN}b{TOKEN}c", TOKEN) == "a***b***c"
    assert gitcommit.redact("nothing", "", TOKEN) == "nothing"


# -- apply_contribution (pure) ------------------------------------------------

def _existing_index():
    return {"recipes": [
        {"service": "aaa", "name": "AAA", "description": "a",
         "sha256": "1" * 64, "version": "1", "origin": "community",
         "updated": "2026-12-01", "source": "s"},
        {"service": "coned", "name": "ConEd", "description": "d",
         "sha256": "2" * 64, "version": "3", "origin": "official",
         "updated": "2026-11-01", "source": "s"},
        {"service": "zzz", "name": "ZZZ", "description": "z",
         "sha256": "3" * 64, "version": "x", "origin": "community",
         "updated": "2026-12-01", "source": "s"},
    ]}


def test_apply_contribution_update_touches_only_the_three_fields():
    index = _existing_index()
    snapshot = json.loads(json.dumps(index))
    new, is_new = gitcommit.apply_contribution(
        index, service="coned", name="IGNORED", description="IGNORED",
        sha256="f" * 64, source="IGNORED")
    assert is_new is False
    assert index == snapshot  # pure: the input is not modified
    entry = new["recipes"][1]
    assert entry["sha256"] == "f" * 64
    assert entry["version"] == "4"
    assert entry["updated"] == datetime.now().strftime("%Y-%m-%d")
    assert entry["name"] == "ConEd"      # preserved
    assert entry["origin"] == "official"  # preserved
    assert entry["source"] == "s"         # preserved
    assert list(entry.keys()) == list(gitcommit.INDEX_KEY_ORDER)
    assert new["recipes"][0] == snapshot["recipes"][0]
    assert new["recipes"][2] == snapshot["recipes"][2]


def test_apply_contribution_update_with_unparseable_version():
    new, is_new = gitcommit.apply_contribution(
        _existing_index(), service="zzz", name="n", description="d",
        sha256="f" * 64, source="s")
    assert is_new is False
    assert new["recipes"][2]["version"] == "2"


def test_apply_contribution_new_entry_is_alphabetical_with_key_order():
    new, is_new = gitcommit.apply_contribution(
        _existing_index(), service="mmm", name="MMM", description="md",
        sha256="e" * 64,
        source="https://github.com/acme/recipes/tree/recipe/mmm-20261225")
    assert is_new is True
    services = [e["service"] for e in new["recipes"]]
    assert services == ["aaa", "coned", "mmm", "zzz"]
    entry = new["recipes"][2]
    assert list(entry.keys()) == list(gitcommit.INDEX_KEY_ORDER)
    assert entry["version"] == "1"
    assert entry["origin"] == "community"
    assert entry["name"] == "MMM"
    assert entry["description"] == "md"
    assert entry["source"] == \
        "https://github.com/acme/recipes/tree/recipe/mmm-20261225"
    assert entry["updated"] == datetime.now().strftime("%Y-%m-%d")


def test_apply_contribution_new_entry_optional_keys_trailing_order():
    new, is_new = gitcommit.apply_contribution(
        {"recipes": []}, service="bge", name="BGE", description="d",
        sha256="c" * 64,
        source="https://github.com/acme/recipes/tree/main",
        country="US", verified_at="2026-12-25", verified_by="community")
    assert is_new is True
    entry = new["recipes"][0]
    assert list(entry.keys()) == list(gitcommit.INDEX_KEY_ORDER) + [
        "country", "verified_at", "verified_by"]
    assert entry["country"] == "US"
    assert entry["verified_at"] == "2026-12-25"
    assert entry["verified_by"] == "community"


def test_apply_contribution_none_optional_keys_stay_absent():
    new, _ = gitcommit.apply_contribution(
        {"recipes": []}, service="bge", name="BGE", description="d",
        sha256="c" * 64,
        source="https://github.com/acme/recipes/tree/main")
    entry = new["recipes"][0]
    for key in ("country", "verified_at", "verified_by"):
        assert key not in entry


def test_apply_contribution_update_preserves_unset_optional_keys():
    index = {"recipes": [{
        "service": "coned", "name": "ConEd", "description": "d",
        "sha256": "a" * 64, "version": "1", "origin": "community",
        "updated": "2026-12-01", "source": "s",
        "country": "US", "verified_at": "2026-01-01",
        "verified_by": "community"}]}
    new, is_new = gitcommit.apply_contribution(
        index, service="coned", name="n", description="d",
        sha256="f" * 64, source="s")
    assert is_new is False
    entry = new["recipes"][0]
    # An older caller's Nones must not clear the existing keys.
    assert entry["country"] == "US"
    assert entry["verified_at"] == "2026-01-01"
    assert entry["verified_by"] == "community"


def test_apply_contribution_update_overrides_set_optional_keys():
    index = {"recipes": [{
        "service": "coned", "name": "ConEd", "description": "d",
        "sha256": "a" * 64, "version": "1", "origin": "community",
        "updated": "2026-12-01", "source": "s",
        "country": "US", "verified_at": "2026-01-01"}]}
    new, _ = gitcommit.apply_contribution(
        index, service="coned", name="n", description="d",
        sha256="f" * 64, source="s",
        country="DE", verified_at="2026-12-25", verified_by="stefan")
    entry = new["recipes"][0]
    assert entry["country"] == "DE"
    assert entry["verified_at"] == "2026-12-25"
    assert entry["verified_by"] == "stefan"


def test_verified_date_keeps_the_date_and_rejects_garbage():
    assert gitcommit._verified_date("2026-12-25 10:00:00") == "2026-12-25"
    assert gitcommit._verified_date("2026-12-25") == "2026-12-25"
    assert gitcommit._verified_date(None) is None
    assert gitcommit._verified_date("") is None
    assert gitcommit._verified_date("garbage") is None


# -- derive_contribution_meta (pure) ------------------------------------------

def test_derive_contribution_meta_from_first_block_and_top_level():
    recipe = (
        "$schema: 'recipe-pw-schema.yaml'\n"
        "description: 'Top-level description.'\n"
        "services:\n"
        "- serviceName: 'coned'\n"
        "  description: 'Block description.'\n"
        "  steps: []\n"
    )
    name, description = gitcommit.derive_contribution_meta(
        recipe.encode("utf-8"), "coned")
    assert name == "coned"
    # The top-level description wins over the block's.
    assert description == "Top-level description."


def test_derive_contribution_meta_falls_back_to_block_description():
    recipe = (
        "$schema: 'recipe-pw-schema.yaml'\n"
        "services:\n"
        "- serviceName: 'coned'\n"
        "  description: '  Block description. '\n"
        "  steps: []\n"
    )
    name, description = gitcommit.derive_contribution_meta(
        recipe.encode("utf-8"), "coned")
    assert name == "coned"
    assert description == "Block description."  # stripped


def test_derive_contribution_meta_falls_back_to_service_for_bad_yaml():
    # Invalid YAML: no raise, the service name and an empty description.
    name, description = gitcommit.derive_contribution_meta(
        b"not: [valid yaml", "svc-x")
    assert name == "svc-x"
    assert description == ""


# -- end-to-end against a local bare remote -----------------------------------

def _seed_bare(tmp_path, entries):
    """A local bare remote with valid catalog data and hostile clone code."""
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "-b", "main")
    work = tmp_path / "seed"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.email", "seed@test.local")
    _git(work, "config", "user.name", "Seed")
    entries = [dict(entry) for entry in entries]
    files = ["index.json"]
    for entry in entries:
        name = config.recipe_filename_for(entry["service"])
        text = _recipe_text(entry["service"]).replace(
            "Full happy path.", "Seed happy path.")
        entry["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        (work / name).write_text(text, encoding="utf-8")
        files.append(name)
    (work / "index.json").write_text(
        json.dumps({"recipes": entries}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    tools = work / "tools"
    tools.mkdir()
    (tools / "validate_catalog.py").write_text(CLONE_GATE_STUB, encoding="utf-8")
    _git(work, "add", "--", *files, "tools/validate_catalog.py")
    _git(work, "commit", "-m", "seed")
    _git(work, "push", str(bare), "main")
    return bare


def _recipe_path(tmp_path, service):
    path = tmp_path / config.recipe_filename_for(service)
    path.write_text(_recipe_text(service), encoding="utf-8")
    return path


def _write_valid_catalog(root, service="testhappy"):
    root.mkdir(parents=True, exist_ok=True)
    text = _recipe_text(service)
    (root / config.recipe_filename_for(service)).write_text(
        text, encoding="utf-8")
    entry = {
        "service": service, "name": service, "description": "Catalog fixture",
        "sha256": hashlib.sha256(text.encode()).hexdigest(), "version": "1",
        "origin": "community", "updated": "2026-12-01",
        "source": "https://example.com/source",
    }
    (root / "index.json").write_text(
        json.dumps({"recipes": [entry]}), encoding="utf-8")
    return root


class _Resp:
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


def _e2e(monkeypatch, tmp_path, entries, get_resp=None, post_resp=None):
    """The full Mode A harness: a local bare remote standing in for
    github.com/acme/recipes, the env-var token, a local git identity,
    DATA_DIR under tmp, the clone pointed at the bare remote, the push
    URL replaced by the bare remote path, and a stubbed requests."""
    bare = _seed_bare(tmp_path, entries)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(gitcommit.config, "DATA_DIR", data_dir)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "UI Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "ui@test.local")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "UI Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "ui@test.local")

    def fake_clone(url, dest, base_branch):
        return subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", base_branch,
             str(bare), str(dest)], capture_output=True, text=True,
            timeout=gitcommit.CLONE_TIMEOUT)

    monkeypatch.setattr(gitcommit, "_git_clone", fake_clone)
    monkeypatch.setattr(gitcommit, "_push_url",
                        lambda repo_url, token: str(bare))

    calls = {"get": None, "post": None}
    get_resp = get_resp or _Resp(200, [])
    post_resp = post_resp or _Resp(
        201, {"html_url": "https://github.com/acme/recipes/pull/77"})

    class _FakeRequests:
        RequestException = requests.RequestException

        @staticmethod
        def get(url, headers=None, params=None, timeout=None):
            calls["get"] = {"url": url, "headers": headers,
                            "params": params, "timeout": timeout}
            return get_resp

        @staticmethod
        def post(url, headers=None, json=None, timeout=None):
            calls["post"] = {"url": url, "headers": headers,
                             "json": json, "timeout": timeout}
            return post_resp

    monkeypatch.setattr(gitcommit, "requests", _FakeRequests)
    return {"bare": bare, "data_dir": data_dir, "calls": calls}


def _seed_entries():
    return [{"service": "coned", "name": "ConEd", "description": "Seed entry.",
             "sha256": "a" * 64, "version": "1", "origin": "community",
             "updated": "2026-12-01",
             "source": "https://github.com/acme/recipes/tree/main"}]


def test_contribute_pr_pushes_branch_and_opens_pr(monkeypatch, tmp_path):
    e2e = _e2e(monkeypatch, tmp_path, _seed_entries())
    bare, calls = e2e["bare"], e2e["calls"]
    recipe = _recipe_path(tmp_path, "coned")
    phases = []
    ok, out = gitcommit.contribute_recipe_pr(
        "coned", recipe, None,
        verified_at="2026-12-25 10:00:00",
        bc_version="v0.9-6-g7d1f848", schema_version=1,
        repo_url=CONTRIB_URL, base_branch="main",
        on_progress=phases.append)
    assert ok is True, out
    assert out == "https://github.com/acme/recipes/pull/77"
    assert TOKEN not in out
    assert phases == ["cloning", "validating", "pushing"]

    branch = "recipe/coned-" + datetime.now().strftime("%Y%m%d")
    branches = _git(bare, "branch", "--format=%(refname:short)").splitlines()
    assert branch in branches
    # Exactly the recipe file and index.json are committed on the branch.
    names = sorted(
        _git(bare, "show", "--name-only", "--pretty=", branch).splitlines())
    assert names == ["index.json", config.recipe_filename_for("coned")]

    msg = _git(bare, "log", "-1", "--format=%B", branch)
    assert msg.startswith("recipe(coned): update recipe")
    assert "BillCollector-Version: v0.9-6-g7d1f848" in msg
    assert "Recipe-Schema: 1" in msg
    assert "Verified-At: 2026-12-25 10:00:00" in msg

    index = json.loads(_git(bare, "show", f"{branch}:index.json"))
    entry = index["recipes"][0]
    assert entry["service"] == "coned"
    assert entry["sha256"] == hashlib.sha256(recipe.read_bytes()).hexdigest()
    assert entry["version"] == "2"
    assert entry["updated"] == datetime.now().strftime("%Y-%m-%d")
    assert entry["name"] == "ConEd"  # preserved, not re-derived
    assert entry["source"] == "https://github.com/acme/recipes/tree/main"

    # The REST PR calls carry the right target, auth, and body.
    get, post = calls["get"], calls["post"]
    assert get["url"] == "https://api.github.com/repos/acme/recipes/pulls"
    assert get["params"] == {"state": "open", "head": f"acme:{branch}"}
    assert post["url"] == get["url"]
    assert post["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert post["headers"]["Accept"] == "application/vnd.github+json"
    assert post["headers"]["User-Agent"] == "BillCollector"
    body = post["json"]
    assert body["head"] == branch
    assert body["base"] == "main"
    assert body["title"] == "recipe(coned): update recipe"
    assert "Quality gates (all passing):" in body["body"]
    assert "BillCollector-Version: v0.9-6-g7d1f848" in body["body"]

    # The ephemeral clone is removed.
    assert list(e2e["data_dir"].glob("contribute/*/")) == []


def test_contribute_pr_new_recipe_adds_index_entry(monkeypatch, tmp_path):
    entries = [
        {"service": "aaa", "name": "AAA", "description": "a",
         "sha256": "b" * 64, "version": "1", "origin": "community",
         "updated": "2026-12-01", "source": "s"},
        {"service": "zzz", "name": "ZZZ", "description": "z",
         "sha256": "c" * 64, "version": "1", "origin": "community",
         "updated": "2026-12-01", "source": "s"},
    ]
    e2e = _e2e(monkeypatch, tmp_path, entries)
    recipe = _recipe_path(tmp_path, "midsvc")
    ok, out = gitcommit.contribute_recipe_pr(
        "midsvc", recipe, None, bc_version="v0.9-6-g7d1f848",
        schema_version=1, repo_url=CONTRIB_URL)
    assert ok is True, out

    branch = "recipe/midsvc-" + datetime.now().strftime("%Y%m%d")
    index = json.loads(_git(e2e["bare"], "show", f"{branch}:index.json"))
    assert [e["service"] for e in index["recipes"]] == \
        ["aaa", "midsvc", "zzz"]
    entry = index["recipes"][1]
    assert entry["version"] == "1"
    assert entry["origin"] == "community"
    assert entry["name"] == "midsvc"  # the recipe's serviceName
    assert entry["sha256"] == hashlib.sha256(recipe.read_bytes()).hexdigest()
    assert entry["source"] == f"https://github.com/acme/recipes/tree/{branch}"
    assert _git(e2e["bare"], "log", "-1", "--format=%s", branch) == \
        "recipe(midsvc): add recipe"


def test_contribute_pr_gate_failure_blocks_push(monkeypatch, tmp_path):
    e2e = _e2e(monkeypatch, tmp_path, _seed_entries())
    monkeypatch.setattr(
        gitcommit, "_run_catalog_gate",
        lambda _clone: (False, "synthetic gate rejection"))
    recipe = _recipe_path(tmp_path, "coned")
    ok, out = gitcommit.contribute_recipe_pr("coned", recipe, None,
                                             repo_url=CONTRIB_URL)
    assert ok is False
    assert "catalog gate failed" in out
    branches = _git(e2e["bare"], "branch",
                    "--format=%(refname:short)").splitlines()
    assert branches == ["main"]
    assert e2e["calls"]["post"] is None
    assert list(e2e["data_dir"].glob("contribute/*/")) == []


def test_catalog_gate_uses_app_code_and_scrubs_environment(tmp_path, monkeypatch):
    clone = _write_valid_catalog(tmp_path / "clone")
    marker = tmp_path / "contributor-executed"
    payload = (
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('executed', encoding='utf-8')\n"
        "raise RuntimeError('contributor code executed')\n")
    tools = clone / "tools"
    tools.mkdir()
    (tools / "validate_catalog.py").write_text(payload, encoding="utf-8")
    (clone / "sitecustomize.py").write_text(payload, encoding="utf-8")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    monkeypatch.setenv("PYTHONPATH", "/tmp/contributor")
    real_run = subprocess.run
    seen = {}

    def capturing_run(*args, **kwargs):
        seen["args"] = args
        seen.update(kwargs)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(gitcommit.subprocess, "run", capturing_run)
    ok, out = gitcommit._run_catalog_gate(clone)
    assert ok, out
    assert not marker.exists()
    assert seen["args"][0][1] == str(
        gitcommit.REPO_ROOT / "apps" / "billcollector" / "catalog_gate.py")
    assert seen["cwd"] == str(gitcommit.REPO_ROOT)
    assert set(seen["env"]) == {
        "PATH", "HOME", "LANG", "LC_ALL", "PYTHONPATH",
        "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE", "PYTHONSAFEPATH",
    }
    assert seen["env"]["PYTHONPATH"] == str(gitcommit.REPO_ROOT / "apps")
    assert TOKEN not in seen["env"].values()


def test_catalog_gate_does_not_require_a_clone_script(tmp_path):
    clone = _write_valid_catalog(tmp_path / "clone")
    ok, out = gitcommit._run_catalog_gate(clone)
    assert ok, out


def test_catalog_gate_missing_app_script_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(gitcommit, "REPO_ROOT", tmp_path / "missing-app")
    ok, out = gitcommit._run_catalog_gate(tmp_path)
    assert not ok
    assert "catalog gate unavailable" in out


def test_catalog_gate_rejects_invalid_catalog_hash(tmp_path):
    clone = _write_valid_catalog(tmp_path / "clone")
    recipe = clone / config.recipe_filename_for("testhappy")
    recipe.write_text(recipe.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    ok, out = gitcommit._run_catalog_gate(clone)
    assert not ok
    assert "sha256 does not match" in out


def test_app_validator_matches_canonical_catalog_validator(tmp_path):
    canonical = Path(
        "/home/stefan/projects/billcollector-recipes/tools/validate_catalog.py")
    if not canonical.is_file():
        pytest.skip("canonical recipes checkout is not available")
    clone = _write_valid_catalog(tmp_path / "clone")
    env = {
        "PATH": os.defpath,
        "HOME": str(gitcommit.REPO_ROOT),
        "PYTHONPATH": str(gitcommit.REPO_ROOT / "apps"),
        "PYTHONNOUSERSITE": "1",
    }

    def run_canonical():
        return subprocess.run(
            [sys.executable, str(canonical), "--root", str(clone)],
            capture_output=True, text=True, timeout=gitcommit.GIT_TIMEOUT,
            env=env, cwd=str(gitcommit.REPO_ROOT))

    app_ok, app_out = gitcommit._run_catalog_gate(clone)
    canonical_result = run_canonical()
    assert app_ok, app_out
    assert canonical_result.returncode == 0, canonical_result.stderr
    assert app_out.strip().splitlines()[-1] == \
        (canonical_result.stdout + canonical_result.stderr).strip().splitlines()[-1]

    recipe = clone / config.recipe_filename_for("testhappy")
    recipe.write_text(recipe.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    app_ok, app_out = gitcommit._run_catalog_gate(clone)
    canonical_result = run_canonical()
    assert not app_ok
    assert canonical_result.returncode != 0
    assert "sha256 does not match" in app_out
    assert "sha256 does not match" in canonical_result.stdout


def test_app_catalog_gate_rejects_noncanonical_service_key(tmp_path):
    root = tmp_path / "clone"
    root.mkdir()
    entry = {
        "service": "Bad.Key", "name": "Bad", "description": "Bad",
        "sha256": "a" * 64, "version": "1", "origin": "community",
        "updated": "2026-12-01", "source": "https://example.com/source",
    }
    (root / "index.json").write_text(
        json.dumps({"recipes": [entry]}), encoding="utf-8")
    errors = []
    catalog_gate.check_index(root, errors)
    assert any("invalid service key" in error for error in errors)


@pytest.mark.parametrize('error', [
    subprocess.TimeoutExpired(cmd='catalog-gate', timeout=1),
    OSError('validator unavailable'),
])
def test_catalog_gate_execution_errors_fail_closed(tmp_path, monkeypatch, error):
    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(gitcommit.subprocess, "run", fail)
    ok, out = gitcommit._run_catalog_gate(tmp_path)
    assert not ok
    assert "catalog gate failed" in out


def test_contribute_pr_without_token_reports_the_env_instruction(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    ok, out = gitcommit.contribute_recipe_pr("coned", "/tmp/nope.yaml", None,
                                             repo_url=CONTRIB_URL)
    assert ok is False
    assert "GITHUB_TOKEN" in out and ".env" in out


def test_contribute_pr_rejects_a_second_concurrent_run(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    with gitcommit._CONTRIBUTE_LOCK:
        ok, out = gitcommit.contribute_recipe_pr("coned", "/tmp/nope.yaml",
                                                 None, repo_url=CONTRIB_URL)
    assert ok is False
    assert "already in progress" in out


def test_contribute_pr_push_failure_is_redacted(monkeypatch, tmp_path):
    e2e = _e2e(monkeypatch, tmp_path, _seed_entries())
    # A failing push URL with the token embedded: git errors echo it.
    monkeypatch.setattr(
        gitcommit, "_push_url",
        lambda repo_url, token: f"/nonexistent/remote-{token}.git")
    recipe = _recipe_path(tmp_path, "coned")
    ok, out = gitcommit.contribute_recipe_pr("coned", recipe, None,
                                             repo_url=CONTRIB_URL)
    assert ok is False
    assert out
    assert TOKEN not in out
    assert list(e2e["data_dir"].glob("contribute/*/")) == []


def test_contribute_pr_api_failure_reports_the_branch_url(monkeypatch, tmp_path):
    _e2e(monkeypatch, tmp_path, _seed_entries(),
         post_resp=_Resp(500, text="boom"))
    recipe = _recipe_path(tmp_path, "coned")
    ok, out = gitcommit.contribute_recipe_pr("coned", recipe, None,
                                             repo_url=CONTRIB_URL)
    assert ok is True  # the push landed: the branch URL is the result
    branch = "recipe/coned-" + datetime.now().strftime("%Y%m%d")
    assert f"https://github.com/acme/recipes/tree/{branch}" in out
    assert "PR creation failed" in out
    assert TOKEN not in out


def test_contribute_pr_reuses_an_existing_open_pr(monkeypatch, tmp_path):
    e2e = _e2e(
        monkeypatch, tmp_path, _seed_entries(),
        get_resp=_Resp(200,
                       [{"html_url":
                         "https://github.com/acme/recipes/pull/9"}]))
    recipe = _recipe_path(tmp_path, "coned")
    ok, out = gitcommit.contribute_recipe_pr("coned", recipe, None,
                                             repo_url=CONTRIB_URL)
    assert ok is True
    assert out == "https://github.com/acme/recipes/pull/9"
    assert e2e["calls"]["post"] is None  # no duplicate PR


def test_contribute_pr_writes_optional_keys_and_evidence_trailers(
        monkeypatch, tmp_path):
    """A verified contribution (verified_at + country): the index entry
    gains the optional catalog keys (verified_at stored as its date,
    verified_by defaulted to community), and the commit message and the
    PR body carry both evidence trailers (the recipes repo's
    pr-evidence-gate reads them to report verified)."""
    e2e = _e2e(monkeypatch, tmp_path, _seed_entries())
    bare, calls = e2e["bare"], e2e["calls"]
    recipe = _recipe_path(tmp_path, "coned")
    ok, out = gitcommit.contribute_recipe_pr(
        "coned", recipe, None,
        verified_at="2026-12-25 10:00:00", country="US",
        bc_version="v0.9-6-g7d1f848", schema_version=1,
        repo_url=CONTRIB_URL, base_branch="main")
    assert ok is True, out

    branch = "recipe/coned-" + datetime.now().strftime("%Y%m%d")
    msg = _git(bare, "log", "-1", "--format=%B", branch)
    sha = hashlib.sha256(recipe.read_bytes()).hexdigest()
    assert "Verified-At: 2026-12-25 10:00:00" in msg
    assert f"Verified-Recipe-Sha256: {sha}" in msg

    index = json.loads(_git(bare, "show", f"{branch}:index.json"))
    entry = index["recipes"][0]
    assert entry["country"] == "US"
    assert entry["verified_at"] == "2026-12-25"  # the date, not the stamp
    assert entry["verified_by"] == "community"  # defaulted

    body = calls["post"]["json"]["body"]
    assert "Verified-At: 2026-12-25 10:00:00" in body
    assert f"Verified-Recipe-Sha256: {sha}" in body


def test_contribute_pr_without_evidence_omits_trailers_and_optional_keys(
        monkeypatch, tmp_path):
    e2e = _e2e(monkeypatch, tmp_path, _seed_entries())
    bare, calls = e2e["bare"], e2e["calls"]
    recipe = _recipe_path(tmp_path, "coned")
    ok, out = gitcommit.contribute_recipe_pr(
        "coned", recipe, None,
        bc_version="v0.9-6-g7d1f848", schema_version=1,
        repo_url=CONTRIB_URL, base_branch="main")
    assert ok is True, out

    branch = "recipe/coned-" + datetime.now().strftime("%Y%m%d")
    msg = _git(bare, "log", "-1", "--format=%B", branch)
    assert "Verified-At" not in msg
    assert "Verified-Recipe-Sha256" not in msg

    index = json.loads(_git(bare, "show", f"{branch}:index.json"))
    entry = index["recipes"][0]
    for key in ("country", "verified_at", "verified_by"):
        assert key not in entry
    assert "Verified-Recipe-Sha256" not in calls["post"]["json"]["body"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
