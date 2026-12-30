"""Runtime configuration for the BillCollector daemon.

Central place for filesystem paths, ``.env`` loading, and default settings.
The DB ``Settings`` table (see :mod:`billcollector.db`) overrides the defaults
at runtime. Paths can be redirected with ``BC_*`` environment variables, which
keeps the test suite from touching the production ``apps/`` data.
"""

import hashlib
import os
import re
import secrets
from pathlib import Path, PureWindowsPath

# The package lives at apps/billcollector/, so the app root is the parent dir.
APP_DIR = Path(__file__).resolve().parent.parent


def _path(name: str, default: Path) -> Path:
    return Path(os.environ.get(name, str(default)))


# Data layout. Everything the daemon writes at runtime lives under data/
# (logs, display locks, run artifacts) so a single volume mount covers it.
DATA_DIR = _path("BC_DATA_DIR", APP_DIR / "data")
DB_DIR = _path("BC_DB_DIR", APP_DIR / "db")
DB_FILE = _path("BC_DB_FILE", APP_DIR / "db" / "bc.db")
LOG_DIR = _path("BC_LOG_DIR", DATA_DIR / "logs")
DISPLAY_DIR = DATA_DIR / "displays"
RUN_DIR = DATA_DIR / "runs"
VNC_AUTH_DIR = DATA_DIR / "vnc-auth"

# Browser + downloads. Per-task profiles are never auto-deleted (decision 9).
BROWSER_DIR = Path(os.environ.get("BC_BROWSER_DIR") or APP_DIR / "browser")
PROFILE_ROOT = _path("BC_PROFILE_ROOT", BROWSER_DIR / "profiles")
DOWNLOAD_DIR = _path("BC_DOWNLOAD_DIR", APP_DIR / "Downloads")

# The storage secret signs NiceGUI's session cookies, which back the
# per-user storage (``app.storage.user`` - the collapsible-sidebar
# state, dashboard UI round 2). Generated once per install and persisted
# next to the data (see :func:`storage_secret`).
STORAGE_SECRET_FILE = DATA_DIR / "nicegui-storage-secret"

# Recipes stay as git-versioned YAML on disk (decision 7).
RECIPE_DIR = APP_DIR / "recipes_playwright"
# RECIPE_SCHEMA stays bound to the built-in dir: the schema/contract is
# core-owned; a schema file inside the overlay is ignored.
RECIPE_SCHEMA = RECIPE_DIR / "recipe-pw-schema.yaml"
RECIPE_PREFIX = "recipe-pw__"


def _recipe_extra_dir() -> Path | None:
    """The optional user recipe overlay directory, or ``None`` when
    ``BC_RECIPE_EXTRA_DIR`` is unset/empty. When set, per-service recipes are
    shadowed by files in this directory and UI recipe edits are saved into it;
    when ``None`` every recipe path is the built-in (``RECIPE_DIR``) one and
    behavior is unchanged."""
    raw = os.environ.get("BC_RECIPE_EXTRA_DIR")
    if raw is None:
        return None
    raw = str(raw).strip()
    return Path(raw) if raw else None


# Optional user recipe overlay (see :func:`_recipe_extra_dir`). Refreshed by
# :func:`load_env` so a value loaded from ``apps/.env`` at startup is honored.
RECIPE_EXTRA_DIR = _recipe_extra_dir()

# INI files imported into Tasks on first daemon start (decision 7 / M1 item 2).
INI_FILES = (APP_DIR / "bc_default.ini", APP_DIR / "bc_test.ini")

# Point Playwright at the repo-local browser build before it is imported.
if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSER_DIR)

