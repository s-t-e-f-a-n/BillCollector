# -*- coding: utf-8 -*-
"""ntfy push notifications for pause, login lock and daemon run outcomes.

Every pause pushes with a deep link to the session page
(``<UI_BASE_URL>/runs/<run_id>``) so the operator can act from a phone
without opening the dashboard first. Pushes are best-effort: a failed push
is logged and never affects the run.
"""

import logging
import os

import requests

logger = logging.getLogger(__name__)

NTFY_TIMEOUT = 10  # seconds


def _ntfy_host():
    return os.environ.get("NTFY_HOST", "https://ntfy.sh").rstrip("/")


def _post_ntfy(url, message, headers):
    token = os.environ.get("NTFY_TOKEN")
    if token:
        headers = {**headers, "Authorization": f"Bearer {token}"}
    return requests.post(
        url, data=message.encode("utf-8"), headers=headers, timeout=NTFY_TIMEOUT,
    )


def notify_login_locked(db, task, *, dispatch=None):
    """Best-effort block notification. Do not include portal errors or secrets."""
    topic = (db.get_setting("ntfy_topic") or "").strip()
    if not topic:
        return False
    base = (db.get_setting("ui_base_url") or "").strip().rstrip("/")
    message = (f"Task {task['id']} blocked after {task['login_failures']} "
               "unproven login attempts. Check credentials before clearing.")
    if base:
        message += f"\n{base}/tasks/{task['id']}"
    url = f"{_ntfy_host()}/{topic}"
    if dispatch is not None:
        return dispatch(_send_login_locked, url, message)
    return _send_login_locked(url, message)


def _send_login_locked(url, message):
    try:
        response = _post_ntfy(
            url, message,
            headers={"Title": "BillCollector: login blocked", "Priority": "4",
                     "Tags": "lock"},
        )
        return response.status_code == 200
    except requests.exceptions.RequestException as e:
        logger.warning("ntfy login block push failed: %s", type(e).__name__)
        return False


def notify_pause(db, run, task):
    """Push the pause banner with the session deep link. Returns True on success."""
    topic = (db.get_setting("ntfy_topic") or "").strip()
    if not topic:
        logger.info("No ntfy topic configured; skipping pause push.")
        return False
    base_url = (db.get_setting("ui_base_url") or "").strip().rstrip("/")
    deep_link = f"{base_url}/runs/{run['id']}" if base_url else f"/runs/{run['id']}"
    service_user = f"{task['service']} {task['user']}".strip()
    title = f"BillCollector: {service_user} needs attention"
    message = (run["pause_prompt"] or f"Run {run['id']} paused") + f"\n{deep_link}"
    try:
        response = _post_ntfy(
            f"{_ntfy_host()}/{topic}",
            message,
            headers={"Title": title, "Priority": "4", "Tags": "bell"},
        )
        if response.status_code == 200:
            logger.info(f"ntfy pause push sent (topic {topic}, run {run['id']}).")
            return True
        logger.warning(f"ntfy pause push failed: HTTP {response.status_code}")
    except requests.exceptions.RequestException as e:
        # The exception can include the URL (and topic); keep the class name only.
        logger.warning(f"ntfy pause push failed: {type(e).__name__}")
    return False


def notify_manual_ready(db, run, task):
    """Push the manual-session-ready banner with the session deep link.

    The manual session hold (manual task mode) is not an attention state:
    the operator is expected to act now, in noVNC, so the title says the
    session is live instead of "needs attention". Returns True on success."""
    topic = (db.get_setting("ntfy_topic") or "").strip()
    if not topic:
        logger.info("No ntfy topic configured; skipping manual session push.")
        return False
    base_url = (db.get_setting("ui_base_url") or "").strip().rstrip("/")
    deep_link = f"{base_url}/runs/{run['id']}" if base_url else f"/runs/{run['id']}"
    service_user = f"{task['service']} {task['user']}".strip()
    title = f"BillCollector: {service_user} session is live"
    message = (run["pause_prompt"] or f"Run {run['id']} manual session live") + f"\n{deep_link}"
    try:
        response = _post_ntfy(
            f"{_ntfy_host()}/{topic}",
            message,
            headers={"Title": title, "Priority": "4", "Tags": "bell"},
        )
        if response.status_code == 200:
            logger.info(f"ntfy manual session push sent (topic {topic}, run {run['id']}).")
            return True
        logger.warning(f"ntfy manual session push failed: HTTP {response.status_code}")
    except requests.exceptions.RequestException as e:
        logger.warning(f"ntfy manual session push failed: {type(e).__name__}")
    return False


