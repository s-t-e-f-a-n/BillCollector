# -*- coding: utf-8 -*-
"""Build version resolution for the UI version chip (v0.7 cycle).

The chip must show the git state the running code was built from, never a
hand-maintained constant. Resolution is fixed at process start (no runtime
drift) and never queries a remote:

1. ``BILLCOLLECTOR_VERSION`` env var - set in the image at build time
   (``Dockerfile`` ``ENV``, fed by ``install_docker-image.sh`` / the GHCR
   publish workflow's ``VERSION`` build arg),
2. best-effort ``git describe --tags --abbrev=7 --always`` of the working
   tree (bare development run),
3. ``"dev"`` - no git info at all.

Stdlib only, no package-internal imports: ``billcollector/__init__.py``
imports this module at package import, and the runner subprocess must stay
lightweight.

Display rules (locked with the user, see
``.kilo/plans/completed/1796416554661-version-chip-git-tag.md``):

- exact release tag ``vX.Y`` or ``vX.Y.Z``
                              -> neutral, "Release vX.Y[.Z]"
- ``<tag>-<N>-g<hash>``       -> amber, "N commits ahead of <tag>"
- bare ``g<hash>`` / hash     -> amber, no release tag in history
- ``dev``                     -> amber, no git version info
- anything else (e.g. a branch name from a ``workflow_dispatch`` build)
                              -> amber, "Not a release build"
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

#: Exact release tag shape (R1). Anything else is a non-release build.
RELEASE_RE = re.compile(r"^v\d+\.\d+(\.\d+)?$")

#: ``git describe`` output between tags: <tag>-<N>-g<hash>.
_DESCRIPTIVE_RE = re.compile(r"^(.+)-(\d+)-g([0-9a-f]{1,40})$")

#: ``git describe --always`` without a reachable tag: g<hash> (or the raw
#: hash, e.g. a hand-set env var).
_HASH_RE = re.compile(r"^g?([0-9a-f]{7,40})$")

#: Semver prefix for release tags (``v0.9``, ``0.9.1``) and git-describe
#: strings (``v0.9-6-g7d1f848``).
_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)(?:\.(\d+))?(?:[-+].*)?$")

ENV_VAR = "BILLCOLLECTOR_VERSION"
FALLBACK = "dev"


def resolve_version(
    environ: Mapping[str, str] | None = None,
    repo: Path | None = None,
) -> str:
    """Resolve the version string the chip displays.

    ``environ`` defaults to ``os.environ``; ``repo`` defaults to this
    package's directory (git walks up to the repository root). Any failure
    of the git step - missing binary, non-repo directory, timeout, non-zero
    exit, empty output - degrades to ``"dev"`` (R4) instead of raising.
    """
    source = os.environ if environ is None else environ
    env_value = (source.get(ENV_VAR) or "").strip()
    if env_value:
        return env_value

    repo_path = Path(repo) if repo is not None else Path(__file__).resolve().parent
    try:
        result = subprocess.run(
            ["git", "describe", "--tags", "--abbrev=7", "--always"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return FALLBACK

    value = result.stdout.strip()
    return value if value else FALLBACK


def version_note(version: str) -> str:
    """Tooltip text for a resolved version string (the R1-R4 + fallback
    notes, see the module docstring)."""
    version = version.strip()
    if RELEASE_RE.match(version):
        return f"Release {version}"
    match = _DESCRIPTIVE_RE.match(version)
    if match:
        base, ahead = match.group(1), match.group(2)
        return f"{ahead} commits ahead of {base}"
    match = _HASH_RE.match(version)
    if match:
        return f"Commit {match.group(1)} - no release tag in history"
    if version == FALLBACK:
        return "Development build without git version info"
    return "Not a release build"


def parse_semver(version: str) -> tuple[int, int, int] | None:
    """Parse a release tag or git-describe string into ``(major, minor, patch)``.

    Strips a leading ``v``/``V`` and ignores git-describe / pre-release /
    build suffixes (e.g. ``v0.9-6-g7d1f848`` -> ``(0, 9, 0)``). Returns
    ``None`` for unparseable strings such as ``"dev"`` or bare commit hashes.
    """
    text = (version or "").strip()
    match = _SEMVER_RE.match(text)
    if not match:
        return None
    major, minor, patch = match.group(1), match.group(2), match.group(3)
    return (int(major), int(minor), int(patch) if patch is not None else 0)


def version_satisfies(current: str, minimum: str) -> bool:
    """Return ``True`` when ``current`` is at least ``minimum``.

    Fails open to ``True`` only when ``minimum`` is empty; fails closed to
    ``False`` when ``minimum`` is set and either version string cannot be
    parsed.
    """
    if not (minimum or "").strip():
        return True
    cur = parse_semver(current)
    req = parse_semver(minimum)
    if cur is None or req is None:
        return False
    return cur >= req
