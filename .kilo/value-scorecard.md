# BillCollector value scorecard

Standing, versioned artifact: the current value scorecard for BillCollector
development decisions. Established in
`.kilo/plans/completed/1796565013382-post-v07-community-triage.md`
(decision D5, 2026-12-06); migrated here 2026-12-06 so the scorecard survives
the plan's closeout/archive. Maintained per the `value-scorecard` skill.

## Scale

Relative anchor (user-confirmed 2026-12-06): 0 = absent · 50 = parity with the
best practical alternative · 100 = clearly ahead of all comparable tools.
Comparables (full analysis in `.private/competitor-analysis.md`):
PaperPull (OSS, 101 providers, interactive-login CDP attach, read-only-by-
construction, spreadsheets; US + DE), papermill (OSS, 2 DE telco portals,
CLI→Paperless, OS-keyring creds), paperless-bank (OSS, Comdirect bank-API→
Paperless, TAN handling), single-portal scripts (vodafone-billing-downloader,
oebd, nicor-bills), GetMyInvoices (cloud SaaS, ~10k EU portals, creds stored
server-side), DocGenie (cloud SaaS, multi-institution), enterprise RPA (UiPath
/ Power Automate / Automation Anywhere / Blue Prism). Paperless-ngx is the
downstream DMS, not a collector comparable. No comparable combines scheduled
unattended login + local-first + human-in-the-loop + declarative recipes +
Paperless delivery.

## Value categories

Fixed vocabulary for the value tags (each entry = value dimension + primary
persona):

| Value category | Pays off on |
|---|---|
| End-user UX | non-technical users: day-to-day use is easier/clearer |
| Onboarding new users | non-technical adopters: the path from zero to first successful collection (install, first task, first run) |
| Provider coverage | end users of that specific portal/provider |
| Reliability | self-hosters running unattended: correctness, bug fixes, verifiable delivery |
| Security & hardening | security enthusiasts: authenticated channels, patched and lean image |
| Recipe contributor UX | community authors: writing and sharing recipes gets easier |
| Foundation | maintainers + future work: enabling architecture; the user-visible benefit lands with the follow-up work |
| Safety & non-interference | end users + self-hosters who hand over live financial logins: assurance the tool never pays, transfers, deletes, or changes a setting |

## Scores — current: post-queue snapshot (2026-12-08)

Queue batch complete (post-v0.7 triage plan Task 3, 9/9 delivered
2026-12-06 → 2026-12-08; plan closed 2026-12-08). Per decision D's re-score
cadence: the recipe-sub-batch and full-queue re-scores collapsed into this
single batch-end re-score (the full queue landed 2026-12-08 before the
sub-batch re-score ran); the #51 coverage increment lands with the #51
delivery. Each delta cites the plan responsible for the improvement.

| Value category | Score | Δ | Evidence (post-queue 2026-12-08) | Responsible plan | Position |
|---|---|---|---|---|---|
| Onboarding new users | 30 | — | no evidence change (no onboarding work in the queue) | — | **lag** — accepted trade-off stands; revisit at the next re-score |
| Provider coverage | 45 | **+5** | 11 validated recipes (7 at v0.7 + Freebox, Fulli, CC Genevois, NetCologne); #51 Bourse Direct pending (→12); no discovery mechanism yet | queue Task 3: `completed/1796583510898` (PR65), `completed/1796589116329` (PR66), `completed/1796594442419` (PR67), `completed/1796599019358` (PR72) | **lag** — next increments: #51, then the Recipe Library |
| End-user UX | 55 | — | no evidence change | — | mid |
| Recipe contributor UX | 70 | — | no evidence change (trainer rung + Recipe Library still parked/roadmap) | — | **lead** |
| Foundation | 80 | **+5** | engine adapter boundary delivered: fixed trusted catalog path, literal `CHAINS` parsing, C3-surface validation, reserved actions prohibited, source frozen at run start; unblocks #51 | `completed/1796628453483` (PR60) | **lead** |
| Security & hardening | 85 | **+5** | prior gaps closed: authenticated ntfy channel (`NTFY_TOKEN`), refreshed Ubuntu runtime security packages, noVNC asset slimming | `completed/1796709614804` (PR71), `completed/1796716170015` (PR62), `completed/1796732751891` (PR64) | **lead** |
| Reliability | 85 | — (evidence refreshed) | ZIP PDF BOM fix delivered; #52 archive-receipt contract amended + confirmed 2026-12-08 (comment 7529992262); archive-side consumer still a separate lane | `completed/1796682952000` (PR68) + Task 4 of the triage plan | **lead** |
| Safety & non-interference | 25 | — | no evidence change (lane opened 2026-12-06, re-plan pending) | — | **lag** — largest gap; enforced read-only guarantee re-plan pending |

Focus reading:
- **Invest** — Provider coverage (45) improved with the four merged recipes
  but is still the growth constraint: next increment #51 Bourse Direct
  (→12 recipes), then the Recipe Library (roadmap) for discovery and scale.
  **Safety (25) remains the largest lag**: the enforced read-only guarantee
  lane is open but unplanned (explicit re-plan; post-queue bullet in the
  closed triage plan). Onboarding (30): accepted trade-off stands; revisit
  at the next re-score.
