# Stage 1: offline LLM recipe doctor — implementation plan

Extended 2026-10-24: Stage 1b continuation for the remaining five
services (see below).

Goal: implement Option B from
`completed/1792793307574-recipe-repair-llm-options.md` — a dev-side
`billcollector doctor` subcommand that proposes a repaired recipe step
for a captured pause context, gated by the existing
`validate_recipe`/`save_recipe` path and explicit human approval.
Then pilot it on `buhl` (the easiest failure) and `datev`.

## Stage 0 results (input to this plan)

All 7 services run locally (display shim for the WSL2 X-socket quirk),
all paused `step_failed`, pause contexts in `/tmp/kilo/triage/`:

| Service | Step | Failing step | Error | Class | Expected fix |
|---|---|---|---|---|---|
| buhl | 5 | `get_by_role(textbox,"E-Mail-Adresse")` + `press(value:"Tab")` | TypeError → `other` | **recipe bug**: Playwright `press()` takes `key`, not `value` (kwargs dispatch, runner.py:418-424) | `value` → `key` |
| datev | 8 | `get_by_role(button,"Login").click` | strict-mode, resolved 2 | locator ambiguity | `locator` with `#login` or `.first` |
| 1und1 | 4 | `get_by_role(button,"Click to reveal",exact).click` | timeout | stale step (Keycloak changed) | drop/replace step |
| winsim | 8 | `get_by_role(link,"Dialog Schließen").click` | timeout | stale step (dialog gone, rect 0,0,0,0) | drop step |
| freenet_mobilfunk | 3 | `get_by_role(link,"Jetzt einloggen").click` | timeout | element visible, click not actionable (overlay?) | locator tweak / force |
| nuernberger | 7 | `get_by_role(link,"Postfach").click` | timeout | element visible, click not actionable (overlay?) | locator tweak / force |
| kabeldeutschland | 3 | `locator('#loginCredintialsId input[type="text"]')` | timeout | **flow break**: goto now redirects to vodafone.de/meinvodafone | re-authoring (Option D, separate) |

Pilot order: **buhl** (known one-line fix — validates the whole
doctor path against a known answer), then **datev**.

## Design

### Placement

- New module `apps/billcollector/doctor.py` (sync, dev-side; no daemon
  import, no protocol change).
- New `doctor` subcommand in `apps/billcollector/cli.py` next to
  `serve`/`run` (lazy import, same pattern as `run`).
- New test module `tests/test_bc_doctor.py` (repo test conventions).

### CLI contract

```
billcollector doctor <service>
    --pause PATH          pause-context JSON file, or a directory
                          (newest *_pause.json wins)
    --from-run RUN_ID     read Run.pause_context from the local DB
    --llm-url URL         OpenAI-compatible base URL (default $BC_LLM_URL)
    --llm-model MODEL     model name (default $BC_LLM_MODEL)
    --llm-api-key KEY     optional (default $BC_LLM_API_KEY)
    --prompt-file FILE    dump the prompt and exit (no LLM call)
    --llm-response FILE   use a canned LLM reply instead of calling
    --out FILE            write the proposed YAML to FILE (default:
                          print to stdout, never touch the recipe)
    --apply               write the proposed YAML to the recipe file
                          via save_recipe (the human-approval gate)
    --timeout S           LLM request timeout seconds (default 120)
```

Default is dry-run: print the verdict + unified diff, exit 0. Nothing
on disk changes without `--apply`.

### LLM endpoint

OpenAI-compatible `POST {base}/chat/completions` with `requests`
(already in requirements). Base URL may be given with or without the
`/chat/completions` suffix. Text-only input (decision: no vision).
LLM-down / bad-JSON / schema-invalid output → clean error, non-zero
exit, recipe untouched.

### Prompt (text-only)

- system: role + method vocabulary (Playwright sync API names as used
  by the runner: `get_by_role/label/text/title/placeholder`,
  `locator`, `first/nth/last`, `content_frame`, `click/fill/press`,
  `goto/close`, `expect_download`) + strict-JSON output contract +
  rules (minimal change, keep `{{USERNAME}}/{{PASSWORD}}/{{OTP}}`,
  prefer elements present in the snapshot, drop steps whose element is
  gone, `press` takes `key` not `value`).
- user: service, failed step number, error record, url/title, the
  failing step JSON, the full current recipe YAML, visible elements
  (role | name | rect | candidate locator, truncated to ~120 entries),
  page text truncated to ~8 KB.

