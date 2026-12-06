# v0.7 publication: roadmap/ reorg, close out the two open plans, publish

> Status: DELIVERED (2026-12-06) — all five tasks and deploy-skill Stages
> 1–5 done, user verified the NAS v0.7 sessions. Tasks 1–4 pushed
> (`ccdd834`, `72807cd`, `ebfe702`). Stage 1: full pytest 1175 passed / 10 skipped, ruff clean,
> regression harness full scope VERDICT PASS (exit 0); the live
> resume-picks-up-the-repair check was waived by the user at the gate (recorded
> in the archived recipe-repair plan). Stage 2: `main` promoted to `ebfe702`
> (Gitea), tag `v0.7` = `e21c280` (annotated, peels to `ebfe702`). Stage 3:
> GitHub mirror `main` = `72e78aa` + tag `v0.7`, root listing clean (no
> private paths), `publish.yml` ran green on the tag (GHCR `v0.7` +
> `latest`). Stage 4: release notes posted on both lineages (Gitea release id
> 25, GitHub release id 471109425), body = the CHANGELOG v0.7 section.
> Stage 5 (done 2026-12-06, user-gated): pinned-tag deploy via
> `deploy_remote.sh` — remote reset to the v0.7 tag commit
> `ebfe7026a5b6`, build log `[INFO] Image version: v0.7`, container
> recreated from the new `billcollector:latest`
> (`ebb3243a585e`), healthy, `BILLCOLLECTOR_VERSION=v0.7` in the
> container env (chip renders clean `v0.7` per R1), UI `/_alive` → 200.
> Last verification item satisfied 2026-12-06: the user checked the NAS
> BC v0.7 sessions after the deploy — all successful (pre-deploy baseline:
> all tasks exit 0 except the pre-existing task 9 exit 1, runs 228/236).
> **Cycle closed, plan archived to `completed/`.**
>
> Local-ref note: the sync worktree shares `.git`, so its lightweight
> `v0.7` tag (`72e78aa`, mirror lineage — not reachable from the Gitea
> history) overwrote the local `v0.7` tag and would have broken `git
> describe` for bare dev runs; re-pointed locally to `e21c280`. Remote tags
> are correct on both lineages; restore the local tag after any future tagged
> sync.

Goal: introduce `.kilo/plans/roadmap/` (trainer + freenet plans go there, on
hold), finalize the two remaining open plans (recipe-repair locator
validation, version chip), and run the v0.7 release through the deploy-skill
stages to the GitHub mirror.

## Current state (verified 2026-12-06)

- `dev` tip `c7d3f43` == `origin/dev`; `main` at `3bed43b` (14 commits behind);
  latest tag on **both** Gitea and GitHub is `v0.6` — no v0.7 tag exists.
- `CHANGELOG.md` already carries `## [v0.7] - 2026-12-04` (finalized 2026-12-04,
  `962f3b6`): it contains the version-chip and manual-task-mode bullets. The
  recipe-repair bullets (`217471c`, `f7ed52c`) are still under
  `[Unreleased] / Changed` and must be folded into the v0.7 section.
- **version-chip plan** (`1796416554661-version-chip-git-tag.md`): all 9 tasks
  implemented and committed (`76ec9c0` feat tasks 1–7, `9fd0964` doc tasks 8–9).
  Remaining: validation + archival. Docker is unavailable in this WSL2
  environment, so the plan's local docker smoke cannot run here; the
  `BILLCOLLECTOR_VERSION` build-arg wiring is proven at the NAS deploy
  (Stage 5 build log + `docker inspect`).
- **recipe-repair plan** (`1796429545168-recipe-repair-locator-validation.md`):
  tasks 1–10 all committed and pushed (`9e9f0e7` … `c7d3f43`). Remaining:
  full-suite + ruff validation, the live "resume picks up the repair" check
  (never re-run after the fix — the 2026-12-05 live session predated task
  10), and archival. The plan's task-8 doc half (`openwiki code --update` —
  the wiki still says `PROTOCOL_VERSION = 1`, code is v3) is **out of scope
  for this cycle** (see Out of scope).
- Working tree: `.private/notes.txt` modified (trainer step-9 note block),
  trainer plan file untracked (never committed).
