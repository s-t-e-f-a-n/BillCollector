# Plan: structural training candidates + opt-in live review hold

## Context

Manual-session recipe training captures element metadata in-page
(`_CAPTURE_INSTALLER_JS` in `apps/billcollector/capture.py`) and trains a
deterministic proposal from the trace (`train_recipe` in
`apps/billcollector/trainer.py`, written at session end by
`_manual_train_proposal`, `runner.py:1273`). Two gaps:

1. The capture metadata has no element `id` and no link `href`, so the
   trainer's ladder (`_click_methods` trainer.py:241, `_fill_locator`
   trainer.py:262) can only emit `get_by_role`/`get_by_label`/`get_by_text`
   — the brittle rungs.
2. The trained proposal is never verified against the live page before the
   run ends: the recipe-editor `?proposal=` view is offline (no run, no
   socket), so candidates can't be tested.

This plan adds `id`/`href` to the capture metadata, makes the trainer emit
structural candidates first, and adds an **opt-in live review hold**: when
the trace is trainable, the session page offers a "Review proposal" action
beside "Finish session". Choosing it enters a second hold
(`pause_reason = "proposal_review"`) where each trained candidate can be
tested live via the existing `locator_test` socket action, while the display
stack and CDP attach stay alive (both live in `run_task`'s
start/`finally`, so a second hold inside `_run_manual_session` keeps them
alive for free).

## Decisions (user-confirmed)

- **D1 — Opt-in trigger.** "Finish session" keeps its meaning (ends the run,
  teardown as today). A "Review proposal" action appears on the manual
  hold's live session view, only when the in-memory trace is trainable
  (download event + capture active). If skipped, the run ends and the
  ended view's existing offline `?proposal=` link remains as post-hoc
  review.
- **D2 — Structural-first trainer ladder.**
  - click: `get_by_id` → `a[href='…']` (links only) → `get_by_role(name)`
    → `get_by_label` → `get_by_text`
  - Disambiguation rung (added 2026-12-06, post-v0.7 triage D3): when the
    captured page snapshot shows several same-role elements, the
    `get_by_role` rung expands to `get_by_role(role)` →
    `filter(has_text=<el.text or el.name>)` → `first`. The trigger is
    judged from the captured page only — the trainer is offline, so
    "ambiguous" means *at capture time*: count the same-role elements in
    the trace's pagestate scan of the captured page. If the count is > 1,
    emit the chain; the `has_text` value is the captured element's own
    text (e.g. `PDF`), which must distinguish it from the same-role
    siblings on that page. No capture change needed: `el.text`/`el.name`
    are already in `capture.py` `meta()` (lines 43–83).
  - fill: `get_by_id` → `get_by_label` → `get_by_role('textbox')`
  - Note: `filter`/`first` already validate on the C3 surface
    (`RECIPE_METHODS.md` section 2; the login locator set includes both,
    `login.py::LOCATORS`).
  - Note: this intentionally **diverges** from the paused-run picker's
    order (pagestate.py:239-263 appends id/href *after* role/text). Do not
    "fix" either surface to match the other; each keeps its own order.
- **D3 — No ntfy push** on the review hold.
- **D4 — Reuse `pause_deadline_seconds`** (default 1800) for the review
  hold; no new setting. A review-hold **timeout maps to the completed
  path** (same as resume: downloads already landed, only the optional
  verification lapsed) — *not* to the manual hold's failed mapping.

## Tasks

### 1. Control protocol v4: `review_proposal` action + `"review"` outcome

- `apps/billcollector/control.py`
  - `PROTOCOL_VERSION = 3` → `4` (line 61). The shared constant covers
    server + `ControlClient` (line 203); the version check at line 145
    rejects old frames.
  - `ControlServer.__init__`: add `self.review_requested = False` beside
    the `resume_requested`/`cancel_requested` init.
  - `handle_message` (lines 152-157): after the `cancel` branch add
    `if action == "review_proposal": self.review_requested = True; return
    ok-frame` (top-level flag like resume/cancel, not a `handlers` entry —
    it ends the hold).
