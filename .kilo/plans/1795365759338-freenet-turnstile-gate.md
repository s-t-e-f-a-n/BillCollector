# freenet_mobilfunk: pass the Cloudflare Turnstile gate

Supersedes the "Next-session procedure" in the
"freenet_mobilfunk: Cloudflare Turnstile forensics" section of
`completed/1792819039884-recipe-doctor-implementation.md`. That section's
environment facts, test matrix, and artifacts stand as evidence; this
plan corrects its failure model and re-orders the remaining
experiments. Constraint (user decision 2026-11-22): **local only** —
no third-party solver services, no token relay.

**Success criterion (all phases):** the Turnstile widget *resolves* on
the Auth0 password page — the hidden `cf-turnstile-response` input
becomes non-empty (equivalently: the "Anmelden" button becomes
enabled), either silently or via a checkbox that a real-mouse click
completes.

## Reframing (expert correction of the forensics)

- **`pat` 401 is not the failure.** Cloudflare's docs (updated
  2026-09): a 401 on the Private Access Token request is *expected*
  for browsers that cannot issue a PAT; the platform falls back to the
  standard challenge, and the 401 appears in most ordinary browsers
  too. The real failure: the widget never issues a token and the
  interactive checkbox never appears — Cloudflare's "challenge loop",
  which the docs reserve for **strong-bot-signal** states. Objective:
  make the widget resolve, not "fix pat".
- **The classic CDP check is dead; one active CDP check exists.** The
  `Runtime.enable` getter side channel was fixed in V8 (Chrome 138+;
  we run 158). Cloudflare's only precisely documented CDP check
  (deployed Feb 2025) is the **iframe click-coordinate check**: a
  CDP-dispatched click inside the Turnstile iframe reports
  iframe-relative `screenX/screenY`; a human's reports main-frame
  coordinates. It fires *only on a click inside the widget*, so it
  cannot explain our pre-click stall — but if a checkbox ever appears,
  it must be clicked with OS-level input (`xdotool`), not a CDP click
  (that includes nodriver's clicks — they are CDP `Input` events too).
  Whether Chrome 158 has the upstream coordinate fix merged is
  unverified; `xdotool` makes it moot.
- **The untested variable is the driver, not the identity.** All 7
  matrix variants share the same Playwright/Patchright CDP session
  model; they only differ in identity/spoof. A 2026 anti-detect
  benchmark (31 Cloudflare targets, 651 verdicts — secondary source,
  hypothesis-generating only) reports **nodriver** (CDP-minimal: no
  `Runtime.enable`, isolated worlds, deferred debugger attach) as the
  only zero-block tool. Never probed here.

## Ordered plan

Probe hygiene (kept): ≤ 2–3 challenge attempts per session (each probe
run consumes ~3–4 attempts incl. the `auto_timeout` retry); no
conclusions from a single attempt. The probe harness
(`/tmp/kilo/freenet_probe.py`, NAS `/tmp/freenet_probe.py`) is
env-var-driven (`PROBE_ENGINE/VARIANT/CHANNEL/DISPLAY/PROFILE`) and
replays the flow to the password page without entering the password;
`/tmp` is ephemeral — recreate from the parent plan's artifact
section if cleared.

### Phase 0 — reset (no code, no attempts)

1. Cooldown: zero freenet challenge attempts for 48 h after the last
   probe (2026-11-22 ~16:13Z) — i.e. nothing before **2026-11-24**;
   24 h (2026-11-23) is the floor if the user is in a hurry. The
   IP+environment accumulated ~30 failed challenge loops since
   2026-11-21; failed loops plausibly accumulate negative score.
2. Re-verify environment facts (the container image may have been
   redeployed): Chrome version, font set, `BC_BROWSER_CHANNEL`.
3. Kill leftover probe Xvfb servers (`pgrep -af Xvfb`; :129, :130–137
   are probe leftovers; :127/:128 production).
4. Wipe the freenet_mobilfunk persistent browser profile on the NAS
   (and dev if present): a profile that saw ~30 failed challenge loops
   may carry challenge-platform cookies; the SP-consent step (recipe
   step 2) is `graceful`, so the re-appearing banner is handled.

### Phase 1 — decisive environment test (after cooldown; 1 attempt;
~3 min user time on the dev machine)

