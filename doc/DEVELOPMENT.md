# Development & Debugging

## Local Development Environment

Use vscode when extending BillCollector - either the coded or, more likely, the collection of recipes.

There is an installation script for the local environment. It installs Python3, a Python virtual environment with all required Python modules, and Playwright's Chromium (plus the required system dependencies) into `apps/.venv`. It is tested under WSL2 and Ubuntu 24.04 LTS. Run the following command on your Linux command line:

- `bash install_local.sh playwright`

## F5 Debug Workflow

Debug one task run (a new or a broken recipe) against the daemon's task table:

```bash
cd apps && source .venv/bin/activate
python3 -m billcollector run <task_id> --debug
```

(or `PYTHONPATH=apps python3 -m billcollector run <task_id> --debug` from the repository root.)

What happens:

- The run uses the same engine as the daemon: the task's recipe, the vault credentials, the per-task browser profile, and the per-step DB recording.
- The browser runs headful on an allocated virtual display (Xvfb, from the configured range - default `:99`), so no physical display is needed. The display stack must be installed on the dev host: `install_local.sh` already installs `xvfb`; additionally `sudo apt install x11vnc websockify novnc`.
- The run's browser is viewable over noVNC. When the run goes through the daemon, the session page's noVNC tab shows the live browser (same-origin, UI-session-authenticated). In a standalone F5 debug run, websockify serves the noVNC web client (the `novnc` apt package) on loopback - open `http://localhost:<websockify port>/vnc.html` on the dev host. The port is printed in the log line `Display stack started for :N (x11vnc port ..., websockify port ...)`; websockify port = `6080 + (display - display_start)`.
- `--debug` pauses before every step: `Step N: <description> [press Enter to continue]` on stdin - step through the portal and watch what the engine sees. A closed stdin (EOF) logs once and continues without pausing.
- Every step is recorded in the SQLite DB (`apps/db/bc.db`) together with the interactive elements that were found on the page - use these records to identify and fix failing steps.

## Database schema notes

`ProviderRequestClock(provider, kind, last_at_ms)` is an additive, idempotent table for issue #80's shared reservation slots. Its primary key is `(provider, kind)`. Reservation updates use short `BEGIN IMMEDIATE` compare-and-swap transactions and never move a timestamp backwards. Existing databases gain the table through `CREATE TABLE IF NOT EXISTS`; no control-protocol version change is required. When legacy Settings or companion JSON files are present, database initialization also runs the idempotent cutover seed described in [configuration](CONFIGURATION.md#bourse-direct-request-pacing-issue-80).

## VS Code launch configuration (`.vscode/launch.json` in your local clone - not committed to the repository):

```json
{
  "version": "0.2.0",
  "configurations": [
    {
      "name": "BillCollector: run task 1 (debug)",
      "type": "debugpy",
      "request": "launch",
      "module": "billcollector",
      "args": ["run", "1", "--debug"],
      "cwd": "${workspaceFolder}/apps",
      "console": "integratedTerminal"
    }
  ]
}
```

