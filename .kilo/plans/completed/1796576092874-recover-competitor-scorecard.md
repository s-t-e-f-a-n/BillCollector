# Plan: recover interrupted competitor-analysis + scorecard re-anchoring

## Situation (verified 2026-12-06)

The previous session (`ses_db3de2a56ffe1R8rF9ywm7Je2D`, "Competitor Scorecard
Analysis Plan") was interrupted **after writing its implementation plan but
before executing anything**:

| Artifact | State |
|---|---|
| Spec plan `.kilo/plans/completed/1796573615529-competitor-analysis-scorecard.md` | exists, implementation-ready, **untracked** (needs committing per project convention) |
| `.private/competitor-analysis.md` (Deliverable 1) | **not created** |
| Scorecard Edits A–D in the triage plan (Deliverable 2) | **not applied** — scorecard still shows old comparables + scores 35/45/60/70/75/80/85 |
| Plans README Active line | not added |
| Commit + push | not done |

**Spec:** execute `.kilo/plans/completed/1796573615529-competitor-analysis-scorecard.md`
as written. All four of its `oldString`s were re-verified against the current
working tree on 2026-12-06 and match verbatim:

- Edit A — insert after the `| Foundation | ... |` row of the "Value
  categories" table (line 85).
- Edit B — comparables anchor, lines 89–94.
- Edit C — scorecard rows lines 98–104 (35/45/60/70/75/80/85); new Safety row
  goes after the `| Reliability | 85 | ... |` row (line 104).
- Edit D — first Invest bullet, lines 107–110.

**Context the spec predates:** the working tree already carries **uncommitted
changes in the same triage-plan file** from the earlier benefit-category / #52
sessions (the "Status (updated 2026-12-06)" section, decision D5, the "Value
categories" table, the "Value scorecard" section, and the queue-table Value
column). The spec's edits build directly on top of those uncommitted lines
(Edit A targets the uncommitted value-categories table; B/C/D target the
uncommitted scorecard).

## Tasks

1. **Commit the pre-existing uncommitted triage-plan changes first** (separate
   logical doc commit, e.g. `doc: plans — post-v0.7 triage: value categories +
   v0.7 scorecard, status update`). Suggested via the dev-commits skill with
   per-item user confirmation; push to `origin/dev`. This keeps the
   competitor-analysis commit's diff scoped to its own work.
2. **Create `.private/competitor-analysis.md`** with the exact content of
   Deliverable 1 of the spec (the fenced markdown block, lines 29–245).
   `.private` is in the `STRIP` list of `.private/sync_github.sh` — the file
   stays off the GitHub mirror.
3. **Apply Edits A–D** to
   `.kilo/plans/completed/1796565013382-post-v07-community-triage.md`, exactly as
   specified in the spec (verify each `oldString` match immediately before
   replacing). Do not touch the status rows, queue table, or #52 draft
   section.
4. **Housekeeping:** add the spec plan to the **Active** section of
   `.kilo/plans/README.md` (note: competitor analysis + scorecard
   re-anchoring; adds Safety gap). Leave the stale "Tasks 1–2 running
   2026-12-06" line alone — the triage plan defers its refresh to its own
   closeout.
5. **Commit + push** the remaining work (new `.private` file, triage-plan
   edits A–D, README line, and the spec plan file itself, which is currently
   untracked) via the dev-commits skill, push to `origin/dev`.

## Validation

Per the spec's Validation section:

- `.private/competitor-analysis.md` exists and renders; its §5/§6 referenced
  paths resolve (triage plan path, `doc/RECIPE_METHODS.md`).
- Triage plan: value-categories table has **8** rows; scorecard table has
  **8** rows with scores 30 / 40 / 55 / 70 / 75 / 80 / 85 / 25 (Onboarding /
  Provider coverage / End-user UX / Recipe-UX / Foundation / Security /
  Reliability / Safety).
- Comparables anchor names the competitor set and reclassifies Paperless-ngx
  as downstream DMS; Focus reading names Safety (25) as the third Invest gap.
- No task-status rows, queue table, or #52 draft section changed.
- After step 5, `git status` is clean; `git log` shows the two doc commits;
  `origin/dev` is up to date.

## Out of scope

- Implementing the read-only guarantee in BC (control-word blocklist /
  document allowlist / repo-wide safety test) — separate recipe-contract lane.
- Refreshing the triage plan's stale plans-README status line (its closeout).
- The triage plan's pending Task 3 (queue, 0/9) and Task 4 (#52 draft
  review/posting).