- `.kilo` is in the `STRIP` list of `.private/sync_github.sh` — `roadmap/`
  never reaches GitHub.

## Task 1 — introduce `roadmap/` (dev, docs-only)

1. `mkdir .kilo/plans/roadmap`
2. Move the two held plans in:
   - trainer (untracked → plain `mv`):
     `1796512198973-trainer-structural-candidates-review-hold.md`
   - freenet (tracked → `git mv`):
     `1795365759338-freenet-turnstile-gate.md`
3. `.kilo/plans/README.md`:
   - layout section: add **`roadmap/`**: on-hold plans — parked, not in the
     current release scope, picked up by explicit re-plan.
   - new **Roadmap (on hold)** table with one status line each:
     - freenet: Phase 1 done 2026-11-29 (widget resolved, CDP model is the
       blocker); next = Phase 2.1 nodriver probe.
     - trainer: structural capture/trainer candidates + opt-in live review
       hold (protocol v4) — held pending review.
   - Active table: the two remaining plans (recipe-repair, version chip).
4. Update the two path cross-references in completed plans to the new
   `roadmap/` prefix (dangling-ref hygiene):
   `completed/1795982905424-open-plans-status-closeout.md` (line 20),
   `completed/1795368409827-manual-task-mode.md` (lines 10, 1272).
5. Commit via the dev-commits cycle — one doc commit covering steps 1–4 plus
   the `.private/notes.txt` trainer-note change. Push `dev`.

## Task 2 — finalize recipe-repair plan (dev)

1. Validation at the dev tip: `apps/.venv/bin/python -m pytest` (full suite)
   + `ruff check .` — both green.
2. **Live check (gate; recommended):** the plan's task-10 verification —
   with a run paused on a failing step (temporarily break a step, e.g. the
   nuernberger step-7 name), repair the step in the editor → Validate →
   Save → **Resume**: the resume must re-execute the *repaired* step (the
   regression this closes was reproduced live 2026-12-05, before the fix).
   The user may explicitly waive this at the Stage 1 gate — record the
   decision in the plan's status block.
