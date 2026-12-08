# Plan: PR #64 review — keep noVNC assets without unused runtime tooling

> Status: DELIVERED (2026-12-08, PR closed 20:50Z) — S7 done: commits
> `78411d5` (build: docker) + `d43fad6` (test: image) + `add3153`
> (doc: changelog+readme) on Gitea `dev`/`main` (both at `add3153`); GitHub
> mirror `main` at `3a2094b` (public gate clean — no private paths, only the
> pre-existing publish.yml workflow, integrated content incl. the F1-adapted
> check verified present). PR #64 closed without merge with the
> publication-routine close comment (`#issuecomment-7529060344`); issue #63
> closed as completed (`#issuecomment-7529061471`).

## PR metadata

- PR: [#64](https://github.com/s-t-e-f-a-n/BillCollector/pull/64) "Keep noVNC
  assets without unused runtime tooling" (author: flowcool, CONTRIBUTOR)
- Head: `ad409dcc0a6bfef43be4efb790152b4eb4b6c099`
  (branch `fix/upstream-novnc-runtime-20261107`, refreshed 2026-11-12 per the
  author comment; `git ls-remote` + fetch verified at S1)
- Base: `5e5769c27d089ad48264ac91274700342beadc79` (= current `github/main`)
- Merge base: `b7ae740456eff286b72487105ba0744ee7bf108e`
  ("doc: changelog — finalize v0.5 section", 2026-11-11; ancestor of
  `github/main`, so no orphaned public history — the PR branch is behind)
- Closes: issue #63
- State: open, not draft; GitHub `mergeable_state: dirty` (main moved after
  the PR branched — expected, integration is file-level)
- Local state at review: Gitea `dev` = `d21bb08c`, `main` = `48837045`,
  `github/main` = `5e5769c2`
- PR commits (merge base..head):
  - `2209e3e` "doc: ZIP transport contract, unpack option, changelog entry" —
    fork-sync commit; its public content already delivered on the canonical
    line (ZIP transport docs are in dev), only the private-file removals
    survive into the net diff
  - `8d7c8b8` "build: keep noVNC assets without unused runtime tooling" — the
    substantive change (CHANGELOG +4, Dockerfile +17/-2, README +2,
    tests/check_image_runtime.py +40)
  - `10a7820` "doc: readme — pin the published-image sample tag to v0.5" —
    recommit of canonical `ad65a46` (already in `github/main` history); the
    v0.5 pin is stale on dev (dev pins v0.7)
  - `ad409dc` "Align noVNC PR documentation with upstream v0.5" — the
    2026-11-12 refresh (install-guide/changelog conflict resolution, label
    placement); its intermediate file churn cancels out: the net
    merge-base..head diff is exactly the 4 M files below

## File classification (merge base...refs/pr/64)

- 109 D files — all under `.kilo/`, `.private/`, `.vscode/`, `openwiki/`,
  `AGENTS.md`, `.openwikiignore`, `.github/workflows/openwiki-update.yml`
  (fork-side sanitization artifacts; none present in current `github/main`,
  verified) — **skip, never applied from a PR head**
- 4 M files — the candidates:
  | File | PR delta | Class |
  |---|---|---|
  | `Dockerfile` | +17/-2 | candidate (manual hunks, dev diverged) |
  | `tests/check_image_runtime.py` | +40 | candidate (applies clean; port adaptation required, F1) |
  | `CHANGELOG.md` | +7 | candidate (manual merge into dev's Unreleased) |
  | `README.md` | +6/-2 | candidate (1 hunk applies; 2 pin hunks stale, skip) |

## Verdict

**Approve with maintainer changes.** The PR's 4-file net change is sound and
fully addresses issue #63. One maintainer-side change is required (F1): the
new `check_novnc()` hard-codes websockify port 6098, which on dev is owned by
Xvfb :98's TCP listener (WSL2 X-transport fix, post-merge-base); move the
check's websockify port to 6198 (confirmed free against dev's port map — see
F1). All other hunks apply as authored (with the two stale v0.5 README pin
hunks skipped, F2).

## Verified facts

- Net change shape: `FROM ubuntu:24.04 AS base` → new `novnc-assets` stage
  (`apt-get download novnc` + `dpkg-deb --extract novnc_*.deb /novnc-assets`)
  → `FROM base AS runtime`; `novnc` removed from the runtime apt list;
  `COPY --from=novnc-assets` of `/usr/share/novnc` and
  `/usr/share/doc/novnc/copyright` after the apt layer.
- Serving mechanism unchanged: `display.py` sets
  `NOVNC_WEB_DIR = Path("/usr/share/novnc")` and launches websockify with
  `--web /usr/share/novnc` whenever that directory exists
  (dev `display.py:41`, spawn at ~L333–337). The copied assets keep the
  existing C6 access path (`/vnc/<port>/` on the UI port) intact.
- `start_display_stack(display, rfb_auth_file=None, websockify_port=None,
  binaries=None)` exists on dev with the signature the new test calls;
  `config.py` import is side-effect-free (path computation only) — safe for
  the in-image `sys.path.insert(0, "/apps")` import in the new check.
- Default display range on dev is 99..114 (`display_start=99`,
  `display_count=16` in `config.DEFAULT_SETTINGS`); the check's display 98
  sits just below the production range (Xvfb TCP 6098, x11vnc 5998).
- The WSL2 X transport fix (`88923e9`, dev-only, post-merge-base) spawns
  Xvfb with `-listen tcp` → Xvfb :98 owns TCP port 6000+98 = **6098**, which
  is exactly the port the PR's check hard-codes for websockify (see F1).
  At the PR's merge base Xvfb ran unix-socket-only, so the PR's pairing was
  valid there.
- dev's apt layer already carries the PR #62 additions (`apt
  libapt-pkg6.0t64`, `libbrotli1 libcares2 libpcre2-8-0 zlib1g`, delivered
  2026-12-08, commit `a0680a5`) and `xclip`; the PR #62 review pre-flagged
  this same-layer overlap (#62 first, #64 after — ordering now satisfied).
- dev's `tests/check_image_runtime.py` is byte-identical to the merge-base
  version (0-line diff) — all three test hunks have intact anchors.
- Ubuntu 24.04's default dpkg path-exclude keeps `/usr/share/doc/*/copyright`
  in the package, so the copyright COPY source exists in the extracted deb.
- The image runtime regression path (`tests/run_sandbox_container.py
  --runtime-regression`) runs `check_image_runtime.py` in an isolated
  `--network none` container; the new check is loopback-only (127.0.0.1
  websockify/Xvfb/chromium), so it runs under that constraint.
- Issue #63 acceptance (separate build stage for the assets, kept copyright,
  dpkg-inventory note, image regression proving websocket/RFB, contracts
  unchanged) is fully addressed by the PR content.

## Code review findings

- **F1 (blocking, test) — websockify/Xvfb port collision on dev.**
  `check_novnc()` calls `start_display_stack(98, websockify_port=6098)` and
  polls `http://127.0.0.1:6098/vnc_lite.html`. On dev, Xvfb :98 is spawned
  with `-listen tcp` (WSL2 X transport fix, post-merge-base) and owns
  0.0.0.0:6098 (6000+display) before websockify starts; websockify then
  fails to bind 127.0.0.1:6098 (EADDRINUSE), the poll reaches Xvfb's X11 TCP
  listener instead of the client, and the check fails after its 30 s
  deadline — the S5 `--runtime-regression` image run would fail. Valid at the
  PR's base (unix-socket-only Xvfb), broken by dev drift. Adaptation (S2
  confirmed): keep display 98, move the check's websockify port out of 6098 to
  **6198** — verified free against dev's port map (`display.py`: prod
  websockify 6080..6095, prod Xvfb TCP 6099..6114, x11vnc 5999..6014, CDP
  9222..9237; check display 98 owns Xvfb TCP 6098 + x11vnc 5998) — with a
  short comment; 2-line change in `check_novnc()` (the `start_display_stack`
  call + the poll URL).
- **F2 (skip) — stale README tag pin.** The PR pins `v0.5` in the quickstart
  `docker pull` example and the reference compose `image:` line (recommit of
  canonical `ad65a46`). dev already pins `v0.7` (v0.7 release + triage Task 1,
  commit `41a0ba2`). Applying the PR's pins would regress the docs — skip
  both hunks, keep dev's `v0.7`.
- **F3 (nit, optional) — apt-layer comment.** dev's apt-layer comment
  ("…x11vnc + websockify/noVNC live view + xclip…") describes the noVNC
  client as coming from the apt layer; after this change it is a copied
  asset. The new COPY comment directly below explains the arrangement;
  updating the apt comment is optional and not part of the PR.
- `Dockerfile`: the stage split is sound — the `novnc-assets` stage is
  extract-only (download + `dpkg-deb --extract`, never a runtime base), the
  signed-package comment is accurate (apt authenticates the deb via the
  signed Release file), no lists cleanup needed in a discarded stage, the
  `TARGETARCH` amd64 guard stays in the runtime stage. Placement of the COPY
  block on dev: immediately after the apt layer (before the Google Chrome
  layer), matching the PR's relative position.
- `tests/check_image_runtime.py`: the new `--novnc` mode starts the real
  display stack (Xvfb + x11vnc `-forever` + websockify `--web`), polls the
  shipped `vnc_lite.html`, drives it with headless Chromium (sandbox on,
  matching the existing checks) and asserts the noVNC `#status` reaches
  "Connected to …" plus exactly one framebuffer canvas — a real
  websocket/RFB proof, not a static-file check. `# nosec B310` on the
  loopback URL matches existing style; no new imports needed; the 90 s
  subprocess timeout covers the internal 30 s+30 s budgets.
- `CHANGELOG.md`: one `### Added` bullet for the runtime check + asset
  extraction, cites issue #63; consistent with dev's issue-citation style
  (e.g. the #68/#60 entries).
- `README.md` noVNC paragraph: accurate against dev's `display.py` behavior
  (`/usr/share/novnc` served via the existing websockify process, copyright
  at `/usr/share/doc/novnc/copyright`, assets outside the dpkg inventory,
  "check the build's downloaded noVNC version when updating" — the
  version-drift caveat the issue requires).
- No secrets, no new runtime network exposure (build-time `apt-get download`
  only), no shared-interface changes (DB schema, control protocol, recipe
  contract, exit codes untouched).

## Risks

- Image rebuild invalidates the apt layer and everything above it (novnc
  download stage, chrome layer, pip/playwright, app COPY) — one-time build
  cost on the validation host.
- The noVNC client version floats with Ubuntu's archive (no pin); the
  README caveat covers it, and the S5 image run re-proves websocket/RFB.
- Copied assets are outside dpkg registration (documented; accepted by the
  issue — OS package scans will not track noVNC itself).
- The F1 adaptation must be re-proven by the S5 in-image run (the PR's own
  receipts bind to the pre-adaptation port pairing on the PR's base).
- dev drift since S1 would require re-running the pre-image checks (S4
  preflight).

## Integration plan (per file) — confirmed S2

| File | PR state | Action |
|---|---|---|
| `Dockerfile` | M | Manual hunks onto dev: (1) `FROM ubuntu:24.04` → `AS base` + `novnc-assets` stage + `FROM base AS runtime` before `ARG TARGETARCH`; (2) apt line `xvfb x11vnc websockify novnc xclip` → drop `novnc`; (3) COPY block after the apt layer, before the Chrome layer. Exact PR text |
| `tests/check_image_runtime.py` | M | Apply the PR's 3 hunks, then the F1 adaptation: `websockify_port=6198` + poll URL `http://127.0.0.1:6198/vnc_lite.html` (+ comment noting the 6098 = Xvfb TCP 6000+98 avoidance) |
| `CHANGELOG.md` | M | Manual merge: append the PR's bullet to dev's existing `### Added` under `## [Unreleased]` |
| `README.md` | M | Apply only the noVNC paragraph hunk (anchor: after "Local virtual environments keep their installers.", before "#### First start (both paths)"); skip both v0.5 pin hunks (dev v0.7) |
| 109 D files (`.kilo/`, `.private/`, `.vscode/`, `openwiki/`, `AGENTS.md`, `.openwikiignore`, `.github/workflows/openwiki-update.yml`) | D | Skip — fork-side sanitization artifacts, never applied |

## Validation plan — confirmed S2

- `apps/.venv/bin/python -m unittest` baseline on the touched test module is
  not applicable (the change is an in-image check, no unittest module); run
  the full regression instead:
  `apps/.venv/bin/python tests/run_regression.py --ini tests/bc_regression.ini`
  → exit 0 (7 scenarios / 8 PDFs, VERDICT: PASS).
- ruff (F821, E4/E7/E9) + bandit on `tests/check_image_runtime.py` → nothing
  new beyond the known baseline (B310 nosec already annotated).
- `bash -n` not applicable (no shell script changes).
- Deployment-process validation: **triggered** (Dockerfile + the image
  runtime check changed) — full block on the Docker-capable host (NAS):
  `bash install_docker-image.sh` (build), `python3 tests/check_docker_context.py`
  (canary expectation per the skill), smoke run of the container. The
  in-image `--runtime-regression` (including the adapted `check_novnc`)
  must pass on the freshly built image; additionally read back
  `/usr/share/novnc` presence + `dpkg -l | grep novnc` empty in the image to
  confirm the asset-only contract.
- User gate on the deployment validation result before S6/S7.

## Deployment validation

Completed 2026-12-08 on the NAS (`root@192.168.1.99`) against the exact dev
tree (dirty, pre-commit), transferred to scratch dir `/tmp/bc-pr64` (sha256
of all 4 changed files verified identical local + NAS: Dockerfile
`7e07e331…`, tests/check_image_runtime.py `a0ed6076…`, CHANGELOG.md
`144b0763…`, README.md `a37fcf90…`). Scratch image tag `billcollector:pr64val`;
production `billcollector:latest` and the running production container (Up
2 days healthy, host port 8766) were never touched.

- Host full regression (venv, pre-transfer): **VERDICT: PASS** — 7 scenarios
  / 8 PDFs, all expectations matched. ruff (F821, E4/E7/E9) + bandit on
  `tests/check_image_runtime.py`: clean (B310 nosec pre-annotated).
- Docker-context canary (`check_docker_context.py` from the transferred
  tree): "18 private canaries excluded, 5 source files retained" — PASS (the
  skill text's "19" is stale, as already recorded in the PR #62 validation).
- Build: `DOCKER_BUILDKIT=1 docker build --build-arg APP_UID=1000 --build-arg
  APP_GID=1000 --build-arg VERSION=pr64val -t billcollector:pr64val .` —
  BUILD OK, image `sha256:5f0c7183ebc1…` (the build log's 7 "error" matches
  are `liberror-perl` apt noise only).
- In-image asset read-back (`billcollector:pr64val`):
  `/usr/share/novnc/vnc_lite.html` present, 116 files (== the PR's baseline
  asset count), `/usr/share/doc/novnc/copyright` present, `dpkg -l | grep -i
  novnc` empty (package not installed), no node/python3-pillow packages —
  the asset-only contract holds.
- Runtime check (`check_image_runtime.py` on the scratch image, `--network
  none`, seccomp): **PASS** Chromium headless=True; **PASS** Chromium
  headless=False; **PASS noVNC browser client and websocket/RFB connection**
  (the new `check_novnc` with the F1-adapted port 6198 — the adaptation is
  proven in-image); **PASS** NiceGUI daemon startup; plus a full in-image
  regression (7 scenarios / 8 PDFs) — **VERDICT: PASS**.
- Smoke run: `docker run -e BC_UI_HOST=0.0.0.0 -p 127.0.0.1:8767:8000
  billcollector:pr64val python3 -m billcollector serve` — `/_alive` → `ok`,
  `/` → 307 (auth redirect) — PASS. Two earlier scratch attempts failed on
  harness artifacts, not the image: a root-owned scratch Downloads volume
  the UID-1000 app user cannot write, and the daemon's default 127.0.0.1
  bind inside the container (production sets `BC_UI_HOST`).
- Cleanup: scratch image `billcollector:pr64val` removed, scratch dir
  `/tmp/bc-pr64` removed. Production container confirmed still Up (healthy)
  after cleanup.
- User gate: pre-authorized ("proceed and only stop at s7", 2026-12-08);
  the deployment validation result PASS is presented at the S7 gate.

## Documentation (S6)

- `CHANGELOG.md`: the PR's `### Added` bullet (noVNC browser-client runtime
  check + asset extraction, cites issue #63) was merged into dev's
  `## [Unreleased]` in S4 — it is the integrated entry; sanitized,
  public-safe, consistent with the issue-citation style of the #60/#68/#71
  entries.
- `README.md`: the noVNC assets paragraph (build-from-source section) applied
  in S4; the two stale v0.5 pin hunks skipped (F2 — dev keeps v0.7).
- No CONTRIBUTING changes (no contributor-rule change). Host-side
  (non-Docker) docs intentionally unchanged (out of scope above).

## Out of scope

- PR #73 (flowcool, "Accept optional transitions in protected login",
  opened 2026-12-08, new — not yet in the triage queue): touches
  `runner.py` + `tests/test_bc_login.py` + CHANGELOG/README; no subsystem
  overlap with #64, no ordering dependency; separate queue item.
- Host-side (non-Docker) docs keep `apt install x11vnc websockify novnc`
  (README dev-host section, `display.py` missing-binary hint) — correct as
  is; this PR only changes the image.
- Re-running Trivy on a rebuilt upstream image (the PR's 122→72 finding
  count is fork-scoped evidence, recorded in the PR body; the S5 build
  re-proves the package inventory shrink).
- The noVNC version-drift policy (README caveat only, per the issue).

## Cross-PR

- PR #62 (same Dockerfile apt layer) — delivered 2026-12-08 before this
  review; the #62-first/#64-after ordering from the triage queue is
  satisfied; the `novnc` removal applies to the post-#62 apt line.
- PR #73 (open, new 2026-12-08) — CHANGELOG/README shared with #64;
  whichever merges second re-merges the Unreleased/README context (routine).

## Process check (CONTRIBUTING.md)

- Issue referenced: yes (#63, "Closes #63").
- Intended behavior + verification stated: yes (issue + PR body).
- Proof shipped: yes — original image digest bound to receipts
  (`sha256:a0be6fd8…`), 116 assets SHA-256-identical to baseline, dpkg
  inventory −63 packages / +0, same-database Trivy 122→72 (50 removed, none
  added), sandbox + headless/headed Chromium + real noVNC websocket/RFB +
  daemon + 7 legacy scenarios on the original image, reproduce commands for
  an isolated re-qualification.
- AI assistance disclosed: yes (issue + PR body).
- Secrets: none in the 4-file diff.
- Network exposure: build-time only; no runtime exposure.
- Shared interfaces: unchanged.

## Open questions

- None. The F1 adapted port (6198) was confirmed free against dev's port map
  in S2 (see F1).