# Defaults. Runtime-overridable via the Settings table (db.get_setting).
# Values are strings to match the TEXT Settings table; parse at the call site.
DEFAULT_SETTINGS = {
    "credential_provider": "vaultwarden",
    "pause_deadline_seconds": "1800",    # 30 min hold before a pause aborts
    # A manual session hold is a working session, not a stuck run: the
    # operator is expected to log in and download in the browser, so the
    # default hold is an hour.
    "manual_session_deadline_seconds": "3600",
    "max_concurrency": "1",              # global runner semaphore
    "display_start": "99",               # first Xvfb display (:99)
    "display_count": "16",               # how many displays to scan when allocating
    "ui_base_url": "http://127.0.0.1:8000",
    # Empty: no push notifications until the operator sets a topic (opt-in).
    "ntfy_topic": "",
    "download_dir": str(DOWNLOAD_DIR),
    "download_recovery_timeout_seconds": "300",
    "llm_url": "",
    "llm_model": "",
    "llm_timeout_seconds": "120",
    "llm_key_source": "environment",
    "llm_vision_enabled": "false",
}


def ensure_dirs() -> None:
    """Create the runtime directories the daemon writes to."""
    for d in (DATA_DIR, DB_DIR, LOG_DIR, DISPLAY_DIR, RUN_DIR, DOWNLOAD_DIR,
              PROFILE_ROOT, VNC_AUTH_DIR):
        d.mkdir(parents=True, exist_ok=True)
    os.chmod(VNC_AUTH_DIR, 0o700)
    if RECIPE_EXTRA_DIR is not None:
        RECIPE_EXTRA_DIR.mkdir(parents=True, exist_ok=True)


def storage_secret() -> str:
    """The NiceGUI storage secret, which signs the session cookies that
    back ``app.storage.user`` (the collapsible-sidebar state, dashboard
    UI round 2). Generated once per install and persisted in
    ``STORAGE_SECRET_FILE`` with owner-only permissions, so a daemon
    restart keeps the same sessions; an existing value is read back
    untouched."""
    if STORAGE_SECRET_FILE.exists():
        return STORAGE_SECRET_FILE.read_text(encoding="utf-8").strip()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(32)
    STORAGE_SECRET_FILE.write_text(secret, encoding="utf-8")
    os.chmod(STORAGE_SECRET_FILE, 0o600)
    return secret


def load_env() -> None:
    """Load apps/.env into os.environ (without clobbering exported values)."""
    from dotenv import load_dotenv

    global RECIPE_EXTRA_DIR
    env_file = APP_DIR / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
    RECIPE_EXTRA_DIR = _recipe_extra_dir()


def env(name: str, default=None):
    """Read an environment variable (call :func:`load_env` first at startup)."""
    return os.environ.get(name, default)


def vault_settings(db) -> tuple[str, str]:
    """The effective vault API ``(url, host)`` for a run or a check.

    Per key, a non-empty Settings value (``vault_api_url`` /
    ``vault_api_host``) wins over the environment (``BW_API_URL`` /
    ``BW_API_HOST``); an empty result means unset for that key. The two
    Settings keys are deliberately absent from DEFAULT_SETTINGS: a missing
    row means "use the environment" (legacy env-only deployments)."""
    def resolve(key: str, env_name: str) -> str:
        value = db.get_setting(key)
        if value is not None and str(value).strip():
            return str(value).strip()
        return str(os.environ.get(env_name) or "").strip()
    return (resolve("vault_api_url", "BW_API_URL"),
            resolve("vault_api_host", "BW_API_HOST"))


LLM_SETTING_ENV = {
    "llm_url": ("BC_LLM_URL", ""),
    "llm_model": ("BC_LLM_MODEL", ""),
    "llm_timeout_seconds": (
        "BC_LLM_TIMEOUT_SECONDS", DEFAULT_SETTINGS["llm_timeout_seconds"]),
    "llm_key_source": (
        "BC_LLM_KEY_SOURCE", DEFAULT_SETTINGS["llm_key_source"]),
    "llm_vision_enabled": (
        "BC_LLM_VISION_ENABLED", DEFAULT_SETTINGS["llm_vision_enabled"]),
}


def llm_setting_value(db, key: str) -> str:
    env_name, default = LLM_SETTING_ENV[key]
    value = db.get_setting(key)
    if value is not None and str(value).strip():
        return str(value).strip()
    return str(os.environ.get(env_name) or default).strip()


