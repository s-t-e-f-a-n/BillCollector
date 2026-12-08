# Plan: PR #68 review — UTF-8 BOM in ZIP PDF members (flowcool)

> Status: DELIVERED (2026-12-08) — integrated on Gitea `dev`/`main`
> (`e0f5512`), mirrored to GitHub (`75747bc`), PR #68 + issue #69 closed
> (closed without merge, 2026-12-07T23:43:59Z).

## PR metadata

- PR: [#68 "Preserve UTF-8 BOM in ZIP PDF members"](https://github.com/s-t-e-f-a-n/BillCollector/pull/68)
- Author: flowcool (CONTRIBUTOR)
- Head: `7b0d712ece2282782b09f1ab6c2737170b7a6d2d` (branch
  `contrib/mint-zip-pdf-bom`, 2 commits; fetched as `refs/pr/68`; checked
  2026-12-07)
- Base (configured): `s-t-e-f-a-n:main`; real branch point (merge-base with
  `github/main`): `905f43f2dec948a40168cc22c407596150ae5f38` (pre-strip mirror
  state that still carried the maintainer-private paths). The PR branch is
  built on `8cacc591596ef213bd5d99a58394bb7fb96cd794` — a maintainer-authored
  strip commit (deletes the 121 private files) that is in neither the Gitea
  `dev` nor the current public `main` lineage: a rebase onto the maintainer
  Gitea dev snapshot of 2026-11-21, not public main (the PR body's "public
  `8cacc59`" is a misnomer — see finding F1).
- Issue refs: #69 (bug report: `unpack: pdf` rejects a ZIP member with a UTF-8
  BOM before `%PDF-`; states the exact contract); #50 (the original ZIP
  `unpack: pdf` feature) and #58 (the shipped ZIP support) as the follow-up
  context. PR body: "Fixes #69"; the commit message additionally references an
  opaque `infra-zlth.89` (nit, F2).
- Local state at review (2026-12-07): `dev` = `origin/dev` = `8fce413` (clean
  tree); `main` = `origin/main` = `95c4d57`; `github/main` = `0a94544`
- Queue position: item 6 of the post-v0.7 GitHub queue (triage plan
  `1796565013382-post-v07-community-triage.md`, Task 3); value: Reliability;
  smallest queue item (bug fix, 3 files, +12/−3).

## Verdict

**Approve** — a focused compatibility fix to the opt-in `unpack: pdf` ZIP
transport: accept a UTF-8 BOM immediately before the `%PDF-` signature in the
single member and preserve the original member bytes, including the marker.
The change matches the #69 contract point-for-point, ships a regression test
plus a rejection-table entry, keeps every existing guard intact, and needs no
manual adaptation: all three hunks apply cleanly to the current `dev` tree.
No merge of the PR head — the Gitea lineage is untouched by the PR ref;
integration is file-level application of the one real commit (`7b0d712`).

## Verified facts

- The fix (`apps/billcollector/archives.py` `pdf_download`, L93–94 on `dev`):
  `header = stream.read(5)` + `if header != b"%PDF-":` becomes
  `header = stream.read(min(8, MAX_PDF_BYTES))` +
  `if not header.startswith((b"%PDF-", b"\xef\xbb\xbf%PDF-")):`.
  `MAX_PDF_BYTES` is `64 * 1024 * 1024` (L13), so `min(8, MAX_PDF_BYTES)` is
  8; the `min()` is a defensive guard on the bound constant (F3).
- Behavior matrix (verified against the dev code, L92–104):
  - plain `%PDF-` member: 8 bytes read and written as the header instead of 5;
    the chunk loop (L98–102, `_CHUNK_BYTES` = 64 KiB) continues unchanged —
    saved bytes are identical to before (same original bytes, different
    header/chunk split, F4).
  - BOM + `%PDF-`: accepted; the BOM is written to the output, so the saved
    file preserves the exact member bytes (the bug fix).
  - BOM without the signature: rejected (tested).
  - short/truncated members (4-byte `%PDF`, 3-byte BOM-only, empty): rejected
    as before (`startswith` on a short prefix fails).
