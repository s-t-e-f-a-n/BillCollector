# Kabeldeutschland sparring window — Part 2 execution checklist

> Executes Part 2 of `.kilo/plans/completed/1796077035704-codegen-c7-kabeldeutschland-sparring.md`
> (Part 1, the C7-aware codegen support, is committed and pushed: `dev` =
> `origin/dev` = `b4a96ce`, tree clean).
>
> **Outcome:** a working, protected-login (C7) `kabeldeutschland` recipe —
> Run-now green with the PDF in Downloads, Login column shows `protected`,
> plus the C7 final-session proof.
>
> The user is present at the portal for Steps 1–3 (browser window); the agent
> handles Step 0 (preflight) and Steps 4–7 (gate, runs, records).

## Verified status (2026-12-02)

- Part 1 on `dev` and pushed to Gitea: `login_assembly`, the value-safe `-g`
  recorder (`helpers/BillCollectorRecordRecipe_pw.py`), the trainer's
  `assemble_events`, the proposal review panel, tests + docs.
- Display `X0` is up (WSLg); `xclip` and `x11vnc` installed.
- The dev daemon is **not running** (nothing listening on 18766) — Step 0c.
- Recorder output: `apps/recipes_playwright/recipe-pw__kabeldeutschland.yaml`
  (overwrites the invalid shipped recipe, whose goto is
  `https://www.vodafone.de/meinvodafone/account/login`); metadata sidecar in
  the gitignored `.code/` area.
- Runner resolves recipes by service name from that directory, so a written
  recipe is live for the next Run-now once the daemon runs from `dev`.

## Status (2026-12-02 evening) — first recording run failed, both bugs fixed

- First run (21:57) captured 17 events but **no download**: the portal opens
  the PDF in a **new tab** and the recorder only monitored `context.pages[0]`
  → assembly aborted, sidecar saved
  (`apps/recipes_playwright/.code/kabeldeutschland_capture_trace.json`),
  recipe file untouched (still the invalid shipped one). The user also
  **logged out after the PDF click** (events 14–16), polluting the trace tail.
- Two Part-1 bugs fixed in the working tree (uncommitted, verified):
  1. **Recorder** (`helpers/BillCollectorRecordRecipe_pw.py`): a download
     handler is now attached to every new page via `context.on("page")`
     (the capture listener is already installed in new pages by the context
     init script).
  2. **Trainer** (`billcollector/trainer.py`): `_map_click` drops field-focus
     clicks (`input`/`textarea` — the following `change` is the step) and
     container misclicks (text truncated at the 80-char capture cap);
     `_find_login_section` spans interleaved credential fills and ends at the
     first click after the **last** fill.
  3. **Recorder env** (second run, 22:14): `record_recipe` now calls
     `config.load_env()` before the vault resolution. The daemon CLI loads
     `apps/.env` at startup, but the standalone recorder never did — so an
     env-only vault deployment (`BW_API_URL` in `apps/.env`, no
     `vault_api_url` Settings row, as on this dev host) had no vault API URL
     and the clipboard assist silently degraded to manual copy. Verified:
     with the env loaded the preflight passes against the live vault (status
     unlocked, exactly one item named `kabeldeutschland`, username +
     password, no TOTP) — which also confirms Step 5's Run-now preflight will
     pass.
- Verified: trainer 20/20, login_assembly 13/13, recipes 41/41; `ruff check`
  clean. Simulated re-assembly on the live sidecar (logout tail dropped,
  download injected after the "Rechnung (PDF)" click) yields the clean C7
  shape: consent → `login` block (Benutzername + Passwort fills + Anmelden
  submit + success marker) → invoice-list navigation → `expect_download`
  around the PDF click → close.
- Dev daemon restarted for Steps 4–5 (bg `bgp_238d0246e001wSalusYbYyvvqU`,
  port 18766).
- **Pivot (22:24, user decision): the window runs the WEB path, not the
  terminal recorder.** Goal stated by the user: recipe training and the C7
  proposal must run inside the web service. The in-web capture path is the
  manual session: task → `manual` mode → profile reset (cold start) →
  Run-now → session page → **Start capture before login** → noVNC (clipboard
  assist buttons) → PDF download → **Finish session** (the session-end hook
  `runner._manual_train_proposal` trains the proposal when the trace holds a
  download) → **Review generated recipe** (proposal preloaded in the recipe
  editor, success marker in the review panel, save through the gate) → task
  back to `auto` → Run-now green + C7 second-run proof. The vault item's
  login URI wins over the task Start URL for the session's start page.
  The terminal `-g` run was abandoned mid-run (no download triggered); the
  recorder env fix (item 3) stays for future `-g` runs.
