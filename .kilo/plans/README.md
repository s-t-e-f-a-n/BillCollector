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

No execution plans — the post-v0.7 triage plan was closed 2026-12-08 (all
five tasks done; archived in
`completed/1796565013382-post-v07-community-triage.md`). Its post-queue queue
— PR #73 before #51, then the Safety lane, the Recipe Library phase 1, and
the #52 archive-side consumer — runs as separate pr-review/implementation
sessions. Open reference:
`1796762729273-onboarding-coverage-ux-payers.md` (2026-12-08 decision note —
which post-queue items pay on Onboarding / Provider coverage / End-user UX;
recommended sequence: PR #73 → #51 → Recipe Library phase 1 re-plan; open
decisions: the post-#73/#51 re-plan choice and a possible new Onboarding lane).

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
`completed/1796565013382-post-v07-community-triage.md`).

Enforced read-only guarantee (roadmap entry, 2026-12-06): Safety &
non-interference lane per the value-scorecard decision rule (decision B1 of
`completed/1796580377488-post-v07-triage-reprioritization.md`) — enforced
read-only guarantee as a recipe-contract extension (control-word blocklist,
document allowlist, deny-by-default, repo-wide safety test); persona: end
users + self-hosters who hand over live financial logins; to be planned on
explicit re-plan after the queue (post-queue bullet in
`completed/1796565013382-post-v07-community-triage.md`, Task 3).

All other plans are archived: the post-v0.7 triage plan (closed 2026-12-08 —
notes inbox cleanup, roadmap refinements, the 9-PR community queue delivered
2026-12-06 → 2026-12-08, the #52 archive-receipt reply posted (comment
7529992262); post-queue: PR #73 before #51, Safety lane, Recipe Library
phase 1, #52 archive-side consumer), the v0.7 publication and plan closeout
plan (delivered 2026-12-06 — `roadmap/` reorg, the two remaining plans closed,
CHANGELOG finalization, and the v0.7 release through deploy-skill Stages
1–5 incl. the NAS deploy), the recipe-repair locator-validation plan and
the version-chip plan (both delivered 2026-12-06, archived in the v0.7
closeout), the competitor analysis + scorecard re-anchoring plan and its
recovery plan (both delivered 2026-12-06, work in `1ed914f`), the post-v0.7
triage re-prioritization plan (delivered 2026-12-06 — scorecard-based queue
re-order, Safety lane + Onboarding trade-off recorded, re-score cadence per D),
the PR #65 Freebox recipe review (delivered 2026-12-06 — recipe renamed
`freebox`, S5 green, closed without merge with the publication-routine close
comment; Gitea `10e3d1f7`, mirror `d192c7f7`), the PR #66 Fulli recipe review
(delivered 2026-12-06 — recipe applied byte-identical, S5 green, closed
without merge with the publication-routine close comment; Gitea `d94d3d76`,
mirror `a2b5ac3e`), the PR #67 CC Genevois recipe review (delivered
2026-12-06 — recipe applied byte-identical, S5 green, closed without merge
with the publication-routine close comment; Gitea `e9b89b06`, mirror
`4343f927`), the PR #72 NetCologne recipe review (delivered
2026-12-07 — recipe applied byte-identical, S5 green, closed without merge
with the publication-routine close comment; Gitea `d8d734d`, mirror
`a172f43`), the PR #60 Bourse Direct engine adapter review (delivered
2026-12-07 — selective 14-file application onto Gitea `dev`, S5 green incl.
the NAS deployment validation, closed without merge with the
publication-routine close comment; Gitea `d463b8f`/`4b5a766`/`95c4d57`,
mirror `0a94544`; issue #59 closed, #51 left open), the PR #68 ZIP PDF BOM
review (delivered 2026-12-08 — 3-hunk application onto Gitea `dev` +
maintainer-side CHANGELOG bullet, S5 green with the recorded deployment
skip, closed without merge with the publication-routine close comment;
Gitea `e0f5512`, mirror `75747bc`; issue #69 closed), the PR #71 ntfy
access token review (delivered 2026-12-08 — file-level application onto
Gitea `dev` (3 byte-identical files + README 3-way merge + manual CHANGELOG
bullet) with the F2/F3 maintainer-side additions, S5 green with the recorded
deployment-validation skip, closed without merge with the
publication-routine close comment; Gitea `143fee4`, mirror `1d42900`;
issue #70 closed), the PR #62 Dockerfile runtime security packages review
(delivered 2026-12-08 — the two-line apt-layer hunk applied manually onto
Gitea `dev` (the dev Dockerfile had diverged since the PR merge base) +
maintainer-side CHANGELOG Security entry, S5 green with full deployment
validation on the NAS (scratch build, context canary, in-image package
read-back PCRE `10.42-4ubuntu2.2`, runtime check incl. in-image regression),
closed without merge with the publication-routine close comment; Gitea
`4883704`, mirror `5e5769c`; issue #61 closed), the PR #64 noVNC assets
runtime review (delivered 2026-12-08 — selective 4-file application onto
Gitea `dev` (manual Dockerfile hunks post-#62, the PR test file with the F1
port adaptation 6098→6198, manual CHANGELOG merge, README noVNC paragraph;
the two stale v0.5 pin hunks skipped) with the 109 deleted fork-side
sanitization files skipped, S5 green with full deployment validation on the
NAS (scratch build, context canary, in-image asset read-back, in-image
runtime check incl. the new noVNC websocket/RFB check, in-image regression,
smoke run), closed without merge with the publication-routine close
comment; Gitea `add3153`, mirror `3a2094b`; issue #63 closed), the closing
drive
(Phases 1–5 done 2026-12-03 —
4.2 kabeldeutschland + 4.1 buhl converted to the phased `login` method,
runs 57/58 + 59/60; datev/nuernberger/winsim stay legacy per user decision
2026-12-03), its remainder execution plan, the recipe-doctor plan, the
issue-27 commitments plan (all C1–C8 delivered), and the closeout-status
plan — see `completed/`.

