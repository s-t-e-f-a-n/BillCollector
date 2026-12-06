# UI version chip linked to the git release tag (v0.7 cycle)

> Status: DELIVERED (2026-12-06) — all 9 tasks committed and pushed to
> `origin/dev` (`76ec9c0` feat tasks 1–7, `9fd0964` doc tasks 8–9).
> Validated 2026-12-06 at the dev tip: full pytest 1175 passed / 10
> skipped, ruff clean. The local docker smoke is not runnable in this
> WSL2 environment (no Docker); the `BILLCOLLECTOR_VERSION` build-arg
> wiring is verified at the v0.7 NAS deploy (Stage 5: build log
> `[INFO] Image version: v0.7` + `docker inspect`).

Replace the stale hardcoded `__version__ = "0.1.0"` (`apps/billcollector/__init__.py:13`)
with the actual git state of the build, and make any deviation from the exact
release tag visible in the UI. Also carries the missing **manual-task-mode**
CHANGELOG bullet identified during the v0.7 roadmap discussion.

Lands on `dev` **before** the v0.7 CHANGELOG finalization, so the v0.7 tag
carries the feature and the v0.7 NAS image is the first to show a clean `v0.7`
chip.

## Locked rules (agreed with the user, 2026-12-04)

The displayed version is `git describe --tags --abbrev=7 --always` of the
commit the running code was built from — never a hand-maintained constant.

