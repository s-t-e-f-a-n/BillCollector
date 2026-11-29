# Manual task mode — V2.2: vault clipboard assist (local integration, scenario 2)

> Status: CONSUMED (2026-11-29) — chunk V2.2 delivered (attempt 3, run 42,
> 2026-11-28; all three clipboard checks passed, recorded in the master
> plan); archived to `completed/` with the master plan's R4.1 close-out.

**Chunk protocol:** this is one chunk of
`.kilo/plans/completed/1795368409827-manual-task-mode.md` (Open steps →
V2.2; V2.1 DONE, run 36 green). One chunk per session: execute exactly
this plan and stop — never start V2.3 in the same session. Context
discipline: targeted state queries only (sqlite3 one-liner, `ls`,
`xclip -o`, `git log -1`); never dump the daemon log or a runfile in
full.

**Nature:** integration/verification chunk on the dev machine (display
shim + mock portal + the dev Vaultwarden). No code changes are expected.
Guardrail: if anything reveals a defect that needs a code change, STOP and
report — the fix is a separate dev-commits cycle, not part of this chunk.

## Verified state (planning session 2026-11-28, read-only)

- Dev tree clean; HEAD = origin/dev = dc9234c. The xclip clipboard defect
  from V2.1 is fixed in-tree: `acfc8fd` (non-waiting xclip start) +
  follow-up `35295d2`/`fbfd69e` (liveness probed with signal-0, not
  `poll()`). `_x11_clipboard` (runner.py:549) starts xclip non-waiting,
  leaves the selection owner running until the run teardown's display-stack
  reap; a short early-exit poll keeps the dead-display error path.
- `_manual_clipboard_value` (runner.py:602): `username`/`password` come
  from the session-start preflight cache (fixed for the whole session —
  locked decision 5); `otp` triggers a fresh `vault.get_totp` at click time
  (30 s validity).
- The assist card (`render_manual_waiting`, ui/session.py:782; dispatch at
  ui/session.py:1050) renders **only in the waiting view of a manual
  run**. The ended view has no assist card and no noVNC (the display stack
  is reaped with the run) — by design. This explains the 2026-11-28
  "no assist card on the novnc page" observation on the ended run 36 page;
  the card will appear once the V2.2 session is in its waiting state.
- Vault preflight requires **exactly one** item named
  `testmanual user1` (case-sensitive, one space; vault.py:175-178 —
  `Expected one exact vault item match` otherwise).
- apps/.env: `BW_API_URL=http://solg.fritz.box:8087` (the dev vault is the
  NAS Vaultwarden).
- Mock portal (tests/scenarios.py, tests/mock_portal/app.py): the site is
  served under **`/happy/`**; user1 = user `user1`, password
  `user1-pass`; TOTP secret `ITMSBTU3L2H7CAOQWNRNCZIFDY`; the mock also
  accepts the static OTP `123456`; `totp_candidates` (app.py:40) is RFC
  6238, SHA-1, 30 s period, ±1 window; `/health` → `{"ok": true}`.
