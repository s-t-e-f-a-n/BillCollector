# Kilo plan files

Layout (since 2026-10-11):

- **Root** (this directory): active plans — current execution plans and open
  references.
- **`completed/`**: delivered, done, superseded, or consumed plans — retained for
  the record, not for execution.

Rule: when a plan is fully delivered (or superseded/consumed), move it to
`completed/` and update its cross-references. References use `.kilo/plans/...`
paths, so a moved file gains the `completed/` prefix.

## Active

| File | Role |
|---|---|
| `1792819039884-recipe-doctor-implementation.md` | Stage 1: offline LLM recipe doctor (`billcollector doctor`) implementation plan + pilot (buhl, datev) — both pilots green 2026-10-24 (runs 16/18, downloads succeeded); Stage 1b: 4/7 green (buhl, datev, nuernberger, winsim); 1und1 out of scope 2026-11-21 (account gone, task inactive); freenet_mobilfunk: per-service DoD met 2026-11-29 via the manual no-CDP pilot (run 157 green, 11 PDFs — Turnstile passed by a real human; forensics 2026-11-21→22: `pat`-proof 401 in every Playwright/Patchright variant, linuxgl rejected 2026-11-22 (test #7); task stays manual per user decision — the zero-human path is the Turnstile plan's, next Phase 2.1 nodriver probe); kabeldeutschland green 2026-12-03 (runs 57/58; Option D re-authoring via the sparring window) — per-service DoD met for all six active services (freenet via the manual pilot); wrap-up via the closing drive's Phase 5 |
| `1792861675256-issue27-maintainer-commitments.md` | Issue #27 product-audit triage (closed 2026-10-24): maintainer-side commitments C1-C8 (F04, F09, F08 contract, F06 contract, F02, F03, F05, F10) — C1–C6 + C8 done (C4 2026-11-02, C8 2026-11-03, C5 2026-11-09, C6 2026-11-11, C6 released as v0.6 2026-11-16), C7 remaining |
| `1795257347341-close-open-plans.md` | The closing drive for the open plans: Phases 1–3 DONE 2026-11-21 (both UI plans closed; dev tip promoted to Gitea `main` + mirrored; tag v0.7 / release / NAS production deploy deferred); Phase 4 in progress — 4.2 kabeldeutschland done 2026-12-03 (runs 57/58, phased `login`, `protected`), 4.1 pending (the four C7 conversions: buhl, datev, nuernberger, winsim — one live portal window each); Phase 5 (close the doctor plan, the issue-27 plan, and this drive in one housekeeping pass) pending |
| `1795983629978-close-open-plans-remainder.md` | The closing drive's Phase 4/5 execution plan: 4.0 done 2026-11-29 (doctor re-verification + C7 dashboard label); 4.2 kabeldeutschland done 2026-12-03 (runs 57/58, phased `login`, `protected`); 4.1 pending (the four C7 conversions: buhl, datev, nuernberger, winsim); Phase 5 pending (close the doctor + issue-27 plans and the drive in one doc-only pass) |
| `1795365759338-freenet-turnstile-gate.md` | Track 1 of the two-fold strategy: pass freenet's Cloudflare Turnstile gate with zero humans (local only) — reframes the forensics failure model (`pat` 401 is expected fallback, not the failure; the loop is a strong-bot-signal state), ordered phases: cooldown + profile wipe → no-CDP manual Chrome test → nodriver / `wait_user` / Windows / Firefox probes. Supersedes the next-session procedure in the recipe-doctor plan's Turnstile forensics section |

