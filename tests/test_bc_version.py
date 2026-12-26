# -*- coding: utf-8 -*-
"""Version chip resolution and note rendering (v0.7 cycle).

The chip must reflect the git state the build was made from (locked rules
R1-R8 in
``.kilo/plans/completed/1796416554661-version-chip-git-tag.md``): the
``BILLCOLLECTOR_VERSION`` env var wins, then a best-effort ``git describe``
of the working tree, then ``dev`` - and the note renders exactly one of the
five locked tooltip shapes.
"""

import re
from pathlib import Path

import pytest

from billcollector.version import (
    ENV_VAR,
    RELEASE_RE,
    resolve_version,
    version_note,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

# The shapes `git describe --tags --abbrev=7 --always` can produce in this
# repository (exact tag, tag+N commits, bare hash).
DESCRIBE_RE = re.compile(r"^(v[\w.-]+(-\d+-g[0-9a-f]+)?|g[0-9a-f]{7,40})$")


class TestResolveVersion:
    def test_env_var_wins_over_git(self, tmp_path):
        assert resolve_version({ENV_VAR: "v0.7"}, repo=tmp_path) == "v0.7"

    def test_env_var_accepts_any_value(self, tmp_path):
        # A branch name (workflow_dispatch build) passes through verbatim.
        assert resolve_version({ENV_VAR: "main"}, repo=tmp_path) == "main"

    def test_env_var_stripped(self, tmp_path):
        assert resolve_version({ENV_VAR: "  v0.7  "}, repo=tmp_path) == "v0.7"

    def test_env_var_empty_falls_back_to_git(self, tmp_path):
        # Empty / whitespace-only must not shadow the git resolution.
        assert resolve_version({ENV_VAR: "   "}, repo=tmp_path) == "dev"

    def test_missing_git_repo_degrades_to_dev(self, tmp_path):
        assert resolve_version({}, repo=tmp_path) == "dev"

    def test_repo_root_resolves_describe(self):
        # The suite always runs inside the repository checkout.
        result = resolve_version({}, repo=REPO_ROOT)
        assert DESCRIBE_RE.match(result)


class TestVersionNote:
    @pytest.mark.parametrize(
        ("version", "note"),
        [
            ("v0.7", "Release v0.7"),
            ("v1.2.3", "Release v1.2.3"),
            ("v0.7-13-g3bed43b", "13 commits ahead of v0.7"),
            ("g3bed43b", "Commit 3bed43b - no release tag in history"),
            ("3bed43b", "Commit 3bed43b - no release tag in history"),
            ("dev", "Development build without git version info"),
            ("main", "Not a release build"),
            ("feature/login-flow", "Not a release build"),
        ],
    )
    def test_notes(self, version, note):
        assert version_note(version) == note


class TestReleaseShape:
    @pytest.mark.parametrize(
        "version", ["v0.7", "v1.2", "v10.20", "v1.2.3", "v10.20.30"]
    )
    def test_release(self, version):
        assert RELEASE_RE.match(version)

    @pytest.mark.parametrize(
        "version",
        [
            "v1.2.3.4",
            "v1.2.3-rc1",
            "v0.7-13-g3bed43b",
            "g3bed43b",
            "3bed43b",
            "dev",
            "main",
            "0.1.0",
        ],
    )
    def test_not_release(self, version):
        assert not RELEASE_RE.match(version)


class TestSemverComparison:
    def test_parse_semver(self):
        from billcollector.version import parse_semver

        assert parse_semver("v0.9") == (0, 9, 0)
        assert parse_semver("v0.9.1") == (0, 9, 1)
        assert parse_semver("0.10.2") == (0, 10, 2)
        assert parse_semver("v0.9-6-g7d1f848") == (0, 9, 0)
        assert parse_semver("dev") is None
        assert parse_semver("g7d1f848") is None
        assert parse_semver("") is None

    def test_version_satisfies(self):
        from billcollector.version import version_satisfies

        assert version_satisfies("v0.9", "0.9.0") is True
        assert version_satisfies("v0.9-6-g7d1f848", "0.9.0") is True
        assert version_satisfies("v0.10", "0.9.1") is True
        assert version_satisfies("v0.8", "0.9.0") is False
        assert version_satisfies("dev", "0.9.0") is False
        assert version_satisfies("dev", "") is True
        assert version_satisfies("v0.8", "") is True