def setting_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def llm_settings(db, *, url=None, model=None) -> dict:
    url = llm_setting_value(db, "llm_url") if url is None else str(url).strip()
    model = (llm_setting_value(db, "llm_model")
             if model is None else str(model).strip())
    if bool(url) != bool(model):
        raise ValueError("llm_url and llm_model must be set together")
    timeout_text = llm_setting_value(db, "llm_timeout_seconds")
    try:
        timeout = int(timeout_text)
    except ValueError:
        raise ValueError("llm_timeout_seconds must be a positive integer") from None
    if timeout <= 0:
        raise ValueError("llm_timeout_seconds must be a positive integer")
    key_source = llm_setting_value(db, "llm_key_source")
    if key_source not in {"environment", "vault"}:
        raise ValueError("llm_key_source must be environment or vault")
    vision = setting_bool(llm_setting_value(db, "llm_vision_enabled"))
    return {
        "url": url,
        "model": model,
        "timeout": timeout,
        "key_source": key_source,
        "vision": vision,
    }


def yily_settings(db) -> tuple[str, str]:
    """Effective Yily ``(server URL, environment ID)`` settings.

    Explicit Settings values take precedence over host-side environment
    configuration. The read PAT is deliberately excluded from Settings.
    """
    def resolve(key: str, env_name: str) -> str:
        value = db.get_setting(key)
        if value is not None and str(value).strip():
            return str(value).strip()
        return str(os.environ.get(env_name) or "").strip()

    return (resolve("yily_api_url", "YILY_API_URL"),
            resolve("yily_environment_id", "YILY_ENVIRONMENT_ID"))


def yily_token() -> str:
    """Return the host-only Yily read PAT without persisting it in Settings."""
    return str(os.environ.get("YILY_READ_TOKEN") or "")


def chromium_args() -> list[str]:
    """Additional Chromium launch arguments, space-separated, from BC_CHROMIUM_ARGS.

    Host-specific launch workaround only — leave unset for stock behavior;
    example: ``--disable-software-rasterizer`` on GPU-less WSL2 hosts where the
    renderer produces no frames during the process cold phase (Playwright
    actionability timeouts).
    """
    args = os.environ.get("BC_CHROMIUM_ARGS", "").split()
    forbidden = {"--no-sandbox", "--disable-setuid-sandbox",
                 "--disable-seccomp-filter-sandbox", "--disable-namespace-sandbox",
                 "--disable-gpu-sandbox", "--single-process", "--in-process-gpu"}
    if any("--" + arg.split("=", 1)[0].lstrip("-") in forbidden for arg in args):
        raise ValueError("BC_CHROMIUM_ARGS must not disable Chromium sandbox isolation")
    return args


def browser_channel() -> str | None:
    """Playwright browser channel (e.g. ``chrome``) from ``BC_BROWSER_CHANNEL``.

    Opt-in: when unset, Playwright uses its bundled Chromium build (stock
    behavior). Set it to ``chrome`` (or another Playwright channel) to launch
    the locally installed browser binary instead — e.g.
    ``google-chrome-stable`` on a WSL2 host — for portals whose bot challenge
    flags the bundled Chromium build but passes Google Chrome. The channel
    binary must be installed on the machine running the browser; an unknown
    value fails at browser launch with Playwright's channel error."""
    channel = str(os.environ.get("BC_BROWSER_CHANNEL") or "").strip()
    return channel or None


SERVICE_KEY_RE = re.compile(r"^[a-z0-9_ -]+$")


def validate_service_key(service):
    """Return a raw canonical catalog key or raise ``ValueError``."""
    if not isinstance(service, str) or not SERVICE_KEY_RE.fullmatch(service):
        raise ValueError("invalid service key")
    return service


def _raw_path_component(value, label):
    if not isinstance(value, str):
        raise ValueError(f'invalid {label} path component')
    windows = PureWindowsPath(value)
    if ('\0' in value or '/' in value or '\\' in value
            or Path(value).is_absolute() or windows.is_absolute() or windows.drive):
        raise ValueError(f'invalid {label} path component')
    return value


def _path_component(value, label, *, allow_empty=False):
    value = _raw_path_component(value, label)
    normalized = value.lower().replace(' ', '_')
    if not SERVICE_KEY_RE.fullmatch(normalized):
        raise ValueError(f'invalid {label} path component')
    if normalized.strip('_') in {'.', '..'}:
        raise ValueError(f'invalid {label} path component')
    if not allow_empty and not normalized.strip('_'):
        raise ValueError(f'invalid {label} path component')
    return normalized


