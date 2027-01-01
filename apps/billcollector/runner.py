# -*- coding: utf-8 -*-
"""Task runner: executes one task run as a sync Playwright step loop.

M1 item 3a: the standalone task executor. ``run_task(task_id, debug)`` loads
a Task from the DB, preflights the vault with the same semantics as the
production batch entry point (``BillCollector.py``: pinned local API URL,
status must be ``unlocked``), fetches the task's portal credentials, runs the
task's recipe with a persistent per-task browser profile, and records the
Run, PageStatus and Download rows.

Stuck runs pause instead of aborting (M1 chunk C5): a non-graceful step
that still fails after ``MAX_STEP_ATTEMPTS`` attempts (or a failed download)
pauses the run via :mod:`billcollector.pause` (machine-readable context,
versioned control socket, ntfy); a resume re-executes the step after
re-reading the recipe file, so a repair saved while paused is picked up,
a cancel ends the run with result=cancelled, a deadline timeout with
result=needs_attention. Graceful steps are single-attempt and never pause.
A ``wait_user`` step (C5.5, decision 19) pauses before execution
(reason=wait_user) and completes on resume - it is consumed, not
re-executed; an optional ``until`` locator must be visible before the step
completes, bounded by the pause deadline (a missed deadline re-pauses with
the same prompt).

The per-run display lifecycle is runner-owned (C6): the run allocates a
display from the configured range (lockfile registry), starts the
Xvfb/x11vnc/websockify child stack, points DISPLAY at that display for the
headful browser launch, records ``Run.display`` / ``Run.novnc_port``, and
reaps the stack + releases the claim in the run teardown.

A shutdown signal (SIGTERM from the daemon, Ctrl+C on the standalone
runner; C7.5) interrupts the run gracefully: the handler raises
RunInterrupted, the teardown reaps the display stack and releases the
claim, and the run ends ``result=interrupted``.

A manual pause request (the UI Pause button; the orchestrator's
``pause_run``) arrives as SIGUSR1 to this process only: the handler
just sets the module flag, and the step loop in :func:`_run_recipe`
consumes it at the next step boundary (a ``manual``-reason
pause_loop). A resume continues at that step; a cancel or a deadline
timeout aborts the run with their terminal outcome. Edge semantics:
a flag set after the last step is dropped (the run completes
normally), and a flag set while a portal pause is active takes effect
at the next boundary after the resume.
"""

import copy
import fcntl
import inspect
import json
import logging
import os
import select
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from helpers import ServiceObj, VARIABLE_MAP
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright
from websockets.exceptions import ConnectionClosed as WsConnectionClosed
from websockets.sync.client import connect as ws_connect

from . import baseline, collection, config, display, downloads, egress, notify, recipe_safety
from . import pacing
from .capture import _CAPTURE_CONSOLE_PREFIX, _CAPTURE_INSTALLER_JS
from .db import Database, now
from .interrupt import RunInterrupted
from .login import is_login, login_options, settle_attempt, validate_login_recipe
from .locators import _GET_BY_TYPES, probe
from .methods import locator_arguments
from .pagestate import PageState
from .pause import (make_capture_action_handlers, pause_loop,
                    scan_elements)
from .redaction import (failure_category, failure_record,
                        launch_failure_record, sanitize_capture_url,
                        sanitize_url)
from . import secrets as secret_store
from .secrets import CredentialProviderError, Credentials
from .recipes import _locator_prefix_len, load_recipe, recipe_file_sha256
from .trainer import train_recipe, train_recipe_candidates
from .variables import (
    DateContext,
    expand_argument,
    validate_credential_arguments,
    validate_variable_recipe,
)
from . import vault as _vault
from .vault import VaultAPIError, get_json_property_value, get_totp
import vault_transport as _vault_transport
from vault_transport import VaultTransportError

bitwarden_api_check_status = _vault.bitwarden_api_check_status
fetch_credentials = _vault.fetch_credentials
pinned_api_url = _vault_transport.pinned_api_url
VAULT_MAX_ATTEMPTS = _vault.VAULT_MAX_ATTEMPTS
VAULT_RETRY_BACKOFF = _vault.VAULT_RETRY_BACKOFF

logger = logging.getLogger("billcollector.runner")

# Attempt budget of one non-graceful step: the full method chain re-executes
# up to this many times before the run aborts (result=failure). Graceful
# steps are single-attempt (retry non-graceful steps only).
MAX_STEP_ATTEMPTS = 3

# Collection actions have bounded side effects. They execute once per recipe
# step instead of inheriting the generic three-attempt replay loop. An
# operator-driven resume starts a new invocation after inspection, except for
# dialog invoice collection, which requires a separate run.
_COLLECTION_METHODS = frozenset({
    "click_until_absent", "download_all", "replacement_calendar", "bourse_direct",
    "bind_invoice_keys", "download_filtered_rows", "download_dialog_rows",
    "download_documents",
})

# Manual pause request (UI Pause button): the SIGUSR1 handler sets this
# flag; the step loop of _run_recipe consumes it at the next step
# boundary (pause with reason=manual). Reset at the start of each run
# (_run_task), so a signal that lands between runs never carries over.
MANUAL_PAUSE_REQUESTED = False


def _collection_methods_in(step):
    return {
        entry.get("method") for entry in step.get("methods", [])
        if isinstance(entry, dict)
        and entry.get("method") in _COLLECTION_METHODS
    }


class StepAbortError(Exception):
    """A non-graceful step (or download) failed: abort the remaining steps of
    the run. Carries the PageState of the failing step so it can still be
    recorded in the DB."""

    def __init__(self, message, page_state=None):
        super().__init__(message)
        self.page_state = page_state


class _FatalCollectionAbort(StepAbortError):
    pass


class PauseOutcomeAbort(Exception):
    """A paused run was terminated by its outcome (cancel or timeout).

    Carries the terminal outcome that maps to the Run.result value
    (``cancelled`` / ``needs_attention``); the browser is closed by the
    normal run teardown."""

    def __init__(self, outcome):
        super().__init__(f"pause outcome: {outcome}")
        self.outcome = outcome


def _install_signal_handlers() -> None:
    """Turn SIGTERM/SIGINT into a graceful run interruption (C7.5) and
    SIGUSR1 into a manual-pause request.

    The daemon's shutdown (and a Ctrl+C on the standalone runner) must
    take the run's whole teardown with it - display stack reap, claim
    release, Run finalization - so the handler raises RunInterrupted in
    the main thread instead of letting the OS kill the process in place.
    A signal arriving inside a blocking Playwright call is handled as
    soon as that call returns; a daemon shutdown that outlasts the
    runner's grace period force-kills the runner's whole process group
    instead (orchestrator.shutdown, C7.5).

    SIGUSR1 is the manual-pause request (the UI Pause button): its
    handler only sets the flag - the pause happens at the next step
    boundary, where the browser state is stable (a mid-step pause would
    leave the page half-acted-on)."""

    def _handler(signum, frame):
        raise RunInterrupted(f"received signal {signum}")

    def _manual_pause(signum, frame):
        global MANUAL_PAUSE_REQUESTED
        MANUAL_PAUSE_REQUESTED = True

    signal.signal(signal.SIGTERM, _handler)
    signal.signal(signal.SIGINT, _handler)
    signal.signal(signal.SIGUSR1, _manual_pause)


def step_attempts(graceful: bool) -> int:
    """Attempt budget of one step: graceful steps are single-attempt,
    non-graceful steps re-execute the full method chain up to 3 times."""
    return 1 if graceful else MAX_STEP_ATTEMPTS


HEALTHY_OUTCOMES = ("new_documents", "duplicates_only", "proved_empty")


def derive_outcome(completed: bool, rows: list, empty_proven: bool,
                   *, all_items_known: bool = False) -> str:
    """What this run's collection proved for its window (C4, issue #24).

    Derived at finalization from the run's own committed data (rows are
    the run's Download rows; a new document is a row without a
    duplicate_of_id): an incomplete run is partial when it committed
    rows, failed otherwise; a completed run is new_documents on any new
    row, duplicates_only when every row duplicates an existing identity,
    proved_empty when the collection proved its window empty under
    allow_empty, and failed when neither rows nor an empty proof exist.
    A completed run with no rows and no empty proof is duplicates_only
    when the incremental collection verified every item known (#50, per
    the C4 contract on issue #24), failed otherwise."""
    if not completed:
        return "partial" if rows else "failed"
    if any(row["duplicate_of_id"] is None for row in rows):
        return "new_documents"
    if rows:
        return "duplicates_only"
    if empty_proven:
        return "proved_empty"
    if all_items_known:
        return "duplicates_only"
    return "failed"


def _task_field(task, name):
    if hasattr(task, "get"):
        return task.get(name)
    try:
        return task[name]
    except (KeyError, IndexError, TypeError):
        return None


def _date_order_reference(task):
    if task is None:
        return False, None
    raw = _task_field(task, "date_order_pattern_json")
    if raw is None:
        return True, None
    if isinstance(raw, dict):
        return True, raw
    if not isinstance(raw, str):
        return False, None
    try:
        pattern = json.loads(raw)
    except (TypeError, ValueError):
        return False, None
    if not isinstance(pattern, dict):
        return False, None
    return True, pattern


def _split_date_order_evidence(entries):
    snapshots = []
    observations = []
    present = False
    for entry in entries:
        if not isinstance(entry, dict) or "date_order" not in entry:
            snapshots.append(entry)
            continue
        present = True
        observations.append(entry["date_order"])
        snapshot = {key: value for key, value in entry.items() if key != "date_order"}
        if snapshot:
            snapshots.append(snapshot)
    observation = observations[0] if len(observations) == 1 else None
    if not isinstance(observation, dict):
        observation = None
    return snapshots, present, observation


def _baseline_finalization(db, task_id, ctx, outcome, ended_at):
    entries = getattr(ctx, "collection_evidence", []) or []
    snapshots, date_order_present, observation = _split_date_order_evidence(entries)
    document = baseline.evidence_document(snapshots)
    if date_order_present:
        document["date_order"] = observation
    warnings = []
    task = None
    if outcome == "duplicates_only" and document["evaluated"]:
        task = db.get_task(task_id)
        warnings = baseline.evaluate_baseline(
            task, document["snapshots"][0], datetime.now())
    advanced_pattern = None
    if date_order_present:
        if task is None:
            task = db.get_task(task_id)
        valid_reference, stored_pattern = _date_order_reference(task)
        if valid_reference:
            order_warnings, advanced_pattern = baseline.evaluate_date_order(
                stored_pattern, observation, outcome)
            for warning in order_warnings:
                if warning not in warnings:
                    warnings.append(warning)
    snapshot = document["snapshots"][0] if document["evaluated"] else None
    task_fields = baseline.advancement(outcome, snapshot, warnings, ended_at)
    if "date_order_warning" in warnings:
        task_fields = {}
    elif advanced_pattern is not None and not warnings:
        task_fields["date_order_pattern_json"] = json.dumps(
            advanced_pattern, ensure_ascii=False, separators=(",", ":"))
    return document, warnings, task_fields


def run_result(completed: bool, rows: list, empty_proven: bool,
               pause_outcome=None, *, all_items_known: bool = False) -> str:
    """Terminal Run.result of a finished run (C4, issue #24).

    A pause outcome is terminal in itself: cancel -> ``cancelled``,
    timeout -> ``needs_attention`` (decision: the operator can retry a
    timed-out run manually later). Otherwise the result follows the
    collection outcome: the healthy outcomes (new_documents,
    duplicates_only, proved_empty) map to ``success``, partial and
    failed to ``failure``. The exit code stays 0 for success only.
    all_items_known marks a verified incremental all-known no-op (issue
    #50), logged explicitly by the collection adapter."""
    if pause_outcome == "cancel":
        return "cancelled"
    if pause_outcome == "timeout":
        return "needs_attention"
    # A manual session that ends because the user closed the browser window
    # without a tracked download is an ambiguous end (a closed window is not
    # a confirmed empty portal): needs attention, not a proved-empty
    # success. The same end with downloads is a normal completion.
    if pause_outcome == "browser_closed" and not rows:
        return "needs_attention"
    outcome = derive_outcome(completed, rows, empty_proven,
                             all_items_known=all_items_known)
    return "success" if outcome in HEALTHY_OUTCOMES else "failure"


def _coerce_credentials(credentials) -> Credentials:
    if isinstance(credentials, Credentials):
        return credentials
    if not isinstance(credentials, dict):
        return Credentials(None, None)
    first = credentials.get("uri") or credentials.get("url")
    uris = None
    if "uris" in credentials or "urls" in credentials:
        raw_uris = (credentials.get("uris") if "uris" in credentials
                    else credentials.get("urls"))
        if raw_uris is None:
            uris = ()
        elif isinstance(raw_uris, (list, tuple)):
            uris = tuple(raw_uris)
        else:
            raise CredentialProviderError("invalid credential URI metadata")
        if any(not isinstance(uri, str) or not uri.strip() for uri in uris):
            raise CredentialProviderError("invalid credential URI metadata")
    elif first is not None:
        if not isinstance(first, str) or not first.strip():
            raise CredentialProviderError("invalid credential URI metadata")
        uris = (first,)
    if first is not None and uris is not None and (not uris or uris[0] != first):
        raise CredentialProviderError("inconsistent credential URI metadata")
    return Credentials(
        username=credentials.get("username", credentials.get("user")),
        password=credentials.get("password"),
        uri=first or (uris[0] if uris else None),
        uris=uris,
        totp=credentials.get("totp", credentials.get("otp")),
        provider_context=credentials.get("provider_context",
                                         credentials.get("item_id")))


def _fresh_otp(bcs):
    """{{OTP}} resolution: re-fetch the item's current TOTP from the vault.

    TOTP codes are only accepted for the current +/-1 time window; a code
    fetched at run start can go stale before the recipe submits it (a
    graceful step failing up front burns its 30 s actionability timeout and
    pushes the OTP submission past the code's validity). The placeholder
    therefore resolves a fresh code at substitution time. Falls back to the
    run-start credential when the item has no TOTP or the fetch fails.
    """
    provider = getattr(bcs, "credential_provider", None)
    if provider is not None and not getattr(bcs, "legacy_credentials", False):
        try:
            value = provider.fresh_totp(
                getattr(bcs, "task_service", ""),
                getattr(bcs, "task_user", ""), bcs.credentials)
        except CredentialProviderError as e:
            logger.warning("OTP re-fetch failed (%s); using run-start credential",
                           failure_record("get_totp", e))
            return bcs.otp_fallback
        return value if value is not None else bcs.otp_fallback
    try:
        item = getattr(bcs, "vault_item_id", None) or bcs.vault_item_name
        totp_item = get_totp(f"{bcs.api_url}/object/totp/{item}")
    except (VaultAPIError, VaultTransportError) as e:
        logger.warning("OTP re-fetch failed (%s); using run-start credential",
                       failure_record("get_totp", e))
        return bcs.otp_fallback
    if totp_item is None:
        return bcs.otp_fallback
    value = get_json_property_value(totp_item, "data_data")
    return value if value is not None else bcs.otp_fallback


