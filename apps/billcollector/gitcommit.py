# -*- coding: utf-8 -*-
"""Git auto-commit for UI recipe edits (M2 chunk D5.2).

Locked decision 13: a recipe edit saved in the UI commits exactly the
recipe file (never ``git add -A`` - the repo is a bind mount on the
NAS, single operator, and unrelated dirty files must never be swept
into the commit), with the message ``recipe(<service>): <summary>``.
A no-op save (nothing staged changed) is a success, not an error:
``git commit`` with nothing staged reports "nothing to commit".
"""

import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from . import config
from .recipes import RECIPE_SCHEMA_VERSION
from .version import resolve_version

# The repo root: the repository containing apps/ (config.APP_DIR).
REPO_ROOT = config.APP_DIR.parent

# How much of a git failure to surface in the UI (the output tail).
TAIL_CHARS = 2000

# The git commands are fast on a local checkout; the timeout bounds a
# wedged NAS mount from freezing the page handler.
GIT_TIMEOUT = 60


def _tail(text: str, width: int = TAIL_CHARS) -> str:
    text = (text or "").strip()
    return text if len(text) <= width else "…" + text[-width:]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=GIT_TIMEOUT)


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


def can_push_pr(repo=None, remote: str = "origin") -> bool:
    """Whether Mode A (git branch push + gh PR) is available locally."""
    if not shutil.which("gh"):
        return False
    repo = Path(repo) if repo is not None else REPO_ROOT
    try:
        res = _git(repo, "remote", "get-url", remote)
        return res.returncode == 0 and bool((res.stdout or "").strip())
    except (OSError, subprocess.SubprocessError):
        return False


def contribute_recipe_pr(
    service: str,
    path,
    run_id: int | None,
    *,
    verified_at: str | None = None,
    bc_version: str | None = None,
    schema_version: int | None = None,
    remote: str = "origin",
    repo=None,
) -> tuple[bool, str]:
    """Create a branch ``recipe/<service>-<YYYYMMDD>``, commit ``path`` with
    structured version trailers, push to ``remote``, and open a PR via ``gh``."""
    repo = Path(repo) if repo is not None else REPO_ROOT
    stamp = datetime.now().strftime("%Y%m%d")
    branch = f"recipe/{service}-{stamp}"
    resolved_bc = bc_version or resolve_version()
    resolved_schema = schema_version if schema_version is not None else RECIPE_SCHEMA_VERSION
    trailers = [
        f"BillCollector-Version: {resolved_bc}",
        f"Recipe-Schema: {resolved_schema}",
    ]
    if verified_at:
        trailers.append(f"Verified-At: {verified_at}")
    trailer_block = "\n".join(trailers)
    subject = f"recipe({service}): update locators"
    commit_msg = f"{subject}\n\n{trailer_block}"
    pr_body = (
        f"Automated recipe contribution for `{service}`.\n\n"
        f"{trailer_block}"
    )
    try:
        co = _git(repo, "checkout", "-B", branch)
        if co.returncode != 0:
            return False, _tail(co.stderr or co.stdout)
        ok, out = git_commit([str(path)], commit_msg, repo=repo)
        if not ok:
            return False, out
        pushed = _git(repo, "push", "-u", remote, branch)
        if pushed.returncode != 0:
            return False, _tail(pushed.stderr or pushed.stdout)
        if shutil.which("gh"):
            pr = subprocess.run(
                ["gh", "pr", "create", "--title", subject, "--body", pr_body],
                cwd=str(repo), capture_output=True, text=True,
                timeout=GIT_TIMEOUT,
            )
            if pr.returncode == 0:
                return True, _tail(pr.stdout or "")
            return False, _tail(pr.stderr or pr.stdout)
        return True, f"Pushed branch {branch} to {remote}"
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"contribute failed: {e}"
