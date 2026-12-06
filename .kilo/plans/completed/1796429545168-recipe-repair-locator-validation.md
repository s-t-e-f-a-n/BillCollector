# Recipe repair: verifiable candidate locators (nuernberger case)

The repair flow (step failure → pause → **Repair recipe** link → candidate
picker → Use → Validate → Save) offers candidate locators derived from the
DOM scan at pause time. None of them is ever checked against the live page,
and the failure record says only `timeout`. The nuernberger incident
(2026-12-04, NAS) is the case study: both the "by role" and the "by text"
candidates looked right, both stopped resolving after the live site changed,
and the operator had no way to tell which candidate would actually match —
"recipe repair does not really work well" from the user's perspective.

This plan makes candidates **verifiable** (live resolution while the run is
paused), makes the failure record **diagnostic** (0 vs N vs hidden at pause
time), adds **structural candidates** (id / href — immune to accessible-name
drift), surfaces the locators the Copilot overlay already carries, and
makes **staleness explicit**. No LLM in the loop (standing user decision:
BC is the assist tool).

## Case study: nuernberger step 7 (evidence, dev DB `apps/db/bc.db`)

- Recipe `apps/recipes_playwright/recipe-pw__nuernberger.yaml`, step 7:
  `get_by_role(role: link, name: "Postfach", exact: true)` + `click`.
- Run 19 (2026-10-24 22:14): step 7 click timed out after the retries →
  pause. Error record: `{"method": "click", "category": "timeout"}` — no
  more. The pause-context scan found exactly one link named "Postfach"
  (href `/kunde/pages/postfach/postfach.html`, rect 56.5×48 at x≈460, y≈72),
  and the picker offered `get_by_role(link, name="Postfach", exact=True)`
  and `get_by_text("Postfach", exact=True)` for it — while the recipe's
  locator was failing on that very page. The operator could not test
  either candidate before applying it.
- Same day the recipe was repaired manually (commit `1e58f12` — an earlier
  variant had carried a FontAwesome glyph in the name,
  `name: "Postfach \uf054"`). Runs 20/21 then passed.
- Why the candidates are fragile (visible in the scan code): the role
  candidate is derived from DOM text (`aria_label or inner_text`,
  `apps/billcollector/pagestate.py:199-221`) while Playwright's
  `get_by_role(name=...)` matches the browser's **accessible name**, which
  also includes CSS `::before`/`::after` generated content (icon glyphs).
  The text candidate uses `computedText`, which *does* include pseudo
  content (`pagestate.py:231`). The two candidate families are therefore
  different guesses about what the live page matches — and neither guess is
  checked before it is offered.
- The 2026-12-04 NAS failure is the same class of event: the live site
  changed, both candidate families stopped resolving, and the flow produced
  a `timeout` plus a picker of unverified guesses. (The NAS pause records
  are not in the dev DB; the October records above document the mechanism.)

### Live re-run 2026-12-05 — the href mitigation went stale too (task 10)

- The task 9 verification ran live on the dev tip with the D6 href
  locator: step 7 timed out again — the live site no longer serves the
  Postfach link at `/kunde/pages/postfach/postfach.html`, so the D6 href
  itself was the stale guess (the third iteration of the same drift).
- The operator found a locator that resolves on the live page while the
  run was paused and saved it to step 7. The dev working tree now carries
  `get_by_role(role: link, name: Postfach, exact: true)` + `click` (the UI
  save re-quotes the whole file and, with `BC_RECIPE_EXTRA_DIR` unset,
  landed in the built-in `apps/recipes_playwright/` path).
- **The resume re-executed the old in-memory step** — the recipe is parsed
  once at run start (`runner.py:2341`) and the resume path never re-reads
  the file — and the run paused again with the identical failure. Live
  evidence that the pause prompt "Fix the page (or repair the recipe),
  then resume" was not implementable as written.
- Workaround that worked: cancel the paused run, start a fresh run (which
  loads the saved recipe) — step 7 green. Task 10 makes the in-pause
  repair path work directly, without the cancel + re-run.
- The saved step 7 is **uncommitted** in the dev tree at the time of
  writing; commit it via the dev-commits cycle alongside the task 10 work
  (expect whole-file re-quote noise from the UI save in the diff).

## Why the current flow falls short

1. **Candidates are unverified guesses.** No code path ever resolves a
   candidate locator on the live page. The only resolution that happens is
   the one that just failed.
2. **The failure record cannot distinguish the failure modes.**
   `{"method": "click", "category": "timeout"}` says nothing about whether
   0 elements matched (name changed), the match was hidden, or the page
   never arrived. `redaction.py:78-90` already extracts `resolved_count`
   from strict-mode messages (the N>1 case) — the timeout (0-match) case
   has nothing.