# The runner's variable map: like helpers.VARIABLE_MAP, but {{OTP}} resolves
# a fresh TOTP at substitution time (see _fresh_otp).
VARIABLE_MAP = {**VARIABLE_MAP, "{{OTP}}": _fresh_otp}


class _RunContext:
    """Mutable state shared by the step loop of one run."""

    def __init__(self, task, run_id, db, debug, credentials, api_url):
        self.task = task
        self.run_id = run_id
        self.db = db
        self.debug = debug
        self.eof_noticed = False
        self.files_downloaded = []
        self.collection_filenames = set()
        self.collection_completed_keys = {}
        self.collection_actions_ran = 0
        self.collection_actions_proven = 0
        self.collection_evidence = []
        self.all_items_known = False
        self.context = None
        self.page = None
        # Manual sessions may hold without vault credentials (the preflight
        # is optional there): the credential fields stay None, the rest of
        # the context (pause state, db, run identity) works unchanged.
        legacy_credentials = not isinstance(credentials, Credentials)
        creds = _coerce_credentials(credentials)
        self.bcs = ServiceObj(
            service=task["service"],
            usr=creds.username,
            pwd=creds.password,
            otp=creds.totp,
            dbg=debug,
            dld=str(downloads.download_dir(db)),
        )
        # Extra attributes used by _fresh_otp at substitution time.
        self.bcs.api_url = api_url or ""
        self.bcs.vault_item_name = f"{task['service']} {task['user']}".strip()
        self.bcs.credentials = creds
        self.bcs.credential_provider = (secret_store.provider(db)
                                        if db is not None else None)
        self.bcs.task_service = task["service"]
        self.bcs.task_user = task["user"]
        self.bcs.legacy_credentials = legacy_credentials
        self.bcs.vault_item_id = creds.provider_context
        self.bcs.otp_fallback = creds.totp
        if creds.uris is not None:
            self.bcs.credential_uris = creds.uris
        elif isinstance(credentials, Credentials) or creds.provider_context is not None:
            self.bcs.credential_uris = ()
        # Pause state (C5): the pause loop and the Copilot context handler
        # read these off the context.
        self.pause_count = 0
        self.last_pause_context = None
        self.last_pause_deadline = None
        self._login_retry_used = False


def _ensure_logging():
    """Emit logs on plain stdout unless the caller already configured logging
    (the CLI does; the C7 orchestrator will capture this process' stdout)."""
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(name)s %(levelname)s %(message)s")


def _credential_preflight(task, db):
    selected = secret_store.provider(db)
    if not selected.configured():
        raise CredentialProviderError("credential provider is not configured")
    ret, status = secret_store.canonical_status(selected.check_status())
    if not ret:
        raise CredentialProviderError("credential provider status check failed")
    if status == "locked":
        raise CredentialProviderError("credential provider is locked")
    return selected.fetch_credentials(task["service"], task["user"])


def _vault_preflight(task, db):
    """Legacy direct vault preflight retained for integration compatibility."""
    api_url, api_host = config.vault_settings(db)
    if not api_url:
        raise VaultTransportError(
            "vault API URL is not set (Settings vault_api_url or BW_API_URL)")
    os.environ["BW_API_URL"] = api_url
    os.environ["BW_API_HOST"] = api_host
    pinned_api_url(api_url, VAULT_MAX_ATTEMPTS, VAULT_RETRY_BACKOFF)
    ret, status = bitwarden_api_check_status(api_url)
    if not ret or status != "unlocked":
        raise VaultAPIError(
            f"vault status: {'locked' if ret else 'check failed (success is not true)'}")
    return fetch_credentials(api_url, task["service"], task["user"])


_ORIGINAL_VAULT_PREFLIGHT = _vault_preflight


def _preflight_for_run(task, db):
    if (_vault_preflight is not _ORIGINAL_VAULT_PREFLIGHT
            or bitwarden_api_check_status is not _vault.bitwarden_api_check_status
            or fetch_credentials is not _vault.fetch_credentials
            or pinned_api_url is not _vault_transport.pinned_api_url):
        return _vault_preflight(task, db)
    return _credential_preflight(task, db)


def _start_display_stack(db, run_id, display_number):
    """Start the display stack with a fresh per-run RFB credential.

    The password is stored only in ``RunVncSecret`` for the authenticated
    session view and cleared when the terminal result is written. The auth
    file lives outside the served run tree and is deleted during teardown.
    """
    password = secrets.token_urlsafe(18)
    rfb_auth = display.rfb_auth_file_for(run_id)
    display.write_rfb_auth(rfb_auth, password)
    children = display.start_display_stack(display_number, rfb_auth_file=rfb_auth)
    db.set_run_vnc_password(run_id, password)
    return children


def _ensure_pdf_preference(profile_dir):
    """Ensure the profile's Default/Preferences disables inline PDF viewing,
    Google Translate prompts, and Chrome Password Manager save bubbles.

    Merges into an existing Preferences JSON without clobbering other keys,
    so both fresh and existing persistent per-task profiles suppress the
    Translate and Save-password bubbles (F2 / Q3)."""
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True, exist_ok=True)
    prefs = default_dir / "Preferences"
    data = {}
    if prefs.exists():
        try:
            loaded = json.loads(prefs.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    plugins = data.get("plugins")
    if not isinstance(plugins, dict):
        plugins = {}
        data["plugins"] = plugins
    plugins["always_open_pdf_externally"] = True

    data["credentials_enable_service"] = False
    profile = data.get("profile")
    if not isinstance(profile, dict):
        profile = {}
        data["profile"] = profile
    profile["password_manager_enabled"] = False
    profile["password_manager_leak_detection"] = False

    translate = data.get("translate")
    if not isinstance(translate, dict):
        translate = {}
        data["translate"] = translate
    translate["enabled"] = False

    prefs.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _set_download_preference(profile_dir, staging_dir):
    """Point the profile's download directory at the session's staging dir.

    Chrome 158 ignores the ``--download-path`` launch flag (verified
    2026-11-27 on 158.0.8127.36: the file lands in the OS default
    directory instead), so the profile's ``download.default_directory``
    preference - the chrome://settings "Download location" - is the
    effective mechanism; verified to win over the last-used directory on a
    used profile. The per-task profile is persistent, so the existing
    Preferences JSON is merged, never replaced, and the key is rewritten
    on every launch (the staging dir is per-run). An unreadable
    Preferences file is replaced with a fresh one (the profile is
    daemon-managed; cookies live in separate files)."""
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True, exist_ok=True)
    prefs = default_dir / "Preferences"
    content = {}
    if prefs.exists():
        try:
            content = json.loads(prefs.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(
                "Replacing unreadable profile Preferences %s: %s",
                prefs, e)
            content = {}
    if not isinstance(content, dict):
        content = {}
    download = content.get("download")
    if not isinstance(download, dict):
        download = {}
    download["default_directory"] = str(staging_dir)
    content["download"] = download
    prefs.write_text(json.dumps(content, indent=2), encoding="utf-8")


def _clear_stale_history(profile_dir):
    """Clear the previous run's browsing-history state before launch.

    Workaround for Chromium issue 556160935 ([M152 regression] browser
    process crash after setDownloadBehavior with a persistent profile that
    has download history): with DevTools/CDP attached, a persistent profile
    carrying both ``Default/History`` and the network service's
    ``Default/shared_proto_db`` crashes (SEGV/SIGTRAP) when the first
    download starts. Upstream fix CL 8378127 (DevToolsDownloadManagerDelegate
    forwards SupportsHistoryLoading) targets M154 - this wipe can be removed
    once the pinned Playwright chromium build is >= 154. Clearing the history
    side of that pair avoids it; the history data is not needed by the
    collector. Cookies, login and Preferences are untouched. No-op for fresh
    profiles."""
    default_dir = profile_dir / "Default"
    removed = []
    for name in ("History", "History-journal"):
        path = default_dir / name
        if path.exists():
            try:
                path.unlink()
                removed.append(name)
            except OSError as e:
                logger.warning(f"Could not remove {path}: {e}")
    if removed:
        logger.info(
            f"Cleared stale browsing history before launch: "
            f"{', '.join(removed)}")


def _clear_stale_singleton(profile_dir):
    """Remove stale Chromium profile singletons before launch.

    ``SingletonLock`` / ``SingletonCookie`` / ``SingletonSocket`` are transient
    per-process lock files (broken symlinks pointing at a hostname-pid or a
    ``/tmp`` socket). When the container is recreated with a new hostname but
    the persistent profile volume survives, a lock written under the previous
    hostname is read as "in use by another computer": Chromium refuses to
    reclaim it, cannot show the profile-in-use dialog (no zenity/kdialog/xmessage
    in the image), and exits. Playwright then surfaces that as a
    ``TargetClosedError`` at ``launch_persistent_context``. The runner runs at
    most one browser per profile and the orchestrator reaps orphans, so these
    files are always safe to drop before a launch. No-op when absent."""
    removed = []
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        path = profile_dir / name
        if path.is_symlink() or path.exists():
            try:
                path.unlink()
                removed.append(name)
            except OSError as e:
                logger.warning(f"Could not remove stale singleton {path}: {e}")
    if removed:
        logger.info(
            f"Cleared stale profile singletons before launch: "
            f"{', '.join(removed)}")


def _manual_credential_preflight(task, db, preflight=None):
    try:
        credentials = (preflight or _credential_preflight)(task, db)
        return credentials
    except (CredentialProviderError, VaultAPIError, VaultTransportError) as e:
        logger.info(
            "Manual session credential preflight unavailable (%s): clipboard "
            "assist disabled for this session", type(e).__name__)
        return None


def _manual_vault_preflight(task, db):
    legacy = (_vault_preflight is not _ORIGINAL_VAULT_PREFLIGHT
              or bitwarden_api_check_status is not _vault.bitwarden_api_check_status
              or fetch_credentials is not _vault.fetch_credentials
              or pinned_api_url is not _vault_transport.pinned_api_url)
    preflight = _vault_preflight if legacy else _credential_preflight
    return _manual_credential_preflight(task, db, preflight=preflight)


# The system browser names of the Playwright "chrome" channel, in the order
# the channel resolution tries them (the container and the dev WSL2 host
# both ship google-chrome-stable).
_CHROME_CHANNEL_NAMES = ("google-chrome-stable", "google-chrome",
                         "google-chrome-beta", "google-chrome-unstable",
                         "chromium-browser", "chromium")


def _manual_browser_binary():
    """The plain browser binary a manual session launches (no Playwright).

    With ``BC_BROWSER_CHANNEL=chrome`` the same system Chrome the
    ``chrome`` channel resolves; without a channel the bundled Playwright
    Chromium executable (the PLAYWRIGHT_BROWSERS_PATH layout). Raises
    RuntimeError when no binary is found (the run ends failed with a
    logged error)."""
    if config.browser_channel() == "chrome":
        for name in _CHROME_CHANNEL_NAMES:
            path = shutil.which(name)
            if path:
                return path
        raise RuntimeError(
            "no system Chrome binary found for BC_BROWSER_CHANNEL=chrome")
    base = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "")
    for pattern in ("chromium-*/chrome-linux64/chrome",
                    "chromium-*/chrome-linux/chrome"):
        if base.is_dir():
            candidates = sorted(base.glob(pattern), reverse=True)
            if candidates:
                return str(candidates[0])
    raise RuntimeError("no Playwright Chromium executable found")


