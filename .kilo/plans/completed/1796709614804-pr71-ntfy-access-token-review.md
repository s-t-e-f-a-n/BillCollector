# Plan: PR #71 review — ntfy access tokens for authenticated servers (flowcool)

> Status: DELIVERED (2026-12-08) — integrated on Gitea `dev`
> (`a7bae15`/`996e0a2`/`143fee4`), promoted to Gitea `main` (`143fee4`),
> published to the GitHub mirror (`1d42900`); PR #71 closed without merge,
> issue #70 closed.

## PR metadata

- PR: [#71 "Support access tokens for authenticated ntfy servers"](https://github.com/s-t-e-f-a-n/BillCollector/pull/71)
- Author: flowcool (CONTRIBUTOR)
- Head: `22e3bb94b7bdd6d59ab035bd9d4f1d042f31495f` (branch
  `contrib/ntfy-access-token`, 3 commits; fetched as `refs/pr/71`; checked
  2026-12-08)
- Base (configured): `s-t-e-f-a-n:main` (GitHub shows the current tip
  `75747bc`); real branch point (merge-base with `github/main`):
  `0a81a8cec77ec2b8096fb6b7470bbecb3d96965a` (v0.6-era public commit,
  "doc: readme — bump the published-image sample tag to v0.6"). The PR branch
  is built on `20f18de` — a public-history commit ("doc: mark the v0.6 GHCR
  publish defect fixed (run 46287255632 green, tag republished)") that is in
  the v0.6 public lineage but no longer reachable from the current public
  `main` (the PR body itself references "public main `20f18de`"): the fork was
  cut before the post-v0.7 mirror refresh. The true author change is the two
  commits on top: `ae28150` (the feature) and `22e3bb9` (the changelog entry).
- Issue refs: #70 (the contract: optional `NTFY_TOKEN` env var, bearer on
  every publication, unset/empty preserves the current request, token out of
  URLs/logs/Settings, container documentation, fake-token HTTP-boundary test
  without network). PR body: "Closes #70".
- Local state at review (2026-12-08): `dev` = `origin/dev` = `d755678` (clean
  tree); `main` = `origin/main` = `e0f5512`; `github/main` = `75747bc`
- Queue position: item 7 of the post-v0.7 GitHub queue (triage plan
  `1796565013382-post-v07-community-triage.md`, Task 3); value:
  Security & hardening.

## Verdict

**Approve** — a focused, env-var-gated security feature: when `NTFY_TOKEN`
is set, all five ntfy publication paths send it as `Authorization: Bearer
<token>`; unset or empty leaves the request byte-identical to today. The
change matches the #70 contract point-for-point, ships a boundary test
covering all five notification types in all three token states (15/15
verified on the PR head), and needs no code adaptation: three files are
byte-identical applies, the README merges cleanly (hunks in untouched
regions), and the only manual work is the CHANGELOG bullet. Two minor
maintainer-side doc/hygiene additions (F2/F3) are optional and user-decided
at S3. No merge of the PR head — integration is file-level application of the
two real commits (`ae28150`, `22e3bb9`) on Gitea `dev`.

## Verified facts

- `apps/billcollector/notify.py`: new module-level `_post_ntfy(url, message,
  headers)` helper — reads `NTFY_TOKEN` once per send, adds
  `Authorization: Bearer <token>` to a copy of the headers dict only when the
  value is truthy, then does the single `requests.post(url,
  data=message.encode("utf-8"), headers=headers, timeout=NTFY_TIMEOUT)`. All
  five send paths on dev (`_send_login_locked` L42, `notify_pause` L64,
  `notify_manual_ready` L96, `_send_run_result` L151, `_send_delivery_failed`
  L197 — the only `requests.post` calls in the module, and the only ntfy HTTP
  path in the codebase) route through the helper; the head shows 6
  `_post_ntfy` references (1 definition + 5 call sites).
- Behavior matrix (verified against the dev code):
  - `NTFY_TOKEN` unset: `os.environ.get` → `None` (falsy) → headers dict
    unchanged, same URL/encoding/timeout → request byte-identical to today.
  - `NTFY_TOKEN` empty (`""`): falsy → same as unset. Pinned in two ways:
    the new test's empty-state assertions and
    `NotifyRunResultTests.setUp` now patching `NTFY_TOKEN: ""` so the
    existing `assert_called_once_with` exact-header assertion would fail on
    any added header.
  - `NTFY_TOKEN` set: exactly one added header, `Authorization: Bearer
    <token>`; URL, body, other headers and timeout unchanged.
- Token exposure check (the #70 constraint):
  - URLs: unchanged (`{NTFY_HOST}/{topic}`); the new test asserts the URL in
    all 15 sub-cases.
  - Logs: unchanged — every failure path logs the exception class name or
    HTTP status only (existing guards preserved, e.g. "Exception text can
    contain the endpoint or topic. Never log it."); the token never appears
    in a log format string.
  - Settings: env-var only — not a `Settings` DB key, not added to
    `apps/.env` (the README change states the compose service sets it
    itself, winning over the file); `docker-compose.yml` passes
    `NTFY_TOKEN: ${NTFY_TOKEN:-}` (empty default → inside the container the
    var is always present but empty = no header, F4).
- `docker-compose.yml`: one line under the `billcollector` service
  `environment`, directly after `NTFY_HOST` (L71 on the head):
  `NTFY_TOKEN: ${NTFY_TOKEN:-}`.
- `README.md`: (1) new paragraph in **Notifications (ntfy)** after the
  "Terminal run notices" paragraph — how to pass the token (process
  environment for a local install; shell environment or root `.env` for
  Docker Compose; `environment` block for custom compose files; "keep the
  token out of version control"); (2) the Environment Variables intro line
  now lists `NTFY_TOKEN` among the compose-set variables.
- `tests/test_bc_notify.py`: new
  `test_optional_bearer_token_for_every_notification` (in
  `NotifyPauseTests`, real `Database` + temp SQLite state as the other tests
  there) — 5 notification types × 3 token states via `subTest`; env pinned
  with `mock.patch.dict(os.environ, env, clear=True)` (no host-env leakage);
  asserts send returns True, exactly one `post` call, the token-free URL,
  and header presence/absence with the exact `Bearer tk_test_only` value.
  No network (`notify.requests.post` stubbed). 15 tests total in the module
  (14 pre-existing + 1 new).
- Empirical: on the PR head (temp worktree, 2026-12-08)
  `apps/.venv/bin/python -m unittest discover -s tests -p test_bc_notify.py`
  → Ran 15 tests, OK — matching the PR body's claim (15 passing; the PR also
  reports the full isolated regression 7/7 + 8 PDFs and the SIGTERM timing
  flake reproducing on public main `20f18de`, i.e. not PR-induced).
- Pre-image checks against Gitea `dev` (`d755678`) vs the PR base
  (`20f18de`): `apps/billcollector/notify.py`, `docker-compose.yml` and
  `tests/test_bc_notify.py` byte-identical (clean applies); `README.md`
  diverged (v0.7 quickstart pin, protected-login/trainer/dashboard wording —
  all far from the two ntfy hunks; both hunks' contexts match dev
  byte-for-byte → clean 3-way merge, dev drift preserved); `CHANGELOG.md`
  diverged (the Unreleased section accumulated the #65/#66/#67/#72/#60/#68
  entries) → manual merge.
- Lineage/privacy: the 121 deleted files in the 3-dot diff are all under
  `openwiki/`, `.kilo/`, `.private/`, `.vscode/`, `AGENTS.md` or
  `.github/workflows/` — none exists in the `github/main` tip tree →
  comparison artifacts from the fork's pre-strip base, skipped; they exist on
  Gitea `dev` and are never deleted from it. The head tree carries no
  private paths. No new private content enters the PR or the Gitea lineage.
- Process (CONTRIBUTING.md): issue #70 referenced and states the contract
  before code (env var name, bearer semantics, unset/empty preservation,
  token-out-of-URLs/logs/Settings, container documentation, the
  fake-token/no-network verification) — every acceptance criterion is met by
  the diff. Intended behavior + verification stated (exact unittest command,
  expected 15, regression command + expected outcome). Proof shipped (unit
  tests + regression). AI assistance declared. No secrets in code, tests or
  artifacts (`tk_test_only`; the compose default is empty; the README
  instructs keeping the token out of version control). No new network
  exposure (same outbound endpoint; one conditional header). No shared
  interface touched (no DB schema, control protocol, recipe contract, or
  exit-code change).
- Cross-PR: open PRs #62 (Dockerfile runtime packages) and #64 (noVNC asset
  slimming, Dockerfile + `tests/check_image_runtime.py`) — overlap with #71
  is `CHANGELOG.md` (manual merge either way) and `README.md` regions #71
  does not touch; no dependency, merge-order independent. The delivered
  #60/#68/#72 do not overlap these files' touched regions.

## Code review findings

- F1 (lineage, no impact): the branch point is the orphaned public-history
  commit `20f18de` (v0.6-era, unreachable from the current public main), not
  the current tip. Recorded so S4 applies the two real commits' file content
  only and skips the 121 private-path deletions deliberately; the Gitea
  lineage is never merged with the PR ref.
- F2 (minor, doc consistency): the README quickstart's root-`.env`
  compose-variable list (L216 on dev: "…`NTFY_HOST` (push server …),
  `NTFY_BASE_URL` (…)") and the reference compose block (L260 on dev) omit
  `NTFY_TOKEN`. The PR's new paragraph does cover passing the token for
  custom compose files, so this is polish, not a contract gap. Optional
  maintainer-side addition (S3 decision): extend the L216 list with
  `NTFY_TOKEN` (optional access token for authenticated push servers) and
  add `NTFY_TOKEN: ${NTFY_TOKEN:-}` to the reference compose's
  `environment` for parity with the real compose file.
- F3 (minor, test hygiene): `tests/test_bc_timezone_config.py` L28 deletes
  a fixed host-env set before `docker compose config` to isolate the
  resolution (`TZ`, `APP_UID`, `APP_GID`, `BC_UI_PORT`, `NTFY_HOST`,
  `NTFY_BASE_URL`). With `NTFY_TOKEN` now in the compose file, a host shell
  exporting it would leak into the resolved config. The test asserts only
  `environment['TZ']`, so it cannot fail — hygiene only. Optional
  maintainer-side addition (S3 decision): add `NTFY_TOKEN` to the deletion
  set.
- F4 (info): inside the container `NTFY_TOKEN` is always present (empty
  string default from the compose passthrough); the truthy check makes
  empty behave as unset. If future code ever distinguishes `None` from
  `""`, behavior could split — noted for awareness, no action.

## Risks

- Head drift: S4 preflight re-checks `git ls-remote github
  refs/pull/71/head` against `22e3bb9…`; a moved head re-runs S1.
- `dev` drift: pre-images verified at S1; S4 re-runs them — a dev-side
  change landing in the README/CHANGELOG touched regions re-triggers manual
  adaptation (the three code/test/compose files are byte-identical applies
  and only re-verify).
- Queue ordering: only `CHANGELOG.md` (and, for #62, unrelated README
  regions) overlaps the later queue items #62/#64; the CHANGELOG merge is
  manual per PR, so ordering is safe in either direction.
- Token handling: the token is read from the environment at send time and
  used only in the request header; no persistence, no logging path, no URL
  interpolation. The `docker-compose.yml` empty default keeps existing
  deployments (no `NTFY_TOKEN` set) behavior-identical.

## Integration plan (per file)

| File | Action | Notes |
|---|---|---|
| `apps/billcollector/notify.py` | apply from `refs/pr/71` (byte-identical) | dev == PR base; the `_post_ntfy` helper + 5 call-site conversions |
| `docker-compose.yml` | apply from `refs/pr/71` (byte-identical) | dev == PR base; `NTFY_TOKEN: ${NTFY_TOKEN:-}` passthrough |
| `tests/test_bc_notify.py` | apply from `refs/pr/71` (byte-identical) | dev == PR base; the new 5×3 boundary test + the `NTFY_TOKEN: ""` pin |
| `README.md` | 3-way merge of the PR head onto dev | both hunks in dev-untouched regions (Notifications paragraph, Environment Variables intro line); dev drift preserved |
| `CHANGELOG.md` | manual (maintainer-side) | append one bullet to `## [Unreleased]` → `### Added` (after the `bourse_direct` entry, delivery-chronological order): "Support authenticated ntfy servers through the optional `NTFY_TOKEN` environment variable." |
| 121 private-path deletions (the fork's pre-strip base) | skip | comparison artifacts; absent from the `github/main` tip, present on Gitea `dev`; never applied |
| (optional, S3 decision) README L216 list + reference compose block | maintainer-side | F2: add `NTFY_TOKEN` to the root-`.env` variable list and the reference compose `environment` |
| (optional, S3 decision) `tests/test_bc_timezone_config.py` L28 | maintainer-side | F3: add `NTFY_TOKEN` to the host-env deletion set |

Expected conflicts: none (the three clean files are byte-identical applies;
the README merges cleanly; the only manual work is the CHANGELOG bullet plus
the two optional additions if confirmed).

## Validation plan (S5, on the exact dev tree)

- PR unit tests: `apps/.venv/bin/python -m unittest discover -s tests -p
  test_bc_notify.py -v` → Ran 15 tests, OK.
- Full regression: `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → exit 0, VERDICT: PASS (7 scenarios / 8 PDFs).
- ruff (F821, E4/E7/E9) + bandit on `apps/billcollector/notify.py` →
  nothing new beyond the known baseline.
- Scope: env-var-gated notification path, no recipe/engine/schema change →
  PR suite + full regression.
- Optional supporting check (supports the deployment-skip decision below, if
  Docker is available on this host): `docker compose config` with and
  without `NTFY_TOKEN` set resolves the variable as expected.

## Deployment validation

**Skipped — recorded, user-confirmed (2026-12-08).** Borderline trigger:
the PR changes the container environment composition (one new compose
passthrough variable with an empty default) and its documented
configuration path is the root `.env`, but it touches no image-build input
(`Dockerfile`, `.dockerignore`, `install_docker-image.sh`,
`deploy_remote.sh`, `BillCollector.sh`), and the app's read path is fully
covered by the 15/15 unit tests at the HTTP boundary. The optional
supporting check (`docker compose config` with/without `NTFY_TOKEN`) could
not be run: Docker is not available on this dev host (the F3 compose tests
skip for the same reason, pre-existing). The added compose line follows the
existing `${VAR:-default}` passthrough pattern of its siblings. User
pre-confirmed the skip together with the S3/S5/S6 stage gates (2026-12-08);
if the full block is preferred before S7, it must run on the NAS per the
skill, and any tree movement after this confirmation requires re-validation
before the S7 promotion.

## Out of scope

- Operating an authenticated ntfy server or issuing real tokens
  (operator-side; the feature is verified at the HTTP boundary with a fake
  token).
- Any change beyond the conditional bearer header and the accompanying
  docs/tests.
- The remaining queue items (#62, #64) and the post-queue lanes.

## Open questions

- None. S3 confirmed the proposal as-is, including both optional
  maintainer-side additions (F2, F3). S5 records the validation results and
  the user-confirmed deployment-validation skip (pre-confirmed by the user on
  2026-12-08 together with the stage gates; the S7 gate remains).

## Stage log

- S1 (2026-12-08): review complete; head `22e3bb9…` (branch
  `contrib/ntfy-access-token`, base `main` @ `75747bc`); lineage finding F1
  (branch point `0a81a8c` via orphaned public-history commit `20f18de`);
  5-file classification (3 byte-identical applies, README clean 3-way,
  CHANGELOG manual) + 121 private-path deletions skipped; code review
  (helper + 5/5 send paths, token out of URLs/logs/Settings, encoding and
  timeout preserved, no other ntfy HTTP path in the codebase); test review
  (5 types × 3 states, `clear=True` env isolation, empty-state pin, fake
  token only, no network); 15/15 verified on the PR head in a temp
  worktree; process check green (CONTRIBUTING; issue #70 contract met);
  cross-PR green (#62/#64 no dependency); findings F1–F4; verdict approve.
- S2 (2026-12-08): plan doc committed to `origin/dev`; verdict approve;
  status AWAITING-DECISION.
- S3 (2026-12-08): user confirmed the integration proposal as-is, including
  the two optional maintainer-side additions F2 (README root-`.env` variable
  list + reference compose `environment` gain `NTFY_TOKEN`) and F3
  (`tests/test_bc_timezone_config.py` host-env deletion set gains
  `NTFY_TOKEN`). User pre-confirmed the remaining stage gates (S5 validation
  incl. the deployment-validation skip, S6 docs); only the S7 gate (commits,
  promotion, mirror, PR/issue close) still requires explicit confirmation.
- S4 (2026-12-08): preflight re-verified on `dev` @ `ced8dfd` (clean tree;
  `dev` moved from the S2 review state `d755678` by the doc-only S2 commit
  only); PR head unchanged (`git ls-remote github refs/pull/71/head` =
  `22e3bb9…`); pre-image checks re-run (`notify.py`, `docker-compose.yml`,
  `tests/test_bc_notify.py` still byte-identical to the PR base; README and
  CHANGELOG still diverged as planned). Applied: the three byte-identical
  files from `refs/pr/71`; README 3-way merge of the two PR hunks (clean, no
  conflict markers; dev drift preserved) + F2 edits (root-`.env` list at the
  quickstart step 3 line; reference compose `environment` gains
  `NTFY_TOKEN: ${NTFY_TOKEN:-}` at the block's existing 9-space
  indentation — an initial edit shifted two sibling lines by one space and
  was reverted, re-verified byte-exact);
  CHANGELOG manual merge (the PR's own bullet appended to
  `## [Unreleased]` → `### Added` after the `bourse_direct` entry,
  delivery-chronological); F3 edit. Verified: `git diff refs/pr/71` empty for
  the three files; working-tree diff vs HEAD touches exactly the six planned
  files (CHANGELOG.md, README.md, notify.py, docker-compose.yml,
  test_bc_notify.py, test_bc_timezone_config.py). Tree left dirty
  (uncommitted) for S5. Status: INTEGRATING.
- S5 (2026-12-08): validation on the exact dev tree (`dev` @ `4e7e3b0` +
  the six uncommitted integration files; PR head re-checked unchanged at
  `22e3bb9…`). PR unit tests:
  `apps/.venv/bin/python -m unittest discover -s tests -p test_bc_notify.py
  -v` → Ran 15 tests, OK. Full regression:
  `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → exit 0, VERDICT: PASS (7 scenarios / 8 PDFs,
  all expectations matched). ruff (F821, E4/E7/E9) on
  `apps/billcollector/notify.py` → all checks passed; bandit → nothing new
  beyond the known baseline. F3 support: `pytest
  tests/test_bc_timezone_config.py -q` → 3 passed, 8 skipped (compose
  checks skip without Docker, pre-existing). Deployment validation: skip
  recorded and user-confirmed (section above). Status: VALIDATED.
- S6 (2026-12-08): docs verified in place — CHANGELOG `## [Unreleased]` →
  `### Added` carries the PR's own sanitized bullet (no private hosts,
  paths, or NAS details); README carries the PR's Notifications paragraph +
  Environment-Variables intro update plus the F2 quickstart/compose
  additions; no user-visible behavior or contributor rule change requiring
  a CONTRIBUTING edit. User pre-confirmed the docs together with the stage
  gates. Plan doc carries the integration + validation record. S7 remains:
  commits (per-item), promotion, mirror, PR/issue close — user gate.
- S7 (2026-12-08): user confirmed all S7 gates ("confirmed, all").
  dev-commits per item: `a7bae15` feat (`apps/billcollector/notify.py` +
  `docker-compose.yml`), `996e0a2` test (`tests/test_bc_notify.py` +
  `tests/test_bc_timezone_config.py`), `143fee4` doc (`README.md` +
  `CHANGELOG.md`); pushed to `origin/dev`. Promotion (deploy Stage 2):
  `main` ff-only `e0f5512..143fee4`, pushed to `origin/main`, `main` ==
  `dev` verified. Mirror (deploy Stage 3): `sync_github.sh` → `github/main`
  `75747bc...1d42900` (forced, sanitize-by-amend by design). Public gate:
  new hash; root listing has no `.kilo`/`.vscode`/`.private`/`openwiki`/
  `AGENTS.md`/`.openwikiignore`; `.github/workflows` carries only the
  pre-existing public `publish.yml` (the private `openwiki-update.yml`
  stripped); integrated content verified on `github/main` (`_post_ntfy` 6
  references; `NTFY_TOKEN` in README/compose/CHANGELOG/timezone test).
  PR #71: close comment posted
  (https://github.com/s-t-e-f-a-n/BillCollector/pull/71#issuecomment-7509197913),
  closed without merge 2026-12-08 07:11:28Z. Issue #70: close comment posted
  (https://github.com/s-t-e-f-a-n/BillCollector/issues/70#issuecomment-7509212281),
  closed 2026-12-08 07:11:57Z. Plan doc moved to `completed/`; plans README
  + triage queue refreshed (7/9, next item PR #62). Status: DELIVERED.
