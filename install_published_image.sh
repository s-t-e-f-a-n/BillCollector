#!/bin/bash

# BillCollector - one-command installer for the published-image path
# (no git clone, no local build).
#
# Run it from an EMPTY project folder (the folder that will hold the
# daemon's data), e.g.:
#
#   mkdir billcollector && cd billcollector
#   curl -fsSL https://raw.githubusercontent.com/s-t-e-f-a-n/BillCollector/main/install_published_image.sh | bash
#
# or download the script first and run `bash install_published_image.sh`.
#
# What it does (README "Host setup" + "Run the published image", in one go):
#   1. checks the host tools (docker with the compose v2 plugin, curl)
#   2. asks for the container user's UID/GID (default 1000, the published
#      image's build-time user)
#   3. creates the five data folders the container writes to and gives the
#      container user ownership (sudo is used only when that identity is
#      neither yours nor root)
#   4. fetches apps/.env.example from the repository to apps/.env and sets
#      BW_API_URL (asked, or the BW_API_URL environment variable); protects
#      the file so only its owner and the container group can read it
#   5. fetches docker/chromium-seccomp.json and docker-compose.published.yml
#      (saved as docker-compose.yml) from the repository
#   6. starts the daemon (`docker compose up -d`) and waits for /_alive
#
# Re-runs are idempotent: an existing apps/.env or docker-compose.yml is
# never overwritten, existing folders are kept, and the daemon is recreated
# in place. The app config permissions and container group are reconciled on
# every run without changing the file contents.
#
# Overrides: BW_API_URL, BC_UI_PORT (published UI port, default 8766),
# BC_INSTALL_REPO_RAW (raw base URL of the repository, for self-hosted mirrors
# or testing). The published image has a fixed 1000:1000 identity; nondefault
# APP_UID/APP_GID values are rejected. The image itself is pinned in the
# fetched compose file (default tag v0.8; override BC_IMAGE in a root .env).
#
# The maintainer/NAS path (git clone + local image build + shared paperless
# mount setup) is install_docker-image.sh / deploy_remote.sh - not this
# script.

set -euo pipefail

die() {
    echo "[ERROR] $*" >&2
    exit 1
}

# --- host checks -----------------------------------------------------------

command -v docker >/dev/null 2>&1 || die "docker not found - install Docker Engine (https://docs.docker.com/engine/install/) and re-run."
docker compose version >/dev/null 2>&1 || die "docker compose (v2 plugin) not available - update Docker or install docker-compose-plugin."
command -v curl >/dev/null 2>&1 || die "curl not found - the installer fetches the config files from the repository."

# Prompts are read from /dev/tty: the script itself may arrive on stdin via
# `curl | bash`, so stdin is not the terminal.
TTY=""
if [ -e /dev/tty ] && [ -r /dev/tty ] && [ -w /dev/tty ]; then
    TTY="/dev/tty"
fi

# ask VAR prompt [default] - environment-provided values are checked by the
# caller; an empty answer takes the default. The probe keeps a missing
# controlling terminal (curl | bash in a headless session) silent.
ask() {
    local var="$1" prompt="$2" default="${3:-}" value=""
    if [ -n "$TTY" ] && ( : < "$TTY" ) 2>/dev/null; then
        printf '%s' "$prompt" >&2
        IFS= read -r value < "$TTY" 2>/dev/null || value=""
    fi
    if [ -z "$value" ]; then
        value="$default"
    fi
    printf -v "$var" '%s' "$value"
}

# --- container user --------------------------------------------------------

if [ "${APP_UID:-1000}" != "1000" ] || [ "${APP_GID:-1000}" != "1000" ]; then
    die "the published image runs as 1000:1000; unset APP_UID/APP_GID or set both to 1000 (use the source-build path for overrides)."
fi
APP_UID=1000
APP_GID=1000
echo "[INFO] Container user: ${APP_UID}:${APP_GID} (fixed by the published image)."

# --- data folders ----------------------------------------------------------

DATA_DIRS=(apps/Downloads apps/db apps/data apps/browser/profiles apps/recipes)

if [ -d .git ]; then
    echo "[WARN] this directory looks like a repository checkout (.git found). The published-image path does not need a checkout; the build-from-source path runs 'docker compose up -d --build' from it (README)."
fi

for dir in "${DATA_DIRS[@]}"; do
    mkdir -p "$dir"
done

# chown needs no privilege when running as root or when the target identity
# is the current user (the default case: uid 1000 installing as uid 1000);
# otherwise sudo is required.
SUDO=""
if [ "$(id -u)" -ne 0 ] && { [ "$(id -u)" -ne "$APP_UID" ] || [ "$(id -g)" -ne "$APP_GID" ]; }; then
    command -v sudo >/dev/null 2>&1 || die "chown to ${APP_UID}:${APP_GID} needs sudo (or run the installer as that user, or as root)."
    SUDO="sudo"
fi
if ! $SUDO chown -R "${APP_UID}:${APP_GID}" "${DATA_DIRS[@]}"; then
    die "chown ${APP_UID}:${APP_GID} failed for the data folders - fix the host permissions and re-run."
