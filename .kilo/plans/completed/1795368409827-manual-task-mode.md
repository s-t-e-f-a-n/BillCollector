# Manual in-service tasks: user-driven browser sessions with vault credential assist and recipe training

> Status: DELIVERED (2026-11-29) — all chunks DONE (V2.1–V2.3, R2.1–R2.4,
> P.1–P.3); freenet pilot outcome (a): Turnstile passed by a real human in
> no-CDP Chrome (run 157 green, 11 PDFs), freenet stays manual; R4.1
> close-out done 2026-11-29, archived to `completed/`.

**Strategy (user, 2026-11-22):** two-fold. Track 1 keeps following the
automatic challenge-passing plan
(`roadmap/1795365759338-freenet-turnstile-gate.md`) — untouched by this plan.
Track 2 (this plan): services that automation cannot pass (freenet
today) are defined as **manual** tasks. Running one opens a
user-driven browser session *inside the daemon* — a plain desktop
browser on the display stack, driven via the existing noVNC session
page — where the user navigates to the document and the download lands
in the normal Downloads pipeline. Two optional automatisms assist on
the way: (a) vault → clipboard credential transfer (username,
password, TOTP), and (b) training-data retrieval that produces a valid
recipe for future automation.

**Convergence with Track 1:** for a challenge-gated service the
trainer's output is exactly the semi-automatic intervention recipe
Track 1's Phase 2.2 describes (human passes the challenge once per
session; everything after is automatic). If Track 1 later finds a
zero-human path, the `wait_user` step is dropped from the generated
recipe and the task switches to auto. The two tracks are independent;
this plan does not block on, or modify, the Turnstile plan.

## Locked decisions (with user, 2026-11-22)

1. The session runs on the daemon display stack (Xvfb on the NAS) and
   is driven through the existing noVNC session page
   (`/runs/<run_id>`); the ntfy deep link opens it. No desktop sidecar.
2. The session browser is **plain Chrome, no Playwright, no CDP
   session** — it must behave exactly like a desktop browser to pass
   typical Cloudflare challenges (user requirement). All documented
   CDP checks target active sessions / CDP-dispatched clicks; neither
   exists before the user opts in. Whether this egress passes the
   challenge for a real human is settled by the Turnstile plan's
   Phase 1 (no-CDP manual Chrome, 2026-11-24); the manual session
   inherits that outcome (if 1b, no session design fixes an
   environment-level challenge loop — that is the Turnstile plan's
   Phase 3).
3. Two-phase capture (user-approved): phase A = no CDP at all (user
   passes the challenge and logs in). Phase B = a **"Start capture"**
   button on the session page attaches to the already-running Chrome
   (debug port enabled at launch, never connected during phase A —
   attaching after a passed challenge cannot re-trigger it) and records
   the rest of the session.
4. Generated recipes are never auto-applied: deterministic trainer
   output → `validate_recipe` → human review in the recipe editor →
   existing `save_recipe` gate.
5. Clipboard assist uses the **preflight cache** (user decision,
   2026-11-22; a live per-click vault re-fetch was considered and
   rejected): credentials are fetched once at session start; when the
   vault was unavailable then, the buttons stay disabled for the whole
   session (restart the session after unlocking the vault). The
   **operator's browser clipboard is intentionally not used** (no JS
   clipboard write, no noVNC clipboard sync): the daemon writes the
   X11 CLIPBOARD directly via xclip on its own display, so the entire
   transfer is button click + Ctrl+V in the noVNC view — no dependency
   on noVNC toolbar behavior or browser clipboard permissions (the
   noVNC viewer is an iframe; on a phone it has no usable local
   clipboard at all).

## Design

### Data model

- `Task.mode`: `TEXT NOT NULL DEFAULT 'auto'`, values `auto`/`manual`;
  `Task.start_url`: `TEXT NULL` (optional session start URL). Additive
  `ALTER TABLE` guarded by `PRAGMA table_info`, the existing migration
  pattern (db.py:127-187). `db.create_task`/`db.update_task` accept
  both. No Run schema change: a manual session is a Run row with
  `pause_reason='manual'` while open.

### Runner: manual session branch

- `_run_task` (runner.py:1139+): when `task['mode'] == 'manual'`,
  dispatch to a new `_run_manual_session` — **skips recipe resolution
  entirely** (no recipe required; the runner.py:1190-1207 gate applies
  only to auto mode).
- **Vault preflight is optional** in manual mode: if the vault is
  reachable, unlocked, and has the exact `<service> <user>` item,
  credentials are cached for the clipboard buttons; otherwise the
  session proceeds with the assist panel showing "credentials
  unavailable" (a manual user may know the password).
- **Browser launch**: plain Chrome subprocess (the same binary the
  `chrome` channel resolves in `_launch_browser`, runner.py:402-437;
  for a non-chrome channel, the Playwright chromium executable path,
  launched without Playwright). Flags: `--user-data-dir=<task
  profile>` (shares the profile with auto runs — a manual login
persists for later auto runs), `--download-path=<per-run staging
   dir>` (under the run's data dir; verified 2026-11-27: ignored on
   container Chrome 158 — the fallback, `download.default_directory`
   written into the profile's Preferences before launch by
   `_set_download_preference`, is the effective mechanism; the profile
   is daemon-managed),
  `--remote-debugging-port=<loopback port in the allocated display
  range>`, `--no-first-run --no-default-browser-check`, de-DE /
  Europe/Berlin as in auto mode, initial URL = start URL. **Start URL
  resolution: vault item `url` (fetch_credentials returns it) →
  `task.start_url` → blank tab** (with a session-page hint). Chrome is
  a child of the runner process group (no `setsid`) so the existing
  killpg paths (stop, SIGTERM, daemon shutdown) terminate it. If the
  user closes the browser window, the child exit ends the run
  (success if downloads landed, else `needs_attention`).
- **Session hold**: Run row created (pid/display/novnc_port as today),
  display stack started, then the existing pause machinery —
  `pause.py:make_action_handlers` + `pause.py:252 pause_loop` with
  `reason='manual'` and a prompt like "manual session for
  <service> <user> is live — work in noVNC, then Finish". Deadline from
  a new setting `manual_session_deadline_seconds` (default **3600**,
  added to `DEFAULT_SETTINGS` config.py:68-83 + settings page). ntfy on
  ready via a new `notify_manual_ready` (notify.py) — same deep link as
  pauses. The existing Resume path (control-socket `resume`,
  task_detail.py:230) is the Finish path; the session page adds a
  labeled "Finish session" button.
- **Download watcher** (thread in the runner): watches the
  `--download-path` dir; on completion (`.crdownload` rename-away, or
  size-stable for ~3 s) calls the existing `downloads.track_download`
  (downloads.py:219) through a small adapter object exposing
  `suggested_filename`, `url` (best effort: the CDP download event's
  URL when capture is active, else the last known page URL, else
  empty — verify `sanitize_url` tolerates empty), `save_as`. Dedup,
  consumers, the `/downloads` page, and run-result accounting work
  unchanged.
- **Clipboard (control action `clipboard {field}`)**: the runner sets
  the X11 CLIPBOARD on its own `DISPLAY` via `xclip` (new Dockerfile
  dependency, see below). `username`/`password` come from the preflight
  cache; `otp` triggers a **fresh** `vault.get_totp` (vault.py:86-93)
  at click time (30 s validity). The password is never logged, never in
  control responses, never in the trace (input   events record field
  identity, never values). The clipboard is cleared (set to a space)
  when the session ends. The transfer path is button → control socket
  → xclip; the operator's browser clipboard is never involved (locked
  decision 5).