def _confined_path(base, name):
    base = Path(base)
    if not name or Path(name).name != name or name in {'.', '..'}:
        raise ValueError('invalid confined path component')
    candidate = base / name
    try:
        if not candidate.resolve().is_relative_to(base.resolve()):
            raise ValueError('confined path escapes its configured root')
    except (OSError, RuntimeError):
        raise ValueError('invalid confined path') from None
    return candidate


def confined_profile_dir(value) -> Path:
    """Resolve a stored profile path and confine deletion to PROFILE_ROOT."""
    try:
        root = PROFILE_ROOT.resolve()
        candidate = Path(value).resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        raise ValueError("invalid profile path") from None
    if candidate == root:
        raise ValueError("profile path is the configured root")
    if not candidate.is_relative_to(root):
        raise ValueError("profile path escapes its configured root")
    return candidate


def recipe_filename_for(service: str) -> str:
    """Per-service recipe file name, e.g. recipe-pw__winsim.yaml
    (lowercased, spaces -> underscores)."""
    normalized = _path_component(service, 'service')
    return f"{RECIPE_PREFIX}{normalized}.yaml"


def recipe_path_for(service: str) -> Path:
    """Path of the per-service recipe file, e.g. recipe-pw__winsim.yaml.

    When the recipe overlay (``BC_RECIPE_EXTRA_DIR``) is set and holds a file
    for the service, that shadow path wins; otherwise the built-in path is
    used. The same normalization as before (lowercase, spaces -> underscores)."""
    name = recipe_filename_for(service)
    if RECIPE_EXTRA_DIR is not None:
        overlay = _confined_path(RECIPE_EXTRA_DIR, name)
        if overlay.exists():
            return overlay
    return _confined_path(RECIPE_DIR, name)


def recipe_builtin_path_for(service: str) -> Path:
    """The built-in (image) recipe path, ignoring any overlay."""
    return _confined_path(RECIPE_DIR, recipe_filename_for(service))


def recipe_save_path_for(service: str) -> Path:
    """Where a UI recipe edit of the service is written.

    When the overlay is set, saves always land in the overlay (a save of a
    built-in service shadows it); when unset, saves go to the built-in path
    (today's behavior)."""
    name = recipe_filename_for(service)
    if RECIPE_EXTRA_DIR is not None:
        return _confined_path(RECIPE_EXTRA_DIR, name)
    return _confined_path(RECIPE_DIR, name)


def resolve_recipe_path(stored: str | None, service: str) -> str:
    """The effective recipe path for a run (the runner's run-time resolution).

    A task's stored ``recipe_file`` wins only when it is set, is not the
    auto-populated built-in default for the service, and the file exists;
    otherwise the overlay-aware :func:`recipe_path_for` is used. So a shadow
    added after task creation takes effect for existing tasks, and a stale
    built-in snapshot (stored before the column stopped being auto-populated)
    never hides a shadow. An explicit non-default path still wins."""
    builtin = str(recipe_builtin_path_for(service))
    if stored and stored != builtin and Path(stored).exists():
        return stored
    return str(recipe_path_for(service))


def profile_dir_for(service: str, user: str) -> Path:
    """Per-task persistent browser profile directory (decision 9)."""
    _path_component(service, 'service')
    user = _raw_path_component(user, 'user')
    normalized_user = user.lower().replace(' ', '_')
    if normalized_user.strip('_') in {'.', '..'}:
        raise ValueError('invalid user path component')
    safe = f"{service}_{user}".strip("_").replace(" ", "_").lower() or "default"
    if (not SERVICE_KEY_RE.fullmatch(safe) or len(safe) > 120):
        digest = hashlib.sha256(safe.encode('utf-8')).hexdigest()[:12]
        slug = re.sub(r'[^a-z0-9_-]+', '_', safe).strip('_-')[:100]
        safe = f"{slug or 'profile'}-{digest}"
    return _confined_path(PROFILE_ROOT, safe)