Manual Chrome with **no CDP at all**, on the WSL2 dev machine (headed,
user can see the window), same egress IP (79.198.232.152) and same
Chrome-158/SwiftShader environment class as matrix test #5. This
corrects the forensics' step 1: a human-click test inside the
CDP-attached task browser cannot separate CDP from environment; a
no-CDP session can.

Procedure (user, disposable profile `--user-data-dir=/tmp/cf_manual`):
open `freenet-mobilfunk.de/anmeldung/` → accept the SP-consent banner
→ "Jetzt einloggen" → enter email → "Weiter" → on the password page,
watch the widget for up to ~3 min. **Stop at the password page — do
not enter the password.** Outcomes:

- **(a) widget resolves** (the "Anmelden" button becomes enabled, or a
  checkbox appears and the user's real-mouse click passes) →
  environment + IP are fine; **CDP-driven automation is the blocker**
  → Phase 2.
- **(b) same stuck state** (or an interstitial challenge page earlier
  in the flow) → the Linux/SwiftShader/IP combination is
  challenge-looped even for a real human in a real browser → Phase 3.
  The `wait_user` click path is dead (no box to click).

Record: screenshot of the final widget state + a one-line report of
what happened. Caveat: WSL2 is a *screening* (it shares IP +
environment class with the NAS, per test #5 ≡ #1); the NAS container
itself is verified by the Phase 2.1 probe. If 2.1 fails despite 1a,
repeat Phase 1 on the NAS container before concluding (one-off manual
display-stack setup via `display.py`).

**Phase 1 outcome (2026-11-29): (a) — the widget resolved, on the NAS
container itself.** The manual-task-mode plan's freenet pilot (P.2,
run 157, 2026-11-29 18:51–18:53 UTC) performed the Phase 1 test in its
stronger form: plain Chrome with no CDP at all (the manual session's
phase A), driven by a real human via noVNC inside the production NAS
container — consent → login → the Turnstile widget resolved on the
password page → the user logged in and collected all 11 open invoice
PDFs (run `success` + `new_documents`). The caveat above is resolved in
favor of the production environment: the egress IP + the NAS
Chrome-158/SwiftShader class are fine for a real human, and the
CDP-driven session model is the blocker → Phase 2 (2.1 nodriver probe
is next). Note: the pilot went past the password page (a full
collection, per the pilot's purpose); the environment question is
answered at the password page, where the widget resolved.

### Phase 2 — only if 1a: make the automation pass (ranked)

1. **nodriver probe** (NAS container; 2 attempts; standalone script —
   nodriver has its own API, no runner changes). Same flow as the
   harness (to the password page), nodriver + the installed Chrome
   binary, Xvfb, fresh profile, production launch flags. First attempt
   observation-only (the harness's per-tick JSON pattern). If a
   checkbox appears: second attempt with an `xdotool` click —
   `apt-get install xdotool` in the container (ad-hoc; persist in the
   Dockerfile apt list at Dockerfile:37–45 only if this path is
   chosen), bbox from a CDP DOM read mapped to screen coordinates
   (verify the mapping with a test click on a known element first).
   If the CDP-read + xdotool-click combination still loops: switch
   detection to a pure-screenshot (X11) detector so nothing CDP runs
   on the hot path.
   - **Resolves** → the CDP session model is confirmed as the
     blocker; zero-human path exists. Follow-up decision (new scope,
     not this plan): nodriver adapter for the freenet task in the
     runner, or a nodriver sidecar.
   - **Same stuck state** → 2.
2. **`wait_user` intervention** (zero new code; valid **only if a
   checkbox actually appears in a CDP session** — never so far, but
   challenge behavior can vary between attempts): one `wait_user` step
   between recipe steps 9 and 10 ("freenet: open the noVNC session,
   click the Cloudflare Turnstile box, then resume"). Verified
   feasible: a paused run stays live, so the display stack + the
   `/runs/<run_id>` noVNC tab remain up during the pause
   (vncproxy.py:21-24; session.py waiting state), and the ntfy deep
   link reaches the page. No `until` on the disabled button (forensics
   step 2).
3. **Windows CDP probe** (1 attempt; user's real-GPU Windows machine):
   run the existing harness (playwright + chrome channel) there.
   - **Resolves** → CDP is fine on real-GPU Windows → local zero-human
     option: run the freenet task on the Windows machine as a sidecar;
     this needs a **remote-CDP mode in the runner**
     (`connect_over_cdp` against a locally launched persistent
     profile) — a code change, user decision.
   - **Fails** → CDP is dead on Windows too.
4. **Firefox/Juggler probe** (1 attempt; NAS container): Playwright
   Firefox drives via Juggler, not CDP — a different detection surface;
   Turnstile officially supports Firefox. Requires
   `playwright install firefox` in the container. A win needs
   engine-selection support in the runner (separate scope).

If 2.1, 2.3 and 2.4 all fail: the local zero-human options are
exhausted. User decision: invest in a CDP-free (X11-input-driven)
browser layer (separate plan, large scope), or accept manual
intervention / freenet out of scope.

### Phase 3 — only if 1b: the environment is blocked for humans too

- **Egress change** (user's call; 1 attempt): route only the browser
  traffic through a proxy (Playwright `proxy` launch arg /
  `--proxy-server`), residential/German if available.
- **Real-GPU environment**: NAS GPU passthrough (hardware-dependent)
  or the Windows sidecar (Phase 2.3 outcome).
- Otherwise: freenet is marked not-automatable from this egress
  (precedent: 1und1, `enabled=0`, task disabled; the user handles it
  in their own browser off-system).

## User involvement (all other work is agent-executable)

- Phase 1: ~3 min on the dev machine (watch the widget, screenshot).
- Phase 2.2: ~5 s per run when it becomes the shipped path (noVNC
  click + resume).
- Phase 2.3: one probe run on the user's Windows machine.

## Definition of done

The freenet task run completes and the PDF lands in Downloads (the
parent plan's per-service DoD). Any recipe/schema change lands only
through `validate_recipe` + the reviewed diff; the winning path and
every phase outcome are recorded against the parent plan's checklist
item 4, and that plan's forensics section is updated (the `pat`-401
reframing included).

## Risks

- Cloudflare scoring is non-deterministic per attempt: one attempt is
  inconclusive in either direction; the attempt budgets above are the
  trade-off (failed loops also cost the IP — hence Phase 0).
- The nodriver evidence is a secondary-source benchmark claim, not a
  local result — the probe is a hypothesis test, not an expectation.
- The frozen Keycloak `state` in recipe step 4 may expire; a rejected
  session means re-capturing the login URL from a fresh "Jetzt
  einloggen" click (one-line re-record, forensics note).
- The widget config (sitekey, `data-*` attributes) may change between
  now and the runs — the probe's DOM dump re-verifies it.
- xdotool page→screen coordinate mapping under Xvfb needs the browser
  window offset; verify with a test click before the widget click.

## Out of scope

- Third-party Turnstile solvers / token injection (user decision
  2026-11-22: keep everything local).
- Further identity / WebGL / UA-CH spoofing (dead per the forensics:
  tests #3, #7).
- Patchright in production (ruled out: forensics tests #4, #6).
- kabeldeutschland re-authoring (parent plan, item 5).

## Sources

- Cloudflare docs, "Challenge solve issues" (updated 2026-09): 401 on
  the PAT request is expected with fallback to the standard challenge;
  challenge loops occur for strong-bot-signal states.
- Cloudflare docs, Turnstile FAQ + community (2023–2024): PAT 401s are
  normal for most visitors (PAT not widely implemented).
- webscraper.io (2025-10-24): Cloudflare's Feb-2025 CDP
  iframe-click-coordinate check; puppeteer/playwright/patchright/
  selenium/nodriver all caught by it; bypass = xdotool / OS-level
  input.
- crawlex.io (2026-04, citing the 2026 anti-detect benchmark): state
  of CDP detection in 2026; nodriver reported as the only zero-block
  tool (secondary source).
- castle.io (2025-08): the `Runtime.enable` error-getter CDP signal is
  dead since the May-2025 V8 commits (Chrome 138+).
