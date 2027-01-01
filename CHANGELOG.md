# Changelog

All notable changes to BillCollector are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

> Note: versions before this file was introduced were reconstructed from the
> git history and the tag dates. From now on, entries are added per PR and the
> section of the next release is finalized at tag time.

## [Unreleased]

### Added

- `click_until_absent` and `download_all` accept a leading `frame_locator`, so
  a listing inside an iframe can be collected.
- `select_option` joins the recipe safety surface, limited to one dropdown entry
  picked by its visible label, which the control-word blocklist scans.
- Recipes using iframe collection or `select_option` require `Recipe-Schema: 2`
  and an engine release containing that contract.
- Declarative `download_documents` with strict localized date parsing,
  deterministic parse-sort-dedupe intent strategies, candidate guards, and
  non-fatal date-order baseline warnings with aspect-specific acceptance
  (community response Phase 2; baseline issues #24, #50).
- Persistent Bourse Direct request pacing with independent installation-wide
  login/document clocks, Settings/environment floors, full-interval first wait,
  atomic cross-process reservation slots, deadline-safe native/retry/document
  dispatch, a pacing-compatible 70-second shipped login-phase budget, and
  idempotent legacy file cutover (#80).
- External Bourse Direct catalog recipe, merged as `unverified` after a
  maintainer pinned-install spot-check; real-portal evidence remains pending
  (#80, catalog PR #17).
- Collection baseline/staleness evidence, non-fatal drift/redesign/stale
  warnings, and latest-warning aspect acceptance for bounded daemon collectors
  (issues #24, #50).
- Declarative `download_dialog_rows` with bounded same-page dialog inventory
  and incremental composite invoice keys (issue #101).
- Declarative `download_filtered_rows` with bounded native filter readiness,
  full-date incremental keys and original ZIP member verification (recipes #2).
- Community profile: `CODE_OF_CONDUCT.md`, `SECURITY.md`, `ACCESSIBILITY.md`,
  a pull-request template, a recipe-request issue template and issue-template
  configuration (PR #93).
- Generic credential-provider contract with Vaultwarden as the default first
  adapter, exact `(service, user)` identity, full `uris` metadata with `uri`
  retained only for first-URI compatibility, fail-closed recipe credential
  origin checks, and scoped API Host transport (PR #95).
- Optional Yily credential provider as a second adapter behind the #95
  contract: pinned `yily==0.1.0`, host-side read PAT via `YILY_READ_TOKEN`
  (never persisted to Settings), exact `(service, user)` variable naming with
  full `uris` metadata feeding the fail-closed credential-origin check, and
  per-provider Settings/onboarding/setup-check wiring with copyable per-task
  credential names and switch-back readiness warnings (PR #96).
- Opt-in AI recipe repair with restricted locator-prefix replacement and graceful-click insertion, minimal-diff review, current-target probes, and an AI-tainted editor gate that cannot bypass verified resume (#91).
- AI assistance Settings with endpoint/model/timeout, environment-or-vault key sourcing, exact `BillCollector LLM` custom-field lookup, and no API keys stored in SQLite or logs (#91).
- Single-phase legacy-login adaptation with sanitized analysis, deterministic phased-block assembly, hash-checked proposal artifacts, a dedicated two-state marker review page, and next-run-only activation (#92).
- Optional multimodal recipe repair with exact local/LAN address validation, pinned HTTP/HTTPS transport, proxy and redirect refusal, and screenshot evidence labels with text/DOM fallback (#91).
- `bind_invoice_keys` gains an optional `key_from.row_selector` (the element that holds one invoice in card-style listings, default `li`) and an optional `allow_empty` (an empty listing binds nothing instead of failing, default `false`), so recipes can collect invoices shown as cards (PR #111).

### Changed

- Control protocol bumped to v5 with handler-backed `resume_verified`: raw-byte recipe hash validation, full recipe/login checks, exactly-one-visible probes, run-hash evidence update, and one validated snapshot for current-step, download, and tail resume. Ordinary resume behavior is unchanged; matched UI/runner versions are required (#91).
- Protocol v5 also adds `resume_login` in `verify` mode: sole-single-phase target reload, reloaded-marker proof without preparations or submit, and evidence update (#91).
- `resume_login` `retry` mode now implements one explicitly confirmed retry per run with early effective-budget checks, proof/hash checkpoints, fresh atomic reservation, at-most-once settlement, per-run lockout, and `login_blocked` budget aborts. Ordinary Resume remains verify-only (#92).

### Fixed

- Early Socket.IO disconnects now return HTTP 499 or close the WebSocket with
  code 1000 across Engine.IO versions; ordinary requests retain their ASGI events.
- Canonicalized public credential-provider status as `ready`/`locked`, fixing healthy Yily providers being reported as locked before automatic or manual credential fetch. Vaultwarden translates at its adapter and legacy boundaries, prechecked readiness avoids a second status request, and existing UI and deprecated-batch vocabulary remains unchanged (#88).
- Yily connection checks now explain a missing host read token and map rejected-token, denied-access, and unknown-environment responses without exposing tokens, URLs, or response bodies; interactive partial-configuration errors are documented while status monitoring keeps its canonical tuple results (PR #106, issue #88).
- Catalog evidence staleness now uses the daemon's local calendar date, matching `Run.started_at` and removing the local/UTC midnight boundary flake.
- Baseline tests now assert the existing CLI and manual-status contracts and enumerate Git-tracked shipped recipes, so preserved untracked runtime YAMLs do not break the shipped-recipe inventory.
- VNC session auth files now store the displayed per-run session password instead of the literal string `%stdin`, which left VNC sessions protected by a public constant rather than the displayed password (#109).
- Manual sessions keep their pages loading: the session egress pump now dispatches the queued Playwright events instead of reading a cached page property, so the CDP route barrier's handler runs while the runner holds the session and browser requests are no longer held on "loading" (PR #107).
- Manual trace capture now attaches through the session's existing Playwright instance instead of starting a second one in the same thread, which Playwright refuses — Start capture works again, and stopping capture closes only its own CDP connection, leaving the session's egress barrier and browser running (PR #108).
- The recipe schema now accepts `allow_empty` for `download_all`, which the engine and recipe documentation already supported (PR #111).

### Security

- Update docutils to 0.23.2 (CVE-2026-144963, CVE-2026-144966, plus the 2026-12-17 include/custom-parser and HTML5 video-fallback hardening) and pypdf to 7.2.0 (CVE-2026-150312).
- Published-image installation now enforces the prebuilt image's fixed 1000:1000 identity, restricts `apps/.env` to mode `0640` with the container group, refuses symlinked or non-regular config files, and documents host-side Yily read-PAT handling without Compose environment metadata (#88).
- Credential placeholders are restricted to exact `fill` values (OTP also as an exact `press` key on Frame/Locator targets), `goto` defaults to public HTTPS destinations, and credential input fails closed unless the actual target frame origin matches a vault item URI by scheme, effective port and exact host or eTLD+1. Daemon and legacy validation/dispatch share these gates; public HTTP requires explicit opt-in and private-network rejection has no production opt-in (loopback fixtures use test-scoped policy injection).
- Catalog updates require an explicit diff review with vault-host warnings and write-time hash revalidation; the default catalog is pinned to a reviewed commit SHA, startup seeding is limited to pinned catalogs, and contribution validation runs only app-owned code in a scrubbed environment. Service/path validation and profile deletion are confined to their configured roots.
- The UI adds a one-time first-start setup token, exact Host and Origin/Referer checks, per-client login backoff, POST-only logout, and session-secret rotation on password changes and logout.
- noVNC upgrades require a valid Origin and UI session. Each run uses a fresh random RFB credential outside the served run tree, and browser permissions plus the X11 clipboard are cleared at run end.
- Automatic, manual and legacy browsers share default-deny egress through a loopback proxy with DNS pinning, redirect/download revalidation and non-HTTP(S) refusal. Manual sessions launch `about:blank` and attach the barrier before the validated start URL; private-network rejection has no production opt-in.
- Shared deterministic read-only locator allowlist and explicit dispatch in UI and runner; unsafe method chains are rejected before Playwright resolution (#91).
- Verified pause resume preserves `pause_reason`, so repaired runs cannot become clean publication evidence (#91).

## [v0.10.0] - 2026-12-27

### Added

- Structural training candidates and opt-in live proposal review hold:
  - Added `get_by_id` to the closed recipe safety contract (`SAFETY_METHOD_ALLOWLIST`, `LOCATOR_METHODS`, `LOCATOR_TARGET_KEYS`, and `recipe-pw-schema.yaml`).
  - Capture metadata now records element `id` and raw anchor `href` (sanitized in the trace alongside `el.url`).
  - The manual-session trainer now emits a structural-first full ladder (`get_by_id` -> `a[href='...']` -> `get_by_role` with `filter(has_text)` + `first` disambiguation on ambiguous pages -> `get_by_label` -> `get_by_text`), exposes `train_recipe_candidates`, and keeps one top-rung locator per step in the proposal YAML.
  - `locator_from_candidate` / `locator_test` now accept chain-capable `methods` candidates alongside the legacy `locatorType` + `arguments` form.
  - Control protocol bumped to v4 with `review_proposal`; manual sessions offer an opt-in **Review proposal** hold (`pause_reason = "proposal_review"`) with live-testable candidate rows, read-only capture-time context elements, a best-effort `review_evidence.json` sidecar, and timeout mapped to the completed path.
- The recipe catalog now carries optional run-evidence and country
  metadata: a one-click **Contribute / Push** writes `Verified-At` (the
  verified run's date) and `Verified-Recipe-Sha256` trailers bound to the
  recipe file being pushed, and catalog entries accept optional `country`
  (ISO 3166-1 alpha-2, where the service operates), `verified_at`
  (`YYYY-MM-DD`) and `verified_by` (`community` / `maintainer`) keys. The
  recipe list UI gains a **Country** filter and verified badges - including
  an amber "not re-verified in a while" note 180 days after the latest
  evidence - plus a re-record hint in the recipe inspector when the
  catalog-pinned recipe's newest run failed.
- Recipe **Contribute / Push** now opens a PR against the recipes repo
  (quality-gated, verified-run trailers): with a `GITHUB_TOKEN` set, one
  click clones the repo, writes the recipe file plus the `index.json`
  update, runs the repo's own catalog validation, and commits
  `BillCollector-Version` / `Recipe-Schema` / `Verified-At` trailers
  before pushing `recipe/<service>-<YYYYMMDD>` and opening (or reusing)
   the PR. The copy-paste PR summary stays available without a token.
- The recipe **Contribute / Push** dialog's copy-paste (Mode B) block now
  shows the target filename, the recipe's `sha256`, and a ready-to-paste
  `index.json` entry (add the entry, or replace the existing service
  entry), and its PR summary titles the contribution `add recipe` /
  `update recipe` to match the one-click path. The **Push branch & open
  PR** button gains a tooltip, a lightweight confirm step (the push runs
  only after **Confirm push**), and actionable hints: a failed push maps
  its redacted tail to a write-access / `GITHUB_TOKEN` / network hint, and
  a success explains what happens next and links the PR.
  `doc/RECIPE_AUTHORING.md` now documents obtaining the write access Mode A
  requires and the full manual copy-paste PR process.
- v1 UI (Phases 1-2): a consolidated dark-theme UI restyled onto a WCAG-AA
  token set with a single canonical action-icon set. The dashboard
  consolidates task rows with a Quick-Detail drawer, an `Included / Omitted
  / All` filter (omitted tasks hidden by default), and a non-destructive
  **[Omit from daemon]** / **[Restore to daemon]** toggle backed by a new
  additive `Task.omitted` flag - the profile, run history, downloads and local
  YAML are left untouched and the scheduler simply skips omitted tasks -
  alongside a separate destructive delete behind a confirmation.
- Live run view: the session page (`/runs/<id>`) now opens directly into
  full-screen noVNC with a side-by-side Recipe Reference panel (tabs
  `Steps | YAML`, `YAML` selected by default) that highlights the currently
  executing step and its sub-entries live as the run advances and shows each
  step's screenshot inline in the `Steps` tab. **Pause** (at the next step
  boundary) and **Stop** are available directly on the running view, and
  **Test** / **Test run** / **Re-record** navigate straight to the new run's
  session page instead of only enqueuing it.
- Manual capture: a one-shot **Re-record in Manual Mode** (an auto task gets
  the full manual view without changing its saved mode) and a **Save & Resume
  Run** action on the live editor, so an in-pause repair can be saved and
  resumed without the Save -> navigate back -> Resume round-trip. The session
  page shows a live preview of the recipe YAML the capture is building, with
  the newest step highlighted as it appears. The managed display uses
  `x11vnc -shared` so a human noVNC tab and the automation client can attach
  at once, and both manual and auto Chromium launches suppress the Google
  Translate and "Save password?" popups.
- Recipe version transport & compatibility gating: every recipe contribution
  now carries `BillCollector-Version`, `Recipe-Schema` and `Verified-At`
  trailers (the meaningless bare local run ID is dropped from upstream-facing
  text). The catalog honors optional per-entry `min_billcollector` and
  `schema_version`: when either exceeds the local instance the entry reports
  as **incompatible** with "Requires BillCollector >= X.Y" and **Install /
  Update** is disabled; older instances that predate the check still fail
  safely through the install-time `validate_recipe(..., check_methods=True)`
  gate. A new `RECIPE_SCHEMA_VERSION` contract constant (bumped only when a
  recipe needs runner capabilities older instances cannot execute) and a
  `version_satisfies` comparison underpin the check.
- Guided recipe repair & quality-gated contribution: the recipe editor now
  helps a non-expert pick a locator - candidates are ranked and grouped by
  stability for the failed action (form inputs favor `get_by_label`,
  buttons/links favor `get_by_role`), the top candidate is badged
  **Recommended** with a plain-language reason, the top candidates are
  auto-verified on the live page while the run is paused (green/amber/red
  match chips), clicking an element on the paused screenshot scrolls to and
  highlights its best candidate, and a one-click **Use newest match**
  generalizes date-stamped download links to a stable substring. A
  plain-English repair guide replaces the raw error dict, **Use** applies a
  candidate to every step sharing the same broken locator, the Candidate
  Picker now also targets the nested child step on a `download_failed`, and
  **Test run** runs the saved recipe (with an on-demand catalog **Update**
  diff preview). The **Quality Checker** live-refreshes against the editor
  buffer (a just-fixed schema/semantic/sanitization issue clears immediately)
  and sits beside the Catalog card so the Validate / Save / Test run /
  Re-record action bar stays above the fold. The **Contribute / Push** action
  is enabled only when all five gates pass (schema, semantic, sanitization, a
  clean automatic run, and differs-from-catalog) and attaches the version
  trailers above.
- Split-view recipe editor: when a repair context (`?run=`), a proposal diff
  (`?proposal=`), or a catalog diff (local file differs from the catalog pin)
  is active, `/recipes/<service>` shows the YAML editor side-by-side with a
  tabbed companion pane (**Repair** / **Proposal Diff** / **Catalog Diff** -
  the tabs that apply); plain local recipes keep the full-width editor. The
   proposal diff refreshes live as the YAML changes; the catalog diff loads on
   demand.
- Recipe index filter bar & inspector (`/recipes`): a filter bar narrows the
  table to a case-insensitive **Search** (recipe name or key), an **Origin**
  select (`all` / `pinned` / `overlay` / `local` - the row's file origin: an
  overlay file wins, else pinned when the content matches the catalog pin,
  else a plain local file) and a **State** select (`all` plus the five
  lifecycle states). Clicking a row opens a right-hand **inspector** drawer
  with the lifecycle state and its one-line explanation, the last evidence
  (the run link for a content-matched run), the service's tasks, the
  validation result, the catalog entry, and the local file; the close button
  or Escape closes it, and the ~2 s poll re-renders it only when the row's
  state changes.

### Changed

- Settings page (`/settings`) is reorganized into four tabs — **General &
  Schedule**, **Vault & Delivery**, **Catalog & Git**, and **Display &
  System** — each with its own right-aligned **Save** that validates and
  writes that tab's fields all-or-nothing (the Catalog tab also saves the
  catalog switch). Saving the Vault or Catalog tab re-runs the background
  setup check (their fields change the check targets); the other tabs do
  not. `max_concurrency` shows an amber **Restart required** badge (it
  takes effect on the next daemon start); every other field applies
  without a restart.
- Delivery status on the downloads views (`/downloads` and the task
  detail's downloads section, FR-4.1): the Delivery column now renders a
  color-coded badge (blue = **downloaded**, orange = **pending
  delivery**, green = **delivered**, red = **failed delivery (N)**)
  whose tooltip carries the raw internal state (`staged` / `published` /
  `consumed` / `failed`), and the per-row retry action is a labeled
     **Retry** button (refresh icon + text) instead of an icon-only one.
- The `/onboarding` Tasks step now updates its task rows in place instead
  of clearing and rebuilding the whole list (NFR-3): adding or importing
  a task appends its row, removing one drops its row, **Check vault
  items** refreshes each row's readiness label in place, and a catalog
  **Install** refreshes only the installed row's recipe cell - the rows
  (and their toggles) keep their identity across all of it.
- The dashboard's **Run filtered** toolbar action now updates the table
  immediately (NFR-1): once the enqueued tasks are claimed (status →
  running), the page re-reads the rows right away, so the affected rows'
  status badges follow the new state without waiting for the ~2 s poll,
  which stays as the fallback for the run rows the runner creates after
  the claim.
- Recipe YAML serialization is unified: the capture trainer, the recipe
  editor's auto-fix actions (Use candidate, mark graceful, Prepend goto)
  and the doctor step splice now all emit the catalog's canonical style -
  plain keys and structural scalars, double-quoted argument string values
  (nested included) - via a shared `recipe_yaml.dump_recipe` emitter, so
  re-saved recipes no longer diverge from the catalog's formatting.
- Recipe editor Save is now split from publishing (D4): **Save** writes the
  local recipe file only and never commits, the optional `git_commit_enabled`
  Settings toggle is retired, and the recipe catalog install no longer
  auto-commits. Publishing a recipe is the explicit, quality-gated
  **Contribute / Push** action (schema, semantic, sanitization, a clean
  automatic run, and differs-from-catalog).
- Technical log UX: Dashboard and Task-detail raw log views are now presented
  as collapsed **Technical log** sections. The Dashboard Technical log header
  names the task and run producing the log and follows whichever task row is
  clicked (retaining focus when the same row is clicked again to close the
  Quick-Detail drawer).
- Recipe editor Quality Checker: when a local recipe is byte-identical to the
  upstream catalog entry, the catalog-diff gate now renders as a neutral
  **Up to date with catalog (no changes to contribute)** info line instead of
  a red failure while still keeping **Contribute / Push** disabled.
- Recipe commissioning lifecycle (content-strict): a recipe's state is now a
  5-state model computed from content instead of file mtimes — **Draft**
  (local-only, no passing run), **Modified** (differs from the catalog pin
  and the current content has no passing run), **Verified** (a clean
  automatic run executed exactly the current content, which still differs
  from the catalog pin), **Published** (the content matches the catalog pin
  and a content-matched clean run passed), **Failing** (the content is
  schema-invalid or the newest conclusive run did not succeed on this exact
  content; takes precedence over all other states). Runs now record the
  digest of the recipe they executed (`Run.recipe_sha256`, additive
  migration), so a run is evidence only for the exact content it ran and the
  previous mtime-based "verified" heuristic is superseded. The `/recipes`
   list shows the state in a new **State** column and the recipe editor header
   carries the matching badge; the **Contribute / Push** verified-run gate
   now requires a content-matched clean automatic run.
- Version chip: three-component `vX.Y.Z` git tags are now classified as a
  release build next to the two-component `vX.Y` shape — a build from tag
  `v1.2.3` shows the neutral "Release v1.2.3" chip instead of the amber
   "Not a release build" note.
- README reworked into a minimal landing page (pitch, features, how it
  works, quick start, documentation index); the walkthroughs split into
  `doc/PREREQUISITES.md`, `doc/CONFIGURATION.md`, `doc/WEB_UI.md`,
  `doc/MANUAL_TASKS.md`, `doc/MIGRATION.md` and `doc/DEVELOPMENT.md`, the
  published-image / build-from-source install walkthrough merged into
  `doc/QUICKSTART.md`, and the DuckDNS/nslookup screenshots removed.

### Fixed

- Technical log level filtering (`classify_level`) now checks the structured
  Python logger prefix (`%(asctime)s %(name)s %(levelname)s`) before falling
  back to content markers, so `WARNING` lines containing `"error"` (such as
  `Client error: 400`) and `INFO` lines mentioning `"errors"` are no longer
  misclassified as errors.
- Returning to a manually-paused auto run no longer polls the control socket
  for an unsupported `"status"` action and no longer mounts manual-session
  controls: manual-capture sessions and user-paused auto runs are now
  distinguished, so a paused auto run shows **Resume** / **Cancel** as
  expected.

## [v0.9] - 2026-12-21

### Added

- Dashboard UI redesign: System status pill in the shared header runs the
  setup check on demand (green/amber summary), task rows show a health status
  badge (ok/failed/idle/running/paused/Session) with queued count, the log
  view is level-aware with All / Errors / Warnings tabs and copy, and the
  next-run countdown shows service/user detail.
- Dashboard UI round 2: bounded setup-check deadline, collapsible sidebar,
  refreshed recipes/settings/tasks/onboarding pages, opaque setup-dialog
  surface, and sidebar geometry fixes.

### Fixed

- Validate all shipped recipes and require every named mock-portal regression
  fixture without imposing a fixed catalog size. Preserve the Bourse Direct
  exception to the mock-only shipped recipe policy.

### Security

- Refresh the Ubuntu Noble `login` and `passwd` packages in the runtime image
  to pick up the fix for CVE-2026-150246 (USN-9867-1).

## [v0.8] - 2026-12-18

### Added

- Freebox recipe (PR #65, flowcool): collects the complete Freebox invoice
  history from the subscriber area; each invoice is keyed by its billing
  month (French month labels) and the PDFs are downloaded with the bounded
  `download_all` action using opt-in incremental download keys.
- Fulli recipe (PR #66, flowcool): collects the complete toll-invoice
  history across the paginated history pages; each invoice is keyed by
  its billing month (French month labels) and the PDFs are downloaded
  with the bounded `download_all` action using opt-in incremental
  download keys.
- CC Genevois recipe (PR #67, flowcool): collects the listed invoice
  history from the subscriber area; each invoice is keyed by its source
  invoice identity (the displayed invoice number) and the PDFs are
  downloaded with the bounded `download_all` action using opt-in
  incremental download keys.
- NetCologne recipe (PR #72, andywcgn): downloads the latest landline
  billing invoice from the MeineKundenwelt subscriber portal; a graceful
  login flow (cookie-banner dismiss plus optional customer-number/password
  sign-in) precedes a two-step `expect_download` download (open the
  download button, then trigger the invoice PDF link).
- Bourse Direct recipe (PR #74, flowcool): collects the original
  operation notices of the offered months for one PEA or PEA-PME
  account; the engine's trusted `bourse_direct` adapter proves each
  notice identity from its source URL and saves the original PDFs
  with native revision tracking.
- Daemon-only `bourse_direct` adapter boundary for one trusted,
  C3-validated catalog source. The adapter reuses native login, run-start
  dates, authenticated request reads, notice identity and original delivery.
   The legacy batch runner refuses this action. (issue #51)
- Bourse Direct monthly statements (PR #76, flowcool): opt-in
  `collect_statements` engine support for statement-capable Bourse
  Direct adapters (the adapter must declare `SUPPORTS_STATEMENTS = True`);
  each offered statement period is requested once through a bounded
  in-page form submission (same-origin, single POST) and the original
  PDFs are saved under the fixed `nc`/`type`/`dt` statement identity
  within the shared offered, deadline and read budgets. Notice-only
  behavior is unchanged.
- Bourse Direct monthly statements (PR #79, flowcool): the trusted
  `bourse_direct` adapter implements the statement path for the offered
  periods — the account selection, the single-POST period submission and
  the PDF retrieval are each proven in-page (same-origin form shape,
  exact field set, `nc`/`type`/`dt` identity) — and the shipped Bourse
  Direct recipe enables `collect_statements`, so the delivery now
  collects the offered months' notices and the monthly statement PDFs
  under the fixed statement identity. (issue #51)
- Support authenticated ntfy servers through the optional `NTFY_TOKEN`
  environment variable.
- The image runtime check opens the actual noVNC browser client and verifies its
  websocket/RFB connection. The image extracts Ubuntu's noVNC static assets and
  copyright without installing its unused Node.js/Pillow tooling. (issue #63)
- Recipe catalog (Community Recipe Library phase 1): the `/recipes` page
  merges the local recipe files with the official
  [billcollector-recipes](https://github.com/s-t-e-f-a-n/billcollector-recipes)
  catalog - each entry shows its origin badge (`community` / `maintainer`) and
  version and offers **Install** (or **Update** with a confirmation when a
  local file differs) plus a **New task** deep link; a service page without a
  local file shows a read-only pre-install view (metadata, step summary, trust
  note) before installing. Installs and updates run the full validation gate
  before writing. At startup, the recipes of existing tasks whose local file is
  missing are re-installed from the catalog (missing files only, sha256-pinned,
  logged). The catalog is enabled by default and configurable in Settings
    (enable switch + optional source URL).
- Onboarding wizard full path (Wave 1): the wizard is now four skippable
  steps (Vault, Tasks, First run, Finish) taking a fresh install from zero to
  the first successful collection: the Tasks step gains a per-task readiness
  column and a bounded **Check vault items** action (one status check + one
  item search per task, distinguishing `ok` / `missing` / `multiple` /
  `locked` / `unreachable` — match state only, never credential values, with
  actionable text: create an item named exactly `<service> <user>` or rename
  so exactly one matches); an auto-mode task with a missing recipe offers the
  catalog **Install** (full validation gate, overlay-aware) or the manual-mode
  hint; the New-task form gains **Mode** (auto/manual) + **Start URL**
  (manual only), parity with the dashboard dialog. A First run step picks an
  enabled task and offers **Run now** (the dashboard's enqueue path) with the
  what-to-expect text (live session page `/runs/<run id>`, a paused run = the
  portal needs the operator's help via the Copilot view, success = document on
  the Downloads page) and **Skip and run later** (onboarding stays completable
  without a run).
- A dashboard **Check setup** toolbar action: the aggregated readiness answer
  for upgraded installs — per-task vault item / recipe / login-block state
  plus daemon checks (vault reachable / unlocked / not configured, catalog ok
  / unavailable / disabled), reusing the wizard's vault item check, soft
  degradation throughout (the rows always render), never raises.
- A one-command installer for the published-image path (no git clone, no
  local build): the top-level `install_published_image.sh` (UID/GID +
  `BW_API_URL` prompts, env overrides, idempotent re-runs, a bounded 120 s
  `/_alive` wait) plus `docker-compose.published.yml`.

### Changed

- The engine's built-in recipes are slimmed: the 11 real-portal recipes
  (1und1, buhl, cc_genevois, datev, freebox, freenet_mobilfunk, fulli,
  kabeldeutschland, netcologne, nuernberger, winsim) move to the official
  `billcollector-recipes` catalog as its initial seed; the `test*`
  mock-portal recipes and the schema stay built-in. Existing installs are
  migrated by the startup auto-seed (see Added).
- README: the quickstart's published-image references now pin `v0.7` (the
  `docker pull` example and the reference compose `image:` line), and the
  "Vaultwarden and Bitwarden" section documents the Bitwarden API sync-cache
  behavior - credential changes made in the Vaultwarden Web UI can be served
  stale, and a forced resync
  (`curl -sX POST "$BW_API_URL/sync?force=true"`) picks them up.
- The recipe method surface is now closed: a recipe naming a Playwright
  method outside the safety allowlist (e.g. `evaluate`) fails validation on
  save, load and run start, and `press` accepts only `Enter` and `Tab`.
  The three official catalog recipes that use `evaluate` to bind invoice
  keys (`cc_genevois`, `freebox`, `fulli`) are recorded known exceptions; a
  bounded contract method for invoice-key binding is the planned follow-up.
- Bourse Direct recipe login policy (PR #78, flowcool): the shipped
  Bourse Direct recipe now blocks the task after one unproven login
  attempt (protected-login `max_failures: 1`) — a login submission the
  engine cannot prove (password and OTP submitted, final session
  missing) locks the task until the operator clears the login lock
  (the existing native unlock); while blocked, no run starts and no
  credentials are submitted.
- Run-result ntfy notifications for successful collector runs (PR #81,
  flowcool): a `success` run is now reported with the title
  "BillCollector: run succeeded" at ntfy priority `3` (the default) and the
  `white_check_mark` tag; the `failure`, `interrupted`, and
  `needs_attention` results keep the existing priority-4 `warning` headers.
- Docs: `doc/QUICKSTART.md` re-baselined to the current dev tree (the stale
  2026-10-25 validation baseline dropped); the onboarding walkthrough, the
  "Run the published image" installer section, and the README's "First start"
  / "Run the published image" aligned with the four-step wizard, **Check
  setup** and the installer.

### Fixed

- The opt-in `unpack: pdf` ZIP transport accepts a UTF-8 byte order mark
  immediately before the `%PDF-` signature in the single member and
  preserves the original member bytes, including the marker. (issue #69)
- Protected logins with multiple phases now accept the portal's actual next
  state after each phase submission: an optional intermediate phase that the
  portal skips no longer fails the login, and the final session proof is
  checked after every submission. (PR #73, flowcool)
- Onboarding catalog install: the "Recipe installed from the catalog" toast
  is now raised before the task list re-render (previously it was raised
  from the install background task after the re-render had already removed
  the Install row — a silent no-op in NiceGUI 3.17.1, a `RuntimeError` in
  4.2.0). (PR #84, maintainer-side change)

### Security

- The Docker image build now explicitly refreshes inherited Ubuntu runtime
  packages (`apt`, `libapt-pkg6.0t64`, `libbrotli1`, `libcares2`,
  `libpcre2-8-0`, `zlib1g`) in the existing `apt-get update && apt-get
  install` layer, so fresh builds pick up Ubuntu security updates (e.g.
  PCRE 10.42-4ubuntu2.2) instead of the older versions that satisfy the
  existing dependencies. (issue #61)
 - Recipe safety contract (enforced read-only guarantee, R1): the recipe
   method surface is closed (deny-by-default allowlist of locator, chain,
   read-only, `click`/`fill`/`press` — `press` restricted to `Enter`/`Tab` —
   and page-level methods; `evaluate`, `route`, `keyboard`, `mouse`,
   `request` and other Playwright methods are rejected), locator targets
   naming a dangerous control are rejected (DE/EN/FR control-word blocklist,
   case-insensitive whole-word match), and downloads whose extension is not
   `pdf`, `csv`, `xlsx` or `zip` are refused at the shared download
   chokepoint. Enforced in three layers: the schema `playwrightMethod` enum,
   the `validate_recipe` safety contract (every save, load and run start) and
   the runtime dispatch + download chokepoint. The guarantee is mechanical —
   a closed surface, blocklisted control targets and allowlisted document
   types — not a proof of portal semantics.
 - Bounded `bind_invoice_keys` reserved method (R2): the fixed-core
   replacement for the recipe-side `evaluate` invoice-key binding. A
   standalone step derives one stable invoice key per control of its
   `locator` (the Nth cell of the closest row, or the first descendant
   matching a selector within the closest list item; `raw` or French
   `month_year` format), optionally expands collapsed accordions before
   binding, fails closed on zero controls or an `incomplete_if`
   pagination-guard match, and re-binds on listing changes via a page-level
   observer. The derived keys are untrusted portal data: validated in Python
   (string, non-empty, length <= 200) before they reach the `key_attribute`
   DOM attribute and the `source_key` DB identity, and never a file path; a
   dangling bind (no following `download_all` on the same `key_attribute`)
   is a validation error. The three official catalog recipes that used
   `evaluate` for this (`cc_genevois`, `freebox`, `fulli`) are rewritten to
   the method once the mirror sync carries it.
 - Runtime dependency security pins (PR #82, flowcool): pypdf 6.21.2 → 6.21.4
   (GHSA-5849-834g-hvw5, CVE-2026-119203: infinite loop in the trailer
   search on a crafted incomplete PDF) and dnspython 2.8.0 → 2.9.2
   (GHSA-vvf4-9x63-8xvv, CVE-2026-128089: excessive memory/CPU use in the
   WKS zone-file parser). The published Docker image now ships the patched
   versions.
 - Inherited glibc runtime packages (PR #85, flowcool): the image's
   `apt-get install` runtime layer now explicitly lists `libc-bin` and
   `libc6` (inherited from the `ubuntu:24.04` base), so fresh builds
   refresh them to the current Ubuntu noble security version
   (2.39-0ubuntu8.13, USN-9730-1, CVE-2026-136270: the `OUTPUT_CHARSET`
   environment variable is not sanitized and is passed to setuid
   programs) instead of the base-image version (2.39-0ubuntu8.12). The
   published Docker image now ships the patched versions.
 - NiceGUI JSON parser stack (PR #84, flowcool): NiceGUI 3.17.1 → 4.2.0
   with the required FastAPI 0.141.1 → 0.143.1 pin. NiceGUI 4.2.0 stops
   parsing Socket.IO messages with orjson (GHSA-v8r2-w4jh-4x2g, HIGH:
   orjson 3.10.6…3.13.0 has unpatched key-cache-poisoning and
   memory-corruption vulnerabilities with no fixed release) and uses
   meteorjson 3.13.0 (Trail of Bits' fixed drop-in fork of orjson;
   security maintenance is a stopgap until 2027-05-31, long-term backend
   tracked in zauberzeug/nicegui#6589). Also fixed by 4.2.0:
   GHSA-78p7-qr38-4v6c (moderate: local files with special characters
   leave HTTP routes behind in `ui.image`/`ui.audio`/`ui.video` — not
   exposed by BillCollector's usage, which passes URLs or data URIs).
   orjson is no longer in the runtime dependency list, and the published
   Docker image ships without orjson.

## [v0.7] - 2026-12-06

### Added

- Web UI navigation: the left drawer lists five pages (Dashboard,
  Tasks, Recipes, Downloads, Settings) as icon + label rows with
  highlighting on the matching detail pages.
- New `/tasks` index page: one row per task with a status badge
  (running / waiting / idle), the enabled flag, the cron, the last run
  (timestamp + result badge) and the next scheduled fire; a row click
  opens the task detail. Run actions stay on the dashboard and the task
  detail.
- New `/recipes` index page: one row per recipe file with the task
  count, an overlay badge for user-overlay files, a valid/invalid badge
  (the tooltip carries the first error line) and a Last evidence badge
  - the service's newest conclusive run (`success` / `failure` /
  `needs_attention`) as verified or failing with the run date, linked to
  the run's session page, or unverified when no conclusive run exists;
  a service with tasks but no recipe file gets a flagged row.
- Manual pause: while a run is active, the dashboard row's Run button
  and the task detail's Run button morph into a Pause button. It signals
  the runner (SIGUSR1 to the runner process only) to pause at the next
  step boundary; the run then turns amber `waiting`. While paused, the
  same button morphs back into **Resume** and **Stop** stays enabled, so
  a manually paused run can be resumed or stopped directly from the
  dashboard row or the task detail (the resume uses the run's control
  socket, the session page's own path) without opening the session page,
  where a paused run is also resumed or cancelled exactly like a
  portal-triggered pause (the ntfy deep link is included). A pause
  requested after the last step completes the run normally.
- Run review: the dashboard row's Open session action becomes **View
  run** - it opens the task's newest run, live or ended - and the
   task-detail run history gains a per-run **View run** link, so the
   session page's ended view (result, last pause context, Repair recipe
   link) is reachable from the UI.
- Dark theme: the Web UI is dark-only ("fintech precision": near-black
  slate surfaces, 1px borders, no shadows, emerald primary), applied
  from a single `theme.py` token set on every page. The header gains a
  BillCollector icon, a mono version chip, and a live "Daemon active /
  stopped" pill reflecting the scheduler state, and the dashboard gains
  a KPI strip above the toolbar: enabled/total tasks with the
  running/waiting breakdown, files collected in the last 30 days (with
  the newest date), and a live countdown to the next scheduled cron
  fire (with the task it belongs to).
- Protected-login training: the codegen helper's `-g` is a headed
  value-safe recorder (element metadata only - never a typed or pasted
  value), with a vault clipboard assist (the terminal's `u` / `p` / `o`
  commands put the task's vault value on the display clipboard for
  `Ctrl+V`) and a post-login success-marker prompt; it assembles the
  phased `login` block through the deterministic trainer and writes the
  recipe only after the validation gate. The raw `playwright codegen`
  subprocess, which wrote every fill value to disk, is retired for this
  path. The helper's `-t` translation gains a residual-credential scan
  (a surviving literal aborts the translation), the login split (a found
  credential-fill section plus a success marker becomes the phased
  `login` block, with global step renumbering), and the recipe
  validation gate before the YAML is written.
- Protected-login review panel: on the recipe editor's proposal view
  (`/recipes/<service>?proposal=<run_id>`), when the run's capture trace
  holds a credential login section (the manual session started capture
  before logging in), a panel takes the post-login success marker (a CSS
  selector or `role:<role>:<name>`) and an optional `max_failures`, and
  **Train protected login** re-runs the session-end trainer on the run's
  trace, loads the validated `login`-block proposal into the editor, and
  writes it back to the run's proposal file. Saving still goes through
  the existing Validate -> Save gate.
- Manual task mode: a task can be set to `manual` mode (task dialog;
  default `auto`) for portals that cannot be automated (bot challenges,
  unstable login flows) - instead of executing a recipe, the daemon opens
  a user-driven browser session (plain browser, no Playwright, no CDP) on
  the task's display stack, driven live through the noVNC view of the
  session page. The session's start page resolves in order: the task's
  vault item URI -> the optional Start URL -> a blank tab. Two assists:
  the vault clipboard assist (Copy username / Copy password / Copy TOTP
  buttons write the task's vault values to the browser's own X11 clipboard
  for Ctrl+V in the noVNC view - TOTP fetched fresh on every click, wiped
  at session end), and optional capture: **Start capture** attaches to the
  already-running browser over the loopback-only debug port and records
  the rest of the session (element metadata only, never field values),
  training a deterministic recipe proposal (a `goto` start, a single
  `wait_user` covering everything before capture, the captured locator
  steps, the download click wrapped in `expect_download`); if the capture
  started before the login, the protected-login panel on the proposal page
  upgrades it to the phased `login` block. The proposal is never
  auto-applied (review via the recipe editor). The session shares the
  task's persistent profile with auto runs and ends with Finish / Cancel /
  browser close or the `manual_session_deadline_seconds` setting; the run
  result follows the collection outcome.
- Version chip: the UI header's version chip reflects the build's git
  state instead of a hardcoded constant: the image build computes
  `git describe` of the deployed commit and bakes it into the image, so a
  release build shows the exact tag (`v0.7`), a build between releases
  shows `v0.7-13-g<hash>` rendered in amber to make the deviation from the
  exact tag visible, and builds without a reachable tag or git info show
  the bare commit hash or `dev` - each with an explanatory tooltip. A
  plain development run resolves the same string from the working tree at
  startup. The GHCR publish workflow's existing `VERSION` build arg now
  feeds the chip as well (published release images show the tag).

### Changed

- Web UI icon actions: row and toolbar action buttons are icon buttons
  with hover tooltips (the dashboard row actions, downloads Retry
  delivery, the recipe editor's Validate/Save and failure-panel Use,
  the session page's element actions and Resume/Cancel, the task
  detail's Run/Pause, Stop, Reset profile and Clear login block); the
  onboarding wizard keeps icon + label, and "Run (filtered)" keeps its
  functional label.
- Settings page restructure: the fields are grouped into cards
  (Security / Notifications / Runs / Storage & session / Vault / Git)
  and the per-key Save buttons are replaced by one Save button that
  validates every field all-or-nothing and writes all daemon settings
  on success; the UI password keeps its own Change password action.
- Table convention across all Web UI tables: numeric columns and the
  Actions column are right-aligned, the service/user pair column is
  labelled "Task", and technical cells (timestamps, cron, SHA,
  filenames, run ids) render in a monospace font.
- Web UI readability pass (dark theme): the page chrome (header,
  drawer, cards, tables), the recipe editor (CodeMirror `oneDark`), the
  login page, and the status/error accents are restyled onto the dark
  token set, so every page renders on the slate surface without
  light-mode remnants.
- Dashboard Login column: the `available` label is replaced by the
  effective recipe's login-method kind - `protected` when the recipe
  uses the phased `login` method, `legacy` otherwise - so the column
  states the recipe's protection instead of a word that could be
  mistaken for a verified login/session state; `pending` and `blocked`
  keep their budget-state meaning and still take priority.
- Recipe repair: candidate locators are now verifiable against the live page
  while a run is paused. The control protocol is v3: a new `locator_test`
  action resolves a candidate locator and returns only
  `{"matches": int|null, "visible": bool|null}` (redaction-safe counts and
  booleans). Every `step_failed` pause context records a probe of the
  failing locator (`locator_probe: {matches, visible}`), and the failure
  panel turns it into one diagnostic line (no element matched / ambiguous
  strict-mode match / matched element hidden). The candidate picker gains
  structural candidates appended after the existing role / text / title /
  label rows: `get_by_id` for elements with an id and
  `locator("a[href='…']")` for links with an href, which are immune to
  accessible-name drift (icon glyphs, aria changes). The session UI's
  Copilot view now shows the selected element's locator with a copy
  button, and the failure panel states whether the run is still live
  ("test the candidates against the current page before applying") or
  ended ("candidates were scanned at <pause time>; the live page may have
  changed since") — with a per-candidate **Test** button that resolves the
  candidate on the live page while the run is paused. A resume after a
  step or download failure re-reads the recipe file, so a locator repair
  saved while the run is paused is picked up by the resume instead of
  only the next run.

### Fixed

- Resuming a paused run (from the session page, the dashboard row, or
  the task detail) returns the task to `running`: the dashboard row
  leaves its amber `waiting` highlight as soon as the pause resolves,
  instead of only when the run finishes.

## [v0.6] - 2026-11-16

### Added

- Per-row "Open session" action on the dashboard task table: it deep-links
  to the run's session page (the same page the ntfy deep link targets), so a
  paused or running run can be opened directly from the dashboard.

### Changed

- GHCR release images are now also published under the `latest` tag alongside
  the pinned release tag on every `v*` tag push.
- The per-run noVNC live view is no longer exposed on published websockify
  ports (`6080-6095`). It is now served by the daemon at `/vnc/<port>/` on the
  UI port, authenticated by the UI session - an unauthenticated client can no
  longer view or control a live browser through any published path. Existing
  compose files should drop the old `6080-6095:6080-6095` port lines.
- The `vnc_password` setting is re-scoped: it is now the optional second layer
  (RFB auth) for non-standard deployments that deliberately publish the
  websockify ports; the supported path is the UI session.

### Fixed

- Concurrent access to the shared sqlite connection is now serialized; the
  noVNC tab no longer hangs in "waiting to connect" on live runs while the
  UI polls the run state.
- x11vnc is now started with `-forever` so the display stack survives the
  last noVNC viewer disconnecting; a second connect to the noVNC tab (e.g.
  leaving the session page and returning) works without restarting the run.

## [v0.5] - 2026-11-11

### Added

- Opt-in `download_all` option `unpack: pdf` validates a bounded ZIP with one
  safe regular PDF member and saves its unchanged bytes. Default downloads
  remain unchanged. The calendar action does not support this option. (issue #50)
- Opt-in daemon `download_all` incremental keys scoped to each task and key
  attribute. Known items skip acquisition. A verified all-known list completes
  successfully with an explicit log. Existing rows are not backfilled and
  default acquisition stays unchanged. Keys do not detect corrections (issue #50).
- Run-result semantics (issue #24, F06): a run now separates run health
  from what the collection proved. `Run.result` keeps its values; two
  additive columns (migrated in place, no backfill) carry the rest -
  `Run.collection_outcome` (`new_documents` / `duplicates_only` /
  `proved_empty` / `partial` / `failed`, derived at finalization from the
  run's committed rows and its empty proof) and `Run.date_from` (the
  effective window start, so the statement is auditable). The three
  healthy outcomes map to `success` (exit 0): a healthy empty collection
  and a duplicates-only run are no longer failures; `partial` and
  `failed` stay `failure`, with the outcome saying why. `download_all`
  gains the opt-in `allow_empty` (default off): an empty listing then
  completes with zero records and proves the window empty; without it an
  empty listing fails closed as before. The terminal notification now
  also sends for successful runs and carries the outcome and window
  start; the dashboard last-run cell and the task-detail run history
  show the outcome.
- Delivery-state exposure (issue #24, F10): each Download row exposes its
  delivery state - `downloaded` (`staged`), `pending delivery` (`published`),
  `delivered` (`consumed`), and `failed delivery (N)` (new `failed` state;
  additive `Download.delivery_attempts` counter, no backfill). A consumer
  failure or a published-file checksum mismatch moves the row to `failed`
  without failing the run and sends one best-effort ntfy notice on the first
  transition to `failed` only. Two retry paths re-deliver the row
  at-least-once on the task + sha256 key with no automatic retry cap: startup
  recovery now also retries `failed` rows (the same code path as pending
  rows), and the Downloads page and the task-detail downloads section gain a
  Delivery column plus a per-row **Retry delivery** action that re-delivers
  the row in a runner subprocess (consumers stay out of the UI process; the
  confirmation states the at-least-once semantics). Duplicate rows are never
  delivered and cannot be retried.
- Daemon recipe validation checks the installed Playwright method chains,
  argument names and types, properties, and reserved `wait_user` options (C3,
  issue #27). UI save and run start use the same gate before vault or browser
  access. Errors identify the service and step without argument values. The
  agreed date-variable grammar and login `press("Enter")` form remain supported.

- Terminal daemon run notifications: account-free failure, interruption and
  attention notices through the existing opt-in ntfy topic. Cancelled runs
  stay silent (successful runs are notified with their collection outcome -
  see the run-result entry in this section), delivery is best-effort, and
  the monitor sends each terminal notice once. (issue #49)
- Opt-in daemon `notice_identity` with source-scoped PDF revision tracking,
  nullable Download identity columns, and pinned pypdf. Original PDFs are kept.
  (issue #38)
- Opt-in daemon `replacement_calendar` action for bounded monthly
  replacement-calendar traversal (issue #37). Months come from the run-start
  date context (issue #26). The legacy batch runner refuses the action.

- Input-triggered protected login submissions (issue #36): a login phase
  `submit` chain may now end with `fill`, for portals that submit when a
  password or OTP field is filled. The durable attempt is reserved before that
  terminal fill, the fill runs once (resume only re-verifies), and the final
  authenticated marker still proves success. No database, control-protocol, or
  exit-code change.

- Daemon runtime date variables and inline, recursive single-pass argument
  substitution (issue #26). Recipe save and run start share syntax validation.
  Tasks have an additive `date_window_days` setting (90 inclusive days by
  default); dates and cron scheduling use `TZ` with UTC fallback. Task-detail
  Run now supports a memory-only start-date override with no restart replay.
  The legacy batch substitution is unchanged.

- Timezone configuration reaches the daemon through Compose: root `.env`
  or exported `TZ` selects the zone, with UTC for unset or empty values.
  The image no longer imposes Europe/Berlin, so direct execution can also
  use `TZ` from `apps/.env`. Runtime environment values take precedence.

- Required Chromium sandbox in daemon and batch browser launches, a pinned
  Playwright seccomp profile for Compose, and isolated sandbox/download/profile
  qualification. Unsupported sandbox setup fails without an unsandboxed retry.
- Crash recovery for daemon downloads (issue #24): stage files, commit the
  Download row before publication, then deliver consumers with a stable
  task/hash idempotency key. Runner startup reconciles pending publications
  and deliveries. Same-task duplicates retain audit rows without another
  file publication. Filename collisions preserve both documents (original
  portal name retained in metadata).
- Self-hosted daemon with a NiceGUI web UI: `python3 -m billcollector serve`
  (binds `127.0.0.1:8000` by default; `--host`/`--port` or `BC_UI_HOST`
  override). On the first start it imports the `[Playwright]` sections of
  `bc_default.ini`/`bc_test.ini` as tasks (each (service, user) pair becomes
  one task, initially disabled with a default monthly cron) and shows a
  set-password form (or seeds the password from `BC_UI_PASSWORD` in
  `apps/.env`).
- Per-task cron scheduling: the Task table in `bc.db` is the source of truth;
  the daemon rebuilds its scheduler jobs from it on every start, and a missed
  run coalesces into a single catch-up run.
- Dashboard: all tasks with their status, last/next run, and latest download,
  a live log pane, Run now / Stop actions, and a `waiting` badge for paused
  runs; per-task run history with step records, step screenshots, and
  downloads; a session page (`/runs/<id>`) for one live run - while the run is
  paused it offers a "Copilot" view (screenshot, numbered interactive
  elements, click/fill/press/drag, Resume / Cancel) and a noVNC tab showing
  the actual browser window, plus a Repair link into the recipe editor for
  step failures.
- Recipe editor (`/recipes/<service>`) with schema validation and an optional
  git auto-commit for UI edits; a downloads page; a settings page (UI
  password, ntfy topic, pause deadline, max concurrency, download directory,
  UI base URL, VNC password, git auto-commit).
- Pause subsystem: a non-graceful step that still fails after 3 attempts, a
  failed download, or an explicit `wait_user` recipe step pauses the run (the
  task shows `waiting`) instead of aborting - it stores a machine-readable
  pause context on the run, pushes an ntfy notification with a deep link to
  the session page, and waits until the operator resumes or cancels, or the
  pause deadline passes (default 1800 s, configurable in Settings).
- New recipe method `wait_user`: an explicit pause point with an optional
  `prompt` and an optional `until` locator (the pause completes when that
  element appears, or on resume).
- ntfy push notifications for pause events (`ntfy_topic` setting; `NTFY_HOST`
  environment variable, default `https://ntfy.sh`).
- `python3 -m billcollector run <task_id>`: execute a single task run from the
  command line (e.g., from cron) without the daemon. The run executes on an
  allocated Xvfb display (viewable over noVNC on the run's websockify port);
  `--debug` adds a press-Enter pause before every step (the F5 debug
  workflow).
- Pytest suite covering the daemon modules and the UI pages (dev-only, not
  part of the docker image) and a ruff lint setup for the maintained source.
- First-start onboarding wizard (`/onboarding`): a three-step stepper - the
  vault API URL (+ optional host) with a **Check** button (the same DNS
  vetting + status check the run preflight makes) and **Save** (new Settings
  keys `vault_api_url` / `vault_api_host`; empty allowed = environment
  fallback; skipping is allowed but flagged), the task list (per-task enable
  toggles, an **Import from INI** button that adds only the (service, user)
  pairs missing from the Task table - including ones the user deleted - and a
  manual **New task** form), and a **Finish** step. While active, every
  authenticated page redirects to it; upgraded installs (a password hash
  exists and at least one task is enabled) are auto-completed on daemon start.
- Docker Compose stack (`docker-compose.yml`) for the daemon: builds from the
  root `Dockerfile`, UI port `${BC_UI_PORT:-8766}`, the per-run noVNC live
  view (websockify range `6080-6095`), `host.docker.internal:host-gateway` to
  reach host-local services, and an optional self-hosted ntfy behind the
  `ntfy` compose profile.
- Vault API configuration in the UI: new Settings fields `vault_api_url` /
  `vault_api_host` (settings page and the wizard's vault step); a non-empty
  Settings value wins over the `BW_API_URL` / `BW_API_HOST` environment, so a
  wrong vault URL can be fixed from the browser even with a read-only
  `apps/.env` mount (the runner exports the effective values into the
  environment before the vault calls; empty values keep the legacy env-only
  behavior).
- Phased login protection for task runs (issue #20, contract in
  [doc/SAFE_LOGIN.md](doc/SAFE_LOGIN.md)): a new recipe method `login` with an
  explicit success locator and, for multi-factor portals, ordered `phases`
  (each `steps` + `submit` + `success`; the last phase must prove the final
  success locator). The runner skips the block when the success locator is
  already visible (a live session), reserves one attempt of a persistent
  failure budget before the first submission, submits each phase exactly
  once, and consumes the reserved attempt without retry when a submission's
  outcome is uncertain.
- Persistent login failure budget per task (additive Task columns
  `login_failures`, `login_failure_limit`, `login_locked`,
  `login_cycle_active`, `login_pending_run_id`; existing databases are
  migrated in place). Reaching the limit (default 2, configurable per task
  and per recipe) locks the task: scheduled, manual and CLI runs are refused
  until an explicit clear, a crash or restart settles an in-flight attempt
  (the orphan cleanup consumes it), and a successful session proof resets the
  budget.
- Login state in the Web UI: a Login column on the dashboard (available /
  pending / blocked; the bulk run skips blocked tasks and Run now is
  disabled while blocked), the budget state on the task detail page
  (unproven attempts / limit), and a "Clear login block" button (idle +
  locked only, confirm dialog) that grants exactly one further attempt while
  preserving the profile and schedule.
- An ntfy notification when a task's login is locked (existing `ntfy_topic`
  transport; task id and failure count, a deep link to the task detail when
  the UI base URL is set).
- Bounded Playwright collection actions (issue #18): two new terminal
  recipe methods that take one page locator plus one options object -
  `click_until_absent` drives a cumulative "load more" control until it is
  absent or hidden (every click must increase the visible progress count;
  `max_clicks` 1-100, `timeout_ms` 1-120000; page-replacement pagination and
  virtualized lists fail closed), and `download_all` downloads every item of
  a stable ordered list (non-empty unique `key_attribute` per item, exactly
  one download per click observed over a full per-item `event_window_ms`
  window, `max_items` 1-200, `timeout_ms` 1-600000, with the per-item event
  budget re-validated against the deadline before every click). Collection
  steps are single-attempt (no automatic retry after partial side effects),
  cannot be nested under `expect_download` or marked `graceful: true`, and
  an operator resume of `download_all` skips the item keys already persisted
  for the step; a suggested filename already saved earlier in the run fails
  instead of being overwritten.
- Contributor guides (issue #27, D02/D05/D07): `doc/QUICKSTART.md` (tested
  daemon setup with a local first-check procedure), `doc/TROUBLESHOOTING.md`
  (symptom guide), and `doc/RECIPE_AUTHORING.md` (recipe author guide with a
  credential-free synthetic example,
  `doc/examples/recipe-pw__synthetic.yaml`). An automated test
  (`tests/test_doc_recipe.py`) runs the guide's recipe end-to-end against the
  bundled mock portal so the documented steps stay verified.

### Changed

- The Docker image no longer sets a default `TZ` (previously
  `Europe/Berlin`). Daemon calendar dates and cron schedules now use the
  zone selected through the shell or the root `.env` (see the timezone
  entry under `### Added`), defaulting to `UTC` when unset or empty.
  Existing installations that relied on the image's Berlin default must
  set `TZ` explicitly to keep their previous local dates and schedules;
  after changing the setting, recreate the daemon with
  `docker compose up -d billcollector` and check the task schedules.
- Deploys now reuse the BuildKit layer cache: the changing `REVISION` build
  arg (its value is part of the cache key of every `RUN` step, so it
  invalidated the whole cache on every deploy) is gone from
  `install_docker-image.sh`, and the `Dockerfile` installs the Python
  dependencies and the Playwright browser before copying the application
  code. A code-only deploy re-runs just the final `COPY` + `chown`; a
  doc-only deploy builds all-`CACHED`.
- The docker image now runs as a non-root user (UID/GID 1000, overridable via
  the `APP_UID`/`APP_GID` build args) with container hardening aligned to the
  flowcool fork: OCI image labels, `VOLUME /apps/Downloads`, dedicated `HOME`,
  amd64 build guard. `install_docker-image.sh` no longer takes an engine
  argument (the legacy `playwright` value is still tolerated) and sets the
  ownership of the Downloads/db mount targets for the non-root user. Its
  mount targets are no longer hardcoded: `CONSUMER_DIR`/`DB_DIR` are read from
  the environment or a `.env` file next to the script (validated before the
  build), and `SKIP_MOUNT_SETUP=1` skips the mount step for local image
   builds. `deploy_remote.sh` forwards the two variables to the NAS. It also
  creates and chowns the daemon compose bind paths (`apps/data`,
  `apps/browser/profiles`) so the first `docker compose up` does not create
  them root-owned and the non-root daemon cannot write into them.
- The shared foundation (database, vault client, page-state recording,
  downloads, notifications, control protocol) was extracted into the
  `apps/billcollector/` package, which the batch entry points
  (`BillCollector.py`, `BillCollectorServices_pw.py`) now import as well; the
  cron-driven batch path is unchanged.
- The single-service manual run UI (`apps/bc_ui.py`, added in v0.3) is
  replaced by the daemon web UI.
- README restructured around the daemon as the primary Quick Start (clone,
  `apps/.env`, `docker compose up -d --build`, set the password, walk the
  wizard, first task); new sections for daemon mode (env vars, container
  semantics), UI usage per page, cron-to-daemon migration, and the F5 debug
  workflow; the legacy batch section is now marked deprecated.
- Concurrent executions of one task are now refused by a per-task file lock
  held for the duration of the run (`task-locks/` under the data dir, never
  unlinked): a second CLI or daemon start of the same task stops before
  touching the recipe, the vault, or a display. Task claiming is guarded in
  the database (locked or pending login tasks are refused, and a rejected
  contender cannot release a task another active run still owns).

### Deprecated

- The cron-driven batch mode (`BillCollector.sh` + cron, a headless
  `docker run` per cron tick) is superseded by the daemon (per-task
  scheduling, live supervision, pause-and-step-in) and marked deprecated in
  the README. The wrapper keeps working as the rollback path (its flock and
  `docker run` behavior is unchanged); it now prints a deprecation notice to
  stderr on every start.

### Removed

- Legacy Selenium `Dockerfile`; `Dockerfile_pw` renamed to `Dockerfile` (the
  single Playwright/Chromium image).
- The `org.opencontainers.image.revision` OCI image label (fed by the
  `REVISION` build arg); the deployed commit is recorded in the deploy log
  instead (`deploy_remote.sh` prints `git log -1`).
- The inert `.commit_id` file, its `.gitattributes` `export-subst` hook, and
  the `Commit-ID` print block in `BillCollector.sh`. The substitution only ran
  on `git archive`, which the deploy never uses (it fetches + resets), so the
  committed value was always stale; the deployed commit stays visible in the
  deploy log.
- `doc/TODO.txt` (stale scratch notes).
- `apps/bc_ui.py` - the v0.3 single-service manual run UI, replaced by the
  daemon web UI.

### Fixed

- Helper imports preserve explicit `PLAYWRIGHT_BROWSERS_PATH`. Empty browser
  cache variables fall back to `BC_BROWSER_DIR`, then the bundled directory.
  With `BC_BROWSER_DIR` set, the legacy batch profile follows its `profile/`
  subdirectory. Browser launch logs include the exception class and a fixed
  recognized cause, including sandbox startup failures, without raw error text.

- Resolve one exact full vault item name, then fetch credentials and fresh TOTP
  by its validated id (#48). The pinned local HTTP transport preserves endpoint
  queries while continuing to refuse queried base URLs and unsafe authorities.

- Load the persistent scheduler job store while paused, rebuild it from Task,
  then resume (#47). Disabled or deleted tasks cannot fire stale overdue jobs.

- Parse numeric cron weekdays with crontab numbering (0/7 Sunday, 1 Monday)
  in both the task editor and scheduler (#46). Invalid stored schedules are
  skipped with their task id. Ambiguous legacy forms `1/2`, `mon-5`, `01` and
  `*/02` are rejected; use named weekdays before rolling back to an older
  binary.

- Keep residual daemon exception messages and tracebacks out of per-run logs
  and SQLite notes. Retain fixed method/category diagnostics for scan, OTP,
  screenshot, browser-launch and unexpected runner failures.

- Pinned `tzdata` in `apps/requirements.txt` so the Python dependency check in
  the image build passes.
- Avoid recommended development packages in the initial Python APT install,
  keeping DejaVu fonts explicit to preserve browser/UI font fallback.
- Check Python dependencies at build time and remove pip/wheel installers from
  the final image while preserving local virtual environments.

- Vault request diagnostics retain HTTP status and retry information without
  logging response bodies, request URLs or raw network exceptions. A locked or
  failing vault status is logged as its parsed state only.
- `setup_logging` silences the `urllib3` logger in every entry point: its DEBUG
  records contain request URLs with private vault item names.
- Exclude local credentials, logs, browser sessions and other runtime artifacts
  from Docker build contexts; retain example configuration and source fixtures.
  Check: `python3 tests/check_docker_context.py` (Docker with BuildKit).
- **Breaking:** the image no longer contains `apps/.env`. `BillCollector.sh`
  mounts it read-only at `/apps/.env`; a direct `docker run`, compose file or
  scheduler must add the same mount.
- Validate and pin the actual local vault API target, bypass ambient proxies and
  refuse redirects while preserving the existing request retries and TOTP handling.
- **Breaking:** `BW_API_URL` must be a plain-HTTP URL resolving only to loopback or
  private addresses; HTTPS and public targets are refused. `VAULT_HOST` is no
  longer used. See [doc/vault_transport.md](doc/vault_transport.md).
- The CLI debug switch (`BillCollector.py` 2nd positional argument) now honors
  its value: `debug`/`True`/`1` turn debug mode on, `False`/`0`/`no`/`off` keep
  it off. The previous presence-only check forced debug on for any value, so the
  documented `BillCollector.sh <ini> False` smoke run unexpectedly ran headed
  with debug logging.
- Retained browser evidence is now secret-safe in the Playwright runner and
  the legacy batch path (issue #10): input values are no longer used as
  locator names for editable fields (role-only candidates for unlabelled
  textboxes), the static label of submit/button/reset inputs is kept as the
  button name, link/download/page URLs are stored without query strings,
  fragments, path parameters or user info (`blob:`/`filesystem:` keep their
  sanitized inner URL), and step failures record the step, method and a
  fixed failure category (download failures additionally log the exception
  type) instead of raw exception text.
- README daemon-migration section: the example cron for the 1st and 15th
  at 06:00 had six fields (`0 6 1 1,15 * *`) and was rejected by the
  five-field parser used by the scheduler and the UI; corrected to
  `0 6 1,15 * *` (issue #27, D08).

- Onboarding task switches are independent: toggling a switch now updates
  only its own task's enabled state and scheduler registration (previously
  every switch read the last-created switch's value, so in a multi-task
  setup enabling one task could leave it disabled) (issue #27, F07).
- Bundled recipe `$schema` references and the recipe generator now use the
  recipe-relative `recipe-pw-schema.yaml` instead of a workstation-absolute
  path (editor/contributor only; runtime recipe behavior is unchanged).

- Runner import no longer creates the legacy `apps/db` directory (issue #43):
  the directory is now created when the legacy database is first opened, so
  an unwritable application tree no longer raises `PermissionError` at
  import. Legacy first-use creation and the daemon's configured runtime
  directories are unchanged.

## [v0.4] - 2026-10-02

### Added

- Local regression test environment (`tests/`): a mock web portal with
  scenario sites (happy path with OTP and downloads, bad login, graceful step
  failure, download failure, empty document list, CAPTCHA-style friction) and
  a harness (`tests/run_regression.py`) that executes a scope INI through the
  production scraping engine and verifies per-scenario expectations (engine
  return value, DB rows, downloaded files, exit semantics), including a
  `--vault` end-to-end mode against the real Vaultwarden.

### Changed

- Vaultwarden API client hardened: explicit 10 s timeout per request, 3
  attempts with backoff on transient failures, final 4xx responses reported
  as a status-carrying error; the "No TOTP" magic string is replaced by a
  proper 400-status check (no TOTP is now an expected condition, not an error).
- `deploy_remote.sh` is tag-aware: point `GIT_BRANCH` at a release tag for a
  one-command NAS rollback.

### Fixed

- Error propagation: a failed step now aborts the service/user pair's run
  (respecting `graceful`), every started service run is always finalized in
  the DB, the remaining services still run, and the process exits with code 1
  if any pair failed.
- Duplicate runs are rejected: a `flock` guard in `BillCollector.py` and
  `BillCollector.sh` (`apps/.bc.lock`) so overlapping cron starts, a UI run
  plus a manual run, or two manual runs can no longer collide.

## [v0.3] - 2026-09-27

### Added

- NiceGUI manual run UI (`apps/bc_ui.py`): start/stop the run of a single
  service from the browser and watch its output live; new `--service <NAME>`
  filter for `BillCollector.py` (the call format `<ini> [debug]` used by cron
  stays compatible).

### Changed

- Logging reworked on the `logging` module: rotating `bc.log`
  (5 MB x 5 backups) plus plain stdout, replacing the print-based logging.
- Dependencies refreshed: Python 3.12, Playwright 1.63.

### Removed

- Selenium support (browser driver, recipe format, install paths) - Playwright
  is the only browser automation engine.

## [0.1pw] - 2025-07-10

First release with Playwright support; Selenium and Playwright run side by
side, selected per ini section.

### Added

- Playwright support in parallel with Selenium: the ini file gains per-library
  sections (`[Selenium]` / `[Playwright]`), the new `BillCollectorServices_pw.py`
  engine, and the first Playwright recipe (`recipe-pw__winsim`); all Selenium
  recipes were renamed with a `recipe-se__` prefix.
- Step-by-step run tracking in SQLite (`apps/db/bc.db`): every step's method
  chain and the interactive elements found on the page are recorded - the
  foundation for the self-healing idea.
- Full recipe creation workflow: `BillCollectorCreateRecipe_pw.py` generates a
  YAML recipe from `playwright codegen` output.
- New Playwright recipes: 1und1, Buhl, DATEV, KabelDeutschland, Nuernberger.
- `Dockerfile_pw` (Ubuntu 24.04, Playwright Chromium + ffmpeg) and
  `install_docker-image.sh playwright`.
- `install_local.sh` updated for Playwright/Chromium.
- `deploy_remote.sh`: SSH into the remote host, run `git fetch`, and build the
  docker image.
- Repository block diagram (`doc/BillCollector_Repo.svg`).

### Changed

- `install_local.sh` and `install_docker-image.sh` take the automation engine
  as an argument (`selenium|playwright`).
- Deployment improved; the container now exposes a `db` volume.

### Fixed

- `1und1` recipe: adapted to the login page's changed placeholder text.

## [selenium-final] - 2025-04-15

Last Selenium-only release. The Selenium stack was frozen at this tag; all
subsequent development went into Playwright.

### Added

- Selenium `switch_to` methods for iFrame handling.
- New recipe: Freenet Mobilfunk.
- `.commit_id` file to track the deployed commit ID.

### Changed

- `bitwarden_api_check_status`: improved error checks.
- `buhl` recipe: adapted to the website's changed cookie consent dialogue
  (shadow DOM).
- Dockerfile improved by avoiding bash script injection.

### Fixed

- Faulty `BillCollector.sh` corrected.

## [v0.1] - 2025-03-23

First public release.

### Added

- BillCollector core: Selenium-based document retrieval from web service
  portals, Vaultwarden integration via the Bitwarden API, YAML recipe format
  with JSON schema (`bc-recipe-schema.yaml`).
- Initial recipe set: 1und1, Buhl, DATEV, KabelDeutschland, Lichtblick,
  Nuernberger, winSIM.
- Docker image and installation scripts (`install_docker-image.sh`,
  `install_local.sh`), cron wrapper `BillCollector.sh`.
- README, issue templates (bug report, feature request).
