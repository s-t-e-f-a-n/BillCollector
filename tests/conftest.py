# -*- coding: utf-8 -*-
"""Shared pytest configuration for the BillCollector test suite (M2 D1).

The runtime package lives in ``apps/``; make it importable for every test
module. Screen tests (``nicegui.testing.Screen``) drive a real Chromium via
the repo-local browser build, so point Playwright at it before playwright
is imported anywhere.

The ``BC_*`` env redirects send the daemon's runtime paths (data, db, logs,
downloads) into a per-session temp dir so the committed suite never touches
the repo's ``apps/data``, ``apps/db``, etc. Existing tests that pass explicit
paths or patch ``config`` attributes keep their own fixtures and are
unaffected. ``BC_BROWSER_DIR`` is deliberately NOT redirected: the repo
browser build must stay where Playwright expects it.
``NICEGUI_STORAGE_PATH`` likewise points NiceGUI's persistent user
storage (the collapsible-sidebar state, round 2 D6) into the same temp
root; ``Storage.path`` is read when ``nicegui.storage`` is imported, so
the redirect must land before any test module imports nicegui.
"""

import atexit
import ipaddress
import os
import shutil
import signal
import socket
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APPS_DIR = REPO_ROOT / "apps"

if str(APPS_DIR) not in sys.path:
    sys.path.insert(0, str(APPS_DIR))

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(APPS_DIR / "browser"))

_TEST_ROOT = Path(tempfile.mkdtemp(prefix="bc-tests-"))
os.environ["BC_DATA_DIR"] = str(_TEST_ROOT / "data")
os.environ["BC_DB_DIR"] = str(_TEST_ROOT / "db")
os.environ["BC_DB_FILE"] = str(_TEST_ROOT / "db" / "bc.db")
os.environ["BC_PROFILE_ROOT"] = str(_TEST_ROOT / "profiles")
os.environ["BC_LOG_DIR"] = str(_TEST_ROOT / "logs")
os.environ["BC_DOWNLOAD_DIR"] = str(_TEST_ROOT / "downloads")
os.environ["BC_UI_ALLOWED_HOSTS"] = "test,testserver"
# The collapsible-sidebar state (round 2 D6) persists in NiceGUI's
# user storage. Storage.path is a class attribute read when
# nicegui.storage is imported, so the path must be set here, before
# any test module imports nicegui.
os.environ["NICEGUI_STORAGE_PATH"] = str(_TEST_ROOT / ".nicegui")
atexit.register(shutil.rmtree, _TEST_ROOT, ignore_errors=True)


def _apply_local_portal_policy(monkeypatch):
    from billcollector import egress, recipe_safety

    monkeypatch.setenv(recipe_safety.ALLOW_INSECURE_HTTP_ENV, "1")
    monkeypatch.setattr(egress, "ALLOW_PRIVATE_EGRESS", True)
    monkeypatch.setattr(recipe_safety, "_LOCAL_HOSTNAMES", frozenset())
    monkeypatch.setattr(
        recipe_safety, "_forbidden_ip",
        lambda address: (address.is_unspecified or address.is_multicast
                         or address.is_reserved))


@pytest.fixture
def local_portal_policy(monkeypatch):
    """Test-scoped loopback policy; production has no private-network opt-in."""
    _apply_local_portal_policy(monkeypatch)


@pytest.fixture(autouse=True)
def portal_policy_by_default(request, monkeypatch):
    """Apply the legacy loopback fixture unless a test opts into defaults."""
    if request.node.get_closest_marker("default_portal_policy") is None:
        _apply_local_portal_policy(monkeypatch)
    yield
    from billcollector import egress
    egress.close_all_proxies()


@pytest.fixture(autouse=True)
def isolate_test_transports_and_signals(monkeypatch):
    """Permit local fixtures only; keep runner signal handlers inside one test.

    Mocked HTTP clients do not reach a socket. A forgotten notification mock
    must fail before a packet reaches any external/shared service.
    """
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            try:
                local = ipaddress.ip_address(host).is_loopback
            except ValueError:
                local = host == "localhost"
            if not local:
                raise AssertionError("Tests may connect only to loopback fixtures")

    def connect(sock, address):
        check(sock, address)
        return original_connect(sock, address)

    def connect_ex(sock, address):
        check(sock, address)
        return original_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    yield
    for sig, handler in handlers.items():
        signal.signal(sig, handler)


@pytest.fixture(autouse=True)
def reset_setup_check_state():
    """Per-test reset of the setup-check hybrid-model cache (round 2
    D2b). The module state in ``billcollector.ui.setup_check`` is
    process-wide and the User simulation runs in the pytest process,
    so a cached check result must not leak between tests."""
    from billcollector.ui import setup_check
    setup_check.reset_state()


@pytest.fixture(autouse=True)
def clean_vault_env(monkeypatch):
    """Per-test clean vault env (round 2, D2b). A ``BW_API_URL`` /
    ``BW_API_HOST`` inherited from the runner's shell would point the
    setup check's worker thread at a real vault and trip the socket
    guard, so both are deleted for every test; tests that need them
    set them explicitly."""
    monkeypatch.delenv("BW_API_URL", raising=False)
    monkeypatch.delenv("BW_API_HOST", raising=False)
