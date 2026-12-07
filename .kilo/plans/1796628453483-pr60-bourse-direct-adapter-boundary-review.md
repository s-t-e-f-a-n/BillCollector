# Plan: PR #60 review — Bourse Direct engine adapter boundary (flowcool)

> Status: DELIVERED (2026-12-07) — S7 complete: 3 commits on Gitea `dev`
> (`d463b8f`/`4b5a766`/`95c4d57`), promoted to Gitea `main` (ff-only,
> `95c4d57`), mirror published to `github/main` (`0a94544`), PR #60 closed
> without merge (content on `main` via the mirror), issue #59 closed, issue
> #51 left open (provider recipe pending).

## PR metadata

- PR: [#60 "Add the accepted Bourse Direct engine adapter
  boundary"](https://github.com/s-t-e-f-a-n/BillCollector/pull/60)
- Author: flowcool
- Head: `3388d996d898a19ade40991d250b2f3103ab131b` (branch
  `feature/upstream-bourse-direct-adapter-86`; a merge commit, parents
  `35fd7d8` + `20f18de`; fetched as `refs/pr/60`; re-checked
  2026-12-07, unchanged)
- Base (configured): `s-t-e-f-a-n:main` @
  `a172f43ef75534ce3bc65c2af79264f0fac32599` (current mirror tip); real branch
  point (merge-base with `github/main`):
  `0a81a8cec77ec2b8096fb6b7470bbecb3d96965a` (pre-strip mirror state that still
  carried the maintainer-private paths)
- Issue refs: #59 (the accepted boundary — maintainer comment
  2026-11-04T23:08:24Z defines the contract); #51 (the Bourse Direct provider
  recipe, blocked until this lands)
- Local state at review (2026-12-07): `dev` =
  `52e1850` (clean tree, == `origin/dev`); Gitea `main` =
  `d8d734d`; `github/main` = `a172f43`