- **Keep** — Security (85), Reliability (85), Foundation (80), Contributor
  UX (70): the queue shored up Security (gaps closed), Foundation (engine
  boundary landed) and Reliability (BOM fix + #52 contract confirmed).
- **Caveat** — where no comparable does the job at all, a high score
  reflects absence of alternatives ("not blindsided"), not absolute
  excellence.

## Scores — v0.7 snapshot (2026-12-06, demoted 2026-12-08)

| Value category | Score | Evidence (v0.7) | Position |
|---|---|---|---|
| Onboarding new users | 30 | multi-service compose stack (Paperless + Vaultwarden + BillCollector); exact vault-item naming; first run usually a manual session; no installer, wizard, or health check; PaperPull ships a 3-step desktop installer + sample archive, GetMyInvoices is zero-config SaaS | **lag** — no planned work targets this (paperpull phases 1/4) |
| Provider coverage | 40 | 7 validated recipes (1&1, buhl, DATEV, Freenet Mobilfunk, KabelDeutschland, Nuernberger, WINSIM); the queue adds 5 → 12; no discovery mechanism yet; per-portal coverage is binary; PaperPull ships 101 (incl. ~10 German), GetMyInvoices ~10k | **lag** — the recipe library (roadmap) is the scaling answer |
| End-user UX | 55 | five-page Web UI, status badges, ntfy deep links, pause/intervention page, live noVNC + step screenshots; gaps: no visual health center, no data/spreadsheet export, YAML recipe editing; PaperPull ships a polished desktop control panel + status view | mid |
| Recipe contributor UX | 70 | manual capture + trainer (structural rungs), recipe doctor, C3 validation gate, author guides, test baseline; gaps: live review held, no public registry/CI | **lead** |
| Foundation | 75 | C3 surface, control protocol v4, pause/resume architecture, engine adapter boundary in review (#60) | **lead** |
| Security & hardening | 80 | vault TOTP + exact item identity, evidence redaction, Chromium sandbox, non-root image, local-first; gaps: #71/#62/#64 open | **lead** |
| Reliability | 85 | C4–C8 delivery contract, notice identity/revision dedupe, crash recovery, resume + recipe reload; gap: archive receipts (#52) pending | **lead** |
| Safety & non-interference | 25 | download-centric design + bounded collection actions + C3 method-validity gate, but **no enforced read-only guarantee** (no control-word blocklist, no document allowlist, no deny-by-default, no repo-wide safety test); a valid-but-dangerous click (e.g. "Pay now") would pass C3 and run; PaperPull markets read-only-by-construction | **lag** — new gap from competitor analysis; actionable as a recipe-contract extension |

Focus reading:
- **Invest** — Provider coverage (40) is the remaining growth constraint with
  a feasible lane (the re-prioritized queue: #65/#66/#67/#72 recipes, then
  #60 → #51; recipe library on the roadmap). **Safety (25) is a new third
  gap** the competitor analysis reveals — the enforced read-only guarantee is
  a marketed trust feature PaperPull has and BC lacks (no control-word
  blocklist / document allowlist / deny-by-default / repo-wide safety test);
   **lane opened 2026-12-06** — roadmap entry (plans README) + post-queue
   bullet in
   `.kilo/plans/completed/1796565013382-post-v07-community-triage.md`,
   recipe-contract extension to be planned on explicit re-plan after the queue.
  Onboarding (30): **accepted trade-off, recorded 2026-12-06** — no feasible
  lane (paperpull phases 1/4 out of scope); the recipe library's provider
  discovery mitigates partially; revisit at the next re-score.
- **Keep** — Reliability / Security / Foundation / Contributor UX lead the
  comparable set; the queue (#60, #68, #71, #62, #64) shores up those 70–85s
  and the coverage lag (#65/#66/#67/#72).
- **Caveat** — where no comparable does the job at all, a high score
  reflects absence of alternatives ("not blindsided"), not absolute
  excellence.

## Re-scoring rules

- Cadence: after each queue batch (the post-v0.7 triage plan's GitHub queue)
  and after each release; also when the comparable set changes. The
  post-v0.7 queue was due two re-scores (recipe sub-batch, then full queue
  + #51; recorded 2026-12-06, re-prioritization decision D —
  `.kilo/plans/completed/1796580377488-post-v07-triage-reprioritization.md`);
  they collapsed into one batch-end re-score (2026-12-08, post-queue
  snapshot) because the full queue landed before the sub-batch re-score ran.
  Next re-scores: after the #51 delivery (coverage increment) and after the
  next release.
- A score changes only when its evidence changed; the Evidence cell must cite
  the commit/PR/release that moved it.
- Re-scoring is a doc-only change: commit it with the work it follows, or as a
  separate doc commit via the dev-commits flow.
- Snapshot history: when a new snapshot supersedes the current one, demote the
  current table to a dated subsection below the new one — history is kept, not
  overwritten.
- Vocabulary extension and comparables re-anchoring are user-gated decisions
  (precedent: Safety & non-interference added 2026-12-06 via the confirmed
  "Full proposal" decision).

## Decision rule — what to work on next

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
