# C7-aware codegen support + kabeldeutschland sparring

> Goal: improve the recipe-acquisition paths so they produce **working recipes
> with the C7 protected-login method** (phased `login` per
> `doc/SAFE_LOGIN.md`), and prove it by re-authoring the broken
> **kabeldeutschland** recipe (portal moved to vodafone.de/meinvodafone; the
> shipped recipe is invalid, doctor answers `fix_type: none`).
>
> **Completion:** the user establishes a working, productive kabeldeutschland
> recipe with the help of this plan: the task runs unattended (auto mode),
> Run-now completes with the PDF in Downloads, and the recipe uses the phased
> `login` method (dashboard Login column shows `protected`).

## Verified context (2026-11-30)

- Neither path emits a `login` block today: the codegen helper
  (`apps/helpers/BillCollectorCreateRecipe_pw.py`, `-t` translator) emits flat
  legacy fill/click login steps; the trainer
  (`apps/billcollector/trainer.py`) emits `goto` + `wait_user` + mapped
  capture events. The C7 login block is currently hand-written — the gap this
  plan closes (the 2026-11-30 session was stuck exactly there: which values
  belong in the block and where each comes from).
- Drive plan `completed/1795983629978-close-open-plans-remainder.md` Phase 4.2 pins the
  kabeldeutschland path (Option D) and the C7 conversion; Phase 4.0 (doctor
  re-verification, dashboard protected/legacy label) is done. The sparring
  below executes 4.2; on completion its progress line + the issue-27 plan's
  C7 section are updated.
- Contract anchors: `doc/SAFE_LOGIN.md` (execution semantics),
  `doc/RECIPE_METHODS.md` §3 (login block shape),
  `apps/billcollector/login.py` (`validate_success`, `login_options`,
  `validate_login_recipe`), `doc/examples/recipe-pw__synthetic.yaml` (shape).
- The daemon already has a **value-safe capture**: `_CAPTURE_INSTALLER_JS`
  (runner.py) records click/change/navigation/download metadata and never
  reads field values. The manual session's vault → clipboard assist
  (`_manual_clipboard_value` + `_x11_clipboard`) puts vault credentials on the
  display clipboard; the browser user pastes (Ctrl+V).
- `fetch_credentials(api_url, service, user)` resolves the vault item
  `<service> <user>` (exact-name rule).
- `.code/` (codegen artifacts) is gitignored.

## Resolved decisions (user, 2026-11-30)

1. **Scope: helper + trainer.** Both acquisition paths get C7-aware login
   block assembly.
2. **Single capture, login included** — one recording session starts at the
   login URL and covers challenge, login, post-login flow and download.
3. **Credentials are never stored.** They are retrieved from the vault and
   offered via the clipboard (copy & paste via RAM). Consequence: the raw
   `playwright codegen` subprocess is **not** used for new recordings (it
   writes every fill value — typed or pasted — to the output file on disk).
   The helper's `-g` path becomes a **value-safe headed recorder** in the
   daemon's capture style; the legacy `-t` translation of an existing
   codegen file stays (with a residual-credential scan).
4. **The login block is assembled mechanically**; the user's only manual
   input is the **post-login success marker** (a locator unique to the
   authenticated state). The helper asks in the terminal; the trainer's
   proposal review asks in the editor.
5. **Single-phase assembly only** (username/password, submit = click/press or
   terminal fill for input-triggered submission). TOTP `phases` stay
   hand-authored per `doc/RECIPE_AUTHORING.md` (out of scope for the
   automatic assembly; the sparring portal has no TOTP).

## Login-block detection (shared rule, both paths)

On the normalized event/item stream:

- A **credential fill** is a fill whose value is `{{USERNAME}}` or
  `{{PASSWORD}}` (mapped from the field label via the existing
  `VARIABLE_LABELS` keyword map; `{{OTP}}` fills also count).
- The **login section** starts at the first credential fill and ends at the
  first click/press after it → that is the `submit`. When no click/press
  follows (the last credential fill is followed by a navigation), the last
  credential fill is the `submit` (terminal fill, input-triggered
  submission, issue #36 shape).
- Items before the section stay ordinary steps before the `login` block
  (`goto`, consent clicks); challenge-frame events (the trainer's
  `challenges.cloudflare.com` marker) are skipped with a note.
- Items after the section map as today (`goto`/`click`/`fill`/`wait_user`,
  `expect_download` wrapping).
- With no credential fill in the capture: today's behavior unchanged (helper:
  flat legacy steps; trainer: `wait_user` login step).