def _stop_manual_browser(proc):
    """Kill the manual session's plain-Chrome child if it is still running.

    Chrome is a plain child of the runner's process group (no setsid): a
    normal session end kills it here, a shutdown signal is covered by the
    orchestrator's group killpg (and by this same call when the signal
    propagates through the session hold). Idempotent for an already-exited
    child (the user closed the window)."""
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _x11_clipboard_readback(xclip):
    """Read the session display's X11 CLIPBOARD back via xclip.

    Returns the clipboard content as bytes, or b"" when the display is
    unreachable or the read fails (a missing selection owner is not an
    error here: it only means the value is not on the clipboard yet). The
    read is bounded by a timeout - a wedged selection owner must not stall
    the verification in :func:`_x11_clipboard`."""
    try:
        proc = subprocess.run(
            [xclip, "-o", "-selection", "clipboard"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=0.2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return b""
    if proc.returncode != 0:
        return b""
    return proc.stdout


def _x11_clipboard_stderr(proc, timeout=0.5):
    """The xclip owner's stderr as a short detail string, without ever
    blocking past ``timeout``.

    A raw ``read()`` here would wedge the runner's main thread: on this
    host a live reparented owner (WSL2) keeps the pipe's write end open
    for its whole lifetime, and the owner's process state is unprovable
    (a fake ``poll()`` death with an unusable recorded pid), so a still-
    alive owner can reach the error path and block the read forever.
    ``select`` returns as soon as no data is coming, so the failed-set
    error path - and the session-end clear, which goes through the same
    path - stay responsive. A stderr without a usable fd (some test
    stand-ins) is read as buffered, without blocking."""
    stderr = proc.stderr
    if stderr is None:
        return ""
    try:
        fd = stderr.fileno()
    except (AttributeError, OSError, ValueError):
        try:
            return stderr.read().decode("utf-8", "replace").strip()[:200]
        except (OSError, ValueError):
            return ""
    chunks = []
    try:
        while True:
            ready, _, _ = select.select([fd], [], [], timeout)
            if not ready:
                break
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stderr.close()
        except (OSError, ValueError):
            pass
    return b"".join(chunks).decode("utf-8", "replace").strip()[:200]


def _x11_clipboard(value):
    """Set the session display's X11 CLIPBOARD to ``value`` via xclip.

    The value goes over the xclip subprocess's stdin (never argv), so it
    never appears in the process list. DISPLAY is inherited from the
    runner process (the session's display, set by ``_run_task`` before the
    browser launch). Success is verified by reading the clipboard back and
    comparing it with the value - never by the owner process's state: on
    this host a forked child can be reparented away (e.g. WSL2), which
    makes ``poll()`` report a fake death and the recorded pid unusable (a
    signal-0 probe gets ESRCH), so the owner's liveness is unprovable and
    a raw read of its still-held stderr pipe would block the main thread
    forever. The owner is fire-and-forget: xclip stays alive as the X11
    selection owner until the run teardown's display-stack reap (or the
    shutdown killpg) ends its X connection and reaps it. When the read-
    back never matches (a missing xclip binary, a dead display, or an
    early xclip exit), the owner's stderr is read non-blocking with a
    timeout so the error path - and the session-end clear, which goes
    through the same path - can never wedge the runner. Raises RuntimeError
    with a clean message (never the value) when the clipboard could not be
    set."""
    xclip = shutil.which("xclip")
    if not xclip:
        raise RuntimeError("xclip is not available on this host")
    try:
        proc = subprocess.Popen(
            [xclip, "-selection", "clipboard"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except OSError:
        raise RuntimeError("xclip could not be started") from None
    try:
        proc.stdin.write(value.encode("utf-8"))
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        # xclip died before it read the value; the read-back below
        # reports it.
        pass
    wanted = value.encode("utf-8")
    deadline = time.monotonic() + 0.5
    while True:
        if _x11_clipboard_readback(xclip) == wanted:
            # The clipboard holds the value: success, regardless of what
            # the owner process reports. The owner stays alive until the
            # display stack is reaped at run teardown (or the shutdown
            # killpg) ends its X connection.
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    detail = _x11_clipboard_stderr(proc)
    if detail:
        raise RuntimeError(f"xclip failed to set the clipboard: {detail}")
    raise RuntimeError("xclip failed to set the clipboard")


_CLIPBOARD_TIMER = None
_CLIPBOARD_TIMER_LOCK = threading.Lock()


def _clear_clipboard_now():
    try:
        _x11_clipboard(" ")
    except RuntimeError as e:
        logger.warning("could not clear the X11 clipboard: %s", e)


def _schedule_clipboard_clear(seconds=30.0):
    """Clear a copied credential after a short bounded lifetime."""
    global _CLIPBOARD_TIMER
    with _CLIPBOARD_TIMER_LOCK:
        if _CLIPBOARD_TIMER is not None:
            _CLIPBOARD_TIMER.cancel()
        _CLIPBOARD_TIMER = threading.Timer(seconds, _clear_clipboard_now)
        _CLIPBOARD_TIMER.daemon = True
        _CLIPBOARD_TIMER.start()


def _cancel_clipboard_clear():
    global _CLIPBOARD_TIMER
    with _CLIPBOARD_TIMER_LOCK:
        if _CLIPBOARD_TIMER is not None:
            _CLIPBOARD_TIMER.cancel()
            _CLIPBOARD_TIMER = None


def _clipboard_pasted():
    """Clear on the first browser paste without recording the pasted value."""
    _cancel_clipboard_clear()
    _clear_clipboard_now()


def _manual_clipboard_value(db, credentials, field, task=None):
    """Resolve one clipboard-assist field to its value.

    ``username`` and ``password`` come from the session-start preflight
    cache (locked decision 5: the static fields are not re-fetched per
    click); ``otp`` triggers a fresh ``vault.get_totp`` at click time (a
    TOTP's 30 s validity makes the preflight copy unusable) and unwraps
    the TOTP endpoint's response body to the 6-digit ``data.data`` code
    (the same extraction as the auto path's ``{{OTP}}`` resolution).
    Raises a clean error - the value is never part of any message - when
    the field is unavailable: no preflight credentials (the vault was
    absent at session start), a field missing from the vault item, or a
    failed TOTP fetch."""
    if field not in ("username", "password", "otp"):
        raise ValueError(f"unknown clipboard field {field!r}")
    if credentials is None:
        raise RuntimeError(
            "no vault credentials for this session (the vault was "
            "unavailable at session start; restart the session after "
            "unlocking the vault)")
    creds = _coerce_credentials(credentials)
    if field == "username":
        value = creds.username
        if not value:
            raise RuntimeError("the vault item has no username")
        return value
    if field == "password":
        value = creds.password
        if not value:
            raise RuntimeError("the vault item has no password")
        return value
    if isinstance(credentials, Credentials) and db is not None:
        selected = secret_store.provider(db)
        try:
            value = selected.fresh_totp(
                task["service"] if task else "",
                task["user"] if task else "", creds)
        except CredentialProviderError:
            raise RuntimeError("the vault item has no TOTP entry") from None
        if value is None:
            raise RuntimeError("the vault item has no TOTP entry")
        return value
    api_url, _ = config.vault_settings(db)
    if not api_url:
        raise RuntimeError("vault API URL is not set")
    totp = get_totp(f"{api_url}/object/totp/{creds.provider_context}")
    if not totp:
        raise RuntimeError("the vault item has no TOTP entry")
    value = get_json_property_value(totp, "data_data")
    if value is None:
        raise RuntimeError("the vault item has no TOTP entry")
    return value


class _ManualDownloadAdapter:
    """A duck-typed Playwright Download over a file in the manual
    session's download staging dir (the
    :func:`billcollector.downloads.track_download` contract:
    ``suggested_filename``, ``url``, ``save_as``).

    The URL is fed by the capture's CDP download event when one was
    recorded for this file ("" before the capture phase, or without a
    matching download event); ``sanitize_url`` tolerates the empty
    value."""

    def __init__(self, path):
        self.path = Path(path)
        self.suggested_filename = self.path.name
        self.url = ""

    def save_as(self, target):
        shutil.copy2(self.path, target)


class _ManualDownloadWatcher:
    """Watch the manual session's Chrome download staging dir and track
    every completed file through
    :func:`billcollector.downloads.track_download` (dedup, consumers, and
    the run's result accounting work unchanged).

    Chrome writes ``<name>.crdownload`` while a download is in flight and
    renames it to ``<name>`` on completion; the rename-away (the
    crdownload is gone, the final file exists) is the primary completion
    signal. A final file that appears without a visible crdownload phase
    (missed between polls) is tracked once its size is stable for
    ``stable_seconds``. Each completion is tracked exactly once per
    (name, size, mtime) identity: a second download of the same name and
    content yields the usual duplicate row (no second publication), and
    an unchanged file is never re-tracked. A tracking failure is logged
    as one safe record and never stops the watch; the same file identity
    is not retried, a changed one is. :meth:`stop` ends the watch at
    session end and joins the thread, so an in-flight track finishes
    before the run's result accounting."""

    def __init__(self, staging_dir, run_id, task, db,
                 poll_interval=0.5, stable_seconds=3.0, url_source=None):
        self._staging_dir = Path(staging_dir)
        self._run_id = run_id
        self._task = task
        self._db = db
        self._poll_interval = poll_interval
        self._stable_seconds = stable_seconds
        self._url_source = url_source
        self._stop = threading.Event()
        self._thread = None
        self._crdownload_seen = set()
        self._stable = {}
        self._last_tracked = {}
        self._failed = {}

    def start(self):
        self._thread = threading.Thread(
            target=self._run, name=f"manual-download-{self._run_id}",
            daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=15)

    def _run(self):
        while not self._stop.wait(self._poll_interval):
            try:
                entries = sorted(self._staging_dir.iterdir())
            except OSError:
                continue
            self._poll(entries, time.monotonic())

    def _poll(self, entries, now):
        present = {entry.name for entry in entries if entry.is_file()}
        crdownload_bases = {
            name[: -len(".crdownload")]
            for name in present if name.endswith(".crdownload")}
        finals = {name for name in present
                  if not name.endswith(".crdownload")}
        # A crdownload gone with no final file: the download was cancelled
        # (Chrome removes both) - drop the pending rename.
        for base in self._crdownload_seen - crdownload_bases:
            if base not in finals:
                self._crdownload_seen.discard(base)
        self._crdownload_seen.update(crdownload_bases)
        for base in sorted(finals):
            if base in crdownload_bases:
                continue  # still in flight
            if base in self._crdownload_seen:
                # Rename-away: Chrome finished this download.
                self._crdownload_seen.discard(base)
                self._stable.pop(base, None)
                self._maybe_track(base)
                continue
            path = self._staging_dir / base
            try:
                stat = path.stat()
            except OSError:
                continue
            identity = (stat.st_size, stat.st_mtime_ns)
            if self._last_tracked.get(base) == identity:
                self._stable.pop(base, None)
                continue
            state = self._stable.get(base)
            if state is not None and state[0] == stat.st_size:
                if now - state[1] >= self._stable_seconds:
                    self._stable.pop(base, None)
                    self._maybe_track(base)
            else:
                self._stable[base] = (stat.st_size, now)
        for base in list(self._stable):
            if base not in finals:
                self._stable.pop(base, None)

    def _maybe_track(self, base):
        path = self._staging_dir / base
        try:
            stat = path.stat()
        except OSError:
            return
        identity = (stat.st_size, stat.st_mtime_ns)
        if self._failed.get(base) == identity:
            return
        adapter = _ManualDownloadAdapter(path)
        if self._url_source is not None:
            adapter.url = self._url_source(base) or ""
        try:
            downloads.track_download(
                adapter, self._run_id, self._task, self._db)
        except Exception as e:
            logger.error(
                "Manual session download tracking failed (run %s): %s",
                self._run_id, failure_record("manual_download", e))
            self._failed[base] = identity
            return
        self._failed.pop(base, None)
        self._last_tracked[base] = identity


# The capture protocol (console prefix + the value-safe in-page listener)
# lives in :mod:`billcollector.capture`, shared with the offline codegen
# helper's value-safe recorder (one event shape, one trainer).


# The manual session's runfile names (the run's data dir): the capture
# trace written at session end, and - when the trace holds a download
# event - the trainer's validated recipe proposal the recipe editor loads
# for review (applying it is the editor's existing save path).
# Both names are the public contract with the UI: the session page's
# ended-view link and the recipe editor's ?proposal= loader (the proposal
# file), and the editor's protected-login panel (the trace, for the
# marker retrain).
MANUAL_TRACE_FILENAME = "capture_trace.json"
MANUAL_PROPOSAL_FILENAME = "recipe_proposal.yaml"


class _CdpDownloadEvents:
    """Capture the session browser's download URL and suggested filename
    over an independent CDP session.

    Playwright's ``connect_over_cdp`` (``no_defaults``) issues its download
    behavior on the attached browser session; Chrome routes the
    ``Browser.downloadWillBegin`` events back to that session, which
    Playwright's connection does not register, so its ``page.on("download")``
    handler never fires. This class opens its own WebSocket to the browser
    endpoint, sends ``Browser.setDownloadBehavior(allow, <staging>,
    eventsEnabled)`` on its own root session, and forwards each
    ``downloadWillBegin`` (``url`` + ``suggestedFilename``) to the callback.

    Runs in a daemon thread. A missing endpoint, a failed connect, a failed
    command, or a dropped connection is logged and degrades: the session
    continues, the file still lands in the staging dir (the profile's
    ``download.default_directory``) and is tracked by the watcher - only the
    URL record for the trace is lost.
    """

    def __init__(self, port, staging_dir, on_download):
        self._port = int(port)
        self._staging_dir = Path(staging_dir)
        self._on_download = on_download
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(
            target=self._run, name=f"cdp-downloads-{self._port}",
            daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self):
        try:
            ws_url = self._ws_url()
        except Exception as e:
            logger.warning(
                "Manual CDP download listener: endpoint lookup failed "
                "(port %s): %s", self._port,
                failure_record("cdp_downloads", e))
            return
        if not ws_url:
            logger.warning(
                "Manual CDP download listener: no browser WS endpoint "
                "(port %s)", self._port)
            return
        try:
            self._serve(ws_url)
        except WsConnectionClosed:
            return  # the session browser closed: a clean end
        except Exception as e:
            logger.warning(
                "Manual CDP download listener failed (port %s): %s",
                self._port, failure_record("cdp_downloads", e))

    def _ws_url(self):
        """The browser's WebSocket debugger URL from the CDP /json/version
        endpoint (None when it cannot be read)."""
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self._port}/json/version", timeout=5) \
                as resp:
            info = json.loads(resp.read().decode("utf-8"))
        return info.get("webSocketDebuggerUrl") or None

    def _serve(self, ws_url):
        with ws_connect(ws_url, open_timeout=5) as ws:
            ws.send(json.dumps({
                "id": 1,
                "method": "Browser.setDownloadBehavior",
                "params": {
                    "behavior": "allow",
                    "downloadPath": str(self._staging_dir),
                    "eventsEnabled": True,
                },
            }))
            while True:
                if self._stop.is_set():
                    return
                raw = ws.recv()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if msg.get("method") != "Browser.downloadWillBegin":
                    continue  # the id-1 ack and every other domain
                params = msg.get("params") or {}
                try:
                    self._on_download(
                        params.get("url"), params.get("suggestedFilename"))
                except Exception as e:
                    logger.warning(
                        "Manual CDP download record failed: %s",
                        failure_record("cdp_downloads", e))


class _ManualCapture:
    """Phase B trace capture for a manual session (one-shot per run).

    Attaches to the session's plain Chrome over CDP when capture starts
    (the egress route barrier is already attached from launch) and records
    a deterministic trace for recipe training:

    - **click / change** - ``_CAPTURE_INSTALLER_JS`` reports element
      metadata (never field values) over prefixed ``console.debug``
      messages; the ``console`` handler (Playwright's loop thread) parses
      and appends them to a locked in-memory list. The handler makes no
      sync Playwright calls, so it cannot deadlock the loop's greenlet.
    - **navigations** - polled on the runner's main thread (the
      waiting-loop ``tick``): one record per URL change per page (plus
      the URL at attach time as the starting record) with the sanitized
      URL, the title, and a ``pause.scan_elements`` snapshot.
    - **downloads** - an independent CDP session
      (:class:`_CdpDownloadEvents`) enables ``Browser.setDownloadBehavior``
      on its own root session and records each ``downloadWillBegin`` (url +
      suggested filename) on its listener thread; the download watcher
      consumes the URL for the row it tracks. (Playwright's own
      ``page.on("download")`` does not fire in this ``no_defaults`` attach:
      its download behavior is issued on the attached session, whose events
      route to an unregistered session and are dropped.)

    The trace is written as JSON to the run's data dir on :meth:`close`
    (an empty trace when capture never started is the record that phase B
    was unused). The payload also records the session's ``start_url`` (the
    page the session opened on), so the session-end trainer can train a
    self-contained recipe even when the session opened a blank tab.
    :meth:`close` runs before the Chrome child is killed so the CDP
    connection tears down against a live browser.
    """

    def __init__(self, run_id, start_url=None):
        self._run_id = run_id
        self._start_url = start_url  # the session's start page (trace record)
        self._lock = threading.Lock()
        self._events = []       # flat chronological trace
        self._downloads = []    # download records (watcher URL matching)
        self._pages = []        # attached pages
        self._pending_pages = []  # new pages queued by the loop thread
        self._last_urls = {}    # id(page) -> last seen URL
        self._pw = None         # the shared playwright (None until attach)
        self._browser = None    # this capture's own CDP connection
        self._cdp_downloads = None  # the independent CDP download listener
        self._started = False
        self._started_at = None
        self._frozen = False
        self._graceful_next = False

    @property
    def graceful_next(self) -> bool:
        with self._lock:
            return self._graceful_next

    def set_graceful_next(self, enabled: bool) -> bool:
        with self._lock:
            self._graceful_next = bool(enabled)
            return self._graceful_next

    def toggle_last_graceful(self) -> bool | None:
        with self._lock:
            for ev in reversed(self._events):
                if isinstance(ev, dict) and ev.get("type") in ("click", "change"):
                    new_val = not bool(ev.get("graceful"))
                    ev["graceful"] = new_val
                    return new_val
            return None

    @property
    def active(self):
        """True while the CDP attach is live (the ``status`` payload)."""
        return self._pw is not None

    @property
    def trainable(self):
        """True when capture is active and at least one download was recorded."""
        if not self.active:
            return False
        with self._lock:
            return any(e.get("type") == "download" for e in self._events)

    def recent_events(self, limit: int = 50) -> list[dict]:
        """Bounded recent capture event summaries for the live session feed."""
        with self._lock:
            tail = list(self._events[-limit:]) if limit > 0 else []
        out = []
        for ev in tail:
            if not isinstance(ev, dict):
                continue
            ev_type = str(ev.get("type") or "")
            summary = ""
            if ev_type == "navigate":
                summary = str(ev.get("url") or ev.get("title") or "")
            elif ev_type == "download":
                summary = str(
                    ev.get("filename")
                    or ev.get("suggested_filename")
                    or ev.get("url")
                    or ""
                )
            else:
                el = ev.get("el") if isinstance(ev.get("el"), dict) else ev
                for key in ("text", "name", "label", "aria_label", "id", "tag"):
                    val = el.get(key)
                    if val:
                        summary = str(val)
                        break
            if len(summary) > 120:
                summary = summary[:117] + "..."
            out.append({"type": ev_type, "summary": summary})
        return out

    def live_yaml(self, service: str) -> str:
        """Live developing recipe YAML preview from the events captured so far."""
        if not self.active:
            return ""
        with self._lock:
            events = list(self._events)
        if not events:
            return ""
        from . import trainer
        return trainer.preview_yaml(events, service, start_url=self._start_url)

    def freeze(self):
        """Stop accepting new trace events (idempotent)."""
        with self._lock:
            self._frozen = True

    def flush_trace(self):
        """Persist the current trace to disk (idempotent)."""
        self._write_trace()

    def primary_page(self):
        """The newest not-closed attached page (None while no page is
        open). The manual Copilot handlers act on this page: the operator
        drives one main tab, so the newest live page is the one in front
        (a closed page is skipped, not an error)."""
        with self._lock:
            pages = list(self._pages)
        for page in reversed(pages):
            try:
                if not page.is_closed():
                    return page
            except Exception:
                continue
        return None

    def start(self, port, playwright):
        """One-shot CDP attach (main thread only).

        ``playwright`` is the instance the session's egress barrier already
        runs: a second sync instance cannot start in the same thread. The
        capture opens and closes only its own connection on it.

        Raises RuntimeError with a clean message (no values, no internals)
        when the attach is impossible; the control action reports it and
        the session continues without capture.
        """
        if self._pw is not None:
            raise RuntimeError("capture is already started for this session")
        browser = None
        try:
            # no_defaults: Playwright skips its own
            # Browser.setDownloadBehavior (which would redirect downloads to a
            # temp dir it deletes on teardown) and its download event routing
            # (dropped on the attached session - see the class docstring).
            # Chrome then honors the profile's download.default_directory (the
            # staging dir) for the file, and the download URL/name is captured
            # by our own CDP session (see _CdpDownloadEvents, started below).
            browser = playwright.chromium.connect_over_cdp(
                f"http://127.0.0.1:{int(port)}", no_defaults=True)
            context = browser.contexts[0]
            context.clear_permissions()
            context.add_init_script(_CAPTURE_INSTALLER_JS)
            for page in context.pages:
                self._attach_page(page)
            context.on("page", self._on_new_page)
        except RunInterrupted:
            raise
        except IndexError:
            self._disconnect(browser)
            raise RuntimeError(
                "no browser context in the session browser") from None
        except Exception:
            self._disconnect(browser)
            raise RuntimeError(
                "CDP attach to the session browser failed") from None
        with self._lock:
            self._started = True
            self._started_at = now()
        self._pw = playwright
        self._browser = browser
        # The independent CDP session that captures the download URL/name. A
        # failed listener must not break the (already successful) attach: the
        # file still lands in staging and is tracked by the watcher, only the
        # URL record for the trace is lost.
        try:
            listener = _CdpDownloadEvents(
                int(port),
                config.RUN_DIR / str(self._run_id) / "downloads",
                self._record_download)
            listener.start()
        except Exception as e:
            logger.warning(
                "Manual CDP download listener start failed (run %s): %s",
                self._run_id, failure_record("cdp_downloads", e))
            listener = None
        self._cdp_downloads = listener

    def pump(self):
        """Advance the capture (main thread, from the waiting-loop tick):
        attach newly opened pages, record one trace entry per URL change
        per page. Best-effort per page: a dead page is dropped, the
        capture continues."""
        with self._lock:
            if self._frozen:
                return
            pending = self._pending_pages
            self._pending_pages = []
            pages = list(self._pages)
        for page in pending:
            try:
                self._attach_page(page)
            except RunInterrupted:
                raise
            except Exception:
                continue
            pages.append(page)  # a new page gets its start record now
        for page in pages:
            try:
                if page.is_closed():
                    with self._lock:
                        self._pages.remove(page)
                    self._last_urls.pop(id(page), None)
                    continue
                url = page.url
            except RunInterrupted:
                raise
            except Exception:
                continue
            if self._last_urls.get(id(page)) != url:
                self._record_navigation(page, url)
            self._last_urls[id(page)] = url

    def close(self):
        """Tear down the CDP attach and write the trace (idempotent, safe
        when capture never started). Must run before the Chrome child is
        killed: a disconnect against a live browser is clean."""
        listener = self._cdp_downloads
        self._cdp_downloads = None
        if listener is not None:
            listener.stop()
        browser = self._browser
        self._browser = None
        self._pw = None
        self._disconnect(browser)
        self.flush_trace()

    def download_url_for(self, filename):
        """The CDP download URL of the newest not-yet-consumed download
        whose suggested filename matches ``filename`` ("" when there is
        none). Called by the download watcher thread."""
        with self._lock:
            for record in reversed(self._downloads):
                if record.get("consumed"):
                    continue
                if record.get("suggested_filename") == filename:
                    record["consumed"] = True
                    return record.get("url") or ""
        return ""

    # -- internals -----------------------------------------------------

    @staticmethod
    def _disconnect(browser):
        """Close the CDP connection; the session browser keeps running."""
        if browser is None:
            return
        try:
            browser.close()
        except Exception:
            pass

    def _attach_page(self, page):
        """Subscribe one page to the trace (main thread): the installer
        runs in every already-open frame (future loads are covered by the
        init script) and the console event is subscribed. The download
        URL/name comes from the independent CDP session, not the page."""
        try:
            frames = list(page.frames)
        except RunInterrupted:
            raise
        except Exception:
            frames = []
        for frame in frames:
            try:
                frame.evaluate(_CAPTURE_INSTALLER_JS)
            except RunInterrupted:
                raise
            except Exception:
                continue  # detached frame: its next load gets the init script
        page.on("console", self._on_console)
        with self._lock:
            if page not in self._pages:
                self._pages.append(page)

    def _record_navigation(self, page, url):
        title = None
        try:
            title = page.title()
        except RunInterrupted:
            raise
        except Exception:
            pass
        record = {
            "type": "navigation",
            "url": sanitize_capture_url(url),
            "title": title,
            "ts": time.time(),
            "elements": scan_elements(page),
        }
        with self._lock:
            self._events.append(record)

    def _on_console(self, msg):
        """Console handler (Playwright's loop thread): the delivery
        channel of the in-page listener. No sync Playwright calls here -
        the handler runs on the loop's greenlet."""
        try:
            if msg.type != "debug":
                return
            text = msg.text
        except Exception:
            return
        if not text.startswith(_CAPTURE_CONSOLE_PREFIX):
            return
        try:
            event = json.loads(text[len(_CAPTURE_CONSOLE_PREFIX):])
        except ValueError:
            return
        if not isinstance(event, dict) or not isinstance(event.get("el"), dict):
            return
        el = event["el"]
        if isinstance(el.get("href"), str) and el["href"]:
            el["href"] = sanitize_url(el["href"])
        if isinstance(el.get("url"), str) and el["url"]:
            el["url"] = sanitize_url(el["url"])
        with self._lock:
            if self._frozen:
                return
            if event.get("type") == "click" and self._graceful_next:
                event["graceful"] = True
                self._graceful_next = False
            self._events.append(event)

    def _on_download(self, download):
        """Playwright download adapter (the direct-event path, kept for the
        tests and any future re-enable): forwards to
        :meth:`_record_download`. The production path is the CDP listener's
        :meth:`_record_download` call (see :meth:`start`) - in the
        ``no_defaults`` attach, ``page.on("download")`` does not fire."""
        try:
            url = str(download.url)
            name = str(download.suggested_filename)
        except Exception:
            return
        self._record_download(url, name)

    def _record_download(self, url, name):
        """Record one download (url + suggested filename) for the trace and
        the watcher's URL matching. Called from the CDP listener thread and
        the Playwright adapter; no sync Playwright calls here. The trace copy
        is a fresh dict (no consumption marker leaks into the written trace)."""
        record = {"type": "download",
                  "url": str(url) if url else "",
                  "suggested_filename": str(name) if name else "",
                  "ts": time.time()}
        with self._lock:
            self._downloads.append(dict(record))
            if not self._frozen:
                self._events.append(record)

    def _on_new_page(self, page):
        """New page (loop thread): queued for the main-thread pump."""
        with self._lock:
            self._pending_pages.append(page)

    def _write_trace(self):
        path = config.RUN_DIR / str(self._run_id) / MANUAL_TRACE_FILENAME
        with self._lock:
            events = list(self._events)
            started = self._started
            started_at = self._started_at
        payload = {
            "run_id": self._run_id,
            "captured": started,
            "started_at": started_at,
            "ended_at": now(),
            "start_url": self._start_url,
            "events": events,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False),
                            encoding="utf-8")
        except OSError as e:
            logger.warning(
                "Manual capture trace write failed (run %s): %s",
                self._run_id, failure_record("capture_trace", e))


def _manual_train_proposal(run_id, service, start_url=None):
    """Session-end trainer hook: when the capture trace written at session
    end contains a download event, train the deterministic recipe proposal
    from it and store it in the run's data dir (3e).

    Never raises - a training failure must not disturb the run end. A
    missing or unparsable trace and a trace without a download event are
    silent no-ops (phase A downloads and capture-less sessions have no
    collection flow to train); an untrainable or invalid result is
    reported, with the raw trace kept in the runfiles."""
    proposal_path = config.RUN_DIR / str(run_id) / MANUAL_PROPOSAL_FILENAME
    if proposal_path.exists():
        return
    trace_path = config.RUN_DIR / str(run_id) / MANUAL_TRACE_FILENAME
    try:
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    events = trace.get("events") if isinstance(trace, dict) else None
    if not isinstance(events, list) or not any(
            isinstance(e, dict) and e.get("type") == "download"
            for e in events):
        return
    ok, error, text = train_recipe(trace, service, start_url)
    if not ok:
        logger.warning(
            "Manual session training failed (run %s): %s - the raw trace "
            "is kept in the run data dir", run_id, error)
        return
    try:
        proposal_path.parent.mkdir(parents=True, exist_ok=True)
        proposal_path.write_text(text, encoding="utf-8")
    except OSError as e:
        logger.warning(
            "Manual session proposal write failed (run %s): %s",
            run_id, failure_record("recipe_proposal", e))


def _review_candidates(run_id, service, start_url=None):
    """Derive self-describing candidate rows from the frozen capture trace."""
    trace_path = config.RUN_DIR / str(run_id) / MANUAL_TRACE_FILENAME
    try:
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ok, _error, candidates = train_recipe_candidates(trace, service, start_url)
    if not ok or not isinstance(candidates, list):
        return []
    return candidates


def _last_trace_elements(run_id):
    """Last non-empty navigation-record elements scan from the frozen trace."""
    trace_path = config.RUN_DIR / str(run_id) / MANUAL_TRACE_FILENAME
    try:
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    events = trace.get("events") if isinstance(trace, dict) else None
    if not isinstance(events, list):
        return []
    for event in reversed(events):
        if isinstance(event, dict) and event.get("type") == "navigation":
            els = event.get("elements")
            if isinstance(els, list) and els:
                return els
    return []


def _reset_profile_dir(profile_dir: Path) -> None:
    """Wipe and recreate the task's shared browser profile directory
    (opt-in Re-record reset, W3 / Q2)."""
    profile_dir = config.confined_profile_dir(profile_dir)
    if profile_dir.exists():
        try:
            shutil.rmtree(profile_dir)
        except OSError as e:
            logger.warning("Could not reset browser profile %s: %s",
                           profile_dir, e)
    profile_dir.mkdir(parents=True, exist_ok=True)


def _launch_manual_browser(binary, args, cdp_port, start_url):
    """Launch about:blank behind the proxy, then attach before navigation."""
    proxy = egress.EgressProxy()
    proc = None
    manual = None
    try:
        if start_url:
            proxy.policy.validate_url(start_url)
        proc = subprocess.Popen(
            [*args, *egress.chrome_proxy_args(proxy), "--", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        manual = egress.ManualEgress(
            cdp_port, start_url, proxy.policy, process=proc,
            on_paste=_clipboard_pasted)
        return proc, manual, proxy
    except Exception:
        if manual is not None:
            manual.close()
        proxy.close()
        if proc is not None and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        raise


def _run_manual_session(task, db, run_id, display_number, debug, api_url,
                        reset_profile: bool = False):
    """One manual task run (task mode ``manual``): a user-driven plain
    browser on the run's display stack, held open until the operator
    finishes.

    Chrome launches ``about:blank`` behind the loopback egress proxy. A CDP
    route barrier is attached before the validated ``start_url`` navigation,
    so manual sessions have the same egress policy from their first request.
    Trace capture still attaches only when the operator starts it; attaching
    after a passed challenge cannot re-trigger it.
    The run is held open by :func:`billcollector.pause.pause_loop`
    (reason='manual') until the operator resumes ("Finish session"),
    cancels, the ``manual_session_deadline_seconds`` deadline passes, or
    the user closes the browser window (the child exit ends the run).
    While it is held, a :class:`_ManualDownloadWatcher` tracks every file
    that completes in the session's download staging dir through
    :func:`billcollector.downloads.track_download`.

    Returns ``(files, aborted, pause_outcome, empty_proven)`` like
    :func:`_run_recipe`: files is the run's new download filenames; a
    cancel or a deadline timeout returns aborted=True with the terminal
    pause_outcome; a browser close returns pause_outcome='browser_closed'
    (needs attention without downloads, a normal end with them).

    At session end (every normal outcome, including the deadline timeout
    and the browser close), a capture trace that holds a download event
    trains the deterministic recipe proposal into the run's data dir
    (3e); the recipe editor loads it for review."""
    credentials = _manual_vault_preflight(task, db)

    # Start URL: the vault item's login URL wins (the portal the item
    # points at), then the task's optional start URL, then a blank new tab
    # (the session page hints to navigate manually).
    start_url = None
    if credentials and credentials.get("url"):
        start_url = str(credentials["url"])
    if not start_url:
        start_url = task["start_url"] or None

    profile_dir = config.profile_dir_for(task["service"], task["user"])
    if reset_profile:
        _reset_profile_dir(profile_dir)
    # The per-run staging dir under the run's data dir: the directory the
    # download watcher tracks while the session is open. Chrome 158
    # ignores the --download-path launch flag, so the profile's
    # download.default_directory preference (set below) is what points
    # Chrome's downloads at it.
    staging_dir = config.RUN_DIR / str(run_id) / "downloads"
    staging_dir.mkdir(parents=True, exist_ok=True)
    display_start, _ = display.display_range(db)
    # The loopback-only CDP port of the allocated display family: the egress
    # barrier attaches at launch and the phase B trace capture may attach
    # later; neither is exposed off the host.
    cdp_port = display.cdp_port_for(display_number, display_start)
    screen_w, screen_h = display.xvfb_default_size()
    binary = _manual_browser_binary()
    # The shared persistent per-task profile: a manual login persists for
    # later auto runs (and vice versa). Stale singletons from a dead
    # previous session are cleared exactly like the auto launch.
    _ensure_pdf_preference(profile_dir)
    _set_download_preference(profile_dir, staging_dir)
    _clear_stale_singleton(profile_dir)
    args = [
        binary,
        f"--user-data-dir={profile_dir}",
        # Ignored by Chrome 158 (the download goes to the profile's
        # download.default_directory preference, set above); kept so a
        # Chrome that honors it targets the same staging dir.
        f"--download-path={staging_dir}",
        f"--remote-debugging-port={cdp_port}",
        # Fill the run's Xvfb screen exactly (no X desktop margin around
        # or below the window): the noVNC view then shows the browser
        # edge-to-edge instead of the black desktop behind it.
        f"--window-size={screen_w},{screen_h}",
        "--window-position=0,0",
        "--disable-features=Translate",
        "--disable-save-password-bubble",
        "--no-first-run",
        "--no-default-browser-check",
        # de-DE / Europe/Berlin like the auto launch: the (German) service
        # portals expect a consistent locale and timezone.
        "--lang=de-DE",
        "--time-zone-for-testing=Europe/Berlin",
        *config.chromium_args(),
    ]
    # Only about:blank appears in argv. The real start URL is validated
    # before launch and navigated after the CDP route barrier is attached.
    proc, manual_egress, proxy = _launch_manual_browser(
        binary, args, cdp_port, start_url)
    # The phase B capture (one-shot CDP attach) and the download watcher,
    # which tracks every file that completes in the staging dir through
    # the normal downloads pipeline while the session is open (dedup,
    # consumers, run accounting unchanged). The watcher asks the capture
    # for the CDP download URL of each tracked file. start() runs inside
    # the try: if thread creation fails, the finally still kills the
    # Chrome child (stop() is a no-op for a never-started watcher).
    capture = _ManualCapture(run_id, start_url)
    watcher = _ManualDownloadWatcher(
        staging_dir, run_id, task, db, url_source=capture.download_url_for)

    def clipboard(field=None):
        """Control action ``clipboard {field}`` (protocol v2): the value
        lands on the daemon display's X11 CLIPBOARD via xclip; the response
        carries the protocol frame only, never the value (the operator
        pastes with Ctrl+V in the noVNC view)."""
        value = _manual_clipboard_value(db, credentials, field, task=task)
        _x11_clipboard(value)
        _schedule_clipboard_clear()
        return {}

    def capture_start():
        """Control action ``capture_start`` (protocol v2): the one-shot
        CDP attach to the session browser; from then on the trace (clicks,
        changes, navigations, download URLs) is recorded for recipe
        training, and the manual Copilot actions (screenshot / elements /
        click / fill / press / drag on the attached page) join the session
        hold's handler map. A second call fails with a clean error (the
        capture is never re-attached mid-session); a failed attach leaves
        the session running without capture."""
        capture.start(cdp_port, manual_egress.playwright)
        handlers.update(make_capture_action_handlers(capture))
        return {"capture": True}

    def status():
        """Control action ``status`` (protocol v2): the session page's
        live status line (tracked download count, capture state, the
        session-start credential availability - locked decision 5: the
        preflight result is fixed for the whole session)."""
        rows = db.list_downloads(run_id=run_id)
        return {
            "downloads": len(
                [row for row in rows if row["duplicate_of_id"] is None]),
            "capture": capture.active,
            "trainable": capture.trainable,
            "credentials": credentials is not None,
            "events": capture.recent_events(50),
            "live_yaml": capture.live_yaml(task["service"]),
            "graceful_next": capture.graceful_next,
        }

    def tick():
        try:
            manual_egress.pump()
        except Exception:
            pass
        # The capture pump runs on the main thread (the waiting loop), so
        # the sync Playwright calls of the navigation record are safe; it
        # is best-effort - a degraded capture must not end the session
        # hold. Then the child-exit check (a closed browser window ends
        # the run).
        if capture.active:
            try:
                capture.pump()
            except RunInterrupted:
                raise
            except Exception as e:
                logger.warning(
                    "Manual capture pump degraded (run %s): %s",
                    run_id, failure_record("capture_pump", e))
        return "browser_closed" if proc.poll() is not None else None

    try:
        watcher.start()
        # page stays None: the pause context degrades best-effort (no
        # screenshot, no element scan) - the session page is the noVNC
        # view, not the Copilot view.
        ctx = _RunContext(task, run_id, db, debug, credentials, api_url)
        prompt = (f"manual session for {task['service']} {task['user']} is "
                  "live — work in noVNC, then Finish")
        # The session hold serves resume/cancel, the clipboard assist (3c),
        # and the capture + status actions (3d); capture_start adds the
        # manual Copilot actions to this map at attach time (the pause
        # loop reads the map per request, so the update is live).
        handlers = {
            "clipboard": clipboard,
            "capture_start": capture_start,
            "capture_graceful_next": lambda enabled=True: {
                "graceful_next": capture.set_graceful_next(bool(enabled)),
            },
            "capture_graceful_last": lambda: {
                "graceful": capture.toggle_last_graceful(),
            },
            "status": status,
        }
        reviewed = False
        outcome = pause_loop(
            ctx, "manual", prompt, None, None,
            deadline_setting="manual_session_deadline_seconds",
            deadline_default=int(
                config.DEFAULT_SETTINGS["manual_session_deadline_seconds"]),
            notify_fn=notify.notify_manual_ready,
            handlers=handlers,
            tick=tick,
        )
        if outcome == "review":
            capture.freeze()
            capture.flush_trace()
            _manual_train_proposal(run_id, task["service"], start_url)
            candidates = _review_candidates(run_id, task["service"], start_url)
            trace_elements = _last_trace_elements(run_id)
            review_prompt = (
                f"review trained proposal for {task['service']} {task['user']} "
                "— test candidates, then Finish"
            )
            def tick_review():
                try:
                    manual_egress.pump()
                except Exception:
                    pass
                return "browser_closed" if proc.poll() is not None else None
            outcome = pause_loop(
                ctx, "proposal_review", review_prompt, None, None,
                deadline_setting="pause_deadline_seconds",
                deadline_default=1800,
                notify_fn=lambda db, run, task: None,
                handlers=handlers,
                tick=tick_review,
                candidates=candidates,
                elements=trace_elements,
            )
            reviewed = True
    finally:
        try:
            # Stop tracking before Chrome is killed: a download that finished
            # before the end decision is still tracked (the join waits for an
            # in-flight track), nothing after it is.
            watcher.stop()
            # The CDP capture connection is torn down before the Chrome child
            # is killed (a disconnect against a live browser is clean); the
            # trace is written to the run's data dir as part of the close.
            capture.close()
            # The common run teardown clears the X11 clipboard after this
            # manual-specific cleanup, exactly once for manual and auto runs.
            # A normal end (resume/cancel/timeout) still has Chrome running:
            # kill it. A child exit (browser_closed) already reaped it, and a
            # shutdown signal propagating through the hold takes this path
            # before the run teardown reaps the display stack.
            _stop_manual_browser(proc)
        finally:
            _cancel_clipboard_clear()
            try:
                manual_egress.close()
            except Exception:
                pass
            proxy.close()

    # Session end (every normal outcome: resume, cancel, the deadline
    # timeout, and the browser close): the trace was written above, and a
    # trace that holds a download event trains the recipe proposal into
    # the run's data dir for review (3e).
    _manual_train_proposal(run_id, task["service"], start_url)

    rows = db.list_downloads(run_id=run_id)
    files = [row["filename"] for row in rows if row["duplicate_of_id"] is None]
    if outcome == "cancel":
        return files, True, "cancel", False
    if outcome == "timeout":
        if reviewed:
            return files, False, None, not rows
        return files, True, "timeout", False
    # resume or browser_closed: the run completed from the runner's view.
    # A resume with zero downloads is the user-confirmed empty portal
    # (proved_empty); a browser close without downloads is ambiguous
    # (run_result maps it to needs_attention).
    pause_outcome = None if outcome == "resume" else outcome
    empty_proven = outcome == "resume" and not rows
    return files, False, pause_outcome, empty_proven


def _launch_browser(ctx, p):
    proxy = egress.EgressProxy()
    ctx.egress_proxy = proxy
    try:
        _launch_browser_context(ctx, p, proxy)
    except Exception:
        proxy.close()
        ctx.egress_proxy = None
        raise


def _close_browser_egress(ctx):
    proxy = getattr(ctx, "egress_proxy", None)
    if proxy is not None:
        proxy.close()
        ctx.egress_proxy = None


def _launch_browser_context(ctx, p, proxy):
    """Launch the persistent per-task browser context (headful on the run's
    allocated display, C6) and open the run's page.

    The German locale/timezone keep the browser consistent with the (German)
    service portals. ``BC_BROWSER_CHANNEL`` optionally selects an installed
    browser binary (e.g. Google Chrome) over the bundled Chromium build."""
    profile_dir = config.profile_dir_for(ctx.task["service"], ctx.task["user"])
    _ensure_pdf_preference(profile_dir)
    _clear_stale_history(profile_dir)
    _clear_stale_singleton(profile_dir)
    screen_w, screen_h = display.xvfb_default_size()
    ctx.context = p.chromium.launch_persistent_context(
        user_data_dir=str(profile_dir),
        headless=False,
        chromium_sandbox=True,
        channel=config.browser_channel(),
        locale="de-DE",
        timezone_id="Europe/Berlin",
        permissions=[],
        # Without this, Playwright imposes its default 1280x720 viewport and
        # resizes the OS window to fit it (~1288x851), leaving a black
        # desktop band below the browser in the noVNC view. no_viewport lets
        # the --window-size window define the viewport, matching the manual
        # session's full-screen window.
        no_viewport=True,
        # --lang keeps the HTTP Accept-Language header consistent with the
        # de-DE context locale (Playwright sets the locale via CDP only).
        # --disable-blink-features=AutomationControlled flips
        # navigator.webdriver from Playwright's CDP default (true) to false:
        # Cloudflare-managed-challenge portals (e.g. freenet) treat
        # webdriver=true as a hard automation signal and fail the Turnstile
        # widget even on a human tick, whereas a real browser (any platform)
        # auto-passes. The persistent per-user profile is driven on the
        # user's behalf and must present as a normal user session, not a
        # webdriver.
        args=[
            "--lang=de-DE",
            "--disable-blink-features=AutomationControlled",
            # Fill the run's Xvfb screen exactly (no X desktop margin):
            # the noVNC view of the auto run shows the browser
            # edge-to-edge, like the manual session.
            f"--window-size={screen_w},{screen_h}",
            "--window-position=0,0",
        "--disable-features=Translate",
        "--disable-save-password-bubble",
            *config.chromium_args(),
            *egress.chrome_proxy_args(proxy),
        ],
    )
    ctx.context.clear_permissions()
    egress.install_context_egress(ctx.context, proxy.policy)
    ctx.page = ctx.context.new_page()
    ctx.bcs.page = ctx.page  # the step loop dispatches methods on bcs.page


def transform_step_to_json(step):
    """Transforms a step object into JSON with locators and actions.

    Module-level (used by the step loop and by the pause context, which
    needs the failing step's locator-action JSON)."""
    if not isinstance(step, dict) or "methods" not in step:
        raise ValueError("Invalid step format: Expected a dictionary with a 'methods' key.")

    transformed_step = {
        "description": step.get("description", ""),
        "locators": [],
        "actions": []
    }

    for method_entry in step["methods"]:
        method_name = method_entry.get("method")
        arguments = method_entry.get("arguments", [])

        if not method_name:
            continue  # Skip invalid methods

        # Categorize as locator or action (just a simple heuristic based on action names)
        if method_name in [
            "click", "fill", "select_option", "expect_download", "goto", "close",
            "content_frame", "first", "click_until_absent", "download_all",
            "replacement_calendar", "bourse_direct", "bind_invoice_keys", "download_filtered_rows",
            "download_dialog_rows", "download_documents",
        ]:
            transformed_step["actions"] = transformed_step.get("actions", [])
            transformed_step["actions"].append({
                "action": method_name,
                "arguments": {k: v for arg in arguments for k, v in arg.items()}
            })
        else:  # all other methods are considered locators
            transformed_step["locators"] = transformed_step.get("locators", [])
            transformed_step["locators"].append({
                "locator": method_name,
                "arguments": {k: v for arg in arguments for k, v in arg.items()}
            })

    return json.dumps(transformed_step, separators=(",", ":"))


def process_argument(arg, bcs):
    """Expand original argument values; credentials remain opaque data."""
    credentials = {key[2:-2]: lambda resolver=resolver: resolver(bcs)
                   for key, resolver in VARIABLE_MAP.items()}
    return expand_argument(arg, credentials, getattr(bcs, "date_context", None))


def _document_fatal_message(method_name, error):
    if method_name != "download_documents":
        return None
    from .documents import CandidatesBelowMinimum, DateParseError

    if isinstance(error, DateParseError):
        return (f"date_parse_failed: download_documents fields.date "
                f"row {error.row_index}")
    if isinstance(error, CandidatesBelowMinimum):
        return (f"candidates_below_minimum: download_documents "
                f"observed {error.observed} minimum {error.minimum}")
    return None


def _process_step(bcs, step, collection_actions=None):
    """Process a step by executing its method chain (legacy ``process_step``).

    Returns the step's PageState. A graceful step records its failure on the
    PageState and returns; a non-graceful step raises StepAbortError."""

    if not isinstance(step, dict) or "methods" not in step:
        raise ValueError("Invalid step format: Expected a dictionary with a 'methods' key.")

    step_number = step.get("step", 0)
    logger.info(f"Processing Step {step_number}")
    step_results = {}
    previous_result = bcs.page  # Starting object.

    page_state = PageState(bcs.service, step_number, bcs.page)
    page_state.set_locator_action(transform_step_to_json(step))

    # A step is "graceful" when its failure must not abort the run:
    # the error is recorded (log + DB) and the run continues with the next step.
    graceful = bool(step.get("graceful", False))
    methods = step["methods"]
    try:
        collection.validate_collection_chain(methods)
    except collection.CollectionError as e:
        page_state.set_error({"error": [str(e)]})
        raise StepAbortError(f"Step {step_number} failed: {e}", page_state)

    if graceful and any(
        isinstance(entry, dict)
        and entry.get("method") in _COLLECTION_METHODS
        for entry in methods
    ):
        message = "bounded collection actions cannot be graceful"
        page_state.set_error({"error": [message]})
        raise StepAbortError(f"Step {step_number} failed: {message}", page_state)

    def fail_step(error_entry, abort_class=StepAbortError):
        """Record a step failure; continue when graceful, otherwise abort the run."""
        step_results.setdefault("error", []).append(error_entry)
        page_state.set_error(step_results)
        if graceful:
            logger.warning(f"Step {step_number} failed (graceful, run continues): {error_entry}")
        else:
            raise abort_class(f"Step {step_number} failed: {error_entry}", page_state)

    for method_index, method_entry in enumerate(methods):
        method_name = method_entry.get("method")
        arguments = method_entry.get("arguments", [])

        if not method_name:
            fail_step(failure_record(None, category="other"))
            break  # Stop the method chain (graceful failure).

        # Special handling for "expect_download".
        if method_name == "expect_download":
            if "steps" in step and step["steps"]:
                page_state.set_error(step_results)
            else:
                page_state.set_error({
                    "error": [failure_record("expect_download", category="download")]
                })
            break
        elif method_name in _COLLECTION_METHODS:
            try:
                collection.validate_terminal_action(
                    methods, method_index, method_name
                )
                validate_credential_arguments(method_name, arguments)
                if method_name in {
                        "download_filtered_rows", "download_dialog_rows", "download_documents"}:
                    processed_args = arguments
                else:
                    processed_args = [process_argument(arg, bcs) for arg in arguments]
                if previous_result is bcs.page and method_name not in (
                        'bourse_direct', 'bind_invoice_keys', 'download_filtered_rows',
                        'download_dialog_rows', 'download_documents'):
                    raise ValueError(
                        f"{method_name} requires a locator prefix"
                    )
                if (len(processed_args) != 1
                        or not isinstance(processed_args[0], dict)):
                    raise ValueError(
                        f"{method_name} requires one options object"
                    )
                if collection_actions is None:
                    raise RuntimeError(
                        f"{method_name} is unavailable in this runner"
                    )
                collection_actions[method_name](
                    previous_result, processed_args[0]
                )
            except RunInterrupted:
                raise
            except Exception as e:
                fatal_message = _document_fatal_message(method_name, e)
                if fatal_message is not None:
                    fail_step(
                        {"method": method_name, "message": fatal_message},
                        abort_class=_FatalCollectionAbort)
                fail_step({"method": method_name, "message": str(e)})
            else:
                page_state.set_error(step_results)
            break
        # Standard handling of methods
        else:
            if (method_name not in recipe_safety.SAFETY_METHOD_ALLOWLIST
                    and method_name not in recipe_safety.RESERVED_METHODS):
                # R1 safety contract (layer 3): a recipe that bypassed the
                # validation gate is refused at dispatch, before any Playwright
                # attribute is resolved. Reserved methods keep their own
                # contracts and pass through.
                fail_step({
                    "method": method_name,
                    "message": (f"method '{method_name}' is not in the "
                                "safety allowlist (refused at dispatch)"),
                })
                break
            try:
                credential_names = validate_credential_arguments(
                    method_name, arguments)
                if credential_names and method_name == 'press' and previous_result is bcs.page:
                    raise ValueError(
                        'credential input refused: OTP press requires a frame or locator target')
                if (credential_names and method_name in {'fill', 'press'}
                        and (hasattr(bcs, 'credential_uris')
                             or getattr(bcs, 'vault_item_id', None))):
                    recipe_safety.ensure_credential_target(
                        previous_result, getattr(bcs, 'credential_uris', ()), bcs.page)
                processed_args = [process_argument(arg, bcs) for arg in arguments]
                if method_name == 'select_option':
                    recipe_safety.check_select_option(processed_args)
                if method_name == 'goto':
                    for argument in processed_args:
                        if isinstance(argument, dict) and 'url' in argument:
                            recipe_safety.validate_goto_url(
                                argument['url'],
                                f'service {bcs.service}, step {step_number}, method goto')
                method_executor = getattr(previous_result, method_name, None)
                if method_executor is None and method_name == "get_by_id":
                    kwargs = {}
                    for d in processed_args:
                        if isinstance(d, dict):
                            kwargs.update(d)
                    id_val = kwargs.get("id")
                    if not isinstance(id_val, str) or not id_val:
                        raise ValueError("get_by_id requires a non-empty string id")
                    escaped = id_val.replace("\\", "\\\\").replace("'", "\\'")
                    previous_result = previous_result.locator(f"[id='{escaped}']")
                    page_state.set_error(step_results)
                    continue
                if method_executor is None:
                    raise AttributeError(f"Method '{method_name}' not found on {type(previous_result).__name__}.")
                if callable(method_executor):
                    if processed_args and all(isinstance(arg, dict) for arg in processed_args):
                        kwargs = {}
                        for d in processed_args:
                            kwargs.update(d)
                        result = method_executor(**kwargs)          # Call the method with keyword arguments.
                    else:
                        result = method_executor(*processed_args)   # Call the method with positional arguments.
                    previous_result = result if result is not None else previous_result
                else:
                    if processed_args:
                        raise TypeError(f"Attribute '{method_name}' is not callable but arguments were provided: {processed_args}")
                    previous_result = method_executor               # Get the value of a property.
            except RunInterrupted:
                raise  # a shutdown signal is not a step failure to retry
            except Exception as e:
                fail_step(failure_record(method_name, e))
                break  # Stop the method chain (graceful failure).
            else:
                page_state.set_error(step_results)

    return page_state


def _accepts_keyword(action, keyword):
    target = getattr(action, "side_effect", None) or action
    try:
        parameters = inspect.signature(target).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(
        parameter.name == keyword
        or parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def _collection_actions(ctx, step=None):
    """Runner adapters for the shared bounded collection actions."""

    if getattr(ctx, "collection_evidence", None) is None:
        ctx.collection_evidence = []
    collection_filenames = getattr(ctx, "collection_filenames", None)
    if collection_filenames is None:
        collection_filenames = set()
        ctx.collection_filenames = collection_filenames
    collection_filenames.update(
        entry["suggested_filename"]
        for entry in getattr(ctx, "files_downloaded", ())
        if entry.get("result") == "success"
    )
    completed_by_step = getattr(ctx, "collection_completed_keys", None)
    if completed_by_step is None:
        completed_by_step = {}
        ctx.collection_completed_keys = completed_by_step
    completed_keys = completed_by_step.setdefault(id(step), set())
    if getattr(ctx, "collection_actions_ran", None) is None:
        ctx.collection_actions_ran = 0
    if getattr(ctx, "collection_actions_proven", None) is None:
        ctx.collection_actions_proven = 0

    def paginate(locator, options):
        return collection.click_until_absent(
            ctx.page, locator, options,
            root=collection.collection_root(
                ctx.page, (step or {}).get("methods") or []))

    step_identity = step.get("notice_identity") if step else None

    def save_download(download, *, source_key=None, identity=step_identity,
                      allow_repeated_filenames=False):
        filename = str(download.suggested_filename)
        if filename in collection_filenames and identity is None and not allow_repeated_filenames:
            raise collection.CollectionError(
                "collection produced a duplicate suggested filename"
            )
        identity_kwargs = {"identity": identity} if identity is not None else {}
        key_kwargs = {"source_key": source_key} if source_key is not None else {}
        record = downloads.track_download(
            download, ctx.run_id, ctx.task, ctx.db, **identity_kwargs, **key_kwargs
        )
        collection_filenames.add(filename)
        ctx.files_downloaded.append({
            "url": record["url"],
            "suggested_filename": record["filename"],
            "result": "success",
        })
        return record

    def record_evidence(snapshot):
        ctx.collection_evidence.append(snapshot)

    def download(locator, options):
        # Empty-proof accounting (C4, issue #24): count the call before the
        # action so a raised (graceful-failed) action counts as ran, never
        # proven; only a completed empty result under allow_empty proves the
        # listing empty.
        ctx.collection_actions_ran += 1
        incremental = isinstance(options, dict) and options.get("incremental") is True
        if incremental:
            prefix = collection.source_key(options.get("key_attribute"), "")
            completed_keys.update(
                key[len(prefix):] for key in ctx.db.known_source_keys(ctx.task["id"])
                if key.startswith(prefix))
        evidence_kwargs = (
            {"evidence_callback": record_evidence}
            if _accepts_keyword(collection.download_all, "evidence_callback") else {}
        )
        records = collection.download_all(
            ctx.page,
            ctx.context,
            locator,
            save_download,
            options,
            completed_keys=completed_keys,
            keyed_save=True,
            **evidence_kwargs,
        )
        if (not records and isinstance(options, dict)
                and options.get("allow_empty") is True):
            ctx.collection_actions_proven += 1
        if incremental and not records:
            ctx.all_items_known = True
            logger.info("Incremental collection succeeded: all items known")
        return records

    def replacement_calendar(root, options):
        from .calendar import collect_calendar

        calendar_progress = getattr(ctx, "calendar_completed_keys", None)
        if calendar_progress is None:
            calendar_progress = {}
            ctx.calendar_completed_keys = calendar_progress
        return collect_calendar(
            ctx.page, ctx.context, root, save_download, options,
            dates=getattr(getattr(ctx, "bcs", None), "date_context", None),
            completed_by_month=calendar_progress.setdefault(id(step), {}),
        )

    def bind_invoice_keys(_root, options):
        # Standalone step (no locator prefix): _root is the page itself and
        # unused; the shared action resolves its own locator on ctx.page.
        return collection.bind_invoice_keys(ctx.page, options)

    def download_filtered_rows(_root, options):
        from .filtered_rows import collect_filtered_rows

        ctx.collection_actions_ran += 1
        prefix = collection.source_key(collection.DEFAULT_BIND_KEY_ATTRIBUTE, "")
        known = {
            key[len(prefix):] for key in ctx.db.known_source_keys(ctx.task["id"])
            if key.startswith(prefix)
        }
        evidence_kwargs = (
            {"evidence_callback": record_evidence}
            if _accepts_keyword(collect_filtered_rows, "evidence_callback") else {}
        )
        records = collect_filtered_rows(
            ctx.page, ctx.context, save_download, options, known,
            **evidence_kwargs,
        )
        if not records:
            ctx.all_items_known = True
        return records

    def download_documents(_root, options):
        from .documents import collect_documents

        def record_document_evidence(evidence):
            if isinstance(evidence, dict) and "date_order" in evidence:
                record_evidence(evidence)
            else:
                record_evidence({"date_order": evidence})

        ctx.collection_actions_ran += 1
        prefix = collection.source_key(collection.DEFAULT_BIND_KEY_ATTRIBUTE, "")
        known = {
            key[len(prefix):] for key in ctx.db.known_source_keys(ctx.task["id"])
            if key.startswith(prefix)
        }
        evidence_kwargs = (
            {"evidence_callback": record_document_evidence}
            if _accepts_keyword(collect_documents, "evidence_callback") else {}
        )
        records = collect_documents(
            ctx.page, ctx.context, save_download, options, known,
            **evidence_kwargs,
        )
        if not records:
            ctx.all_items_known = True
        return records

    def bourse_direct(_root, options):
        from .bourse_direct_boundary import collect

        if not getattr(ctx, 'native_login_proven', False):
            raise collection.CollectionError('adapter requires native final-session proof')
        return collect(ctx, getattr(ctx, 'bourse_direct_candidate', None), options, save_download)

    def download_dialog_rows(_root, options):
        from .dialog_rows import collect_dialog_rows

        def save_dialog_download(document, *, source_key):
            return save_download(
                document, source_key=source_key, identity=None,
                allow_repeated_filenames=options.get("allow_repeated_filenames", False),
            )

        ctx.collection_actions_ran += 1
        evidence_kwargs = (
            {"evidence_callback": record_evidence}
            if _accepts_keyword(collect_dialog_rows, "evidence_callback") else {}
        )
        records = collect_dialog_rows(
            ctx.page, ctx.context, save_dialog_download, options,
            ctx.db.known_source_keys(ctx.task["id"]),
            **evidence_kwargs,
        )
        if not records:
            ctx.all_items_known = True
        return records

    return {
        "bind_invoice_keys": bind_invoice_keys,
        "bourse_direct": bourse_direct,
        "click_until_absent": paginate,
        "download_all": download,
        "download_dialog_rows": download_dialog_rows,
        "download_documents": download_documents,
        "download_filtered_rows": download_filtered_rows,
        "replacement_calendar": replacement_calendar,
    }


def check_parameter_in_json(json_str, param_dict):
    """Checks if a given key-value pair exists in the JSON structure."""
    try:
        data = json.loads(json_str)  # Parse JSON string into a dictionary

        # Extract key-value pair from the parameter dictionary
        param_key, param_value = next(iter(param_dict.items()))

        # Recursively search for the key-value pair
        def recursive_search(obj):
            if isinstance(obj, dict):
                if param_key in obj and obj[param_key] == param_value:
                    return True
                return any(recursive_search(value) for value in obj.values())
            elif isinstance(obj, list):
                return any(recursive_search(item) for item in obj)
            return False

        return recursive_search(data)

    except json.JSONDecodeError:
        return False  # Return False if the JSON string is invalid


def _debug_wait(ctx, step):
    """Debug pause before a step: wait on stdin with the step as prompt.
    A closed stdin (EOF) logs once and continues without pausing."""
    if not ctx.debug:
        return
    prompt = (f"Step {step.get('step', 0)}: {step.get('description', '')} "
              "[press Enter to continue]")
    try:
        input(prompt)
    except EOFError:
        if not ctx.eof_noticed:
            logger.info("Debug wait: stdin closed; continuing without pausing.")
            ctx.eof_noticed = True


def _record_step(ctx, state, step, parent_step=None):
    """Record the one PageStatus row of a step (its final outcome) plus a step
    screenshot; a screenshot failure never aborts the run.

    Top-level steps take ``step_{n}.png``; nested steps (inside an
    expect_download window) take ``step_{parent}_{n}.png`` so two nested
    steps numbered 1 never overwrite each other or a top-level screenshot."""
    screenshot_path = None
    try:
        target_dir = config.RUN_DIR / str(ctx.run_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        if parent_step is not None:
            name = f"step_{parent_step}_{step.get('step', 0)}"
        else:
            name = f"step_{step.get('step', 0)}"
        path = target_dir / f"{name}.png"
        ctx.page.screenshot(path=str(path))
        screenshot_path = str(path)
    except RunInterrupted:
        raise  # a shutdown signal is not a screenshot failure to degrade around
    except Exception as e:
        logger.warning("Step %s screenshot failed (run continues): %s",
                       step.get("step", 0), failure_record("screenshot", e))
    ctx.db.insert_page_status(
        ctx.run_id,
        state.step_number,
        locator_action=state.locator_action,
        interactive_elements=state.interactive_elements,
        screenshot_path=screenshot_path,
        error=state.error_status,
    )


def _execute_step(ctx, step, parent_step=None, single_attempt=False):
    """Execute one step (top-level or nested) with its attempt budget.

    Records exactly one PageStatus row for the step (its final outcome).
    Raises StepAbortError when a non-graceful step exhausts its attempts."""
    graceful = bool(step.get("graceful", False))
    collection_methods = _collection_methods_in(step)
    if parent_step is not None and collection_methods:
        raise StepAbortError(
            "bounded collection actions cannot be nested under "
            "expect_download or in login phases"
        )
    attempts = 1 if single_attempt or collection_methods else step_attempts(graceful)
    step_number = step.get("step", 0)

    _debug_wait(ctx, step)

    state = None
    for attempt in range(1, attempts + 1):
        try:
            state = _process_step(
                ctx.bcs, step, collection_actions=_collection_actions(ctx, step)
            )
        except StepAbortError as e:
            if attempt < attempts:
                logger.warning(f"Step {step_number} failed "
                               f"(attempt {attempt}/{attempts}, retrying): {e}")
                continue
            if e.page_state is not None:
                _record_step(ctx, e.page_state, step, parent_step)
            raise
        # Returned: a clean success or a recorded graceful failure. Graceful
        # steps are single-attempt - never retried.
        break

    if state is not None:
        _record_step(ctx, state, step, parent_step)
    return state


def _step_prompt(step, what):
    """Human-readable pause prompt generated from the step description."""
    step_number = step.get("step", 0)
    description = step.get("description", "") or "(no description)"
    return f"Step {step_number}: {description} - {what}"


def _wait_user_method(step):
    """The ``wait_user`` method entry of a step (C5.5), or None when the
    step has no wait_user (the normal step path)."""
    for method_entry in step.get("methods", []):
        if isinstance(method_entry, dict) and method_entry.get("method") == "wait_user":
            return method_entry
    return None


def _wait_user_args(step, method):
    """(prompt, until) of a wait_user method entry.

    The prompt falls back to the generated step prompt (a wait_user without
    an explicit prompt still pauses with something the operator can act on);
    until defaults to None (complete immediately on resume)."""
    prompt = None
    until = None
    for arg in method.get("arguments", []) or []:
        if isinstance(arg, dict):
            if "prompt" in arg:
                prompt = arg["prompt"]
            if "until" in arg:
                until = arg["until"]
    if prompt is None:
        prompt = _step_prompt(step, "waiting for the operator")
    return prompt, until


def _locator_for(page, until):
    """Build a locator with the same C3 mapping used at validation time."""
    name, kwargs = locator_arguments(until)
    return getattr(page, name)(**kwargs)


def _failing_locator_candidate(step):
    """The last probeable locator in a step's locator prefix.

    Returns a ``{"locatorType", "arguments"}`` candidate for the last
    ``get_by_*`` or ``locator`` method before the first chain-ending method,
    or ``None`` when the prefix has no probeable locator.
    """
    prefix_len = _locator_prefix_len(step)
    for entry in (step.get("methods") or [])[:prefix_len]:
        if not isinstance(entry, dict):
            continue
        method = entry.get("method")
        if method not in _GET_BY_TYPES and method != "locator":
            continue
        arguments = {
            key: value
            for arg in entry.get("arguments", []) or []
            if isinstance(arg, dict)
            for key, value in arg.items()
        }
        return {"locatorType": method, "arguments": arguments}
    return None


def _execute_wait_user_step(ctx, step, method):
    """C5.5: a wait_user step pauses before execution (reason=wait_user) and
    completes on resume - it is consumed, not re-executed (decision 19: a
    consumed CAPTCHA code cannot be re-entered). With an ``until`` locator
    the step completes only once the locator is visible, bounded by the pause
    deadline; a missed deadline re-pauses with the same prompt. Cancel and
    timeout abort the run with their terminal outcome."""
    validate_credential_arguments('wait_user', method.get('arguments', []))
    prompt, until = _wait_user_args(step, method)
    bcs = getattr(ctx, "bcs", None)
    # Pause prompts are retained in Run/notifications. Expand dates while
    # keeping credential tokens literal, as in the existing pause flow.
    prompt = expand_argument(prompt, None, getattr(bcs, "date_context", None))
    until = process_argument(until, bcs)
    try:
        until_locator = None if until is None else _locator_for(ctx.page, until)
    except ValueError as e:
        raise StepAbortError(
            f"Step {step.get('step', 0)} has an invalid wait_user 'until': {e}")
    while True:
        outcome = pause_loop(ctx, "wait_user", prompt,
                              transform_step_to_json(step), None,
                              step.get("step", 0))
        if outcome != "resume":
            raise PauseOutcomeAbort(outcome)
        if until_locator is None:
            break
        # The until check is bounded by the (fresh) pause deadline of the
        # pause that was just resumed.
        remaining_ms = max(
            (ctx.last_pause_deadline - datetime.now()).total_seconds() * 1000, 0)
        try:
            until_locator.wait_for(state="visible", timeout=remaining_ms)
        except PlaywrightTimeoutError:
            continue  # deadline exceeded: re-pause with the same prompt
        break
    state = PageState(ctx.bcs.service, step.get("step", 0), ctx.page)
    state.set_locator_action(transform_step_to_json(step))
    state.set_error({})  # completed: no error, like a clean step success
    _record_step(ctx, state, step)
    return state


def _reload_step(ctx, service_name, step_number):
    """Re-read the recipe file and return the freshly parsed step.

    Resolves the same recipe path as at run start, loads the file with the
    full validation gate, and finds the service by ``serviceName`` and the
    step by its ``step`` number. Returns the step dict, or ``None`` (warning
    log) when the file is missing/unreadable/invalid, the service block is
    gone, or the step number is absent: a failed reload must never abort or
    re-pause the run (the caller falls back to the in-memory step)."""
    path = config.resolve_recipe_path(ctx.task["recipe_file"], ctx.task["service"])
    ok, error, _text, recipe = load_recipe(path)
    if not ok:
        logger.warning(
            "Recipe reload for service %s step %s failed (%s); "
            "falling back to the in-memory step",
            service_name, step_number, error)
        return None
    for service in recipe.get("services") or []:
        if service.get("serviceName") != service_name:
            continue
        for candidate in service.get("steps") or []:
            if candidate.get("step") == step_number:
                return candidate
    logger.warning(
        "Recipe reload for service %s step %s found no matching step; "
        "falling back to the in-memory step", service_name, step_number)
    return None


def _reload_service_steps(ctx, service_name):
    """Re-read the recipe file and return the freshly parsed sorted steps
    list for ``service_name``, or ``None`` on failure."""
    task = getattr(ctx, "task", None)
    if not task:
        return None
    path = config.resolve_recipe_path(task["recipe_file"], task["service"])
    ok, error, _text, recipe = load_recipe(path)
    if not ok:
        logger.warning(
            "Recipe reload for service %s failed (%s); "
            "keeping in-memory steps",
            service_name, error)
        return None
    for service in recipe.get("services") or []:
        if service.get("serviceName") == service_name:
            return sorted(service.get("steps", []), key=lambda x: x.get("step", 0))
    return None


def _verified_step(ctx, service_name, step_number):
    verified = getattr(ctx, "_verified_resume", None)
    if verified is None:
        return None
    for service in verified["document"].get("services") or []:
        if service.get("serviceName") != service_name:
            continue
        for candidate in service.get("steps") or []:
            if candidate.get("step") == step_number:
                return copy.deepcopy(candidate)
    return None


def _verified_service_steps(ctx, service_name):
    verified = getattr(ctx, "_verified_resume", None)
    if verified is None:
        return None
    for service in verified["document"].get("services") or []:
        if service.get("serviceName") == service_name:
            steps = sorted(service.get("steps") or [],
                           key=lambda item: item.get("step", 0))
            return copy.deepcopy(steps)
    return None


def _resume_step(ctx, service_name, step_number):
    if getattr(ctx, "_verified_resume", None) is not None:
        return _verified_step(ctx, service_name, step_number)
    return _reload_step(ctx, service_name, step_number)


def _execute_step_with_pause(ctx, step, service_name):
    """Execute one top-level step under the C5 pause loop.

    A non-graceful step that exhausts its attempts (StepAbortError) pauses
    the run (reason=step_failed): a resume re-executes the step from the
    beginning with a fresh attempt budget, after re-reading the recipe
    file, so a repair saved while paused is picked up; cancel and timeout
    abort the run with their terminal outcome. Graceful steps never pause
    (their failure is recorded and the run continues). Dialog invoice
    collection failures abort the run and require a separate run to retry."""
    while True:
        try:
            return _execute_step(ctx, step)
        except StepAbortError as e:
            if isinstance(e, _FatalCollectionAbort):
                raise
            # An uncertain invoice click may only be retried in a later run.
            if "download_dialog_rows" in _collection_methods_in(step):
                raise
            if e.page_state is not None:
                step_action_json = e.page_state.locator_action
                error = e.page_state.error_status
            else:
                step_action_json = transform_step_to_json(step)
                method = next((entry.get("method") for entry in step.get("methods", [])
                               if entry.get("method")), None)
                error = {"error": [failure_record(method, category="other")]}
            attempts = 1 if _collection_methods_in(step) else MAX_STEP_ATTEMPTS
            noun = "attempt" if attempts == 1 else "attempts"
            prompt = _step_prompt(step, f"failed after {attempts} {noun}. "
                                        "Fix the page (or repair the recipe), then resume.")
            candidate = _failing_locator_candidate(step)
            locator_probe = None if candidate is None else probe(ctx.page, candidate)
            ctx._pause_service_name = service_name
            outcome = pause_loop(ctx, "step_failed", prompt, step_action_json, error,
                                  step.get("step", 0), locator_probe=locator_probe)
            if outcome == "resume":
                ctx._pause_reloaded = True
                verified = getattr(ctx, "_verified_resume", None) is not None
                fresh = _resume_step(ctx, service_name, step.get("step", 0))
                if fresh is not None:
                    step = fresh
                elif verified:
                    raise StepAbortError("verified resume target is missing")
                continue
            raise PauseOutcomeAbort(outcome) from e


def _execute_login(ctx, step, service_name=None):
    """One durable transaction; each phase submits once, resume only verifies."""
    service_name = service_name or ctx.bcs.service
    for entry in step.get('methods', []):
        if entry.get('method') == 'login':
            validate_credential_arguments('login', entry.get('arguments', []))
    validate_credential_arguments(None, step.get('success'))

    def record_proof():
        if not ctx.db.login_succeeded(ctx.task["id"], ctx.run_id):
            raise StepAbortError("Another run owns the unresolved login attempt")
        ctx.native_login_proven = True
        return True

    def make_proven(for_step):
        options = login_options(for_step)
        locator = _locator_for(
            ctx.page, process_argument(options["success"], ctx.bcs))

        def proven(timeout):
            try:
                locator.wait_for(state="visible", timeout=timeout)
            except PlaywrightTimeoutError:
                return False
            return record_proof()

        return options, proven

    def execute_retry(for_step, parent_number):
        _execute_step(ctx, for_step, parent_step=parent_number,
                      single_attempt=True)

    options, proven = make_proven(step)
    locator = _locator_for(ctx.page, process_argument(options["success"], ctx.bcs))
    if proven(options["session_timeout_ms"]):
        return
    phases = options["phases"]
    markers = [_locator_for(ctx.page, process_argument(phase["success"], ctx.bcs))
               for phase in phases[:-1]]
    start = 0
    # Find the latest completed phase before dispatching any credentials.
    for index in range(len(phases) - 2, -1, -1):
        try:
            markers[index].wait_for(state="visible", timeout=options["session_timeout_ms"])
            start = index + 1
            break
        except PlaywrightTimeoutError:
            pass
    # After a submission, any later state may be the portal's next state.
    # Poll all markers within one deadline, with final authentication first.
    def next_phase(current, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + options["timeout_ms"] / 1000
        while True:
            if locator.is_visible():
                record_proof()
                return len(phases)
            for completed in range(len(markers) - 1, current - 1, -1):
                if markers[completed].is_visible():
                    return completed + 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PlaywrightTimeoutError("Login has no next-state proof")
            ctx.page.wait_for_timeout(min(50, remaining * 1000))

    reserved = False
    try:
        index = start
        while index < len(phases):
            phase = phases[index]
            for preparation in phase.get("steps", []):
                _execute_step(ctx, preparation, parent_step=step["step"], single_attempt=True)
            submit_deadline = None
            if getattr(ctx, "bourse_direct_candidate", None) is not None:
                submit_deadline = time.monotonic() + options["timeout_ms"] / 1000
            if submit_deadline is not None:
                remaining_ms = max(0, (submit_deadline - time.monotonic()) * 1000)
                pacing.wait_for_candidate(ctx, "login", remaining_ms)
                if time.monotonic() >= submit_deadline:
                    raise pacing.RequestPacingTimeout(
                        "Login request deadline expired before dispatch")
            if not reserved:
                if not ctx.db.reserve_login_attempt(ctx.task["id"], ctx.run_id,
                                                    options["max_failures"]):
                    from .notify import notify_login_locked
                    task = ctx.db.get_task(ctx.task["id"])
                    if task["login_locked"]:
                        notify_login_locked(ctx.db, task)
                    raise StepAbortError("Login attempt refused; check the task login block")
                reserved = True
            if submit_deadline is not None and time.monotonic() >= submit_deadline:
                raise pacing.RequestPacingTimeout(
                    "Login request deadline expired before dispatch")
            _execute_step(ctx, phase["submit"], parent_step=step["step"], single_attempt=True)
            index = next_phase(index, submit_deadline)
        return  # next_phase proved the final authenticated session.
    except RunInterrupted:
        raise
    except pacing.RequestPacingTimeout:
        if reserved:
            logger.warning("Login reservation expired before dispatch")
    except Exception as e:
        if not reserved:
            raise  # Preparation failed before any submission was reserved.
        # Never retry an uncertain phase, including a locator or DB error.
        logger.warning("Login submission has no success proof (%s)", type(e).__name__)
    if reserved and settle_attempt(ctx.db, ctx.task["id"], ctx.run_id):
        raise StepAbortError("Login attempt limit reached; task blocked")
    while True:
        ctx._pause_service_name = service_name
        ctx._login_proof_factory = make_proven
        ctx._login_retry_executor = execute_retry
        outcome = pause_loop(
            ctx, "login_failed",
            "Login not proven. Complete it manually, then resume to verify. "
            "Resume never submits again. Manual submissions are not counted.",
            None, "login_not_proven", step["step"])
        if outcome != "resume":
            raise PauseOutcomeAbort(outcome)
        verified = getattr(ctx, "_verified_login_resume", None)
        if verified is not None:
            ctx._verified_login_resume = None
            return
        if proven(options["timeout_ms"]):
            return


def _handle_download_with_pause(ctx, step, service_name):
    """The expect_download handler under the C5 pause loop
    (reason=download_failed); a resume retries the download, after
    re-reading the recipe file, so a repair saved while paused is picked
    up."""
    while True:
        try:
            _handle_download(ctx, step)
            return
        except StepAbortError as e:
            prompt = _step_prompt(step, "the download failed. "
                                       "Fix the page (or repair the recipe), then resume.")
            if e.page_state is not None:
                error = e.page_state.error_status
            else:
                error = {"error": [failure_record(
                    "expect_download", category="download")]}
            ctx._pause_service_name = service_name
            outcome = pause_loop(ctx, "download_failed", prompt,
                                  transform_step_to_json(step), error,
                                  step.get("step", 0))
            if outcome == "resume":
                ctx._pause_reloaded = True
                verified = getattr(ctx, "_verified_resume", None) is not None
                fresh = _resume_step(ctx, service_name, step.get("step", 0))
                if fresh is not None:
                    step = fresh
                elif verified:
                    raise StepAbortError("verified resume download target is missing")
                continue
            raise PauseOutcomeAbort(outcome) from e


def _handle_download(ctx, step):
    """Nested-step expect_download handling (legacy semantics) with download
    tracking: every downloaded file goes through downloads.track_download
    (sha256, per-task dedup, consumer hook)."""
    step_number = step.get("step", 0)
    graceful = bool(step.get("graceful", False))
    result_value = "success"
    record = None
    try:
        with ctx.page.expect_download() as download_info:
            for nested_step in sorted(step.get("steps", []), key=lambda x: x.get("step", 0)):
                _execute_step(ctx, nested_step, parent_step=step_number)
        download = download_info.value
        identity_kwargs = ({"identity": step["notice_identity"]}
                           if "notice_identity" in step else {})
        record = downloads.track_download(
            download, ctx.run_id, ctx.task, ctx.db, **identity_kwargs)
    except RunInterrupted:
        raise  # a shutdown signal is not a download error to pause on
    except StepAbortError:
        raise
    except Exception as e:
        category = failure_category("expect_download", e)
        result_value = f"failure: download ({category})"
        logger.warning("Download failed with %s", type(e).__name__)
    if record is None and result_value != "success":
        if graceful:
            logger.warning(f"Step {step_number} failed to download "
                           f"(graceful, run continues): {result_value}")
        else:
            raise StepAbortError(f"Step {step_number} failed to download: {result_value}")
    if record is not None:
        ctx.files_downloaded.append({
            "url": record["url"],
            "suggested_filename": record["filename"],
            "result": result_value,
        })


def _run_recipe(ctx, recipe):
    """Run the recipe's step loop in a headful persistent browser context.

    Returns (files_downloaded, aborted, pause_outcome); pause_outcome is
    None or the terminal outcome of a cancel/timeout pause (C5.4). Every
    started run leaves the browser closed, even on abort."""
    global MANUAL_PAUSE_REQUESTED
    files_downloaded = []
    aborted = False
    pause_outcome = None
    with sync_playwright() as p:
        try:
            _launch_browser(ctx, p)
        except RunInterrupted:
            raise  # a shutdown signal is not a launch failure to abort on
        except Exception as e:
            logger.error("Browser launch failed: %s", launch_failure_record(e))
            return files_downloaded, True, None
        try:
            services = recipe.get("services", [])
            for service in services:
                service_name = service.get("serviceName")
                logger.info(f"Processing Service: {service_name} for {ctx.bcs.usr}.")
                steps = sorted(service.get("steps", []), key=lambda x: x.get("step", 0))
                idx = 0
                while idx < len(steps):
                    step = steps[idx]
                    step_no = step.get("step", 0)
                    if MANUAL_PAUSE_REQUESTED:
                        # Manual pause request (SIGUSR1, the UI Pause
                        # button): pause at this step boundary, where the
                        # page is between steps. A resume continues with
                        # this step; a cancel or deadline timeout aborts
                        # the run with its terminal outcome.
                        MANUAL_PAUSE_REQUESTED = False
                        outcome = pause_loop(
                            ctx, "user_paused",
                            "Paused manually. Resume to continue at the "
                            "next step.", None, None, step.get("step"))
                        if outcome != "resume":
                            raise PauseOutcomeAbort(outcome)
                        fresh_steps = _reload_service_steps(ctx, service_name)
                        if fresh_steps is not None:
                            steps[idx:] = [
                                s for s in fresh_steps
                                if s.get("step", 0) >= step_no
                            ]
                            if idx >= len(steps):
                                break
                            step = steps[idx]
                            step_no = step.get("step", 0)
                    if is_login(step):
                        _execute_login(ctx, step, service_name=service_name)
                        idx += 1
                        continue
                    wait_method = _wait_user_method(step)
                    if wait_method is not None:
                        # C5.5: a wait_user step pauses before execution and
                        # completes on resume (consumed, not re-executed).
                        _execute_wait_user_step(ctx, step, wait_method)
                        idx += 1
                        continue
                    ctx._pause_reloaded = False
                    step_state = _execute_step_with_pause(ctx, step, service_name)
                    # Check if the step expects a download
                    if check_parameter_in_json(step_state.locator_action, {"action": "expect_download"}):
                        _handle_download_with_pause(ctx, step, service_name)
                    if getattr(ctx, "_pause_reloaded", False):
                        ctx._pause_reloaded = False
                        verified = getattr(ctx, "_verified_resume", None) is not None
                        if verified:
                            fresh_steps = _verified_service_steps(ctx, service_name)
                            ctx._verified_resume = None
                            if fresh_steps is None:
                                raise StepAbortError("verified resume service is missing")
                        else:
                            fresh_steps = _reload_service_steps(ctx, service_name)
                        if fresh_steps is not None:
                            steps[idx + 1:] = [
                                s for s in fresh_steps
                                if s.get("step", 0) > step_no
                            ]
                    idx += 1
        except PauseOutcomeAbort as e:
            aborted = True
            pause_outcome = e.outcome
            logger.error(f"Run aborted by pause outcome: {e.outcome}")
        except StepAbortError as e:
            aborted = True
            logger.error(f"Run aborted: {e}")
        except RunInterrupted:
            raise  # a shutdown signal ends the run interrupted, not failed
        except Exception as e:
            aborted = True
            logger.error("Unexpected recipe error: run aborted: %s", failure_record("run_recipe", e))
        finally:
            try:
                for closer in (ctx.page.close, ctx.context.close):
                    try:
                        closer()
                    except RunInterrupted:
                        raise  # a shutdown signal during the close still ends the run interrupted
                    except Exception:
                        pass
            finally:
                _close_browser_egress(ctx)
    files_downloaded = ctx.files_downloaded
    return files_downloaded, aborted, pause_outcome


def run_task(task_id: int, debug: bool = False, *, date_from=None,
             manual: bool = False, reset_profile: bool = False) -> int:
    """Serialize all runner entries, including direct CLI invocations.

    A process-held lock survives neither crash nor SIGKILL, and must never be
    unlinked (a new inode could allow another runner to pass the same lock).
    """
    config.load_env()
    config.ensure_dirs()
    lock_dir = config.DATA_DIR / "task-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / f"task-{int(task_id)}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("runner: task already has an active runner", file=sys.stderr)
            return 1
        run_kwargs = {}
        if date_from is not None:
            run_kwargs["date_from"] = date_from
        if manual:
            run_kwargs["manual"] = True
        if reset_profile:
            run_kwargs["reset_profile"] = True
        return _run_task(task_id, debug, **run_kwargs)


def _run_task(task_id: int, debug: bool = False, *, date_from=None,
              manual: bool = False, reset_profile: bool = False) -> int:
    """Execute one task run (sync Playwright step loop).

    Returns the process exit code: 0 on success, 1 on a run failure
    (display, vault preflight, recipe error, or step failure)."""
    config.load_env()
    _ensure_logging()
    _install_signal_handlers()
    global MANUAL_PAUSE_REQUESTED
    MANUAL_PAUSE_REQUESTED = False

    db = Database()
    try:
        task = db.get_task(task_id)
        if task is None:
            print(f"runner: task {task_id} not found", file=sys.stderr)
            return 1

        # Recover before display/vault/browser setup. Consumers remain in the
        # runner subprocess, never on the daemon/UI event loop.
        try:
            downloads.recover_downloads(db)
        except (OSError, ValueError, sqlite3.Error) as e:
            logger.error("Download recovery failed: %s", failure_record("download_recovery", e))
            return 1

        if task["login_locked"] or task["login_pending_run_id"] is not None:
            print("runner: task login is blocked or unresolved; no run started", file=sys.stderr)
            return 1

        # Manual task mode skips recipe resolution entirely: no recipe is
        # required (the operator drives the browser), so the recipe gate is
        # auto-only.
        is_manual = manual or task["mode"] == "manual"
        recipe = None
        recipe_sha256 = None
        if not is_manual:
            recipe_file = config.resolve_recipe_path(
                task["recipe_file"], task["service"])
            ok, error, _text, recipe = load_recipe(recipe_file)
            if not ok:
                print(f"runner: {error}", file=sys.stderr)
                return 1
            # Stamp the recipe content the run will execute (D3): the
            # content-strict commissioning key, compared by the lifecycle
            # states against the local file and the catalog pin.
            recipe_sha256 = recipe_file_sha256(recipe_file)
            try:
                validate_login_recipe(recipe)
            except ValueError as e:
                print(f"runner: invalid login contract: {e}", file=sys.stderr)
                return 1

        try:
            dates = DateContext.capture(task["date_window_days"], date_from)
        except ValueError as e:
            print(f"runner: invalid variable contract: {e}", file=sys.stderr)
            return 1
        if not is_manual:
            try:
                validate_variable_recipe(recipe, dates)
            except ValueError as e:
                print(f"runner: invalid variable contract: {e}", file=sys.stderr)
                return 1
            try:
                from .bourse_direct_boundary import prepare
                adapter_candidate = prepare(recipe)
            except ValueError as e:
                print(f"runner: invalid method contract: {e}", file=sys.stderr)
                return 1

        # C6: the runner owns the per-run display: claim a display from the
        # configured range before the Run row exists (the row records it),
        # start the Xvfb/x11vnc/websockify stack, and point DISPLAY at it
        # for the headful browser launch.
        try:
            display_number, websockify_port = display.allocate_display(db)
        except display.DisplayError as e:
            print(f"runner: cannot allocate a display for task {task_id}: {e}",
                  file=sys.stderr)
            return 1

        result = "failure"
        files = []
        completed = False
        pause_outcome = None
        rows = []
        empty_proven = False
        all_items_known = False
        # Provider configuration is scoped to each adapter operation; the
        # runner does not export provider-specific environment state.
        api_url = config.vault_settings(db)[0]
        children = None
        run_id = None
        ctx = None
        try:
            # The row records this process' pid so the orchestrator (C7.2)
            # can match the spawned subprocess to the row it created, and
            # the startup orphan cleanup (C7.4) can check whether the pid
            # is alive. It is created inside the release scope below so a
            # shutdown signal (C7.5) in any window after the display claim
            # still releases the display and finalizes the row.
            run_id = db.create_run(task_id, pid=os.getpid(),
                                   display=display_number,
                                   novnc_port=websockify_port,
                                   recipe_sha256=recipe_sha256)
            db.set_task_status(task_id, "running")
            try:
                children = _start_display_stack(db, run_id, display_number)
                # Point the headful browser at the display on whichever
                # transport Xvfb actually bound: the unix socket on a normal
                # host, the loopback TCP listener on WSL2/WSLg where the X
                # socket dir is not writable (display.x_display_ref_for).
                os.environ["DISPLAY"] = display.x_display_ref_for(display_number)
                if is_manual:
                    # Manual task mode: the user drives a plain browser on
                    # the display stack (session hold); the recipe path
                    # above never runs and no recipe is required.
                    files, aborted, pause_outcome, empty_proven = \
                        _run_manual_session(
                            task, db, run_id, display_number, debug, api_url,
                            reset_profile=reset_profile)
                    completed = not aborted
                    rows = db.list_downloads(run_id=run_id)
                    result = run_result(completed, rows, empty_proven,
                                        pause_outcome)
                else:
                    credentials = _preflight_for_run(task, db)
                    ctx = _RunContext(task, run_id, db, debug, credentials,
                                      api_url)
                    ctx.bcs.date_context = dates
                    ctx.bourse_direct_candidate = adapter_candidate
                    files, aborted, pause_outcome = _run_recipe(ctx, recipe)
                    completed = not aborted
                    rows = db.list_downloads(run_id=run_id)
                    # The empty proof holds when at least one collection action
                    # ran and every started download_all completed empty under
                    # allow_empty (0/0 - no actions - is no proof).
                    ran = ctx.collection_actions_ran
                    proven = ctx.collection_actions_proven
                    empty_proven = ran > 0 and ran == proven
                    all_items_known = ctx.all_items_known
                    result = run_result(
                        completed, rows, empty_proven, pause_outcome,
                        all_items_known=all_items_known,
                    )
            except RunInterrupted:
                # A shutdown signal (SIGTERM/SIGINT) reached the run: the
                # teardown below reaps the display stack and finalizes the
                # row with the interruption result.
                result = "interrupted"
                logger.warning(f"Task {task_id} run {run_id} interrupted by shutdown signal")
            except (CredentialProviderError, VaultAPIError, VaultTransportError) as e:
                # A credential-provider failure: one clear stderr line, distinct
                # from a step failure (which the step loop logs on stdout).
                print(f"runner: credential preflight failed for task {task_id}: {e}",
                      file=sys.stderr)
            except display.DisplayError as e:
                # A display-stack failure (binary missing, Xvfb refusing the
                # display): one clear stderr line, like a vault-preflight
                # failure.
                print(f"runner: display stack failed for task {task_id}: {e}",
                      file=sys.stderr)
            except Exception as e:
                logger.error("Task %s run %s aborted by an unexpected error: %s",
                             task_id, run_id, failure_record("run_task", e))
            finally:
                # The display stack is reaped and the row finalized with
                # the run, so a finished run never leaks the stack or
                # leaves the row open.
                if run_id is not None:
                    display.delete_rfb_auth(run_id)
                    _cancel_clipboard_clear()
                    if os.environ.get("DISPLAY"):
                        try:
                            _x11_clipboard(" ")
                        except RuntimeError as e:
                            logger.warning("run end: could not clear the X11 clipboard: %s", e)
                if children is not None:
                    display.stop_display_stack(children)
                if run_id is not None:
                    # An interrupted run may have committed download rows
                    # before the signal landed: refresh the committed rows
                    # at finalization so the outcome always reflects them.
                    rows = db.list_downloads(run_id=run_id)
                    # The run row always ends with a terminal result, even
                    # when the vault preflight or an unexpected error stopped
                    # the run before the step loop ran.
                    ended_at = now()
                    outcome = derive_outcome(
                        completed, rows, empty_proven,
                        all_items_known=all_items_known)
                    document, warnings, task_fields = _baseline_finalization(
                        db, task_id, ctx, outcome, ended_at)
                    db.finalize_run_baseline(
                        run_id, task_id, result=result, ended_at=ended_at,
                        collection_outcome=outcome,
                        date_from=dates.date_from.isoformat(),
                        evidence_document=document, warnings=warnings,
                        task_fields=task_fields)
                    settle_attempt(db, task_id, run_id)
                    # A finished run releases the task: a resumed run ends
                    # "running", a cancel or deadline timeout ends
                    # "waiting"; either way the task goes back to idle and
                    # the scheduler's row lock can claim it again.
                    db.release_task_run(task_id)
        finally:
            # The claim is released with the run, so a finished (or
            # interrupted) run never leaks a display - even when the
            # shutdown signal arrived before the Run row existed.
            display.release_display(display_number)
        if result == "success":
            if not files:
                logger.info(f"Task {task_id} run {run_id} succeeded: all items known.")
            else:
                logger.info(f"Task {task_id} run {run_id} finished with downloaded file(s) {files}.")
            return 0
        logger.error(f"Task {task_id} run {run_id} failed (result={result}, downloads={files}).")
        return 1
    except RunInterrupted:
        # Interrupted before the Run row existed (early pre-checks, or the
        # row creation itself): there is nothing to finalize; the display
        # release above already ran when the claim had happened, and the
        # orchestrator's no-row path releases the claim (C7.2).
        logger.warning(f"Task {task_id} interrupted before the run started")
        return 1
    finally:
        db.close()
