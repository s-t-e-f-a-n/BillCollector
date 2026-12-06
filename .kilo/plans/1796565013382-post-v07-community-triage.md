# Plan: post-v0.7 triage — notes, community queue, roadmap refinements

## Context

v0.7 shipped 2026-12-06 (public release `v0.7`, GHCR image, NAS deployed and
pinned). `dev` is clean. This plan triages three inputs:

1. `.private/notes.txt` (six items, 2026-11-15 … 2026-12-04)
2. the two parked roadmap plans (`roadmap/1795365759338-freenet-turnstile-gate.md`,
   `roadmap/1796512198973-trainer-structural-candidates-review-hold.md`)
3. the open GitHub community queue: 9 PRs (#60, #62, #64, #65, #66, #67, #68,
   #71, #72) and 7 issues (#51, #52, #59, #61, #63, #69, #70)

Note-item triage (evidence-verified against the repo):

| Note item | Disposition |
|---|---|
| Vaultwarden cache after Web-UI change (`sync?force=true`) | unaddressed → Task 1 (doc) |
| Trainer step-9 snippet (`get_by_role link → filter has_text: PDF → first → click`) | refinement of the parked trainer plan → Task 2 |
| Community Recipe Library side-planning (German; 4 variants, recommends phased 1+2+3) | direction recorded, phase 1 planned separately → Task 2 |
| User-centric next steps (GHCR pipeline, quickstart, recipes volume) | mostly already done: `publish.yml` exists (tag-push → GHCR), overlay volume exists (`BC_RECIPE_EXTRA_DIR=/apps/recipes`, compose line 92); README quickstart still pins `v0.6` → Task 1 |
| paperpull 4-phase vision | out of scope; the noVNC-fallback phase is already shipped (manual sessions + pause + noVNC + ntfy deep link). Kept in notes.txt (D1) |
| Tools (Python-file counting `find` one-liner) | scratch, no action |

## Status (updated 2026-12-06)

| Task | Status | Evidence |
|---|---|---|
| 1 — Doc fixes | done | commit `41a0ba2`: README quickstart pins `v0.7` (lines 236/250), Vaultwarden sync-cache resync documented (line ~411), CHANGELOG Unreleased bullet present |
| 2 — Roadmap plan updates | done | commit `2805a63`: trainer disambiguation rung in the roadmap plan (D2 + task 8 test case), plans README roadmap table + recipe-library entry |
| 3 — GitHub queue | pending, 0/9 | all 9 PRs open, none merged; all 7 issues open (checked 2026-12-06) |
| 4 — Issue #52 | draft awaiting user review | reply draft completed in-session 2026-12-06; not posted — posting is a user-gated public action |
| 5 — Notes inbox cleanup | done | commit `1dea91c`: notes.txt holds only the header comment + the paperpull vision block |

Next actions: (1) user review of the #52 draft, then posting (Task 4);
(2) first queue pr-review session: PR #68 (Task 3, item 1).

Note: the plans README Active line ("Tasks 1–2 running 2026-12-06") is now
stale — refresh it together with the closeout of this plan.

## Decisions (user-confirmed 2026-12-06)

- **D1 — Notes inbox.** `.private/notes.txt` stays a raw inbox: after the tasks
  below, remove the consumed items (vault note, trainer snippet, recipe-library
  section, user-centric section, tools one-liner); keep the paperpull vision
  block as the only remaining item.
- **D2 — Community Recipe Library.** Record the chosen direction (phased
  variant 1 → 2 → 3: official `billcollector-recipes` repo + `index.json`,
  then in-app catalog + multi-repo, then export-as-template) as a roadmap
  entry. Phase 1 gets its own plan on explicit re-plan — not in this plan.
  Value: **End-user UX + Recipe contributor UX** — non-technical users
  discover and use recipes without code; community authors publish through
  the official repo.
- **D3 — Trainer ladder extension.** The parked trainer plan gains a
  disambiguation rung: when the captured page shows several same-role
  elements, the click ladder emits `get_by_role(role)` →
  `filter(has_text=…)` → `first` (data already captured: `el.text`/`el.name`
  in `capture.py` `meta()`, lines 43–83; no capture change needed).
  Value: **Recipe contributor UX** — ambiguous pages get a disambiguated
  locator instead of a brittle role-only candidate; non-technical recipe
  authors fix less by hand.
- **D4 — Queue order.** Quick wins → recipes → Bourse engine. One pr-review
  session per PR (seven user-gated stages each); this plan is the queue, not
  the execution.
- **D5 — Value categories** (added 2026-12-06). Every planned extension in
  this plan — queue items, post-queue lanes, roadmap items — carries a value
  category (a.k.a. benefit category; PM term: value categories / value
  drivers) from the fixed 7-category vocabulary below, making clear on which
  account — for which persona — the extension pays off. The value scorecard
  below scores the current state per category (relative anchor, 0–100).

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

## Value scorecard (v0.7 snapshot, 2026-12-06)

Scale (relative anchor, user-confirmed 2026-12-06): 0 = absent · 50 = parity
with the best practical alternative · 100 = clearly ahead of all comparable
tools. Comparables (full analysis in `.private/competitor-analysis.md`):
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
- **Invest** — Onboarding (30) and Provider coverage (40) remain the growth
  constraints; **Safety (25) is a new third gap** the competitor analysis
  reveals — the enforced read-only guarantee is a marketed trust feature
  PaperPull has and BC lacks (no control-word blocklist / document allowlist /
  deny-by-default / repo-wide safety test); actionable as a recipe-contract
  extension. Coverage has a roadmap answer (recipe library, phased); onboarding
  currently has none (paperpull phases 1/4 are out of scope for now; the recipe
  library contributes partially via provider discovery).
- **Keep** — Reliability / Security / Foundation / Contributor UX lead the
  comparable set; the queue (#68, #71, #62, #64, #60) shores up those 70–85s.
- **Caveat** — where no comparable does the job at all, a high score
  reflects absence of alternatives ("not blindsided"), not absolute
  excellence.

Queue uplift: merged recipes nudge Provider coverage; #71/#62/#64 nudge
Security; #60 nudges Foundation (and enables #51 → coverage); the #52
agreement nudges Reliability. Re-score after the queue batch and each
release.

## Tasks

### Task 1 — Doc fixes (done 2026-12-06, commit `41a0ba2`)

1. `README.md` quickstart: bump the pinned image `v0.6` → `v0.7`
   (lines ~236 and ~250: `docker pull` and the compose `image:` line).
   Pre-check: `ghcr.io/s-t-e-f-a-n/billcollector:v0.7` exists (the
   `publish.yml` tag push ran on 2026-12-06; verify via the workflow run or
   a pull).
2. Document the Vaultwarden sync-cache invalidation in the README
   "Vaultwarden and Bitwarden" section: credential changes made in the
   Vaultwarden Web UI can be served stale by the Bitwarden API sync cache;
   force a resync with
   `curl -sX POST "$BW_API_URL/sync?force=true"` (expect
   `{"success":true, "data":{"title":"Syncing complete."}}`).
3. `CHANGELOG.md` Unreleased: one bullet covering both doc fixes.
4. Commit via the dev-commits skill (one doc commit is fine), push to
   `origin/dev`.

### Task 2 — Roadmap plan updates (done 2026-12-06, commit `2805a63`)

1. `roadmap/1796512198973-trainer-structural-candidates-review-hold.md`:
   - D2 ladder section: extend the click rung list with the disambiguation
     rung (D3). State the trigger precisely: ambiguity is judged from the
     captured page snapshot (the trace's pagestate scan lists all elements;
     count same-role elements on the captured page) — the trainer is
     offline, so "ambiguous" means *at capture time*. If the same-role count
     is > 1, emit `get_by_role` → `filter(has_text=<el.text or el.name>)` →
     `first`; the `has_text` value is the captured element's own
     text (e.g. `PDF`), which must distinguish it from the sibling
     candidates on that page.
   - Task 8 (tests): add the trainer case "several same-role links on the
     captured page → `filter(has_text)` + `first` rung; unique role → plain
     role rung unchanged".
   - Note that `filter`/`first` already validate on the C3 surface
     (`RECIPE_METHODS.md` section 2; login-set includes both,
     `login.py::LOCATORS`).
2. `.kilo/plans/README.md`:
   - Roadmap table: update the trainer row status to "held; ladder extended
     with filter/first disambiguation rung (2026-12-06)".
   - Add a one-line roadmap entry (below the table) for the Community Recipe
     Library: direction recorded per D2 (phased variant 1 → 2 → 3), phase 1
     = official `billcollector-recipes` repo + `index.json` + in-app catalog,
     to be planned on explicit re-plan. Source: former notes.txt section of
     2026-12-04 (consumed by this plan).
   - Active section: list this plan while it runs; clear it at closeout.

### Task 3 — GitHub queue (pending; one pr-review session per item)

Process strictly in this order; re-check each PR's base/head at session start
(contributors may push).

Housekeeping at the first session's commit: refresh the plans README Active
line (still reads "Tasks 1–2 running 2026-12-06") to the current status.

| # | PR | Closes | Value | Notes for the review session |
|---|---|---|---|---|
| 1 | #68 "Preserve UTF-8 BOM in ZIP PDF members" (flowcool) | #69 | Reliability | bug fix in `unpack: pdf` (ZIP member with UTF-8 BOM before the PDF signature rejected). Smallest item, bug fix. |
| 2 | #71 "Support access tokens for authenticated ntfy servers" (flowcool) | #70 | Security & hardening | optional `NTFY_TOKEN` env var, bearer on every publication, unset/empty = unchanged request; token out of URLs/logs/Settings. |
| 3 | #62 "build: refresh inherited Ubuntu runtime security packages" (flowcool) | #61 | Security & hardening | build-only. |
| 4 | #64 "Keep noVNC assets without unused runtime tooling" (flowcool) | #63 | Security & hardening | image-asset slimming. |
| 5 | #72 "NetCologne MeineKundenwelt recipe" (andywcgn — **new contributor**) | — | Provider coverage | PR head is stale: the fork base predates the `.kilo`/`openwiki` additions, so the diff shows ~32k lines of removals across ~121 files. The actual contribution is exactly one added file: `apps/recipes_playwright/recipe-pw__netcologne.yaml` (+78). Integrate only that file (selective integration per the pr-review skill), run the `validate_recipe` gate + test recipes baseline, close the PR with a thank-you comment. |
| 6 | #65 Freebox / 7. #66 Fulli / 8. #67 CC Genevois recipes (flowcool) | — | Provider coverage | recipe-only, small; any internal order. |
| 9 | #60 "Add the accepted Bourse Direct engine adapter boundary" (flowcool) | #59 (stays open until the engine PR is delivered) | Foundation | the agreed boundary (owner comment 2026-11-04 on #59): fixed trusted catalog path, literal `CHAINS` parsing, C3-surface validation, reserved actions prohibited, source frozen at run start. Largest review in the queue. After merge: issue #51's provider recipe candidate is rebased against the reviewed engine commit and re-qualified (separate later cycle, per the #59 comment). |

Post-queue (separate cycles, not part of this plan's queue):
- #51 Bourse Direct provider recipe — only after item 9 lands.
  Value: **Provider coverage** (first end-user-facing consumer of the #60
  engine).
- Archive-side consumer for #52 — only after the Task 4 agreement.
  Value: **Reliability** (verifiable archive delivery/receipts for
  Paperless-ngx).

### Task 4 — Issue #52 confirmation (draft done 2026-12-06, awaiting user review)

Independent of the queue. **Status:** the reply draft answering the four
clarifications on the archive-receipt contract was completed in-session on
2026-12-06 and is awaiting user review. Nothing has been posted (the issue
still shows only the pre-draft comments) — posting is a user-gated public
action.

The draft lives in that session (`ses_db434e7bdffeGrVHpGdJCScziG`); resume
it to review the exact wording, or re-draft from the four contract points
and the scope note below — they are self-contained.

1. Draft a reply to flowcool's 2026-11-12 ping on issue #52, answering the
   four clarifications on the archive-receipt contract:
   1. **Uncertain effects** — "does not resolve" excludes pending processing,
      timeout, unavailable lookup, lost upload response: retain the attempt
      reference and reconcile; a zero-result query does not authorize a
      resend while an earlier attempt may still complete; require terminal
      non-acceptance or a proven idempotent mechanism before resending;
      single-writer ownership per key.
   2. **Ingestion ownership** — one owner per path (API upload vs watcher);
      the watcher verifier never uploads merely because the file still
      exists.
   3. **Account separation** — Paperless' duplicate-rejection precheck is
      global (original + archive hashes, incl. trash); the two-document /
      two-receipt rule needs a qualified backend configuration; the
      source finding is noted, no live-deployment change.
   4. **Outcome wording** — `new_documents` proves committed collection
      rows, not delivery success; archive success comes from the receipt;
      recovery of earlier pending rows is separate from the current
      collection outcome.
   Plus the scope note: installations with independent collector databases
   need separate receipt/marker namespaces (numeric task ids are local); the
   native delivery key is unchanged.
2. **User reviews the draft; posting is a user-gated public action** (per
   the publication routine: no auto-posting). After agreement on #52, the
   archive-side consumer becomes a separate implementation lane (its own
   plan).

### Task 5 — Notes inbox cleanup (done 2026-12-06, commit `1dea91c`)

Per D1, edit `.private/notes.txt`:
- Remove: the vault-sync finding (15.11.2026), the trainer step-9 snippet
  block, the 4.12.2026 recipe-library section (incl. comparison table and
  recommendation), the "User Centric / Immediate Next Steps + paperpull
  link" section, and the "Tools" one-liner.
- Keep: the paperpull 4-phase vision text (the "Transitioning BillCollector…"
  block) as the only remaining item.
- Leave a one-line header comment at the top: consumed items of 2026-12-06
  were absorbed by `.kilo/plans/1796565013382-post-v07-community-triage.md`.
- Show the user the resulting file diff for confirmation before commit;
  commit with the Task 2 doc commit or as a separate doc commit (the file is
  in `.private/`, versioned with dev work).

## Validation

- Task 1: done — README renders, both `v0.7` references consistent;
  `CHANGELOG` bullet present; ghcr image reference verified.
- Task 2: done — plan-file cross-references resolve (no dangling
  `.kilo/plans/...` paths); README Active/Roadmap sections consistent.
- Task 3: each pr-review session validates per the skill (tests via
  `PYTHONPATH=apps pytest` where applicable); issues #69/#70/#61/#63 closed
  with the closing comments after each merge.
- Task 4: draft reviewed by the user before any posting.
- Task 5: done — final notes.txt committed (`1dea91c`).

## Out of scope

- paperpull vision phases 1/2/4 (NAS/desktop installers, recipe studio,
  marketing/governance) — long-term, revisit from the kept note.
- Freenet Turnstile (roadmap; next step remains the Phase 2.1 nodriver
  probe) — untouched. Value: **Provider coverage** (Freenet end users).
- Community Recipe Library phase 1 implementation — separate plan (D2).
- Archive-side consumer implementation (#52) — separate lane after
  agreement.
- Bourse Direct provider recipe (#51) — after #60 lands.

## Risks

- Queue drift: contributors may push new commits or the bases may move
  (especially #60, whose #59 comment already flagged a rebase onto current
  main). Re-check at every session start.
- #72 rebase: integrating only the recipe file means the contributor's PR
  head is never merged — the closing comment must explain this (and invite
  a rebase if they want a future contribution).
- #52 wording: the draft must not over-commit on Paperless version policy
  (explicit boundary in the agreed contract: no version policy, no
  automatic historical conversion).
