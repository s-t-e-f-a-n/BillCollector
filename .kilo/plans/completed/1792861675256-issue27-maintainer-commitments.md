# Issue #27 maintainer commitments (product audit triage)

Goal: track the maintainer-side work committed in the triage reply to GitHub
issue #27 ("Product audit", closed 2026-10-24, triage decision in comment
6387035799). The audit issue is closed as a triage issue; each accepted item
tracks here (or in its existing lane) until delivered. flowcool's handed-over
items (F07, D08, fixtures, docs, F01, F08-after-contract) are tracked in
their own PRs, not here.

## Verified context (dev, 2026-10-24)

All P1 findings re-verified against dev. The audit baseline is public main
`42d43378`; dev has since moved (daemon UI, bounded collection PR #19,
phased login PR #22), but every finding below still reproduces or still holds
on dev.

- F02: `docker-compose.yml:64-73` mounts Downloads/db/data/profiles but not
  recipes; the UI editor saves under `/apps/recipes_playwright` (container
  writable layer). Git auto-commit assumes a checkout; the image copies
  `apps/` without `.git`.
- F03: `docker-compose.yml:63` publishes `6080-6095` without a loopback host
  binding; `config.py:56` `vnc_password` defaults to `""`; `display.py`
  runs `x11vnc -localhost -nopw` behind websockify.
- F04: `config.py:54` `ntfy_topic` defaults to `"billcollector"`;
  `notify.py:21` `NTFY_HOST` defaults to `https://ntfy.sh`; `notify.py:54-56`
  already skips the pause push when the topic is empty (the gap is the
  pre-filled default, not the send path). `config.py:53` `ui_base_url`
  defaults to loopback `http://127.0.0.1:8000`. The self-hosted ntfy compose
  profile (`docker-compose.yml:84-99`) already exists.
- F05: phased-login contract delivered on dev (`doc/SAFE_LOGIN.md`, commit
  `9d8ebcf`); none of the 7 provider recipes in `apps/recipes_playwright/`
  uses the `login` method; dashboard "available" label does not distinguish
  protected vs. legacy login.
- F06: `runner.py:133-148` `run_result` — aborted -> `failure`; completed
  with no downloads -> `failure` (explicit legacy contract).
- F08: `recipes.py:28` `validate_recipe` — schema allows any method string;
  login-specific validation only.
- F09: `apps/bc_default.ini` ships 7 providers / 11 tasks (winsim x5 users +
  kabeldeutschland, datev, buhl, nuernberger, 1und1, freenet_mobilfunk).
- F10: consumer extension slot empty; `track_download` calls consumers
  before the Download row insert, catches failures, continues.
- F01: `downloads.py` unchanged since the audit baseline; `track_download`
  saves `suggested_filename` before the hash check.

## Commitments (what I keep)

### C1 — F04: notification opt-in default (P1, small)

- Change the `ntfy_topic` default from `"billcollector"` to empty: a fresh
  installation sends nothing until the operator sets a topic in Settings.
  The send path already no-ops on empty topic (`notify.py:54-56`), so this is
  a default + docs change, not a new code path.
- Document public ntfy.sh vs. the bundled self-hosted profile (the compose
  header already covers the two-line switch).
- Deep-link base URL: `ui_base_url` must be settable to a reachable
  LAN-absolute address for real deployments; keep loopback as the safe
  default and surface it in Settings with an explanation.
- Acceptance (from the issue): no notification leaves a fresh installation
  before an explicit choice; installation-specific destination; minimal
  payload; a user-triggered test notification is a follow-up item (Settings
  "Send test push").
- Status: done 2026-10-24 — `ntfy_topic` now defaults to empty (a fresh
  installation sends nothing until the operator sets a topic in Settings;
  both push paths no-op on an empty topic, `notify.py:26-28` and
  `notify.py:54-57`); Settings surfaces the topic as opt-in with a public
  ntfy.sh vs. bundled self-hosted hint, and `ui_base_url` with the
  LAN-reachability explanation; the README documents the opt-in flow in the
  "Pause notifications (ntfy)" section. The "Send test push" follow-up stays
  open.

### C2 — F09: shipped default INI (P1, small)

- Remove the personal example accounts from `apps/bc_default.ini` (and
  `bc_test.ini` if it ships examples). Fresh import creates no personal
  tasks; keep the INI import/migration path working for existing users.
- Acceptance (from the issue): fresh installation starts with no personal
  example tasks; demos explicit and synthetic; deliberate INI migration for
  existing users preserved; clear first-account action and missing-
  configuration visibility before offering scheduled execution (the
  first-account wizard itself is U01, stage 2).
- Status: done 2026-10-24 — the shipped `bc_default.ini`/`bc_test.ini` carry
  no personal accounts (a fresh import now creates 0 tasks, verified); the
  `import_ini` migration path is unchanged and existing users' tasks are
  untouched; the README INI example uses synthetic names. First-account
  wizard / missing-configuration visibility remains U01 (stage 2).

### C3 — F08: method contract (P1, unblocks flowcool)

- Publish the supported method surface: method names, argument names/types,
  and the supported variables, as part of the recipe-repair work (see
  `.kilo/plans/completed/1792819039884-recipe-doctor-implementation.md` for the
  surrounding repair/doctor context).
- The contract must cover the valid legacy collection recipes, the login
  recipes (`doc/SAFE_LOGIN.md`), and the bounded collection actions (PR #19)
  without rejecting intentionally supported Playwright calls.
- flowcool implements the `validate_recipe` hardening + tests (F08) against
  the published contract.
- Acceptance (from the issue): reject unknown methods, invalid argument
  names/types and unsupported variables before vault/browser access; report
  the service and step; compatibility checks include valid legacy and new
  collection/login recipes.
- Status: done 2026-10-24 - the method contract is published in
  `doc/RECIPE_METHODS.md` (commit `5745e59`, gate green: ruff + pytest
  451 passed) and posted to issue #27 (comment 6388757576) so flowcool
  can start the F08 lane. It covers the legacy collection recipes, the
  doc/SAFE_LOGIN.md login recipes and the PR #19 bounded collection
  actions; the Playwright surface is defined as the introspectable
  public API of the pinned `playwright==1.63.0` sync API (Page,
  Locator, Frame, FrameLocator, ElementHandle), and section 5 splits
  what the existing gates already enforce from what F08 must add.

### C4 — F06: result semantics contract (P1, contract-first)

- Draft the result contract: distinguish proved empty / duplicates-only /
  new documents / partial collection / failed collection, so a healthy empty
  collection is not a `failure` and an arbitrary no-download run is not
  automatically healthy.
- Coordinate with #24 (crash recovery / publication) and #26 (date variables
  / collection window) so one coherent semantics covers the collection
  window and the publication semantics; no implementation before the
  contract is agreed on the issue.
- Then implement: UI, notifications and CLI/exit semantics updated
  consistently, with compatibility tests.
- Status: done 2026-11-02 (Delivery A of the C4/C8 plan
  `completed/1793551618380-issue24-c4-c8-result-delivery-contract.md`;
  Gitea `main` `67b5b38` / GitHub `21ef9f3`).

### C5 — F02: recipe storage design (P1, design first)

- Decide: bind-mounted recipes volume (packaged updates vs. local edits),
  export/restore, durable recipe history, and the git auto-commit story
  (hide or explain it when no usable checkout exists — the image has no
  `.git`).
- Acceptance (from the issue): a synthetic UI edit survives container
  recreation with identical content; packaged-update interaction defined;
  export/restore or durable history provided.
- Blocks U09 (guided repair with revert) — the audit explicitly says resolve
  F02 first.
- Status: done 2026-11-09 (W2 of
  `completed/1793836337863-ghcr-release-recipes-plan.md`). The accepted design is an
  optional user recipe overlay: `BC_RECIPE_EXTRA_DIR` (set to `/apps/recipes`
  in the reference Compose deployment, mounted from `./apps/recipes`) holds
  per-service files that shadow built-ins of the same name. The UI recipe
  editor loads the effective recipe and saves into the overlay, so a synthetic
  UI edit survives container recreation with identical content (the mounted
  folder is host-side). Tasks no longer store a `recipe_file` snapshot (new
  rows NULL; startup reconciliation in `cli.serve` resets auto-populated
  built-in rows, an explicit non-default path is preserved), and the runner
  resolves the overlay-aware path at run time, so a shadow added after task
  creation takes effect. Packaged-update interaction documented: built-ins
  update with the image; a shadow persists across upgrades and keeps winning
  until updated or deleted (no auto-merge). Durable history/export documented:
  the mounted folder is the durable store (export = copy the directory); a
  git-checkout mount + the git auto-commit switch gives per-edit history.
  Acceptance met; public docs: `doc/RECIPE_AUTHORING.md` (mounted-directory
  section), `doc/QUICKSTART.md`, README.

### C6 — F03: noVNC access path (P1, design first)

- Specify one supported routing/authentication design: published port
  binding (loopback-only host bind + reverse proxy on the NAS) vs.
  authentication through the UI session; document reverse-proxy/TLS
  requirements.
- Acceptance (from the issue): an unauthenticated client cannot view or
  control a live browser through any published path; authenticated
  intervention remains usable.
- Changes the reference Compose deployment (`docker-compose.yml:63`); needs
  the deployment-process validation (deploy skill) before NAS rollout.
- Status: done 2026-11-11 (`.kilo/plans/completed/1794427909584-c6-novnc-access-path.md`);
  The chosen design is authentication through the UI session: no noVNC ports
  are published. The daemon serves the per-run live view at `/vnc/<port>/` on
  the UI port, gated by the existing UI session (the client files are
  session-gated HTTP routes; the RFB WebSocket is an independently
  session-checked tunnel with a live-Run port allowlist). The per-run
  websockify now binds loopback and `docker-compose.yml` publishes only the UI
  port, so an unauthenticated client cannot view or control a live browser
  through any published path; the session page (the ntfy deep-link target)
  keeps the noVNC tab usable for localhost, LAN and phone operators.
  `vnc_password` is re-scoped as the optional second layer (RFB auth) for
   non-standard published-port deployments. Acceptance met; public docs:
   README, doc/QUICKSTART.md, doc/TROUBLESHOOTING.md, CHANGELOG.
   Deployment-process validation done 2026-11-16 (deploy skill): v0.6
   released (Gitea `main` `bb5a72b` / GitHub `bc85894`, tag on both
   lineages) and deployed to the NAS (container healthy on the v0.6 image).

### C7 — F05: protected-login conversion (P1, slow)

- UI: distinguish protected vs. legacy login recipes on the dashboard (the
  "available" label can be mistaken for a verified login/session state).
- Conversions: convert each of the 7 provider recipes to the phased `login`
  method only with a valid final-session proof and appropriate MFA phases —
  real-provider validation with my accounts (flowcool may prepare structure
  and fixtures, not claim real-provider validation). Preserve existing
  session, optional-TOTP and timeout behavior; synthetic tests for no-
  resubmit and persistent-budget behavior.
- Overlaps the recipe-doctor stage 1b pilot work (same recipes, same portal
  access windows) — schedule the conversions together with the doctor runs
  to reuse the access sessions.
- Status: **done 2026-12-03**. UI part: done 2026-11-29 (drive Phase
  4.0.2 — the Login column reports the effective recipe's login-method kind:
  `protected` when the phased `login` method is used, `legacy` otherwise;
  the `blocked`/`pending` budget states keep their meaning and priority).
  Conversions: **2 of the five in-scope conversions done** —
  **kabeldeutschland 2026-12-03**: re-authored on the moved portal
  (vodafone.de/meinvodafone) via the web-path sparring window (Option D),
  runs 57/58 SUCCESS (PDF in Downloads), phased `login` method, dashboard
  shows `protected`, real-provider final-session proof in the same window;
  commits `2b8975b`..`b030cd8` + recipe fix `6d19475`.
  **buhl 2026-12-03**: legacy baseline run 59 SUCCESS (PDF in Downloads);
  single-phase `login` in the same window (the E-Mail-Adresse/Passwort
  fills as preparations, the Anmelden click as submit, success marker the
  post-login `Abmelden` logout link — live-verified); post-conversion run
  60 SUCCESS (PDF, sha256 identical to the baseline's); synthetic
  no-resubmit + persistent-budget tests (`tests/test_bc_login.py`), doctor
  tests pinned hermetic to the legacy document (`tests/test_bc_doctor.py`);
  commits `27bef04` + `ffefb20`.
  **User decision 2026-12-03: the remaining in-scope services (datev,
  nuernberger, winsim) stay on the legacy login — no protected conversion;
  C7 closes with the two conversions above.** Freenet excluded per the
  2026-11-29 decision (green via the manual pilot, run 157; conversion
  deferred to the Turnstile Phase 2.1 outcome); 1und1 inactive (user
  decision 2026-11-21).

### C8 — F10: archive confirmation (after #24)

- Complete #24 first (crash recovery, publication, consumer delivery —
  flowcool's implementation lane). Then expose downloaded / pending delivery
  / delivered / failed delivery states, using the agreed stable idempotency
  key and safe retries; a plain consume-folder integration states what it can
  prove when no ingestion callback exists. No competing implementation.
- Status: done 2026-11-03 (Delivery B of the C4/C8 plan; Gitea `main`
  `2485719` / GitHub `eb06503`).

## Handed over to flowcool (tracked in their PRs, not here)

- F07 onboarding toggle closure + multi-control acceptance test.
- D08 README cron example fix (`0 6 1 1,15 * *` at `README.md:378`).
- Acceptance fixtures: synthetic multi-account setup, persistence/restart
  checks.
- Docs: D02 tested quick start, D05 troubleshooting, D07 recipe author
  reference.
- F01 collision-safe storage, together with the #24 implementation.
- F08 validation + tests, once C3 publishes the method contract.

## Related lanes

- #24 crash recovery (flowcool implementation PR #33) — **DELIVERED
  2026-10-26** (Gitea `main` `181a9cc` / GitHub `main` `5116627`, PR closed
  without merge, comment 6425517713); **CLOSED completed 2026-11-03**
  (maintainer, comment 6597460209) with both lanes delivered: F01
  (collision-safe storage) via #33, the consumer-delivery half (F10/C8) via
  the C4/C8 plan (Delivery B, 2026-11-03).
- #26 date variables / collection window (flowcool PR #34, last in the
  continuation order) — **closed 2026-10-27** (PR #34 delivered, Gitea
  `main` `53a5dff` / GitHub `main` `6bb3348`); its C4 overlap settled via
  the C4/C8 result contract.
- #28 Chromium sandbox (flowcool, contract accepted 2026-10-24) —
  **DELIVERED 2026-10-26 via PR #32** (Gitea `main` `bde713c` / GitHub
  `main` `93bfcc8`); issue #28 closed as delivered (comment 6429514585).