- **Next: user executes the web path above**; the agent verifies each
  milestone (trace/proposal files, Login column, run logs).

## Status (2026-12-03 morning) — goto fix landed, auto runs green (57, 58)

- **User report:** after the web path (manual runs 50–52, login protected
  with the `#account-menu` marker, save through the gate), the auto run 53
  never loaded the login page: the saved recipe had **no `goto`** (the auto
  runner opens a blank page, `runner.py:1555`; the recipe is the only
  navigation source), so step 1 (consent) timed out 3× → `step_failed`.
- **Root cause (two independent paths dropped the goto):**
  1. Session-end trainer got `start_url=None` (vault item had no login URI
     at the time, task `start_url` empty).
  2. Review-panel retrain (`ui/recipes.py` `on_train`) used only
     `task["start_url"]` (None here).
- **Code fixes (in tree, uncommitted; tests green, ruff clean):**
  - `trainer.py`: start-URL resolution explicit > `trace["start_url"]` >
    capture start page (`_attach_url`: first replayable non-challenge
    navigation); fallback noted in the service description; the mapped
    navigation to that same start page is de-duplicated (the skeleton `goto`
    replays it).
  - `runner.py`: `_ManualCapture` records the session's `start_url` in the
    trace payload, so future session-end trains are self-contained.
  - `ui/recipes.py`: `on_train` prefers the trace's recorded `start_url`
    over the task row (legacy traces fall back to the task value).
