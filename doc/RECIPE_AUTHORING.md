# Write and verify a recipe

Use the daemon's [method contract](RECIPE_METHODS.md) and
[phased-login contract](SAFE_LOGIN.md). This guide explains how to use them.
The public implementation is the execution authority. A contract requirement
or an approved PR is not proof that a release already enforces it.

## Link a task to its recipe and vault item

For service `ExampleMobile`, the default file is
`apps/recipes_playwright/recipe-pw__examplemobile.yaml`. Spaces in the service
name become underscores in the filename. The vault item keeps the original
service/account names: service `ExampleMobile`, account `Home` selects
`ExampleMobile Home`. A blank account selects just the service name.
The filename path can also be overridden per task.

Use one service per task recipe. Use a relative `$schema` reference to
`recipe-pw-schema.yaml` for files beside that schema. When a recipe lives
elsewhere, pass the schema explicitly to the validator. Do not commit a
workstation-specific `/home/...` schema path.

## Adding or updating recipes via the mounted directory

The reference Compose deployment mounts `apps/recipes` on the host as a user
recipe overlay (the container variable `BC_RECIPE_EXTRA_DIR` points at it). It
lets you add recipes for services the image does not ship, or update a shipped
recipe, without a rebuild:

- **Naming.** Use the same convention as the built-in recipes:
  `recipe-pw__<serviceName>.yaml`, the service name lowercased with spaces
  replaced by underscores (service `ExampleMobile` ->
  `apps/recipes/recipe-pw__examplemobile.yaml`). Canonical catalog keys are
  lowercase and match `^[a-z0-9_ -]+$`; generated path components enforce the
  same character set after local display-name normalization. Separators,
  traversal segments and other characters are rejected.
- **Precedence.** At run time a file in the overlay wins over the built-in
  recipe of the same name (a shadow). A service with a file in neither place
  fails before vault or browser access, as today. Built-in recipes stay
  maintainer-owned and update with the image; a shadow you keep wins across
  image upgrades until you update or delete it - there is no auto-merge.
- **Save behavior.** The UI recipe editor loads the effective recipe (the
  shadow when present) and saves into the overlay: saving a built-in service
  writes its shadow, which then wins from the next run. With no overlay
  configured (a direct `python -m billcollector` run without
  `BC_RECIPE_EXTRA_DIR`), saves go to the built-in location, as before.
- **Durable history and export.** The mounted folder is the durable store -
  exporting your recipes is copying the directory. **Save** writes the local
  recipe file only and never commits, so per-edit git history is up to you:
  mount a git checkout instead of a plain folder and commit your edits
  yourself (or use the editor's explicit, quality-gated **Contribute / Push**
  action to publish a verified recipe upstream).
- **Invalid overlay files fail loudly.** An overlay file that does not
  validate fails the service at load/run time with the usual structured
  error; the built-in recipe is not silently used as a fallback. A schema file
  inside the overlay is ignored - validation always uses the built-in
  `recipe-pw-schema.yaml`.

## Publishing a verified recipe

The recipe editor's **Contribute / Push** action publishes a verified
recipe to the recipes repo as a pull request. The button stays disabled
until all five quality gates pass: schema validation, semantic checks,
sanitization (no secrets or contact data), a clean automatic run whose
content matches the saved file, and a diff against the current catalog
entry.

- **Mode A - one-click PR** (shown when a `GITHUB_TOKEN` is available
  and the target repo is resolvable): one click clones the repo, writes
  the recipe file plus the `index.json` update, runs the app-owned catalog
  validator against that data, commits `recipe(<service>): add|update recipe`
  with `BillCollector-Version` / `Recipe-Schema` / `Verified-At`
  trailers, pushes the branch `recipe/<service>-<YYYYMMDD>`, and opens
  the PR against the catalog's base branch (an open PR for that branch
  is reused, so a retry is safe).
- **Mode B - copy-paste** (always available): the redacted PR summary
  (with a ready-to-paste `index.json` entry and the recipe's
  `sha256`) and the sanitized recipe YAML, ready to paste into a manual
  PR.