fi

# --- app config (apps/.env) ------------------------------------------------

if [ -L apps/.env ] || { [ -e apps/.env ] && [ ! -f apps/.env ]; }; then
    die "apps/.env must be a regular file, not a symlink or other file type."
fi

REPO_RAW="${BC_INSTALL_REPO_RAW:-https://raw.githubusercontent.com/s-t-e-f-a-n/BillCollector/main}"

# Fill the BW_API_URL line of apps/.env (prompt or environment). A configured
# file's contents are never touched; only the unfetched or still-placeholder
# file is updated.
fill_bw_api_url() {
    if [ -z "${BW_API_URL:-}" ]; then
        ask BW_API_URL "BW_API_URL - the HTTP URL of your local 'bw serve' (e.g. http://192.168.1.10:8087): " ""
    fi
    [ -n "${BW_API_URL:-}" ] || die "BW_API_URL is required (the vault API URL, e.g. http://192.168.1.10:8087): set it in apps/.env and re-run, or export BW_API_URL."

    # Replace the placeholder line in the fetched example; everything else
    # (comments, optional keys) stays untouched.
    tmp="$(mktemp)"
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" == BW_API_URL=* ]]; then
            printf 'BW_API_URL=%s\n' "$BW_API_URL"
        else
            printf '%s\n' "$line"
        fi
    done < apps/.env > "$tmp"
    mv "$tmp" apps/.env
}

if [ ! -e apps/.env ]; then
    if ! curl -fsSL -o apps/.env "$REPO_RAW/apps/.env.example"; then
        rm -f apps/.env
        die "fetching apps/.env.example failed - check the network (or BC_INSTALL_REPO_RAW) and re-run."
    fi
    fill_bw_api_url
elif grep -q '^BW_API_URL=<' apps/.env; then
    # An earlier run stopped before the URL was known: complete the
    # placeholder now (the daemon must not start with the example value).
    fill_bw_api_url
else
    echo "[INFO] apps/.env already exists - keeping it as is."
fi

# The daemon runs as APP_UID:APP_GID and reads this bind-mounted file. Keep
# the current owner as the editor, grant the container group read access, and
# remove access for everyone else. This applies to pre-existing files too;
# their contents are unchanged.
if [ "$(id -u)" -ne 0 ] && [ ! -O apps/.env ]; then
    command -v sudo >/dev/null 2>&1 || die "apps/.env is not owned by the current user; sudo is required to set its container-readable permissions."
    SUDO="sudo"
fi
if ! $SUDO chgrp "$APP_GID" apps/.env; then
    die "could not set apps/.env group to container GID ${APP_GID}; check ownership or run the installer with sudo."
fi
if ! $SUDO chmod 0640 apps/.env; then
    die "could not restrict apps/.env permissions to 0640."
fi
echo "[INFO] apps/.env is readable by its owner and container GID ${APP_GID}; world access is disabled."

# --- seccomp profile + compose file ----------------------------------------

mkdir -p docker
if [ -f docker/chromium-seccomp.json ]; then
    echo "[INFO] docker/chromium-seccomp.json already exists - keeping it."
else
    if ! curl -fsSL -o docker/chromium-seccomp.json "$REPO_RAW/docker/chromium-seccomp.json"; then
        die "fetching docker/chromium-seccomp.json failed - check the network (or BC_INSTALL_REPO_RAW) and re-run."
    fi
fi

if [ -f docker-compose.yml ]; then
    echo "[INFO] docker-compose.yml already exists - keeping it (delete it to re-fetch the published-image service from the repository)."
else
    if ! curl -fsSL -o docker-compose.yml "$REPO_RAW/docker-compose.published.yml"; then
        die "fetching docker-compose.published.yml failed - check the network (or BC_INSTALL_REPO_RAW) and re-run."
    fi
fi

# --- start + health check --------------------------------------------------

UI_PORT="${BC_UI_PORT:-8766}"
ALIVE_URL="http://127.0.0.1:${UI_PORT}/_alive"

echo "[INFO] Starting the daemon (docker compose up -d) ..."
docker compose up -d

echo "[INFO] Waiting for the daemon at ${ALIVE_URL} ..."
deadline=$((SECONDS + 120))
alive=""
while [ -z "$alive" ]; do
    if curl --fail --silent --output /dev/null "$ALIVE_URL" 2>/dev/null; then
        alive=1
    elif [ "$SECONDS" -ge "$deadline" ]; then
        die "the daemon did not answer at ${ALIVE_URL} within 120 s - check 'docker compose logs billcollector' and re-run (it is idempotent); if you published the UI on a custom port, re-run with BC_UI_PORT=<port>."
    else
        sleep 3
    fi
done

echo "[OK] BillCollector is running."
echo ""
echo "  1. Open http://<this-host>:${UI_PORT}/ in a browser"
echo "  2. Set the UI password on the first start"
echo "  3. Walk the onboarding wizard (vault, tasks, first run)"
echo "  4. When your image release includes Yily, add YILY_READ_TOKEN to apps/.env with a secure editor, then configure the Yily URL and environment in Settings. The installer never prompts for or prints the PAT."
