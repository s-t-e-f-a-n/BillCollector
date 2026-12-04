#!/bin/bash

# Load environment variables from .env
ENV_FILE=".env"
if [ ! -f "$ENV_FILE" ]; then
  echo "[ERROR] .env file not found."
  exit 1
fi

# Import all variables from .env
set -a
source "$ENV_FILE"
set +a

# Check required variables
if [ -z "$REMOTE_USER" ] || [ -z "$REMOTE_HOST" ] || [ -z "$REMOTE_PATH" ] || [ -z "$INSTALL_SCRIPT" ] || [ -z "$GIT_BRANCH" ]; then
  echo "[ERROR] Missing required configuration variables in .env."
  exit 1
fi

REMOTE="${REMOTE_USER}@${REMOTE_HOST}"

echo "[INFO] Starting remote deployment on ${REMOTE_HOST}..."

# Execute commands on the remote system
ssh ${REMOTE} "
  set -e

  echo '[INFO] Checking access on remote system...'
  whoami >/dev/null || { echo '[ERROR] Cannot determine remote user'; exit 1; }

  echo '[INFO] Verifying target directory: ${REMOTE_PATH}'
  if [ ! -d '${REMOTE_PATH}' ]; then
    echo '[ERROR] Target directory does not exist: ${REMOTE_PATH}'
    exit 1
  fi

  cd '${REMOTE_PATH}'

  echo '[INFO] Checking Git installation...'
  if ! command -v git >/dev/null; then
    echo '[ERROR] Git is not installed on remote system.'
    exit 1
  fi

  echo '[INFO] Fetching latest repository updates...'
  case "${GIT_BRANCH}" in
    v*)
      if ! git fetch --tags origin; then
        echo "[ERROR] Git fetch of tags failed."
        exit 1
      fi
      if ! git reset --hard "${GIT_BRANCH}"; then
        echo "[ERROR] Git reset to ${GIT_BRANCH} failed."
        exit 1
      fi
      ;;
    *)
      # --tags: without it a branch deploy never refreshes the tag refs, so
      # `git describe` in the install script would resolve the bare hash
      # (no release tag in history) instead of <tag>-N-g<hash>
      if ! git fetch origin "${GIT_BRANCH}" --tags; then
        echo "[ERROR] Git fetch from ${GIT_BRANCH} failed."
        exit 1
      fi
      if ! git reset --hard "origin/${GIT_BRANCH}"; then
        echo "[ERROR] Git reset to ${GIT_BRANCH} failed."
        exit 1
      fi
      ;;
  esac

  echo '[INFO] Current commit info:'
  git log -1

  echo '[INFO] Verifying installtion script: ${INSTALL_SCRIPT}'
  if [ ! -f '${INSTALL_SCRIPT}' ]; then
    echo '[ERROR] Installation script not found: ${INSTALL_SCRIPT}'
    exit 1
  fi

  # Forward the NAS bind-mount targets from this machine's .env (empty values
  # are treated as unset by the remote script, which then falls back to a .env
  # file next to itself on the NAS)
  export CONSUMER_DIR='${CONSUMER_DIR}'
  export DB_DIR='${DB_DIR}'

  chmod +x '${INSTALL_SCRIPT}'
  echo '[INFO] Running installation script with arguments: ${INSTALL_SCRIPT_ARGS}'
  ./'${INSTALL_SCRIPT}' ${INSTALL_SCRIPT_ARGS}

  echo '[INFO] Remote deployment completed successfully.'
"
