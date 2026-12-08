# PR #62 Review: build: refresh inherited Ubuntu runtime security packages

> Status: DELIVERED (2026-12-08, PR closed 08:27Z) — S7 done: commits
> `a0680a5` (build: docker) + `99ab98c` (doc: changelog) on Gitea `dev`/`main`
> (both at `4883704` with the S6 plan-doc commit); GitHub mirror `main` at
> `5e5769c` (public gate clean — no private paths, integrated content present).
> PR #62 closed without merge with the publication-routine close comment
> (`#issuecomment-7510905785`); issue #61 closed as completed
> (`#issuecomment-7510920731`). Plan moved to `completed/`.

## PR metadata

- PR: https://github.com/s-t-e-f-a-n/BillCollector/pull/62 (open)
- Author: flowcool, head branch `fix/upstream-runtime-security-20261106`
- Head hash at S1 fetch: `5bc5714f3355af174749385f795b49eadbc9d51d`
- Base: `s-t-e-f-a-n:main` @ `1d42900f2611b033d87d489fb5b81e16acf5cc29`
  (= current `github/main` tip at review time)
- Issue ref: "Closes #61" (Refresh inherited Ubuntu runtime packages during
  image builds; open)
- Created 2026-11-06, last head push 2026-12-08 (base auto-updated)
- AI assistance disclosed in PR body: OpenAI Codex prepared the issue and
  patch; submitter verified the evidence
- One author issue comment (2026-11-12): re-checked against public `10a7820`,
  "No application, recipe or schema change is included."
- Local state at review: `dev` = `origin/dev` = `8450b59`;
  `main` = `origin/main` = `143fee4`; `github/main` = `1d42900`

## Verdict

**Approve with maintainer-side changes.** The substantive PR content is a
two-line addition to the `Dockerfile` APT install layer (explicit refresh of
six inherited Ubuntu runtime packages). The dev `Dockerfile` diverged from
the PR merge base (VERSION/LABEL/xclip additions), so the hunk is applied
manually onto dev's apt layer. No other PR-head content needs integrating
(see Integration plan). A maintainer-authored CHANGELOG entry is added for
the integrated change (the PR ships without one).

## Verified facts

