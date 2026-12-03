# Closing Drive — Phase 4/5 execution plan (the remainder)

> Scope: execute the open remainder of the Closing Drive
> (`.kilo/plans/completed/1795257347341-close-open-plans.md`): Phase 4 (portal batch:
> doctor remainder + C7) and Phase 5 (close the doctor + issue-27 plans and
> the drive). Phases 1–3 are closed (2026-11-21). Verified 2026-11-29.

## Resolved decisions (user, 2026-11-29)

1. **Freenet is excluded from the C7 conversion** (mirrors the 1und1
   exclusion): freenet is green via the manual pilot (run 157, 2026-11-29,
   11 PDFs) and stays manual (2026-11-28 decision). Its conversion is
   deferred to the Turnstile Phase 2 outcome: zero-human path wins → the task
   switches to auto, gets a real recipe, and is converted then; manual
   accepted → the recipe stays unused and the conversion drops. **Phase 5
   binding condition (updated):** five services converted + validated
   (buhl, datev, nuernberger, winsim, kabeldeutschland) + freenet
   green-via-pilot (documented) + 1und1 inactive (documented).
2. **kabeldeutschland keeps the drive's original Option D path**: codegen
   helper with one manual login, full post-login recording, mechanical YAML
   translation. Fallback: a manual task session only if the portal presents a
   bot challenge.

## Verified state (2026-11-29)

- All **7 provider recipes are still legacy login** (no phased `login`
  method in any `apps/recipes_playwright/recipe-pw__*.yaml`) — C7 has not
  started.
- issue-27 plan: C1–C6 + C8 delivered; only C7 remains; "Plan stays Active
  until C7 is delivered."
- Doctor plan: 4/7 green (buhl, datev, nuernberger, winsim); freenet
  per-service DoD met via the manual pilot; kabeldeutschland not started
  (portal moved to vodafone.de/meinvodafone, old recipe invalid); 1und1
  inactive (disabled in dev DB + NAS).
- Dashboard Login column shows lock state only (`dashboard.py:340-342`:
  `login_locked` / `login_pending_run_id` → available/pending/blocked); the
  protected-vs-legacy label is **not implemented**.
- Manual mode is delivered and closed (R4.1, commit `18ad267`); NAS
  production runs `114f8a8` (R2.4); the v0.7 tag/release is deferred
  (deploy-skill gate, user decision).
- Anchors for the C7 conversions: `doc/SAFE_LOGIN.md`,
  `doc/RECIPE_METHODS.md`, `tests/test_bc_login.py`.

## Phase 4 steps

### 4.0 — Batch first actions (dev-side, no portal needed; own sessions)

