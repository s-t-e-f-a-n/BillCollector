# Plan: PR #65 review — Freebox recipe (flowcool)

> Status: DELIVERED (2026-12-06) — S7 complete: commits on Gitea `dev`/
> `main`, GitHub mirror synced, PR #65 closed without merge (close comment
> posted 2026-12-06T20:11:46Z).

## PR metadata

- PR: [#65 "Add Playwright recipe for Freebox invoices"](https://github.com/s-t-e-f-a-n/BillCollector/pull/65)
- Author: flowcool (recurring contributor; queue siblings #66/#67)
- Head: `d1f51e49cb28b63f568ce9c14094797a798f4298` (branch
  `flowcool:contrib/recipe-free`, fetched as `refs/pr/65`)
- Base: `s-t-e-f-a-n:main` @ `72e78aab3ff209792ee0cb65e5650872ec2b103e`
  (== current `github/main` at review time)
- Issue refs: none (recipe lane is the low-barrier contribution path; no
  shared interface touched)
- Created 2026-11-22; last updated 2026-12-06 (before this review)
- Local state at review (2026-12-06): `dev` =
  `3866e6ebc755bf056b9f5003f9d6d157cab9a0c2` (clean tree, == `origin/dev`);
  Gitea `main` = `ebfe7026a5b67a08ad51cc8565a4903748ef66d5`;
  `github/main` = `72e78aab3ff209792ee0cb65e5650872ec2b103e`
- Queue position: item 1 of the post-v0.7 GitHub queue (triage plan
  `1796565013382-post-v07-community-triage.md`, Task 3); value: Provider
  coverage.

## Verdict

**Approve** — with maintainer-side changes: rename the recipe to
`freebox` (file `recipe-pw__freebox.yaml` and `serviceName: freebox`;
user instruction 2026-12-06) and the CHANGELOG `Unreleased` merge. The
contribution is one new recipe file, schema-valid and inside the C3
surface; integration is file-level application onto Gitea `dev`.

## Verified facts

- `validate_recipe` (the PR's own public verification command) on the PR
  head's file: **PASS**, run from the repo root on the `dev` tree with
  `PYTHONPATH=apps`.
- `apps/recipes_playwright/recipe-pw__free.yaml` (the PR's file name) and
  `recipe-pw__freebox.yaml` are both absent on `dev` → clean addition, no
  pre-image conflict.
- The recipe file name is derived from the task service name
  (`recipe_filename_for`, `apps/billcollector/config.py`: lowercased,
  spaces → underscores), so the rename to `freebox` is file + `serviceName`
  together; the task service, the Vaultwarden item name
  (`freebox <user>`) and the recipe `serviceName` all read `freebox`.
- `download_all` step conforms to the schema's strict form: exactly two
  methods (page locator + action), `key_attribute: data-bc-invoice-key`
  non-empty, `max_items: 200` (≤ 200), `timeout_ms: 600000` (≤ 600000),
  `event_window_ms: 10000` (≤ 10000, < `timeout_ms`), no `unpack`,
  `incremental: true`.
- `incremental: true` is schema-allowed and daemon-supported
  (`apps/billcollector/collection.py`, issue #50, commit `ca72481`); the
  legacy batch runner rejects it before any click (documented,
  `doc/RECIPE_AUTHORING.md:214`).
- Methods used (`goto`, `locator`, `fill`, `click`, `evaluate`,
  `download_all`) are inside the C3 surface (`doc/RECIPE_METHODS.md` §2:
  public API of the pinned `playwright==1.63.0` reachable from `Page`;
  `download_all` is the reserved bounded-collection action).
- The two `evaluate` expressions do bounded DOM work only: open every
  `div.listblock.accordion.closed` year, then bind `data-bc-invoice-key`
  per invoice link from the French month label (`span.col`, NFD-normalized)
  with fail-closed throws (`No invoice controls`, `Missing invoice period`,
  `Ambiguous invoice period`). No network, storage, or credential access.
- No secrets in the file (credentials only via `{{USERNAME}}`/
  `{{PASSWORD}}`, the two supported placeholders); no new network exposure;
  no shared-interface change (contract consumed, not modified).
- PR commits: `8cacc59` (fork base — orphaned public-history commit, a
  recommit of a sanitized tip; current-history counterpart `6107ea7`, same
  message and parent `905f43f2`; differs only by the 118 stripped private
  files) and `d1f51e4` (the recipe file, +82 lines — the only author
  content).
- The 118 files deleted in the `905f43f2...refs/pr/65` diff (merge-base
  `905f43f2dec948a40168cc22c407596150ae5f38`) are all maintainer-private
  paths (`.kilo/`, `.private/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`,
  `.vscode/`, `.github/workflows/openwiki-update.yml`) and are already
  absent from the `github/main` tip → fork-behind-base comparison
  artifacts, not author content.

## Code review findings

- F1 (info): the PR head tree = fork base + one file. Integration applies
  only the recipe file (selective integration; the PR head is never
  merged — the Gitea lineage is untouched by the PR ref).
- F2 (info, pre-existing, ours): `doc/RECIPE_METHODS.md` §3's
  `download_all` argument table omits `incremental` (it is in the schema
  and `collection.py`, documented in `doc/RECIPE_AUTHORING.md` "Opt-in
  incremental downloads"). Doc gap on the maintainer side; not a blocker.
- F3 (info, pre-existing, out of scope): older mirror-history commits (e.g.
  merge-base `905f43f2`) still carry private paths; the current
  `github/main` tip is clean (sync STRIP works at the tip). Not a PR
  concern; recorded for completeness.
- F4 (note): `incremental: true` is daemon-only; a legacy batch runner
  rejects the step before any click (documented). Deployment mode is the
  daemon — acceptable, no action.
- F5 (evidence boundary): the PR's synthetic replay (fixture pages; 2
  invoices first run, 0 second; isolated profiles/db/netns) comes from the
  author's `billcollector-recipes` repo and is not reproducible here (no
  Freebox credentials). The reproducible gate is `validate_recipe` (PASS)
  plus the S5 regression suite.

## Risks

- Head drift: S4 preflight re-checks `git ls-remote github
  refs/pull/65/head` against `d1f51e49cb28b63f568ce9c14094797a798f4298`; a
  moved head re-runs S1.
- `dev` drift: the only candidate is a new file, so a pre-image conflict
  cannot arise; re-checked at S4 anyway.
- Live-portal behavior (Freebox DOM changes) is not covered by the fixture
  replay; a first real user run may enter the standard recipe-repair cycle.

## Integration plan (per file)

| File | Action | Notes |
|---|---|---|
| `apps/recipes_playwright/recipe-pw__freebox.yaml` | apply from `refs/pr/65` (PR file name `recipe-pw__free.yaml`) + maintainer-side rename | the only PR content; new file, +82. Maintainer-side changes (user instruction 2026-12-06): file name → `recipe-pw__freebox.yaml`; `serviceName: free` → `serviceName: freebox` |
| 118 private-path deletions (`.kilo/`, `.private/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`, `.vscode/`, `.github/workflows/openwiki-update.yml`) | skip | comparison artifacts; absent from the mirror tip, present on `dev`; never applied |
| `CHANGELOG.md` | manual (maintainer-side) | merge one bullet into the existing `## [Unreleased]` (Added): Freebox recipe (PR #65, flowcool), daemon `download_all` with `incremental` keys |
| `doc/RECIPE_METHODS.md` | manual, optional (F2) | add `incremental` (boolean, opt-in incremental download keys, issue #50) to the `download_all` argument table — decide at S3 |

Expected conflicts: none (new file; the CHANGELOG merge is manual).

## Validation plan (S5, on the exact dev tree)

- PR unit tests: none shipped (recipe-only PR).
- CheckRecipe / schema: `validate_recipe` on the applied file (renamed,
  `serviceName: freebox`) → PASS (re-run after application).
- Full regression: `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → exit 0 (7 scenarios / 8 PDFs, VERDICT: PASS).
- ruff (F821, E4/E7/E9) + bandit on changed files → nothing new (no Python
  changes; YAML is not linted).
- Scope: recipe-only → CheckRecipe/schema validation + regression (skill
  S5 scope rule).

## Deployment validation

Not deployment-relevant (no `Dockerfile`, `.dockerignore`,
`install_docker-image.sh`, `deploy_remote.sh`, `BillCollector.sh` or app
runtime configuration change) → skipped per the S5 trigger rule, recorded
2026-12-06 (S5); the skip is user-confirmed at the S5 gate.

## Validation results (S5, 2026-12-06, on the applied dev tree)

- `validate_recipe` on `apps/recipes_playwright/recipe-pw__freebox.yaml`
  (renamed, `serviceName: freebox`): **PASS** (the PR's own public
  verification command).
- Full regression `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` (repo root, venv): **VERDICT: PASS** — 7/7
  pair expectations matched (testhappy×3 success, testgraceful success,
  testbadlogin / testempty / testdlfail failure as expected), exactly the
  8 expected downloads.
- ruff (F821, E4/E7/E9) + bandit on changed files: nothing to lint (no
  Python changes; YAML + two md files).

## Out of scope

- Live Freebox portal verification (no credentials; fixture-replay
  evidence is the author's, F5).
- The F2 doc gap (unless accepted at S3) and the F3 mirror-history
  observation.
- The remaining queue items (#66/#67 next per the triage plan Task 3).

## Open questions

- (Resolved at S3, 2026-12-06): the `incremental` row (F2) is folded into
  this integration; the CHANGELOG bullet wording was confirmed as proposed.

## Stage log

- S1 (2026-12-06): review complete; findings F1–F5; head
  `d1f51e49cb28b63f568ce9c14094797a798f4298`; `validate_recipe` PASS.
- S2 (2026-12-06): plan doc committed `62a9730`, pushed to `origin/dev`;
  verdict approve; user instruction: rename the recipe to `freebox`
  (file + `serviceName`).
- S3 (2026-12-06): exact proposal confirmed as-is (renamed recipe,
  CHANGELOG Added bullet, F2 `incremental` row, three commits).
- S4 (2026-12-06): preflight green (clean tree; head unchanged
  `d1f51e49...`; `recipe-pw__free.yaml` and `recipe-pw__freebox.yaml` both
  absent on dev). Applied to the dev working tree, uncommitted:
  `recipe-pw__freebox.yaml` (diff vs PR head = the `serviceName` line
   only), the CHANGELOG `Added` bullet, the RECIPE_METHODS `incremental`
   row.
- S5 (2026-12-06): validation green on the applied tree — `validate_recipe`
  PASS; regression VERDICT: PASS (7/7 pairs, 8 PDFs); lint no-op (no
  Python); deployment validation recorded as not deployment-relevant.
  Status: VALIDATED. S6 docs are the S3-confirmed CHANGELOG bullet +
  RECIPE_METHODS row already in the tree; results recorded here.
- S6 (2026-12-06): the S3-confirmed docs (CHANGELOG `Added` bullet,
  RECIPE_METHODS `incremental` row) are the applied tree content; no
  further doc changes needed. Gate passed.
- S7 (2026-12-06): commits `78179d53` (recipe, renamed `freebox`),
  `760b66d1` (CHANGELOG bullet), `baf04dd8` (RECIPE_METHODS `incremental`
  row) pushed to `origin/dev`; promoted ff-only to `origin/main`
  (`10e3d1f7`); mirrored via `sync_github.sh` — `github/main` =
  `d192c7f7`, public gate passed (recipe present on the mirror, no
  private paths at the tip). Close comment posted (text user-confirmed
  2026-12-06, comment
  https://github.com/s-t-e-f-a-n/BillCollector/pull/65#issuecomment-7464069304);
  PR #65 closed without merge 2026-12-06T20:11:46Z. No related issues to
  close (the PR references none). Plan doc archived to `completed/`.
