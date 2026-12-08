# PR #73 Review — accept optional transitions in protected login

> Status: AWAITING-DECISION (2026-12-08) — S1 review + S2 plan complete:
> verdict **approve**; real contribution is one commit (`c3d6259`,
> `runner.py` +44/−14, `tests/test_bc_login.py` +51); awaiting user decision
> for S3.

Repo `s-t-e-f-a-n/BillCollector`, PR by **flowcool**, head `c3d6259c`
(branch `fix/upstream-optional-login-20261208`, `flowcool/BillCollector`),
base `main`, opened 2026-12-08T08:07:06Z. Review date 2026-12-08, against
local state Gitea `dev` = `74958a5` / `main` = `add3153`, public mirror
`github/main` = `3a2094b`. Context: post-queue queue item #1 before #51 per
`1796762729273-onboarding-coverage-ux-payers.md` (triage 2026-12-08,
dev `5442482`).

## Verdict

**Approve.** The fix is correct, minimal, and well tested: after a phase
submission the runner now accepts the portal's *actual* next state (any later
phase or the final session, final proof checked first) instead of strictly
waiting for the just-submitted phase's marker. The durable reservation
contract, resume semantics, and failure path are unchanged. The only
blockers are mechanical: an orphaned public-history parent commit (fork
based on the pre-#64 mirror tip) and a CHANGELOG entry the PR does not ship
(maintainer-authored in S6).

## Verified facts

- The PR's head `c3d6259c` adds **one** commit on parent `1d42900` —
  `1d42900` is the **orphaned public-history commit**: the PR #71 delivery's
  mirror commit (README archive: "Gitea `143fee4`, mirror `1d42900`"),
  replaced when the PR #64 mirror sync force-pushed the current chain
  (tip `3a2094b`, which does not contain `1d42900`). It is the public main
  tip at the moment the fork branched — **not PR content**.
- Merge base with `github/main`: `996e0a2` (the PR #71 test commit, present
  in both the Gitea and the mirror lineage). The API's "2 commits, 148 files,
  37 827 deletions" is the `996e0a2`→head diff and includes `1d42900`'s
  sanitized-tree diff. **Real contribution = `c3d6259` only:**
  `apps/billcollector/runner.py` (+44/−14) and `tests/test_bc_login.py` (+51).
- The 144 "deleted" files are all maintainer-private paths (`.kilo/*`,
  `.private/*`, `.vscode/*`, `openwiki/*`, `AGENTS.md`, `.openwikiignore`,
  `.github/workflows/openwiki-update.yml`): present at merge base
  `996e0a2` (pre-boundary public history), absent from current `github/main`
  and from the PR head → **comparison artifact** (same pattern as PR #11 and
  PR #64's 109 sanitized files). The PR head tree carries no private paths
  (only the public `.github/workflows/publish.yml`, same as the mirror tip).
  Not PR intent; skip all.
- `README.md` / `CHANGELOG.md` at the PR head are **strict subsets of dev**:
  the head→dev diff is exactly the PR #64 noVNC lines (README +2, CHANGELOG
  +12). The NTFY_TOKEN docs (PR #71, `143fee4`) are already in dev. Skip both;
  dev's noVNC entries must be preserved.
- Pre-image check vs Gitea `dev`: `runner.py` and `tests/test_bc_login.py`
  are **byte-identical** between the PR merge base `996e0a2` and dev → the
  hunks apply cleanly, no conflicts.
- Test count matches the PR's claim: dev collects **68** tests in
  `tests/test_bc_login.py`; the PR adds **8** (4 paths × 2 delays) = **76**,
  exactly the PR-stated expectation.
- Cross-PR: #73 is the **only open PR**. Open issues: #51 (Bourse Direct —
  the PR's cited reproducer; stays open, its recipe re-qualifies after #73)
  and #52. No cross-PR dependencies or ordering constraints.
- Local S5 tooling present: `apps/.venv` has pytest 9.1.1 + Playwright with
  `chromium-1243` cached → the PR's test command runs on this host.

## Code review findings

`c3d6259`, `apps/billcollector/runner.py` `_execute_login` (dev
runner.py:2120-2190):

1. **`record_proof()` extracted** (new, runner.py:2125-2129) — the
   `login_succeeded` DB gate + `native_login_proven` flag, unchanged
   semantics, now shared by `proven()` and `next_phase()`.
2. **`proven(timeout)` unchanged** in behavior: `wait_for` visible →
   `record_proof()`.
3. **Phase-discovery loop unchanged** in behavior (latest completed phase
   before dispatch): reuses the precomputed `markers` (success locators of
   `phases[:-1]`) instead of building a locator per iteration.
4. **New `next_phase(current)`** (runner.py:2149-2162) — one deadline
   (`timeout_ms`) per transition; each poll (≤ 50 ms) checks, in order:
   the final session proof (`locator.is_visible()` → `record_proof()` →
   terminal), then later phase markers latest-first
   (`markers[len-1 … current]`), then sleeps. Deadline expiry raises
   `PlaywrightTimeoutError("Login has no next-state proof")` — caught by the
   existing `except Exception` → settle → `login_failed` pause path, exactly
   as the old marker-wait timeout was.
5. **Main loop** (runner.py:2164-2179) — `while index < len(phases)`:
   preparation → first-time reserve → submit → `index = next_phase(index)`;
   loop exit means the final proof was recorded. The reserve block,
   `RunInterrupted` re-raise, settle, and pause/resume verification loop are
   byte-identical to before.
6. **Behavior change (the fix)**:
   - An optional intermediate phase may be **skipped**: after submitting
     phase *i*, the old code waited `timeout_ms` for phase *i*'s own marker
     and failed on any skip; the new code advances to any visible later
     state (password → TOTP or password → final session both accepted).
   - The **final session proof is checked after every submission**, not only
     the last ("final authentication first").
   - Timeout budget per transition is unchanged (fresh `timeout_ms` per
     `next_phase` call; discovery/session checks keep `session_timeout_ms`).
   - **Durable reservation contract untouched**: `reserve_login_attempt`
     still before the first submission; `login_succeeded` still the only
     proof gate (pending run of another run → `StepAbortError`, same
     handling); settle-at-most-once and the "resume only verifies" loop
     unchanged. Single-phase logins (no markers) degrade to "submit, then
     poll the final proof" — equivalent to the old `proven()`.
7. **Test review** — `test_optional_login_phases_follow_actual_session`
   (tests/test_bc_login.py, 8 cases: `path ∈ {final, otp, chooser, existing}`
   × `delay_ms ∈ {0, 150}`):
   - Builds a 3-phase step (password → optional chooser → TOTP) on the
     input-triggered fixture; the page simulation transitions to the final /
     TOTP / chooser state 0 or 150 ms after the password fill; `existing`
     exposes the final proof from the start.
   - Asserts: `pause_loop` never called (mocked), exact input counts
     (no replay of any phase), exact chooser-click count, exact `get_totp`
     call count, the exact durable-reservation sequence
     `[(phase, 1, run_id), …]` read over a **second DB connection**
     (established fixture pattern proving the reservation committed before
     the portal observed the submission), `native_login_proven`, final
     proof visible, `login_failures == 0`, `login_pending_run_id is None`.
   - The `final`/`otp` cases **fail on the old code** (strict wait for the
     skipped `#choose` marker → 10 s timeout → pause path) → the tests prove
     the fix; the `chooser`/`existing` cases pass on both → regression
     guard. Synthetic data only; no secrets.

### Minor findings (non-blocking)

- **F1 (polling granularity)**: `is_visible()` snapshots at ≤ 50 ms could
  miss a state that appears and disappears inside one poll interval (the old
  `wait_for` was CDP-continuous). Phase states are persistent on real portals
  and on the synthetic pages; negligible.
- **F2 (final-proof precedence)**: the final success locator is now checked
  after *every* submission — a recipe whose final success locator is also
  visible during an intermediate phase would prove early. This is the
  intended precedence, and the reservation DB gate still applies; recipe
  authors must keep the final success locator specific to the authenticated
  session.
- **F3 (stale base)**: the fork branched from the orphaned mirror tip
  `1d42900` (one delivery behind current `3a2094b`, i.e. pre-#64). No
  content impact (verified above); noted for the close comment.
- **F4 (test runtime)**: the 8 cases add ≈ 22 s (1 s session timeout + 2 ×
  1 s discovery per non-existing case) — the established pattern in this
  file.

## Risks

- F1/F2 above — both bounded by persistent phase states and the durable
  reservation gate.
- No shared-interface change: recipe schema, DB schema, control protocol,
  and exit codes are untouched; the existing login contract (phases,
  reservation, verification-only resume) is used as-is.
- Not deployment-relevant: no `Dockerfile`, `.dockerignore`,
  `BillCollector.sh`, `install_docker-image.sh`, `deploy_remote.sh`, INI key,
  or `.env` handling touched → deployment-process validation recorded as a
  skip (S5).
- The PR ships **no CHANGELOG entry** for its own change → maintainer-authored
  `### Fixed` bullet in S6.

## Integration plan (Gitea `dev`, file-level, per pr-review skill S4)

| File | Action | Note |
|---|---|---|
| `apps/billcollector/runner.py` | **apply** from `refs/pr/73` | pre-image byte-identical to dev |
| `tests/test_bc_login.py` | **apply** from `refs/pr/73` | pre-image byte-identical to dev |
| `README.md` | **skip** | dev is a strict superset (NTFY_TOKEN + noVNC) |
| `CHANGELOG.md` | **skip** PR version; **manual** S6 bullet | PR ships no entry for its own change |
| 144 deleted private-path files | **skip** | comparison artifact (pre-boundary history) |

Commits (S7, one concern each, dev-commits): `fix: runner — accept optional
protected-login phase transitions (PR #73, flowcool)`,
`test: login — optional phase transitions with immediate/delayed page state
(PR #73, flowcool)`, `doc: changelog — optional protected-login phase
transitions (PR #73)` (S6 bullet).

## Validation plan (S5, exact dev tree, repo root)

1. `apps/.venv/bin/python -m pytest -q tests/test_bc_login.py` →
   **76 passed** (68 existing + 8 new).
2. `apps/.venv/bin/python tests/run_regression.py --ini
   tests/bc_regression.ini` → exit 0 (7 scenarios / 8 PDFs, VERDICT: PASS).
3. ruff (F821, E4/E7/E9) + bandit (high severity) on the changed files →
   nothing new beyond the known baseline (B608 dynamic SQL table names,
   B104 UI bind).
4. Deployment validation: **not deployment-relevant** → recorded skip.

Gate: S5 results (and the recorded deployment skip) user-confirmed before S7
may commit or push to `main`.

## Deployment validation

Not deployment-relevant (see Risks). No Docker-capable host run required;
recorded here with the user confirmation to be taken in S5.

## Out of scope

- Issue #51 (Bourse Direct recipe) — the PR's cited reproducer; next queue
  item after #73, re-qualified against the post-#73 engine.
- The orphaned public-history commit `1d42900` — not PR intent, no action.
- A dedicated issue for the transition bug — the PR references #51 as the
  reproducer and claims no issue closure.

## Open questions

None blocking. Gate: user reviews verdict + plan (S2), then S3 presents the
exact proposal.
