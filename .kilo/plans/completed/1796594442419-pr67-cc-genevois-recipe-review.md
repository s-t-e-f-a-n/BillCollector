# Plan: PR #67 review — CC Genevois recipe (flowcool)

> Status: DELIVERED (2026-12-06) — recipe + CHANGELOG bullet promoted to
> Gitea `main` (ff-only) and published to the GitHub mirror; PR #67 closed
> without merge with the publication-routine close comment. Gitea `dev`/
> `main` `e9b89b06`, mirror `4343f927`, closed 2026-12-06T22:57:01Z.

## PR metadata

- PR: [#67 "Add Playwright recipe for CC Genevois invoices"](https://github.com/s-t-e-f-a-n/BillCollector/pull/67)
- Author: flowcool (recurring contributor; queue siblings #65/#66)
- Head: `a48830107521e34af58202c3196955b37aceb549` (branch
  `flowcool:contrib/recipe-cc_genevois`, fetched as `refs/pr/67`)
- Base (configured): `s-t-e-f-a-n:main` @
  `a2b5ac3ec04f22b2d1583534c5984493c761c230` (current mirror tip); real
  branch point (merge-base with `github/main`):
  `905f43f2dec948a40168cc22c407596150ae5f38` (old pre-strip mirror state;
  head unchanged since 2026-11-22, re-checked 2026-12-06)
- Issue refs: none (recipe lane; no shared interface touched)
- Local state at review (2026-12-06): `dev` =
  `a211629331ba2478b286be9028ef09c09e91f1a7` (clean tree, == `origin/dev`);
  Gitea `main` = `d94d3d7618d867b7134e090f2dd22acd5dc4ad99`;
  `github/main` = `a2b5ac3ec04f22b2d1583534c5984493c761c230`
- Queue position: item 3 of the post-v0.7 GitHub queue (triage plan
  `1796565013382-post-v07-community-triage.md`, Task 3; positions 1–3
  interchangeable); value: Provider coverage.

## Verdict

**Approve** — the contribution is one new recipe file, schema-valid and
inside the C3 surface, with a fail-closed collection design and a stable
source-invoice identity for the incremental keys. Integration is file-level
application onto Gitea `dev` plus the manual CHANGELOG merge. No
maintainer-side content change to the recipe is planned; the CHANGELOG
bullet is maintainer-authored.

## Verified facts

- `validate_recipe` (the PR's own public verification command) on the PR
  head's file: **PASS**, run from the repo root on the `dev` tree with
  `PYTHONPATH=apps` (S1, 2026-12-06).
- `apps/recipes_playwright/recipe-pw__cc_genevois.yaml` is absent on `dev`
  and Gitea `main` → clean addition, no pre-image conflict; no other
  reference to the recipe in `apps/`, `doc/`, or `README.md`. The strings
  "CC Genevois" in `tests/test_bc_vault_exact.py` /
  `tests/test_vault_transport.py` are vault-item-name fixtures (service
  `CC` + user `Genevois` → item "CC Genevois", the exact-match contract) —
  the same naming convention the recipe follows, not a collision.
- `download_all` step conforms to the contract
  (`doc/RECIPE_METHODS.md` §3): exactly two methods (page locator +
  action), `key_attribute: data-bc-invoice-key` non-empty, `max_items: 200`
  (1..200, the cap), `timeout_ms: 600000` (1..600000, the cap),
  `event_window_ms: 10000` (1..10000, the cap, < `timeout_ms`),
  `incremental: true`, no `allow_empty` (fail-closed on an empty listing),
  no `unpack` (direct PDF download).
- `incremental: true` is daemon-supported (`apps/billcollector/
  collection.py`, issue #50); the legacy batch runner rejects it before
  any click (documented, `doc/RECIPE_AUTHORING.md`).
- The step-8 `evaluate` expression (public Playwright `Page.evaluate`,
  open surface per `doc/RECIPE_METHODS.md` §2 — same usage as the merged
  Freebox/Fulli recipes) parses (`node --check`) and does bounded DOM work
  only: binds `data-bc-invoice-key` from the table row's second cell
  (`row.cells[1]`, the displayed invoice number) to each
  `div.svg-link__block[title="Télécharger"]` control, with fail-closed
  throws (`No invoice controls`, `Missing invoice number`) and a
  `MutationObserver` re-bind for dynamically added rows. No network,
  storage, form, or credential access.
- Variables: `{{USERNAME}}`/`{{PASSWORD}}` only (the two supported
  placeholders). No secrets in the file; the copyright header matches the
  #65/#66 convention and `LICENSE` exists at the repo root on `dev` and the
  mirror.
- The recipe YAML is byte-identical to the cited upstream source
  (`flowcool/billcollector-recipes@4d48f99e898f134edc1751bfa430219781dc6c2a`,
  `playwright/cc_genevois/recipe-pw__cc_genevois.yaml`) plus the added
  4-line MIT attribution header (verified by fetch + diff, S1).
- AI assistance disclosed in the PR body; Merge Danger stated (two-way
  door: revert the recipe addition; blast radius: the `cc_genevois`
  recipe).
- PR commits: `8cacc591596ef213bd5d99a58394bb7fb96cd794` (fork base —
  orphaned public-history commit, a recommit of a sanitized tip; 118 files
  / −30,583 lines of maintainer-private paths; current-history counterpart
  `6107ea7c01f1614969d95e19cf2da841ef7352cd`, same message and parent
  `905f43f2`) and `a4883010` (the recipe file, +93 lines — the only author
  content).
- The 118 files deleted in the `905f43f2...refs/pr/67` diff are all
  maintainer-private paths (`.kilo/`, `.private/`, `openwiki/`,
  `AGENTS.md`, `.openwikiignore`, `.vscode/`,
  `.github/workflows/openwiki-update.yml`) and are already absent from the
  `github/main` tip (checked file by file) → fork-behind-base comparison
  artifacts, not author content.
- Cross-PR: no file overlap with the other open PRs (#72 is a different
  recipe file; #60/#62/#64/#68/#71 are engine/build changes); the recipe
  consumes only existing engine surface (the `incremental` download keys,
  issue #50, merged and documented).

## Code review findings

- F1 (info): the PR head tree = fork base + one file. Integration applies
  only the recipe file (selective integration; the PR head is never
  merged — the Gitea lineage is untouched by the PR ref).
- F2 (info, design): the collection is fail-closed end to end: graceful
  optional cookie dismiss, a fail-closed guard on a malformed or empty
  invoice listing (step 8 throws before any download), bounded
  `download_all` (200 items / 10 min), and the stable source-invoice
  identity `data-bc-invoice-key` (the displayed invoice number) is exactly
  what the `incremental` dedup identity needs — a second run only
  downloads newly listed invoices (author's synthetic replay: 2 invoices
  first run, 0 second).
- F3 (info, evidence boundary): the PR's synthetic replay (fixture pages;
  2 invoices first run, 0 second; separate profiles, temporary db,
  isolated netns) comes from the author's `billcollector-recipes` repo and
  is not reproducible here (no CC Genevois credentials). The reproducible
  gates are `validate_recipe` (PASS) plus the S5 regression suite.
- F4 (info): several arguments sit at the contract caps (max_items 200,
  timeout_ms 600000, event_window_ms 10000) — inside the documented
  contract, no action.
- F5 (info): step 6 submits via `button[type='submit']` and step 7
  disambiguates the history link with `:text-is('Factures')`; the author's
  fixture replay covers the current page shape, and the standard
  recipe-repair cycle applies if the portal DOM changes (same exposure as
  the merged #65/#66).

## Risks

- Head drift: S4 preflight re-checks `git ls-remote github
  refs/pull/67/head` against `a48830107521e34af58202c3196955b37aceb549`; a
  moved head re-runs S1.
- `dev` drift: the only candidate is a new file, so a pre-image conflict
  cannot arise; re-checked at S4 anyway.
- Live-portal behavior (CC Genevois DOM changes) is not covered by the
  fixture replay; a first real user run may enter the standard
  recipe-repair cycle.

## Integration plan (per file)

| File | Action | Notes |
|---|---|---|
| `apps/recipes_playwright/recipe-pw__cc_genevois.yaml` | apply from `refs/pr/67` | the only PR content; new file, +93, byte-identical to the PR head |
| 118 private-path deletions (`.kilo/`, `.private/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`, `.vscode/`, `.github/workflows/openwiki-update.yml`) | skip | comparison artifacts; absent from the mirror tip, present on `dev`; never applied |
| `CHANGELOG.md` | manual (maintainer-side) | merge one bullet into the existing `## [Unreleased]` → `### Added` (next to the Freebox/Fulli bullets): CC Genevois recipe (PR #67, flowcool) — collects the listed invoice history from the subscriber area; each invoice is keyed by its source invoice identity (the displayed invoice number) and the PDFs are downloaded with the bounded `download_all` action using opt-in incremental download keys |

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
user-confirmed at the S5 gate (2026-12-06, "Confirm VALIDATED + skip").
No Docker build / canary / smoke run was triggered for this recipe-only
change.

## Out of scope

- Live CC Genevois portal verification (no credentials; fixture-replay
  evidence is the author's, F3).
- The remaining queue items (#72, #60, #68, #71, #62, #64 per the triage
  plan Task 3).

## Open questions

- None — S7 delivered (2026-12-06): committed, promoted, mirrored, PR
  closed. S6 docs = the CHANGELOG bullet (content user-confirmed at the S3
  gate, applied in S4); no README / CONTRIBUTING change (matches the
  #65/#66 precedent; the README does not list providers).

## Stage log

- S1 (2026-12-06): review complete; findings F1–F5; head
  `a48830107521e34af58202c3196955b37aceb549` (unchanged vs remote);
  `validate_recipe` PASS.
- S2 (2026-12-06): plan doc committed to `origin/dev`; verdict approve;
  status AWAITING-DECISION.
- S3 (2026-12-06): proposal confirmed as-is (user gate). Apply = one new
  recipe file from the PR head; skip = 118 private-path deletions (fork-
  behind-base artifacts); manual = one maintainer-authored CHANGELOG bullet
  under `## [Unreleased]` → `### Added`; 3 commits planned (feat / doc
  changelog / doc plans).
- S4 (2026-12-06): preflight green (on `dev`, clean tree, head
  `a4883010…` unchanged, file absent on `dev` = clean addition). Applied
  `apps/recipes_playwright/recipe-pw__cc_genevois.yaml` (93 lines, blob
  `3f39b709`, byte-identical to the PR head) and the confirmed CHANGELOG
  bullet. Tree left dirty (uncommitted) for S5 validation. Status
  INTEGRATING.
- S5 (2026-12-06): all code checks green on the exact dirty tree.
  `validate_recipe` PASS (ok=True, service `cc_genevois`, 9 steps). Full
  regression `tests/run_regression.py --ini tests/bc_regression.ini` →
  VERDICT: PASS (7 scenarios, exactly 8 PDFs, runner exit 0). No Python
  changed (only `.yaml` + `.md`) → ruff/bandit nothing new. Deployment
  validation not deployment-relevant → skip user-confirmed. Status
  VALIDATED.
- S7 (2026-12-06): prerequisite green (tree byte-identical to the
  S5-validated dirty tree — recipe blob `3f39b709`, the single confirmed
  CHANGELOG bullet, no other change; PR head `a4883010…` unchanged;
  deployment skip user-confirmed at S5). Commits `e6fad88d` (recipe) +
  `e9b89b06` (CHANGELOG bullet) pushed to Gitea `dev`; promoted to Gitea
  `main` ff-only (`d94d3d76` → `e9b89b06`, `diff main dev` empty); GitHub
  mirror `sync_github.sh` → `4343f927` (public gate PASS: no private paths,
  `.github` = ISSUE_TEMPLATE + `workflows/publish.yml` only, recipe +
  bullet present). PR #67 closed **without merge** at 2026-12-06T22:57:01Z
  with the user-confirmed close comment (id `7466575979`). No related
  issues to close (the PR references none). Status DELIVERED.