The pre-push validator is `apps/billcollector/catalog_gate.py`, not a script
from the contribution clone. It runs with a scrubbed environment, trusted
working directory and no network path; clone `tools/` and `sitecustomize.py`
files are never executed. The recipes repository CI still has its separate
`tools/validate_catalog.py` copy. Maintainers must keep index/hash/serviceName
checks, optional keys, the ISO country list and the full recipe gate in sync.
When the canonical checkout is available,
`tests/test_bc_gitcommit.py::test_app_validator_matches_canonical_catalog_validator`
compares both validators on positive and negative fixtures; otherwise that
maintenance test skips explicitly.

### Getting write access (Mode A)

Mode A pushes from your GitHub account, so that account must hold
collaborator **Write** access to the recipes repo — a fine-grained token
can only grant what your account already has. A normal user's account
does not have it by default, so request it first:

1. Open an **issue** on
   [`s-t-e-f-a-n/billcollector-recipes`](https://github.com/s-t-e-f-a-n/billcollector-recipes)
   titled `Write access request: <your-github-handle> (<service>)`, with
   your GitHub handle, the service, and "I'd like the one-click
   Contribute / Push." in the body.
2. A maintainer grants access: repo **Settings → Collaborators → Add
   people → Write** (or you accept the invitation they send you).
3. Then create the fine-grained personal access token and set it in the
   container (below).

One-time setup for Mode A: create a fine-grained GitHub personal access
token scoped to the recipes repo only, with *Contents: Read + Write* and
*Pull requests: Read + Write*, add `GITHUB_TOKEN=...` to the root
`.env`, and recreate the container (`docker compose up -d
billcollector`). Without a token the push button stays hidden and Mode B
remains available. The optional **Contribute repo** setting
(`recipe_contribute_repo`) points Mode A at a different HTTPS GitHub
repo URL; empty derives the target from the catalog URL.

Note: a token whose account lacks write access still shows the push
button, but the push fails with a `403`. The in-app failure hint points
back here — request write access (step 1 above) or fall back to the
copy-paste Mode B.

### Publishing with copy-paste (Mode B)

Mode B needs no token and no git. The dialog already builds the two
artifacts, and both are required (the repo's CI validates that
`index.json`, the recipe file, and the file's `sha256` agree):

- the **sanitized recipe YAML** → becomes the recipe file
  `recipe-pw__<service>.yaml`;
- the **`index.json` entry** → goes into the repo's `index.json`.

**Web-UI flow (no git):**

1. Copy the sanitized YAML and the `index.json` entry from the dialog.
2. On `s-t-e-f-a-n/billcollector-recipes`, **Fork** the repo.
3. In your fork, **Add file → Create new file** named
   `recipe-pw__<service>.yaml` and paste the YAML (for an existing
   recipe, edit that file and replace its contents).
4. Edit `index.json`: add the entry, or replace the existing entry for
   `<service>`; keep it valid JSON. For a manual PR set the entry's
   `source` to the URL of the branch you are opening.
5. **Commit** to a new branch named `recipe/<service>-<YYYYMMDD>`.
6. Click **Compare & pull request** → target
   `s-t-e-f-a-n/billcollector-recipes`, base `main`, head your branch.
7. Paste the dialog's PR title and body, then **Create pull request**.

**Git flow (technical):** fork/clone, add the recipe file, edit
`index.json`, commit `recipe(<service>): add|update recipe` with the
`BillCollector-Version` / `Recipe-Schema` / `Verified-At` trailers, push
the branch, and open the PR. Mode A automates exactly this.

After a PR merges, the recipe ships in the next catalog release with
`origin: community` and your name preserved.

## Chain locators and actions

Each step starts from the Page. Methods run in order. A returned locator or
frame becomes the next chain object. An action returning `None` keeps the
previous object. Properties such as `first` take no arguments. A later step
starts from Page again.

```yaml
services:
- serviceName: synthetic
  steps:
  - step: 1
    methods:
    - method: get_by_role
      arguments:
      - role: link
      - name: Invoice
      - exact: true
    - method: first
    - method: click
```

Use the closed method surface of the
[method contract](RECIPE_METHODS.md#2-dispatch-model-the-playwright-surface) -
the allowlisted methods only, and `press` restricted to `Enter`, `Tab` and an
exact `{{OTP}}` key -
not the full Playwright API: a version bump does not add methods to the
surface. For example, `get_by_label` and `get_by_placeholder` take a `text`
argument. `press` takes `key`, not `value`. A Page-level `click` requires
`selector`; a locator's `click` does not. The C3 reference describes the
surface, the reserved names and the safety contract.

`arguments` is a list of option objects merged into keyword arguments. Prefer
one key per object for ordinary Playwright methods. A collection action uses
one object containing all its required options. Match argument names and types
to the installed API; schema validation alone does not catch every typo in the
current public runner.

## Safety contract (closed surface)

The daemon enforces a mechanically read-only recipe surface (R1). It
holds on every save, load and run start, plus at runtime (the dispatch
check and the download chokepoint); a violation is a structured error
naming the service, step, method and - for control words - the argument
key and the matched word, never the argument value.

- **Methods.** Only the [allowlisted methods](RECIPE_METHODS.md#2-dispatch-model-the-playwright-surface)
  run; `press` sends only `Enter`, `Tab` or an exact `{{OTP}}` key. `evaluate`, `route`,
  `keyboard`, `mouse`, `request` and the like are rejected - there is no
  arbitrary JavaScript, raw keyboard/mouse input or network
  interception.
- **Navigation.** `goto` requires HTTPS and refuses loopback, link-local,
  private/reserved addresses, `localhost` and `host.docker.internal`. Public
  HTTP requires the explicit opt-in in
  [Configuration](CONFIGURATION.md#environment-variables); private destinations
  have no production opt-in. Loopback fixtures use test-scoped policy
  monkeypatching only.
- **Locator targets.** The targeting values of the locator methods must
  not name a dangerous control: the DE/EN/FR control-word blocklist
  (pay/zahlen/payer, transfer/überweisen/virement, delete/löschen/
  supprimer, remove/entfernen, deactivate/deaktivieren/désactiver,
  wire, remit, terminate/kündigen, résilier) is matched case-insensitively
  on whole words, so `Zahlung` or `payment` (document nouns) pass while
  `Zahlen` or `pay` (imperative controls) are caught. `fill`/`press`
  values, step descriptions and `wait_user` prompts are not scanned.
- **Downloads.** A downloaded file enters the archive only with one of
  the extensions `pdf`, `csv`, `xlsx`, `zip`; anything else is refused
  at the shared download chokepoint and the step fails under the normal
  abort/graceful semantics.
- **No per-recipe override.** A legitimate collision - a real portal
  control whose label shares a seed word - is resolved by a contract PR
  that revises the word or the matching rule, referenced from an issue,
  not by an exemption in the recipe.

The guarantee is mechanical, not a proof of portal semantics: a control
whose label avoids the seed words is not caught. Keep the portal
interaction in your recipe to navigation, reading and downloading.

## Login, TOTP and variables

Use the standalone `login` action for automatic credential submission. Its
preparation chains end in `fill`; its submit chain ends in `click` or
`press` with `key: Enter`. Choose a success locator unique to the authenticated
state. For password then TOTP, use two phases and different intermediate/final
success markers. The final phase must prove the top-level login success marker.
The [synthetic recipe](examples/recipe-pw__synthetic.yaml) shows this structure.
Legacy `fill`/`click` login sequences do not receive this transaction budget.

An optional TOTP belongs to the portal flow. The vault client permits an item
without TOTP, but a recipe that always fills an OTP field still needs a usable
code. Use a separate recipe or a deliberate manual checkpoint for a genuinely
different portal flow. Never substitute a real TOTP secret into a committed
example.

Credential placeholders `'{{USERNAME}}'`, `'{{PASSWORD}}'` and `'{{OTP}}'`
are accepted only as the entire `value` of a `fill` argument; `{{OTP}}` is
also accepted as the entire `key` (or positional key) of `press` on a Frame
or Locator target. Page-level OTP press is refused because its focused frame
cannot be bound safely. Inline
strings, nested objects, argument keys, locators, prompts, `goto` URLs and all
other sinks are rejected at validation and again at dispatch.

Before a credential fill or OTP press, the runner resolves the actual target
frame URL and requires a vault item URI with the same scheme and effective
port and either the exact host or the same eTLD+1 (using an offline public
suffix list). A missing, malformed or non-matching URI fails closed before
credential substitution. Date variables may expand inline in argument values;
replacement values are never parsed a second time.

A `wait_user` step pauses before execution and is consumed on resume. Use a
standalone step with a clear prompt. When you add `until`, prefer a tested
`selector` or `role` locator on this baseline; `label`/`placeholder` keyword
normalization is part of the pending validation correction. A manual checkpoint
does not grant automatic retries or count manual submissions in the login budget.

## Training a protected-login recipe

A trained recipe can carry the phased [protected login](SAFE_LOGIN.md)
instead of a manual checkpoint. Two paths produce the proposal; both record
element metadata only, never a field value.

- **Helper recorder (offline/dev).**
  `apps/helpers/BillCollectorCreateRecipe_pw.py -g --url <login URL> --service
  <name>` opens a headed recorder on the login URL. Record the full flow:
  pass any challenge, log in, navigate to the document, and trigger the
  download. The credentials are offered to the display clipboard like the
  manual session's assist: the terminal prompt takes `u` (username), `p`
  (password), `o` (TOTP) - `Ctrl+V` pastes, `c` clears, `q` finishes. The raw
  `playwright codegen` subprocess is retired for this path because it writes
  every fill value to disk. After `q`, give the success marker (below); the
  recorder assembles the phased `login` block, validates the recipe, and
  writes `recipe-pw__<service>.yaml`.
- **Manual session (in-service).** Run the task in manual mode and press
  **Start capture** *before* you log in - right after passing the challenge:
  the capture trace then holds the credential fills, and the session-end
  trainer proposes the phased `login` block instead of the `wait_user`
  checkpoint. The proposal's review page
  (`/recipes/<service>?proposal=<run_id>`) shows a protected-login panel with
  the success-marker input and a **Train protected login** action that re-runs
  the trainer on the run's trace with your marker. A capture started after the
  login - or no marker given - keeps the manual `wait_user` login.

**Finding the success marker.** The marker is an element visible only in the
authenticated state - typically the account menu or profile link. Verify it is
absent on the logged-out login page (a marker visible there defeats the whole
protection: an unauthenticated run would skip the block), and stable across
runs (prefer a semantic selector such as `#account-menu` or
`role:link:Mein Account` over generated class names).

**Budget and timeouts.** `max_failures` (default 2) is how many consecutive
failed login transactions the persistent budget allows before the task
blocks. `timeout_ms` (default 10000) bounds how long the runner waits for the
success marker after a submission. `session_timeout_ms` (default 1000) is the
grace window that checks for an already-authenticated session before the
transaction starts: a visible marker skips the whole block and resets the
budget.

**Single phase vs. `phases`.** Both paths assemble the single-phase block: one
preparation chain ending in `fill` plus one submit (`click`,
`press(key=Enter)`, or the terminal fill for a portal that submits when the
credential field is filled). A portal that takes password and TOTP in separate
forms needs ordered `phases` with intermediate success markers - hand-write
that structure per the [phased-login contract](SAFE_LOGIN.md); the trainers
do not generate multi-phase blocks.

**Bot-challenge caveat.** The protected login protects the credential
submission; it does not pass a per-run bot challenge. A portal that re-presents
a challenge on every visit cannot be automated through the recipe - keep the
task in manual mode (the freenet pattern); the manual session's profile still
carries the login across runs.

## Pagination, empty lists and downloads

| Need | Action and proof |
|---|---|
| Expand a growing list | `click_until_absent`: exactly one supported page locator then the action; require visible-row count growth through `progress_selector`, `max_clicks` and `timeout_ms`. A visible disabled button is not completion. |
| Download a fixed list | `download_all`: exactly one page locator then the action. Supply a stable non-empty unique `key_attribute`, `max_items`, `timeout_ms` and `event_window_ms`. Prove stable ordering and exactly one download per click. |
| Download a date-sorted document list | `download_documents`: declare the row, date, optional ID and direct-download link selectors plus an `intent` strategy. Use an explicit date `format` whenever the portal's numeric day/month order could be ambiguous. See [Date-intent document collection](#date-intent-document-collection). |
| Bind invoice keys first | `bind_invoice_keys`: a standalone step whose own `locator` covers every control the following `download_all` clicks; one derived key per control. See [Bounded invoice-key binding](#bounded-invoice-key-binding). |
| Download one known document | `expect_download` with nested steps that trigger the click. Files pass through download tracking and per-task SHA-256 deduplication. |
| Handle an empty list | Prove the portal's explicit empty state in a synthetic fixture. A collection with no downloads can still finish as `failure` under current run-result semantics. |

For a ZIP transport, add `unpack: pdf` to the `download_all` options object.
The archive must contain exactly one member, including directory entries. The
member must be a regular file with a `.pdf` extension. Its content must start
with `%PDF-`, optionally preceded by a UTF-8 byte order mark.
This checks the transport type; it does not parse or repair the PDF document.
Absolute paths, empty/dot/parent components, backslashes, colons and control
characters are rejected. Safe subdirectories are allowed; only the member's
basename becomes the published filename. Symlinks and other special types,
encryption, unsupported compression, corrupt archives and CRC failures fail
before persistence. Only stored and deflated ZIP members are supported.
The ZIP transport is limited to 32 MiB and the uncompressed member to 64 MiB.
ZIP metadata reads are limited to 256 KiB before the member table is parsed.
The PDF stream is bounded too. The extracted bytes pass unchanged to the normal
save path, hash deduplication and optional notice identity. A rejected archive
saves no record and does not mark its collection key complete. Earlier saved
items remain saved. Without this option, downloads keep their current behavior.
The `unpack` option applies only to `download_all`. It is not supported in
`replacement_calendar.download_options`.

Collection actions cannot be graceful, nested under `expect_download`, or placed
in login phases. They use bounded, single-attempt execution. Later failure does
not undo prior saved records. Resume intentionally after checking partial effects.
For ordinary steps, three attempts can execute the full chain before a pause.
`graceful: true` means one attempt and continuation after a recorded failure.
Use it only for an optional control whose absence you have verified.

The current save path uses the suggested filename in the configured download
directory. A same-name file can be replaced. Test with isolated files; do not
claim collision-safe publication or archive delivery from a download result.

### Verified pause resume (protocol v5)

The AI-assisted recipe editor uses the handler-backed `resume_verified` control action with `expected_recipe_sha256` and the current proposal's locator prefixes. On the runner main thread it reads the recipe bytes once, compares the SHA-256, runs full recipe and phased-login validation, checks the pause target, and requires every proposed locator to return exactly one visible match. Only then does it update `Run.recipe_sha256` and release the pause. Hash, validation, target, probe, or evidence-update failures return `ok: false` and leave the pause active.

The validated document is kept as one snapshot for the current step, download wrapper, and all remaining steps. Verified resume never falls back to older in-memory steps or re-reads a different file for the tail; a new pause clears a stale snapshot. Ordinary non-AI Resume keeps its existing disk/fallback behavior. `pause_reason` remains set, so a repaired or resumed run does **not** become clean publication evidence - contribution still requires a separate unpaused automatic success.

The AI repair scope remains bounded: locator replacement for `step_failed` and `download_failed`, graceful locator-plus-click insertion immediately before the failed top-level step for `step_failed` only, and nested locator replacement inside a preserved `expect_download` wrapper for `download_failed`. Download insertion, wrapper changes, arbitrary positions/actions, and full-recipe model output are rejected. Ordinary Save remains available after recipe validation, but AI-derived editor content stays locked until a fresh proposal/probe cycle satisfies the gate.

The login-specific `resume_login` action (protocol v5) accepts `expected_recipe_sha256` and `mode`. In `verify` mode it reloads the sole single-phase login block for the task service, validates identity and hash, and evaluates only the reloaded final success locator through the runner's proof factory. Preparations and submit are never executed, and ordinary Resume keeps its existing behavior. Evidence is updated only after proof; failures leave the pause active.

In `retry` mode, one explicitly confirmed retry is allowed per run. The runner checks effective budget before any preparation, rechecks final proof and recipe hash after preparations and again before dispatch, takes a fresh atomic reservation, and performs at most one submit. Existing-session proof skips reservation and submission. Failures settle at most once and disable further retries for that run; `RunInterrupted` propagates without settlement so orphan recovery can settle conservatively. Budget refusal returns `login_blocked` and aborts the run. The confirmation dialog shows the diff, estimated budget, and the warning that portal idempotency cannot be proven. Ordinary Resume remains verify-only.

Single-phase legacy-login adaptation uses a separate `/login-adapt/<service>` review page and a hash-checked proposal artifact outside the active recipe path. Its activation Save is for the next run only; the page intentionally offers no resume action. Retry once is available only from the `login_failed` failure panel under its explicit confirmation dialog, not from this review page.

### Opt-in incremental downloads

The daemon supports `incremental: true` in `download_all` options (issue #50).
The default and `incremental: false` keep full acquisition. The legacy batch
runner rejects `incremental: true` before any click; it has no persistent keys.

Opt in only when each `key_attribute` value is stable, unique, and identifies
a notice that the portal never corrects in place. A constant button key or a
changing signed URL is not suitable. Keys do not detect content revisions.
Portals that can correct notices, including Bourse Direct, must fetch originals
and use `notice_identity` instead.

The daemon stores `<key_attribute>=<key>` in the nullable `Download.source_key`
column. Keys are scoped to the task and attribute. Old rows remain NULL; no
backfill occurs. Changing the task or attribute starts a separate key scope.
The download journal retains keys across recovery. Known keys are skipped
without clicking or comparing content. An all-known non-empty list completes
with `Run.result=success` and the explicit log `all items known`. Empty or
invalid lists still fail. No new control-protocol or result field is added.

The schema change is additive. Reverting this feature leaves the nullable
column and existing rows intact; older code can ignore them.

### Date-intent document collection

Use `download_documents` when a portal offers a table of dated documents and
the recipe should select by parsed date rather than trusting DOM order. The
full argument contract is in [Recipe method contract](RECIPE_METHODS.md#download_documents-date-intent-bounded-collection).
A minimal all-unseen recipe looks like this:

```yaml
- step: 3
  methods:
    - method: download_documents
      arguments:
        - documents:
            container: "table.invoices tbody tr"
            fields:
              date:
                selector: "td.date"
                format: "DD/MM/YYYY"
              id: "td.invoice-number"
              link: "a.invoice-download"
          intent:
            strategy: "all_unseen"
            sort_by: "date"
            limit: 20
            verify:
              min_candidates: 1
              require_date_parse: true
```

- Choose `newest_only` for one current document, `all_unseen` for every
  unknown key within the optional age window, or `latest_n` for the newest N
  rows before dedupe. Every strategy sorts newest first, keeps stable DOM
  order for equal dates, and respects `limit` (default 20, maximum 100).
- Supply a stable `fields.id` selector when the portal exposes an invoice or
  order number. Otherwise identity is a SHA-256 digest of ISO date plus
  normalized link text. `fields.link` must be a direct download anchor, not a
  detail-page flow.
- Set an explicit `format` whenever numeric dates could be ambiguous. Without
  one, only strict ISO and numerically unambiguous day/month order are
  accepted; `03/04/2027` fails closed because both interpretations are valid.
  Localized month names use the declared `locale`; no system locale or
  date-guessing library is consulted.
- The complete visible column is parsed before the first download, up to 200
  rows. With `require_date_parse: true` (the default), any bad row causes a
  sanitized fatal `date_parse_failed`, even when it is not the newest row.
  With it false, bad rows are excluded and never guessed.
- `min_candidates` defaults to 1 so an empty or broken container cannot look
  like a successful empty collection. Set it to 0 only when zero visible rows
  is an explicitly proven portal state.

A successfully parsed column also produces a non-fatal
[date-order baseline observation](BASELINE.md#date-order-pattern). Direction
flips, anomaly changes, and coverage older than the stored window display
`date_order_warning`; they do not abort the run. A clean run advances the
pattern, a warning run leaves it unchanged, and confirmed latest-run acceptance
advances only that aspect. Existing recipes and other collection methods are
unchanged.

### Bounded invoice-key binding

Some portals render the invoice download controls without a stable HTML
attribute. The reserved `bind_invoice_keys` step binds a derived key to
each control before a `download_all` reads it:

```yaml
services:
- serviceName: example
  steps:
  - description: Bind every download control to its invoice number.
    methods:
    - method: bind_invoice_keys
      arguments:
      - locator:
          selector: div.svg-link__block[title="Télécharger"]
        key_from:
          row_cell: 1
        rebind_on_change: true
    step: 8
  - description: Download every listed invoice PDF.
    methods:
    - method: locator
      arguments:
      - selector: div.svg-link__block[title="Télécharger"]
    - method: download_all
      arguments:
      - key_attribute: data-bc-invoice-key
        max_items: 200
        timeout_ms: 600000
        event_window_ms: 10000
        incremental: true
    step: 9
```

- The step is standalone (one method, `graceful: false`, top-level); it
  resolves its own `locator` - it is not a locator + action chain.
- `key_from` is exactly one of `row_cell` (the Nth cell of the closest
  `tr`/`li` row) or `cell_selector` (the first descendant matching the
  selector within the closest `li`, direct text nodes concatenated).
  `key_format` is `raw` (default, trimmed text) or `month_year` (a French
  month label such as `juin 2026` -> `2026-06`).
- The step must be followed by a `download_all` in the same service
  carrying the same `key_attribute` (default `data-bc-invoice-key`); a
  dangling bind is a validation error. The bind's `locator` must cover
  every control the `download_all` clicks.
- Optional: `expand` (a `classList.replace` over all matches before
  binding - e.g. opening collapsed accordions), `incomplete_if` (fail
  when any element matches - a pagination-incomplete guard),
  `rebind_on_change` (re-derive and re-set the keys when the listing
  mutates), `require_key` / `require_unique` (default `true`; a control
  without a derivable key or a duplicate bound key fails the step).
- The derived key is untrusted portal data: it is validated (string,
  non-empty after trim, at most 200 characters) before it reaches the
  `key_attribute` DOM attribute and the `source_key` identity, and it is
  never a file path. There is no recipe-side JavaScript for this - a
  derivation the parameter space cannot express is a contract change,
  not a recipe workaround.

## Test without a real account

Start from a separate checkout. Install the development environment as described
in the README. Run from the repository root:

```bash
apps/.venv/bin/python -m pip install -r apps/requirements-dev.txt
apps/.venv/bin/python -m pytest tests/test_doc_recipe.py -q
```

Expected: the synthetic recipe passes schema/login validation and runs twice
against the loopback mock portal. Each run downloads the invoice and contract.
On the second run the per-task deduplication marks both as duplicates. The check
uses temporary database/profile/download paths, fake credentials and no vault
or archive consumer. The browser adapter runs headless. It does not prove the
Docker display stack, real TOTP fetching, portal account safety or a real
provider's selectors.

For a new recipe, add synthetic cases for session reuse, rejected login,
optional TOTP, changed selectors, empty lists, pagination, partial failure and
multiple PDFs as applicable. The existing `tests/test_bc_login.py` and
`tests/test_bc_collection.py` cover the generic action behavior.

The historical mock regression is a separate batch-engine compatibility check.
Run it in an isolated checkout without `--vault`. On a fresh legacy database,
initialize its schema first:

```bash
PYTHONPATH=apps apps/.venv/bin/python - <<'PY'
from BillCollectorServices_pw import DatabaseManager
from helpers import DB_FILE
manager = DatabaseManager(DB_FILE)
manager.conn.close()
PY
apps/.venv/bin/python tests/run_regression.py --ini tests/bc_regression.ini
```

Expected: `VERDICT: PASS`, seven service/account pairs and eight test downloads
cleaned up. This is not proof of daemon onboarding or a provider's live portal.
