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

| File | Role |
|---|---|
| `1796549434180-v07-publication-and-plan-closeout.md` | v0.7 publication cycle: introduce `roadmap/` (freenet + trainer plans parked), close out the two remaining open plans (recipe-repair, version chip), finalize the CHANGELOG, and run the v0.7 release through the deploy-skill stages to the GitHub mirror |

## Roadmap (on hold)

| File | Status |
|---|---|
| `roadmap/1795365759338-freenet-turnstile-gate.md` | Phase 1 done 2026-11-29 (widget resolved, CDP model is the blocker); next = Phase 2.1 nodriver probe |
| `roadmap/1796512198973-trainer-structural-candidates-review-hold.md` | Structural capture/trainer candidates + opt-in live review hold (protocol v4) — held pending review |

All other plans are archived: the recipe-repair locator-validation plan
and the version-chip plan (both delivered 2026-12-06, archived in the
v0.7 closeout), the closing drive (Phases 1–5 done 2026-12-03 —
4.2 kabeldeutschland + 4.1 buhl converted to the phased `login` method,
runs 57/58 + 59/60; datev/nuernberger/winsim stay legacy per user decision
2026-12-03), its remainder execution plan, the recipe-doctor plan, the
issue-27 commitments plan (all C1–C8 delivered), and the closeout-status
plan — see `completed/`.