- `apps/billcollector/pause.py`
  - `pause_loop` (line 331): new kwarg `candidates=None`, forwarded to
    `build_pause_context`; in the waiting loop (lines 382-399), after the
    `cancel` check: `if server.review_requested: return "review"` (no task
    status change — the run stays `waiting`; the second hold's
    `persist_pause` re-persists). Update the docstring outcome list.
  - `build_pause_context` (line 92): new kwarg `candidates=None`; when not
    None add `context["candidates"] = candidates` (additive key, like
    `locator_probe`).

### 2. Capture metadata: `id` + raw `href`

- `apps/billcollector/capture.py`, `_CAPTURE_INSTALLER_JS` `meta()`
  (lines 41-90):
  - Add `id: null, href: null` to the `m` initializer (line 43-44).
  - `try { if (el.id) { m.id = clean(el.id, 120); } } catch (e) {}`
  - `try { if (el.tagName === "A" && el.getAttribute) { const h =
    el.getAttribute("href"); if (h) { m.href = clean(h, 240); } } }
    catch (e) {}`
  - **Raw attribute, anchor-only** — exactly mirroring the pagestate scan
    JS (pagestate.py:153). Do NOT record the resolved `el.href`: CSS
    `a[href='…']` matches the attribute value, so a relative attribute must
    stay relative.
  - The offline helper `apps/helpers/BillCollectorRecordRecipe_pw.py`
    imports this JS — no copy to update; verify its console-parse passes
    the `el` dict through (additive fields).

### 3. Trace recorders: redaction + freeze + flush