- #25 publication routine — CLOSED 2026-10-25 (state_reason completed):
  the S7 routine was demonstrated across the PR #30 + #31 deliveries, so the
  "stays open until a delivery runs the S7 routine" condition is met. Closed
  with a comment (issuecomment-6403353716) pointing at the demonstrated
  deliveries (#30: Gitea `main` `84a9d8b` / GitHub `41294731df`; #31: Gitea
  `main` `5cd1f31` / GitHub `d9362b3`). The GitHub Discussion channel for
  per-delivery summaries is still being stood up (the Discussion write API is
  not reachable from this tooling) — that refinement is tracked here, not on
  #25.

## Proposed order

1. C2 (F09) — small, independent, shipped-default fix.
2. C1 (F04) — small, unsafe-default fix.
3. C3 (method contract) — unblocks flowcool's F08 work.
4. C4 (F06 contract) — needs the #24/#26 context; draft once they settle.
5. C5 (F02 design) — unblocks U09.
6. C6 (F03 design) — security; NAS deployment impact.
7. C7 (F05) — slow; bundle with doctor stage 1b portal windows.
8. C8 (F10) — after #24 lands.

After P1: my top stage-2 picks are U04 (mobile navigation) and U05
(downloads as document access). Remaining backlog accepted in triage:
U01-U03, U06-U11, D01-D07, D09, O02-O08 (each spins out as its own issue
when picked up). O01 stays deferred per #21.