_RUN_MESSAGES = {
    "success": "A collector run finished successfully.",
    "failure": "A collector run failed. Check the BillCollector dashboard.",
    "interrupted": "A collector run was interrupted. Check the BillCollector dashboard.",
    "needs_attention": "A collector run timed out waiting for attention. Check the BillCollector dashboard.",
}


def notify_run_result(db, result, *, outcome=None, date_from=None, dispatch=None):
    """Best-effort daemon outcome push with a fixed, account-free payload.

    Read Settings before dispatch: the worker receives only immutable strings,
    never the SQLite connection. Terminal results (including success, since
    the #24 agreement notified successful runs with their outcome) are
    pushed; cancelled runs stay silent. The collection outcome and the
    window start are appended when known.
    """
    try:
        message = _RUN_MESSAGES.get(result)
        if message is None:
            return False
        if outcome is not None:
            message += f" Outcome: {outcome}"
            if date_from is not None:
                message += f" (window from {date_from})"
        topic = (db.get_setting("ntfy_topic") or "").strip()
        if not topic:
            return False
        url = f"{_ntfy_host()}/{topic}"
        if dispatch is not None:
            return dispatch(_send_run_result, url, message, result)
        return _send_run_result(url, message, result)
    except Exception as e:
        # Settings/dispatch failures must not affect finalization either.
        logger.warning("ntfy run result push failed: %s", type(e).__name__)
        return False


def _send_run_result(url, message, result):
    if result == "success":
        title, priority, tag = "BillCollector: run succeeded", "3", "white_check_mark"
    else:
        title, priority, tag = "BillCollector: run needs attention", "4", "warning"
    try:
        response = _post_ntfy(
            url, message,
            headers={"Title": title, "Priority": priority, "Tags": tag},
        )
        if response.status_code == 200:
            return True
        logger.warning("ntfy run result push failed: HTTP %s", response.status_code)
    except Exception as e:
        # Exception text can contain the endpoint or topic. Never log it.
        logger.warning("ntfy run result push failed: %s", type(e).__name__)
    return False


def notify_delivery_failed(db, row, *, dispatch=None):
    """Best-effort push for a row's first failed delivery.

    The caller sends this only when the row's previous state was not already
    failed, so a retry of a failed row notifies no further. The attempt count
    in the message is the new count: the caller has already incremented the
    row. The task is looked up before dispatch so the worker receives only
    immutable strings, never the SQLite connection.
    """
    try:
        topic = (db.get_setting("ntfy_topic") or "").strip()
        if not topic:
            return False
        old_attempts = row["delivery_attempts"] if "delivery_attempts" in row else None
        attempt = (old_attempts or 0) + 1
        task = db.get_task(row["task_id"])
        if task is not None:
            service_user = f"{task['service']} {task['user']}".strip()
            message = f"delivery failed: {service_user} {row['filename']} (attempt {attempt})"
        else:
            message = f"delivery failed: {row['filename']} (attempt {attempt})"
        url = f"{_ntfy_host()}/{topic}"
        if dispatch is not None:
            return dispatch(_send_delivery_failed, url, message)
        return _send_delivery_failed(url, message)
    except Exception as e:
        # Settings/dispatch failures must not affect delivery either.
        logger.warning("ntfy delivery push failed: %s", type(e).__name__)
        return False


def _send_delivery_failed(url, message):
    try:
        response = _post_ntfy(
            url, message,
            headers={"Title": "BillCollector: delivery failed", "Priority": "4",
                     "Tags": "warning"},
        )
        if response.status_code == 200:
            return True
        logger.warning("ntfy delivery push failed: HTTP %s", response.status_code)
    except Exception as e:
        # Exception text can contain the endpoint or topic. Never log it.
        logger.warning("ntfy delivery push failed: %s", type(e).__name__)
    return False