- Login quirk (V2.1 finding): the mock login requires **every** field —
  User ID, E-mail address, the alias field (placeholder "e.g.
  myusername"), and both password boxes all filled.
- The `testmanual`/`user1` manual task exists from V2.1; its start URL is
  a fallback only — the vault item's URI wins over `task.start_url`
  (runner.py:1183-1187).

## Status (attempt 1, 2026-11-28)

Attempt 1 (run 40): Phase 0/1 done; Phase 3 step 9 (username) PASS
(clipboard exactly `user1`); step 10 (password) FAIL — the runner wedged
after the username action (defect: `_x11_proc_gone` liveness misjudged
the live reparented xclip as dead; the error path's blocking
`stderr.read()` blocked the main thread, so the control socket stopped
answering; the session-end clear re-wedged the teardown at the same
read). Run 40 finalized `interrupted`. Per the guardrail the session
stopped; the fix is a separate dev-commits cycle.

**FIXED in-tree (2026-11-28):** `_x11_clipboard` now verifies by
clipboard read-back (`xclip -o` == value) instead of the owner process's
state, and reads stderr non-blocking with a `select` timeout (error path
+ session-end clear can no longer wedge the runner). Attempt 2 resumes
at Phase 2 (fresh run; the mock portal + daemon were still up and
reusable, or redo Phase 0). Steps 9-13 unchanged.

## Status (attempt 2, 2026-11-28)

Attempt 2 (run 41, display `:100`): Phase 0 re-run (mock portal + daemon
were down across the session boundary — restarted; git clean, HEAD =
origin/dev = aca66a52, the xclip read-back fix in-tree). Phase 1 done
(vault item `testmanual user1` created + unlocked). Phase 2 done (session
live, assist card `Credentials: available`). **DEFECT at Phase 3 step 12
(TOTP):** the X11 CLIPBOARD holds the raw Vaultwarden TOTP API body
`{"success":true,"data":{"object":"string","data":"019853"}}`, not the
6-digit code — the manual clipboard `otp` handler
(`_manual_clipboard_value`, runner.py:681-687) returns `get_totp(...)`'s
raw `.text` without extracting `data.data` (the auto path runner.py:242-252
and `fetch_credentials` vault.py:194 both extract it;
`get_json_property_value` is already imported, runner.py:83). The TOTP
check and the OTP-page login cannot pass. Username/password are correct by
inspection (preflight cache) but were not clipboard-verified — the X11
CLIPBOARD is single-slot, so clicking all three in sequence left only the
(corrupt) TOTP. Per the guardrail the session STOPPED; the fix is a
separate dev-commits cycle.

**FIXED in-tree (2026-11-28):** `_manual_clipboard_value` now extracts
the 6-digit code from the TOTP endpoint's response body via
`get_json_property_value(totp, "data_data")` — the same extraction as the
auto path (`_fresh_otp`) and `fetch_credentials` — instead of writing the
raw Vaultwarden body to the X11 CLIPBOARD; a body without a `data.data`
code raises the same clean "no TOTP entry" error. Tests: the TOTP mocks
return the realistic JSON bodies, and a new case covers the code-less
body. Full suite green (1032 passed, 10 skipped, 142 subtests). Attempt 3
resumes at Phase 3 of a fresh run (steps 9-13: not all three clipboard
checks were verified in attempt 2).

## Phase 0 — setup (agent)

1. `git status --short` (empty) + `git rev-parse HEAD origin/dev` (equal,
   dc9234c).
2. Mock portal (background, repo root): `apps/.venv/bin/python -m
   tests.mock_portal` (default 127.0.0.1:8787); `curl -s
   http://127.0.0.1:8787/health` → `{"ok": true}`.
3. Daemon (background, repo root): `PYTHONPATH=apps
   apps/.venv/bin/python -m billcollector serve --port 18766`.
4. Task row: `sqlite3 apps/db/bc.db "SELECT id, service, user, mode,
   start_url, enabled FROM Task WHERE service='testmanual';"` → mode
   `manual`; if `start_url` ≠ `http://127.0.0.1:8787/happy/`, fix it in
   the task dialog (fallback only — the vault URI wins).

## Phase 1 — one-time vault setup (user, dev Vaultwarden)

5. New login item:
   - Name `testmanual user1`
   - Username `user1`
   - Password `user1-pass`
   - TOTP `ITMSBTU3L2H7CAOQWNRNCZIFDY`
   - URI `http://127.0.0.1:8787/happy/`

   The vault must be **unlocked** (the preflight needs the unlocked
   template). No other item may carry the name `testmanual user1`.

## Phase 2 — session start

6. Web UI (127.0.0.1:18766) → `testmanual`/`user1` → **Run now**.
7. When the row shows "Session" (waiting): `sqlite3 apps/db/bc.db "SELECT
   id, display, novnc_port FROM Run WHERE task_id=(SELECT id FROM Task
   WHERE service='testmanual') ORDER BY id DESC LIMIT 1;"` → remember
   `<run_id>` and `<display>`.
8. Open the session page (the "Open session" link on `/tasks/<task_id>`,
   or directly `/runs/<run_id>`). The assist card must read
   `Downloads: 0 · Capture: off · Credentials: available` with all three
   buttons (Username / Password / TOTP) enabled. If it reads
   `Credentials: unavailable`: read the daemon log for the preflight
   reason (unreachable / locked / no exact match), fix the vault item,
   Cancel → Run now (a fresh session re-runs the preflight — locked
   decision 5).

## Phase 3 — clipboard checks

The user clicks a button on the assist card; the agent verifies the X11
CLIPBOARD on the session's display — `DISPLAY=:<display> xclip -o
-selection clipboard` (`:display` works from the dev shell — the Xvfb
loopback TCP transport). Paste = click the target input in noVNC, then
Ctrl+V (the keystroke is relayed into the X session; Chrome reads the X
CLIPBOARD — the operator's browser clipboard is never involved, locked
decision 5).

9. **Username:** user clicks **Username** → agent: the clipboard is
   exactly `user1`. Then the user pastes it into the login form's "User
   ID", "E-mail address", and the alias field.
10. **Password:** user clicks **Password** → agent verifies **without
    printing the value**: `DISPLAY=:<display> xclip -o -selection
    clipboard | sha256sum` equals `printf 'user1-pass' | sha256sum`
    (10 chars, no trailing newline). The user pastes into both password
    inputs.
11. The user submits the login → the OTP page.
12. **TOTP:** user clicks **TOTP** → agent: the clipboard equals the TOTP
    computed from the secret at that moment (single line, mirrors
    tests/mock_portal/app.py:40-56):

    `apps/.venv/bin/python -c "import base64,hmac,hashlib,struct,time; s='ITMSBTU3L2H7CAOQWNRNCZIFDY'; k=base64.b32decode(s+'='*((8-len(s))%8)); t=int(time.time()//30); d=hmac.new(k,struct.pack('>Q',t),hashlib.sha1).digest(); o=d[-1]&15; print('%06d' % ((struct.unpack('>I',d[o:o+4])[0] & 0x7FFFFFFF) % 10**6))"`

    The user pastes it into the OTP field → submit → the dashboard.
13. **TOTP fresh per click:** wait until the 30 s window rolls over (the
    agent compares `int(time.time()//30)` before/after), the user clicks
    **TOTP** again → agent: the clipboard equals the freshly computed TOTP
    and differs from the first value.

## Phase 4 — download + finish

14. User (noVNC): dashboard → "Invoices" → the "Invoice" link of the first
    row ("Invoice dated 2026-07-01") → the download completes; the assist
    card flips to `Downloads: 1`.
15. The user clicks **Finish session**.

## Phase 5 — agent verification (targeted only)

16. `sqlite3 apps/db/bc.db "SELECT id, result, collection_outcome FROM Run
    WHERE id=<run_id>;"` → `success` + `new_documents`.
17. `sqlite3 apps/db/bc.db "SELECT filename, duplicate_of_id FROM Download
    WHERE run_id=<run_id>;"` → `invoice_happy_user1_1.pdf`,
    non-duplicate; the file exists in `apps/data/runs/<run_id>/downloads/`
    and is consumed into `apps/Downloads/`.
18. Capture was never started in this chunk:
    `apps/data/runs/<run_id>/capture_trace.json` is the
    `captured: false` stub (by design; the V2.1 note).

**Exit:** all three clipboard checks pass (username exact match, password
hash match, TOTP match + freshness) and the run is green.

## On completion

- Mark chunk V2.2 DONE in the master plan
  (`.kilo/plans/completed/1795368409827-manual-task-mode.md`) with a
  one-line outcome (evidence: run id + the three check results).
- Commit the plan-doc update per the dev-commits skill (doc-only,
  user-confirmed); this execution plan file is a versioned plan artifact
  and commits with it (or as its own doc-only item).
- Stop. V2.3 (end-to-end training) is the next session's chunk.