## Status

**All commitments delivered 2026-12-03.** C1–C6 + C8 done (timeline below);
C7 done 2026-12-03 — dashboard label 2026-11-29, kabeldeutschland (runs
57/58) + buhl (runs 59/60) converted to the phased `login` method
(`protected`), datev/nuernberger/winsim stay legacy per the user decision
2026-12-03, freenet excluded per the 2026-11-29 decision, 1und1 inactive
(2026-11-21). Plan delivered; moved to `completed/` by the closing drive's
Phase 5 close (2026-12-03).

Timeline: plan created 2026-10-24 (triage decision posted on issue #27,
comment 6387035799); C2 (F09) + C1 (F04) done 2026-10-24; C3 (F08 contract)
done 2026-10-24 (`doc/RECIPE_METHODS.md`, commit `5745e59`, issue #27
comment 6388757576); C4 (F06) done 2026-11-02 (Gitea `main` `67b5b38` /
GitHub `21ef9f3`); C8 (F10) done 2026-11-03 (Gitea `main` `2485719` /
GitHub `eb06503`); C5 (F02) done 2026-11-09 (recipe overlay volume on dev,
W2 of `completed/1793836337863-ghcr-release-recipes-plan.md`); C6 (F03) done
2026-11-11 (noVNC access path: no noVNC ports published, the per-run live
view served at `/vnc/<port>/` on the UI port under the UI session;
released as v0.6 2026-11-16, Gitea `main` `bb5a72b` / GitHub `bc85894`;
`.kilo/plans/completed/1794427909584-c6-novnc-access-path.md`). Issue #24
closed as
completed 2026-11-03 (maintainer,
comment 6597460209); issue #26 closed 2026-10-27 (PR #34 delivered). The PR
chain that delivered the #24/#26 lanes is recorded in
`completed/1792862814701-next-up-sequencing.md` (archived as consumed
2026-11-05); C7 (F05) done 2026-12-03 (dashboard label 2026-11-29;
kabeldeutschland + buhl converted, runs 57/58 + 59/60, `protected`;
datev/nuernberger/winsim stay legacy per the user decision 2026-12-03;
freenet excluded, 1und1 inactive) — all commitments delivered, plan
archived to `completed/` in the same close.
