# Plan: post-v0.7 triage — notes, community queue, roadmap refinements

> Status: CLOSED (2026-12-08) — all five tasks done: Task 1 docs `41a0ba2`,
> Task 2 roadmap `2805a63`, Task 3 queue 9/9 delivered 2026-12-06 →
> 2026-12-08, Task 4 #52 reply posted (comment 7529992262), Task 5 notes
> `1dea91c`. The queue-batch value re-score ran 2026-12-08 (scorecard
> "post-queue" snapshot, deltas + responsible plans cited; the #51 coverage
> increment lands with the #51 delivery). Plan archived to `completed/`.
> Post-queue work (PR #73 before #51, Safety lane, Recipe Library phase 1,
> #52 archive-side consumer) runs as separate sessions.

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

## Status (updated 2026-12-08)

| Task | Status | Evidence |
|---|---|---|
| 1 — Doc fixes | done | commit `41a0ba2`: README quickstart pins `v0.7` (lines 236/250), Vaultwarden sync-cache resync documented (line ~411), CHANGELOG Unreleased bullet present |
| 2 — Roadmap plan updates | done | commit `2805a63`: trainer disambiguation rung in the roadmap plan (D2 + task 8 test case), plans README roadmap table + recipe-library entry |
| 3 — GitHub queue | done, 9/9 | #65, #66 and #67 delivered 2026-12-06 (reviews `completed/1796583510898-pr65-freebox-recipe-review.md`, `completed/1796589116329-pr66-fulli-recipe-review.md`, `completed/1796594442419-pr67-cc-genevois-recipe-review.md`; all closed without merge, on Gitea `dev`/`main` and the GitHub mirror); #72 NetCologne and #60 Bourse Direct delivered 2026-12-07 (reviews `completed/1796599019358-pr72-netcologne-recipe-review.md`, `completed/1796628453483-pr60-bourse-direct-adapter-boundary-review.md`; closed without merge, on Gitea `dev`/`main` and the GitHub mirror); #68 ZIP PDF BOM, #71 ntfy access tokens, #62 Dockerfile runtime security packages and #64 noVNC runtime tooling delivered 2026-12-08 (reviews `completed/1796682952000-pr68-zip-pdf-bom-review.md`, `completed/1796709614804-pr71-ntfy-access-token-review.md`, `completed/1796716170015-pr62-runtime-security-packages-review.md`, `completed/1796732751891-pr64-novnc-assets-runtime-review.md`; closed without merge, on Gitea `dev`/`main` and the GitHub mirror); 2 issues open (#51, #52), #59, #61, #63, #69 and #70 closed with their deliveries; PR #73 (opened 2026-12-08) triaged 2026-12-08 and queued post-queue before #51 (see the Post-queue list) |
| 4 — Issue #52 | posted | draft completed in-session 2026-12-06, user-reviewed 2026-12-08 and posted as-is (comment 7529992262); awaiting flowcool's agreement on the amended contract — the archive-side consumer lane starts on that agreement |
| 5 — Notes inbox cleanup | done | commit `1dea91c`: notes.txt holds only the header comment + the paperpull vision block |

Next actions: (1) Task 4 done — the #52 reply was posted 2026-12-08
(comment 7529992262); the archive-side consumer lane starts on flowcool's
agreement; (2) GitHub queue complete 9/9 (2026-12-08); PR #73 triaged
2026-12-08 and queued post-queue before #51 — its pr-review S1 session
("review PR #73") starts when the user kicks it off.

Note: the plans README Active line was refreshed 2026-12-06 with the
re-prioritization doc commit (`1796580377488`); refresh it again at the first
queue session and at the closeout of this plan.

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
  drivers) from the fixed vocabulary in the standing artifact
  `.kilo/value-scorecard.md` (8 categories incl. Safety, added 2026-12-06),
  making clear on which account — for which persona — the extension pays off.
  That artifact scores the current state per category (relative anchor,
  0–100).

## Value scorecard

Standing artifact: `.kilo/value-scorecard.md` (migrated out of this plan
2026-12-06; D5). Tagging, re-scoring, and the next-work decision rule follow
the `value-scorecard` skill.

Queue uplift: merged recipes nudge Provider coverage; #71/#62/#64 nudge
Security; #60 nudges Foundation (and enables #51 → coverage); the #52
agreement nudges Reliability. Re-score after the recipe sub-batch
(#65/#66/#67/#72 merged → Provider coverage) and again after the full queue
+ #51 (all categories); also after each release (2026-12-06,
re-prioritization decision D).

Onboarding trade-off (accepted, recorded 2026-12-06, re-prioritization
decision C): the Onboarding gap (30) has no feasible lane — paperpull phases
1/4 stay out of scope; the Recipe Library's provider discovery mitigates
partially. Revisit at the next re-score.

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
(contributors may push). Queue re-prioritized per the value-scorecard skill's
decision rule (2026-12-06,
`completed/1796580377488-post-v07-triage-reprioritization.md`); supersedes D4.

Housekeeping: the plans README Active line was refreshed 2026-12-06 with the
re-prioritization doc commit; refresh it again at the first session's commit
if the status has moved.

| # | PR | Closes | Value | Notes for the review session |
|---|---|---|---|---|
| 1–3 | #65 Freebox, #66 Fulli / #67 CC Genevois recipes (flowcool) | — | Provider coverage | recipe-only, small; any internal order. #65, #66 and #67 delivered 2026-12-06 (reviews `completed/1796583510898-pr65-freebox-recipe-review.md`, `completed/1796589116329-pr66-fulli-recipe-review.md`, `completed/1796594442419-pr67-cc-genevois-recipe-review.md`; all closed without merge, on Gitea `dev`/`main` and the GitHub mirror); sub-batch #65/#66/#67 complete; #72 (item 4) and #60 (item 5) delivered 2026-12-07; next: #68 (item 6). |
| 4 | #72 "NetCologne MeineKundenwelt recipe" (andywcgn — **new contributor**) | — | Provider coverage | PR head is stale: the fork base predates the `.kilo`/`openwiki` additions, so the diff shows ~32k lines of removals across ~121 files. The actual contribution is exactly one added file: `apps/recipes_playwright/recipe-pw__netcologne.yaml` (+78). Integrate only that file (selective integration per the pr-review skill), run the `validate_recipe` gate + test recipes baseline, close the PR with a thank-you comment. Delivered 2026-12-07 (review `completed/1796599019358-pr72-netcologne-recipe-review.md`): recipe applied byte-identical, S5 green, closed without merge with the publication-routine close comment; Gitea `d8d734d`, mirror `a172f43`. |
| 5 | #60 "Add the accepted Bourse Direct engine adapter boundary" (flowcool) | #59 (stays open until the engine PR is delivered) | Foundation | the agreed boundary (owner comment 2026-11-04 on #59): fixed trusted catalog path, literal `CHAINS` parsing, C3-surface validation, reserved actions prohibited, source frozen at run start. Largest review in the queue. After merge: issue #51's provider recipe candidate is rebased against the reviewed engine commit and re-qualified (separate later cycle, per the #59 comment). Delivered 2026-12-07 (review `completed/1796628453483-pr60-bourse-direct-adapter-boundary-review.md`): selective 14-file application onto Gitea `dev`, S5 green incl. the NAS deployment validation, closed without merge with the publication-routine close comment; Gitea `d463b8f`/`4b5a766`/`95c4d57`, mirror `0a94544`; issue #59 closed, #51 left open (provider recipe pending). |
| 6 | #68 "Preserve UTF-8 BOM in ZIP PDF members" (flowcool) | #69 | Reliability | bug fix in `unpack: pdf` (ZIP member with UTF-8 BOM before the PDF signature rejected). Smallest item, bug fix. Delivered 2026-12-08 (review `completed/1796682952000-pr68-zip-pdf-bom-review.md`): 3-hunk application onto Gitea `dev` + maintainer-side CHANGELOG bullet, S5 green with the recorded deployment skip, closed without merge; Gitea `e0f5512`, mirror `75747bc`; issue #69 closed. |
| 7 | #71 "Support access tokens for authenticated ntfy servers" (flowcool) | #70 | Security & hardening | optional `NTFY_TOKEN` env var, bearer on every publication, unset/empty = unchanged request; token out of URLs/logs/Settings. Delivered 2026-12-08 (review `completed/1796709614804-pr71-ntfy-access-token-review.md`): file-level application onto Gitea `dev` (3 byte-identical files + README 3-way merge + manual CHANGELOG bullet) with the F2/F3 maintainer-side additions, S5 green with the recorded deployment-validation skip, closed without merge with the publication-routine close comment; Gitea `143fee4`, mirror `1d42900`; issue #70 closed. |
| 8 | #62 "build: refresh inherited Ubuntu runtime security packages" (flowcool) | #61 | Security & hardening | build-only; packages age over time (hence before #64). Delivered 2026-12-08 (review `completed/1796716170015-pr62-runtime-security-packages-review.md`): the two-line apt-layer hunk applied manually onto Gitea `dev` (dev Dockerfile diverged since the PR merge base) + maintainer-side CHANGELOG Security entry, S5 green with full deployment validation on the NAS, closed without merge; Gitea `4883704`, mirror `5e5769c`; issue #61 closed. |
| 9 | #64 "Keep noVNC assets without unused runtime tooling" (flowcool) | #63 | Security & hardening | image-asset slimming. Delivered 2026-12-08 (review `completed/1796732751891-pr64-novnc-assets-runtime-review.md`): selective 4-file application onto Gitea `dev` (manual Dockerfile hunks post-#62, the PR test file with the F1 port adaptation 6098→6198, manual CHANGELOG merge, README noVNC paragraph; the two stale v0.5 pin hunks skipped) + the 109 deleted fork-sanitization files skipped, S5 green with full deployment validation on the NAS (scratch build, context canary, in-image asset read-back 116 files, in-image runtime check incl. the new noVNC websocket/RFB check, in-image regression, smoke run), closed without merge; Gitea `add3153`, mirror `3a2094b`; issue #63 closed. |

Post-queue (separate cycles, not part of this plan's queue), in this
priority order:
- #73 "Accept optional transitions in protected login" (flowcool, opened
  2026-12-08; head `c3d6259`, base mirror tip `3a2094b`) — triaged
  2026-12-08. Real contribution: exactly one commit touching
  `apps/billcollector/runner.py` (+44/-14) and `tests/test_bc_login.py`
  (+51); the PR diff's ~37.8k-line removals across 148 files are
  fork-behind-base noise (fork base is mirror tip `1d42900` from the #71
  delivery; the #64 delivery rewrote the mirror lineage to `3a2094b`).
  No protected paths, no shared-interface change (login phase-machine
  behavior only); ports the reviewed fork change flowcool/BillCollector#91;
  claims 76 passing `tests/test_bc_login.py` (8 new cases: final session,
  direct TOTP, optional chooser, stored session, immediate/delayed
  transitions, durable reservation, submission count). Unblocks #51: the PR
  body states the #51 Bourse Direct catalog candidate reproduces both
  login-transition failures on public main (issue #51 was updated in the
  same minute the PR opened). Queue decision: next queue item, before the
  #51 recipe cycle; #51's re-qualification runs against the post-#73
  engine. Value: **Reliability** (protected-login robustness) +
  **Provider coverage** (enabler for #51).
- #51 Bourse Direct provider recipe — after item 5 (#60, landed 2026-12-07)
  and after #73 lands.
  Value: **Provider coverage** (first end-user-facing consumer of the #60
  engine).
- Enforced read-only guarantee (Safety lane) — recipe-contract extension:
  control-word blocklist, document allowlist, deny-by-default, repo-wide
  safety test. Roadmap entry in the plans README (2026-12-06); planned on
  explicit re-plan after the queue. Value: **Safety & non-interference**
  (end users + self-hosters who hand over live financial logins).
- Community Recipe Library phase 1 — roadmap entry (direction per D2);
  planned on explicit re-plan. Value: **End-user UX + Recipe contributor
  UX**.
- Archive-side consumer for #52 — only after the Task 4 agreement.
  Value: **Reliability** (verifiable archive delivery/receipts for
  Paperless-ngx).

### Task 4 — Issue #52 confirmation (posted 2026-12-08, comment 7529992262)

Independent of the queue. **Status:** the reply draft answering the four
clarifications on the archive-receipt contract was completed in-session on
2026-12-06, user-reviewed 2026-12-08, and posted as-is (comment
7529992262, https://github.com/s-t-e-f-a-n/BillCollector/issues/52#issuecomment-7529992262).
Awaiting flowcool's agreement on the amended contract; the archive-side
consumer then becomes a separate implementation lane (its own plan).

The posted draft was drafted in session
(`ses_db434e7bdffeGrVHpGdJCScziG`) from the four contract points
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
  were absorbed by `.kilo/plans/completed/1796565013382-post-v07-community-triage.md`.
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
