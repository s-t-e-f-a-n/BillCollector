# Plan: PR #66 review — Fulli recipe (flowcool)

> Status: DELIVERED (2026-12-06) — recipe + CHANGELOG bullet promoted to
> Gitea `main` (ff-only) and published to the GitHub mirror; PR #66 closed
> without merge with the publication-routine close comment. Gitea `dev`/
> `main` `d94d3d76`, mirror `a2b5ac3e`, closed 2026-12-06T21:38:46Z.

## PR metadata

- PR: [#66 "Add Playwright recipe for Fulli toll invoices"](https://github.com/s-t-e-f-a-n/BillCollector/pull/66)
- Author: flowcool (recurring contributor; queue siblings #65/#67)
- Head: `5e9a86097da082df80fc8bc64d0e180fbcaa6a54` (branch
  `flowcool:contrib/recipe-fulli`, fetched as `refs/pr/66`)
- Base (configured): `s-t-e-f-a-n:main`; real branch point (merge-base
  with `github/main`): `905f43f2dec948a40168cc22c407596150ae5f38` (old
  pre-strip mirror state; the configured base moved to the current mirror
  tip by a 2026-12-06T19:42Z base update, head unchanged since 2026-11-22)
- Issue refs: none (recipe lane; no shared interface touched)
- Local state at review (2026-12-06): `dev` =
  `db0947c673c32e33d38a1479720a753582b87092` (clean tree, == `origin/dev`);
  Gitea `main` = `10e3d1f7cc8b29078bb4d1c25202acc6f497e38b`;
  `github/main` = `d192c7f757e8825882315bdd50afad6430363e33`
- Queue position: item 2 of the post-v0.7 GitHub queue (triage plan
  `1796565013382-post-v07-community-triage.md`, Task 3; positions 1–3
  interchangeable); value: Provider coverage.

## Verdict

**Approve** — the contribution is one new recipe file, schema-valid and
inside the C3 surface, with a fail-closed collection design. Integration is
file-level application onto Gitea `dev` plus the manual CHANGELOG merge.
No maintainer-side content change to the recipe is planned (unlike the
#65 rename); the CHANGELOG bullet is maintainer-authored.

## Verified facts

- `validate_recipe` (the PR's own public verification command) on the PR
  head's file: **PASS**, run from the repo root on the `dev` tree with
  `PYTHONPATH=apps` (S1, 2026-12-06).
- `apps/recipes_playwright/recipe-pw__fulli.yaml` is absent on `dev` →
  clean addition, no pre-image conflict; no other `fulli` references in
  `apps/`, `tests/`, `doc/`, or `README.md` (no name collision).
- `click_until_absent` step conforms to the contract
  (`doc/RECIPE_METHODS.md` §3): exactly two methods (page locator +
  action), `progress_selector` non-empty, `max_clicks: 20` (1..100),
  `timeout_ms: 120000` (1..120000, the cap).
- `download_all` step conforms to the contract: exactly two methods,
  `key_attribute: data-bc-invoice-key` non-empty, `max_items: 200`
  (1..200, the cap), `timeout_ms: 600000` (1..600000, the cap),
  `event_window_ms: 10000` (1..10000, the cap, < `timeout_ms`),
  `incremental: true`, no `allow_empty` (fail-closed on an empty listing),
  no `unpack` (direct PDF download).
- `incremental: true` is daemon-supported (`apps/billcollector/
  collection.py`, issue #50); the legacy batch runner rejects it before
  any click (documented, `doc/RECIPE_AUTHORING.md`).
- The step-11 `evaluate` expression (public Playwright `Page.evaluate`,
  open surface per `doc/RECIPE_METHODS.md` §2 — same usage as the just
  merged Freebox recipe) parses (`node --check`) and does bounded DOM work
  only: reads the visible invoice rows, binds
  `data-bc-invoice-key = YYYY-MM` per link from the accent-stripped French
  month label (`.InvoiceInfo-list-item-period` text nodes, NFD normalize +
  combining-mark strip), with fail-closed throws (`Invoice pagination
  incomplete`, `Missing invoice period`, `Ambiguous invoice period`). No
  network, storage, form, or credential access.
- Variables: `{{USERNAME}}`/`{{PASSWORD}}` only (the two supported
  placeholders). No secrets in the file; the copyright header matches the
  #65 convention. No new network exposure; no shared-interface change.
- AI assistance disclosed in the PR body; Merge Danger stated (two-way
  door: revert the recipe addition; blast radius: the `fulli` recipe).
- PR commits: `8cacc591596ef213bd5d99a58394bb7fb96cd794` (fork base —
  orphaned public-history commit, a recommit of a sanitized tip;
  current-history counterpart `6107ea7c01f1614969d95e19cf2da841ef7352cd`,
  same message and parent `905f43f2`) and `5e9a8609` (the recipe file,
  +128 lines — the only author content).
- The 118 files deleted in the `905f43f2...refs/pr/66` diff are all
  maintainer-private paths (`.kilo/`, `.private/`, `openwiki/`,
  `AGENTS.md`, `.openwikiignore`, `.vscode/`,
  `.github/workflows/openwiki-update.yml`) and are already absent from the
  `github/main` tip → fork-behind-base comparison artifacts, not author
  content.
- Cross-PR: no file overlap with the other open PRs (#67/#72 are
  different recipe files; #60/#62/#64/#68/#71 are engine/build changes);
  the recipe consumes only existing engine surface (the `incremental`
  download keys, issue #50, merged and documented).

## Code review findings

- F1 (info): the PR head tree = fork base + one file. Integration applies
  only the recipe file (selective integration; the PR head is never
  merged — the Gitea lineage is untouched by the PR ref).
- F2 (info, design): the collection is fail-closed end to end: graceful
  optional steps (cookie banners ×2, stale-session re-login), bounded
  pagination (20 pages / 120 s), a completeness guard (zero visible links
  or remaining `visually-hidden` rows → throw), month parsing that throws
  on any non-French-month label, a duplicate-month-key throw, and a
  fail-closed empty listing (no `allow_empty`). The `YYYY-MM` billing-month
  key is stable across runs, which is exactly what the `incremental`
  dedup identity needs.
- F3 (info, evidence boundary): the PR's synthetic replay (fixture pages;
  3 invoices first run, 0 second; separate profiles, temporary db,
  isolated netns) comes from the author's `billcollector-recipes` repo and
  is not reproducible here (no Fulli credentials). The reproducible gates
  are `validate_recipe` (PASS) plus the S5 regression suite.
- F4 (info): several arguments sit at the contract caps (max_items 200,
  timeout_ms 600000, event_window_ms 10000, click timeout 120000) — inside
  the documented contract, no action.

## Risks

- Head drift: S4 preflight re-checks `git ls-remote github
  refs/pull/66/head` against `5e9a86097da082df80fc8bc64d0e180fbcaa6a54`; a
  moved head re-runs S1.
- `dev` drift: the only candidate is a new file, so a pre-image conflict
  cannot arise; re-checked at S4 anyway.
- Live-portal behavior (Fulli DOM changes) is not covered by the fixture
  replay; a first real user run may enter the standard recipe-repair cycle.

## Integration plan (per file)

| File | Action | Notes |
|---|---|---|
| `apps/recipes_playwright/recipe-pw__fulli.yaml` | apply from `refs/pr/66` | the only PR content; new file, +128, byte-identical to the PR head |
| 118 private-path deletions (`.kilo/`, `.private/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`, `.vscode/`, `.github/workflows/openwiki-update.yml`) | skip | comparison artifacts; absent from the mirror tip, present on `dev`; never applied |
| `CHANGELOG.md` | manual (maintainer-side) | merge one bullet into the existing `## [Unreleased]` (Added, next to the Freebox bullet): Fulli recipe (PR #66, flowcool) — collects the complete toll-invoice history across the paginated history pages, each invoice keyed by its billing month (French month labels), downloaded with the bounded `download_all` action using opt-in incremental download keys |

Expected conflicts: none (new file; the CHANGELOG merge is manual).

## Validation plan (S5, on the exact dev tree)

- PR unit tests: none shipped (recipe-only PR).
- CheckRecipe / schema: `validate_recipe` on the applied file → PASS
  (re-run after application).
- Full regression: `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → exit 0 (7 scenarios / 8 PDFs, VERDICT: PASS).
- ruff (F821, E4/E7/E9) + bandit on changed files → nothing new (no Python
  changes; YAML is not linted).
- Scope: recipe-only → CheckRecipe/schema validation + regression (skill
  S5 scope rule).

## Deployment validation

Not deployment-relevant (no `Dockerfile`, `.dockerignore`,
`install_docker-image.sh`, `deploy_remote.sh`, `BillCollector.sh` or app
runtime configuration change) → skipped per the S5 trigger rule. Skip
user-confirmed at the S5 gate (2026-12-06, "Confirm VALIDATED"). No Docker
build / canary / smoke run was triggered for this recipe-only change.

## Out of scope

- Live Fulli portal verification (no credentials; fixture-replay evidence
  is the author's, F3).
- The remaining queue items (#67 CC Genevois is next-eligible per the
  triage plan Task 3; then #72, #60, #68, #71, #62, #64).

## Open questions

- None at S5. Tree is validated and still dirty (uncommitted) for the S7
  commit gate. S6 docs = the CHANGELOG bullet (applied in S4); no README /
  CONTRIBUTING change (matches the #65 precedent; the README does not list
  providers).

## Stage log

- S1 (2026-12-06): review complete; findings F1–F4; head
  `5e9a86097da082df80fc8bc64d0e180fbcaa6a54` (unchanged vs remote);
  `validate_recipe` PASS.
- S2 (2026-12-06): plan doc committed to `origin/dev`; verdict approve;
  status AWAITING-DECISION.
- S3 (2026-12-06): proposal confirmed as-is (user gate). Apply = one new
  recipe file from the PR head; skip = 118 private-path deletions + 5
  fork-drift recipe files; manual = one maintainer-authored CHANGELOG bullet
  under `## [Unreleased]` → `### Added`; 3 commits planned (feat / doc
  changelog / doc plans).
- S4 (2026-12-06): preflight green (on `dev`, clean tree, head
  `5e9a8609…` unchanged, file absent on `dev` = clean addition). Applied
  `apps/recipes_playwright/recipe-pw__fulli.yaml` (128 lines, byte-identical
  to the PR head) and the CHANGELOG bullet. Tree left dirty (uncommitted)
  for S5 validation. Status INTEGRATING.
- S5 (2026-12-06): all code checks green on the exact dirty tree.
  `validate_recipe` PASS (ok=True, service `fulli`, 12 steps). Full
  regression `tests/run_regression.py --ini tests/bc_regression.ini` →
  VERDICT: PASS (7 scenarios, exactly 8 PDFs, exit 0). No Python changed
  (only `.yaml` + `.md`) → ruff/bandit nothing new. Deployment validation
  not deployment-relevant → skip user-confirmed. Status VALIDATED.
- S6 (2026-12-06): docs confirmed — the CHANGELOG bullet is the only doc
  change (applied in S4); no README/CONTRIBUTING change (matches the #65
  precedent; the README does not list providers).
- S7 (2026-12-06): commits `d77a47c1` (recipe) + `d94d3d76` (CHANGELOG
  bullet) pushed to Gitea `dev`; promoted to Gitea `main` ff-only
  (`10e3d1f7` → `d94d3d76`, `diff main dev` empty); GitHub mirror
  `sync_github.sh` → `a2b5ac3e` (public gate PASS: no private paths,
  `.github` = ISSUE_TEMPLATE + `workflows/publish.yml` only, recipe +
  bullet present). PR #66 closed **without merge** at 2026-12-06T21:38:46Z
  with the user-confirmed close comment (id `7465425996`). No related
  issues to close (the PR references none). Status DELIVERED.
