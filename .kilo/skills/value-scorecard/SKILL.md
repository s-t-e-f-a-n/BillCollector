---
name: value-scorecard
description: Value scoring for BillCollector development decisions. Use when a new extension (queue item, roadmap item, lane, PR) needs a value category tag, when re-scoring the value scorecard after a queue batch or release, or when deciding what to work on next to maximize end-user/community benefit. Maintains .kilo/value-scorecard.md.
---

# BillCollector Value Scorecard (tagging + re-scoring)

Apply the value scorecard to development decisions so effort goes where the
end-user/community benefit is greatest. The scorecard data lives in
`.kilo/value-scorecard.md` (standing artifact); this skill is the procedure.

## When to use

- A new extension (queue item, roadmap item, new lane, PR under review) needs
  a value category tag.
- A queue batch landed, a release shipped, or the comparable set changed →
  re-score.
- The question "what do we work on next / how do we prioritize?"

## Inputs

- `.kilo/value-scorecard.md` — scale, comparables anchor, the 8-category
  vocabulary (category + persona), current scores + focus reading.
- `.private/competitor-analysis.md` — the comparable set behind the anchor
  (local-only; never published to the GitHub mirror).
- The evidence for the work being scored (commits, PRs, releases).

## Tag (per new extension)

1. Assign exactly one primary value category from the fixed vocabulary in the
   scorecard, with its persona.
2. Record the tag where the work is planned (triage queue table, roadmap
   entry, plan task) — alongside the other metadata.
3. If no category fits, stop: a vocabulary extension is a user-gated decision
   (precedent: Safety & non-interference, added 2026-12-06 via the confirmed
   "Full proposal"). Propose the new category + persona + rationale and wait
   for confirmation before using it.

## Re-score (per queue batch / release / comparable change)

1. For each of the 8 categories ask: did the evidence change? (a queue item
   landed, a feature shipped, a gap closed or widened, a competitor moved.)
2. Change a score only when its evidence changed. The Evidence cell must cite
   the commit/PR/release that moved it. Keep the scale anchors (0 = absent ·
   50 = parity with the best practical alternative · 100 = clearly ahead).
3. If the comparable set itself changed (a competitor shipped or appeared),
   re-verify the anchor against `.private/competitor-analysis.md` first.
   Re-anchoring the comparables is user-gated.
4. Update the focus reading (Invest / Keep / Caveat) to match the new table.
5. Commit doc-only (with the work it follows, or a separate doc commit via the
   dev-commits flow), push to `origin/dev`.

## Decision rule (what to work on next)

Goal: maximum end-user/community benefit per unit of effort. Rank candidate
extensions by **gap-to-parity × persona weight ÷ effort/risk**, where:

- Persona weight: categories whose user-visible benefit lands in the work
  itself (Onboarding, Provider coverage, End-user UX, Safety, Recipe
  contributor UX, Security, Reliability) outweigh categories whose benefit
  lands only with follow-up work (Foundation).
- Only categories with a feasible lane count (a ready queue item, a planned
  roadmap step, or a defined lane).
- A lagging category with no lane is not a work item yet: surface "no lane"
  explicitly — propose closing the lane, or record the gap as an accepted
  trade-off in writing.
- Lead categories (70+) are pursued only to unblock a lagging category
  (precedent: #60 Foundation enables #51 → Provider coverage).

## Output

- The tagged extension (category + persona) written into its planning record.
- The re-scored table + focus reading in `.kilo/value-scorecard.md`, with
  cited evidence.
- One-line recommendation: the next work item and the category/persona it
  serves.

## Gates

- Vocabulary extension: user-gated.
- Comparables re-anchoring: user-gated.
- Score updates within the existing anchor: doc-only, no gate (commit per the
  Re-score step).
