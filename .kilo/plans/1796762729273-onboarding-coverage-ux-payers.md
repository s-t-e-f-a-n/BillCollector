# Plan: which existing items pay on Onboarding / Provider coverage / End-user UX

Decision note (docs-only, no code). Question: which existing plan / roadmap
items pay on the three target categories — Onboarding new users (30, lag),
Provider coverage (45, lag), End-user UX (55, mid) — per the post-queue
scorecard snapshot (2026-12-08, `.kilo/value-scorecard.md`)?

## Existing items that pay

| Item | Status | Recorded value tag | Pays on (target categories) |
|---|---|---|---|
| PR #73 "Accept optional transitions in protected login" (flowcool) | post-queue queue item — next, before #51; triaged 2026-12-08; verified open (head `c3d6259`, base `3a2094b`, real contribution `runner.py` +44/−14 + `tests/test_bc_login.py` +51) | Reliability + Provider coverage | **Provider coverage** — enabler: #51's catalog candidate reproduces both login-transition failures on public main |
| Issue/PR #51 Bourse Direct provider recipe | post-queue queue item, after #60 (landed 2026-12-07) and after #73; verified open (updated 2026-12-08 08:07, same minute #73 opened) | Provider coverage | **Provider coverage** — +1 recipe → 12 validated; first end-user-facing consumer of the #60 engine; re-qualification runs against the post-#73 engine |
| Community Recipe Library, phase 1 (official `billcollector-recipes` repo + `index.json` + in-app catalog) | roadmap entry (2026-12-06); planned on explicit re-plan | End-user UX + Recipe contributor UX (triage decision D2) | **End-user UX** — in-app catalog: non-technical users discover and use recipes without code. **Provider coverage** — the scorecard's next increment after #51 ("no discovery mechanism yet"). **Onboarding** — partial mitigation via provider discovery (recorded trade-off) |
| Freenet Turnstile gate (`roadmap/1795365759338-freenet-turnstile-gate.md`) | roadmap, parked; Phase 1 done 2026-11-29 (widget resolves without CDP); next = Phase 2.1 nodriver probe | Provider coverage (Freenet end users) | **Provider coverage** — single provider; outcome uncertain (nodriver is a hypothesis test from secondary-source benchmark evidence) |

Non-payers on the three targets (context only): Safety lane (Safety &
non-interference), #52 archive-side consumer (Reliability; gated on flowcool's
agreement, posted 2026-12-08), trainer structural candidates (Recipe
contributor UX).

## Gap — Onboarding has no existing payer

No existing plan or roadmap item pays on Onboarding (30) directly. Recorded
2026-12-06 as an **accepted trade-off** (re-prioritization decision C):
paperpull phases 1/4 (installer, wizard, health checks) stay out of scope; the
Recipe Library's provider discovery mitigates partially; "revisit at the next
re-score." If Onboarding must move, a **new lane has to be opened** — that is
a user-gated decision, not an existing item to pick up.

## Recommended sequence (scorecard decision rule: gap × persona weight ÷ effort/risk; only feasible lanes count)

1. **PR #73** — already the next queued item; smallest effort; unblocks #51.
   Starts with the pr-review session "review PR #73" (S1). No re-planning
   needed.
2. **PR #51 Bourse Direct recipe** — coverage 45 → +1 recipe (12 validated);
   re-qualified against the post-#73 engine.
3. **Re-plan Recipe Library phase 1** — the only existing item paying on
   **End-user UX**, the scaling answer for **Provider coverage** (discovery
   mechanism), and the only partial mitigation for **Onboarding**. Higher
   effort; requires explicit re-plan per the roadmap rule (roadmap entry in
   `.kilo/plans/README.md`, direction per triage decision D2: phased 1 → 2 → 3).
4. Optional: **Freenet Phase 2.1 nodriver probe** — single provider,
   uncertain; pick up only if Freenet specifically matters.

## Open decisions

- Which re-plan comes after #73/#51: Recipe Library phase 1 (recommended —
  the only item touching End-user UX and the only Onboarding mitigation) vs
  Freenet Phase 2.1 (coverage only, uncertain).
- Whether to open a new Onboarding lane (revisit the accepted trade-off) —
  only if Onboarding is a hard priority; no existing item covers it.

## Validation / follow-up

- After the #51 delivery: the coverage increment re-score is already
  scheduled by the scorecard re-scoring rules ("after the #51 delivery").
- If this note is kept, it is a docs-only change: commit via the dev-commits
  flow with the work it follows (value-scorecard re-scoring rules).