### Response contract (strict JSON)

```json
{"explanation": "<= 2 sentences",
 "fix_type": "step" | "recipe",
 "step_number": 5,
 "fixed_step": {"step": 5, "description": "", "methods": [...]}}
```
or `{"fix_type": "recipe", "fixed_recipe": "<full YAML text>"}`.

Processing: fence-tolerant JSON extraction → for `step`: replace the
top-level step by number in the parsed document, re-serialize
(`yaml.safe_dump(sort_keys=False, allow_unicode=True)`),
`validate_recipe` gate → unified diff → `--out`/`--apply`/stdout.
`save_recipe` already refuses unvalidated text atomically.

### Exit codes

0 fix produced (applied if `--apply`); 1 LLM says no in-place fix
(flow break / needs human) with its explanation printed; 2 usage or
LLM/network/parse error; 3 recipe or pause-context load error.

## Validation

1. Unit: prompt build, JSON parse (fences, trailing prose), step
   replace + re-serialize round-trip against the real schema, canned
   `buhl` fix (`key: "Tab"`) passes `validate_recipe` and the diff is
   minimal. — DONE (18 tests in tests/test_bc_doctor.py; the test
   baseline normalizes the buhl recipe to its pre-fix state so it is
   stable against the now-fixed live recipe).
2. Pilot buhl: run the doctor with a canned response (path 1) and,
   once the endpoint is provided, for real; `--apply`; re-run the
   buhl task locally (display shim) — expect it to get past step 5. —
   DONE, see Pilot results.
3. datev: real or canned run; expect a `#login`-scoped or `.first`
   variant; apply; re-run. — DONE, see Pilot results.
4. `ruff check apps tests` + pytest for the new module. — DONE (full
   suite 426 passed, 1 skipped; ruff clean).

## Pilot results (2026-10-24)

All doctor runs used canned responses (`--llm-response`); the real
endpoint is still user-provided at runtime. Fixes were applied via
`--apply` (human gate = the printed diff).

- **buhl** — two fixes:
  1. step 5 `press(value: "Tab")` → `press(key: "Tab")` (the Stage 0
     TypeError — the known-answer validation).
  2. step 2 (cookie-consent click) → `graceful: true`. The consent is
     stored in the persistent profile, so the banner only appears
     until first acceptance; a graceful step (single attempt, failure
     continues the run) keeps the recipe valid in both states. This
     exposed a prompt gap: `graceful` was missing from the doctor's
     step vocabulary — added to `build_prompt` plus a
     round-trip test.
  Re-run (run 16): **success**, `WISO Steuer 2025.pdf` downloaded —
  no further stale step surfaced (the WISO label is current).
- **datev** — two fixes:
  1. step 8 `get_by_role(button, "Login")` (strict mode, 2 matches) →
     `locator("#login")`. A read-only headed page inspection (the
     site rejects plain headless) showed the second match is the
     `#SmartLogin` button; `#login` uniquely identifies the form
     submit.
  2. step 10 "Check and log in" → "Continue": DATEV renamed the
     OTP-confirmation button; surfaced by the post-fix re-run (run 17
     paused there, run 18 after the fix).
  Re-run 18: **success**, `Brutto-Netto-Abrechnung 2026 01
  Januar.pdf` downloaded.

Remaining: a real-LLM run once the endpoint URL/model are provided
(everything else is validated offline via `--prompt-file` /
`--llm-response`); the other five services (1und1, winsim,
freenet_mobilfunk, nuernberger, kabeldeutschland) are covered by
Stage 1b below.

## Stage 1b: complete the remaining five services (2026-10-24)

Goal: all 7 services run to the end (PDF downloaded). Remaining:
`1und1`, `winsim`, `freenet_mobilfunk`, `nuernberger` (doctor
iterations) and `kabeldeutschland` (Option D re-authoring). The Stage
0 triage table above stays the classification source; the per-service
forensics below were re-verified against the triage pause contexts
(`/tmp/kilo/triage/*`) on 2026-10-24.

### First: commit the uncommitted Stage 1 work

The working tree still carries all of Stage 1 uncommitted
(`doctor.py`, `tests/test_bc_doctor.py`, the `doctor` subcommand in
`cli.py`, the buhl/datev recipe fixes, the plan README + this file,
`.gitignore` `data/`). Suggest the commits via the dev-commits skill
(user confirms each) before starting Stage 1b, so the new recipe
fixes land as separate commits.