- `apps/billcollector/runner.py`, `_ManualCapture`:
  - `_on_console` (line 1197): before appending, sanitize the new
    `event["el"]["href"]` with `sanitize_url` (import already present,
    line 79). Also sanitize the pre-existing raw `event["el"]["url"]`
    (today's `location.href` leak into the persisted trace) in the same
    spot — one line, same redaction discipline. `id` stays raw (DOM
    attribute, not a URL; pagestate persists ids raw too).
  - Split the trace write out of `close()` (line 1120) into an idempotent
    `flush_trace()` (`_write_trace`, line 1249, already idempotent-safe);
    `close()` calls it as today.
  - New `freeze()` (idempotent): sets a flag checked in `_on_console`,
    `_record_download`, and `pump` (line 1087) so no new trace events are
    accepted after the review decision — the flushed trace is exactly what
    the proposal trained from. (Downloads still land via the separate
    watcher/pipeline; only trace recorders freeze.)
  - New `trainable` property: `self.active` and any event with
    `type == "download"` — the same predicate `_manual_train_proposal`
    (line 1289-1292) gates on.

### 4. Trainer: structural rungs first

- `apps/billcollector/trainer.py`:
  - `_click_methods` (line 241), at the top, before the role rung:
    - `el_id = _clean_text(el.get("id"))`; if set →
      `[{"method": "get_by_id", "arguments": [{"id": el_id}]}]`
    - `href = _clean_text(el.get("href"))`; if set and
      (`tag == "a"` or `role == "link"`):
      `[{"method": "locator", "arguments": [{"selector":
      _css_attr_selector(sanitize_url(href))}]}]`
      — import `_css_attr_selector` from `.pagestate` (line 24 there; it
      handles quote/backslash escaping) and `sanitize_url` (already
      imported, line 40). Sanitize the raw attribute directly; a relative
      attribute has no scheme and passes through unchanged, which is what
      the selector needs.
  - `_fill_locator` (line 262): `get_by_id` rung first, then the existing
    label / textbox rungs.
  - Both method forms execute through the generic recipe executor
    (runner.py:1655-1728: `page.<method>(**{k: v for each arg dict})`) and
    pass `validate_method_recipe` (methods.py) — verify in task 9.

### 5. Runner: review branch in `_run_manual_session`

- `apps/billcollector/runner.py` (`_run_manual_session`, line 1309):
  - `status()` handler (line 1424): add `"trainable": capture.trainable`
    to the payload (the session page's ~2 s poll,
    `refresh_manual_status` ui/session.py:490, drives button visibility —
    no DB column needed).
  - After `outcome = pause_loop(...)` (line 1469), still inside the same
    `try` (so the finally teardown runs once, after the review hold):
    ```
    if outcome == "review":
        capture.freeze()
        capture.flush_trace()
        _manual_train_proposal(run_id, task["service"], start_url)
        candidates = _review_candidates(run_id)   # helper, below
        tick_review = lambda: ("browser_closed"
                               if proc.poll() is not None else None)
        outcome = pause_loop(ctx, "proposal_review", prompt, None, None,
                             deadline_setting="pause_deadline_seconds",
                             deadline_default=1800,
                             notify_fn=lambda db, run, task: None,
                             handlers=handlers,
                             tick=tick_review,
                             candidates=candidates)
        reviewed = True
    ```
    The shared `handlers` map already carries `screenshot`/`elements`/
    `locator_test` (added at `capture_start`) — the review hold tests
    against `capture.primary_page()` with the CDP attach still live.
  - `_review_candidates(run_id)` helper (next to `_manual_train_proposal`):
    read the trained `recipe_proposal.yaml`, parse the steps, and convert
    each locator step's method into the pause-candidate dict
    `{"step": n, "locatorType": <method>, "arguments": {k: v for each
    single-key arg dict}}` (the format `probe`/`locator_test` consume,
    locators.py:21). Skip `goto` steps. Empty list when training failed —
    the review view then shows "training failed" with Finish/Cancel only.
  - `_manual_train_proposal` (line 1273): add the idempotency guard
    `if proposal_path.exists(): return` (the late call at line 1506 must
    not retrain over a proposal the operator already reviewed; the trace
    is frozen, but the guard makes it explicit).
  - Outcome mapping (lines 1508-1520): when `reviewed`, the review-hold
    outcome replaces the manual one with remapped semantics:
    - `"resume"` → completed (as today's resume)
    - `"timeout"` → **completed** (D4; do NOT use the manual-hold
      `failed=True` mapping)
    - `"cancel"` → cancel; `"browser_closed"` → ambiguous (needs_attention)
    When not reviewed, the existing mapping is unchanged.

### 6. Session page: review button + review view

- `apps/billcollector/ui/session.py`:
  - `state_sig` (init line 1121, refresh lines 585-598): key the sig on
    `(state, run_row.get("pause_reason"))`, not the state string alone —
    otherwise the manual → `proposal_review` flip (both "waiting") never
    re-renders.
  - `render_waiting_dispatch` (line 1123): add a `proposal_review` branch
    → the new review view (manual → session view, copilot reasons →
    copilot view, as today).
  - Manual (live session) view: when the `status` poll carries
    `trainable: true`, show a "Review proposal" button beside "Finish
    session"; click sends the `review_proposal` control action (v4) and
    disables the button until the state flip re-renders.
  - Review view (new render function):
    - noVNC embed (same pattern as the manual view — the stack is alive).
    - Candidate list per step from `run.pause_context["candidates"]`
      (degraded context is expected: `ctx.page` is None, so the context
      has no screenshot/elements — the view does not use them).
    - Per candidate: radio selection (first = default) + "Test" button
      sending the existing `locator_test` action with that candidate dict;
      show `matches`/`visible` (nulls → "probe failed", the existing
      semantics).
    - "Finish run" → `resume`; "Cancel run" → `cancel`; deadline countdown
      from `pause_deadline_at`; link into the offline `?proposal=` recipe
      editor for fine-tune + save.
    - Poll: reuse the manual ~2 s poll (`refresh_manual_status`); make the
      assist-update part tolerate the review view's refs (guard missing
      refs), or a DB-only state refresh — either is fine.
  - `proposal_url` (~line 291): the `pause_reason != "manual"` condition
    already passes `proposal_review` — verify, likely no change.
- `apps/billcollector/ui/task_detail.py:344`: the pause card shows "Paused"
  + `Reason: proposal_review` for the new reason (correct as-is). Optional
  polish: label it "Review" — not required.

### 7. Changelog

- `CHANGELOG.md` Unreleased: capture `id`/`href` metadata, structural-first
  trainer ladder, opt-in `proposal_review` hold, protocol v4
  (`review_proposal`), review-hold timeout maps to completed.

### 8. Tests

- `tests/test_bc_trainer.py`: click el with `id` → `get_by_id` first (beats
  role/text); link (`tag == "a"`) with `href` → `locator` rung with
  `a[href='…']` from the *raw* attribute (relative stays relative;
  query/fragment stripped via `sanitize_url`); non-link with no href skips
  the href rung; fill el with `id` → `get_by_id` first; several same-role
  links on the captured page → `filter(has_text)` + `first` rung; unique
  role → plain role rung unchanged.
- `tests/test_bc_method_validation.py` (or the existing validation tests):
  `get_by_id` and `locator` method forms validate.
- `tests/test_bc_runner_manual.py`:
  - `_on_console` sanitizes `el.href` and `el.url`; `freeze()` stops
    console/download/pump appends; `flush_trace()` idempotent; `trainable`
    property.
  - Review flow (fake CDP pattern used by the file): manual `"review"` →
    freeze + flush + proposal trained + second `pause_loop` with reason
    `proposal_review`, `candidates` in the persisted context, no-notify,
    `pause_deadline_seconds`; review `"resume"`/`"timeout"` → completed
    mapping; review `"cancel"` → cancel; `browser_closed` during review →
    needs_attention; manual `"resume"` (skip) → no second hold, late
    training as today.
- `tests/test_bc_control.py`: v4 frames; `review_proposal` sets
  `review_requested`; v3 frames rejected.
- `tests/test_bc_pause.py`: `pause_loop` returns `"review"` on the flag;
  `candidates` kwarg lands in the context (and is absent when not passed).
- `tests/test_bc_ui_session.py`: sig re-renders on the reason flip within
  "waiting"; dispatch routes `proposal_review` to the review view; manual
  view shows the button only when `status.trainable`.

## Data flow (review path)

```
operator clicks "Review proposal"
  → ControlServer: review_requested (v4)
  → manual pause_loop returns "review"
  → capture.freeze(); capture.flush_trace(); _manual_train_proposal()
  → _review_candidates(): proposal YAML → candidate dicts
  → pause_loop("proposal_review", candidates=…) — same run row, reason +
    deadline re-persisted; socket rebound on the same path
  → session page re-renders (sig flip) to the review view
  → "Test" → locator_test → probe on capture.primary_page() (CDP live)
  → "Finish run" (resume) / cancel / timeout / browser close
  → _run_manual_session finally: watcher.stop, capture.close (re-writes the
    frozen trace), clipboard clear, kill Chrome; run_task finally stops the
    display stack; run finalized with the (remapped) outcome
```

## Failure modes / edges

- Button is stale-true: `trainable` only ever flips false→true within a
  session, so a visible button is always actionable; a failed
  `train_recipe` at hold start yields empty candidates → review view shows
  "training failed" with Finish/Cancel (run still endable).
- Browser closed during review → `browser_closed` via the review tick.
- `locator_test` against a navigated/dead page → probe nulls → "probe
  failed" (existing semantics); a failed action never kills the hold
  (control.py:161-168).
- Second `pause_loop` rebinds the same sock path after the first
  `server.close()` unlinks it; `control_sock_alive` (session.py:120) and
  the DB `control_sock` update (pause.py:378) keep working.
- Shutdown (`RunInterrupted`) during the review hold propagates through the
  same finally chain as today.
- Protocol: server and UI ship together (one codebase); a v3 frame is
  rejected with the existing "unsupported protocol version" error.

## Validation

- `pytest` (repo `pytest.ini`; `PYTHONPATH=apps` per project convention),
  at minimum: the test files listed in task 8, then the full suite.
- Manual smoke (when a display stack is available): start a manual task,
  capture a flow with a download, verify the "Review proposal" button
  appears, test a `get_by_id` and an `a[href]` candidate live, finish the
  run, and confirm the proposal file, the ended view link, and the run
  result; also the skip path (Finish session directly) and the review
  timeout path.

## Out of scope

- Paused-run picker ordering (pagestate) — unchanged, intentionally
  different from the trainer ladder.
- The offline `?proposal=` recipe-editor view — stays without Test buttons.
- New deadline setting, ntfy push, DB schema changes — all declined (D3/D4,
  D1).
- Recipe-execution fallback between candidates — the recipe keeps one
  locator per step; the review hold is for choosing, not for runtime retry.