## Part 1 — Product changes (offline; no portal needed)

### 1.1 Shared login-block builder (new, pure function)

A builder that takes (preparation steps, submit step, `success` locator dict,
options `max_failures`/`timeout_ms`/`session_timeout_ms`) and returns the
validated login step dict (numbered nested steps, single-phase shorthand
shape per the synthetic example). It runs `login.validate_success` /
`login_options` on its own output before returning, so an unbuildable block
is a reported error, never a written recipe. Lives where both the trainer and
the helper can import it (e.g. next to `trainer.py` in
`apps/billcollector/`).

### 1.2 Helper rework (`apps/helpers/BillCollectorCreateRecipe_pw.py`)

- **Value-safe recorder** (new sibling module, CLI-wired via `-g`): headed
  Playwright browser at `--url` with a fresh context (clean cookies); capture
  JS adapted from the runner's `_CAPTURE_INSTALLER_JS` (click/change
  metadata, navigations, `page.on("download")` for the download trigger —
  values are never read or written). Events stay in memory; a metadata-only
  trace sidecar (no values) is written next to the recipe location for
  forensics (gitignored area). Recording ends on user exit (browser close /
  Ctrl-C).
- **Vault → clipboard assist** in the terminal: prompts to copy
  `username` / `password` / `otp` to the clipboard, resolved like the manual
  session — task row looked up by service (dev DB), vault item via
  `fetch_credentials`, value to the display clipboard (xclip; WSLg bridges it
  to the Windows clipboard — if the user's display setup differs, the manual
  fallback "copy from the Vaultwarden UI" always works). The value never
  passes through argv, logs, or disk.
- **Assembly**: events → normalized items (reuse the trainer's mapping core —
  extract `_map_events`/`_build_steps`-level functions into the shared
  location so trainer and helper share them) → login detection (above) →
  login-block builder → **success-marker prompt** (selector, or role + name;
  validated) → full `billcollector.recipes.validate_recipe` gate before
  writing the YAML (fallback: the jsonschema check from
  `BillCollectorCheckRecipe` with a warning, when the daemon package is not
  importable).
- **`-t` stays** (translate an existing `.code/<service>.py`): existing
  interactive fill mapping, plus a **residual-credential scan** — the original
  fill arguments are remembered and the file is re-scanned after replacement;
  any surviving literal aborts with a loud warning (the file is gitignored,
  but a credential must not survive the mapping). The login split (shared
  rule) applies to the parsed steps as well.

### 1.3 Trainer extension (`apps/billcollector/trainer.py`)

- `train_recipe(trace, service, start_url=None, login=None)`: when the trace
  holds a login section **and** a `login` marker is supplied, the
  `wait_user` login skeleton step is replaced by the assembled `login` block
  (everything else unchanged: `goto` start, mapped items, `expect_download`,
  `close`; the proposal is still validated before return).
