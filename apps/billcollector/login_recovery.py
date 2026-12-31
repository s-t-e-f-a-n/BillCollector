import copy
import hashlib
import time
from pathlib import Path

from . import config, login, pacing, recipes
from .interrupt import RunInterrupted
from .notify import notify_login_locked


def task_value(task, key, default=None):
    if hasattr(task, "get"):
        return task.get(key, default)
    try:
        return task[key]
    except (KeyError, IndexError):
        return default


class RetryError(ValueError):
    def __init__(self, message, *, retry_used=True, outcome=None):
        super().__init__(message)
        self.retry_used = retry_used
        self.outcome = outcome


class LoginBlocked(RetryError):
    def __init__(self, message):
        super().__init__(message, retry_used=True, outcome="login_blocked")


def _load_snapshot(ctx, expected_recipe_sha256):
    if (not isinstance(expected_recipe_sha256, str)
            or len(expected_recipe_sha256) != 64
            or any(char not in "0123456789abcdef"
                   for char in expected_recipe_sha256)):
        raise ValueError("expected_recipe_sha256 must be 64 lowercase hex characters")
    path = config.resolve_recipe_path(
        task_value(ctx.task, "recipe_file"), ctx.task["service"])
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise ValueError("recipe reload failed") from None
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_recipe_sha256:
        raise ValueError("recipe hash mismatch")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("recipe is not valid UTF-8") from None
    ok, error, document = recipes.validate_recipe(text)
    if not ok:
        raise ValueError(f"recipe validation failed: {error}")
    service_name = getattr(ctx, "_pause_service_name", ctx.task["service"])
    services = [service for service in document.get("services") or []
                if service.get("serviceName") == service_name]
    if len(services) != 1:
        raise ValueError("recipe service is missing or ambiguous")
    blocks = [step for step in services[0].get("steps") or []
              if login.is_login(step)]
    if len(blocks) != 1:
        raise ValueError("expected one phased login block for the task service")
    step = blocks[0]
    if step.get("phases") is not None:
        raise ValueError("multi-phase login is not eligible for this action")
    options = login.login_options(step)
    return {
        "document": document,
        "step": copy.deepcopy(step),
        "options": options,
        "recipe_sha256": actual,
        "service": service_name,
    }


def _current_hash(ctx):
    path = config.resolve_recipe_path(
        task_value(ctx.task, "recipe_file"), ctx.task["service"])
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        raise ValueError("recipe reload failed") from None


def _assert_current_hash(ctx, expected):
    if _current_hash(ctx) != expected:
        raise ValueError("recipe hash mismatch")


def _complete_retry(ctx, snapshot, submitted):
    try:
        ctx.db.update_run(ctx.run_id,
                          recipe_sha256=snapshot["recipe_sha256"])
    except Exception:
        raise RetryError("run evidence update failed",
                         retry_used=getattr(ctx, "_login_retry_used", False)) from None
    snapshot["mode"] = "retry"
    snapshot["submitted"] = submitted
    ctx._verified_login_resume = snapshot
    return {
        "verified": True,
        "recipe_sha256": snapshot["recipe_sha256"],
        "mode": "retry",
        "submitted": submitted,
        "retry_used": getattr(ctx, "_login_retry_used", False),
    }


def _retry_failure(ctx, message):
    ctx._verified_login_resume = None
    return {
        "verified": False,
        "retry_used": True,
        "pause": "login_failed",
        "error": message,
        "mode": "retry",
    }


def _blocked(ctx, message, *, notify=False):
    if notify:
        task = ctx.db.get_task(ctx.task["id"])
        if task["login_locked"]:
            notify_login_locked(ctx.db, task)
    raise LoginBlocked(message)


def _settle_or_block(ctx, message):
    if login.settle_attempt(ctx.db, ctx.task["id"], ctx.run_id):
        _blocked(ctx, message)
    return _retry_failure(ctx, message)


def _checkpoint(ctx, snapshot, options, proven, message, reserved, submitted,
                fail_on_timeout=False):
    failed = False
    try:
        _assert_current_hash(ctx, snapshot["recipe_sha256"])
        visible = proven(options["timeout_ms"])
    except RunInterrupted:
        raise
    except ValueError as error:
        message = f"{message}: {error}" if message else str(error)
        visible = False
        failed = True
    except Exception as error:
        message = (f"{message} ({type(error).__name__})"
                   if message else type(error).__name__)
        visible = False
        failed = True
    if visible:
        return _complete_retry(ctx, snapshot, submitted)
    if failed or fail_on_timeout:
        if reserved:
            return _settle_or_block(ctx, message)
        return _retry_failure(ctx, message)
    return None


