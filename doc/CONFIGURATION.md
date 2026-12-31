# Configure BillCollector

## Daemon Mode

The daemon is BillCollector's primary mode: `python3 -m billcollector serve` (the `command` of the compose service). It binds to `127.0.0.1:8000` by default (`--host`/`--port`, or `BC_UI_HOST`, override both) - inside the container `BC_UI_HOST=0.0.0.0` makes the UI reachable from the LAN.

On the first start (while the task list is still empty), the `[Playwright]` sections of `bc_default.ini` and `bc_test.ini` are imported as tasks - each (service, user) pair becomes one task, initially **disabled**, with a default monthly cron (`0 0 1 * *`). You enable a task and set its cron schedule per task from the UI; the Task table in the database is the source of truth, and the daemon rebuilds its scheduler jobs from it on every start (a missed run coalesces into a single catch-up run).

### Environment Variables

`apps/.env` (mounted read-only at `/apps/.env`) is the app configuration; the compose service additionally sets `BC_UI_HOST`, `NTFY_HOST`, `NTFY_TOKEN` and `GITHUB_TOKEN` itself (these win over the file):

- `BW_API_URL=<http-URL of your local bw serve API, e.g., http://<local-ip>:8087>`; it must resolve only to loopback/private addresses, HTTPS is refused
- `BW_API_HOST=127.0.0.1:8087` (optional): Host header for a `bw serve` in another container
- `BC_UI_HOST`: daemon UI bind host (default `127.0.0.1`; set `0.0.0.0` inside the container)
- `BC_UI_ALLOWED_HOSTS`: comma-separated exact Host-header names/IPs in addition to loopback (no wildcards or URL paths). Required for non-loopback access, e.g. `nas.local,192.168.1.20`; untrusted Host headers receive HTTP 400
- `BC_UI_ALLOWED_ORIGINS`: comma-separated exact `scheme://host[:port]` origins allowed behind a reverse proxy, e.g. `https://nas.local`. Browser Origin/Referer values must otherwise match the request's scheme and Host; WebSocket upgrades always require a matching Origin
- `BC_UI_COOKIE_SECURE=1` (optional): adds the `Secure` flag to the session cookie; enable it when the UI is served exclusively over HTTPS
- `BC_PROFILE_ROOT`: root for per-task browser profiles. Generated path segments use the canonical service-key character set; unsafe or overlong username characters produce a stable sanitized name with a short SHA-256 suffix. Profile reset/delete resolves the stored target and refuses the root itself, outside-root paths and symlink escapes before any recursive deletion
- `BC_UI_PASSWORD` (optional): seeds the UI password hash on the first start (a hash set via the UI is never overwritten). Without it, the console prints a one-time `/login?setup=…` URL once; the token is required before the first password can be set, and a fresh login is required afterwards
- `NTFY_HOST`: push server for the ntfy notifications (default `https://ntfy.sh`)
- `GITHUB_TOKEN` (optional, compose only): a fine-grained GitHub PAT (contents: write + pull requests: write on the recipes repo) that unlocks the recipe editor's one-click Contribute / Push PR flow; unset or empty keeps the button hidden (the copy-paste PR summary stays available)
- `BC_CHROMIUM_ARGS=--disable-software-rasterizer`: dev-host launch workaround only; leave unset for stock behavior
- `BC_BROWSER_CHANNEL=chrome`: launch the installed browser binary (e.g. `google-chrome-stable`) instead of the bundled Chromium build; leave unset for stock behavior. The Docker image ships Google Chrome, so the `chrome` channel is available out of the box; on a bare host the channel binary must be installed first. Useful for bot-challenged portals (e.g. freenet's Cloudflare) that flag the bundled Chromium build
- `BC_BOURSE_DIRECT_LOGIN_INTERVAL_SECONDS` (optional): environment fallback for the shared Bourse Direct login clock; default `60`, minimum `60`, maximum `3600`
- `BC_BOURSE_DIRECT_DOCUMENT_INTERVAL_SECONDS` (optional): environment fallback for the shared Bourse Direct document clock; default `5`, minimum `5`, maximum `3600`
- `BC_RECIPE_ALLOW_INSECURE_HTTP=1` (optional, explicit opt-in): permits public `http:` recipe `goto` URLs and browser requests. Private, loopback, link-local and local-hostname destinations are always rejected; there is no production private-network opt-in. Loopback fixtures use test-scoped policy monkeypatching instead. Leave unset for the default public-HTTPS-only policy
- `VAULT_HOST` is no longer used, see [vault_transport.md](vault_transport.md)

The vault API can also be configured from the UI (the onboarding wizard's vault step or the Settings page, fields `vault_api_url` / `vault_api_host`): a non-empty Settings value wins over the environment, so a wrong URL can be fixed from the browser even though `apps/.env` is mounted read-only. An empty value falls back to the environment (legacy env-only deployments are unchanged).

The daemon has one global credential provider (`credential_provider`, default `vaultwarden`). Onboarding, Settings, setup checks, automatic and manual runs, and recipe review use the selected adapter rather than embedding provider HTTP details in each caller. Future providers implement the same contract; Vaultwarden remains the first adapter and the deprecated batch path remains Vaultwarden-only. Task identity is still the exact stored `(service, user)` pair.

Provider-backed credentials expose `uris` (every login URI) and retain `uri` only as the first-URI compatibility field. A provider may return an empty `uris` tuple at fetch time when its mapping makes URI metadata optional; that does not authorize recipe-driven credential input. Recipe `fill` and OTP `press` fail closed until the actual target frame matches a supplied URI under H-1. An independently validated recipe `goto` start URL does not relax that later check. Synthetic test mappings without provider metadata are outside the provider contract. Vaultwarden API URL/Host values are forwarded through scoped transport, so provider calls do not mutate process-wide `BW_API_URL` or `BW_API_HOST`; older direct/environment callers retain their legacy fallback.

### Bourse Direct request pacing (issue #80)

**Settings → General & Schedule → Bourse Direct request pacing** configures two independent installation-wide clocks. Every task using a prepared Bourse Direct candidate shares them; unrelated recipes never call the pacer.

| Clock | Settings key (wins when non-empty) | Environment fallback | Default and allowed range |
|---|---|---|---|
| Login | `bourse_direct_login_interval_seconds` | `BC_BOURSE_DIRECT_LOGIN_INTERVAL_SECONDS` | `60` seconds; `60`–`3600` |
| Document | `bourse_direct_document_interval_seconds` | `BC_BOURSE_DIRECT_DOCUMENT_INTERVAL_SECONDS` | `5` seconds; `5`–`3600` |

Blank Settings values use the environment, then the default. Values are read at each protected dispatch, so changes apply without a restart. Invalid values identify their keys and reject the whole General tab save without writing any of its fields. Fractional values are rounded up to whole milliseconds.

The protected action's timeout includes its pacing wait. The shipped Bourse Direct YAML therefore allows **70,000 ms per login phase**; a shorter budget can expire before dispatch. Any external-catalog recipe must carry a compatible login budget before real-portal qualification.

A missing clock causes a full-interval first wait. Reservations use short SQLite compare-and-swap transactions; sleeping occurs outside the transaction and every wakeup re-reads the clock. Reservation slots are separated by the configured interval and timestamps never move backwards. Deadline expiry before the reserved slot means zero dispatch. Stored-session proof and verify-only resume bypass pacing; the single explicit login retry shares the same clock.

Native candidate login submits, explicit retry submits, original/PDF reads, statement HTML reads marked `paced=True`, statement account submissions marked `paced=True`, and statement-period submissions use these clocks. Notice HTML, calendar navigation, manual operator submissions, and unrelated recipes remain unpaced. See the [adapter contract](BOURSE_DIRECT_ADAPTER.md#request-pacing-issue-80) for the exact dispatch boundary.

For upgrades from flowcool's fork, stop the old writer before opening the migrated database. When legacy evidence exists, an idempotent seed reads:

- legacy Settings `login_request_interval_seconds` (default `60`, allowed `60`–`3600`) and `document_request_interval_seconds` (default `5`, allowed `0.1`–`3600`), with missing/empty values selecting the defaults;
- `BC_DATA_DIR/runs/bourse-direct-rate.json` and `bourse-direct-document-rate.json` (default `APP_DIR/data/runs/`), each containing `{"at": <Unix seconds>}` with optional fractional seconds.

The seed rounds timestamps up to milliseconds, keeps the later official/legacy reservation, and preserves the higher legacy, official-floor, or current official interval. It never lowers an existing Settings or environment-derived value and never modifies the legacy files. Reopening the database repeats the seed without changes. Missing or malformed files are ignored conservatively; without a usable reservation, the full first wait applies and higher Settings must be carried forward explicitly. Real-portal pacing qualification remains a separate release gate.

### Optional Yily provider

Yily is an opt-in, read-only provider for daemon runs. Vaultwarden remains the default and its settings are retained when switching providers. Configure the server URL and environment ID in Settings or onboarding; values saved in Settings override `YILY_API_URL` and `YILY_ENVIRONMENT_ID` from the host-side `apps/.env` or process environment. Keep the read-scoped `YILY_READ_TOKEN` only in that host-side file or the daemon process environment. The browser and Settings database never receive the PAT. Use a dedicated Yily environment for BillCollector and a read-only PAT scoped to it; the token can read every variable its Yily scope grants access to, so its blast radius is the whole selected environment. Rotate it in Yily and replace the host-side value, then restart the daemon.

Both reference Compose files mount `apps/.env` read-only at `/apps/.env`; the daemon loads it directly, so Yily variables do not need to be copied into Compose's `environment:` mapping or the project-root `.env`. Keep the host file mode at `0640`, owned by the editing user and grouped to the container's primary GID. Published images run as fixed UID/GID 1000; the published installer rejects nondefault `APP_UID`/`APP_GID` values. Source builds may set build-time `APP_UID`/`APP_GID` and must use matching ownership and group permissions. For manual published setup, use `sudo chgrp 1000 apps/.env` followed by `chmod 0640 apps/.env`; for source builds, replace `1000` with the build-time `APP_GID`. The published-image installer applies these permissions on initial setup and reruns and refuses symlinked or non-regular config files. The installer does not prompt for the PAT; add it with a secure editor. Yily remains daemon-only, so the legacy `BillCollector.sh` batch wrapper is not a Yily runtime path.

For each exact stored task `(service, user)` pair, create `USERNAME` and `PASSWORD` variables with these names shown in the UI. Optional fields are `URI`, `TOTP_SECRET`, `TOTP_ALGORITHM`, `TOTP_DIGITS`, and `TOTP_PERIOD`. Names use `BC1_<uppercase SHA-256 hex>_<FIELD>`, hashing the exact UTF-8 service and username strings separated by one NUL byte; an empty username is valid. Do not trim or change case in task identities. Username and password values must be non-empty. TOTP defaults to SHA-1, six digits, and 30 seconds; supported overrides are SHA-1/SHA-256/SHA-512, six/eight digits, and 30/60 seconds. BillCollector reads the TOTP seed only when it needs a fresh code and does not store or return the seed.

Use an HTTPS Yily URL with normal TLS verification. Plain HTTP is accepted only for literal loopback IP addresses. URLs with embedded credentials and redirects are refused. Configure the selected provider only after all enabled tasks are ready; switching back to Vaultwarden keeps its saved configuration. Yily does not need the **Sync vault** action because it does not use the Bitwarden cache.

### AI assistance (opt-in)

**Settings → Display & System → AI assistance** configures the on-demand recipe-repair assistant:

| Setting | Default and precedence |
|---|---|
| `llm_url` / `llm_model` | Empty (assistant off). `BC_LLM_URL` / `BC_LLM_MODEL` are used when the corresponding Settings value is blank; URL and model must be set together. Explicit CLI flags are applied before that pair validation. |
| `llm_timeout_seconds` | Positive integer, default `120`; `BC_LLM_TIMEOUT_SECONDS` is the environment fallback. |
| `llm_key_source` | `environment` (default) or `vault`; `BC_LLM_KEY_SOURCE` is the environment fallback. |
| `llm_vision_enabled` | `false`; `BC_LLM_VISION_ENABLED` is the environment fallback. |

A non-empty Settings value wins over the environment per key. Environment mode reads `BC_LLM_API_KEY` at use time. Vault mode requires an unlocked vault and exactly one item named **BillCollector LLM** with exactly one non-empty custom field named `api_key`; missing, duplicate, locked, or unreachable states are errors and never fall back to the environment key. API keys are not stored in Settings, SQLite, or logs. Unauthenticated local endpoints need no key.

The default evidence is the current recipe plus pause text/DOM. An external endpoint receives that evidence, so a local/LAN endpoint is recommended for sensitive portals. Vision is a separate opt-in: a pause screenshot is included only when every resolved address belongs to `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `127.0.0.0/8`, `fc00::/7`, or `::1/128`. URL userinfo is rejected, connections use the validated addresses, environment proxies are ignored, and redirects are refused. HTTPS keeps the original SNI hostname and default certificate verification. A non-local endpoint, invalid address, or missing screenshot data falls back to text/DOM only.

AI output is untrusted input, not an autonomous operator. Restricted proposals still require full recipe validation, human diff review, and exactly-one-visible locator probes before AI-assisted Save & Resume. CAPTCHA/anti-bot bypass and autonomous browser actions, saves, resumes, or retries are out of scope. Canned responses and transport tests do not prove model judgment; real-model text/DOM and vision smoke tests remain release gates.

### Container Semantics

From the compose file (`docker-compose.yml`):

- **UI port** `${BC_UI_PORT:-8766}:8000` - the daemon UI.
- **noVNC live view** - no separate noVNC ports: the per-run live view is served by the daemon at `/vnc/<port>/` on the UI port, authenticated by the UI session (one loopback-bound websockify port per allocated Xvfb display, `6080 + (display - display_start)`, reached through the daemon's `/vnc/<port>/websockify` tunnel).
- **Volumes**: `./apps/.env` (read-only), `./apps/Downloads`, `./apps/db`, `./apps/data`, `./apps/browser/profiles` (profiles only - mounting all of `apps/browser` would hide the Chromium build installed in the image), `./apps/recipes` (the user recipe overlay, read-write - the UI recipe editor saves there).
- **`host.docker.internal:host-gateway`** - reach host-local services (Vaultwarden, `bw serve`, the mock portal) from the container as `http://host.docker.internal:<port>`. Vaultwarden itself stays a prerequisite in its own compose stack.
- `restart: unless-stopped`, `init: true`, a health check on `/_alive`, and the non-root user from the `APP_UID`/`APP_GID` build args for source builds; the published image uses fixed UID/GID 1000.

## Vaultwarden and Bitwarden

First and once, for the basic configuration you need to adapt the `.env` file located in the `/apps` folder. Use the `.env.example` as a template (the [quick start](QUICKSTART.md) does this):

- `cp apps/.env.example apps/.env`
- The Docker wrapper mounts `apps/.env` read-only at `/apps/.env`; credentials are excluded from the image and Python retains dotenv quoting/interpolation. For direct `docker run`, mount the same file read-only. `.env` changes take effect at the next run without a rebuild. Built-in INI files and recipes are baked into the image and update with it (the legacy batch path still needs a rebuild for changes - legacy step 4 of the [legacy batch mode](MIGRATION.md#legacy-batch-mode-deprecated)); to add or shadow a per-service recipe without a rebuild, use the user recipe overlay (the `apps/recipes` folder mounted by the reference Compose deployment).
- define the .env-variables:
  - `BW_API_URL=<http-URL of your local bw serve API e.g., http://<local-ip>:8087>`; it must resolve only to loopback/private addresses, HTTPS is refused
  - `BW_API_HOST=127.0.0.1:8087` (optional): Host header for a `bw serve` in another container
  - `VAULT_HOST` is no longer used, see [vault_transport.md](vault_transport.md)

The vault API can equally be configured from the UI (wizard or Settings; [Daemon Mode → Environment Variables](#environment-variables)).

### Sync cache after a vault change

Credential changes made in the Vaultwarden Web UI can be served stale by the Bitwarden API's sync cache. If a run keeps using a value you changed in the Web UI, or a newly created item is not found, force a resync of the `bw serve` cache. In the UI, press **Sync vault** in the System panel (header **System** pill → "Check setup") or in Settings → Vault: it triggers the resync and immediately re-runs the setup check, so the new vault state shows up in the panel within ~20 s. For headless operation (or as a fallback), force the resync from the shell:

```bash
curl -sX POST "$BW_API_URL/sync?force=true"
# expect: {"success":true, "data":{"title":"Syncing complete."}}
```

## Web Service Config

The BillCollector configuration for each web service from which you want to retrieve documents consists of three parts:

1. A Vaultwarden entry provides the login data for each of your private web service login:
   - `Name`: name of the web service
   - `User Name`: your secret login name to the web service
   - `Password`: your secret password to the web service
   - (optional and dependent on the web service) `TOTP`: key from your web service
   - `URI 1`: the web service's web address where BillCollector should start from; at least one login URI is required for automatic credential fills. Every configured login URI is checked before credential input: scheme and effective port must match the actual target frame, and the host must match exactly or share the same eTLD+1

2. A list of service entries in `/apps/bc_default.ini` represents the script for collecting all bills:
   - Under the `[Playwright]` section, enter line by line the name of the web service matching the `Name` of the service's entry in Vaultwarden (1).
   - For web services where you have more than one login data for (e.g., family members having different accounts at the same mobile phone provider) you can enter the line in the following format: `<Name of web service>=<your name>, <additional name>`.

     *Example ini script (synthetic names - replace with your own services
     and accounts):*

     ```ini
     [Playwright]
     ExampleMobile=John, Jane
     ExampleUtility=
     ```

   In daemon mode this INI list is the starting point for the task list: it is imported into the Task table on the first daemon start (or via **Import from INI** in the wizard), and from then on the per-task cron and enabled state live in the UI, not in the INI.

3. A YAML recipe defines the browser automation, which typically starts at login and ends at the download of the wanted document from the web service portal:
   - The recipes follow the naming convention `recipe-pw__<serviceName>.yaml` where `<serviceName>` is the service's `Name` from Vaultwarden in lower case with spaces replaced by underscores (e.g., `Freenet Mobilfunk` -> `recipe-pw__freenet_mobilfunk.yaml`). Where they live - the engine ships the schema and the `test*` mock-portal recipes, the real-portal recipes live in the official catalog, and the user overlay shadows both - is covered in [Where recipes live](#where-recipes-live).
   - The basic concept of the BillCollector recipes is summarized as follows:
     - YAML format
     - One recipe per web portal identified by the yaml element `serviceName` and its filename `recipe-pw__<serviceName>`.
     - Each recipe is structured in numbered `steps`, executed in ascending `step` order.
     - Each step is a chain of `methods`: Playwright Page/Locator calls executed in order. Locator methods (`locator` for CSS selectors, `get_by_role`, `get_by_label`, `get_by_text`, `get_by_title`, `get_by_placeholder`, `get_by_test_id`) yield a locator that is chained into the following action (`click`, `fill`, `press`, `first`). Page-level methods include `goto` (open the start URL), `content_frame` (enter an iframe) and `close`.
     - Downloads: a step with the `expect_download` method wraps the nested `steps` that trigger the download; the file is saved into the Downloads folder. A re-downloaded file that is byte-identical to one already tracked for the same task (same sha256) is recorded as a duplicate and the consumer hook is not re-run for it. An opt-in `notice_identity` step option switches a download step from byte-hash deduplication to source-scoped identity plus a conservative PDF revision digest; see [notice identity](NOTICE_IDENTITY.md).
     - Bounded pagination: use one page locator followed by `click_until_absent`. Its single options object requires `progress_selector`, `max_clicks`, and `timeout_ms`. `timeout_ms` is the total browser-action budget. Every click must increase the visible progress count or make the pager absent or hidden. This action supports cumulative "load more" controls. It rejects page-replacement pagination and virtualized lists because their visible item count does not increase. For monthly replacement calendars, use the daemon's [replacement_calendar action](REPLACEMENT_CALENDARS.md).
     - Bounded collections: use one page locator followed by `download_all`. Its single options object requires `key_attribute`, `max_items`, `timeout_ms`, and `event_window_ms`. `timeout_ms` bounds the browser actions and observations for the whole collection. Persistence (`save_as`, hashing, consumers, and SQLite) remains synchronous and cannot be preempted by that browser deadline. `event_window_ms` is the full attribution window observed after each click, so `timeout_ms` must exceed the actual item count multiplied by `event_window_ms`, with additional time for browser actions. The engine reports the required and remaining budgets before its first click when the minimum attribution-window budget cannot fit. The key must be non-empty and unique for every item. The ordered key set must remain stable while each control produces exactly one download. `download_all` also rejects a suggested filename already saved earlier in the run instead of overwriting it. The opt-in `allow_empty` (default off) completes an empty listing with zero records and proves the window empty for the run outcome; without it an empty listing fails closed as before.
       Set optional `unpack: pdf` to save one bounded regular PDF from a ZIP transport.
       See the [ZIP transport contract](RECIPE_AUTHORING.md#pagination-empty-lists-and-downloads).
     - Collection actions are terminal steps. They cannot be nested below `expect_download` or use `graceful: true`. Their explicit bounds prevent silent truncation and automatic retry after partial side effects. An operator-requested resume of `download_all` skips the stable item keys already persisted by that step and processes only the remaining items.
     - Variables: `{{USERNAME}}`, `{{PASSWORD}}` and `{{OTP}}` (all three from Vaultwarden, linked to the web service) are substituted at run time.
     - **Daemon date variables** (issue #26): `{{TODAY}}`, `{{DATE_TO}}`,
       `{{DATE_FROM}}`, and `{{TODAY-Nd}}` / `{{TODAY+Nd}}` expand inside
       any method argument string, including nested lists and dictionaries.
       Dictionary keys stay unchanged. Date placeholders work inline;
       credential placeholders are restricted to exact `fill` values (OTP also
       as an exact `press` key). Replacement values are never parsed a second time.
       Each task has a **Date window (inclusive days)**, default 90:
       `DATE_TO = TODAY`, `DATE_FROM = TODAY - (window - 1)` calendar days.
       `TZ` selects the daemon date and scheduling timezone; absent `TZ` means
       UTC, and an invalid zone is rejected. One instant is captured before
       browser launch and remains fixed through retries and interactive resume.
       Output defaults to `YYYY-MM-DD`; a suffix such as
       `{{DATE_FROM|%d/%m/%Y}}` allows only `%Y`, `%m`, `%d`, `%%` and literal
       separators `-`, `/`, `.`, `_`, or ASCII space. A format must contain a
       date directive. Dates must stay within `0001-01-01` to `9999-12-31`.
       Unknown variables, malformed delimiters, invalid formats and date overflow
       fail before browser or vault access. Errors identify the argument location
       without its value. The daemon recipe editor shares the syntax validator.
       On the task detail page, **Start date for this run** accepts a strict
       `YYYY-MM-DD` no later than `DATE_TO`. It replaces only `DATE_FROM`,
       stays in memory through resume and is never saved or replayed on restart.
       The next run uses the normal window. Legacy batch date handling remains
       unchanged; credential-sink, `goto` and credential-origin policies are
       shared by daemon and legacy validation/dispatch.

       Each task also has **Stale after days**, default 40. Blank means NULL and
       0 disables only the staleness check; drift and redesign checks continue.
       Incremental runs compare visible offered inventory, a structural DOM
       fingerprint, and a normalized top-20 row-label digest with the accepted
       baseline. Warnings are non-fatal and never advance that baseline by
       themselves. Only the latest active warning can be accepted, and acceptance
       advances just its own aspect. Zero or multiple eligible snapshots show a
       neutral **baseline not evaluated** state rather than choosing one silently.
       See [Collection baseline and staleness](BASELINE.md) for the exact
       algorithms, storage, and acceptance state machine (issues #24 and #50).

     - `graceful: true` on a step: a failure of that step is recorded (log + DB) and the run continues with the next step; without it, a failure aborts the service's run (after three attempts, in daemon mode the run pauses for your help instead - see [the web UI](WEB_UI.md#pausing-a-stuck-run)).
     - A `wait_user` step: an explicit pause point for operator input (e.g., a CAPTCHA you have to solve by hand). It can carry an optional `prompt` and an optional `until` locator (the pause completes when that element appears, or on resume); the step is consumed, not re-executed.
     - There is a YAML schema named `recipe-pw-schema.yaml` which includes the rules to be followed by the YAML recipes. In daemon mode, validation goes beyond the schema: every method chain is checked against the closed safety surface (method names against the allowlist, argument names and types against the installed Playwright, properties, reserved `wait_user` options, control-word and document gates), credential sinks and `goto` destinations are restricted, and unknown methods and unsupported variables are rejected before vault or browser access, with errors that identify the service and step without argument values - the supported surface is documented in the [recipe method contract](RECIPE_METHODS.md).
     - In daemon mode the recipe can also be edited in the UI [recipe editor](WEB_UI.md#recipe-editor) (schema and method-chain validation) - handy when a portal changes and a paused run links you straight to the failing recipe.
     - In the reference Compose deployment, `apps/recipes` is mounted as a **user recipe overlay** (`BC_RECIPE_EXTRA_DIR`): a file of the same name shadows the built-in recipe, and the UI editor saves into it, so recipes can be added or updated without a rebuild - see [Adding or updating recipes via the mounted directory](RECIPE_AUTHORING.md#adding-or-updating-recipes-via-the-mounted-directory).

### Browser egress

Automatic, manual and legacy browsers share a loopback-only HTTP/CONNECT proxy and a Playwright route barrier. The default policy allows public HTTPS only; `BC_RECIPE_ALLOW_INSECURE_HTTP=1` explicitly permits public HTTP as well. Every connection resolves the destination and rejects loopback, link-local, private, reserved, multicast and `host.docker.internal` targets, including a hostname with mixed public/private answers. The proxy connects to the validated IP rather than resolving the hostname again, redirects and download URLs are revalidated, and non-HTTP(S) routes are aborted. There is no production private-network opt-in; loopback regression fixtures monkeypatch the policy only inside the test process.

Manual sessions launch only `about:blank` in argv. The selected start URL is validated before launch, then navigated after the CDP route barrier is attached and kept for the whole session. Browser permissions are cleared explicitly, including clipboard-read/write, and the X11 clipboard is cleared at run end. Each run's random VNC password is stored separately from general Run rows, shown only on the authenticated live-session page, and deleted with its mode-0600 auth file in the mode-0700 `vnc-auth` directory outside `/runfiles`.

### Where recipes live

- **In the engine** (`apps/recipes_playwright`): the YAML schema (`recipe-pw-schema.yaml`), the `test*` mock-portal recipes (the regression suite and the onboarding check run against the bundled mock portal, which never changes), and the Bourse Direct recipe YAML, which ships with the trusted [Bourse Direct adapter boundary](BOURSE_DIRECT_ADAPTER.md) and must version with it.
- **In the official catalog** ([`s-t-e-f-a-n/billcollector-recipes`](https://github.com/s-t-e-f-a-n/billcollector-recipes), MIT): the real-portal recipes - seeded with the eleven recipes that previously shipped in the engine - each listed in the repo's `index.json` with its sha256, display name, version, origin (`community` / `maintainer`), and source. Community contributions are PRs to `main` (maintainer-reviewed; the repo's CI checks index/file/sha consistency and validates every recipe against the engine's schema) - to submit one, see [Publishing a verified recipe](RECIPE_AUTHORING.md#publishing-a-verified-recipe). The engine's default index and every default recipe URL pin the reviewed commit `a3093d9d2109c52b34ef4b8df255a0dbd277785f`, not moving `main`; redirects are refused. The repo currently has no tags/releases, so maintainers advance `CATALOG_COMMIT` deliberately after reviewing a new catalog revision.
- **In the user overlay** (`apps/recipes`): a file of the same name shadows the built-in recipe, and the UI editor saves into it - recipes can be added or updated without a rebuild.

**The in-app catalog.** The [`/recipes` page](WEB_UI.md#recipes) merges the local recipe files with the catalog: every listed entry appears as a row (origin badge, version, **Install** or **Update** action, **New task** deep link), and a service page without a local file shows a read-only pre-install view (metadata, the step summary, a trust note) before you install. Install and update open a diff review with the full validation result and warnings when a `goto` host differs from the vault item URI host; only explicit confirmation writes the reviewed text, to the overlay when configured else the built-in recipe dir. Entry, catalog URL, local/destination hashes and validation are checked again at write time, so a changed or invalid recipe is never written. At startup, missing task recipes are auto-seeded only from full-SHA raw-GitHub catalog URLs (missing files only, sha256-pinned, logged); mutable custom catalogs require manual diff review instead. The catalog is on by default; it can be disabled or pointed at your own source in [Settings](WEB_UI.md#settings).

**Activating a recipe.** 1. Install it from the catalog (or add the YAML yourself via the editor/overlay). 2. Create the task (service + user). 3. Store the vault item named exactly `<service> <user>` (the service's Vaultwarden `Name` + one space + the task's user, case-sensitive - the vault preflight requires exactly one item with that name). 4. Run.

**Trust note.** Installing validates the recipe against the engine's contract (schema, the [method surface](RECIPE_METHODS.md), goto-first) - the contract carries no code-execution surface, but the recipe still runs with the task's vault credentials against the portal. Read community recipes before installing (the pre-install view and the origin badge are for that): `maintainer` marks the official seed recipes, `community` marks contributions.

> 💡 **Tip**
> When creating new recipes, make use of AI, e.g., let yourself be helped by Copilot - that speeds up creating the YAML recipe 🚀.
> `helpers/BillCollectorCheckRecipe.py` validates a recipe (YAML syntax + schema) and is also used by `BillCollector.py` at run time:
> `Usage: python3 helpers/BillCollectorCheckRecipe.py <recipe.yaml> [<schema.yaml>]`.

*Example of a YAML recipe (excerpt, real `winsim` recipe):*

```yaml
services:
- serviceName: winsim
  steps:
  - step: 1
    methods:
    - method: goto
      arguments:
      - url: "https://service.winsim.de/"
  - step: 3
    methods:
    - method: locator
      arguments:
      - selector: "#UserLoginType_alias"
    - method: fill
      arguments:
      - value: "{{USERNAME}}"
  - step: 5
    methods:
    - method: get_by_label
      arguments:
      - text: "Servicewelt-Passwort:"
    - method: fill
      arguments:
      - value: "{{PASSWORD}}"
  - step: 6
    methods:
    - method: get_by_title
      arguments:
      - text: "Login"
      - exact: true
    - method: click
  # ... further steps: confirm the dialog, open "Meine Rechnung", select the invoice ...
  - step: 11
    methods:
    - method: expect_download
    steps:
    - step: 12
      methods:
      - method: get_by_role
        arguments:
        - role: "link"
        - name: "Rechnung"
        - exact: true
      - method: click
  - step: 13
    methods:
    - method: close
```

## Notifications (ntfy)

A fresh installation sends no notifications: the `ntfy topic` setting starts empty, and a paused run, a blocked login, or a terminal run outcome only pushes when you set a topic. To opt in, open **Settings** and set an **ntfy topic** - choose your own topic name, it is the install-specific destination the pushes are sent to.

Terminal run notices are fixed and account-free: every run that ends as success, failed, interrupted, or attention-timeout sends one push (including a run the daemon reclaims at startup), carrying the run's collection outcome and, when known, the window start; cancelled runs stay silent. Delivery is best-effort - a failed push never changes the run outcome.

If your ntfy server requires authentication, set `NTFY_HOST` to that server and pass its access token as `NTFY_TOKEN`. Use the process environment for a local install or the shell environment or root `.env` for Docker Compose. For a custom Compose file, pass the variable under the BillCollector service's `environment`. Keep the token out of version control.

The push server defaults to the public [ntfy.sh](https://ntfy.sh). To run your own push server in the same stack instead:

1. Add `NTFY_HOST=http://ntfy` to the root `.env` (optional: `NTFY_BASE_URL=http://<your-host>:2086` for LAN-absolute deep links).
2. Start the stack with `docker compose --profile ntfy up -d` - the `ntfy` service (image `binwiederhier/ntfy`, port `2086`) comes up together with BillCollector.
