# Start the daemon

This guide targets the public daemon, not the deprecated batch wrapper.
There are two paths - [run the published image](#run-the-published-image-instead-no-clone-no-build)
or [build from source](#build-from-source) - and a local first-check variant
of the build. Use a fresh checkout and separate data directories for the
first check.
Validation baseline: dev revision `6f5cde7` (2026-12-27). Recheck the limits
after upgrading.
[Prerequisites](PREREQUISITES.md) covers the full setup of each host
prerequisite; the table below is the quick check.
[Limits and pending work](#limits-and-pending-work) identify what this guide
cannot yet qualify for a permanent installation.

## Prerequisites

| Required | Check |
|---|---|
| Linux host with Docker Engine and the Compose plugin | `docker version` and `docker compose version` succeed. The Dockerfile accepts `linux/amd64`. |
| Git (fresh-checkout path only) and permission to build and run containers | `git --version` succeeds; the [published-image path](#run-the-published-image-instead-no-clone-no-build) fetches the config files from the repository and needs no clone. |
| An existing, unlocked `bw serve` API for a real account | The onboarding **Vault → Check** reports reachable and unlocked. A Vaultwarden web page alone is not this API. |
| One supported portal recipe and a matching vault item | The recipe filename, task service and vault item follow the [author guide](RECIPE_AUTHORING.md). |

DuckDNS, a reverse proxy, public DNS and a new Vaultwarden installation are
optional. They are not prerequisites for a local check. Set up a new vault
separately if you do not already have one (the full setup of each
prerequisite is in [Prerequisites](PREREQUISITES.md)). Never expose
`bw serve` publicly.

## Host setup (both paths)

Both paths share the same host setup: the data folders the container writes
to and the `apps/.env` configuration.

1. Create the data folders the container user (published image: fixed UID/GID 1000; source build: `APP_UID`/`APP_GID`, default 1000) writes to - **before** the first `up`, because Docker would create a missing bind-mount folder root-owned, and the container could not write into it:

   ```bash
   mkdir -p apps/Downloads apps/db apps/data apps/browser/profiles apps/recipes
   sudo chown -R 1000:1000 apps/Downloads apps/db apps/data apps/browser apps/recipes
   ```

   (For source builds, use your own uid/gid if you override `APP_UID`/`APP_GID` in the root `.env`; the published path keeps 1000.) The folders are the compose bind targets: downloads, the SQLite database, runtime data, per-task browser profiles, and the [user recipe overlay](CONFIGURATION.md#web-service-config) (it may stay empty: it only holds recipes you add or update yourself).

2. Create the app configuration the container reads read-only at `/apps/.env` (a missing file makes Docker create a *directory* instead, which breaks the mount). The build-from-source path copies the example from the checkout; the published-image path fetches it:

   ```bash
   # build from source: from the checkout
   cp apps/.env.example apps/.env
   # run the published image: without a checkout
   curl -fsSL -o apps/.env https://raw.githubusercontent.com/s-t-e-f-a-n/BillCollector/main/apps/.env.example
   ```

   Restrict the file to its owner and the container group (default GID 1000):

   ```bash
   sudo chgrp 1000 apps/.env
   chmod 0640 apps/.env
   ```

   Published images run as fixed UID/GID 1000; the published installer rejects nondefault `APP_UID`/`APP_GID` values. Source builds may set build-time `APP_UID`/`APP_GID` and must use matching ownership and group permissions. The container reads the group-readable file; only its owner and members of that group can read it. Then set `BW_API_URL` to the HTTP URL of your local `bw serve` API (e.g., `http://<local-ip>:8087`; it must resolve only to loopback/private addresses, HTTPS is refused). See [Vaultwarden and Bitwarden](CONFIGURATION.md#vaultwarden-and-bitwarden).

   When using an image release that includes Yily, add `YILY_READ_TOKEN` to this host-side file with a secure editor. Do not put the PAT in the project-root Compose `.env`; the mounted app config is read directly by the daemon. Set the Yily server URL and environment ID in onboarding or Settings. The installer does not prompt for the PAT.

3. Optionally, create a root `.env` with the compose variables - all of them have defaults, the file is optional: `TZ` (daemon calendar dates and cron schedules, default `UTC`), `BC_UI_PORT` (published UI port, default `8766`), `NTFY_HOST` (push server for the ntfy notifications, default `https://ntfy.sh`), `NTFY_BASE_URL` (LAN-absolute deep links, with the bundled ntfy), `NTFY_TOKEN` (optional access token for an authenticated push server), `GITHUB_TOKEN` (optional fine-grained PAT that unlocks the recipe editor's Contribute / Push one-click PR flow), `APP_UID`/`APP_GID` (source-build container identity; the published image is fixed at 1000).

   Set `TZ=Europe/Zurich`, for example, to use local dates and schedules. Compose reads `TZ` from the shell first, then the root `.env`; an unset or empty value uses `UTC`. The image imposes no timezone. Compose passes its resolved value into the container, so `TZ` in `apps/.env` cannot override it. For direct Python execution, an exported `TZ` wins over `apps/.env`. With `docker run`, pass `--env TZ=Europe/Zurich` or mount `apps/.env` read-only at `/apps/.env`. Docker does not automatically forward the host shell's `TZ`. If neither runtime source sets `TZ`, the daemon uses `UTC`. Use an IANA name such as `Europe/Zurich`; an invalid zone stops startup. After changing the Compose setting, recreate the daemon with `docker compose up -d billcollector` and check the task schedules.

## Run the published image instead (no clone, no build)

Prefer no git clone and no local build? The one-command installer does the
whole published-image path in one go - the data directories, `apps/.env`,
the seccomp profile, the compose file, the start, and the health check:

```bash
mkdir billcollector && cd billcollector
curl -fsSL https://raw.githubusercontent.com/s-t-e-f-a-n/BillCollector/main/install_published_image.sh | bash
```

It checks the host tools (docker with the compose v2 plugin, curl), uses the fixed
container UID/GID `1000` and asks for the vault API URL (`BW_API_URL`), then
starts the daemon (`docker compose up -d`) and waits for
`http://127.0.0.1:8766/_alive` (the published UI port is `BC_UI_PORT`,
default `8766`). The image is pinned in the fetched compose file (override
`BC_IMAGE` in a root `.env`); the published image tag follows the releases,
like the sample tag in the README. Re-runs are idempotent: an existing
`apps/.env` or `docker-compose.yml` is never overwritten, the existing
folders are kept, and the daemon is recreated in place.

After the installer reports `BillCollector is running`, open the UI port and
continue with [First start (both paths)](#first-start-both-paths). The
manual steps - what the installer runs - are below.

### Manual steps (what the installer runs)

The one-command installer does all of the steps below in one go (host tool
checks, fixed-identity validation, the data folders, `apps/.env` with
`BW_API_URL`, the seccomp profile and compose file fetch, `up -d`, the
`/_alive` check) - the one-liner and its semantics are above. The manual
steps are what it runs, for when you want each step visible. The [host
setup](#host-setup-both-paths) covers the data folders and `apps/.env` both
steps need.

1. Pull the prebuilt image. The sample tag in the docs is updated with each release:

   ```bash
   docker pull ghcr.io/s-t-e-f-a-n/billcollector:v0.10.0
   ```

2. Save the compose file below as `docker-compose.yml` in the project folder. It is the reference service from the repository's `docker-compose.yml` without its `build:` section; the pinned Chromium seccomp profile it references is fetched from the repository too:

   ```bash
   mkdir -p docker
   curl -fsSL -o docker/chromium-seccomp.json \
     https://raw.githubusercontent.com/s-t-e-f-a-n/BillCollector/main/docker/chromium-seccomp.json
   ```

   ```yaml
   services:
     billcollector:
       image: ghcr.io/s-t-e-f-a-n/billcollector:v0.10.0
       container_name: billcollector
       restart: unless-stopped
       init: true
       security_opt:
         - seccomp=./docker/chromium-seccomp.json
       command: ["python3", "-m", "billcollector", "serve"]
       environment:
         TZ: ${TZ:-UTC}
         BC_UI_HOST: "0.0.0.0"
         NTFY_HOST: ${NTFY_HOST:-https://ntfy.sh}
         NTFY_TOKEN: ${NTFY_TOKEN:-}
         GITHUB_TOKEN: ${GITHUB_TOKEN:-}
         BC_RECIPE_EXTRA_DIR: /apps/recipes
       ports:
         - "${BC_UI_PORT:-8766}:8000"
       volumes:
         - ./apps/.env:/apps/.env:ro
         - ./apps/Downloads:/apps/Downloads
         - ./apps/db:/apps/db
         - ./apps/data:/apps/data
         - ./apps/browser/profiles:/apps/browser/profiles
         - ./apps/recipes:/apps/recipes
       extra_hosts:
         - "host.docker.internal:host-gateway"
       healthcheck:
         test: ["CMD", "python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/_alive', timeout=5)"]
         interval: 30s
         timeout: 10s
         retries: 3
         start_period: 30s
   ```

   (With a checkout of the repository you do not need this file: use the reference `docker-compose.yml` plus a small override that sets the `image:` and resets the `build:` section to null.)

3. Start the daemon and check the health endpoint:

   ```bash
   docker compose up -d
   curl --fail --silent --show-error http://127.0.0.1:8766/_alive
   ```

   The published image is built with the default container user (UID/GID 1000); give that identity ownership of the folders as in the [host setup](#host-setup-both-paths). The published installer rejects nondefault `APP_UID`/`APP_GID` values because the prebuilt image identity cannot be changed at runtime.

## Prepare a fresh checkout

```bash
git clone https://github.com/s-t-e-f-a-n/BillCollector.git
cd BillCollector
git rev-parse HEAD
mkdir -p apps/Downloads apps/db apps/data apps/browser/profiles apps/recipes
cp apps/.env.example apps/.env
```

(No clone and no local build? Use [Run the published image instead](#run-the-published-image-instead-no-clone-no-build) above.)

The `mkdir` and `cp` above are the [host setup](#host-setup-both-paths) for
this checkout - see there for the rationale (create the folders before the
first `up`, create the file before Docker does it as a directory).

Record the revision with your installation notes. In `apps/.env`, replace the
`BW_API_URL` placeholder with the private HTTP URL of your **bw serve API**.
For an API on the Docker host, use `http://host.docker.internal:8087` if its
actual listening port is 8087. `127.0.0.1` inside the daemon container refers
to that container. Set `BW_API_HOST` only if the API requires a different HTTP
Host header; see [vault transport](vault_transport.md).

Keep `apps/.env` readable only by its owner and the daemon's primary group:
`sudo chgrp 1000 apps/.env && chmod 0640 apps/.env` (for this source-build path,
substitute the build-time `APP_GID` if it differs from 1000). For Yily, add the
read-only `YILY_READ_TOKEN` to this file with a secure editor; configure the Yily URL and
environment ID in Settings. Compose mounts the file read-only and the daemon
loads it directly, so the PAT does not need to be passed through Compose's
root `.env` or `environment:` mapping.

The default container UID/GID is `1000:1000`. Give that identity write access
to the five new data directories (the fifth, `apps/recipes`, is the user
recipe overlay and may stay empty) - the command is in the [host
setup](#host-setup-both-paths) above.

For a source build, if you choose another UID/GID, set `APP_UID` and `APP_GID`
in the root `.env` and use those values for ownership. Keep the application `apps/.env` distinct
from the optional root `.env`: the former configures the vault; the latter
supplies Compose substitutions (the variables are listed in the [host
setup](#host-setup-both-paths)). Do not copy the remote-deployment placeholders
from the root `.env.example` for this local setup.

## Build, start and check

For a first check on the Docker host, use this override. It replaces the
reference container name and image tag, and replaces the port list with one
loopback UI port. It does not publish
noVNC ports. The `TZ: ${TZ:-UTC}` line passes the zone from the root `.env`
(see [Host setup (both paths)](#host-setup-both-paths)) into the container.
[`!override`](https://docs.docker.com/reference/compose-file/merge/#replace-value)
requires Docker Compose 2.24.4 or later.

```bash
cat > compose.local.yaml <<'YAML'
services:
  billcollector:
    container_name: !reset null
    image: billcollector-local:quickstart
    environment:
      TZ: ${TZ:-UTC}
    ports: !override
      - "127.0.0.1:8766:8000"
YAML
docker compose -p billcollector-local -f docker-compose.yml -f compose.local.yaml config --quiet
docker compose -p billcollector-local -f docker-compose.yml -f compose.local.yaml up -d --build billcollector
docker compose -p billcollector-local -f docker-compose.yml -f compose.local.yaml ps
curl --fail --silent --show-error http://127.0.0.1:8766/_alive
```

Expected: the service starts and the health endpoint returns HTTP 200.
This proves the daemon is alive. It does not prove vault access or collection.
Open `http://127.0.0.1:8766/login` on the Docker host. If `BC_UI_PASSWORD` is unset, use the one-time `/login?setup=…` URL printed once in the daemon console (or paste its token), set the UI password, and sign in again.
Finish onboarding:

1. **Vault:** save the API URL and optional Host header, then use **Check**.
   A saved non-empty value takes precedence over `apps/.env`.
2. **Tasks:** enable the task you want to test (keep the others disabled;
   the shipped INI files contain no active personal accounts). Use
   **Check vault items** to verify each task's vault item - the row states
   are actionable (e.g., create an item named exactly `ExampleMobile Home`,
   or rename the matches so exactly one exists) - and **Install** the recipe
   from the catalog for a task whose recipe file is missing.
3. **First run:** pick the enabled task and press **Run now**, or
   **Skip and run later** and run it from the dashboard.
4. **Finish:** check the summary, then finish onboarding.

The UI password protects the daemon UI. The UI session authenticates the
noVNC live view too - there is no separate channel: the per-run live view is
served by the daemon on the UI port at `/vnc/<port>/`.

## Build from source

For a permanent installation (maintainer, NAS, and development setups), in the
[fresh checkout](#prepare-a-fresh-checkout), on your Linux console enter
`docker compose up -d --build` which builds the docker image
`billcollector:latest` from the root `Dockerfile` and starts the daemon
(`python3 -m billcollector serve`). The image runs as a non-root user (UID/GID
1000, overridable at build time with the `APP_UID`/`APP_GID` build args).

Python dependencies are validated during the image build. The final container
does not include `pip` or `wheel`; update `apps/requirements.txt` and rebuild
the image when changing dependencies. Local virtual environments keep their
installers.

The image keeps Ubuntu's noVNC browser assets in `/usr/share/novnc` and serves
them through the existing websockify process. The package copyright is retained
at `/usr/share/doc/novnc/copyright`. A separate build stage extracts these
files without installing the noVNC package's Node.js and Pillow tooling. The
browser client and live view stay available. Copied assets are not registered
in the runtime dpkg inventory, so an OS-package scan does not track noVNC
itself. Check the build's downloaded noVNC version when updating this client.

## First start (both paths)

1. Open the published UI port in your browser (default `http://<your-host>:8766/`). Without `BC_UI_PASSWORD` in `apps/.env`, the daemon console prints a one-time `/login?setup=…` URL once; open it or paste its token into the first-start form, set the password, and sign in again. With `BC_UI_PASSWORD`, sign in directly. Non-loopback access also requires `BC_UI_ALLOWED_HOSTS` (and `BC_UI_ALLOWED_ORIGINS` behind a reverse proxy).

2. Walk the **onboarding wizard** (every step is skippable - fix it later in Settings): check and save your vault API URL; review the imported tasks (or add a new one), verify their vault items (**Check vault items** names the exact item to create or rename), **Install** a missing recipe from the catalog where it lists the service (else note the manual-mode hint), and enable the tasks the daemon should run on schedule; run the first collection (**Run now** for the picked enabled task) or **Skip and run later**; then finish.

3. Collect your first document: if you skipped the wizard's first run, press **Run now** for an enabled task on the **Dashboard** - watch the run live (session page, noVNC tab) until it reaches `success`; the document appears on the Downloads page and in the consumer folder. Every step is driven from the browser, no shell access to the daemon needed.

## Collect the first document

For a real account, first confirm the vault item and recipe match (the
wizard's **Check vault items**, or the dashboard toolbar's **Check setup**
for the aggregated answer: the vault and catalog state plus each task's
vault item, recipe, and login-block state). A task with service
`ExampleMobile` and account `Home` looks up the item `ExampleMobile Home`.
The portal URL comes from the recipe's `goto` step, not from the item's URI.
Keep unrelated tasks disabled.

Press **Run now** for that single task (the wizard's First run step enqueues
the same run). A disabled task can run manually without changing its
schedule. Inspect the task and run pages:

- A successful run ends as `success` and has at least one successful download.
- The Downloads page lists the file. The default host path is `apps/Downloads`.
- If the run pauses, use the [symptom guide](TROUBLESHOOTING.md). Do not repeat
  submissions merely because the page appears slow.

Open the expected document locally. Check its identity and content before
configuring a schedule. File creation does not prove delivery to Paperless or
another archive: the bundled consumer registry is empty. Configure and verify
that downstream integration separately.

For a credential-free check first, use the [synthetic recipe proof](RECIPE_AUTHORING.md#test-without-a-real-account).
It proves recipe execution and downloads against loopback fixtures. It does not
qualify a provider or the complete Docker onboarding path.

To stop this fresh instance without removing its bind-mounted data:

```bash
docker compose -p billcollector-local -f docker-compose.yml -f compose.local.yaml stop billcollector
```

## Limits and pending work

- Recipe storage (issue #27 F02, resolved by the user recipe overlay): the
  reference Compose file mounts `apps/recipes` as the overlay
  (`BC_RECIPE_EXTRA_DIR`). A per-service file there shadows the built-in
  recipe of the same name, and the UI recipe editor saves into it, so a
  synthetic UI edit survives container recreation with identical content.
  Built-in recipes stay maintainer-owned and update with the image; a shadow
  keeps winning across image upgrades until you update or delete it (no
  auto-merge). The mounted folder is the durable store (export = copy the
  directory); **Save** writes the local recipe file only (it never commits),
  so per-edit git history is yours to keep by mounting a git checkout and
  committing your own edits. See [Adding or updating recipes via the mounted
  directory](RECIPE_AUTHORING.md#adding-or-updating-recipes-via-the-mounted-directory).
- Broader pre-run method validation (C3/F08) and empty-run semantics must be
  checked against the public version you install. Do not assume approval means
  integration.
- The current runner can report `failure` when there are no documents. The
  default filename path can also be reused by later downloads. Keep the first
  check isolated from an existing document archive.

Until those items are integrated and verified, this is a local first-check
procedure. A permanent deployment and a real-provider collection require their
own acceptance proof.