3. **The strongest handles are collected but never offered.** The scan
   stores `id` and `url` (href) per element (`pagestate.py:270-274`) as
   metadata only. `locator("a[href=…]")` and `get_by_id` are valid recipe
   methods (public Playwright API; `methods.py:22`), and
   `_candidate_method_entry` (`apps/billcollector/recipes.py:273-293`)
   accepts any `locatorType` — so structural candidates need no changes to
   the apply/validate path, only to the candidate list.
4. **Dedup hides multiplicity.** The dedup key (`pagestate.py:238-255`)
   includes the locator type, so one element can emit up to 4 rows
   (role/text/title/label), but two distinct elements with the same
   role+name text collapse into one row — the operator cannot see that a
   candidate is ambiguous (strict-mode risk at run time).
5. **The Copilot overlay already carries per-element locators, hidden.**
   The `elements` payload includes `locator` (the candidate dict), `url`,
   and `id` per numbered element (`apps/billcollector/pause.py:59-72`,
   protocol table `apps/billcollector/control.py:16`), but the session UI
   renders only `n · role · name` (`apps/billcollector/ui/session.py:396-400`).
6. **Staleness is not surfaced.** After the run ends, the failure panel
   (`ui/recipes.py:481-523`) presents the frozen scan's candidates with no
   timestamp and no caveat.
7. **Doc drift (pre-existing).** The openwiki pages still say
   `PROTOCOL_VERSION = 1` (`workflows/pause-repair.md:71,81`,
   `architecture/overview.md:133`, `architecture/shared-interfaces.md:136`,
   `architecture/roadmap.md:60`, `.claims/*.json`) — the code is v2
   (`control.py:59`). The v3 bump must fix these via a wiki refresh, not
   hand-edits (AGENTS.md OpenWiki policy).
8. **A resume ignores recipe repairs.** The recipe is parsed once at run
   start (`runner.py:2341`) and carried in memory; on a `step_failed`
   resume the runner re-executes the same in-memory step dict
   (`runner.py:2073-2074`), and `_handle_download_with_pause` does the
   same (`runner.py:2167-2168`). A repair saved while paused takes effect
   only on the next run, contradicting the pause prompt "Fix the page (or
   repair the recipe), then resume". Observed live on 2026-12-05 (case
   study above).

## Proposed decisions (pending user sign-off)

- **D1 — A candidate is proven by live resolution.** New protocol v3
  action `locator_test {locator: <candidate dict>} ->
  {"matches": int|null, "visible": bool|null}` resolves the candidate on
  the live paused page. Response is counts/booleans only (redaction-safe).
  Exposed in the failure panel (per candidate) and, optionally, in the
  Copilot view — only while the run is `waiting` (the live page exists only
  then).
- **D2 — Every `step_failed` pause records a probe of the *failing*
  locator.** `locator_probe: {"matches": int|null, "visible": bool|null}`
  (additive pause-context key; small per decision 20). The panel turns it
  into one diagnostic line: 0 → "no element matches the failing locator";
  N>1 → "ambiguous (strict mode) — disambiguate"; 1 & !visible → "matched
  element is hidden/off-screen".
- **D3 — Structural candidates join the picker.** Per element with an id:
  `get_by_id`; per link with an href: `locator("a[href='…']")` (CSS-escaped).
  Appended after the existing four candidate types (row order of existing
  candidates unchanged).
- **D4 — Copilot element locators become visible + copyable** in the
  session UI (the payload already has them).
- **D5 — The failure panel states when the candidates were captured and
  whether the run is still live** (live → "test before applying"; ended →
  "page may have changed since").
- **D6 — Immediate nuernberger mitigation (manual edit, no code
  dependency):** step 7 → `locator("a[href='/kunde/pages/postfach/postfach.html']")`
  + `click` — stable against accessible-name drift (glyph/aria changes).
  Re-verify on the next live pause with the new `locator_test` if it ever
  fails again.

## Context the executor needs

- **Protocol**: `apps/billcollector/control.py`, `PROTOCOL_VERSION = 2`
  (:59); bump to 3. Server rejects mismatched `v` with `ok: false`
  (:143-145); docstring protocol table :9-41. The daemon and the UI ship
  in the same image, so a version bump has no mixed-version deployment
  window. New actions only need a handler-map entry — `ControlServer`
  itself is unchanged.
- **Handlers**: `make_action_handlers` and `make_capture_action_handlers`
  (`apps/billcollector/pause.py:199-314`) — coordinate-based element
  actions; `locator_test` is the first locator-based one.
