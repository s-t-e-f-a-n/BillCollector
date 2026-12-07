# Plan: PR #72 review — NetCologne MeineKundenwelt recipe (andywcgn)

> Status: DELIVERED (2026-12-07) — S7: commits `2a78e84` (recipe) +
> `d8d734d` (CHANGELOG) pushed to Gitea `dev`, promoted ff-only to Gitea
> `main` (`d8d734d`), GitHub mirror `a172f43` (public gate PASS); PR #72
> closed without merge at 2026-12-07T06:14:09Z with the user-confirmed
> close comment (id `7473585358`); no related issues to close.

## PR metadata

- PR: [#72 "feat: add Playwright recipe for NetCologne MeineKundenwelt to
  download latest invoice"](https://github.com/s-t-e-f-a-n/BillCollector/pull/72)
- Author: andywcgn (new contributor; first PR)
- Head: `07fd9093c36db4ba031a8aed078e0ea9f7f6bc36` (fetched as `refs/pr/72`;
  re-checked 2026-12-06, unchanged)
- Base (configured): `s-t-e-f-a-n:main` @
  `4343f927c5f96f4603b515616f78069e8a3d93f6` (current mirror tip); real branch
  point (merge-base with `github/main`):
  `0a81a8cec77ec2b8096fb6b7470bbecb3d96965a` (pre-strip mirror state that still
  carried the maintainer-private paths)
- Issue refs: none (recipe lane; no shared interface touched)
- Local state at review (2026-12-06): `dev` =
  `652bcbec1ca1c6087b0ed9aeded70f795bf7d538` (clean tree, == `origin/dev`);
  Gitea `main` = `e9b89b06d171964e430862fd9251bcd3b118a444`;
  `github/main` = `4343f927c5f96f4603b515616f78069e8a3d93f6`
- Queue position: item 4 of the post-v0.7 GitHub queue (triage plan
  `1796565013382-post-v07-community-triage.md`, Task 3); value: Provider
  coverage.

## Verdict

**Approve** — the contribution is one new recipe file, schema-valid and inside
the C3 surface, using a graceful login flow and a two-step `expect_download`
download of the latest invoice. Integration is file-level application onto
Gitea `dev` plus the manual CHANGELOG merge. No maintainer-side content change
to the recipe is planned; the CHANGELOG bullet is maintainer-authored.

## Verified facts

- `validate_recipe` (the PR's own public verification command) on the PR head's
  file: **PASS** (ok=True, service `netcologne`, 9 top-level steps incl. the
  nested `expect_download` body), run from the repo root on the `dev` tree with
  `PYTHONPATH=apps` (S1, 2026-12-06). The C3 method-chain gate
  (`validate_method_recipe`) accepts every method in the chain, including the
  `first` locator continuation and the no-argument `expect_download`.
- `apps/recipes_playwright/recipe-pw__netcologne.yaml` is absent on `dev` and
  Gitea `main` → clean addition, no pre-image conflict; no other reference to
  `netcologne` in `apps/` on `dev`.
- The download is the two-step `expect_download` pattern the runner implements
  end to end (`apps/BillCollectorServices_pw.py:313-319` wraps the nested steps
  in `page.expect_download()` and saves the result): step 7 clicks the
  `btn-landline-download` control (`.first()` to disambiguate), step 8 opens
  the download window, and the nested step 9 triggers the
  `link-billing-download-invoice-landline-pdf` PDF link. The nested step uses
  only `locator` / `first` / `click` — no bounded-collection action, which the
  runner rejects when nested (`BillCollectorServices_pw.py:287-293`).
- The login flow is graceful by design: steps 2–5 (cookie-banner dismiss,
  customer number, password, submit) all carry `graceful: true`, so an
  already-authenticated session (no login form visible) continues instead of
  aborting; step 6 unconditionally `goto`s `/rechnungen`. This matches the PR
  body's "logged-in and logged-out states via graceful login steps".
- Variables: `{{USERNAME}}` / `{{PASSWORD}}` only (the two supported
  placeholders). No secrets in the file. The `$schema: recipe-pw-schema.yaml`
  header is the majority convention in `apps/recipes_playwright/` (1und1, buhl,
  datev, freenet_mobilfunk, kabeldeutschland, nuernberger, winsim).
- The step descriptions are in German (the portal is German); this is a
  display-only field and does not affect execution.
- PR commits: `20f18de` (fork base — a recommit that removes the 121
  maintainer-private files; an orphaned public-history artifact) and `07fd909`
  (the recipe file, +78 lines — the only author content).
- The 121 files deleted in the `0a81a8c...refs/pr/72` diff are all
  maintainer-private paths (`.kilo/`, `.private/`, `openwiki/`, `AGENTS.md`,
  `.openwikiignore`, `.vscode/`, `.github/workflows/openwiki-update.yml`) and
  are already absent from the `github/main` tip (checked file by file) →
  fork-behind-base comparison artifacts, not author content.
- Process: the PR body states the intended behavior (latest-invoice download,
  graceful login) and verification ("Tested 2026/12"); no linked issue
  (expected for the recipe lane); no secrets; no new network exposure beyond
  the public portal; no shared interface changed. AI assistance and a
  Merge-Danger statement are not in the body (a minor process nit for a new
  contributor, F5) — not a blocker.
- Cross-PR: no file overlap with the other open PRs (#71 / #68 / #64 / #62 /
  #60 are ntfy / build / engine changes; the remaining queue recipes are
  different files); the recipe consumes only existing engine surface
  (`expect_download`, `first`, `graceful`).

## Code review findings

- F1 (info): the PR head tree = fork base + one file. Integration applies only
  the recipe file (selective integration; the PR head is never merged — the
  Gitea lineage is untouched by the PR ref).
- F2 (info, design): the download targets the single latest invoice (not a
  history), via `expect_download` + a nested trigger step — the correct pattern
  for a "latest invoice" recipe and fully implemented by the runner. The
  graceful login steps make an already-authenticated session a non-event.
- F3 (info, evidence boundary): the author's "Tested 2026/12" is a manual
  live-portal test and is not reproducible here (no NetCologne credentials).
  The reproducible gates are `validate_recipe` (PASS) plus the S5 regression
  suite.
- F4 (info): selectors use `data-e2e` attributes
  (`btn-landline-download`, `link-billing-download-invoice-landline-pdf`) plus
  the generic `#username` / `#password` / `[name=submit]` login selectors; a
  portal DOM change enters the standard recipe-repair cycle (same exposure as
  the merged #65/#66/#67).
- F5 (info, process): no AI-assistance disclosure or Merge-Danger statement in
  the PR body (the #65/#66/#67 PRs carried both). Noted for the S3 close
  comment (thank-you + rebase invitation); no content change required.

## Risks

- Head drift: S4 preflight re-checks `git ls-remote github refs/pull/72/head`
  against `07fd9093c36db4ba031a8aed078e0ea9f7f6bc36`; a moved head re-runs S1.
- `dev` drift: the only candidate is a new file, so a pre-image conflict cannot
  arise; re-checked at S4 anyway.
- Live-portal behavior (NetCologne DOM changes, or the two-step download
  sequence) is not covered by any fixture replay; a first real user run may
  enter the standard recipe-repair cycle.
- Contributor context: new contributor with a stale fork base; the closing
  comment must explain that only the recipe file is integrated (the PR head is
  never merged) and invite a rebase for future contributions (triage plan Risk
  note).

## Integration plan (per file)

| File | Action | Notes |
|---|---|---|
| `apps/recipes_playwright/recipe-pw__netcologne.yaml` | apply from `refs/pr/72` | the only PR content; new file, +78, blob `2fa45b956ecc40e626029ecd3d12cd545a92975d`, byte-identical to the PR head |
| 121 private-path deletions (`.kilo/`, `.private/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`, `.vscode/`, `.github/workflows/openwiki-update.yml`) | skip | comparison artifacts; absent from the mirror tip, present on `dev`; never applied |
| `CHANGELOG.md` | manual (maintainer-side) | merge one bullet into the existing `## [Unreleased]` → `### Added` (after the CC Genevois bullet): NetCologne recipe (PR #72, andywcgn) — downloads the latest landline billing invoice from the MeineKundenwelt subscriber portal; a graceful login flow (cookie-banner dismiss plus optional customer-number/password sign-in) precedes a two-step `expect_download` download (open the download button, then trigger the invoice PDF link) |

Expected conflicts: none (new file; the CHANGELOG merge is manual).

## Validation plan (S5, on the exact dev tree)

- PR unit tests: none shipped (recipe-only PR).
- CheckRecipe / schema: `validate_recipe` on the applied file → PASS (re-run
  after application).
- Full regression: `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → exit 0 (7 scenarios / 8 PDFs, VERDICT: PASS).
- ruff (F821, E4/E7/E9) + bandit on changed files → nothing new (no Python
  changes; YAML is not linted).
- Scope: recipe-only → CheckRecipe/schema validation + regression (skill S5
  scope rule).

## Deployment validation

Not deployment-relevant (no `Dockerfile`, `.dockerignore`,
`install_docker-image.sh`, `deploy_remote.sh`, `BillCollector.sh` or app
runtime configuration change) → skipped per the S5 trigger rule. Skip
user-confirmed 2026-12-07 (S5 gate). No Docker build / canary / smoke run
is triggered for this recipe-only change; S7 may commit and promote the
exact tree.

## Out of scope

- Live NetCologne portal verification (no credentials; the author's manual
  test is not reproducible here, F3).
- The remaining queue items (#60, #68, #71, #62, #64 per the triage plan Task
  3).
- The Community Recipe Library migration (the maintainer's 2026-12-03
  "recipes in a separate repository" note → triage decision D2, phase 1
  official `billcollector-recipes` repo) — a separate roadmap cycle; this
  recipe integrates into the main repo for now.

## Open questions

- None. Delivered; see the S7 stage-log entry.

## Stage log

- S1 (2026-12-06): review complete; findings F1–F5; head
  `07fd9093c36db4ba031a8aed078e0ea9f7f6bc36` (unchanged vs remote);
  `validate_recipe` PASS (ok=True, service `netcologne`).
- S2 (2026-12-06): plan doc committed to `origin/dev` (`66e48cb`); verdict
  approve; status AWAITING-DECISION.
- S3 (2026-12-06): proposal confirmed as-is (user gate). Apply = one new
  recipe file from the PR head (blob `2fa45b95`, +78, byte-identical); skip =
  121 private-path deletions (fork-behind-base artifacts); manual = one
  maintainer-authored CHANGELOG bullet under `## [Unreleased]` → `### Added`.
  Substantive commits `feat: recipes` + `doc: changelog` land in S7 after S5;
  doc-only plan commits per stage. Head re-checked unchanged
  (`07fd9093c36db4ba031a8aed078e0ea9f7f6bc36`).
- S4 (2026-12-06): preflight clean (tree on `dev` `2862eff` clean; head
  `ls-remote` unchanged `07fd9093...`; recipe absent on `dev`, PR-head blob
  `2fa45b95...` re-verified). Applied: `apps/recipes_playwright/recipe-pw__
  netcologne.yaml` from `refs/pr/72` (blob `2fa45b956ecc40e626029ecd3d12cd545a92975d`,
  byte-identical); manual: one NetCologne bullet merged into `CHANGELOG.md`
  `## [Unreleased]` → `### Added` after the CC Genevois bullet. Skipped: the
  121 private-path deletions. Tree left dirty (uncommitted) for S5.
- S5 (2026-12-06): all code checks green on the exact dirty dev tree
  (HEAD `7405c3a` + untracked recipe + modified CHANGELOG; harness DB
  pre-initialized, no re-init needed). `validate_recipe` re-run on the
  applied file: PASS (ok=True, serviceName `netcologne`, 9 top-level steps
  incl. the nested `expect_download` body). Full regression
  `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini`: VERDICT: PASS, 7 scenarios / 8 PDFs, all
  expectations matched (the 3 failing pairs fail as expected). ruff
  (F821, E4/E7/E9) + bandit on changed files: nothing new (no Python
  changed; YAML/MD not linted). Deployment-process validation: recorded
  skip (not deployment-relevant per the S5 trigger rule).
- S5 gate (2026-12-07): user confirmed the recorded deployment skip;
  Status INTEGRATING → VALIDATED.
- S6 (2026-12-07): documentation in place — the one CHANGELOG bullet
  (applied S4, wording confirmed S3) sits under `## [Unreleased]` →
  `### Added` after the CC Genevois bullet; no README / CONTRIBUTING
  change (no user-visible behavior or contributor-rule change; the README
  does not list providers — #65/#66/#67 precedent). Plan doc carries the
  validation results + integration details.
- S7 (2026-12-07): prerequisite green (tree byte-identical to the
  S5-validated content — recipe blob `2fa45b95`, the single confirmed
  CHANGELOG bullet, no other change; PR head `07fd9093…` unchanged;
  deployment skip user-confirmed at S5). Commits `2a78e84` (recipe) +
  `d8d734d` (CHANGELOG bullet) pushed to Gitea `dev`; promoted to Gitea
  `main` ff-only (`e9b89b06` → `d8d734d`); GitHub mirror `sync_github.sh`
  → `a172f43` (public gate PASS: no private paths, `.github` =
  ISSUE_TEMPLATE + `workflows/publish.yml` only, recipe + bullet present,
  CHANGELOG blob byte-identical). PR #72 closed **without merge** at
  2026-12-07T06:14:09Z with the user-confirmed close comment (id
  `7473585358`). No related issues to close (the PR references none).
  Status DELIVERED.
