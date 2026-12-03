# Plan closeout — status inventory + remaining steps

> Answer to "what about the plans?" verified 2026-12-03 against the plan
> files, the plans README, and the git tree (`dev` == `origin/dev` @
> `b030cd8`, clean). No source changes — doc updates + user-gated portal
> windows only.

## Where things stand (7 active plan files; the README lists only 4)

| Plan | State |
|---|---|
| `1796077035704` codegen-C7 sparring | **DELIVERED** — Part 1 (C7-aware codegen: `login_assembly`, value-safe `-g` recorder, trainer `assemble_events`, review panel) committed/pushed (`b4a96ce`); Part 2 (kabeldeutschland) done 2026-12-03: runs 57/58 SUCCESS, phased `login`, dashboard `protected`. Awaiting its Step-7 archive. |
| `1796242508145` sparring window | **DELIVERED** — Steps 0–8 all landed (incl. Step 8 goto-first gate + editor repair, ripple fixtures), committed + pushed (`2b8975b`..`b030cd8`, recipe `6d19475`). Awaiting archive. |
| `1795983629978` drive remainder (Phases 4/5) | 4.0 done (2026-11-29); **4.2 done** (kabeldeutschland, 2026-12-03 — progress line not yet recorded); **4.1 pending** (the four C7 conversions); Phase 5 pending. |
| `1792861675256` issue-27 | C1–C6 + C8 delivered. C7: dashboard protected/legacy label done (2026-11-29); **kabeldeutschland converted (evidence not yet recorded)**; buhl, datev, nuernberger, winsim still legacy; freenet excluded (2026-11-29 decision), 1und1 inactive. |
| `1792819039884` recipe doctor | 4/7 auto-green (buhl, datev, nuernberger, winsim) + freenet green-via-pilot (run 157) + **kabeldeutschland green (runs 57/58 — not yet recorded)**; 1und1 inactive. Status section stale at 2026-11-21 ("kabeldeutschland not started"). |
| `1795257347341` closing drive | Phases 1–3 done (2026-11-21); Phases 4/5 execute through the remainder plan. |
| `1795365759338` freenet turnstile | Phase 1 done — outcome (a): the widget resolved in a real no-CDP session (run 157, NAS container). **Phase 2.1 (nodriver probe) is the next experiment** and is the only open experiment of the zero-human path. Independent track. |

## What needs comments (doc updates, none recorded yet)

1. `1795983629978` Phase 4 progress — append the kabeldeutschland line:
   2026-12-03, Option D re-authoring via the web-path sparring, runs 57/58
   SUCCESS (PDF in Downloads), phased `login`, `protected` label; commits
   `2b8975b`..`b030cd8` + recipe fix `6d19475`.
2. `1792861675256` C7 section — kabeldeutschland converted with evidence
   (runs 57/58, protected); Status line → 1 of the five in-scope
   conversions done (freenet excluded per 2026-11-29, 1und1 inactive).
3. `1792819039884` Status (2026-12-03) — kabeldeutschland green; the
   per-service DoD is met for all six active services (four auto-green +
   kabeldeutschland auto-green + freenet green-via-pilot), 1und1 inactive;
   wrap-up moves to Phase 5 of the drive.
4. `README.md` (plans) — three active rows missing (the remainder, the
   sparring, the window plan); after the archive below the active table is
   five plans; refresh the drive's row (4.2 done, 4.1 pending).

## Remaining steps (ordered)

### A — Housekeeping pass (doc-only, no portal needed)

1. Apply the four updates above.
2. Move `1796077035704` + `1796242508145` to `completed/`.
3. Cross-references (grep-verified 2026-12-03): only
   `1796242508145:3` and `:310` reference the sparring plan's path — both
   gain the `completed/` prefix inside the moved file; no references to the
   two IDs exist elsewhere in root or `completed/`.
4. Doc-only commit + push to Gitea `origin/dev` (dev-commits skill,
   per-item confirmation).

### B — Phase 4.1: the four C7 conversions (user-gated; one live portal
window per provider: buhl, datev, nuernberger, winsim)

Status 2026-12-03: **buhl done** (window 1 of 4): baseline run 59 +
post-conversion run 60 SUCCESS (PDF, identical sha256), single-phase
`login` (live-verified `Abmelden` marker), synthetic no-resubmit +
persistent-budget tests green. **User decision 2026-12-03: datev,
nuernberger, winsim stay legacy — B is complete with one conversion.**

Per the remainder plan's 4.1, per provider in one window: convert the
login to the phased `login` method (`doc/SAFE_LOGIN.md`, preserving
session/optional-TOTP/timeout behavior) → synthetic tests (no-resubmit,
persistent budget) → real-provider final-session proof → post-conversion
green run (PDF in Downloads) → commit → record in the issue-27 C7 section.
Order is free; the four are independent. The converted recipes also land
through the `save_recipe` validation gate (now including the goto-first
contract from Step 8).

### C — (independent) Turnstile Phase 2.1: nodriver probe

2 attempts on the NAS container per the turnstile plan (standalone
script, fresh profile, Xvfb, production flags); a checkbox appearance
triggers the `xdotool` click variant. Outcome decides the deferred freenet
C7 conversion (zero-human win → freenet goes auto + converts; failure →
manual accepted, conversion drops). **The plan-completion path does not
need this** — freenet is documented as green-via-pilot and the drive's
Phase 5 closes on that basis. User decides whether/when to schedule it.

### D — Phase 5 close (only after B; one doc-only pass)

Status 2026-12-03: **executed** (with the reduced B scope per the user
decision): the doctor plan, the issue-27 plan, the drive, the remainder
plan, and this closeout plan moved to `completed/`; the README active
table now lists only the freenet Turnstile plan; the cross-reference
`grep` pass gave every reference to the five moved plan IDs the
`completed/` prefix (root + `completed/`). Step 6 (the deploy-skill
release gate) stays a user decision.

1. Doctor plan → `completed/` (Status: six active services met, 1und1
   inactive).
2. Issue-27 plan → `completed/` (C7 Status with per-service commits; all
   commitments delivered).
3. The drive → `completed/` (final status note).
4. README: drop the three closed rows (the turnstile row stays only if the
   probe is still open); grep pass over root **and** `completed/` for the
   three moved plan IDs — every reference gains the `completed/` prefix.
5. Doc-only commit + push.
6. **Optional user gate (deploy skill):** release cycle carrying the
   recipe + login-method changes — promote `dev` → Gitea `main`, GitHub
   mirror, tag v0.7 + release notes (finalizes the CHANGELOG
   `[Unreleased]` incl. manual-mode, dark UI, C7-label, goto-gate
   entries), NAS production deploy. User decides; the plans close
   regardless.

## Validation

- After A: the README active table matches the files in the plans root
  exactly; grep over `.kilo/plans/` (root + `completed/`) finds no
  unprefixed reference to the two archived IDs; tree clean after the push.
- After B: the dashboard Login column shows `protected` for all five
  converted services; each window ends with a green run (PDF in Downloads);
  `ruff check apps tests` + full pytest green before each commit.
- After D: the README active table lists only the still-open plan(s); the
  grep pass over root + `completed/` for the three closed IDs is clean;
  tree clean.

## Open user decisions (non-blocking)

- Whether to schedule the Turnstile Phase 2.1 nodriver probe (C).
- The v0.7 tag/release + NAS production deploy (D.6).
