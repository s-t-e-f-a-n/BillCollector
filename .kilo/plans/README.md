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
| `1792819039884-recipe-doctor-implementation.md` | Stage 1: offline LLM recipe doctor (`billcollector doctor`) implementation plan + pilot (buhl, datev) — both pilots green 2026-10-24 (runs 16/18, downloads succeeded); Stage 1b: 4/7 green (buhl, datev, nuernberger, winsim); 1und1 out of scope 2026-11-21 (account gone, task inactive); remaining freenet_mobilfunk (blocked by new Cloudflare Turnstile on the Auth0 password page — forensics 2026-11-21→22: `pat`-proof 401 in every Playwright/Patchright variant, incl. local WSL2 control; next: linuxgl WebGL-spoof test + manual noVNC A/B) + kabeldeutschland (Option D re-authoring) |
| `1792861675256-issue27-maintainer-commitments.md` | Issue #27 product-audit triage (closed 2026-10-24): maintainer-side commitments C1-C8 (F04, F09, F08 contract, F06 contract, F02, F03, F05, F10) — C1–C6 + C8 done (C4 2026-11-02, C8 2026-11-03, C5 2026-11-09, C6 2026-11-11, C6 released as v0.6 2026-11-16), C7 remaining |
| `1795365759338-freenet-turnstile-gate.md` | Track 1 of the two-fold strategy: pass freenet's Cloudflare Turnstile gate with zero humans (local only) — reframes the forensics failure model (`pat` 401 is expected fallback, not the failure; the loop is a strong-bot-signal state), ordered phases: cooldown + profile wipe → no-CDP manual Chrome test → nodriver / `wait_user` / Windows / Firefox probes. Supersedes the next-session procedure in the recipe-doctor plan's Turnstile forensics section |
| `1795368409827-manual-task-mode.md` | Track 2 of the two-fold strategy: manual in-service tasks — user-driven plain-Chrome (no-CDP) sessions on the display stack via the existing noVNC page, with vault→clipboard credential assist (incl. fresh TOTP), folder-watched downloads into the normal pipeline, two-phase CDP capture producing a validated recipe proposal (challenge/login becomes a `wait_user` step). Converges with Track 1: the generated recipe is the semi-automatic intervention recipe. **Status 2026-11-27: implementation complete (tasks 1–7 committed + pushed); open: local integration validation, NAS deploy (xclip image rebuild), freenet pilot, close-out** |