- Queue position: item 5 of the post-v0.7 GitHub queue (triage plan
  `1796565013382-post-v07-community-triage.md`, Task 3); value: engine
  boundary (unblocks the Bourse Direct provider, issue #51).

## Verdict

**Approve with maintainer changes** — the contribution is the accepted Bourse
Direct engine adapter boundary (issue #59): a new adapter module, its boundary
doc, and a test suite, plus the engine wiring (collection action, reserved
method, notice/schema acceptance, runner dispatch, legacy-runner refusal) and
the Dockerfile mode-normalization for the trusted catalog source. The adapter
module is accepted as-is (it implements the #59 contract point-for-point); the
"maintainer changes" are the selective file-level application onto Gitea `dev`
(14 files: 3 new, 5 clean, 4 no-overlap hunk, 2 manual) with the manual work
confined to `runner.py` (6 interleaved insertions) and `CHANGELOG.md` (one
re-placed bullet), plus the F3 doc-line reflow applied during integration. No
merge of the PR head — the Gitea lineage is untouched by the PR ref.

## Verified facts

- `bourse_direct_boundary.py` implements the #59 accepted boundary
  point-for-point: fixed catalog path `config.RECIPE_DIR/bourse_direct_adapter.py`
  (uid + mode check, no group/world write); literal `CHAINS` via
  `ast.literal_eval` (no import/exec at the gates); C3 `validate_method_recipe`
  with reserved methods prohibited; source frozen before display/vault/browser;
  one standalone `bourse_direct` after `native_login_proven`; the `_months`
  window; a single deadline; same-origin no-redirect 200 ≤20MiB `%PDF-` reads
  (2×max_items cap); sanitized originals saved ≤offered; redacted failures
  (`CollectionError` with a fixed message `from None`, `RunInterrupted`
  propagates); unchanged `task_id:sha256` at-least-once delivery; the legacy
  runner refuses the action.
- `prepare(recipe)` (L106) walks the recipe for the standalone `bourse_direct`
  action, validates options (account_type PEA/PEA-PME, max_months≤120,
  max_items≤200, timeout_ms≤7200000), requires exactly one preceding native
  login with final-session proof, and returns `candidate()` — or `None` when no
  adapter step is present, so auto non-adapter tasks are unaffected.
  `collect(ctx, spec, options, save_download)` (L261) execs the trusted
  `CHAINS` with a deep-copied options and a bounded same-origin no-redirect read
  loop.
- `runner.py` — 6 insertions, anchors verified on `dev`:
  1. L104 `_COLLECTION_METHODS` frozenset → add `"bourse_direct"`.
  2. L1561 `transform_step_to_json` method list → add `"bourse_direct"`.
  3. L1678 `_process_step` →
     `if previous_result is bcs.page and method_name != 'bourse_direct':`.
  4. L1732 `_collection_actions` → add the `bourse_direct(_root, options)`
     closure (raises unless `ctx.native_login_proven`, then calls
     `collect(ctx, ctx.bourse_direct_candidate, options, save_download)`) plus
     the `"bourse_direct": bourse_direct,` dict entry (dispatch dict
     L1820–1824).
  5. L2117–2124 `_execute_login` `proven()` → add
     `ctx.native_login_proven = True` after the `login_succeeded` check, before
     `return True`.
  6. L2397–2402 `_run_task` → inside the `if task["mode"] != "manual":` gate,
     after the `validate_variable_recipe` block, add a `prepare(recipe)`
     try/except that sets `adapter_candidate`; and at L2465 (the non-manual
     `else:` branch) add `ctx.bourse_direct_candidate = adapter_candidate` after
     `ctx.bcs.date_context = dates`. `adapter_candidate` is assigned in the same
     gate it is referenced — no scoping issue.
- `collection.py`: `bourse_direct` added to `COLLECTION_ACTION_METHODS`;
  `validate_terminal_action` special-cases `bourse_direct` (standalone, index 0).
- `methods.py`: `bourse_direct` added to `_RESERVED`; `validate_method_recipe`
  invokes `prepare()` (lazy import, no cycle).
- `notice.py`: `validate_notice_recipe` accepts the `bourse_direct` download
  step.
- `recipe-pw-schema.yaml`: `bourse_direct` is standalone (no nested steps),
  `graceful: false`, with a `bourseDirectMethod` definition.
- `BillCollectorServices_pw.py` (legacy runner): `bourse_direct` added to the
  nested-reject set + the terminal action set; refused via the "requires a
  locator prefix" `fail_step`.
- `Dockerfile`: a `RUN find /apps/recipes_playwright -name
  'bourse_direct_adapter.py' -exec chmod go-w {} +` after the `/apps` chown
  (normalizes the trusted catalog source's mode even under a group-writable
  umask).
- `README.md`: the Recipe-editor line gains a link to the new boundary doc.
- `doc/RECIPE_METHODS.md`: "Six" → "Seven" reserved methods, `bourse_direct`
  appended to the reserved list + a doc link.
- `tests/test_bc_calendar.py`: `test_detachment_is_not_success` match broadened
  from `'timeout'` to `'(total timeout expired|browser operation failed)'`
  (both detachment failure modes fail closed).
- The 3 new files are absent on `dev` (clean additions); the 5 clean files are
  `dev`==merge-base (PR-head content applies byte-for-byte); the 4 no-overlap
  files diverged only in regions the PR does not touch; the 2 manual files
  (`runner.py`, `CHANGELOG.md`) require interleaved work.
- Process: issues #59 and #51 are referenced; the engine/recipe contract was
  agreed in #59 before code (maintainer comment 2026-11-04T23:08:24Z);
  verification + proof shipped (the 412-line test suite); AI assistance
  disclosed; no secrets (manual scan — GHAS is not enabled on the mirror); no
  new network exposure beyond the public portal (same-origin, no-redirect reads
  only).
- Cross-PR: 5 open PRs (#71 ntfy, #68 BOM, #64 noVNC, #62 build, #60) are all
  re-based on `a172f43` (updated 2026-12-07T05:58:21Z). #68 touches
  `collection.py` and #62 touches `Dockerfile` — both files this PR also
  modifies; a pre-image re-check runs when each is processed. Issue #51 (the
  provider recipe) is blocked until #60 lands.

## Code review findings

- F1 (minor): the Dockerfile `chmod go-w` targets
  `recipes_playwright/bourse_direct_adapter.py`, which is **not** added in this
  PR — it is the operator-installed trusted catalog source. The `find` matches
  nothing at build time (a forward-looking no-op); the boundary doc states the
  operator installs and owns the file.
- F2 (info, gating verified): `prepare()` is manual-gated (it runs only inside
  `if task["mode"] != "manual":`) and returns `None` for non-bourse_direct
  recipes, so auto non-adapter tasks are unaffected; `adapter_candidate` is
  assigned in the same gate it is referenced (the non-manual `else:` branch), so
  there is no scoping issue.
- F3 (nit): `doc/RECIPE_METHODS.md` renders the adapter link on its own
  mid-sentence line; the maintainer reflows the line during application.
- F4 (nit): the PR body and the boundary doc list the test suite slightly
  differently (wording only).
- F5 (info): the shipped test suite is real (headless Chromium + a local HTTP
  server + a real DB), 412 lines.

## Risks

- Head drift: S4 preflight re-checks `git ls-remote github
  refs/pull/60/head` against `3388d99…`; a moved head re-runs S1.
- `dev` drift: the 4 no-overlap files were verified against the merge-base at
  S1; S4 re-checks each — a dev-side change landing in the same region
  re-triggers a manual merge for that file.
- #68/#62 file overlap: both later-queue PRs modify files this PR also modifies
  (`collection.py`, `Dockerfile`); whichever lands first re-bases the other —
  pre-image re-check at each S4.
- #51 dependency: the Bourse Direct provider recipe (issue #51) is blocked on
  this boundary landing; it must not be integrated before #60.
- The trusted catalog source (`bourse_direct_adapter.py`) is operator-installed
  and not part of the repo; the adapter execs it (`#nosec B102`). A compromised
  or misconfigured operator file is outside the repo's control — the mode/uid
  gate and the `ast.literal_eval` `CHAINS` gate bound the exposure, and the
  boundary doc states the operator installs and owns the file.

## Integration plan (per file)

| File | Action | Notes |
|---|---|---|
| `apps/billcollector/bourse_direct_boundary.py` | apply from `refs/pr/60` | new adapter module (accepted as-is per #59); absent on `dev` |
| `doc/BOURSE_DIRECT_ADAPTER.md` | apply from `refs/pr/60` | new boundary doc; absent on `dev` |
| `tests/test_bc_bourse_direct_boundary.py` | apply from `refs/pr/60` | new 412-line test suite (Chromium + local HTTP server + real DB); absent on `dev` |
| `apps/billcollector/collection.py` | apply from `refs/pr/60` | `dev`==merge-base; `bourse_direct` in `COLLECTION_ACTION_METHODS` + terminal-action special case |
| `apps/billcollector/methods.py` | apply from `refs/pr/60` | `dev`==merge-base; `_RESERVED` + `prepare()` call |
| `apps/billcollector/notice.py` | apply from `refs/pr/60` | `dev`==merge-base; notice-step acceptance |
| `apps/recipes_playwright/recipe-pw-schema.yaml` | apply from `refs/pr/60` | `dev`==merge-base; `bourseDirectMethod` schema |
| `apps/BillCollectorServices_pw.py` | apply from `refs/pr/60` | `dev`==merge-base; legacy-runner refusal |
| `Dockerfile` | apply hunk | no-overlap; add the `chmod go-w` RUN line after the `/apps` chown (F1) |
| `README.md` | apply hunk | no-overlap; Recipe-editor line gains the boundary-doc link |
| `doc/RECIPE_METHODS.md` | apply hunk + F3 reflow | no-overlap; "Six"→"Seven" reserved, list + link; reflow the mid-sentence link line |
| `tests/test_bc_calendar.py` | apply hunk | no-overlap; `test_detachment_is_not_success` match broadened (dev still `match='timeout'` at L248) |
| `apps/billcollector/runner.py` | manual | 6 interleaved insertions at L104 / L1561 / L1678 / L1732 / L2117–2124 / L2397–2402+L2465 (see Verified facts) |
| `CHANGELOG.md` | manual (maintainer-side) | add one bullet to the existing `## [Unreleased]` → `### Added` (after the NetCologne bullet): "Daemon-only `bourse_direct` adapter boundary for one trusted, C3-validated catalog source. The adapter reuses native login, run-start dates, authenticated request reads, notice identity and original delivery. The legacy batch runner refuses this action. (issue #51)" |
| 121 private-path deletions (`.kilo/`, `.private/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`, `.vscode/`, `.github/workflows/openwiki-update.yml`) | skip | comparison artifacts; absent from the mirror tip, present on `dev`; never applied |

Expected conflicts: none beyond the two manual files (re-applied, not merged).

## Validation plan (S5, on the exact dev tree)

- PR unit tests: run the shipped `tests/test_bc_bourse_direct_boundary.py`
  (412 lines; headless Chromium + local HTTP server + real DB) → PASS.
- Full regression: `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → VERDICT: PASS.
- ruff (F821, E4/E7/E9) + bandit on the changed Python files (`runner.py`,
  `collection.py`, `methods.py`, `notice.py`, `BillCollectorServices_pw.py`,
  `bourse_direct_boundary.py`) → nothing new.
- CheckRecipe/schema: `validate_recipe` over the schema change (the schema now
  accepts `bourse_direct`).
- Scope: engine change (touches the recipe contract / control surface) → the
  shipped test suite + full regression + the deployment block below.

## Deployment validation

**Triggered** — the PR modifies the `Dockerfile` (the `chmod go-w` RUN line).
Per the S5 trigger rule, the full deployment-process block ran. Docker is
unavailable in the WSL2 dev environment; the NAS is the Docker-capable host.
User decision at the S5 gate (2026-12-07): **run on the NAS** (execute, not
skip).

**Executed 2026-12-07 (S5 session), all steps green:**

- Host: NAS `192.168.1.99` (Docker 29.10.1 + BuildKit; root via existing
  batch-mode SSH). Validated tree: the exact S4 working tree on Gitea `dev`
  `e668901` + the uncommitted S4 application (14 files); deterministic content
  hash (tar, `--sort=name`, private paths excluded)
  `c2910de8fab6d50b119973e78d29f2e4bd9f768ec91bdde667721a87f7cb45fc`;
  transferred as a ~5.5 MB tar to a scratch dir `/tmp/bc-s5-pr60` (excluded:
  `.git`, `.kilo`, `.private`, `.vscode`, `openwiki`, `AGENTS.md`,
  `.openwikiignore`, `.github`, `.env`, `apps/.env`, `apps/db`,
  `apps/Downloads`, `apps/data`, `apps/browser`, `apps/recipes`, `apps/.venv`,
  `apps/.bc.lock`, `apps/bc.log*`, `__pycache__`, `.pytest_cache`).
- Shell scripts: none changed in this PR → `bash -n` step N/A.
- Build: `SKIP_MOUNT_SETUP=1 bash install_docker-image.sh` → **Build
  successful** (image `sha256:caab2d76bafba76e969bca0176aae5910c274fef8ea8a7aede1cb91f650abda6`,
  tagged `billcollector:latest` during the run; pip/playwright layers from the
  v0.7 build cache, only the `COPY apps/` + chmod + metadata layers rebuilt;
  build log retained at `/tmp/bc-s5-build.log` on the NAS). The production
  container was untouched throughout (it keeps its running image until a
  restart; the original `latest` image id
  `sha256:ebb3243a585e57bc1498b59aa4922414e8189dd1040585d0ee95171612020471`
  was saved first and the tag restored after the run — `docker ps` post-cleanup
  shows `billcollector` up 32 h, healthy, on `ebb3243a…`).
- Canary: `python3 tests/check_docker_context.py` → exit 0, **Docker context:
  18 private canaries excluded, 5 source files retained**. (The pr-review
  skill's S5 text expected "19" — stale: `78f5902` (2026-10-12) removed the
  `apps/.bc_ui_run.json` canary, 19→18; the skill text was fixed in the same
  doc pass.)
- Smoke: separate container `bc-s5-smoke` (name/port isolated from
  production: `18767:8000`, fresh 1000:1000-owned temp dirs for
  Downloads/db/data/profiles/recipes, production `apps/.env` mounted
  read-only, `--init` + the `docker/chromium-seccomp.json` security opt,
  `billcollector:s5-pr60 python3 -m billcollector serve`) → daemon started
  (`serve started: scheduler running, 0 orphan run(s) interrupted`),
  `GET /_alive` → `ok` within 5 s, then stopped and removed.
- Cleanup: smoke container removed, `latest` tag restored to the pre-run v0.7
  image, the `s5-pr60` tag and scratch dirs removed from the NAS; the
  validation image `caab2d76…` no longer exists on the host (evidence: this
  record + the retained build log).

## Out of scope

- The Bourse Direct provider recipe (issue #51) — blocked on this landing; a
  separate queue item.
- The operator-installed trusted catalog source
  (`recipes_playwright/bourse_direct_adapter.py`) — not part of the repo.
- The remaining queue items (#68, #71, #62, #64 per the triage plan Task 3).
- Live Bourse Direct portal verification (no credentials; the author's test
  suite uses a local HTTP server, not the live portal).

## Open questions

- None pending at S2.

## Stage log

- S1 (2026-12-07): review complete; findings F1–F5; head `3388d99…`
  (unchanged vs remote); 14-file classification (3 new / 5 clean / 4 no-overlap
  / 2 manual); code review + process + cross-PR green; `prepare()` gating
  verified (manual-gated, returns `None` for non-adapter recipes; `adapter_candidate`
  assigned in the gate it is referenced).
- S2 (2026-12-07): plan doc committed to `origin/dev` (`fcfc7cc`); verdict
  Approve with maintainer changes; status AWAITING-DECISION.
- S3 (2026-12-07): proposal presented (14 files: 12 verbatim [3 new + 5 clean +
  4 hunk], 2 manual [runner.py 6 insertions, CHANGELOG bullet], 1 F3 reflow in
  RECIPE_METHODS.md; 3 commits feat/test/doc; 121 private deletions skipped).
  User confirmed as-is.
- S4 (2026-12-07): preflight clean — on `dev` `fcfc7cc`, PR head unchanged
  (`3388d99…` via `ls-remote`), pre-images re-verified (5 clean, 3 absent, 4
  no-overlap). Applied: 8 byte-for-byte from `refs/pr/60` (3 new + 5 clean);
  4 no-overlap via `git apply --3way` (Dockerfile, README, RECIPE_METHODS,
  test_bc_calendar — all "cleanly"); F3 reflow applied to RECIPE_METHODS.md;
  runner.py 6 insertions (L105 / L1586 / L1678 / L1820+L1828 / L2132 /
  L2414+L2481); CHANGELOG bullet appended after the NetCologne entry. py_compile
  OK on all 8 changed Python files. Tree left dirty (uncommitted) for S5;
  status INTEGRATING.
- S5 (2026-12-07): validation on the exact dirty dev tree (content hash
  `c2910de8…45fc`), all green:
  - Boundary test suite `tests/test_bc_bourse_direct_boundary.py`: **26/26
    passed** (20.3 s; headless Chromium + local HTTP server + isolated DBs).
  - Full regression `tests/run_regression.py --ini tests/bc_regression.ini`:
    **VERDICT: PASS** — 7 scenarios / 8 PDFs, all expectations matched
    (harness exit 0; `sys.exit(0 if all_ok else 1)`).
  - ruff (F821, E4/E7/E9) on all 8 changed/new Python files: nothing new —
    the only hits are 3 pre-existing in `BillCollectorServices_pw.py`
    (E402/E711/E701, identical at `dev` HEAD).
  - bandit (worktree vs `dev` HEAD baseline): nothing new in production code;
    new-file findings only in the test suite (B101 asserts — same as the
    pre-existing `test_bc_calendar.py` baseline — and B105 on the `'synthetic'`
    fixture name, false positive). `bourse_direct_boundary.py` itself: zero
    findings.
  - Schema/CheckRecipe: `validate_recipe` over all 19 shipped recipes → 0
    failures; the shipped boundary suite additionally proves
    `validate_recipe` accepts the `bourse_direct` recipe and rejects the
    corrupt-adapter variants.
  - Deployment-process block (triggered: Dockerfile) — user-confirmed
    "run on the NAS" at the S5 gate; executed on `192.168.1.99`: build
    successful (`caab2d76…`), canary check exit 0 (18 excluded / 5 retained),
    smoke container daemon up + `/_alive` ok, full cleanup with the
    pre-run v0.7 `latest` image restored (see Deployment validation).
  - Skill doc fix: pr-review S5 canary expectation 19→18 (stale since
    `78f5902`).
  User confirmed the deployment-validation result at the S5 gate (2026-12-07)
  -> Status: VALIDATED. The tree stays dirty until S7 commits; S6
  (documentation) is next.
- S6 (2026-12-07): documentation pass on the exact S5 tree. CHANGELOG
  `## [Unreleased]` -> `### Added` carries the S3-confirmed bullet (applied in
  S4, wording unchanged, public-safe, references issue #51). The README
  Recipe-editor line links the boundary doc (applied in S4). CONTRIBUTING.md
  needs no change: its Shared-interfaces rule is generic (the recipe-contract
  process is unchanged and was followed via issue #59). The three new public
  files (boundary module, boundary doc, test suite) scanned clean for private
  references (Gitea host, NAS paths, LAN addresses, private dirs). The plan
   doc already records validation + integration details (S5). User confirmed
   the docs at the S6 gate (2026-12-07) -> S6 complete. Next: S7 (commit +
   push, Gitea first, then GitHub mirror, PR close + issue handling). S7
   preflight note: since the S5 user confirmation the tree moved only via
   doc-only `.kilo/` commits (e6656de, 9b49098, cc87082, f986e5f) — no
    app-content change; verify the working-tree content hash still matches
    `c2910de8fab6d50b119973e78d29f2e4bd9f768ec91bdde667721a87f7cb45fc`
    before committing. PR #60 body re-checked 2026-12-07: still open, head
    unchanged at `3388d996…`, no "Closes" keyword (references #59/#51), so
    issue handling at S7.5 is: close #59 (boundary delivered) with comment,
    leave #51 open (provider recipe acceptance not yet met) with comment.
- S7 (2026-12-07): commit + push, Gitea first, then GitHub; all user gates
  confirmed.
  - Preflight: working-tree content hash recomputed =
    `c2910de8…45fc` (identical to the S5-validated tree; no app-content
    change since the NAS deployment validation); PR head unchanged
    (`3388d996…` via `ls-remote`); PR #60 open, unmerged, at preflight.
  - S7.1: the 3 S3-confirmed commits, per-item user-confirmed —
    `d463b8f` feat (8 files: adapter module, runner/collection/methods/
    notice, legacy runner, schema, Dockerfile), `4b5a766` test (boundary
    suite + calendar match broadening), `95c4d57` doc (boundary doc,
    RECIPE_METHODS, README, CHANGELOG); pushed `origin/dev`
    (`41c27c8..95c4d57`), tree clean.
  - S7.2: promotion (user-gated) — `main` ff-only `d8d734d..95c4d57`,
    pushed `origin/main`; `git diff main dev` empty, clean, on `main`.
    No tag (not a release).
  - S7.3: mirror `bash .private/sync_github.sh` — `github/main`
    `a172f43..0a94544` (forced update, sanitize-by-amend; hashes differ
    from Gitea by design). Public gate: root listing has no `.kilo`,
    `.vscode`, `.private`, `openwiki`, `AGENTS.md`, `.openwikiignore`;
    `.github/workflows` holds only the public `publish.yml`; the three new
    public files (boundary module, boundary doc, test suite) present.
  - S7.4: PR #60 close comment posted
    (https://github.com/s-t-e-f-a-n/BillCollector/pull/60#issuecomment-7497115508),
    PR closed without merge (`PATCH pulls/60` 200; verified `state: closed`,
    `merged: false`).
  - S7.5: issue #59 comment posted + closed with `state_reason: completed`
    (https://github.com/s-t-e-f-a-n/BillCollector/issues/59#issuecomment-7497116636);
    issue #51 comment posted, left open (provider recipe acceptance not yet
    met — https://github.com/s-t-e-f-a-n/BillCollector/issues/51#issuecomment-7497117834).
  - S7.6: n/a (removed step — no GitHub Discussion entries based on PRs).
  - Status: DELIVERED.
