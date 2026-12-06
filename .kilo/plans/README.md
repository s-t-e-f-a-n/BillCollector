# Kilo plan files

Layout (since 2026-10-11):

- **Root** (this directory): active plans — current execution plans and open
  references.
- **`completed/`**: delivered, done, superseded, or consumed plans — retained for
  the record, not for execution.
- **`roadmap/`**: on-hold plans — parked, not in the current release scope,
  picked up by explicit re-plan.

Rule: when a plan is fully delivered (or superseded/consumed), move it to
`completed/` and update its cross-references. References use `.kilo/plans/...`
paths, so a moved file gains the `completed/` prefix.

## Active

- `1796565013382-post-v07-community-triage.md` — post-v0.7 triage (notes
  inbox, community PR/issue queue, roadmap refinements); Tasks 1–2 running
  2026-12-06, the GitHub queue (Task 3) executes one pr-review session per
  PR.
- `1796573615529-competitor-analysis-scorecard.md` — competitor analysis +
  scorecard re-anchoring: adds the Safety & non-interference value category
  (BC lag, 25), re-anchors comparables to the real competitor set (full
  analysis in `.private/competitor-analysis.md`); re-scores Onboarding 30 /
  Provider coverage 40 / End-user UX 55.

## Roadmap (on hold)

| File | Status |
|---|---|
| `roadmap/1795365759338-freenet-turnstile-gate.md` | Phase 1 done 2026-11-29 (widget resolved, CDP model is the blocker); next = Phase 2.1 nodriver probe |
| `roadmap/1796512198973-trainer-structural-candidates-review-hold.md` | Structural capture/trainer candidates + opt-in live review hold (protocol v4) — held; ladder extended with filter/first disambiguation rung (2026-12-06) |

Community Recipe Library (roadmap entry, 2026-12-06): direction recorded per
the post-v0.7 triage (D2) — phased variant 1 → 2 → 3 (official
`billcollector-recipes` repo + `index.json` → in-app catalog + multi-repo →
export-as-template); phase 1 = official repo + `index.json` + in-app
catalog, to be planned on explicit re-plan. Source: the former
`.private/notes.txt` section of 2026-12-04 (consumed by
`1796565013382-post-v07-community-triage.md`).

All other plans are archived: the v0.7 publication and plan closeout plan
(delivered 2026-12-06 — `roadmap/` reorg, the two remaining plans closed,
CHANGELOG finalization, and the v0.7 release through deploy-skill Stages
1–5 incl. the NAS deploy), the recipe-repair locator-validation plan and
the version-chip plan (both delivered 2026-12-06, archived in the v0.7
closeout), the closing drive (Phases 1–5 done 2026-12-03 —
4.2 kabeldeutschland + 4.1 buhl converted to the phased `login` method,
runs 57/58 + 59/60; datev/nuernberger/winsim stay legacy per user decision
2026-12-03), its remainder execution plan, the recipe-doctor plan, the
issue-27 commitments plan (all C1–C8 delivered), and the closeout-status
plan — see `completed/`.