- **Pause context**: `build_pause_context` (`pause.py:91-164`) — every page
  access best-effort (a degraded context is still a context);
  `RunInterrupted` always propagates. The context is the AI-integration
  contract (decision 20): complete, stable, small; adding fields requires
  the version bump (already doing it).
- **Failure path**: `runner.py:2045` `_execute_step_with_pause` → :2071
  `pause_loop(ctx, "step_failed", …)`; the resume re-executes at :2073-2074,
  the download twin at `runner.py:2149-2169`. The failing step's recipe
  dict (with its `methods`) is in hand; the locator prefix is the leading
  run of methods up to the first chain-ending method
  (`recipes.py:296` `_locator_prefix_len`). Recipe resolution at run start:
  `runner.py:2341` `config.resolve_recipe_path` + `load_recipe` — the
  task 10 reload reuses both.
- **Candidates**: scan in `apps/billcollector/pagestate.py` (candidate
  loop :205-236, dedup :238-255, entry shape :263-275 — `role`, `name`,
  `locator` (candidate dict), `rect`, `actionTypes`, optional `id`,
  optional `url`). `_number_elements` (`pause.py:55-72`) adds `n`.
- **Apply path**: `apply_candidate_to_step` / `_candidate_method_entry`
  (`recipes.py:348-393`) — already type-agnostic; `get_by_id` and
  `locator` pass `validate_method_recipe` (`methods.py`) as public
  Playwright methods. No changes needed.
- **Failure panel**: `apps/billcollector/ui/recipes.py` —
  `failure_panel_data` :100-156 (candidates :134-147), panel render
  :481-523 (candidate rows :508-523), `on_use` :454-479, `repair_target`
  check :445-449.
- **Session page**: `apps/billcollector/ui/session.py` — Copilot render
  :356-404 (element select options :396-400), action bar :639-680,
  `do_action` :508-530 (worker-thread socket call + notify),
  `fetch_copilot` :274-280, waiting view + Repair link :742-780.
  `control_sock_alive` :113-119 decides liveness.
- **Redaction**: failure records are `{method, category[, resolved_count]}`
  (`apps/billcollector/redaction.py:78-90`); the probe fields follow the
  same numeric/boolean-only discipline. No page text, no URLs.
- **Docs**: after the code change run `openwiki code --update` locally
  (never hand-edit generated pages); the refresh also heals the pre-existing
  v1 drift listed above. Verify `locator_test` + v3 appear in
  `workflows/pause-repair.md` and `architecture/shared-interfaces.md`.
- **Tests**: `tests/` at the repo root; `tests/conftest.py` puts `apps/`
  on `sys.path` (import as `billcollector`) and redirects `BC_*` runtime
  paths to a temp dir; naming `tests/test_bc_<module>.py`; run with
  `apps/.venv/bin/python -m pytest` (the package is **not** pip-installed in
  the venv); lint with `ruff` (root `ruff.toml`). Relevant files:
  `test_bc_control.py` (protocol version + actions), `test_bc_pause.py`
  (context build, fake-page scan pattern), `test_bc_recipes.py`
  (apply/replacement), `test_bc_ui_recipes.py` (failure panel),
  `test_bc_ui_session.py` (Copilot view), `test_bc_redaction.py`
  (failure records). There is no dedicated pagestate test file — candidate
  generation is exercised via the pause/runner tests today.

## Tasks (ordered)

Status: DELIVERED (2026-12-06) — all tasks 1–10 committed and pushed to
`origin/dev` (range `9e9f0e7` … `c7d3f43`; task 9's live re-run green via
the cancel-then-rerun workaround, see the case study addendum).
Validated 2026-12-06 at the dev tip: full pytest 1175 passed / 10
skipped, ruff clean, regression harness full scope VERDICT PASS (exit
0). The live resume-picks-up-the-repair check (task 10) was waived by
the user at the v0.7 Stage 1 gate 2026-12-06 (the regression was
reproduced live 2026-12-05 pre-fix; task 10 is covered by
`tests/test_bc_runner.py` and the full suite). The CHANGELOG bullet was
folded into the v0.7 section at tag finalization. The task-8 doc half
(`openwiki code --update` — the wiki still documents protocol v1, the
code is v3) is deferred to a post-v0.7 pass (out of scope per the v0.7
plan).