1. Re-verify the doctor loop's assumptions against the current tree: doctor
   CLI contract, pause-context shape, `save_recipe` gate (the engine moved
   on main since 2026-10-25: C4/C8 result semantics, PR #57 incremental
   keys, PR #58 bounded ZIP unpack). Only the doctor actually needs this —
   the C7 conversions do not use the doctor.
2. **C7 dashboard label**: the Login column distinguishes protected
   (recipe uses the phased `login` method) vs. legacy login recipes — the
   "available" label must not be mistaken for a verified login/session
   state. UI + tests; commit per the dev-commits skill. Independent of the
   windows; may land any time before Phase 5.

### 4.1 — Windows: buhl, datev, nuernberger, winsim (one provider per session)

Per provider, in one live portal window:

1. **Convert** the recipe's login portion to the phased `login` method per
   `doc/SAFE_LOGIN.md`, with appropriate MFA phases; preserve existing
   session, optional-TOTP and timeout behavior. The recipe file is written
   only through `validate_recipe`/`save_recipe` — a failed conversion leaves
   the working legacy recipe in place.
2. **Synthetic tests**: no-resubmit and persistent-budget behavior for the
   converted login (extend `tests/test_bc_login.py` or add per-service
   tests); `ruff check` + full pytest green.
3. **Real-provider validation**: valid final-session proof in the same
   window, then a post-conversion successful run (PDF in Downloads).
4. Commit (dev-commits) and record the conversion in the issue-27 plan's C7
   section (date, commits, evidence).

Order is free; the four are independent. Portal drift → re-capture per
window; never reuse stale pause contexts.

### 4.2 — kabeldeutschland (long pole; one or more sessions)

1. **Codegen against the live portal**: `helpers/BillCollectorCreateRecipe_pw.py`,
   manual login once in the codegen browser; the whole post-login invoice
   flow must be re-recorded inside MeinVodafone. The old recipe is invalid
   (the portal moved) — the doctor is expected to answer `fix_type: none`;
   do not force a step edit.
2. **Mechanical YAML translation** (the `-t` translator; keep
   `{{USERNAME}}/{{PASSWORD}}/{{OTP}}` verbatim; optionally feed the
   recorded Python to the LLM for locator quality / `expect_download`
   wrapping / `graceful` banner steps).
3. **Validation gate → Run-now verification** (green: run completes, PDF in
   Downloads).
4. **C7 conversion + real-provider final-session proof** in the same window
   (step shape as 4.1).
5. Fallback: if the portal presents a bot challenge, switch to a manual task
   session (manual task, noVNC login, Start capture, trainer proposal,
   review + save); the C7 conversion then applies only to what is
   convertible — record the outcome and revisit at Phase 5.

### 4.3 — Freenet (no execution work)

No window needed. At Phase 5, document the exclusion (decision 1) in both
the doctor plan and the issue-27 plan.

### Phase 4 progress

- 2026-11-29 — **4.0.1 doctor re-verification**: done. CLI contract
  (exit codes 0=fix / 1=no-fix / 2=usage-LLM / 3=load-error), the pause-
  context shape (`step` dict + `step_number`) and the `save_recipe`
  validate-then-atomic-write gate all hold against the current tree
  (read-only verification; no doctor changes needed).
- 2026-11-29 — **4.0.2 C7 dashboard label**: code + tests + docs done.
  The Login column reports the effective recipe's login-method kind
  (`protected` when the phased `login` method is used, `legacy`
  otherwise); `blocked` / `pending` keep their budget-state meaning and
  take priority. UI tests pin protected/legacy + the budget-state
  precedence; unit tests pin the display-side predicate (tolerant of
  malformed documents) and the kind reader (degrades to `legacy`).
  `ruff check` clean; targeted suites green; full suite green
  (1043 passed, 10 skipped, 142 subtests).
  Docs: README Login-column line + CHANGELOG `[Unreleased]` Changed
  entry.
- 2026-12-03 — **4.2 kabeldeutschland**: done (Option D re-authoring via
  the web-path sparring window): runs 57/58 SUCCESS (PDF in Downloads),
  phased `login`, `protected` label; commits `2b8975b`..`b030cd8` + recipe
  fix `6d19475`.
- 2026-12-03 — **4.1 buhl**: done (live window): legacy baseline run 59
  SUCCESS (PDF in Downloads); single-phase `login` conversion (E-Mail-
  Adresse/Passwort fills as preparations, Anmelden click as submit,
  success marker the post-login `Abmelden` logout link — live-verified);
  post-conversion run 60 SUCCESS (PDF, sha256 identical to the baseline's);
  synthetic no-resubmit + persistent-budget tests (`tests/test_bc_login.py`)
  + doctor tests pinned hermetic (`tests/test_bc_doctor.py`); full suite +
  `ruff check` green; commits `27bef04` + `ffefb20`.
- 2026-12-03 — **4.1 remainder dropped (user decision)**: datev,
  nuernberger, winsim stay on the legacy login — no protected conversion.
  Phase 4 is complete; Phase 5 proceeds.

## Phase 5 — close (only after 4.1 + 4.2 done; one doc-only commit)

**Executed 2026-12-03** (with the reduced 4.1 scope per the user
decision): the doctor plan, this remainder plan, the drive, and the
closeout-status plan moved to `completed/`; the issue-27 plan moved to
`completed/` with all commitments delivered; the README active table now
lists only the freenet Turnstile plan; the cross-reference `grep` pass
over root + `completed/` gave every reference to the five moved plan IDs
the `completed/` prefix. Step 5 (the optional deploy-skill release gate)
stays a user decision.

1. **Doctor plan**: commit any remaining recipe fixes (dev-commits) first;
   update Status (five auto-green + freenet green-via-pilot + 1und1
   inactive), move to `completed/`.
2. **issue-27 plan**: update C7 Status (date, per-service commits),
   Status → all commitments delivered, move to `completed/`.
3. **The drive itself**: add the final status note, move to `completed/`.
4. **README**: drop the three active rows; refresh the drive's cross-
   references; `grep` pass over `.kilo/plans/` (root **and** `completed/`)
   for the three moved plan IDs — every reference gains the `completed/`
   prefix. Doc-only commit + push.
5. **Optional user gate (deploy skill)**: release cycle carrying the recipe
   + login-method changes — promote `dev` → Gitea `main`, GitHub mirror,
   tag v0.7 + release notes (CHANGELOG `[Unreleased]` finalizes at tag time,
   incl. the manual-mode + UI entries), NAS production deploy of the new
   tip. User decides; the plans close regardless.

## Progress recording

As each window completes, append a dated one-line status to the drive
file's Phase 4 section (date, provider, conversion + validation evidence).
The drive file is a versioned plan artifact — commit its updates doc-only
per the dev-commits skill.

## Risks

- **Portal drift between windows** → per-window re-capture; triage captures
  are forensic reference only.
- **C7 conversion risk** → the `validate_recipe`/`save_recipe` gate keeps
  the legacy recipe on failure; convert one provider per window and re-run
  before the next.
- **kabeldeutschland overrun** → the other services' conversions land
  independently; the plans close only when 4.1 + 4.2 are all done (updated
  condition, decision 1).
- **No LLM endpoint** → the canned-reply path keeps any doctor mechanics
  testable.
- Phase 4 consumes **no challenge budget** (no Turnstile probes) — that
  stays with Track 1's own plan.

## Out of scope

- Turnstile Phase 2.1 (nodriver probe) — Track 1, its own plan; its outcome
  only affects the deferred freenet conversion.
- The v0.7 tag/release decision — deploy-skill gates, user decision.
- Stage 2 (Option C in-daemon copilot) — separate plan.
- Any manual-mode rework — delivered and closed (R4.1, `18ad267`).

## Validation

- Per window: green run (PDF in Downloads) + recipe through the validation
  gate + `ruff check apps tests` + full pytest green before the commit.
- 4.0 label: UI tests covering the protected vs. legacy distinction.
- Phase 5: `grep` pass confirms no dangling (unprefixed) references to the
  three moved plans; README active table contains exactly the remaining
  open plans; tree clean after the doc-only commit + push.
