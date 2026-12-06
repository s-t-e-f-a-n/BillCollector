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

## Decisions (user-confirmed 2026-12-06)

- **D1 — Notes inbox.** `.private/notes.txt` stays a raw inbox: after the tasks
  below, remove the consumed items (vault note, trainer snippet, recipe-library
  section, user-centric section, tools one-liner); keep the paperpull vision
  block as the only remaining item.
- **D2 — Community Recipe Library.** Record the chosen direction (phased
  variant 1 → 2 → 3: official `billcollector-recipes` repo + `index.json`,
  then in-app catalog + multi-repo, then export-as-template) as a roadmap
  entry. Phase 1 gets its own plan on explicit re-plan — not in this plan.
- **D3 — Trainer ladder extension.** The parked trainer plan gains a
  disambiguation rung: when the captured page shows several same-role
  elements, the click ladder emits `get_by_role(role)` →
  `filter(has_text=…)` → `first` (data already captured: `el.text`/`el.name`
  in `capture.py` `meta()`, lines 43–83; no capture change needed).
- **D4 — Queue order.** Quick wins → recipes → Bourse engine. One pr-review
  session per PR (seven user-gated stages each); this plan is the queue, not
  the execution.

## Tasks

### Task 1 — Doc fixes (small dev commit batch)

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

### Task 2 — Roadmap plan updates (doc-only)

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

### Task 3 — GitHub queue (one pr-review session per item)

Process strictly in this order; re-check each PR's base/head at session start
(contributors may push).

| # | PR | Closes | Notes for the review session |
|---|---|---|---|
| 1 | #68 "Preserve UTF-8 BOM in ZIP PDF members" (flowcool) | #69 | bug fix in `unpack: pdf` (ZIP member with UTF-8 BOM before the PDF signature rejected). Smallest item, bug fix. |
| 2 | #71 "Support access tokens for authenticated ntfy servers" (flowcool) | #70 | optional `NTFY_TOKEN` env var, bearer on every publication, unset/empty = unchanged request; token out of URLs/logs/Settings. |
| 3 | #62 "build: refresh inherited Ubuntu runtime security packages" (flowcool) | #61 | build-only. |
| 4 | #64 "Keep noVNC assets without unused runtime tooling" (flowcool) | #63 | image-asset slimming. |
| 5 | #72 "NetCologne MeineKundenwelt recipe" (andywcgn — **new contributor**) | — | PR head is stale: the fork base predates the `.kilo`/`openwiki` additions, so the diff shows ~32k lines of removals across ~121 files. The actual contribution is exactly one added file: `apps/recipes_playwright/recipe-pw__netcologne.yaml` (+78). Integrate only that file (selective integration per the pr-review skill), run the `validate_recipe` gate + test recipes baseline, close the PR with a thank-you comment. |
| 6 | #65 Freebox / 7. #66 Fulli / 8. #67 CC Genevois recipes (flowcool) | — | recipe-only, small; any internal order. |
| 9 | #60 "Add the accepted Bourse Direct engine adapter boundary" (flowcool) | #59 (stays open until the engine PR is delivered) | the agreed boundary (owner comment 2026-11-04 on #59): fixed trusted catalog path, literal `CHAINS` parsing, C3-surface validation, reserved actions prohibited, source frozen at run start. Largest review in the queue. After merge: issue #51's provider recipe candidate is rebased against the reviewed engine commit and re-qualified (separate later cycle, per the #59 comment). |

Post-queue (separate cycles, not part of this plan's queue):
- #51 Bourse Direct provider recipe — only after item 9 lands.
- Archive-side consumer for #52 — only after the Task 4 agreement.

### Task 4 — Issue #52 confirmation (parallel, user-gated)

Independent of the queue; do at the first convenient point (it is a comment,
not code):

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

### Task 5 — Notes inbox cleanup (after Tasks 1–4)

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

- Task 1: README renders, both `v0.7` references consistent; `CHANGELOG`
  bullet present; ghcr image reference verified.
- Task 2: plan-file cross-references resolve (no dangling
  `.kilo/plans/...` paths); README Active/Roadmap sections consistent.
- Task 3: each pr-review session validates per the skill (tests via
  `PYTHONPATH=apps pytest` where applicable); issues #69/#70/#61/#63 closed
  with the closing comments after each merge.
- Task 4: draft reviewed by the user before any posting.
- Task 5: final notes.txt shown to the user.

## Out of scope

- paperpull vision phases 1/2/4 (NAS/desktop installers, recipe studio,
  marketing/governance) — long-term, revisit from the kept note.
- Freenet Turnstile (roadmap; next step remains the Phase 2.1 nodriver
  probe) — untouched.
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