### LLM operation

- The endpoint is user-provided at runtime (no local engine on this
  machine): `BC_LLM_URL` / `BC_LLM_MODEL` / optional `BC_LLM_API_KEY`
  env vars, or `--llm-url/--llm-model/--llm-api-key`. OpenAI-
  compatible base URL (Ollama/vLLM/LM Studio), text-only.
- No endpoint available: `--prompt-file` (inspect the prompt) and
  `--llm-response FILE` (canned reply) still exercise the whole path —
  the mechanism is validated, the judgment is not.
- Per-iteration loop, per service:
  1. Fresh pause: re-run the task locally the same way as Stage 0
     (display shim for the WSL2 X-socket quirk); let it pause on the
     stale step. Use `--from-run <run_id>` — do not reuse the
     `/tmp/kilo/triage/*` contexts as doctor input (2026-10-24
     captures; portals may have changed since). They stay forensic
     reference only.
  2. `billcollector doctor <service> --from-run <run_id>` → read the
     explanation + diff (the human gate).
  3. `--apply`, re-run the task.
  4. Repeat until the run succeeds and the PDF lands in Downloads.
     Expect ≥ 1 iteration per service: each fix surfaces the next
     stale step (datev needed two).

### Doctor prompt enhancement (small code change)

`build_prompt` (doctor.py:224) does not mention the `force` argument,
so the LLM can never propose it. Add to the action vocabulary:
`click`/`fill`/`press` accept `{force: true}` in `arguments` — the
runner's kwargs dispatch (runner.py:418-424) passes it through as
`locator.<action>(force=True)`, which bypasses the actionability
checks (schema-valid via the open `arguments` item schema). Guidance
in the prompt: prefer dismissing a covering banner (a `graceful`
dismiss step) when the snapshot shows a dismissable overlay; use
`force: true` only when the target is present, visible, and no
overlay is identifiable — and note that force does not click
*through* an interactive overlay (the event is still dispatched at
the element's point and routed by normal hit-testing).

Test: extend `tests/test_bc_doctor.py` — the prompt contains the
force guidance; a canned reply adding `{force: true}` to a click's
arguments passes `validate_recipe` and yields a minimal diff.
Validate with `ruff check apps tests` + the full pytest suite.
— DONE (2026-10-24): `test_build_prompt_force_guidance` +
`test_replace_step_force_argument_roundtrip` added; ruff clean, full
suite green (453 passed, 2 skipped).

### Stage 1b results

- **nuernberger** — DONE (2026-10-24, run 21 success): re-targeted
  step 7 to `get_by_role(link, "Postfach", exact)` (the glyph tile is
  gone) and the two invoice rows to the "… PDF" links
  (`Leistungsabrechnung PDF` / `Vertragsinformation PDF`); both PDFs
  landed in Downloads (`Leistungsabrechnung_1079485_01-10-2026.pdf`,
  `Vertragsinformation_1079485_05-10-2026.pdf`).
- **winsim** — DONE (2026-10-25, run 30 success): three doctor
  iterations (all canned replies derived from live page probes; the
  real endpoint is still user-provided at runtime):
  1. Re-run 26 (original recipe) paused at step 7: the "Bestätigen"
     dialog was visible this time (run 14 had surfaced step 8). Fix 1
     (`/tmp/kilo/winsim_fix1.json`): steps 7 + 8 → `graceful: true`
     (both dialogs are transient), stale step 9 "Meine Rechnung" (gone
     from the start page) → `get_by_role(link, "Rechnungen", exact)`
     + `.first`.
  2. Run 27 paused at step 9 (still on /start): the nav "Rechnungen"
     link is covered by the userDataSwitch header widget (click lands
     on the overlay). Fix 2 (`winsim_fix2.json`): step 9 →
     `locator a[title='Rechnungen']` (the quick-entry tile; probe
     `winsim_inspect3.py` verified it navigates to
     /mytariff/invoice/showAll).
  3. Runs 28/29 paused at the step 11 `expect_download`
     (download_failed): the first "Rechnung vom" anchor is itself the
     PDF link (`/mytariff/invoice/showPDF/...`) — the plain step 10
     click already fires the download outside the window, and the
     inner "Rechnung" link no longer exists (probe
     `winsim_inspect4.py` confirmed the click downloads
     `B954329320_rech.pdf`). Fix 3 (`winsim_fix3.json`): the
     `expect_download` window now wraps the "Rechnung vom" + `first`
     click; the stale inner step is dropped.
  Run 30: **success** — `B954329320_rech.pdf` in apps/Downloads.

### Status (2026-10-25)

4 of 7 services are done (buhl, datev, nuernberger, winsim); the
Stage 1b work so far is committed on dev. The remaining three services
deliberately stay open for a follow-up session:

- **1und1** — in progress: the expected fixes (drop the stale
  "Click to reveal" step, graceful consent) are applied and committed,
  but runs 22–25 still pause `step_failed`; next: re-capture a fresh
  pause, then the next doctor iteration.
- **freenet_mobilfunk** — not started: the overlay/consent case
  (checklist item 4), including the `force: true` decision point.
- **kabeldeutschland** — not started: flow break → Option D
  re-authoring against the new vodafone portal (checklist item 5).

The per-iteration loop (fresh pause → doctor → `--apply` → re-run),
the definition of done, and the wrap-up steps below are unchanged; the
wrap-up (batch commit, plan archival) happens after all seven are
green.

### Status (2026-11-05)

Still 4 of 7 green (buhl, datev, nuernberger, winsim). No local portal
runs since 2026-10-25 — 1und1's last attempt is run 25 (paused
`step_failed`; the committed fix `c29d978` has not been re-run),
freenet_mobilfunk and kabeldeutschland remain not started. The engine
has moved on main since 2026-10-25 (C4/C8 run-result semantics, PR #57
incremental keys, PR #58 bounded ZIP unpack) — the per-iteration loop is
unchanged, but the next session re-verifies its assumptions against the
current tree first. The options doc is archived to `completed/` (no
remaining execution steps there); this plan stays Active until all seven
are green.

### Status (2026-11-21)

**1und1 is out of scope (user decision 2026-11-21): the account no longer
exists, so there are no credentials and the service cannot be tested.**
The task is marked inactive — Task `enabled=0` — in both the local dev DB
and the NAS deployment (verified 2026-11-21); the shipped built-in recipe
file stays. The remaining batch is **freenet_mobilfunk and
kabeldeutschland**; the green target for closing this plan is the six
active services (buhl, datev, nuernberger, winsim, freenet_mobilfunk,
kabeldeutschland).

### Status (2026-12-03)

**kabeldeutschland is green: runs 57/58 SUCCESS, PDF in Downloads.** The
Option D re-authoring landed through the web-path sparring window (the
portal moved to vodafone.de/meinvodafone; the old recipe was invalid — full
post-login re-record, no doctor step edits). The recipe was converted to
the phased `login` method in the same window (issue-27 C7; the dashboard
Login column shows `protected`); commits `2b8975b`..`b030cd8` + recipe fix
`6d19475`. The per-service DoD is now met for all six active services:
buhl, datev, nuernberger, winsim (auto-green) + kabeldeutschland
(auto-green) + freenet_mobilfunk (green via the manual no-CDP pilot, run
 157); 1und1 inactive. The Phase 4.1 C7 windows closed 2026-12-03 with the
buhl conversion (its doctor DoD was already met — auto-green; the
conversion itself is issue-27 C7 work: runs 59/60, single-phase `login`);
the remaining windows (datev, nuernberger, winsim) were dropped by user
decision 2026-12-03 (legacy login stays). The per-service DoD stands met
for all six active services; 1und1 inactive. **Wrap-up executed 2026-12-03
as Phase 5 of the closing drive** — plan delivered, moved to `completed/`.

### freenet_mobilfunk: Cloudflare Turnstile forensics (2026-11-21 → 2026-11-22)

New failure mode (the 2026-10-24 triage predates it): the Auth0-hosted
Keycloak password page (`id.freenet.de/u/login/password`) now carries a
Cloudflare Turnstile widget (sitekey `0x4AAAAAAB4dArD76InbSj4t`,
`appearance=interaction-only`, `retry=auto`) gating the "Anmelden"
button. The run now reaches step 8 (password filled) — the old step-3
overlay issue (checklist item 4) is superseded, the SP-consent iframe
accepts cleanly — then stalls in the widget until the run times out.

**Failure mechanism** (file-captured console+net, reproducible in every
run): widget renders (`data-rendered=true`) → challenge issued
(`POST .../h/b/fo/...` 200) → the client-computed attestation proof
`GET .../h/b/pat/{id}/{ms}/{hash}` → **401** → `auto_timeout` retry →
401 again. No token, button stays disabled, the interactive checkbox
iframe never appears (the challenge fails before any interaction is
demanded). Two worker console signals appear after the 401 in all runs
(unknown whether a passing browser shows them too):
`console error %c%d font-size:0;color:transparent NaN` (×2) and a CSP
violation `Fetch API cannot load data:,.` (the challenge iframe's own
CSP `connect-src` has no `data:`).

**Environment facts**

- Container = new image (deployed 2026-11-22 10:11Z),
  `BC_BROWSER_CHANNEL=chrome`, real Chrome 158.0.8127.36 — the same
  version as the local dev machine's Chrome.
- Public IP identical on dev machine and NAS (79.198.232.152) → IP
  reputation is not the differentiator between the user's passing
  Windows browser and the failing Linux browsers.
- Container fonts: 160 fonts installed 2026-11-22 12:40
  (`ttf-mscorefonts-installer` → real Arial/Times/Comic Sans, plus
  dejavu/liberation/ubuntu) — i.e. the 15:19/15:34 failing probe runs
  already ran with fonts. `document.fonts.size` = 0 is NOT an anomaly:
  it is 0 on example.com on every machine, fonts installed or not.
- WebAudio works (`audio_ok`, `AudioContext` "running"), `plugins=5`,
  `window.chrome` present, `webdriver=false`, UA-CH consistent in the
  honest-Linux control (platform "Linux", Chrome 158 brands).
- **WebGL = SwiftShader in both failing environments**:
  `ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)
  (0x0000C0DE)), SwiftShader driver)` — NAS container AND local WSL2
  Chrome. The user's passing Windows browser has a real GPU. This is
  the main remaining environmental anomaly.

**Test matrix** (fresh profile, headful Xvfb 1920x1080, de-DE,
Europe/Berlin, 150 s observation; all runs: token_len=0,
btn_disabled=true, iframes=0, result "stuck", `pat` 401)

| # | Config (engine + identity) | Where | Result |
|---|---|---|---|
| 1 | playwright + chrome, baseline (honest Linux) | NAS 15:19 | stuck, pat 401 |
| 2 | playwright + chrome, stealth (unmasked-WebGL-only spoof + `__pw` strip; ran before fonts) | NAS ~11:00–13:00 | stuck |
| 3 | playwright + chrome, win (Windows UA + CDP `userAgentMetadataHint`) | NAS 14:00 | stuck — void: every one of 5 hint shapes yields `uad {platform:"", brands:[]}` (empty UA-CH is itself a detection signal; Playwright 1.63 has no `user_agent_metadata` option) → **Windows-identity path is dead** |
| 4 | patchright + its own chromium-1248, baseline | NAS 15:34 | stuck, pat 401 |
| 5 | **playwright + chrome, baseline — LOCAL WSL2 control** | dev machine 15:45 | **stuck, identical pat 401** → the failure is not container-specific: Playwright-driven Chrome 158 fails on Linux in both environments |
| 6 | patchright + **chrome channel** (the production-relevant engine swap) | NAS 16:07 | stuck, pat 401 — **Patchright conclusively ruled out** (identical failure with its own chromium AND the real Chrome channel) |
| 7 | playwright + chrome, **linuxgl** (honest Linux + full masked+unmasked WebGL spoof → Intel UHD 630 Mesa) | NAS 16:13 | stuck, pat 401 — spoof verified in effect (all four GPU params report the Mesa string, `__pw` keys stripped), so **H1 as a string-level spoof is dead** |

**Patchright verdict (final):** the patchright stealth patches (CDP
fixes, `__pw` strip) change nothing — identical `pat` 401 with its own
chromium build (test #4) and with the real Chrome channel (test #6).
The failure is not at the CDP-automation-flag level. Do not switch
production to patchright; it buys nothing here.

**Hypotheses (status after 2026-11-22)**

- H1 (TESTED, REJECTED): the SwiftShader WebGL fingerprint.
  Tested via the `linuxgl` variant (honest Linux identity + full
  masked+unmasked WebGL spoof →
  `ANGLE (Intel, Mesa Intel(R) UHD Graphics 630 (TGL GT2), OpenGL
  4.6 (Core Profile) Mesa 24.0.5)`); the spoof was verified in
  effect (all four GPU params report the Mesa string) yet the same
  `pat` 401. String-level WebGL spoofing is not enough — either the
  proof uses deeper WebGL signals (extension lists, pixel readback,
  timing) or WebGL is not the deciding factor. Do not re-run test #7.
- H2 (LEADING now): CDP-driven Chrome is detected below the flag
  level (new Chrome 134+ CDP side-channels that patchright does not
  cover). All 7 engine/identity variants fail identically, including
  the local WSL2 control with a full desktop font set; only the
  user's non-CDP Windows Chrome passes.
  → Test: manual noVNC intervention on the container Chrome (same
  SwiftShader browser, no CDP). If a human passes it, the environment
  is fine and CDP is the cause.
- H3: the `data:,`/CSP worker interaction is part of the proof —
  unlikely (the CSP is the challenge's own, so it should apply in a
  passing browser too); keep only as a fallback explanation.

**Feasibility assessment (2026-11-22 16:33Z)**

- Fully automatic (zero-human) passing: effectively ruled out. All
  7 engine/identity/spoof variants fail identically at the
  attestation level (`pat` 401 before any interaction is demanded),
  incl. Patchright (own chromium AND real Chrome) and the local WSL2
  control. The only untested differentiator left is the CDP
  side-channel (H2); only the human-click test below can settle it.
- Semi-automatic passing (one ~5 s click per run): feasible with
  zero new code — the runner's `wait_user` step (C5.5, schema-
  validated in methods.py, executed by
  `runner.py:_execute_wait_user_step`) plus the existing ntfy deep
  link + `/runs/<run_id>` noVNC session page covers the whole loop.
  Gate: the human click must actually work in that browser (outcome
  (a) of step 1 below).

**Next-session procedure (ordered; updated 2026-11-22 16:33Z)**

1. H2 test (the only open experiment; one challenge attempt,
   budgeted per the probe-hygiene rule): run the freenet task on the
   NAS; when it stalls at the Turnstile widget, open
   `/runs/<run_id>` (noVNC, via the Paused 'Open session' link or
   the ntfy deep link) and have the user click the widget by hand in
   the same SwiftShader Chrome. Record exactly what the human sees —
   in every failing run the widget failed BEFORE any interaction was
   demanded, so the box may not appear at all. Outcomes:
   a. Human passes (token issued, 'Anmelden' enables) → CDP-level
      detection confirmed → step 2.
   b. No clickable box appears, or the human attempt 401s too →
      CDP-independent environment/egress proof failure; automated
      passing from this IP is dead → step 3.
2. If (a): ship the intervention recipe — one step change, zero new
   code. Insert a `wait_user` step immediately BEFORE the 'Anmelden'
   click, with a prompt like "freenet: open the noVNC session and
   click the Cloudflare Turnstile box, then resume". The run pauses
   (reason=wait_user) with the ntfy notification + session page; the
   operator clicks (~5 s) and resumes; login and the PDF download
   then run fully automatic. Do NOT use `until` on the 'Anmelden'
   button: it is already visible (only disabled), so
   `state="visible"` cannot gate on the token — plain `wait_user`
   (no `until`) + resume is the correct form. If the operator resumes
   before clicking, the next step fails (button still disabled) and
   the usual step_failed pause/re-resume retries the click —
   harmless, and the prompt must say "click first, then resume".
   Keep the zero-human path alive at low cost (optional, only if it
   matters): re-test ONLY if upstream Playwright/Patchright ships a
   fix for the Chrome 134+ CDP side-channels (current 1.63 /
   chromium-1248 are ruled out), and/or run the CDP probe on the
   user's Windows + real-GPU machine — if CDP passes there, the fix
   is a real-GPU launch environment, not a recipe change.
3. If (b): stop all engine/identity work. Remaining options:
   egress change (a different egress IP for this task), or accept
   freenet as not automatable from this egress (manual/off-scope).
4. Do NOT do further blind identity spoofing (test #3 is dead; the
   Windows-identity path is dead with it; H1 WebGL string spoofing is
   dead too).
5. Probe hygiene: ≤ 2–3 challenge attempts per session (each probe
   run consumes ~3–4 attempts incl. the auto_timeout retry) — repeated
   `pat` 401s from the same IP can worsen its score.

**Artifacts** (local `/tmp/kilo/`, NAS container `/tmp/`)

- `freenet_probe.py` (both sides, md5-identical): variants
  `baseline|stealth|win|linuxgl`, `PROBE_ENGINE=playwright|patchright`,
  `PROBE_CHANNEL=chrome|`, fresh/existing profile, 150 s observation,
  per-tick JSON summary.
- Runners: `run_linuxgl.sh`, `run_pr_chrome.sh`, `run_matrix.sh`,
  `run_sensor.sh`, `run_trace.sh`, `run_trace_pr.sh`; local control
  copy `freenet_probe_local.py` (dev-machine paths) +
  `probe_local_control.log`.
- Logs (NAS container): `probe_trace.log` (#1), `probe_trace_pr.log`
  (#4), `probe_pr_chrome.log` (#6), `ident_matrix.log` (UA-CH matrix),
  `sensor.log` (sensor battery); snapshots `/tmp/probe_out*/`
  (obs10/30/60/100 + final, HTML + PNG).
- Patchright: package at `/tmp/patchright` in the container +
  chromium-1248 build installed.
- Xvfb: 127/128 = production (1280x1024); 129, 130–137 = probe
  leftovers (killable, `pgrep -af Xvfb`).
- Recipe status: **no recipe change needed for Turnstile** (it is a
  launch-level problem, not a step-level one); the doctor loop for
  freenet (checklist item 4) stays blocked until the widget passes.

### Per-service checklist (order: cheap wins first)

1. **nuernberger** — re-target (not an overlay case).
   Forensics: step 7 targets the glyph tile
   `get_by_role(link, "Postfach \uf054")`; the pause snapshot shows
   the plain nav link `"Postfach"` visible at (460,72) linking to
   `/kunde/pages/postfach/postfach.html` — the intended target.
    Expected fix: rename step 7 to `get_by_role(link, "Postfach",
    exact: true)`; add `.first` if strict mode complains (multiple
    visible matches). Next stale step likely in the Postfach table
    (steps 8/11: cells "Leistungsabrechnung" / "Vertragsinformation")
    — iterate. — DONE (2026-10-24, run 21 success; see Stage 1b
    results).
2. **1und1** — drop a stale step.
   Forensics: the failing step 4 clicks the Keycloak password-
   visibility toggle `get_by_role(button, "Click to reveal", exact)` —
   that button is **absent** from the pause snapshot, the step has no
   automation purpose, and the recipe contains a duplicated step
   number 4 (the first step 4, `get_by_title("Zum Control-Center-
   Login")`, works and lands on the Keycloak page).
   Expected fix: drop the "Click to reveal" step (clean up the
   numbering). Hardening (operator judgment): make step 2 "Ablehnen"
   (cookie consent) `graceful: true` so the run survives when the
    banner is absent (buhl precedent). Next stale step unknown (e.g.
    step 10 `test_id "invoice-link"` in the Control-Center) — iterate.
     — INACTIVE (user decision 2026-11-21): the 1und1 account no longer
     exists, so the service cannot be tested; the task is disabled
     (`enabled=0`) in the local dev DB and the NAS deployment. Excluded
     from the green target (see Status 2026-11-21). The in-progress
     state above (fixes applied, runs 22–25 paused) is superseded.
3. **winsim** — drop a hidden-dialog step, then re-target.
   Forensics: step 8's link "Dialog Schließen" has rect 0×0 in the
   pause snapshot (the dialog is no longer shown) → the click times
   out waiting for visibility. Step 9's "Meine Rechnung" no longer
   exists on the start page; "Rechnungen" is visible in two places
   (nav at y≈240, tile at y≈635).
    Expected fixes, two iterations: drop step 8 (or make it graceful);
    re-target step 9 to `get_by_role(link, "Rechnungen")` + `.first`
    (strict mode: two visible matches). — DONE (2026-10-25, run 30
    success; three iterations, see Stage 1b results).
4. **freenet_mobilfunk** — SUPERSEDED (2026-11-22): the
   overlay/force case is gone (the SP-consent iframe now accepts
   cleanly); the real blocker is the Cloudflare Turnstile widget on
   the Auth0 Keycloak password page. See the "freenet_mobilfunk:
   Cloudflare Turnstile forensics" section above — the gate is the H2
   human-click test, the intended fix is the `wait_user` intervention
   step. The 2026-10-24 forensics below are historical reference.
   Forensics (2026-10-24, superseded): step 3 "Jetzt einloggen" is visible on the pre-login
   page; the snapshot has no top-frame consent element — the
   SP-consent iframe content is invisible to the DOM scan (top-frame
   only) — and the recipe carries a commented-out consent step
   (iframe `SP Consent Message` → "Alle akzeptieren"): the consent
   banner is likely back, covering the CTA.
   Plan: re-enable the consent step as `graceful: true` first (the
   banner text/iframe may have changed — the re-run shows), re-run.
   If the same timeout recurs, drive the paused run once via noVNC /
   Copilot to see the actual banner and set the dismiss locator.
   `force: true` on the step 3 click is only the fallback if no
   covering overlay is found (see the force semantics note above).
   Also watch step 4: its `goto` carries a frozen Keycloak `state`
   parameter; if login is rejected as an invalid/expired session,
   re-capture the login URL from a fresh "Jetzt einloggen" click (a
   new state is issued per click) — a one-line re-record.
5. **kabeldeutschland** — flow break → Option D re-authoring (last).
   Forensics: step 3's `#loginCredintialsId input[type="text"]` no
   longer exists — the portal moved to vodafone.de/meinvodafone
   (pause URL `vodafone.de/meinvodafone/account/login`; the snapshot
   shows the new login form: "Benutzername*", "Passwort*",
   "Zugangsdaten vergessen?").
   The doctor is expected to answer `fix_type: none` here — that is
   the correct outcome, do not force a step edit. Re-author per
   Option D: codegen against the live portal
   (`helpers/BillCollectorCreateRecipe_pw.py`, manual login in the
   codegen browser) → translate to YAML (the mechanical `-t`
   translator; optionally feed the recorded Python to the LLM for
   locator quality, `expect_download` wrapping, `graceful` banner
   steps, `{{USERNAME}}/{{PASSWORD}}/{{OTP}}` kept verbatim) → the
   usual validate/apply gate → Run-now verification. The whole
   post-login invoice flow must be re-recorded inside MeinVodafone;
   this is the most labor-intensive service.

### Definition of done (per service)

Task run completes, PDF downloaded (verify via the Downloads page /
consumer folder), recipe change landed through the validation gate
with the reviewed diff.

### Wrap-up (after all six active services are green; 1und1 inactive)

1. Commit the recipe fixes + the doctor prompt enhancement
   (dev-commits, user confirms).
2. Archive the delivered plans: move this file to
   `.kilo/plans/completed/`, update `.kilo/plans/README.md` per its
   own rules (the daemon master plan stays active). The options doc
   (`completed/1792793307574-recipe-repair-llm-options.md`) already moved
   ahead of this doc on 2026-11-05 — its remaining options were executed
   or tracked here (Stage 2/C stays a separate plan).
3. Stage 2 (Option C in-daemon copilot) stays a separate plan; the
   pause context + the proven doctor prompt are its foundation.

### Risks (Stage 1b)

- Pause contexts go stale: always re-capture before each doctor
  iteration; the triage captures are forensic reference only.
- The element scan is top-frame only: iframe overlays (freenet
  consent) are invisible to the doctor → noVNC/Copilot inspection as
  the manual fallback.
- No local LLM: the endpoint arrives at runtime; without it the
  canned-reply path validates the mechanism, not the judgment.
- A wrong LLM fix is caught by `validate_recipe` + the diff review;
  worst case is another pause — the recipe file is only written via
  `save_recipe` with `--apply`.
- Portals may change again between now and the runs — per-iteration
  re-capture keeps the doctor input fresh.

## Out of scope

- Option C (in-daemon copilot at pause time) — Stage 2, separate plan.
- Option D re-authoring for kabeldeutschland (vodafone flow) — per-
  service manual work with the codegen helper.
- NAS deployment of the doctor (it is dev-side; the NAS keeps the
  current pause/editor repair flow).

## Risks

- No local LLM engine on this machine: the endpoint URL/model arrive
  at runtime (user-provided). Everything is testable offline via
  `--prompt-file` / `--llm-response`.
- YAML re-serialization changes quoting style → noisy diff;
  mitigated by `sort_keys=False` and review before `--apply` (the
  validation gate is correctness, the diff is the human gate).
- The doctor must never break the daemon: it is a separate
  subcommand, imports no daemon state, and writes only through
  `save_recipe`.