3. Update the plan's status block to "delivered (2026-12-06)", `git mv`
   `1796429545168-recipe-repair-locator-validation.md` to `completed/`,
   update the README (drop the row, extend the "All other plans are
   archived" note). Docs-only commit + push.

## Task 3 — finalize version-chip plan (dev)

1. Validation: covered by Task 2 step 1. The
   docker smoke is not runnable here — note in the status block that the
   build-arg wiring is verified at the Stage 5 NAS deploy.
2. Mark delivered, `git mv`
   `1796416554661-version-chip-git-tag.md` to `completed/`, update the
   README. Docs-only commit + push (may be combined with Task 2 step 3's
   commit if the user prefers one closeout commit).

## Task 4 — CHANGELOG v0.7 finalization (dev, docs-only)

1. Move the `[Unreleased] / Changed` recipe-repair bullet under
   `## [v0.7]` (create the `### Changed` subsection there, below `Added`).
2. Update the heading date to the tag date:
   `## [v0.7] - 2026-12-04` → `## [v0.7] - <tag day>`.
3. Keep an empty `## [Unreleased]` section.
4. Commit + push to `dev` (doc-only, no re-test per the deploy skill).

## Task 5 — v0.7 publication (deploy-skill stages, each user-gated)

**Stage 1 — Pre-promotion validation (user runs; dev must be clean,
`git log --oneline origin/dev..HEAD` empty):**

1. Full pytest + ruff green (Task 2/3 output).
2. Regression harness, full scope:
   `apps/.venv/bin/python tests/run_regression.py --ini
   tests/bc_regression.ini` → expect exit 0. (Exit 3 = a real run holds
   `apps/.bc.lock` — stop it first.)
3. The Task 2 live check, if not waived.
4. Gate: user confirms "proceed to promotion".

**Stage 2 — Promote + tag (only after Stage 1 + explicit confirmation):**

1. `git checkout main`
2. `git fetch origin --prune`
3. `git merge --ff-only origin/main`
4. `git merge --ff-only dev`
5. `git push origin main`
6. Verify: `git diff main dev` empty, tree clean, on `main`.
7. Propose the tag message, e.g.
   `Release v0.7: verifiable recipe repair (protocol v3), git-state version
   chip, manual task mode, dark-theme UI` → after confirmation:
   `git tag -a v0.7 main -m "<message>"` and `git push origin v0.7`.

**Stage 3 — Publish to GitHub (mirror + tag):**

1. `bash .private/sync_github.sh v0.7` (throwaway worktree; re-runs are
   idempotent).
2. Verify (public gate, no code re-test):
   - `git ls-remote github refs/heads/main` → new hash (differs from Gitea
     main by design).
   - `git ls-remote github refs/tags` → `v0.7` present.
   - GitHub `main` file listing: no `.kilo`, `.vscode`, `.private`,
     `openwiki`, `AGENTS.md`, `.openwikiignore`, no
     `.github/workflows/openwiki-update.yml`.
3. Expected side effect: the tag push on the mirror triggers
   `.github/workflows/publish.yml` → GHCR images for `v0.7` + `latest`.

**Stage 4 — Release notes (user opt-in; never automatic):**

1. Draft body = the public CHANGELOG `## [v0.7]` section verbatim
   (sanitized; no private URLs/hosts/tooling). Present the full body plus
   the exact API calls; wait for the user's review.
2. Only after explicit confirmation, create on both lineages (same body):
   - Gitea: `POST <origin base>/api/v1/repos/stefan/BillCollector/releases`
     — Basic auth (`curl -u user:pass`, the whole credential entry).
   - GitHub: `POST https://api.github.com/repos/s-t-e-f-a-n/BillCollector/releases`
     — Bearer, **token part only** (after the colon; the whole entry → 401).
   - Payload in a temp file under `/tmp/kilo`, `curl -d @file`, delete after.
3. Verify: `GET .../releases/tags/v0.7` → 200 on each; tags unchanged.
4. Fallback: credential not API-usable → report, user creates it in the
   web UI.

**Stage 5 — NAS deploy (user opt-in):**

1. Root `.env`: `GIT_BRANCH=v0.7` (pinned tag deploy); `CONSUMER_DIR` +
   `DB_DIR` set.
2. `./deploy_remote.sh` (fetch + reset on the NAS, image build).
3. Verify: remote commit == the v0.7 tag commit; build log shows
   `[INFO] Image version: v0.7`;
   `docker inspect --format '{{index .Config.Env "BILLCOLLECTOR_VERSION"}}'
   billcollector:latest` == `v0.7`; the UI chip renders a clean slate
   `v0.7` (first release with the chip); the next scheduled/manual
   production run succeeds.

## Failure modes / risks

- Stage 2 ff-only fails → `main` diverged → stop and report, never force.
- `sync_github.sh` killed mid-run → `git worktree prune`; a stale local
  copy can leak private paths → the Stage 3 listing check is the safety
   net; re-run the sync (idempotent).
- Version chip: no local docker build possible → the NAS deploy is the
  first real check; a wrong chip is a dev fix through a normal cycle,
  never an edit on `main`.
- A dev regression found after the tag → revert on `dev` → Stage 1 →
  Stage 2 re-promotion (or Stage 6 rollback for the NAS only).

## Out of scope

- The `openwiki code --update` wiki refresh (recipe-repair task 8 doc half —
  the wiki still documents protocol v1, the code is v3; affected pages:
  `openwiki/workflows/pause-repair.md`, `openwiki/architecture/overview.md`,
  `openwiki/architecture/shared-interfaces.md`, `.claims/*.json`). Deferred
  to its own pass after the v0.7 publication; the stale pages do not block
  the release. No hand-edits of generated pages either way (AGENTS.md
  OpenWiki policy).
- freenet Phase 2 (nodriver probe) — parked in `roadmap/`.
- Trainer structural candidates + live review hold (protocol v4) — parked
  in `roadmap/`, held pending review.
- Community recipe library (side-planning in `.private/notes.txt`).
- GitHub Discussion entries (no such routine step exists).
- Any code change — this cycle is docs + validation + promotion only; the
  only code in the promoted tree is what is already committed on `dev`.