| # | Case | Chip shows | Tooltip (note) | Styling |
|---|---|---|---|---|
| R1 | Build commit **is exactly a release tag** (`vX.Y`) | `v0.7` | "Release v0.7" | neutral (today's slate) |
| R2 | **Tag + N commits** (dev/main between releases) | `v0.7-13-g3bed43b` | "13 commits ahead of v0.7" | **amber** |
| R3 | **No release tag reachable** | `g3bed43b` | "Commit 3bed43b - no release tag in history" | amber |
| R4 | **No git info** (no env var, no repo) | `dev` | "Development build without git version info" | amber |

- **R5** Fixed at build/start, no runtime drift: docker = baked into the
  image as an env var; bare dev run = resolved from the working tree at
  process start, cached for the process. The UI never queries a remote.
- **R6** Resolution chain: `BILLCOLLECTOR_VERSION` env var (docker path) →
  best-effort `git describe` (subprocess, short timeout, dev path) → `"dev"`.
  The `0.1.0` constant is deleted and can never appear again.
- **R7** Lineage (doc note, not display): the hash belongs to the lineage the
  build checkout came from (Gitea for NAS deploys; the sanitized mirror
  lineage for mirror builds — hashes differ by design).
- **R8** All existing display sites inherit automatically (header chip,
  header pill tooltip, the `BillCollector v…` string) because they all read
  the one `__version__`.
- Anything not matching a rule shape (e.g. a branch name from a
  `workflow_dispatch` build, where `publish.yml` passes `VERSION=<branch>`):
  amber, note "Not a release build".

Verified current baseline: `git describe --tags --abbrev=7 --always` on the
dev tip (`3bed43b`) yields `v0.6-132-g3bed43b` — i.e. today's dev tree would
render R2 amber, and after tagging v0.7 the promoted tip renders exactly
`v0.7` (R1).

## Context the executor needs

- The image is built **on the NAS from the full Gitea checkout**
  (`deploy_remote.sh`: fetch + `git reset --hard` in `REMOTE_PATH`, then
  `install_docker-image.sh` runs `docker build` with `COPY apps/. .`): git
  metadata exists at **build time**, not inside the image (no `.git` after
  the COPY). Hence: compute at build time, bake in via `ENV`, resolve at
  import.
- **Cache constraint** (README "Docker Layer Cache Reuse", `Dockerfile:24-29`):
  a per-commit build arg must not invalidate the pip/playwright layers. The
  `LABEL` block is already kept at the end of the Dockerfile "so a per-tag
  `VERSION` invalidates only the final metadata layer". The new ARG must sit
  **after the final COPY/chown/USER**, next to the LABEL.
- **`ARG VERSION=dev` already exists** (`Dockerfile:6`, default `dev`, used
  only by the trailing `org.opencontainers.image.version` LABEL). The GHCR
  publish workflow already passes `VERSION=${{ github.ref_name }}`
  (`.github/workflows/publish.yml:56`) — no workflow change needed; published
  tag images will now feed the chip automatically.
- Docker ARG gotcha: re-declaring an ARG without a default resets a
  previously passed/declared default to empty. Re-declare with the **same**
  `=dev` default.
- `deploy_remote.sh` fetches tags **only** in the tag-deploy case
  (`GIT_BRANCH=v*`); branch deploys (`git fetch origin <branch>`) never
  fetch tags, so a tagless branch-deployed NAS clone would degrade to R3
  instead of R2.
- Only `ui/layout.py` consumes `__version__` (chip label :48, chip tooltip
  :50, pill tooltip :55). No other code reads it.
- **Pre-existing bug to fix:** `ui/layout.py:55` renders
  `f"... BillCollector v{__version__}"` — with today's `0.1.0` that reads
  "v0.1.0", but once `__version__` itself starts with `v`, it renders
  "vv0.6-...". Drop the extra `v`.
- Tests: `tests/conftest.py` puts `apps/` on `sys.path` (import as
  `billcollector`), redirects `BC_*` runtime paths to a temp dir; naming
  convention `tests/test_bc_<module>.py`; run via
  `apps/.venv/bin/python -m pytest` (package is not pip-installed in the
  venv). Lint: `ruff` (root `ruff.toml`).

## Tasks (ordered)

1. **New `apps/billcollector/version.py`** (stdlib only — `os`, `re`,
   `subprocess`, `pathlib`; no package-internal imports, so no circular
   import from `__init__.py`):
   - `resolve_version(environ: Mapping | None = None, repo: Path | None = None) -> str`
     — chain: `BILLCOLLECTOR_VERSION` from `environ` (default
     `os.environ`), stripped, non-empty wins; else
     `subprocess.run(["git", "describe", "--tags", "--abbrev=7", "--always"],
     cwd=<repo>, capture_output=True, text=True, timeout=2, check=True)`
     with `repo` defaulting to the package directory; on any
     `OSError`/`subprocess.SubprocessError`/empty output → `"dev"`.
   - `RELEASE_RE = re.compile(r"^v\d+\.\d+$")` and
     `version_note(version: str) -> str` implementing the tooltip texts for
     the five shapes: exact `vX.Y`; `<base>-<N>-g<hash>` (parse N and base);
     bare `g<hash>` (or raw hash); `dev`; anything else →
     "Not a release build".
2. **`apps/billcollector/__init__.py`** — replace the constant with:
   `__version__ = resolve_version()`, plus `__is_release__` (bool, R1 shape)
   and `__version_note__` (`version_note(__version__)`). Keep the module
   lightweight (the existing docstring constraint — stdlib-only is fine).
3. **`apps/billcollector/ui/layout.py`** — chip label stays `__version__`;
   chip text class `text-slate-400` when `__is_release__` else
   `text-amber-400`; chip tooltip becomes `__version_note__` (the chip text
   already shows the string); pill tooltip: drop the extra `v` (bug above),
   keep the scheduler-state part.
4. **`Dockerfile`** — remove `ARG VERSION=dev` from the top arg block; add,
   just before the trailing `LABEL`:
   ```dockerfile
   # Re-declared after the final COPY/chown/USER so a per-commit value
   # invalidates only this trailing metadata layer (BuildKit cache reuse;
   # see "Docker Layer Cache Reuse" in the README).
   ARG VERSION=dev
   ENV BILLCOLLECTOR_VERSION="${VERSION}"
   ```
   The existing LABEL (which already uses `${VERSION}`) stays after it.
5. **`install_docker-image.sh`** — before the build:
   `VERSION="$(git -C "$SCRIPT_DIR" describe --tags --abbrev=7 --always
   2>/dev/null || echo dev)"`, print `[INFO] Image version: $VERSION` (keeps
   the existing deploy-log traceability), and add
   `--build-arg VERSION="$VERSION"` to the `build_image` call.
6. **`deploy_remote.sh`** — branch case: `git fetch origin
   "${GIT_BRANCH}" --tags` so tagless branch-deployed clones resolve R2
   (the tag case already fetches tags).
7. **`tests/test_bc_version.py`** — cover: env var wins (any value);
   `resolve_version({}, repo=<tmp dir without git>)` → `"dev"`;
   `resolve_version({}, repo=<repo root>)` → matches
   `^(v[\w.-]+(-\d+-g[0-9a-f]+)?|g[0-9a-f]{7,40})$` (the suite always runs
   inside the repo); `version_note` + release-shape check for each of the
   five shapes (incl. a branch-name input → "Not a release build").
8. **`CHANGELOG.md` `[Unreleased] / Added`** — two new bullets:
   - **Manual task mode** (the missing bullet; feature shipped on `main`,
     documented in the README "Manual Tasks" section). Draft:
     > Manual task mode: a task can be set to `manual` mode (task dialog;
     > default `auto`) for portals that cannot be automated (bot challenges,
     > unstable login flows) - instead of executing a recipe, the daemon
     > opens a user-driven browser session (plain browser, no Playwright, no
     > CDP) on the task's display stack, driven live through the noVNC view
     > of the session page. The session's start page resolves in order: the
     > task's vault item URI -> the optional Start URL -> a blank tab. Two
     > assists: the vault clipboard assist (Copy username / Copy password /
     > Copy TOTP buttons write the task's vault values to the browser's own
     > X11 clipboard for Ctrl+V in the noVNC view - TOTP fetched fresh on
     > every click, wiped at session end), and optional capture: **Start
     > capture** attaches to the already-running browser over the
     > loopback-only debug port and records the rest of the session (element
     > metadata only, never field values), training a deterministic recipe
     > proposal (a `goto` start, a single `wait_user` covering everything
     > before capture, the captured locator steps, the download click wrapped
     > in `expect_download`); if the capture started before the login, the
     > protected-login panel on the proposal page upgrades it to the phased
     > `login` block. The proposal is never auto-applied (review via the
     > recipe editor). The session shares the task's persistent profile with
     > auto runs and ends with Finish / Cancel / browser close or the
     > `manual_session_deadline_seconds` setting; the run result follows the
     > collection outcome.
   - **Version chip** (this feature). Draft:
     > The UI header's version chip reflects the build's git state instead of
     > a hardcoded constant: the image build computes `git describe` of the
     > deployed commit and bakes it into the image, so a release build shows
     > the exact tag (`v0.7`), a build between releases shows
     > `v0.7-13-g<hash>` rendered in amber to make the deviation from the
     > exact tag visible, and builds without a reachable tag or git info show
     > the bare commit hash or `dev` - each with an explanatory tooltip. A
     > plain development run resolves the same string from the working tree
     > at startup. The GHCR publish workflow's existing `VERSION` build arg
     > now feeds the chip as well (published release images show the tag).
9. **README** — "Docker Layer Cache Reuse" section: adjust the sentence
   "the build is deliberately given no build arg whose value changes on every
   deploy" — now `install_docker-image.sh` also passes a per-commit
   `VERSION`, but it is declared after the final `COPY`, so it invalidates
   only the trailing metadata layer (same pattern as the existing LABEL
   exception the section already documents).

## Validation

- `ruff check` (root `ruff.toml`) clean.
- Targeted: `apps/.venv/bin/python -m pytest tests/test_bc_version.py`.
- Full suite: `apps/.venv/bin/python -m pytest` (the repo's validation gate).
- Local docker smoke: `SKIP_MOUNT_SETUP=1 bash install_docker-image.sh` →
  build log prints the expected `[INFO] Image version: v0.6-N-g…`; confirm
  `docker inspect --format '{{index .Config.Env "BILLCOLLECTOR_VERSION"}}'
  billcollector:latest` matches; optional manual check of the chip in the UI.
- Commit via the dev-commits cycle (suggest: one feature commit for
  tasks 1–7, one doc commit for 8–9, or per the user's staging preference).

## Position in the v0.7 cycle (reference, not re-specified)

1. **Gate:** production-run verification of buhl (C7 phased login) and
   kabeldeutschland on the NAS (next scheduled run, or "Run now" from the
   dashboard).
   - **Cleared 2026-12-04 (user check):** buhl and kabeldeutschland both
     work fine on the NAS. Note: kabeldeutschland first needed the stale
     host-side overlay recipe on the NAS
     (`apps/recipes/recipe-pw__kabeldeutschland.yaml`, kept as
     `.bak-stale-20261204`) moved aside — it shadowed the dev-state
     built-in and hid the protected-login block.
2. This plan (on `dev`, validated).
3. CHANGELOG finalization: move `[Unreleased]` → `## [v0.7] - <date>`
   (carrying both new bullets); doc-only dev commit.
4. Deploy-skill stages: promote `dev` → Gitea `main` (ff-only), tag `v0.7`,
   `sync_github.sh v0.7`, optional release notes (user opt-in + review gate).
5. Optional NAS redeploy: rebuilds the image with the new build arg → the
   first UI showing a clean slate `v0.7` chip.

## Out of scope

- No version printed in per-run logs or ntfy messages (not requested).
- No automatic version bumping or semver enforcement on tags.
- No changes to the GHCR publish workflow (it already passes `VERSION`).
- Legacy batch mode (`BillCollector.sh`) is unaffected (it has no UI chip).
- The freenet Turnstile plan (Phase 2.1 nodriver probe) is untouched.

## Risks / notes

- BuildKit cache: the trailing-ARG placement is the whole safety case; if a
  build shows unexpected layer invalidation, re-check that `ARG VERSION`
  sits after the final `COPY`/`RUN` and is referenced only in the trailing
  `ENV`/`LABEL`.
- The `resolve_version` git subprocess runs once at import in bare-dev mode;
  a 2 s timeout bounds the worst case (slow disk, large repo).
- A `workflow_dispatch` build from a branch shows the branch name in amber
  ("Not a release build") — intended, per R2/R7.