- **Capture (control action `capture_start`)**: `playwright
  connect_over_cdp` to the launch flag's debug port → default context →
  `context.add_init_script` with a capture-phase listener in every
  frame recording `click` and `change` events as element metadata only
  (tag, role, accessible name, label/placeholder, text excerpt, frame
  URL, bounding rect — never field values). Runner-side: on every
  navigation of any page, append to the in-memory trace a record
  {url, title, ts} plus an element snapshot from the existing
  `pause.py:75 scan_elements`; `page.on("download")` records the
  download URL (feeds the watcher's adapter). Trace persisted to the
  run's data dir as JSON (runfile).
- **Finish / finalize**: on `resume` (or child exit / timeout): close
  the CDP connection, kill Chrome, write the trace, and — **if the
  trace contains a download event** — run the trainer (below) and store
  the proposal in the run data dir. Run result: ≥1 new tracked
  download → `success` + `collection_outcome='new_documents'`; zero
  downloads → `success` + `proved_empty` (the user confirmed the
  portal). Cancel/Stop keep the existing `cancelled`/`interrupted`
  semantics; deadline timeout → `needs_attention` (the trace and any
  proposal are still written).

### Trainer (new module `apps/billcollector/trainer.py`)

Deterministic trace → recipe YAML (no LLM; the doctor remains the
fallback for portal drift, not for generation):

- Output skeleton for a challenge-gated flow: step 1 `goto <start
  url>`; step 2 `wait_user` with prompt
  "<service>: log in manually (pass any challenge), then resume" —
  this single step covers everything before capture (the challenge,
  the login); captured events become subsequent steps; the final
  download-triggering click is wrapped in `expect_download`.
- Event mapping: `click` → `get_by_role`/`get_by_label`/`get_by_text`
  from the recorded role/name (the same candidate logic `scan_elements`
  already produces); `fill` → `{{USERNAME}}`/`{{PASSWORD}}`/`{{OTP}}`
  via the label keyword map (reuse the codegen helper's
  `VARIABLE_LABELS`, apps/helpers/BillCollectorHelpers.py:107-111) or a
  review placeholder; intermediate navigation to a URL with no dynamic
  tokens → prefer a `goto` step over re-playing the click (stable
  while the session cookie is valid); clicks inside challenge frames
  (frame URL containing `challenges.cloudflare.com`) → skipped (they
  belong to the pre-capture phase).
- Output is validated with `validate_recipe`; an invalid result is
  reported with the raw trace kept in the runfiles. The trainer never
  writes the recipe file — applying is the recipe editor's existing
  save path (see UI).
- Relationship to the codegen helper: `BillCollectorCreateRecipe_pw.py`
  stays for offline/dev use; for in-service re-authoring (e.g.
  kabeldeutschland's vodafone flow) the manual session supersedes the
  codegen-browser workflow — same production profile, real downloads,
  no separate login.

### UI

- **Task dialog** (ui/tasks.py): a **Mode** select (Auto/Manual,
  default Auto, editable on add and edit). Manual: the
  missing-recipe warning (ui/tasks.py:138-140) is suppressed; an
  optional **Start URL** input is shown. Persists via the extended
  `db.create_task`/`db.update_task`.
- **Dashboard / task detail**: manual tasks show a "Manual" badge;
  Run now (existing, already works for disabled tasks,
  ui/dashboard.py:605) starts a session; a waiting manual run's row
  reads "Session" instead of "Paused".
- **Session page** (ui/session.py): for `pause_reason='manual'` the
  waiting view shows an **assist panel** beside the noVNC tab:
  credential buttons (Copy username / Copy password / Copy TOTP →
  `clipboard` action; disabled with a hint when the preflight had no
  vault item), **Start capture** (→ `capture_start`; disabled after
  use, shows "Capturing"), a live status line (download count, capture
  state — new control action `status`), and **Finish session** (→
  `resume`). The Copilot tab is disabled before capture with the hint
  "Start capture to enable". The ended view links a generated proposal
  to the recipe editor (below).
- **Recipe editor** (ui/recipes.py): supports `?proposal=<run_id>` —
  loads the trainer output from the runfiles, read-only, with a banner
  "Generated from run <id> — review, then save to activate"; saving
  goes through the existing `save_recipe` validation gate. The task
  switch to auto mode is the user's explicit action in the task dialog.
- **Settings** (ui/settings.py): `manual_session_deadline_seconds`.

### Control protocol (v1 → v2)

New actions: `clipboard {field}`, `capture_start`,
`status` → `{downloads, capture}`. Bump `PROTOCOL_VERSION` to 2 and
update the protocol docstring (control.py:1-29). `resume`/`cancel`
semantics unchanged.

### Image / dependencies

- Dockerfile apt list (Dockerfile:36-46): add **`xclip`**. No new
  Python dependencies (Playwright is already present and is used only
  for the post-capture CDP attach and `scan_elements`).
- Dev WSL2 machine: `xclip` verified present for local manual runs
  (2026-11-27, the display shim's X server).

### Security notes

- Clipboard: X11 CLIPBOARD on a loopback-only display, protected by the
  existing `vnc_password` gate; cleared at session end.
- Debug port: loopback-only (Chrome default); only the daemon on the
  same host can connect; never connected during phase A.
- Trace: element metadata + URLs (sanitized) only; no field values, no
  screenshots of the login page; stored in the run data dir like other
  runfiles.

## Working-tree state (2026-11-23, after the two context-limit runs)

The working tree (uncommitted) already contains:

- Task 1 (DB) and task 2 (control protocol v2) in full, with tests:
  db.py + tests/test_bc_db.py (`mode`/`start_url`, migration,
  create/update), control.py (`PROTOCOL_VERSION = 2`, v2 docstring with
  the three manual actions) + tests/test_bc_control.py (new: version
  handshake, reserved actions, dispatch of clipboard/capture_start/
  status).
- Task 3's plumbing: `manual_session_deadline_seconds` in
  DEFAULT_SETTINGS (config.py), `CDP_BASE_PORT`/`cdp_port_for`
  (display.py), `notify_manual_ready` (notify.py), `pause_loop` kwargs
  `deadline_setting`/`deadline_default`/`notify_fn`/`handlers`/`tick`
  (pause.py).

`runner.py` is unchanged — `_run_manual_session` was never started;
that is where the previous implementation run died (output context
limit). A new implementation session must NOT reset the tree; it
picks up at 3a. This planning session was read-only and could not run
the suite, so the first implementation action is a baseline:
`ruff check apps tests` + full pytest.

## Working-tree state (2026-11-26, after task 4)

Tasks 3a–3d and 4 are in the working tree (uncommitted): `runner.py`
(`_run_manual_session`, `_ManualDownloadWatcher`, `_ManualCapture` +
installer JS, clipboard handlers), `tests/test_bc_runner_manual.py`
(incl. the 3b watcher-test race fix: rows are waited on until
published, not read while `staged`), `trainer.py` +
`tests/test_bc_trainer.py` (13 tests), and the residual-logs
task-mock update (new `mode`/`start_url` columns). Baseline re-run
2026-11-26: `ruff check apps tests` clean, full pytest green
(969 passed, 10 skipped, incl. the previously failing watcher test).
Remaining: 3e (after task 4, per the protocol), 5, 6, 7.

## Working-tree state (2026-11-26, after 3e)

3a–3d and 4 are committed (f74dd95 db, 1313738 control, 24c464a
runner manual branch, 5cf0e21 trainer, plus d3657b7/ccdc400 docs).
3e is in the working tree (uncommitted): `runner.py`
(`_manual_train_proposal` hook — never raises; no-op for missing/
unparsable trace or a trace without a download event; on an invalid
training result the raw trace is kept and the failure reported — plus
the `capture_trace.json` / `recipe_proposal.yaml` naming constants,
wired after the hold loop so every normal outcome trains the
proposal) and `tests/test_bc_runner_manual.py` (9
`TrainerHookTests` + `_DyingChromeProc` / `_FakeDownload` fakes,
`_FakeCdpPlaywright.stop_error`). The proposal-step assertions are
order-robust: the start-navigation record races the injected click +
download across threads, so that goto may land before or after the
wrapped trigger — the test asserts the invariants (skeleton, exactly
one `expect_download` step wrapping the trigger click, closing
`close`), not exact step indices. ruff clean; substep tests green
(65 passed); full suite green (978 passed, 10 skipped, 142
subtests). Remaining: 5, 6, 7.

## Working-tree state (2026-11-27, after the interrupted task-5 sessions)

The task-5 implementation code is fully written in the working tree
(uncommitted), but it was never verified — the repeated context-overflow
interruptions killed every session before the first ruff/pytest run — and
there are no UI tests for it. Files and their in-tree content:

- `ui/tasks.py`: task dialog **Mode** select (auto/manual, default auto)
  + **Start URL** input (manual mode only, shown/hidden on mode change),
  recipe label "(not required for manual mode)", the missing-recipe
  creation warning suppressed for manual, create/edit persistence via the
  extended `db.create_task`/`db.update_task`.
- `ui/dashboard.py`: **Manual** badge on the task cell; a waiting manual
  run's row reads "Session" (new `status_label` row field rendered by
  ROW_BODY's status badge) instead of "waiting".
- `ui/task_detail.py`: Manual badge beside the status badge; the pause
  card reads "Session" for a manual hold, "Paused" otherwise.
- `ui/session.py`: `render_waiting_dispatch` (a `manual` pause renders
  the new noVNC-first session view, every other reason the existing
  Copilot-first pause view); `render_manual_waiting` = session banner +
  noVNC-first tabs (Copilot tab disabled with the "Start capture to
  enable" hint until capture starts) + the assist card (the `status`
  payload line, clipboard Username/Password/TOTP buttons enabled/disabled
  per the `credentials` flag with an unavailable hint, **Start capture**,
  **Finish session** = protocol `resume`, **Cancel**); the ~2 s
  `refresh_manual_status` poll; capture-on enables the Copilot tab and
  renders `render_copilot_view` into the tab panel (first fetch
  immediate); the ended view's **Review generated recipe** link
  (`proposal_url`, only for a manual run whose run dir holds the
  proposal file); the cancel confirmation dialog is now shared (created
  on first use) between the pause view and the manual session view.
- `ui/recipes.py`: the editor's `?proposal=<run_id>` preload (the run
  dir's `recipe_proposal.yaml`) with the "Generated from run <id> —
  review, then save to activate" banner; unknown run id / missing file →
  a hint + the current recipe; the editor stays fully editable either
  way.
- `ui/settings.py`: `manual_session_deadline_seconds` field in the Runs
  section.
- `runner.py`: `_ManualCapture.primary_page` (newest not-closed attached
  page, the manual Copilot's target); `MANUAL_PROPOSAL_FILENAME` made
  public (the UI contract); the `status` payload gained `credentials`
  (the session-start preflight, fixed for the whole session — locked
  decision 5); `capture_start` adds the manual Copilot actions to the
  handler map (the `ControlServer` keeps the dict by reference, so the
  update is live).
- `pause.py`: `make_capture_action_handlers(capture)` — the coordinate
  Copilot actions (screenshot/elements/click/fill/press/drag) resolved
  per request from `capture.primary_page()`; no open page → a clean
  `ok: false` error.
- `control.py`: the v2 docstring updated (the `credentials` status key;
  the Copilot actions joining the map after `capture_start`).

The `notify_manual_ready` wiring (the last item of task 5's one-line
spec) already landed committed in 3a.

**Known baseline breakage (inspection, not yet executed):**
`tests/test_bc_runner_manual.py:1156/1202/1236` assert the exact `status`
payload and predate the in-tree `credentials` key → the full suite is
red until 5a fixes them.

## Working-tree state (2026-11-27, after 5b)

5a and 5b are committed: 448cb05 (ui manual task mode, 5a-verified),
f0646e3 (runner-manual tests for the `credentials` status key + public
proposal filename), 76f96c3 (task-dialog mode + start URL tests, 5b).
The in-tree UI code is verified for the task dialog: ruff clean,
`tests/test_bc_ui_dashboard.py` green (29 passed, incl. the 4 new
tests — create-dialog mode default/toggle, manual create persistence
without the recipe warning, edit prefill + both persist directions).
Remaining: 5c (dashboard/task-detail badges/labels), 5d (session page
manual waiting view), 5e (proposal review path), 5f (after-capture
Copilot + settings), 6 (image), 7 (docs).

## Working-tree state (2026-11-27, after 5c)

5c landed as a tests-only commit — the in-tree UI code verified as-is,
no UI-side defect found. tests/test_bc_ui_dashboard.py: a manual
task's row carries the ``manual`` flag (the body slot's teal Manual
badge), a waiting manual run's ``status_label`` reads "Session" while
an auto waiting row stays "waiting" and an idle manual row keeps the
bare label, and the rows keep their service/user position (the
standing constraint). tests/test_bc_ui_task_detail.py: the header's
Manual badge renders only for ``mode='manual'``; the pause card reads
"Session" for a manual hold (``pause_reason='manual'``) and "Paused"
for every other pause. ruff clean; both files green (52 passed).
Remaining: 5d (session page manual waiting view), 5e (proposal review
path), 5f (after-capture Copilot + settings), 6 (image), 7 (docs).

## Working-tree state (2026-11-27, after 5e)

5d and 5e landed as tests-only commits — the in-tree UI code verified
as-is, no UI-side defect found. 5d (15ee86d, tests/test_bc_ui_session.py):
the manual waiting view (the `status` payload, the `capture_start`
dispatch, the `resume`/`cancel` dispatch, the `ControlError` status
degrade) plus the `proposal_url` unit cases. 5e (922a704,
tests/test_bc_ui_session.py + tests/test_bc_ui_recipes.py): the
proposal review path — the ended view offers the **Review generated
recipe** link (`/recipes/<service>?proposal=<run_id>`) only for an
ended `manual` run whose run dir holds `recipe_proposal.yaml` (never a
non-manual run, never a missing file); the editor opened with
`?proposal=<run_id>` preloads the trainer's proposal into codemirror +
the review banner, an unknown run / a run without the file shows the
hint + the current recipe, and saving a preloaded proposal runs the
existing Validate -> Save gate unchanged. Each UI test isolates
`config.RUN_DIR` to a per-test dir (run ids restart at 1 per fresh DB,
so the session-shared `RUN_DIR` would leak a sibling test's
`recipe_proposal.yaml`). ruff clean; the two files green (59 passed).
Remaining: 5f (after-capture Copilot + settings), 6 (image), 7 (docs).

## Working-tree state (2026-11-27, after 5f)

5f landed as a tests-only commit — the in-tree code verified as-is, no
defect found. tests/test_bc_pause.py: `make_capture_action_handlers`
against a `FakeCapture` (a `primary_page` lookup counter) — the six
Copilot actions dispatch on the page resolved per request (a call made
after the capture's front page changed lands on the new page), a
no-open-page session fails every action with the clean "no browser page
is open in the session" error, and the map is exactly the six
coordinate actions (no `context` action).
tests/test_bc_runner_manual.py: `_ManualCapture.primary_page` — None
without an attached page, the newest attached open page wins, closed
pages are skipped (including a page whose `is_closed()` raises), None
when every attached page is closed. tests/test_bc_ui_settings.py:
`manual_session_deadline_seconds` joins the single-Save round-trip
parameterization, the seeded value pre-fills the Runs card, and a fresh
install shows the DEFAULT_SETTINGS default (3600). ruff clean; the
three files green (106 passed). Remaining: 6 (image), 7 (docs).

## Working-tree state (2026-11-27, after 6)

Task 6 (image) landed in the working tree (uncommitted): the Dockerfile
apt list gained `xclip` (the manual session's clipboard credential
assist; the display-stack comment updated), and the `--download-path`
verification (plan risk: Chrome flag drift) ran against the dev WSL2
Chrome 158.0.8127.36 — the same build the container's stable .deb
installs (Docker is unavailable on the dev machine, so the local binary
stands in; the dev machine's manual session uses it anyway). Findings:
(1) `--download-path` is **ignored** by Chrome 158 (a throttled
attachment download landed in the OS default `~/Downloads`, not the
flag's dir), (2) `--remote-debugging-port` still works (CDP answers on
loopback), (3) the profile's `download.default_directory` preference
redirects the download to the staging dir and wins over the last-used
directory on a used profile — it is the effective mechanism, (4) xclip
is present on the dev WSL2 machine and round-trips on the display
shim's X server (`:0`). runner.py: new `_set_download_preference`
(merges the key into the persistent profile's `Default/Preferences`,
rewritten per run — the staging dir is per-run; an unreadable
Preferences file is replaced; the `--download-path` flag stays in the
launch args, documented as ignored by 158 so a future Chrome that
honors it targets the same dir) called before launch after
`_ensure_pdf_preference`; the docstring references to the
`--download-path` staging dir now read "download staging dir". Tests
(tests/test_bc_runner_manual.py): `test_launch_flags` asserts the
profile's Preferences carry the per-run staging dir; new
`DownloadPreferenceTests` (creates the file when missing, merges the
existing JSON, rewrites the key per run, replaces an unreadable file).
ruff clean; full suite green (1026 passed, 10 skipped, 142 subtests).
Remaining: 7 (docs).

## Working-tree state (2026-11-27, after 7)

Task 7 (docs) landed as commit 82e70d2, README.md only — no code
touched. A new `## Manual Tasks` section (between "Using the Web UI"
and "Configure BillCollector", with the TOC entry) documents: defining a
manual task (the task dialog's Mode select, the optional Start URL, the
start-page resolution vault item `URI` -> task Start URL -> blank tab);
the two-phase session flow (phase A = plain Chrome, no Playwright/CDP,
the clipboard assist from the session-start preflight — the buttons stay
disabled for the whole session when the vault was unavailable then, TOTP
fresh per click, the X11 clipboard wiped at session end; phase B = the
one-shot Start capture CDP attach to the loopback debug port, the
element-metadata-only trace); session end (Finish session = the resume
path, Cancel, the browser close; the run-result mapping incl. the
`manual_session_deadline_seconds` setting, default 3600, Settings -> Runs);
and the trainer's proposal (deterministic, never auto-applied, the Review
generated recipe link, the editor preload banner, the explicit auto
switch). The Contributing codegen tip gains the in-service supersession
note (the manual session: same production profile, real downloads, no
separate codegen login; the helper stays for offline/dev use), and the
Settings page line lists the manual session deadline field. Every claim
verified against the in-tree code (runner.py `_run_manual_session` /
`run_result` / `_manual_browser_binary`, ui/session.py, ui/tasks.py,
ui/settings.py, notify.py `notify_manual_ready`, config.py). ruff clean
(docs-only change, no test impact). Remaining: the Validation steps 2
(local integration) and 3 (freenet pilot) and the Rollout steps 2–4
(NAS deploy, pilot, plan to completed/) — per their sections.

## Working-tree state (2026-11-27, after the task-7 commit)

All seven implementation tasks (1–7) are committed and pushed to Gitea
origin/dev; the working tree is clean (verified 2026-11-27: `git status`
clean, dev in sync with origin/dev). The docs commit 82e70d2 (plus the
plan-doc commit 6391582) closed Rollout step 1 entirely. No code or
test work remains in this plan — the open steps are Validation 2 (local
integration), Validation 3 (freenet pilot), and Rollout 2–4 (NAS deploy
with the xclip image rebuild, pilot, delivery close-out), per the
"Open steps" section below.

## Open steps (2026-11-28 — chunked; implementation complete)

**User decisions (2026-11-28):** Rollout 2 is a **plain promotion**
(no tag, no CHANGELOG section — the user wants to use the promoted
state for a while before cutting a release; deploy-skill Stage 4
release notes is deferred to that future release). After a green
pilot, **freenet stays manual** (an auto switch of the generated
`wait_user` recipe is deferred to the Turnstile plan's CDP finding).

**Chunk protocol (2026-11-28 — one unit per session, the same rule as
3a–3e / 5a–5f, to avoid the context overflows that killed the previous
sessions):** one chunk per implementation session. A session reads only
its own chunk plus the plan section it references (R2 chunks: the
deploy skill's stage section), executes exactly that, and stops. Never
start chunk N+1 in the same session as N. Context discipline
(operational chunks): targeted state queries only (a sqlite3 one-liner,
`ls`, `xclip -o`, `git log -1`); never dump the daemon log or a runfile
in full. On completion: mark the chunk DONE below with a one-line
outcome (evidence: run id / commit / verification result); the plan-doc
update commits per the dev-commits skill (doc-only). Guardrail: if a
chunk reveals a defect that needs a code change, STOP and report — a
code fix is a separate dev-commits cycle, not part of an operational
chunk. Order: V2.1 → V2.2 → V2.3 → R2.1–R2.4 → P.1–P.3 → R4.1 (R2
stages follow the deploy-skill gates; P depends on R2.4; R4.1 depends
on P.3).

### V2 — local integration (dev machine, display shim)

Common setup per chunk: daemon from the dev tree (venv, display shim);
the mock portal on its default port 8787 (`python -m tests.mock_portal`
— full local site: landing → login → OTP → dashboard → invoices →
download); the mock's test credentials + the fake TOTP secrets are in
`tests/scenarios.py`.

- **V2.1 No-vault manual run** (Validation 2, scenario 1). First
  action: commit + push this plan-doc chunking (doc-only). Create a
  manual task `testmanual` / `user1` with start_url
  `http://127.0.0.1:8787/testhappy/`; ensure no vault item
  `testmanual user1` exists (the preflight must be empty → clipboard
  buttons disabled; the start URL comes from `task.start_url`). Run now
  → session page; user in noVNC: accept the consent banner (fresh
  profile), log in (the OTP code: the agent computes it from the fake
  secret, stdlib, and hands it over), open invoices, download one
  document, Finish session. Agent verifies (targeted): run row
  `success` + `new_documents`; the Download row + the file; the
  `/downloads` page; no `capture_trace.json` in the run dir (capture
  never started). Exit: run green.
  **V2.1 DONE** (2026-11-28): run 36 green — `success` +
  `new_documents`; Download row 6 `invoice_happy_user1_1.pdf` (595 B,
  consumed, saved in `apps/Downloads/`); the `/downloads` data source
  lists it; capture never started — the run dir's `capture_trace.json`
  stub is `captured: false`, `events: []` (by design the empty trace
  records phase B unused, so the stub's presence is expected; the
  acceptance line's file absence was imprecise). Notes: start URL was
  `http://127.0.0.1:8787/happy/` (the mock serves the site under
  `/happy/`; the plan's `/testhappy/` is the service name, not the
  site path); the mock login requires every field (user id, e-mail,
  alias, and both password boxes all filled); run 35 (first attempt)
  ended `browser_closed` → `needs_attention` (the browser closed
  mid-session; expected path, the operator restarted as run 36).
   DEFECT found (blocks V2.2; separate dev-commits cycle):
   `_x11_clipboard` (runner.py) uses `subprocess.run(timeout=10)`, but
   xclip stays alive as the X11 selection owner and never exits on this
   host — every manual session end therefore stalls 10 s and warns
   (runs 35/36 logs; the clear never takes effect) and the V2.2
   clipboard-assist actions would fail the same way (10 s block, error
   reply, xclip killed, value lost).
   **FIXED** (2026-11-28, dev-commits cycle): `_x11_clipboard` now
   starts xclip non-waiting (Popen, value over stdin, a short early-exit
   poll keeps the dead-display error path) and leaves the owner running
   until the run teardown's display-stack reap (or the shutdown killpg)
   ends its X connection — per the docstring's stated intent. V2.2
   unblocked.
- **V2.2 Vault clipboard assist** (scenario 2). Precise step-by-step
  (2026-11-28, planning session; every value verified against the tree):

  **Verified state:** dev tree clean, HEAD = origin/dev = 521909c
  (the xclip fix acfc8fd + its test 8463b16 are in); the
  `testmanual`/`user1` manual task exists from V2.1; the dev vault is
  the NAS Vaultwarden (`BW_API_URL=http://solg.fritz.box:8087`,
  apps/.env); the mock serves the site under `/happy/` — **the vault
  item's URI must be `http://127.0.0.1:8787/happy/`** (this chunk's
  earlier `/testhappy/` is the service name, not the site path — the
  V2.1 finding; the vault URI wins over `task.start_url`,
  runner.py:1183-1187). Mock user1 values (tests/scenarios.py):
  username `user1`, password `user1-pass`, TOTP secret
  `ITMSBTU3L2H7CAOQWNRNCZIFDY` (the mock also accepts the static OTP
  `123456`).

  **Phase 0 — setup (agent):**
  1. `git status --short` (empty) + `git rev-parse HEAD origin/dev`
     (equal).
  2. Mock portal (background, repo root): `apps/.venv/bin/python -m
     tests.mock_portal` (default 127.0.0.1:8787); `curl -s
     http://127.0.0.1:8787/health` → `{"ok": true}`.
  3. Daemon (background, repo root): `PYTHONPATH=apps
     apps/.venv/bin/python -m billcollector serve --port 18766`.
  4. Task row: `sqlite3 apps/db/bc.db "SELECT id, service, user, mode,
     start_url, enabled FROM Task WHERE service='testmanual';"` → mode
     `manual`; if `start_url` ≠ `http://127.0.0.1:8787/happy/`, fix it
     in the task dialog (fallback only — the vault URI wins).

  **Phase 1 — one-time vault setup (user, dev Vaultwarden):**
  5. New login item — the preflight requires **exactly one** item with
     the exact name (case-sensitive, one space,
     vault.py:168-178): Name `testmanual user1` · Username `user1` ·
     Password `user1-pass` · TOTP `ITMSBTU3L2H7CAOQWNRNCZIFDY` · URI
     `http://127.0.0.1:8787/happy/`. The vault must be **unlocked**
     (the preflight needs the unlocked template). No other item may
     carry the name `testmanual user1`.

  **Phase 2 — session start:**
  6. Web UI (127.0.0.1:18766) → `testmanual`/`user1` → **Run now**.
  7. When the row shows "Session" (waiting): `sqlite3 apps/db/bc.db
     "SELECT id, display, novnc_port FROM Run WHERE task_id=(SELECT id
     FROM Task WHERE service='testmanual') ORDER BY id DESC LIMIT 1;"`
     → remember `<run_id>` and `<display>`.
  8. Open the session page — the "Open session" link on
     `/tasks/<task_id>`, or directly `/runs/<run_id>`. The assist card
     must read `Downloads: 0 · Capture: off · Credentials: available`
     with all three buttons (Username / Password / TOTP) enabled. If
     `Credentials: unavailable`: read the daemon log for the preflight
     reason (unreachable / locked / no exact match), fix the vault
     item, Cancel → Run now (a fresh session re-runs the preflight —
     locked decision 5).

  **Phase 3 — clipboard checks.** The user clicks a button on the
  assist card; the agent verifies the X11 CLIPBOARD on the session's
  display — `:display` works from the dev shell (the Xvfb loopback
  TCP transport, display.py): `DISPLAY=:<display> xclip -o
  -selection clipboard`. Paste = click the target input in noVNC, then
  Ctrl+V (the keystroke is relayed into the X session; Chrome reads
  the X CLIPBOARD — the operator's browser clipboard is never
  involved, locked decision 5).
  9. **Username:** user clicks **Username** → agent: the clipboard is
     exactly `user1`. Then the user pastes it into the login form's
     "User ID", "E-mail address", and the alias field (placeholder
     "e.g. myusername").
  10. **Password:** user clicks **Password** → agent verifies without
      printing: `DISPLAY=:<display> xclip -o -selection clipboard |
      sha256sum` equals `printf 'user1-pass' | sha256sum` (10 chars,
      no trailing newline). The user pastes into both password inputs.
  11. The user submits the login → the OTP page.
  12. **TOTP:** user clicks **TOTP** → agent: the clipboard equals the
      TOTP computed from the secret at that moment (single line,
      mirrors tests/mock_portal/app.py:40-56):
      `apps/.venv/bin/python -c "import base64,hmac,hashlib,struct,time; s='ITMSBTU3L2H7CAOQWNRNCZIFDY'; k=base64.b32decode(s+'='*((8-len(s))%8)); t=int(time.time()//30); d=hmac.new(k,struct.pack('>Q',t),hashlib.sha1).digest(); o=d[-1]&15; print('%06d' % ((struct.unpack('>I',d[o:o+4])[0] & 0x7FFFFFFF) % 10**6))"`
      The user pastes it into the OTP field → submit → the dashboard.
  13. **TOTP fresh per click:** wait until the 30 s window rolls over
      (the agent compares `int(time.time()//30)` before/after), the
      user clicks **TOTP** again → agent: the clipboard equals the
      freshly computed TOTP and differs from the first value.

  **Phase 4 — download + finish:**
  14. User (noVNC): dashboard → "Invoices" → the "Invoice" link of the
      first row ("Invoice dated 2026-07-01") → the download completes;
      the assist card flips to `Downloads: 1`.
  15. The user clicks **Finish session**.

  **Phase 5 — agent verification (targeted only):**
  16. `sqlite3 apps/db/bc.db "SELECT id, result, collection_outcome
      FROM Run WHERE id=<run_id>;"` → `success` + `new_documents`.
  17. `sqlite3 apps/db/bc.db "SELECT filename, duplicate_of_id FROM
      Download WHERE run_id=<run_id>;"` → `invoice_happy_user1_1.pdf`,
      non-duplicate; the file exists in
      `apps/data/runs/<run_id>/downloads/` and is consumed into
      `apps/Downloads/`.
  18. Capture was never started in this chunk:
      `apps/data/runs/<run_id>/capture_trace.json` is the
      `captured: false` stub (by design; the V2.1 note).

  **Exit:** all three clipboard checks pass (username exact match,
  password hash match, TOTP match + freshness) and the run is green.
  On completion: mark this chunk DONE with a one-line outcome
  (evidence: run id + the three check results); the plan-doc update
  commits per the dev-commits skill (doc-only). Guardrail: a defect
  needing a code change → STOP and report (a separate dev-commits
  cycle).
   DEFECT found (V2.2 attempt 1, run 40; separate dev-commits cycle):
   `_x11_clipboard` (runner.py) decided success/failure from the owner
   process's liveness (`_x11_proc_gone`: `poll()` + signal-0). On this
   host the forked xclip is reparented away (WSL2): `poll()` reports a
   fake death (waitpid ECHILD) and the recorded pid is unusable
   (signal-0 → ESRCH), so a live owner is judged dead and the error
   path's blocking `stderr.read()` blocks the runner's main thread
   forever (the live owner holds the stderr pipe's write end for its
   whole lifetime). After the single username click the control socket
   stopped answering (the password click never executed; a direct probe
   timed out at 120 s). Secondary: the session-end clipboard clear
   (same function) re-wedged the SIGTERM teardown at the same read.
   **FIXED** (2026-11-28, dev-commits cycle): success is verified by a
   clipboard read-back (`xclip -o` == the value), never the owner
   process's state (fire-and-forget, reaped at teardown as before); the
   error path reads stderr non-blocking with a `select` timeout, so
   neither the failed-set error nor the session-end clear can wedge the
    runner. V2.2 attempt 2 was to resume at the password + TOTP checks.
    DEFECT found (V2.2 attempt 2, run 41; separate dev-commits cycle):
    the manual clipboard `otp` handler (`_manual_clipboard_value`,
    runner.py:681-687) writes the **raw Vaultwarden TOTP API body** to the
    X11 CLIPBOARD — `get_totp(...)` returns `vault_request(...).text`, i.e.
    `{"success":true,"data":{"object":"string","data":"<code>"}}` — instead
    of extracting the 6-digit `data.data` value. The auto path
    (`_fresh_otp`, runner.py:242-252) and `fetch_credentials` (vault.py:194)
    both extract it via `get_json_property_value(totp_item, "data_data")`
    (already imported, runner.py:83). The TOTP clipboard check (Phase 3
    step 12) and the OTP-page login therefore cannot pass. Evidence:
    clipboard on `:100` read back the full JSON blob, not `019853`.
    Username/password are correct by inspection (the preflight cache is
    correctly extracted in `fetch_credentials`) but were not
    clipboard-verified — the X11 CLIPBOARD is single-slot, so clicking all
    three in sequence left only the (corrupt) TOTP. V2.2 attempt 2 **blocked**;
    the fix (extract `data_data` in the manual otp handler, mirroring the
    auto path) is a separate dev-commits cycle.
    **FIXED** (2026-11-28, dev-commits cycle): `_manual_clipboard_value`
    now extracts the 6-digit `data.data` code from the TOTP endpoint's
    response body (the auto path's `get_json_property_value` extraction)
    instead of writing the raw Vaultwarden body to the X11 CLIPBOARD; a
    body without a code raises the same clean "no TOTP entry" error. Tests
    updated to the realistic body shape (plus a code-less-body case); full
    suite green (1032 passed, 10 skipped, 142 subtests). V2.2 attempt 3
    resumes at Phase 3 of a fresh run (steps 9-13).
   **V2.2 DONE** (2026-11-28, attempt 3, run 42): all three clipboard
   checks pass — Username pasted exactly `user1` (the mock's exact-match
   validation of all three login fields), Password exactly `user1-pass`
   (both fields), TOTP read-back `654172` = the 6-digit code computed for
   the click window 23:04:00-23:04:30Z (no JSON body), and the fresh
   second click `307645` = the new window's code, different from the
   first. Run 42 ended `success` + `duplicates_only` (the plan's
   `new_documents` line assumed a first-time download; V2.1 run 36 had
   already ingested the same invoice, so the deduped row 7
   `duplicate_of_id=6` maps to the designed healthy `duplicates_only` ->
   success); the run dir holds the `captured: false` trace stub (capture
   never started); the task is back to `idle`. Next: V2.3.
  - **V2.3 End-to-end training — the acceptance test for feature (b)**
  (scenario 3). Fresh manual session; user in noVNC: log in (the shared
  profile may already be logged in from V2.2 — either way is fine),
  **Start capture** mid-session (after login), open invoices, click a
  download link (the CDP download event records the URL), Finish.
  Agent verifies: run green; the run dir holds `capture_trace.json`
  (navigations + click + download event) and `recipe_proposal.yaml`
  (existence = it passed `validate_recipe`). Review + save: the ended
  view's **Review generated recipe** link → the editor preloads the
  proposal + banner → save through the existing validate→save gate →
  creates `apps/recipes_playwright/recipe-pw__testmanual.yaml` (a
  **new** file — assert nothing existing was overwritten). Switch the
  task to auto (task dialog) → Run now → the auto run pauses at the
  generated recipe's `wait_user` step (by design — the semi-automatic
  mode) → the user resumes (pause UI; ensure the logged-in state in
  noVNC first if the shared profile's mock session expired) → the
  recipe continues → the download lands → run green. Exit: a green auto
  run of the generated recipe. Cleanup (user's call, default): remove
   the `testmanual` recipe file + task (scaffolding); the run's trace /
   proposal stay in the run dir as evidence.
    DEFECT found (V2.3 attempt 1, run 43, task `testmanual`; separate
    dev-commits cycle): the per-run download staging dir stayed empty, so no
    Download row was created, the assist card never flipped to `Downloads: 1`,
    and the run ended `success`/`proved_empty`. Evidence:
    `apps/data/runs/43/capture_trace.json` has 5 download events (url +
    suggested_filename, recorded by `page.on("download")`), but
    `apps/data/runs/43/downloads/` is empty and the `Download` table has no
    rows. Root cause: the session already points Chrome at the staging dir
    three ways (the profile's `download.default_directory` via
    `_set_download_preference`, the `--download-path` launch flag, and now a
    CDP command), but `connect_over_cdp` without `no_defaults` issues its own
    `Browser.setDownloadBehavior(allowAndName -> a Playwright temp dir)` at the
    CDP level, which overrides all of them; Chrome wrote the file into that
    temp dir and `pw.stop()` deleted it before the staging watcher could track
    it.
    **FIXED** (2026-11-29, dev-commits cycle): `_ManualCapture.start()` now
    uses `connect_over_cdp(url, no_defaults=True)` (Playwright skips its own
    `setDownloadBehavior` + its dropped download-event routing) and starts an
    independent raw-WS listener `_CdpDownloadEvents` that sends
    `Browser.setDownloadBehavior(behavior:"allow", downloadPath:<staging>,
    eventsEnabled:True)` on its own root session — guaranteeing the file lands
    in the per-run staging dir (`config.RUN_DIR/<run_id>/downloads`) — and
    forwards each `downloadWillBegin` (url + suggestedFilename) to
    `_record_download` for the trace, since Playwright's own
    `page.on("download")` does not fire in this `no_defaults` attach (its
    download behavior is issued on the attached session, whose events are
    dropped); that dead subscription is removed. `close()` stops the listener
    before `pw.stop()`; a listener failure degrades to a log without breaking
    the attach. `websockets==17.1` (an existing direct dep) supplies the sync
    client. Tests: a fake CDP `connect_over_cdp(no_defaults=...)`, handler-count
    + `no_defaults` assertions, and a new `CdpDownloadEventsTests` (endpoint
    fetch, command send + event forward, degrade-on-failure); manual suite
    70 passed. e2e vs real Chrome 158.0.8127.36: the invoice lands in the
    staging dir and the download event is recorded. V2.3 attempt 2 (a fresh
     operator noVNC run) resumes at the download step.
   **V2.3 DONE** (2026-11-29): run 45 (manual) green — `success` +
   `duplicates_only`; the run dir holds `capture_trace.json` (2
   navigations, 6 clicks, 2 download events with the invoice URLs) and
   `recipe_proposal.yaml` (existence = it passed `validate_recipe`). The
   generated recipe needed one repair before the auto run: the
   `get_by_text("Invoice", exact: true)` steps hit a Playwright strict-mode
   violation (the mock's `invoices.html` has two rows, each with an
   "Invoice" link — 2 matches) and one captured step clicked
   non-interactive table text; `first` was added to both download steps
   and the stray step removed (schema re-validated). Run 46 (old recipe
   still loaded in memory) failed on the same strict-mode download and
   was cancelled; run 47 (auto, repaired recipe) green — `success` +
   `duplicates_only` (12:31–12:33), both downloads recorded (rows 10, 11,
   `duplicate_of_id=6`, consumed — the mock re-serves the same invoice
   sha256 for user1, first ingested in run 36). Exit criterion "a green
   auto run of the generated recipe" is met. Cleanup (2026-11-29,
   default): the `testmanual` recipe file + task row removed (scaffolding);
   the run trace + proposal stay in the run dir as evidence.

### R2 — promotion + NAS deploy (deploy skill, plain promotion)

- **R2.1 Stage 1 — pre-promotion validation** (user runs): dev tree
  clean + in sync with origin/dev (uncommitted work through dev-commits
  first); the user runs the full scope `apps/.venv/bin/python
  tests/run_regression.py --ini tests/bc_regression.ini` → exit 0 is
  the gate. The image was touched (xclip) but Docker is unavailable on
  the dev machine → the image smoke is deferred to R2.4 (the first NAS
  production run). Exit: exit 0 reported by the user.
   **R2.1 DONE** (2026-11-29): full-scope regression on dev `5268315`
   (= origin/dev, clean tree) → exit 0, VERDICT: PASS — all 7 pairs
   matched (testhappy user1-3 + testgraceful success; testbadlogin /
   testempty / testdlfail the expected failures; downloads exactly the 8
   expected files). Preceded by the pending V2.3 cleanup (default): the
   `testmanual` recipe file (untracked) + task row removed; the run 45/47
   trace + proposal stay in the run dir as evidence. Image smoke deferred
   to R2.4 (no Docker on the dev machine).
- **R2.2 Stage 2 — promote dev → Gitea main** (user-confirmed gate):
  the skill's ff-only sequence (checkout main, fetch --prune,
  merge --ff-only origin/main, merge --ff-only dev, push, verify
  `git diff main dev` empty). No release: no CHANGELOG finalization, no
  tag (user decision 2026-11-28). Exit: main = dev tip, pushed.
   **R2.2 DONE** (2026-11-29): user gate confirmed; ff-only promotion
   executed — `main` fast-forwarded `29d05ba..873ff5c` (50 commits, 33
   files) and pushed to `origin/main`. Verified: main = origin/main =
   dev = origin/dev = `873ff5c`, `git diff main dev` empty, tree clean.
   No CHANGELOG section, no tag (plain promotion per the 2026-11-28
   user decision). Next: R2.3.
- **R2.3 Stage 3 — publish the GitHub mirror**: `bash .private/
  sync_github.sh` (no tag) + the public-gate verification (ls-remote
  github main = a new hash differing from Gitea by design; the file
  listing has no private paths). Stage 4 (release notes) stays deferred
  to the future release. Exit: mirror up to date, listing clean.
   **R2.3 DONE** (2026-11-29): `sync_github.sh` (no tag) — GitHub
   `main` force-updated `8cacc59...32a0348` (the sanitized amend of
   Gitea main `873ff5c`; the hash differs by design). Public gate
   verified: the root listing has no private paths (no `.kilo`,
   `.vscode`, `.private`, `openwiki`, `AGENTS.md`, `.openwikiignore`),
   the only workflow is `publish.yml`; tags unchanged (`v0.5` at
   `10a7820` as recorded, `v0.6` at `bc8589434`; no new tag — plain
   promotion). Stage 4 (release notes) stays deferred to the future
   release.
   DEFECT found (2026-11-29, on the requested GH Actions / GHCR check;
   pre-existing from the v0.6 release 2026-11-16; separate dev-commits
   cycle): the GHCR package `s-t-e-f-a-n/billcollector` holds only
   `v0.5` + `latest` (= v0.5) — no `v0.6` image. The v0.6 tag-push run
   `43952013214` failed at "Build and push the image": `invalid
   reference format: repository name (s-t-e-f-a-n/BillCollector/cache)
   must be lowercase`. Introduced by `add04c4` (v0.5→v0.6, the
   latest-alias change), which switched the image + cache refs from the
   hardcoded lowercase `ghcr.io/s-t-e-f-a-n/billcollector` to
   `${{ github.repository }}` (uppercase C); the v0.5 run (older
   workflow) was green. No production impact: the NAS builds the image
   locally from source. The README sample tag is still `v0.5` —
    consistent while v0.6 is unpublished; it bumps after a successful
    publish.
    **FIXED** (2026-11-29, user chose option A — fix + v0.6 republish):
    `96577ba` (fix: publish.yml — lowercase the GHCR image and cache
    refs; the `${{ github.repository }}` uppercase-C refs hardcoded to
    `ghcr.io/s-t-e-f-a-n/billcollector`) promoted to Gitea main +
    mirrored (GitHub main `4cbabc7`). A plain re-run of the failed v0.6
    run was not possible — GitHub runs the workflow file of the commit
    the tag points at, which carries the broken workflow — so the
    GitHub `v0.6` tag was re-pointed to `c0fdfd2` (the v0.6 commit +
    the one-file fix, `tag -f`-style force push; the Gitea and local
    `v0.6` tags stay untouched). The tag push ran the fixed workflow:
    run `46287255632` success; GHCR now holds `v0.5`, `v0.6`, `latest`
    with `latest` aliasing the `v0.6` manifest (same digest). The image
    is built from the true v0.6 code (no unreleased content). README
    sample tag bumped `v0.5` → `v0.6` in the same cycle.
 - **R2.4 Stage 5 — NAS deploy** (user-confirmed gate): root `.env`
   `GIT_BRANCH=main` + the existing CONSUMER_DIR/DB_DIR;
   `./deploy_remote.sh` (NAS fetch + reset + image build — the xclip
   layer lands here; also the image smoke for the xclip change).
   Verify: the remote commit equals the Gitea main tip; the first
   production run after the deploy is green (DB rows / the NAS cron
   log). Exit: remote on the tip + one green run.
    **R2.4 DONE** (2026-11-29): user gate confirmed; `./deploy_remote.sh`
    (`GIT_BRANCH=main`) — NAS checkout reset to `114f8a8` (the Gitea
    main tip); image rebuilt as `billcollector:latest` with the xclip
    layer building cleanly (`Setting up xclip (0.13-3)`) — the xclip
    image smoke passed. Finding: `install_docker-image.sh` only builds
    the image — it does not recreate the running daemon container
    (still on `fb35ca06aff7`, 2026-11-22; no NAS cron — the daemon
    self-schedules). After a second user gate, the container was
    recreated (`docker compose up -d billcollector`) and runs the new
    image `1b387a755be9` (healthy). First post-deploy production run
    (manual trigger, user gate): task 7 (datev) via
    `python3 -m billcollector run 7` — the same spawn path the
    orchestrator uses (direct CLI is supported: per-task flock, the
    Run-row lifecycle is self-contained) — Run 156 `result=success`
    (2026-11-29 18:46–18:47 UTC; `collection_outcome=duplicates_only`
    — the January payroll report was already collected by the 02:00
    run and deduplicated; the task returned to `idle`). Exit
    satisfied: remote on the tip + one green run on the new code.

### P — freenet pilot (NAS; depends on R2.4)

- **P.1 Pilot setup (zero challenge attempts).** The NAS is on the
  R2.4 state. Freenet task → Mode manual (task dialog; the existing
  auto recipe stays in place, untouched). Verify the vault item
  `freenet_mobilfunk <user>` (exact name) in the NAS vault. Profile
  decision: wipe the NAS freenet profile if it may carry
  challenge-platform cookies from the Turnstile forensics era
  (Turnstile Phase 0 step 4) — safe: the auto recipe logs in from
  scratch every run. Dry-run session: Run now → verify the session
  page, the assist panel (credentials enabled), noVNC showing the
  start URL (the vault item's URI — the freenet landing/consent page),
  a clipboard button working (`xclip -o` on the NAS display) — **stop
  at the consent/landing page and never proceed further** (the
  Turnstile widget only appears on the password page → zero challenge
  attempts consumed) → Cancel (cancelled run). Exit: the session
  mechanics verified on the NAS container.
    **P.1 DONE** (2026-11-29, merged into the P.2 run): the separate
    zero-attempt dry run was not performed — the full pilot session
    (run 157) verified the same NAS session mechanics end-to-end: the
    manual task's session page, noVNC on the start URL, the download
    pipeline into the consumer dir, and the Finish path. Exit met by
    the full run. The clipboard assist was not separately verified
    (the task's user field is empty, so the vault item name is
    `freenet mobilfunk`; the assist state is not persisted in the run
    row) — the user entered the credentials in noVNC.
- **P.2 Pilot session (the challenge attempt itself; one dedicated
  session; the user drives noVNC, the agent monitors the run state).**
  Consent → login (clipboard assist available: username/password/TOTP)
  → password page: pass the Turnstile (a real-mouse click if a
  checkbox appears). **This doubles as the Turnstile plan's Phase 1
  environment check on the NAS container** — record the outcome:
  (a) the widget resolves → environment fine, the CDP session model is
  the blocker (Turnstile 1a); (b) the same stuck state / an
  interstitial loop earlier → the environment is challenge-looped even
  for a real human (Turnstile 1b → Phase 3). If (b) or a loop:
  **stop immediately** — no retries (the attempt budget), end the run,
  record the outcome. If (a): after login → **Start capture** → open
  the invoice → download the PDF → **Finish session**. Exit: the run
  ended with a result (expected: success + new_documents); the runfiles
  exist (the trace when capture was active); the outcome (a/b)
  recorded.
    **P.2 DONE** (2026-11-29, run 157, 18:51–18:53 UTC): the user drove
    the full session in noVNC — consent → login → **the Cloudflare
    Turnstile widget resolved for a real human in plain Chrome (no CDP)
    on the NAS container** → invoices → Finish. Run 157
    (`pause_reason='manual'`) ended `success` + `new_documents`;
    Download rows 138–148 = 11 freenet invoice PDFs
    (`rechnung-SP.P26*.pdf`, 102–127 KB each), all consumed into the
    consumer dir, no duplicates. Run dir: `capture_trace.json` is the
    `captured: false` stub (0 events) — **Start capture was never
    clicked**, so there is no `recipe_proposal.yaml` (the training
    feature (b) stays NAS-unexercised; it was exercised locally in
    V2.3). Outcome **(a)** per the plan — this also settles the
    Turnstile plan's Phase 1 environment check directly on the NAS
    container (the production environment, not the WSL2 screening):
    environment + egress IP are fine, the CDP-driven session model is
    the blocker (Turnstile 1a → Phase 2).
- **P.3 Pilot finalize.** If the pilot was green: review the proposal
  (the ended view's **Review generated recipe** link) and save it
  through the editor's gate — **note: this overwrites
  `apps/recipes_playwright/recipe-pw__freenet_mobilfunk.yaml`** (the
  Turnstile-blocked auto recipe; the old content stays in git
  history). The task **stays manual** (user decision 2026-11-28) — the
  saved recipe becomes live only if the user later switches to auto,
  which belongs to the Turnstile plan's CDP finding. Record the pilot
  outcome (date, (a/b), evidence) against the Turnstile plan's phase
  status (plan-file doc edit). If the pilot was (b): no proposal work —
  record the outcome, freenet stays manual, and the Turnstile plan's
  Phase 3 owns the next move. Exit: the proposal saved (or the (b)
  outcome recorded) + the Turnstile plan updated.
    **P.3 DONE** (2026-11-29): no proposal work possible — capture was
    never started in run 157, so no `recipe_proposal.yaml` exists to
    review or save (the (b)-branch rule "no proposal work — record the
    outcome, freenet stays manual" applies by analogy). The (a) outcome
    was recorded against the Turnstile plan's Phase 1 (plan-file doc
    edit, this cycle). Freenet **stays manual** per the user decision
    2026-11-28. Optional deferred follow-up (its own session; consumes
    challenge budget): re-run the manual session with Start capture to
    generate the `wait_user` proposal — value only if the task later
    switches to auto (the Turnstile plan's Phase 2 outcome).
    Remaining: R4.1 (delivery close-out).

### R4 — delivery close-out (depends on P.3)

- **R4.1 Close-out**: a final one-line state note in this plan (pilot
  outcome, all chunks DONE); the plans README: drop this plan's row
  from the Active table (the only cross-reference to this file —
  verified 2026-11-28); move this file to `completed/`. The Turnstile
  plan stays active (Track 1 open). Commit + push per the dev-commits
  skill (doc-only, user-confirmed).
  **R4.1 DONE** (2026-11-29): state note added (header above); README
  row dropped (plus the drive row added and the doctor row's stale
  freenet note refreshed — findings 1–3 of the 2026-11-29 close-out
  report, folded in); the V2.2 chunk file archived in the same
  doc-only commit with its two references prefixed `completed/`; this
  file moved to `completed/`. The Turnstile plan stays active (Track 1
  open — next step Phase 2.1 nodriver probe).

## Implementation tasks (ordered)

**Execution protocol (2026-11-23, after the context-limit failures):**
one sub-step per implementation session. A session reads only its
sub-step plus the design section it references, implements exactly
that, runs `ruff check apps tests` + the sub-step's tests, and stops
(commit per the dev-commits skill, user-confirmed). Never start
sub-step N+1 in the same session as N — doing the whole runner branch
in one pass is what blew the previous two runs.

1. **DB** — DONE (working tree, see state above).
2. **Control protocol v2** — DONE (working tree, see state above).
 3. **Runner manual branch** — 3a–3e DONE (2026-11-26, ruff + full
     pytest green; 3a–3d + trainer committed, 3e in the working tree).
     Broken down:
   - **3a Dispatch + minimal hold** (runner.py only): `_run_task`
     (runner.py:1160) routes `task['mode'] == 'manual'` to a new
     `_run_manual_session` BEFORE the recipe gate (runner.py:1190-1207
     is auto-only; no recipe required). Skeleton: keep the existing
     create-run / display-stack / DISPLAY order (runner.py:1244-1254);
     optional vault preflight (try/except -> None, never fails the
     session); start-URL resolution (vault item `url` >
     `task['start_url']` > blank tab); plain Chrome child (no setsid,
     so the orchestrator's killpg, orchestrator.py:371, and the
     runner's own SIGTERM teardown both reach it) with the design
     section's flags incl. `--remote-debugging-port=
     display.cdp_port_for(display, display_start)`; hold via the
     already-landed `pause.pause_loop` kwargs (`reason='manual'`,
     `deadline_setting='manual_session_deadline_seconds'`,
     `notify_fn=notify.notify_manual_ready`, `handlers={}`, `tick` =
     `proc.poll()` on the Chrome child -> return terminal
     `"browser_closed"`); `_RunContext` with `page=None` is safe —
     `build_pause_context`/`scan_elements` are already best-effort.
     Finalize: kill the Chrome child, then reuse `_run_task`'s existing
     finalization (runner.py:1260-1316): resume -> success path;
     cancel -> `PauseOutcomeAbort('cancelled')`; timeout ->
     `needs_attention`; browser_closed -> success when >=1 tracked
     download row else `needs_attention`. Tests (new
     tests/test_bc_runner_manual.py, mocked display/vault/chrome):
     start-URL precedence; vault down -> session still starts; finish
     N>0 -> success/new_documents; 0 -> proved_empty; timeout ->
     needs_attention; browser exit ends the run.
   - **3b Download watcher** (runner.py + tests only): thread watching
     the `--download-path` staging dir (`.crdownload` rename-away, or
     size-stable ~3 s) -> adapter exposing `suggested_filename`, `url`
     (empty for now; 3d feeds it from the CDP download event),
     `save_as` -> existing `downloads.track_download`
     (downloads.py:219). Verify `sanitize_url` tolerates an empty url
     (guard in the adapter if not). The watcher stops at session end;
     rows flow into the existing result accounting unchanged. Tests:
     rename tracked exactly once; duplicate content -> duplicate row,
     no second publication.
   - **3c Clipboard handler** (runner.py + tests only): the
     `clipboard {field}` entry in the manual handler map (passed via
     the `handlers` kwarg): `username`/`password` from the preflight
     cache; `otp` -> fresh `vault.get_totp` (vault.py:86) at click
     time; write the X11 CLIPBOARD via xclip on the session's DISPLAY;
     clear the clipboard (space) at session end; the value never in
     logs, control responses, or the trace; failures -> `ok:false`
     with a clean error (no preflight credentials, xclip missing).
     Also verify xclip exists on the dev WSL2 X server now (task 6's
     check, pulled forward). Tests with a stubbed xclip: value
     received; otp re-fetched per call; vault-absent -> ok:false;
     password never in the response payload.
   - **3d Capture + trace + status** (runner.py + tests only):
     `capture_start` one-shot -> `playwright connect_over_cdp` to
     `cdp_port_for(display)` -> default context -> `add_init_script`
     phase-B listener (click/change element metadata only: tag, role,
     name, label/placeholder, text excerpt, frame URL, rect — never
     field values); runner-side trace: per navigation append
     {sanitized url, title, ts} + `pause.scan_elements` snapshot;
     `page.on("download")` records the download URL (feeds 3b's
     adapter `url`); trace persisted as JSON to the run's data dir at
     finalize; `status` handler -> `{downloads, capture}`; close the
     CDP connection before killing Chrome. Unit-test the listener
     script, the trace serialization, and the one-shot guard; the
     live CDP attach is covered by Validation step 2.
   - **3e Finalize: trainer hook + edge hardening** (runner.py +
     tests; DO AFTER task 4): if the trace contains a download event
     -> task 4's trainer -> `validate_recipe` -> proposal stored in
     the run data dir (invalid -> reported, raw trace kept); edge
     cases: child death mid-capture (CDP close degrades cleanly),
     deadline timeout with a trace (trace + proposal still written).
     Tests: trace with download -> proposal file written; none -> no
     proposal; timeout path writes the trace.
 4. **Trainer** — DONE (committed 2026-11-26, ruff + full pytest
    green): `trainer.py` (event mapping, wait_user skeleton,
    `expect_download` wrap, variable mapping, challenge-frame skip,
    `validate_recipe` gate) + `tests/test_bc_trainer.py` (13 tests).
    Depends only on 3d's trace format — built after 3d, before 3e.
 5. **UI** — DONE (2026-11-27, ruff + full pytest green; all
    sub-steps committed and pushed: 448cb05/f0646e3 5a, 76f96c3 5b,
    078c2c7 5c, 15ee86d 5d, 922a704 5e, 66a1eb2 5f — see the state
    sections above; `notify_manual_ready` was 3a). The implementation
    code was written by the interrupted sessions (never verified, no
    UI tests at the time); 5a–5f recovered and verified it — every
    sub-step confirmed the in-tree UI code as-is, no UI-side defect
    found — and wrote the UI tests. The recovery + tests breakdown
    (2026-11-27, to avoid the context overflows that killed the
    previous 5 attempts — the same one-sub-step-per-session protocol
    as 3a–3e applied):
    - **5a Baseline recovery** (no new features; fixes only what the
      suite demands): FIRST ACTION `ruff check apps tests` + full
      pytest on the current tree. Known: fix the three exact-`status`
      payload assertions (tests/test_bc_runner_manual.py:1156/1202/1236)
      for the in-tree `credentials` key (False in those tests — the
      vault is stubbed absent; verify against the stub). GUARDRAIL: if
      the baseline reveals breakage beyond small assertion/docstring
      fixes (import errors, missing symbols, view crash), STOP and
      report before continuing — do not silently expand. Exit: ruff
      clean + full suite green on the in-tree UI code.
    - **5b Task dialog tests** (tests/test_bc_ui_dashboard.py only):
      create dialog — the Mode select defaults to auto, switching to
      manual reveals the Start URL input and switches the recipe label
      to "(not required for manual mode)", switching back hides it;
      creating a manual task persists `mode`/`start_url` (db row) and
      suppresses the missing-recipe warning while an auto task with a
      missing recipe still warns; edit dialog — mode + start URL
      pre-filled, both persist via `update_task`. Seed with
      `db.create_task(mode=..., start_url=...)`.
    - **5c Dashboard + task detail badges/labels** (tests/
      test_bc_ui_dashboard.py + tests/test_bc_ui_task_detail.py only):
      a manual task row carries the Manual badge and a waiting manual
      run reads "Session" (the row `status_label`) while an auto
      waiting row stays "waiting"; the detail page shows the Manual
      badge and the pause card reads "Session" for a manual hold,
      "Paused" for every other pause. Row order stays (the standing
      dashboard constraint).
    - **5d Session page: the manual waiting view** (tests/
      test_bc_ui_session.py only): a waiting run with
      `pause_reason='manual'` (the existing bound-socket seed + the
      `StubControlClient` extended to answer `status`) renders the
      session view, not the pause view — "Session" title, noVNC-first
      tabs, disabled Copilot tab + the enable hint, the assist card
      (status line; clipboard buttons enabled/disabled per the
      `credentials` flag + the unavailable hint; Start capture; Finish
      session; Cancel). Drive: a status payload updates the line;
      Start capture records the `capture_start` call — success disables
      the button ("Capturing") and a capture-on payload enables the
      Copilot tab + renders the Copilot view, failure re-enables the
      button; Finish sends `resume`; Cancel opens the shared
      confirmation dialog whose confirm sends `cancel`; a ControlError
      on status degrades to a warning notify, never a crash. Plus the
      `proposal_url` unit cases (manual + file → URL; no file /
      non-manual / missing task → None).
    - **5e Proposal review path** (tests/test_bc_ui_session.py +
      tests/test_bc_ui_recipes.py only): the ended view of a finished
      manual run whose run dir holds `recipe_proposal.yaml` offers the
      **Review generated recipe** link (`/recipes/<service>?proposal=
      <run_id>`) and never for a non-manual run or a missing file; the
      editor opened with `?proposal=<run_id>` preloads the proposal
      YAML into the codemirror + the banner, an unknown run id /
      missing file shows the hint + the current recipe, and saving a
      preloaded proposal goes through the existing validate/save gate
      unchanged.
    - **5f Remaining in-tree code: after-capture Copilot + settings**
      (tests/test_bc_pause.py + tests/test_bc_runner_manual.py +
      tests/test_bc_ui_settings.py only): `make_capture_action_handlers`
      against a fake capture (its `primary_page` → a fake page: the
      six actions dispatch to the page's mouse/keyboard; no open page →
      the clean error); `_ManualCapture.primary_page` (newest open
      page, closed pages skipped, None when none); the settings page
      renders `manual_session_deadline_seconds` and round-trips it.

    Each sub-step: run `ruff check apps tests` + the sub-step's test
    file(s) (5a: the full suite), then STOP (commit per the dev-commits
    skill, user-confirmed). Never start sub-step N+1 in the same
    session as N. The in-tree UI code is the implementation: the
    sub-steps verify and test it, they do not rewrite it (a small
    UI-side fix is allowed only when a test proves a real defect, and
    must stay within the sub-step's files).
 6. **Image** — DONE (2026-11-27, ruff + full pytest green, see the
    state section above): Dockerfile `xclip`; `--download-path`
    verified **ignored** on Chrome 158.0.8127.36 (the container's
    stable build) — the profile's `download.default_directory`
    preference is the effective mechanism (new
    `runner._set_download_preference`, verified to win over the
    last-used dir on a used profile); dev WSL2 xclip present and
    round-trips on the display shim.
 7. **Docs** — DONE (2026-11-27, committed 82e70d2, see the state section
    above): README `## Manual Tasks` section (defining the task, the
    two-phase session flow, session end + the run results, the trainer's
    proposal, the `manual_session_deadline_seconds` setting) + the TOC
    entry; the Contributing codegen tip notes the manual session's
    in-service supersession; the Settings page line lists the manual
    session deadline.

## Validation

1. **Unit** (repo conventions, `ruff check apps tests` + full pytest):
   - Trainer: synthetic trace (click/fill/navigation/download + a
     challenge-frame event) → YAML passes `validate_recipe`; variable
     mapping by label; `expect_download` wrapping of the trigger
     click; `goto` preference for stable intermediate URLs; challenge
     frame skipped; invalid-input trace → reported, no crash.
   - DB: migration idempotency, `mode` default `auto`, round-trip
     through `update_task`.
   - Clipboard handler: stubbed xclip receives the value; `otp`
     re-fetches per call; vault-absent → `ok:false` + clean error;
     password never in the response payload.
   - Watcher: `.crdownload` → final rename tracked exactly once;
     duplicate content → duplicate row, no second publication.
   - Manual branch (mocked display/vault/chrome): start-URL precedence
     (vault url > start_url > blank); vault down → session still
     starts; finish with N>0 downloads → success/new_documents; 0 →
     proved_empty; timeout → needs_attention.
2. **Integration (local dev machine, display shim)**:
   - Manual task without a vault item (service `testmanual`): Run now
     → session page with assist panel (credentials disabled), noVNC on
     the start URL (local test HTTP page); download a file in the
     browser → it appears in `/downloads` and the task's downloads;
     Finish → success.
   - With a vault item: clipboard buttons fill the X11 clipboard
     (`xclip -o` check); TOTP fresh per click.
   - End-to-end training: against the local test page (links + a
     download), Start capture mid-session, click through, download →
     Finish → proposal generated and valid → open in editor → save →
     switch task to auto → the auto run executes the generated recipe
     to a green download. This is the acceptance test for feature (b).
3. **Pilot: freenet** (only after the Turnstile plan's Phase 0
   cooldown — 2026-11-24+ — the session is a real challenge attempt
   from the same IP and must not pollute the probe budget):
   - Set the freenet task to manual (the existing auto recipe stays in
     place, untouched). Run the session; pass the challenge in noVNC —
     this doubles as the Turnstile plan's Phase 1 environment check on
     the NAS container. Start capture after login; collect the invoice
     PDF; Finish → review + save the proposal.
   - Outcome: freenet collects documents in a guaranteed-working
     semi-automatic mode (one noVNC login per run, then automatic),
     independently of the Turnstile plan's zero-human outcome.

## Rollout

1. Commits per the dev-commits skill (user confirms each). (a)–(g) are
   committed (f74dd95 db, 1313738 control, 24c464a runner 3a–3d,
   5cf0e21 trainer, bde41d8/67dd22b 3e); (h) is committed (448cb05/f0646e3
   5a, 76f96c3 5b, 078c2c7 5c, 15ee86d 5d, 922a704 5e, 66a1eb2 5f); the
   task-6 image work is committed (563f75a xclip, 67abc12 the download
   preference); (i) the docs commit is committed (82e70d2). Rollout
   step 1 complete.
2. NAS deploy via the deploy skill (image rebuild for the xclip layer).
3. freenet pilot (above) in a dedicated session, coordinated with the
   Turnstile plan's phase ordering.
4. Plan README updated on delivery; this file moves to `completed/`
   after the pilot is green.

## Risks

- `--remote-debugging-port` as a fingerprint: accepted by the user;
  documented CDP checks target active sessions, not an open loopback
  port. If a future probe shows the flag itself causes the loop, drop
  the flag and accept the degraded training data (history + downloads
  only).
- The generated recipe is as stale-prone as any recipe (portal drift):
  the existing doctor loop and pause/re-resume handle it; the
  `wait_user` login step keeps every run recoverable by the user.
- The `wait_user` login step is bounded by the ordinary pause deadline
  (default 1800 s): a slow manual login ends the run `needs_attention`
  — acceptable, stated in the step prompt.
- Chrome flags drift between versions: verified 2026-11-27 on Chrome
  158.0.8127.36 — `--download-path` is ignored (the profile's
  `download.default_directory` preference is the effective mechanism,
  rewritten per run before launch) and `--remote-debugging-port` works
  on loopback. Re-verify if the container's Chrome major moves.
- Profile lock: manual and auto runs of the same task cannot overlap
  (existing per-task flock); the shared profile's SingletonLock is
  consistent across both modes.
- xclip availability on the dev WSL2 X server: verified 2026-11-27 in
  task 6 (present; round-trips on the display shim's X server).

## Out of scope

- Track 1 work — owned by `roadmap/1795365759338-freenet-turnstile-gate.md`.
- Native desktop-browser sidecar (WSL2/Windows).
- X11-level keystroke or pointer recording (phase A stays
  CDP-free-by-design; the history DB is the phase-A fallback data
  source, not a live recorder).
- Auto-filling credentials (no CDP in phase A; clipboard only).
- Automatic task switch to auto mode (explicit user action).
- Concurrent manual sessions beyond the existing display range;
  multi-operator sessions.