- Merge base `b59354f` ("test: bounded ZIP extraction coverage for
  download_all") is a common ancestor of `refs/pr/62`, `github/main`, Gitea
  `dev` and Gitea `main`: the public history shares Gitea's older commit
  SHAs, and the mirror rewrites only the tip (sanitize-by-amend). The public
  history has carried the private agent-context paths in its older commits
  since the earliest publication (oldest `.kilo` addition `92a13bb`); the
  tip tree is clean and the publication gate checks the tip listing.
  Pre-existing state, not introduced by this PR.
- PR commits over the merge base:
  - `2209e3e` "doc: ZIP transport contract, unpack option, changelog entry"
    — a fork-side commit (not in the public history, not in dev). It bundles
    (a) deletion of ~100 private paths (fork-side sanitization of a base
    commit whose tree still carries them) and (b) the `unpack: pdf` ZIP
    transport docs, which are already in dev from the PR #58 cycle
    (CHANGELOG.md:246, README.md:454, doc/RECIPE_AUTHORING.md:185,
    doc/RECIPE_METHODS.md:212).
  - `5bc5714` "build: refresh inherited Ubuntu runtime security packages"
    — the PR's substantive content: two `Dockerfile` lines.
- All six explicitly installed packages are already present in the image
  (`apt`/`libapt-pkg6.0t64` ship in the ubuntu:24.04 base; `libbrotli1`,
  `libcares2`, `libpcre2-8-0`, `zlib1g` are transitive dependencies of
  installed packages) — the change upgrades them in place; no new binaries,
  services, or configuration.
- PR-body credential-free probe (ubuntu:24.04@sha256:68ee2200…, 2026-11-06):
  PCRE 10.42-4ubuntu2.1 -> 10.42-4ubuntu2.2 after the explicit install;
  Trivy 0.70.0 (2026-11-06 DB) on the exact published fork image: the seven
  PCRE CVEs are absent (fork qualification, explicitly bounded in the body).
- Issue #61 acceptance: credential-free probe from the older base digest,
  exact package-update command, PCRE >= 10.42-4ubuntu2.2 read-back — the PR
  body provides exactly this.
- No added files, no application/recipe/schema/test changes, no secrets, no
  new network exposure, no shared-interface changes.
- Cross-PR: PR #64 (flowcool, "Keep noVNC assets without unused runtime
  tooling") is also open and touches the same Dockerfile apt layer. Triage
  queue (commit `8450b59`) orders #62 next, #64 after — if #64 lands first,
  #62's pre-image checks must be re-run before S4.

## Code review findings

- `Dockerfile` (`5bc5714`): adds `apt libapt-pkg6.0t64` and
  `libbrotli1 libcares2 libpcre2-8-0 zlib1g` to the existing
  `RUN apt-get update && apt-get install -y --no-install-recommends`
  layer. Mechanism is sound: the in-layer `apt-get update` refreshes the
  indexes, and naming a package explicitly makes APT install the candidate
  (newest) version even when an older one already satisfies the dependency.
  Scope is six packages only — no `upgrade`/`dist-upgrade`, no base-image
  change, no Python pins, no application code. Layer-cache impact: the apt
  layer and everything below it (chrome .deb layer, app COPY) rebuild; the
  network-bound pip/playwright layers above stay cached.
- `2209e3e` doc hunks (CHANGELOG / README / RECIPE_AUTHORING /
  RECIPE_METHODS): the ZIP-transport content is already in dev (verified
  byte-identical for those sections); dev is ahead in unrelated sections
  (bourse_direct, manual tasks, data-local, recipe overlay) and must not be
  regressed by applying the PR-head versions.
- No test changes: acceptable for a package-list-only change; S5 covers the
  behavior with the full regression, the image build, an in-image package
  read-back, the runtime check and a daemon smoke run.

## Risks

- Diverged dev `Dockerfile` -> manual hunk application (two lines, no
  ambiguity).
- One-time rebuild cost: apt layer + chrome .deb layer + app COPY.
- PR #64 overlap on the same apt layer (ordering dependency).
- Pre-existing private paths in the public history (tip-only sanitization
  model) — out of scope for this PR.

## Integration plan (per file)

| File | PR state | Action |
|---|---|---|
| `Dockerfile` | M (two apt-layer lines) | Manual: apply the exact two lines into dev's apt layer (dev diverged: `ARG VERSION` + LABEL block + xclip comment) |
| `CHANGELOG.md` | M (`unpack: pdf` entry only) | Skip — already in dev (line 246). S6 adds a maintainer-authored `### Security` entry for this change |
| `README.md` | M (unpack:pdf line only) | Skip — already in dev (line 454); dev ahead |
| `doc/RECIPE_AUTHORING.md` | M (ZIP contract section only) | Skip — already in dev (line 185) |
| `doc/RECIPE_METHODS.md` | M (unpack row + link only) | Skip — already in dev (line 212) |
| ~100 files under `.kilo/`, `.private/`, `.vscode/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`, `.github/workflows/` | D (fork-side sanitization artifacts) | Skip — never applied from a PR head |

## S3 proposal (confirmed 2026-12-08, user pre-authorized through S7)

- **Applied from the PR head:** none verbatim — the only substantive file
  (`Dockerfile`) diverged on dev, so its two lines are applied as a manual
  hunk (exact PR content, exact PR placement):
  ```diff
   RUN apt-get update && apt-get install -y --no-install-recommends \
  +    apt libapt-pkg6.0t64 \
       fonts-liberation fonts-dejavu-core fonts-dejavu-mono git \
  +    libbrotli1 libcares2 libpcre2-8-0 zlib1g \
       libasound2t64 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 \
  ```
- **Skipped:** CHANGELOG.md / README.md / doc/RECIPE_AUTHORING.md /
  doc/RECIPE_METHODS.md (ZIP-transport docs already in dev) and all ~100
  private-path deletions (comparison artifacts).
- **Maintainer-side change (authored, not from the PR):** new
  `### Security` subsection under `## [Unreleased]` in CHANGELOG.md (after
  `### Fixed`), Keep a Changelog order:
  ```
  ### Security

  - The Docker image build now explicitly refreshes inherited Ubuntu runtime
    packages (`apt`, `libapt-pkg6.0t64`, `libbrotli1`, `libcares2`,
    `libpcre2-8-0`, `zlib1g`) in the existing `apt-get update && apt-get
    install` layer, so fresh builds pick up Ubuntu security updates (e.g.
    PCRE 10.42-4ubuntu2.2) instead of the older versions that satisfy the
    existing dependencies. (issue #61)
  ```
- **Commits to create (S7, one concern each):**
  1. `build: docker — refresh inherited Ubuntu runtime packages in the APT
     install layer (PR #62, flowcool)` — Dockerfile.
  2. `doc: changelog — Security entry for the inherited-package refresh
     (PR #62, flowcool)` — CHANGELOG.md.
- **S4 preflight (2026-12-08):** on `dev`, clean tree before the edit;
  `git ls-remote github refs/pull/62/head` = `5bc5714f…` (unchanged since
  S1); pre-image re-checked — the dev `Dockerfile` apt layer was unchanged
  since the review (only plan-doc commits landed in between). Hunk applied;
  the apt layer of the working tree is now byte-identical to the PR head's
  (verified by diff: only the pre-existing dev-side VERSION/LABEL/xclip
  differences remain). Tree left dirty for S5.

## Validation plan (S5)

On the exact dev tree (dirty, pre-commit), from the repo root with the venv:

1. Full regression:
   `apps/.venv/bin/python tests/run_regression.py --ini
   tests/bc_regression.ini` -> exit 0 (7 scenarios / 8 PDFs, VERDICT: PASS).
   No PR unit tests (no Python changes).
2. ruff (F821, E4/E7/E9) + bandit on changed files -> N/A (no Python files
   changed).
3. Deployment-process validation (Dockerfile touched -> full block) on the
   NAS (`root@192.168.1.99`, Docker-capable production host):
   - No shell scripts changed -> `bash -n` N/A.
   - Transfer the exact dirty tree to a scratch directory on the NAS
     (tar over ssh; no refs pushed to Gitea; the production checkout at
     `REMOTE_PATH` is untouched).
   - Build the exact command `install_docker-image.sh` runs, under a scratch
     tag so the production `billcollector:latest` tag is never touched:
     `docker build --build-arg APP_UID=1000 --build-arg APP_GID=1000
     --build-arg VERSION=pr62val -t billcollector:pr62val <scratch tree>`.
   - `python3 tests/check_docker_context.py` from the transferred tree ->
     "Docker context: 18 private canaries excluded, 5 source files
     retained" (the skill text's "19" is stale since `78f5902`; the script
     ships 18 canaries).
   - In-image package read-back on `billcollector:pr62val`:
     `dpkg-query -W apt libapt-pkg6.0t64 libbrotli1 libcares2
     libpcre2-8-0 zlib1g` -> PCRE >= 10.42-4ubuntu2.2.
   - Runtime check on the scratch image:
     `docker run --rm --network none --shm-size 256m
     --security-opt seccomp=$PWD/docker/chromium-seccomp.json
     -v $PWD/tests:/checks:ro --entrypoint python3
     billcollector:pr62val /checks/check_image_runtime.py`.
   - Smoke run: daemon `python3 -m billcollector serve` from the scratch
     image on a scratch port bound to 127.0.0.1 (production holds host port
     8766) with scratch data volumes; verify the HTTP service comes up;
     stop it.
   - Cleanup: remove the scratch image and scratch directory.
