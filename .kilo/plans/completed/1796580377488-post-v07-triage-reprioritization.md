# Plan: post-v0.7 triage — scorecard-based adaptations & re-prioritization

## Context

The remaining plan is `.kilo/plans/completed/1796565013382-post-v07-community-triage.md`:
Tasks 1/2/5 done; Task 3 (GitHub queue, 9 PRs) at 0/9; Task 4 (issue #52 reply
draft) awaiting user review. The new `value-scorecard` skill
(`.kilo/skills/value-scorecard/SKILL.md`) and its standing artifact
(`.kilo/value-scorecard.md`, v0.7 snapshot 2026-12-06) now define the tagging,
re-scoring, and next-work decision rule. This plan applies that rule to the
remaining items and proposes doc-only adaptations to the triage plan.

Queue re-verified 2026-12-06: all 9 PRs open, head SHAs unchanged, no new PRs
or issues.

## Scorecard input (v0.7 snapshot)

| Category | Score | Position | Feasible lane |
|---|---|---|---|
| Safety & non-interference | 25 | lag | none — "actionable as a recipe-contract extension" |
| Onboarding new users | 30 | lag | none (paperpull phases 1/4 out of scope) |
| Provider coverage | 40 | lag | queue recipes #65/#66/#67/#72; #51 after #60; Recipe Library (roadmap) |
| End-user UX | 55 | mid | — |
| Recipe contributor UX | 70 | lead | trainer plan (parked) |
| Foundation | 75 | lead | #60 (unblocks #51 → coverage) |
| Security & hardening | 80 | lead | #71/#62/#64 |
| Reliability | 85 | lead | #68; #52 archive consumer (gated) |

Decision rule (skill): rank by **gap-to-parity × persona weight ÷ effort/risk**;
lead categories (70+) are pursued only to unblock a lag; a lagging category with
no lane must be surfaced — close the lane, or record the gap as an accepted
trade-off in writing.

## Proposed adaptations — decisions for the user

**A. Queue re-order (supersedes D4 "quick wins → recipes → Bourse engine") —
recommended.** The four recipe PRs sit in the coverage lag (gap 10) with the
smallest effort/risk in the queue; #60 is the only lead item with an unblock
justification (#51 → coverage); the four quick wins shore up leads (no unblock)
→ they rank last. The queue completes either way; the re-order only changes
which benefit lands first (flowcool's quick wins would wait ~4 sessions instead
of 0).

New order (one pr-review session each; base/head re-checked at session start):

| Pos | PR | Value | Why this position |
|---|---|---|---|
| 1–3 | #65 Freebox, #66 Fulli, #67 CC Genevois (any internal order) | Provider coverage | lag category, smallest effort, lowest risk |
| 4 | #72 NetCologne (andywcgn) | Provider coverage | same category; stale-head selective integration + new-contributor close comment = higher risk, after the flowcool recipes |
| 5 | #60 Bourse engine boundary | Foundation (unblocks #51 → coverage) | largest review; unblock justifies a lead-category item; after the recipe wins |
| 6 | #68 ZIP PDF BOM | Reliability | real bug fix, smallest quick win |
| 7 | #71 ntfy access token | Security & hardening | lead, no unblock |
| 8 | #62 Ubuntu security packages | Security & hardening | lead, build-only; packages age over time (hence before #64) |
| 9 | #64 noVNC slimming | Security & hardening | lead, no unblock |

Alternative: keep D4 as-is — zero functional difference, same session count.

**B. Safety (25) — largest actionable gap, no lane — recommended: open the
lane.** Per the skill, a lag without a lane is surfaced explicitly:
- **B1 (recommended):** add a roadmap entry + post-queue bullet for the
  "enforced read-only guarantee as a recipe-contract extension" (control-word
  blocklist, document allowlist, deny-by-default, repo-wide safety test), value
  tag Safety & non-interference (persona: end users + self-hosters who hand
  over live financial logins), to be planned on explicit re-plan after the
  queue. Gap 25 × user-visible weight ÷ medium effort ranks it above Recipe
  Library phase 1 (gap 10).
- **B2:** record an accepted trade-off in writing, revisit later.

**C. Onboarding (30) — no feasible lane — recommended: record the accepted
trade-off in writing** (paperpull phases 1/4 stay out of scope; the Recipe
Library's provider discovery mitigates partially); revisit at the next
re-score. (Alternative: propose a small onboarding lane — new scope, not
recommended now.)

**D. Re-score cadence** — re-score after the recipe sub-batch (evidence: the
four merged recipe PRs → coverage) and after the full queue + #51 (all
categories), instead of once at batch end; doc-only, evidence-cited, snapshot
demoted per the existing rule. (Minimum-compliant alternative: one re-score at
queue end.)

## Prioritized remaining sequence

1. Task 4: user review → post the #52 draft (independent, unchanged).
2. Queue (per A): #65/#66/#67 → #72 → re-score (D) → #60 → #68 → #71 → #62 →
   #64 → re-score (D).
3. Post-queue: #51 Bourse recipe (after #60) → Safety lane plan (B1) → Recipe
   Library phase 1 (roadmap re-plan) → #52 archive consumer (after the Task 4
   agreement).
4. Unchanged: Freenet Turnstile (parked; Phase 2.1 nodriver probe stays the
   next step), trainer plan (parked), paperpull note, notes.txt.

## Tasks (doc-only, after user confirms A–D)

1. `1796565013382-post-v07-community-triage.md`:
   - Task 3: re-order the queue table per A; add the note "queue
     re-prioritized per the value-scorecard skill's decision rule
     (2026-12-06); supersedes D4".
   - Next-actions line: first queue session becomes PR #65.
   - Post-queue list: insert the Safety lane bullet (B1) in the priority order
     above; keep the #51/#52 gates.
   - Add the Onboarding trade-off note (C) under the Value scorecard section.
   - Re-scoring line: per D.
2. `.kilo/value-scorecard.md`: Onboarding focus-reading line → dated accepted
   trade-off (C); Safety focus-reading line → lane status per B1/B2. No score
   or evidence changes (evidence-gated).
3. `.kilo/plans/README.md`: add the Safety roadmap entry (B1); refresh the
   Active line (housekeeping already scheduled in the triage plan — do it here
   so it is not stale when the re-order lands).
4. Commit doc-only via the dev-commits flow; push to `origin/dev`.

## Validation

- Triage plan's queue order matches the prioritized sequence; all
  cross-references resolve (no dangling `.kilo/plans/...` paths).
- Scorecard: no score/evidence changes from this plan (the next re-score
  follows D); trade-off/lane lines are dated and cite the decision.
- README Active/Roadmap sections consistent with the triage plan's status.

## Out of scope

- The pr-review sessions themselves (the triage plan stays the execution
  queue).
- Any score changes (evidence-gated; next re-score per D).
- Unparking the Freenet Turnstile or the trainer plan.
- Vocabulary extensions — none needed; every remaining item fits the existing
  8 categories.
- Implementing the Safety contract extension or the Recipe Library (explicit
  re-plans, each its own plan).