1. **Shared locator resolver** — new `apps/billcollector/locators.py`:
   - `locator_from_candidate(page, candidate)`: maps
     `{"locatorType", "arguments"}` to a Playwright locator —
     `get_by_role` / `get_by_text` / `get_by_label` / `get_by_title` /
     `get_by_id` → the matching `page.get_by_*` with the arguments dict as
     kwargs; `locator` → `page.locator(arguments["selector"])`; anything
     else → `ValueError` (the UI shows it as a notify, never a crash).
   - `probe(page, candidate) -> {"matches": int|None, "visible": bool|None}`
     — `count()` then `first.is_visible()`; on any exception →
     `{"matches": None, "visible": None}` (a failed probe must not kill the
     pause; `RunInterrupted` propagates).
   - Unit tests with a stub page exposing `get_by_*` / `locator`
     (follow the fake-page pattern in `tests/test_bc_pause.py`).
2. **Protocol v3 + `locator_test`** (`control.py`, `pause.py`):
   - `PROTOCOL_VERSION = 3`; docstring table gains
     `locator_test {locator: <candidate dict>} ->
     {"matches": int|null, "visible": bool|null}`.
   - `locator_test` handler in both handler maps (`pause.py`): resolves on
     the current page — no new scan, no mutation.
   - `test_bc_control.py`: old v2 requests now fail closed
     (`unsupported protocol version 2`); new handler tests per the
     existing action-test pattern.
3. **Failure probe in the pause context** (`runner.py`, `pause.py`,
   `ui/recipes.py`):
   - In `_execute_step_with_pause` (`runner.py:2020`), before the
     `pause_loop` call (:2044): build the failing step's locator prefix
     (`_locator_prefix_len` + the step's `methods`) into one candidate
     dict, run `probe()` on the page, pass the result to
     `build_pause_context` via a new optional kwarg `locator_probe=None`
     (default None → key omitted, so `wait_user` / `download_failed` /
     manual contexts are unchanged).
   - Failure panel: one diagnostic line from `locator_probe`
     (0 / N>1 / 1-hidden / null → no line), styled like the existing
     `recipe-failure-error` line.
   - Tests: `test_bc_pause.py` (context with/without probe),
     `test_bc_ui_recipes.py` (panel line per case).
4. **Structural candidates** (`pagestate.py`):
   - In the per-element candidate loop (:205-236), after the existing
     four, append: `{"locatorType": "get_by_id", "arguments": {"id": id}}`
     when the element has an id; for links with a non-empty href,
     `{"locatorType": "locator", "arguments": {"selector": "a[href='<href>']"}}`
     with CSS attribute escaping (quote the value, escape embedded
     quotes). Extend the dedup key (:238-255) with
     `get_by_id:<id>` and `locator:<selector>` branches.
   - Entry `name` stays the element's accessible name (the picker's
     `n · role · name` display is unchanged; the candidate dict carries
     the handle).
   - No apply/validate changes (see Context).
   - Tests: add `tests/test_bc_pagestate.py` with a stub page whose
     `evaluate` returns a fixed element list (id + href + text + a
     duplicate-name pair) — assert the new candidates are present, deduped,
     and appended after the existing ones.
5. **Copilot locator visibility** (`ui/session.py`, D4):
   - In the Copilot view, when an element is selected, render its
     `locator` as a read-only mono label below the element select
     (formatted `n · get_by_role(role=link, name=Postfach)` — reuse the
     `_locator_text` formatting shape from `ui/recipes.py:207-218`) with a
     **Copy** button (`ui.run_javascript("navigator.clipboard.writeText(…)")`,
     notify on failure).
   - `test_bc_ui_session.py`: marker + copy-wiring test per the existing
     page patterns.
6. **Staleness / liveness notice** (`ui/recipes.py`, D5):
   - Run `waiting` + control socket alive: "Run is live — test the
     candidates against the current page before applying."
   - Run ended (or socket dead): "Candidates were scanned at <pause
     context timestamp>; the live page may have changed since — verify
     with a run before saving."
   - The pause context already carries `deadline_at` (the pause time);
     derive the label from it (no new field).
7. **Live candidate testing in the failure panel** (`ui/recipes.py`, D1):
   - When `repair_run` is `waiting` and `control_sock` is alive, each
     candidate row gains a **Test** button: one blocking
     `locator_test` request (worker thread, the `send_action` pattern from
     `ui/session.py:508-530` — import `ControlClient`/`ControlError` from
     `..control`), result rendered inline in the row: green
     `1 match, visible` / amber `N matches (ambiguous)` / red
     `0 matches` / grey `test failed: <error>`.
   - `test_bc_ui_recipes.py`: stubbed control client (the UI-test pattern
     in `test_bc_ui_session.py` for `control_client`).