def _retry_login(ctx, expected_recipe_sha256):
    if getattr(ctx, "_login_retry_used", False):
        raise RetryError("login retry was already used for this run")
    if getattr(ctx, "_pause_reason", None) != "login_failed":
        raise ValueError("resume_login is available only for login_failed")
    factory = getattr(ctx, "_login_proof_factory", None)
    executor = getattr(ctx, "_login_retry_executor", None)
    if factory is None or executor is None:
        raise ValueError("login retry proof or executor is unavailable")
    snapshot = _load_snapshot(ctx, expected_recipe_sha256)
    options, proven = factory(snapshot["step"])
    task = ctx.db.get_task(ctx.task["id"])
    effective_limit = min(task["login_failure_limit"], options["max_failures"])
    if task["login_locked"] or task["login_failures"] >= effective_limit:
        _blocked(ctx, "Login attempt limit reached; task blocked")
    if proven(options["session_timeout_ms"]):
        return _complete_retry(ctx, snapshot, False)
    ctx._login_retry_used = True
    phase = options["phases"][0]
    parent_number = snapshot["step"]["step"]
    try:
        for preparation in phase.get("steps", []):
            executor(preparation, parent_number)
    except RunInterrupted:
        raise
    except Exception as error:
        return _checkpoint(
            ctx, snapshot, options, proven,
            f"Login preparation failed ({type(error).__name__}); retry used",
            False, False, True)
    response = _checkpoint(ctx, snapshot, options, proven, None, False, False, False)
    if response is not None:
        return response
    submit_deadline = None
    if getattr(ctx, "bourse_direct_candidate", None) is not None:
        submit_deadline = time.monotonic() + options["timeout_ms"] / 1000
    if submit_deadline is not None:
        try:
            remaining_ms = max(0, (submit_deadline - time.monotonic()) * 1000)
            pacing.wait_for_candidate(ctx, "login", remaining_ms)
            if time.monotonic() >= submit_deadline:
                raise pacing.RequestPacingTimeout(
                    "Login retry deadline expired before dispatch")
        except RunInterrupted:
            raise
        except pacing.RequestPacingTimeout:
            return _checkpoint(
                ctx, snapshot, options, proven,
                "Login retry deadline expired before dispatch; no attempt reserved",
                False, False, True)
        except Exception as error:
            return _checkpoint(
                ctx, snapshot, options, proven,
                f"Login retry pacing failed ({type(error).__name__}); no attempt reserved",
                False, False, True)
    if not ctx.db.reserve_login_attempt(
            ctx.task["id"], ctx.run_id, options["max_failures"]):
        _blocked(ctx, "Login attempt refused; check the task login block",
                 notify=True)
    response = _checkpoint(
        ctx, snapshot, options, proven,
        "Recipe changed before dispatch; attempt settled", True, False, False)
    if response is not None:
        return response
    if submit_deadline is not None and time.monotonic() >= submit_deadline:
        return _checkpoint(
            ctx, snapshot, options, proven,
            "Login retry deadline expired before dispatch; attempt settled",
            True, False, True)
    try:
        executor(phase["submit"], parent_number)
    except RunInterrupted:
        raise
    except Exception as error:
        return _checkpoint(
            ctx, snapshot, options, proven,
            f"Login retry failed ({type(error).__name__}); attempt settled",
            True, True, True)
    return _checkpoint(
        ctx, snapshot, options, proven,
        "Login retry was not proven; attempt settled", True, True, True)


def resume_login(ctx, expected_recipe_sha256, mode):
    ctx._verified_login_resume = None
    if mode not in {"verify", "retry"}:
        raise ValueError("mode must be verify or retry")
    if mode == "retry":
        return _retry_login(ctx, expected_recipe_sha256)
    if getattr(ctx, "_pause_reason", None) != "login_failed":
        raise ValueError("resume_login is available only for login_failed")
    factory = getattr(ctx, "_login_proof_factory", None)
    if factory is None:
        raise ValueError("login proof factory is unavailable")
    snapshot = _load_snapshot(ctx, expected_recipe_sha256)
    options, proven = factory(snapshot["step"])
    if not proven(options["timeout_ms"]):
        raise ValueError("login success is not proven")
    try:
        ctx.db.update_run(ctx.run_id,
                          recipe_sha256=snapshot["recipe_sha256"])
    except Exception:
        raise ValueError("run evidence update failed") from None
    snapshot["mode"] = mode
    ctx._verified_login_resume = snapshot
    return {
        "verified": True,
        "recipe_sha256": snapshot["recipe_sha256"],
        "mode": mode,
    }