4. Gate: the user confirms the deployment validation result (or a recorded
   skip) before S7 commits or pushes to `main`.

## Deployment validation

Completed 2026-12-08 on the NAS (`root@192.168.1.99`) against the exact dev
tree (dirty, pre-commit), transferred to scratch dir `/tmp/bc-pr62` (Dockerfile
sha256 `759e787b02a3…991d80` verified identical local + NAS). Scratch image tag
`billcollector:pr62val`; production `billcollector:latest` and the running
production container (Up ~45h healthy, host port 8766) were never touched.

- Host full regression (venv, pre-transfer): **VERDICT: PASS** — 7 scenarios /
  8 PDFs, all expectations matched (testhappy x3 success; testgraceful success
  with expected step-15 warning; testbadlogin / testempty / testdlfail failed
  as expected). ruff + bandit: N/A (no Python files changed).
- Docker-context canary (`check_docker_context.py` from transferred tree):
  "18 private canaries excluded, 5 source files retained" — PASS (skill text's
  "19" is stale; see Validation plan step 3).
- Build: `DOCKER_BUILDKIT=1 docker build --build-arg APP_UID=1000 --build-arg
  APP_GID=1000 --build-arg VERSION=pr62val -t billcollector:pr62val .` —
  BUILD_RC=0, image `sha256:ba1e77b96c77…`.
- In-image package read-back (`dpkg-query -W` on `billcollector:pr62val`):
  `apt 2.8.4ubuntu0.1`, `libapt-pkg6.0t64 2.8.4ubuntu0.1`,
  `libbrotli1 1.1.0-2ubuntu0.1`, `libcares2 1.27.0-1.0ubuntu1.1`,
  `libpcre2-8-0 10.42-4ubuntu2.2` (== issue #61 target, PASS),
  `zlib1g 1:1.3.dfsg-3.1ubuntu2.3`.
- Runtime check (`check_image_runtime.py` on the scratch image, `--network
  none`, seccomp): **PASS** Chromium headless=True; **PASS** Chromium
  headless=False; **PASS** NiceGUI daemon startup; plus a full in-image
  regression (7 scenarios / 8 PDFs) — **VERDICT: PASS**.
- Cleanup: scratch image `billcollector:pr62val` removed, scratch dir
  `/tmp/bc-pr62` removed. Production container confirmed still Up (healthy)
  after cleanup.
- User gate: pre-authorized ("proceed … until s7", 2026-12-08); deployment
  validation result PASS confirmed before S7 commits.

## Out of scope

- NAS production deployment (deploy skill Stage 5 is a separate user
  decision; the production container keeps its current image).
- Release/tag (not decided for this PR).
- PR #64 (noVNC runtime tooling) — separate PR, separate workflow chain.
- Pre-existing private paths in the public history — not introduced by this
  PR; the tip-only sanitization model is unchanged.

## Open questions

None.