- All other guards unchanged and still in place on the head: exactly-one
  member (L79–80), safe member path via `_member_name` (L42–57), encrypted
  member refusal (L83–84), stored/deflated-only (L85–86), archive 32 MiB /
  member 64 MiB size bounds (L87–89), CRC + size check via read-to-EOF
  (L103–104), bounded ZIP metadata reads (`_BoundedZipReader`, L20–27). No new
  network exposure — purely local byte handling of an already-downloaded file.
- `doc/RECIPE_AUTHORING.md`: the ZIP contract line changes from "The member
  must be a regular file with a `.pdf` extension and a `%PDF-` signature" to
  "…with a `.pdf` extension. Its content must start with `%PDF-`, optionally
  preceded by a UTF-8 byte order mark" — accurate against the code.
- `tests/test_bc_archives.py`: new
  `test_utf8_bom_before_pdf_signature_is_preserved` (BOM + the real pypdf
  `PDF` fixture zipped, `save_as`, asserts the saved bytes equal the original
  including the marker) and one rejection-table entry
  `[("a.pdf", b"\xef\xbb\xbf<html>error</html>")]`. Existing coverage
  (plain-PDF pass, large-member chunked streaming in both compression modes,
  all archive guards, the two schema tests) is untouched.
- Pre-image checks against Gitea `dev` (`8fce413`) vs the PR base
  (`8cacc59`): `apps/billcollector/archives.py` byte-identical;
  `doc/RECIPE_AUTHORING.md` diverged +56 lines (the new "Training a
  protected-login recipe" section, an unrelated region); `tests/test_bc_archives.py`
  diverged +18/−6 (a `goto` step added inside `test_schema_accepts_only_explicit_pdf_option`
  and `test_replacement_calendar_schema`, unrelated regions). All three hunks
  applied cleanly with `git apply --check --3way` — zero conflicts.
- Lineage/privacy: the head root tree carries no `.kilo`, `.private`,
  `.vscode`, `openwiki`, `AGENTS.md`, or `.openwikiignore`; `.github` holds
  only `ISSUE_TEMPLATE` and `workflows/publish.yml` (public). The 121 deleted
  files are absent from the `github/main` tip → comparison artifacts from the
  pre-strip base, skipped; they exist on Gitea `dev` and are never deleted
  from it. No new private content enters the PR or the Gitea lineage.
- Process (CONTRIBUTING.md): issue #69 referenced ("Fixes #69") and states the
  contract before code (accept the BOM only when it immediately precedes
  `%PDF-`; save the exact member bytes including the BOM; continue to accept
  plain `%PDF-`; reject a BOM without the signature; keep the existing archive
  limits and validation) — the recipe-contract surface change is agreed in the
  issue. Intended behavior + verification stated; proof shipped (repro
  command `apps/.venv/bin/python -m pytest -q tests/test_bc_archives.py`,
  full isolated engine suite 890 passed / 6 skipped / 143 subtests passed,
  ruff + high-severity bandit clean, synthetic Mint replay: two originals on
  the first pass, zero on the repeat). AI assistance disclosed. No secrets in
  the diff. No new network exposure.
- Cross-PR: open PRs #71 (ntfy token → #70), #62 (build security packages →
  #61), #64 (noVNC slimming → #63) — none touches `archives.py`,
  `doc/RECIPE_AUTHORING.md`, or `tests/test_bc_archives.py`. Delivered #60
  also does not overlap (it touched `collection.py`, `runner.py`, etc. — the
  triage plan's note that "#68 touches `collection.py`" is incorrect; the
  actual file is `archives.py`). Merge-order independent.

## Code review findings

- F1 (process, no impact): the PR branch is built on the maintainer's Gitea
  dev snapshot (`8cacc59`, the private-file strip commit) rather than public
  main; the PR body calls that base "public". No privacy impact (head tree
  clean; merge-base content already public), and file-level integration keeps
  the lineage out of Gitea. Recorded so S4 skips the 121 deletions
  deliberately.
- F2 (nit): the commit message references an opaque, private-looking
  `infra-zlth.89`. It does not propagate — S4 applies file content only and
  the integration commits are authored by the maintainer.
- F3 (info): `min(8, MAX_PDF_BYTES)` — with the current 64 MiB constant the
  read is always 8 bytes; if the bound constant ever dropped below 8, BOM
  members would be rejected while plain PDFs stay unaffected (graceful).
- F4 (info): the 8-byte header read (vs 5) changes only the header/chunk
  split of the output stream; the saved bytes are unchanged for non-BOM
  inputs.

## Risks

- Head drift: S4 preflight re-checks `git ls-remote github
  refs/pull/68/head` against `7b0d712…`; a moved head re-runs S1.
- `dev` drift: the three pre-images were verified at S1; S4 re-runs
  `git apply --check --3way` — a dev-side change landing in the two diverged
  files' touched regions re-triggers manual adaptation.
- Queue ordering: no file overlap with #71/#62/#64 or the delivered #60; no
  rebase or re-check dependency in either merge order.
- BOM semantics: the check is a prefix test at offset 0 (BOM immediately
  before `%PDF-`), exactly the #69 contract; a BOM anywhere else in the member
  is irrelevant to the check and passes through unchanged.

## Integration plan (per file)

| File | Action | Notes |
|---|---|---|
| `apps/billcollector/archives.py` | apply hunk from `refs/pr/68` | dev == PR base (byte-identical); BOM acceptance in the signature check (L93–94) |
| `doc/RECIPE_AUTHORING.md` | apply hunk from `refs/pr/68` | no-overlap with the dev drift; the ZIP `unpack: pdf` contract line |
| `tests/test_bc_archives.py` | apply hunk from `refs/pr/68` | no-overlap with the dev drift; new BOM preservation test + one rejection-table entry |
| `CHANGELOG.md` | manual (maintainer-side) | add one bullet to the existing `## [Unreleased]` → `### Fixed`: "The opt-in `unpack: pdf` ZIP transport accepts a UTF-8 byte order mark immediately before the `%PDF-` signature in the single member and preserves the original member bytes, including the marker. (issue #69)" |
| 121 private-path deletions (the `8cacc59` strip commit) | skip | comparison artifacts from the pre-strip base; absent from the mirror tip, present on Gitea `dev`; never applied |

Expected conflicts: none (all three hunks applied cleanly at S1; the only
manual work is the maintainer-side CHANGELOG bullet).

## Validation plan (S5, on the exact dev tree)

- PR unit tests: `apps/.venv/bin/python -m unittest tests.test_bc_archives -v`
  → full archive suite OK, including the new
  `test_utf8_bom_before_pdf_signature_is_preserved`.
- PR's own command (equivalent): `apps/.venv/bin/python -m pytest -q
  tests/test_bc_archives.py` → pass.
- Full regression: `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → VERDICT: PASS (7 scenarios / 8 PDFs, exit 0).
- ruff (F821, E4/E7/E9) + bandit on `apps/billcollector/archives.py` →
  nothing new beyond the known baseline.
- Scope: opt-in transport change touching the recipe-contract surface (the
  `unpack: pdf` documented behavior) → the PR suite + full regression.

## Validation results (S5, 2026-12-08, dev `35a6570` + the 4 dirty files)

- `apps/.venv/bin/python -m unittest tests.test_bc_archives -v` → Ran 17
  tests, OK (skipped=1: browser loopback test), including the new
  `test_utf8_bom_before_pdf_signature_is_preserved`.
- `apps/.venv/bin/python -m pytest -q tests/test_bc_archives.py` (the PR's
  own command) → 16 passed, 1 skipped, 34 subtests passed.
- `apps/.venv/bin/python tests/run_regression.py --ini
  tests/bc_regression.ini` → VERDICT: PASS, 7/7 scenarios matched, exactly
  the 8 expected PDFs, exit 0.
- `apps/.venv/bin/ruff check --select F821,E4,E7,E9
  apps/billcollector/archives.py` → all checks passed;
  `apps/.venv/bin/bandit -q apps/billcollector/archives.py` → no findings.

## Deployment validation

**Not triggered** — the PR touches none of `Dockerfile`, `.dockerignore`,
`BillCollector.sh`, `install_docker-image.sh`, `deploy_remote.sh` or app
runtime configuration (INI keys, `.env` handling). Recorded as
"not deployment-relevant". User-confirmed at the S5 gate (2026-12-08): the
skip is accepted; no image build / canary check / smoke run required.

## Out of scope

- The Mint provider recipe and live Mint portal collection (the author's
  Mint replay is their evidence; live provider runs are not part of this PR).
- Any change beyond BOM acceptance in the PDF signature check.
- The remaining queue items (#71, #62, #64 per the triage plan Task 3).

## Open questions

- None at S2.

## Stage log

- S1 (2026-12-07): review complete; findings F1–F4; head `7b0d712…`; 3-file
  classification (1 clean, 2 no-overlap); code review + process + cross-PR
  green; pre-image checks green (`archives.py` byte-identical, two no-overlap
  files, all hunks apply cleanly via `git apply --check --3way`).
- S2 (2026-12-07): plan doc committed to `origin/dev`; verdict approve;
  status AWAITING-DECISION.
- S3 (2026-12-07): proposal presented (3 hunks applied from `refs/pr/68`;
  the 121 private-path deletions skipped as comparison artifacts;
  maintainer-side `CHANGELOG.md` `### Fixed` subsection + one bullet; single
  commit `fix: archives — accept UTF-8 BOM before %PDF- in ZIP PDF members
  (PR #68, flowcool)`). User confirmed as-is.
- S4 (2026-12-07): preflight green (clean tree; `git ls-remote github
  refs/pull/68/head` = `7b0d712…` unchanged since S1; all 3 hunks re-verified
  via `git apply --check --3way` against `dev`). Applied the single real
  commit `7b0d712`'s hunks to `dev`: `apps/billcollector/archives.py`,
  `doc/RECIPE_AUTHORING.md` (ZIP contract line, landed at L184 after dev's
  added protected-login section), `tests/test_bc_archives.py` (new BOM
  preservation test + one rejection-table entry). Added the maintainer-side
  `CHANGELOG.md` `### Fixed` bullet (issue #69). Tree left dirty (uncommitted)
  for S5 validation.
- S5 (2026-12-08): validation all green on the exact dev tree (`35a6570` +
  the 4 dirty integrated files): archive suite 17 OK (1 browser skip) incl.
  the new BOM test; PR command 16 passed + 34 subtests; full regression
  VERDICT: PASS (7/7 scenarios, 8 PDFs, exit 0); ruff (F821, E4/E7/E9) +
  bandit clean on `archives.py`. Deployment-process validation skip
  user-confirmed (gate, 2026-12-08). Status VALIDATED.
- S6 (2026-12-08): docs — the CHANGELOG `## [Unreleased]` → `### Fixed`
  bullet (issue #69) was applied at S4 with the S3-confirmed wording;
  `README.md` L451 stays generic ("save one bounded regular PDF from a ZIP
  transport") and links to the ZIP transport contract in
  `doc/RECIPE_AUTHORING.md` (updated by the PR) → no README/CONTRIBUTING
  change needed. Validation results + integration details recorded above.
- S7 (2026-12-08): dev-commits single commit `e0f5512` (4 files, the
  S3-confirmed message) pushed to `origin/dev`; promoted to Gitea `main`
  ff-only (`95c4d57` → `e0f5512`, no tag — not a release, CHANGELOG stays
  under `[Unreleased]`); mirror published (`sync_github.sh`, no tag): GitHub
  `main` = `75747bc` (sanitized-by-amend), public gate green (tip tree
  stripped, `.github` public-only, integrated content present). PR #68 close
  comment posted (pull/68#issuecomment-7499741996) + closed without merge;
  issue #69 close comment posted
  (issues/69#issuecomment-7499742791) + closed (reason: completed).
  Plan archived to `completed/`; plans README + triage queue updated.
  Status DELIVERED.