The `integratedTerminal` console is what makes the per-step Enter pause work under F5 (the debugger shares that terminal's stdin). Adjust the task id, and add `"justMyCode": false` when you want to step into Playwright.

## Local Regression Test Environment

A self-contained regression environment tests the scraping engine against a local mock portal instead of the real web services:

- `tests/mock_portal/` - a small web portal (ASGI/uvicorn, `127.0.0.1:8787`) with sites covering the main scenarios: happy path with OTP and downloads, bad login, graceful step failure, download failure, empty document list, and CAPTCHA-style friction.
- `tests/scenarios.py` - the expected outcome of every (service, user) pair.
- `tests/run_regression.py` - the harness: starts the mock portal, executes every pair of a scope INI through the production scraping engine, and checks the engine return value, the DB rows, the downloaded files, and the exit semantics.

From the repository root:

```bash
apps/.venv/bin/python tests/run_regression.py --ini tests/bc_regression.ini
```

Useful options: `--ini tests/bc_regression_happy.ini` (success-only scope), `--keep-downloads` (don't delete the test downloads afterwards), `--port <n>`, and `--vault` (preflight a real Vaultwarden - env, DNS, unlock, sync - and fetch credentials, URL and TOTP from the corresponding vault items instead of `scenarios.py`; requires a vault provisioned with those test items, i.e. the maintainer's dev setup - the default mode above is fully self-contained and needs no vault).

The complete scope takes about eight minutes. When wrapping the command in an external timeout, allow at least 15 minutes: shorter limits can terminate a pair mid-run and produce a broken pipe or no final verdict. Check both the process exit code and the final `VERDICT: PASS` line rather than treating a timeout as a product failure.

Exit codes: `0` all expectations matched · `1` at least one expectation deviated · `2` the mock portal could not be started · `3` a real BillCollector run holds the run lock · `4` the `--vault` preflight failed.

## How to add a credential provider

Credential providers implement the `CredentialProvider` protocol in `apps/billcollector/secrets.py`; registration is an explicit `PROVIDER_TYPES` entry, not plugin auto-discovery. Core maintainers own the generic contract, and each adapter needs a named maintainer for provider-specific compatibility and regressions.

- **Status and readiness:** normal `check_status()` and `check_connection()` results expose only `(True, "ready")`, `(True, "locked")`, and `(False, None)` for an unconfigured provider or normal failed status result. Any other returned state fails closed. `task_readiness()` accepts the same canonical prechecked status and returns the provider's readiness state, match count, and any missing/invalid field metadata without exposing values. Translate provider-native status words at the adapter boundary; do not add a second generic healthy state. A prechecked status must not trigger a second status request.
- **Interactive diagnostic errors:** transport/protocol failures and invalid or unknown responses raise bounded, sanitized `CredentialProviderError`; exceptions are not a fourth status. An interactive `check_connection()` may use the same path for actionable partial configuration: Yily with URL/environment but no host token raises a fixed missing-token error, while `check_status()` returns `(False, None)` for the same configuration and completely empty required `check_connection()` values return the tuple. No token, URL, response body, redirect target, or tenant identifier may leak into an exception, notification, or log.
- **Identity and credentials:** preserve the exact stored `(service, user)` pair. `fetch_credentials()` returns `Credentials` with every login URI in `uris` (`uri` is only first-URI compatibility) and any private lookup metadata in opaque `provider_context`. Empty provider URI metadata is valid fetch output, but recipe-driven credential input fails closed without matching origin evidence. `fresh_totp()` reads or computes a fresh code at use time and never returns or persists a seed.
- **Configuration:** use `settings_fields`, `effective_settings()`, and `save_settings()` for non-secret provider configuration. Host-only tokens and API keys stay in the process environment or host-side `apps/.env`, never in Settings, SQLite, browser state, logs, tests, or artifacts.
- **Transport and errors:** keep naming and HTTP details inside the adapter. Use explicit deadlines, bounded responses, verified transport, and retries only for idempotent transient reads. Refuse unsafe URLs, redirects, and ambient proxy use as required by the provider contract. Errors must be bounded and sanitized; invalid status, identity, URI, and credential responses fail closed.
- **Tests:** every adapter must pass `tests/test_credential_provider_contract.py`, which composes its real public methods with runner and UI decisions while faking only network/SDK boundaries. Keep provider-specific naming, PAT, transport, retry, redaction, and TOTP-vector tests in adapter-focused files such as `tests/test_bc_yily.py`. Run the focused suites, full pytest suite, and legacy regression before integration.
- **UI and scope:** update onboarding, Settings, and setup-check provider choices and readiness presentation while preserving existing external UI vocabulary. Automatic and manual daemon runs use the generic contract. The provider choice is global, and the deprecated batch path remains Vaultwarden-only with its low-level `unlocked` behavior unchanged unless a new issue explicitly changes that scope.

## Docker Build Context Check

The `.dockerignore` keeps local credentials, logs, browser sessions and other runtime artifacts out of the Docker build context. To prove that it really works, `tests/check_docker_context.py` builds a worst-case image (`FROM scratch`, `COPY . /`) from a scratch context filled with synthetic canary files — no real checkout data, no registry access — and checks that every excluded artifact stays out of the image while every source file stays in:

From the repository root, on a machine with Docker and BuildKit:

```bash
python3 tests/check_docker_context.py
```

Expected output: `Docker context: 19 private canaries excluded, 5 source files retained`. Useful options: `--dockerignore <path>` to check a different `.dockerignore` (e.g., a previous version as a negative control). Run this check whenever you change the `.dockerignore`, the `Dockerfile` or add new runtime artifacts.

## Docker Layer Cache Reuse

The `Dockerfile` orders the expensive, rarely-changing steps (python3/pip `apt` install, `pip3 install -r requirements.txt`, `playwright install --with-deps chromium ffmpeg`, the fonts `apt` install) **before** the application code is copied, and no build arg whose value changes on every deploy is declared in those layers — a Dockerfile `ARG` value is part of the BuildKit cache key of every `RUN` step, so a per-commit value declared up top (like a git revision) would force a full rebuild on every deploy. The single per-commit value, the version chip's `VERSION`, is therefore declared **after** the final `COPY` (next to the trailing `LABEL`), so it invalidates only that final metadata layer. The result:

- Rebuilding the same tree (re-running `install_docker-image.sh` or `deploy_remote.sh` without a new commit) is an all-`CACHED` build.
- A code-only change under `apps/` re-runs only the final `COPY`, `chown` and trailing metadata steps.
- A `requirements.txt` change re-runs `pip3 install` and the steps after it, but not the python3 `apt` step or the base image.

The deployed commit is recorded in the deploy log (`deploy_remote.sh` prints `git log -1`) and, since the version chip, as the image's `org.opencontainers.image.version` label: `install_docker-image.sh` resolves `git describe` of the build commit and passes it as the per-commit `VERSION` build arg, and the published-image workflow (`.github/workflows/publish.yml`) passes the release tag on every publication. The value is likewise exposed as the `BILLCOLLECTOR_VERSION` env var, which the UI version chip reads at startup.

## Development & Deployment

BillCollector uses a trunk-based model with release tags:

- **`main`** — the verified production state. It only moves forward once a milestone has been validated in a production run, so `main` is always safe to deploy from.
- **Release tags** (e.g. `v0.3`) — snapshots of validated releases, for pinning a deployment or rolling it back: point the deployment's `GIT_BRANCH` variable (see `.env.example`) at the tag and re-run `deploy_remote.sh`, or simply `git checkout v0.3` in your clone and rebuild the image.

Day-to-day development happens on an upstream repository that is not mirrored here. Once a milestone has been validated, it is promoted to `main` and this repository is updated accordingly - so `main` reflects the published production state, not in-flight work.

To contribute code, see [Contributing](../CONTRIBUTING.md).