- **Recipe fixes (`recipe-pw__kabeldeutschland.yaml`, gate-validated):**
  - step 1 = `goto https://www.vodafone.de/meinvodafone/account/login`.
  - step 2 (consent) `graceful: true` — the banner is absent on later runs
    (cookie persisted in the shared profile); run 54 proved the absence.
  - success marker: the user-chosen `#account-menu` is **stale** — run 55's
    pause snapshot shows the login had succeeded ("Hallo Stefan Schmitt")
    but no `#account-menu` exists in the logged-in DOM. Replaced with the
    `Meine Rechnungen` dashboard link (absent on the login page — verified
    in run 54's snapshot; proven live in runs 56–58).
  - `first` on the PDF click — "Rechnung (PDF)" matches 6 elements on the
    Rechnungen page (run 56 strict-mode failures); newest invoice first.
  - an edit that added `first` had de-nested step 10 out of the
    `expect_download` wrapper (schema failure); re-nested, gate passes.
- **Runs:** 53 `needs_attention` (the original bug); 54 cancelled (first run
  with the goto — page loaded, consent absence exposed); 55 cancelled
  (stale marker → `login_failed`); 56 cancelled (strict-mode step 10);
  **57 SUCCESS** (fresh login, marker proven, PDF downloaded, deduped) and
  **58 SUCCESS** (second run, same path). Login column: `protected`.
- **C7 second-run proof nuance:** the portal's login session does not
  survive a browser restart (clean close drops the session cookie; run 58
  started 2 min after run 57 and still re-logged in), so the live skip
  (marker visible at start → login block skipped, budget reset) never
  triggers on this portal — every auto run logs in fresh. The skip path is
  covered by `tests/test_bc_login.py::test_real_browser_existing_session_
  skips_and_resets` (65/65 pass); it will engage on portals whose session
  persists.
- **Tests:** targeted suites (trainer, recipes, login_assembly, ui_recipes,
  ui_recipe_list, create_recipe, doc_recipe) 114 passed; `test_bc_login.py`
  alone 65/65 (batch-mode errors are a pre-existing fixture interaction,
  pristine tree identical); `ruff check` clean on all changed files.
- **Next:** Step 8 (goto-required gate + vault-URL repair, user-gated) is
  recorded but not started; Step 7 housekeeping (commits) pending user
  confirmation.

## Status (2026-12-03, later) — Step 8 implemented (goto-first gate + editor repair)

- **Gate** (`apps/billcollector/recipes.py`): `validate_goto_first_recipe`
  runs in `validate_recipe` after the schema check, before
  `validate_login_recipe` — every service block's **first step must be a
  `goto`** (a mid-block goto cannot rescue it; a block without steps fails).
  The error carries the `GOTO_CONTRACT_ERROR` prefix;
  `is_goto_contract_error` is the editor's repair predicate. The contract
  holds on the `check_methods=False` doctor path (independent of method-chain
  validity).
- **Repair** (`apps/billcollector/ui/recipes.py` + `recipes.py`): when
  Validate/Save fails with the contract error, a "Missing goto" card appears
  — a URL input (prefilled once with the vault item's login URI, fetched
  live via `_vault_login_url`; empty when the vault is unreachable) and a
  **Prepend goto** action. `prepend_goto_step` (pure, in `recipes.py`)
  inserts the goto at the top of every block that does not already begin
  with one, renumbers all steps of the block (outer + nested, one shared
  counter, the trainer's convention), and returns a new document (the input
  is never mutated; None when not applicable: non-recipe document, a service
  without a steps list, or an empty URL). The editor re-serializes, re-runs
  the gate, and the card disappears once the document is valid or saved.
- **Ripple (trainer):** the no-navigation fallback (a trace with no
  navigation records) now fails the gate instead of producing a goto-less
  proposal — `test_trace_without_navigation_keeps_no_goto` flipped to
  `test_trace_without_navigation_fails_the_goto_contract`.
- **Tests (17 new):** gate (mid-only goto fails, empty steps fail, doctor
  path, the predicate); `prepend_goto_step` (insert + renumber with the
  nested step after its wrapper, existing goto kept without a duplicate,
  empty steps filled, no input mutation, inapplicable documents/URLs,
  multi-service per-block); UI editor (offer hidden until the contract
  failure — Validate and Save both surface it, vault prefill, prepend +
  revalidate with an empty-URL inline error, save writes the repaired file).
   Targeted suites green: recipes 51, trainer 25, ui_recipes 26.
- **Next:** full suite + ruff, then the dev commits (per-item confirmation)
  + push to Gitea `origin/dev`.

## Status (2026-12-03, full suite) — Step 8 regression fixes (goto-first fixtures)

The full suite surfaced 9 Step-8 regressions the targeted runs missed:
synthetic test recipes in five files were not goto-first and the new gate
(correctly) rejects them. The plan's "corpus check" had only covered the
`test_bc_recipes.py` fixtures and the 15 shipped recipes — all genuinely
goto-first. Fix: make those fixtures goto-first (a `goto` as a separate
first step — a collection step requires exactly two methods, so a goto can
never be a method of it), renumbering the affected steps:

- `tests/test_bc_archives.py` (2 recipes): `download_all` /
  `replacement_calendar` collection steps moved to step 2 behind a goto.
- `tests/test_bc_calendar.py`: the `replacement_calendar` step becomes step
  2; the recipe validates with a goto step 1, the step is still processed
  directly (the number only feeds logging).
- `tests/test_bc_collection.py`: the recipe YAML gains a goto step 1, the
  two collection steps become 2/3, the `graceful` mutation retargets step 2,
  and the valid `recursive` nesting subtest gets a goto prefix.
- `tests/test_notice_identity.py`: both sub-recipes are prefixed with a goto
  step (the `expect_download`+`notice_identity` case that must stay valid).
- `tests/test_bc_create_recipe.py` (2 fixtures): the codegen streams are now
  goto-first (the realistic shape — a real stream navigates before acting),
  so the helper's gate passes and writes the YAML; the terminal-order
  assertion becomes `[goto, expect_download, click, login, click]`.

All 9 fixed files green together (136 passed, 2 skipped); `ruff check .`
clean on the whole repo. Pre-existing, out of scope (identical on a clean
tree): 4 `test_bc_runner_manual.py::TrainerHookTests` ("control socket never
appeared" — environment/timing) and the `test_bc_login.py` batch-mode fixture
interaction (65 errors in batch, 65/65 green alone). Next: the dev commits
(per-item confirmation) + push to Gitea `origin/dev`.


## Step 0 — Preflight (agent, before the user sits down)

1. **Task row** — check the dev DB (`apps/db/bc.db`) for a task with
   `service=kabeldeutschland`: enabled, auto mode, `profile_dir` set (an empty
   `profile_dir` on a SQL-inserted row breaks the run — create the task via
   the UI dialog instead). If several users exist, note which one; the
   recorder will prompt a task choice.
   `PYTHONPATH=apps apps/.venv/bin/python -c "from billcollector.db import Database; [print(t['service'], t['user'], t['enabled'], t['mode']) for t in Database().list_tasks() if t['service']=='kabeldeutschland']"`
2. **Vault** — the item must be named exactly `kabeldeutschland <user>`
   (one space, case-sensitive). The recorder logs `vault clipboard assist
   ready for kabeldeutschland` when it resolves; any failure degrades to the
   manual-copy fallback automatically (Step 2.4), so this is not a blocker.
   Ask the user to keep the Vaultwarden vault **unlocked** during the window.
3. **Start the dev daemon from the dev tip** (background):
   `cd apps; .venv/bin/python -m billcollector serve --port 18766`
   UI at `http://127.0.0.1:18766` (Windows browser via WSL2 localhost
   forwarding). This is needed for the recipe editor gate, the Login column
   label, and Run-now.
4. Confirm to the user: "ready — here is the command" (Step 1).

## Step 1 — Start the recorder (user, in the user's own WSL terminal)

The `record>` prompt needs the user's keystrokes, and the headed browser must
land on the user's WSLg display — so the **user** launches it:

```
apps/.venv/bin/python apps/helpers/BillCollectorCreateRecipe_pw.py \
  -g --url "https://www.vodafone.de/meinvodafone/account/login" \
  --service kabeldeutschland
```

(From the repo root. If the service has several users, the terminal first
asks `choose a task (number)>`.)

## Step 2 — In the window (user)

1. **Confirm the login page loads** at the given URL (the old recipe's goto —
   verify it still resolves; if the portal moved again, tell the agent the
   real login URL and re-run the recorder with it).
2. **Challenge**: if a bot challenge (Turnstile) appears, pass it by hand.
   If the portal re-presents a challenge on *every* visit, stop — the auto
   path is infeasible; go to the **Fallback** below.
3. **Consent**: click the consent banner (old flow: "Alle ablehnen" /
   "Weiter ohne Einwilligung"). The recorder captures it.
4. **Log in via the clipboard assist** (the recorder never reads or writes
   values):
   - terminal `u` → focus the username field → **Ctrl+V**
   - terminal `p` → focus the password field → **Ctrl+V**
   - click "Login"
   - (terminal says the assist is unavailable → copy manually from the
     Vaultwarden UI, then Ctrl+V)
5. **Post-login flow**: walk MeinVodafone to the invoice list and **trigger
   the PDF download** (current invoice). The recorder must capture a
   download event — ending without one aborts the assembly.
6. **Success marker (before exiting)**: on the authenticated page, pick an
   element visible ONLY when logged in (account menu / profile link).
   Verify it is absent on the logged-out page — e.g. open a second
   incognito tab on the login URL and inspect (a second tab does not pollute
   the recording; capture is attached to the first page). Keep the selector
   (or `role:<role>:<name>`, e.g. `role:link:Mein Account`) ready.
7. **Finish**: terminal `q` (or close the browser window). The clipboard is
   wiped automatically.

## Step 3 — Assemble (terminal, user)

- If a credential login was detected the terminal prompts `success marker>`
  — type the marker from 2.6 (CSS selector recommended, or
  `role:<role>:<name>`; Enter skips → non-C7 `wait_user` recipe, which is not
  the goal here).
- The recorder assembles via the shared trainer, validates, and writes
  `apps/recipes_playwright/recipe-pw__kabeldeutschland.yaml`.
- Tell the agent when the file is written (it is — the terminal says so).

## Step 4 — Review + save through the gate (agent)

- Read the YAML: locators, the `expect_download` wrapping around the PDF
  click, the consent step (`graceful: true` if it can be absent), the `login`
  block's `success` marker.
- Open the dev daemon's recipe editor for `kabeldeutschland`, confirm the
  content, and **Save** (re-runs the `save_recipe` validate gate).
- Dashboard: Login column must show `protected`.

## Step 5 — Run-now (agent drives, user watches if desired)

- Run-now the `kabeldeutschland` task in the dev daemon UI.
- **Green = run completes and the PDF lands in Downloads** (verify via the
  Downloads page / consumer folder).
- A step failure → fix the locator in the editor, re-save, Run-now again;
  if the flow itself drifted, re-run the recorder (Step 1) — the old recipe
  is invalid anyway, nothing is lost.

## Step 6 — C7 final-session proof (same window, second run)

- Run-now a second time: the success locator is visible at start, the
  `login` block is **skipped** (log evidence), the budget resets, the run
  completes (a deduplicated PDF is fine).

## Step 7 — Record + housekeeping (agent, dev-commits skill)

- Commit the new recipe + any fixes (per-item user confirmation), push Gitea
  `origin/dev`.
- Drive plan `completed/1795983629978-close-open-plans-remainder.md` Phase 4.2 progress
  line (date, run IDs, PDF evidence) and the issue-27 plan's C7 section
  (kabeldeutschland converted, commits).
- The sparring plan is then fully done → move
  `completed/1796077035704-codegen-c7-kabeldeutschland-sparring.md` to
  `.kilo/plans/completed/`, update the plans README.

## Step 8 — Recipe gate: require a `goto` + URL repair (new, user proposal 2026-12-02; agent, user-gated start)

> Origin: run 53 (auto) opened a blank page because the saved
> `kabeldeutschland` recipe had no `goto` (the trainer's start-URL fallback
> fixes the generation path — in progress in this session). This step makes
> goto-less recipes impossible at the validation gate and offers a repair in
> the daemon UI. Independent of Steps 5–6 completion.

1. **Validation rule** — `apps/billcollector/recipes.py`: a new contract
   validator alongside `validate_login_recipe` / `validate_variable_recipe`
   (called from `validate_recipe`, before the method check): every service
   block's **first step must be a `goto`**. Rationale: the auto runner opens a
   blank page (`runner.py:1555`, `ctx.context.new_page()`); the recipe is the
   only navigation source, so a goto elsewhere in the block cannot rescue the
   earlier steps. All 15 shipped services already start with `goto` (verified
   2026-12-02). The error text is actionable: "…first step is not a goto —
   the run opens a blank page; add a goto to the service page (the vault
   item's login URI or the task's start URL)".
   - Alternative (decide at implementation): "at least one goto anywhere in
     the block" (the literal ask) — weaker, and would still pass
     wait_user-first manual flows.
   - Ripple: the trainer's no-navigation fallback (a trace with no navigation
     records) now fails the gate with this error instead of producing a
     goto-less proposal — `test_trace_without_navigation_keeps_no_goto`
     flips to expecting the failure result; the recipes test fixtures keep
     their goto-first shape (corpus check above: all pass).
2. **UI repair** — the recipe editor in `apps/billcollector/ui/recipes.py`:
   when the Validate/Save gate fails with this error, the result area offers a
   repair:
   - a URL input prefilled with the vault item's login URI
     (`vault.fetch_credentials(service, user)["url"]` — the same source the
     manual session uses as its start page), fetched live; the input is
     editable (manual-URL option); an empty input when the vault fetch fails.
   - a "Prepend goto" action: inserts a `goto` step at the top of the edited
     document, renumbers all steps (outer + nested, the trainer's numbering
     convention), re-serializes into the editor, and re-runs the gate.
3. **Tests** — `tests/test_bc_trainer.py` flip (see 1); `tests/test_bc_recipes.py`
   (no-goto service fails with the message, goto-first passes, a mid-only goto
   fails under the strict rule); a UI-level test of the prepend + renumber
   (following the existing editor test patterns).
4. **Scope** — the rule applies at every save and every run (the shared
   `validate_recipe` gate), including the `check_methods=False` doctor path
   (the contract is independent of method-chain validity).

## Fallback (bot challenge per run, or no stable marker)

Manual task session per the sparring plan Part 2: manual task, noVNC login,
capture started **before** login, success marker in the proposal review
panel, review + save through the gate. The task stays manual (freenet
pattern); record the outcome in the drive plan, C7 conversion deferred.

## Failure modes / gotchas

- **No download captured** → the recorder refuses to assemble (sidecar saved
  for forensics); re-run Step 1 and trigger the download. (First run: the
  PDF opened in a new tab, which the recorder now handles.)
- **Logging out after the download** (observed in the first run) pollutes
  the trace tail and ends the session unauthenticated; stay logged in until
  terminal `q`.
- **No credential fill detected** → the recipe comes out as a manual
  `wait_user` login (not C7); re-run and make sure the login happens inside
  the recorder's own window.
- **Wrong success marker** (also visible logged out) → the runner would skip
  login unauthenticated; the 2.6 pre-exit absence check is mandatory.
- **Fresh profile per recording** (clean cookies) → the consent banner and
  any challenge reappear; that is expected and recorded.
- **Clipboard**: xclip is read-back verified; WSLg bridges to the Windows
  clipboard; the manual-copy fallback always works.
- The recorder's temp browser profile and the clipboard are cleaned up on
  every exit path, including failures.

## Out of scope

- TOTP `phases` assembly (hand-authored; the portal has no TOTP).
- The v0.7 tag/release, Turnstile Track 1, other services' C7 conversions.

## Validation

- Step 4: recipe passes the `save_recipe` gate; Login column `protected`.
- Step 5: green run, PDF in Downloads.
- Step 6: login-skip log evidence + completed second run.
- Step 8: goto-less recipe rejected by the gate with the actionable error;
  the editor repair prepends the goto (vault-prefilled or entered) and the
  document then passes; full suite green.