- The session-end call in the runner keeps its current signature (no marker →
  today's `wait_user` proposal), so the existing flow is a no-change
  regression.

### 1.4 Proposal review UI (`apps/billcollector/ui/recipes.py`)

On `?proposal=<run_id>`: when the run's stored trace holds a login section,
the editor shows a **protected-login panel** above the proposal: success
marker input (selector, or role + name) + optional `max_failures`, and an
action that re-runs the trainer with the marker (the trace is still in the
run's data dir) and reloads the proposal. Without the panel used, the
preloaded proposal is the `wait_user` one. Saving always goes through the
existing `save_recipe` validation gate.

### 1.5 Tests

- Builder: shape, validation pass/fail, terminal-fill submit, option
  defaults.
- Trainer: trace with login section + marker → `login` block in the proposal
  (validates); no marker → `wait_user` (regression); invalid marker rejected
  before the proposal; challenge events skipped (existing behavior).
- Helper: fixture recorded streams (vodafone-style: consent click + credential
  fills + submit + post-login + download) → split correct, challenge skipped,
  output validates; no-credential stream → legacy flat output (regression);
  residual-credential scan catches a surviving literal.
- UI: panel visible only when the trace has a login section; the retrain
  action produces the login-block proposal.
- Gates: `ruff check apps tests` + full pytest green
  (`LC_ALL=C apps/.venv/bin/python -m pytest tests/ -q`).

### 1.6 Docs

- `doc/RECIPE_AUTHORING.md`: new section **Training a protected-login
  recipe** — both paths (helper recorder, manual session with capture started
  **before** logging in), how to find the success marker (an element visible
  only in the authenticated state — e.g. the account menu / profile link;
  verify it is absent on the logged-out login page; it must be stable across
  runs), what `max_failures` / `timeout_ms` / `session_timeout_ms` mean, the
  single-phase vs. `phases` boundary, and the bot-challenge caveat (a portal
  that re-presents a per-run challenge cannot be automated — the task stays
  manual, the freenet pattern).
- README: the Contributing tip (recorder workflow, vault clipboard, success
  marker) and the Manual Tasks "Training" paragraph (start capture before
  login for a protected-login proposal; the review panel).
- CHANGELOG `[Unreleased]` entry.
- Commit per the dev-commits skill (per-item user confirmation), push Gitea
  `origin/dev`.

## Part 2 — Sparring: the open kabeldeutschland recipe

Live portal window (user present). Prerequisites: Part 1 on the dev tip and
deployed to the dev daemon; vault reachable; a display for the headed
recorder (the user's existing codegen setup).

1. **Confirm the login URL** in the window (forensics:
   `vodafone.de/meinvodafone/account/login` — verify it still resolves).
2. **Record** (helper `-g --url <login URL> --service kabeldeutschland`):
   in the recorder browser — pass any challenge (if the portal re-presents a
   bot challenge on every visit, stop: the auto path is infeasible, go to the
   fallback); log in via the clipboard assist (username, password); walk
   MeinVodafone to the invoice list and trigger the PDF download (the
   recorder captures it); **before exiting**, identify the success marker on
   the authenticated page (see 1.6 how-to) and verify it is absent on the
   logged-out page.
3. **Assemble**: confirm the credential mapping; enter the success marker;
   the helper assembles the `login` block, validates, and writes the recipe.
4. **Review the YAML** (locators, the `expect_download` wrapping, a consent
   banner step as `graceful: true` when the portal shows one; optionally feed
   the recorded stream to the LLM for locator quality — drive-plan 4.2
   allowance).
5. **Save through the gate** in the dev daemon's recipe editor →
   `apps/recipes_playwright/recipe-pw__kabeldeutschland.yaml` (replaces the
   invalid shipped recipe).
6. **Run-now** the kabeldeutschland task → green: run completes, PDF in
   Downloads (verify via the Downloads page / consumer folder).
7. **C7 final-session proof in the same window**: a second run — the success
   locator is visible at start, the `login` block is skipped (log evidence),
   the budget resets, the run completes (a deduplicated PDF is fine).
8. **Record**: commit (dev-commits); drive plan 4.2 progress line (date,
   evidence) + the issue-27 plan's C7 section (kabeldeutschland converted,
   commits).

**Fallback** (bot challenge per run, or no stable locator): manual task
session — noVNC login, capture started before login (the new trainer
option), success marker in the review panel, review + save; the task stays
manual / semi-automatic. Record the outcome in the drive plan; the C7
conversion for this service defers (the freenet pattern).

## Definition of done

- Part 1 committed to the dev tip (ruff + full pytest green); docs updated.
- Part 2 executed: the kabeldeutschland task in auto mode completes a green
  Run-now with the PDF in Downloads; the recipe uses the phased `login`
  method and the dashboard shows `protected`; the drive plan 4.2 and the
  issue-27 C7 section record the conversion with evidence.

## Risks

- **Portal drift before the window** → re-capture in the window; the old
  recipe is invalid anyway, nothing is lost.
- **A wrong success marker** (visible when logged out) would make the runner
  skip login unauthenticated → the pre-exit check in step 2.3 (absent on the
  logged-out page) is mandatory; a failure then just pauses the run as
  today's step failures do.
- **Per-run bot challenge** → the auto path is infeasible; fallback per
  Part 2.
- **Credential hygiene** → the recorder never reads or writes values; the
  vault value lives only in RAM/clipboard and is wiped the way the manual
  session wipes it (clipboard cleared after the session ends); the `-t`
  residual scan guards the legacy path.
- **Display/clipboard setup (WSL2)** → xclip-first with the manual-copy
  fallback; the window decides, both are supported.

## Out of scope

- TOTP `phases` automatic assembly (hand-authored, documented).
- The v0.7 tag/release (deploy-skill gate, user decision).
- Turnstile Track 1 (its own plan); the other services' C7 conversions
  (drive Phase 4.1); any manual-mode rework.

## Validation

- Part 1: the test suite of 1.5; `ruff check apps tests`; full pytest green.
- Part 2: green run (PDF in Downloads) + recipe through the validation gate +
  the C7 final-session proof; the protected label on the dashboard; the
  drive/issue-27 plan records.
