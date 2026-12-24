# -*- coding: utf-8 -*-
"""UI tests for the ``/tasks`` -> ``/`` redirect."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector.db import Database  # noqa: E402
from billcollector.ui import auth  # noqa: E402

GOOD_PASSWORD = "ui-test-pass-1"


@pytest.fixture
def testdb():
    db = Database(path=os.environ["BC_UI_TEST_DB"])
    yield db
    db.close()


async def _login(user, testdb) -> None:
    auth.set_password_hash(testdb, auth.hash_password(GOOD_PASSWORD))
    response = await user.http_client.post(
        "/login", data={"password": GOOD_PASSWORD}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


async def test_unauthenticated_request_redirects_to_login(user):
    response = await user.http_client.get("/tasks", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/login"


async def test_authenticated_tasks_redirects_to_dashboard(user, testdb):
    await _login(user, testdb)
    await user.open("/tasks")
    await user.should_see("Dashboard", retries=10)
    await user.should_not_see(marker="menu-tasks")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
