# -*- coding: utf-8 -*-
"""Tests for the D6 startup auto-seed wiring (Recipe Library W2).

The ``serve`` flow calls ``cli.seed_recipes_from_catalog`` after the
database is available and before the UI is registered: it must forward
the database to ``catalog.seed_missing`` exactly once, and a failure in
the seed must be swallowed (logged, not raised) so startup always
continues (D6). ``seed_missing`` is monkeypatched - the real catalog
fetch/install is not exercised here (covered in ``test_bc_catalog.py``).
"""

import logging
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import catalog, cli  # noqa: E402


def test_seed_helper_forwards_the_database_once():
    """The helper forwards the database to catalog.seed_missing exactly
    once (the D6 auto-seed runs once per serve startup)."""
    calls = []

    def fake_seed_missing(db):
        calls.append(db)
        return 0

    db = mock.Mock(name="database")
    with mock.patch.object(catalog, "seed_missing",
                           side_effect=fake_seed_missing):
        cli.seed_recipes_from_catalog(db)

    assert len(calls) == 1
    assert calls[0] is db


def test_seed_helper_swallows_and_logs_a_failure(caplog):
    """A seed failure is logged (visible in the startup log) and
    swallowed - the helper returns normally so the serve startup
    always continues (D6: never blocks startup)."""
    with mock.patch.object(
            catalog, "seed_missing",
            side_effect=RuntimeError("catalog exploded")):
        with caplog.at_level(logging.WARNING, logger="billcollector.cli"):
            # Must not raise.
            cli.seed_recipes_from_catalog(mock.Mock(name="database"))

    assert "auto-seed" in caplog.text


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