8. **Docs + CHANGELOG**:
   - `openwiki code --update` (regenerates the stale protocol pages,
     healing the pre-existing v1 drift); verify v3 + `locator_test` land
     in `workflows/pause-repair.md` and
     `architecture/shared-interfaces.md`.
   - CHANGELOG bullet for the next release cycle (v0.7 is closed; per the
     deploy skill the bullet goes with the next changelog pass).
9. **Nuernberger mitigation (manual, user applies — D6)**:
    - Step 7 of `apps/recipes_playwright/recipe-pw__nuernberger.yaml`:
      replace the `get_by_role` prefix with
      `locator("a[href='/kunde/pages/postfach/postfach.html']")`, keep the
      `click`. The scan showed exactly one element with that href.
    - Re-run the nuernberger task once to confirm green.

10. **Recipe reload on resume** (`runner.py`) — close the 2026-12-05 gap
    so "repair the recipe, then resume" is true:
    - New helper `_reload_step(ctx, service_name, step_number)`:
      `config.resolve_recipe_path(ctx.task["recipe_file"],
      ctx.task["service"])` → `load_recipe(...)` (full validation) → find
      the service by `serviceName` → find the step by its `step` number.
      Returns the freshly parsed step dict, or `None` (warning log) when
      the file is missing/unreadable/invalid, the service block is gone,
      or the step number is absent. A failed reload must never abort or
      re-pause the run — the loop falls back to the in-memory step
      (today's behavior).
    - `_execute_step_with_pause(ctx, step, service_name)`: on a
      `step_failed` resume, `fresh = _reload_step(ctx, service_name,
      step.get("step", 0))`; if not None, rebind `step = fresh` before
      `continue` (the fresh attempt budget then applies to the repaired
      step). Pass `service_name` from the `_run_recipe` loop
      (`runner.py:2257`).
    - `_handle_download_with_pause(ctx, step, service_name)`: the same
      reload on a `download_failed` resume (`runner.py:2167-2168`); pass
      `service_name` from the loop (`runner.py:2260`).
    - Docstrings: the module header (`runner.py:13-14`, "a resume
      re-executes the step") and both function docstrings gain "after
      re-reading the recipe file, so a repair saved while paused is
      picked up".
    - No protocol change (v3 unchanged) and no UI change: the existing
      Use → Validate → Save → Resume flow now works end-to-end.
    - Tests (`tests/test_bc_runner.py`, the existing `_FakeCtx` +
      `mock.patch.object(runner, "pause_loop")` pattern):
      - `_reload_step`: a changed file → the new step dict; an invalid
        file / missing service / missing step number → None.
      - `_execute_step_with_pause`: failing step → pause (stub
        `pause_loop` returning "resume") → the recipe file is rewritten
        between pause and resume (side effect) → assert the second
        `_execute_step` call receives the reloaded dict; and a reload
        failure (invalid file) → the in-memory step is re-executed
        (fallback).
      - Update the existing `StepPauseWiringTests` call sites for the new
        `service_name` parameter.
    - CHANGELOG: extend the existing `[Unreleased] / Changed` repair
      bullet (task 8) with one sentence: a resume after a step or
      download failure re-reads the recipe file, so a locator repair
      saved while the run is paused is picked up by the resume instead of
      only the next run.

## Verification

- `apps/.venv/bin/python -m pytest tests/ -q` (full suite) and
  `ruff check .`.
- Manual (dev daemon): trigger a pause (next real pause, or a temporary
  broken step-7 name on nuernberger) → session page: selected-element
  locator visible + copyable; failure panel: probe line, liveness notice,
  Test buttons resolving live (the stale/broken candidate → red
  `0 matches`; the live-resolving candidate → green `1 match, visible`);
  apply the green candidate → Validate → Save → Resume → run passes step
  7.
- Manual (dev daemon), task 10: with a run paused on a failing step,
  repair the step in the editor → Validate → Save → **Resume**: the
  resume must re-execute the *repaired* step. A new pause with the *old*
  locator is the regression this closes (reproduced live on 2026-12-05,
  before the fix).

## Out of scope

- LLM-assisted recipe repair (standing user decision).
- Auto-generating `nth(N)` candidates: the probe count flags ambiguity
  (N>1) and the structural candidates resolve it without guessing which
  match the scan row corresponds to; `nth` stays a manual fine-tune
  (the recipe format already supports it).
- The trainer / manual-task-mode proposal path (unchanged).
- Changing the retry budget (3×) or the pause deadline.
- Recipe reload at other step boundaries (manual pauses, `wait_user`
  consumption, the plain next-step iteration of `_run_recipe`): only the
  two "repair the recipe, then resume" paths (`step_failed`,
  `download_failed`) re-read the file.
