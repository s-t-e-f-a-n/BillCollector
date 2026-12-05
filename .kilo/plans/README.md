# Kilo plan files

Layout (since 2026-10-11):

- **Root** (this directory): active plans — current execution plans and open
  references.
- **`completed/`**: delivered, done, superseded, or consumed plans — retained for
  the record, not for execution.

Rule: when a plan is fully delivered (or superseded/consumed), move it to
`completed/` and update its cross-references. References use `.kilo/plans/...`
paths, so a moved file gains the `completed/` prefix.

## Active

| File | Role |
|---|---|
| `1795365759338-freenet-turnstile-gate.md` | Track 1 of the two-fold strategy: pass freenet's Cloudflare Turnstile gate with zero humans (local only) — reframes the forensics failure model (`pat` 401 is expected fallback, not the failure; the loop is a strong-bot-signal state), ordered phases: cooldown + profile wipe → no-CDP manual Chrome test → nodriver / `wait_user` / Windows / Firefox probes. Supersedes the next-session procedure in the recipe-doctor plan's Turnstile forensics section (the doctor plan archived 2026-12-03 to `completed/`) |
| `1796429545168-recipe-repair-locator-validation.md` | Make recipe-repair candidates verifiable after the nuernberger incident (2026-12-04): protocol v3 `locator_test` (live candidate resolution while paused), a `locator_probe` of the failing locator in every `step_failed` pause context, structural candidates (`get_by_id`, `a[href=…]`) in the scan, Copilot element locators visible + copyable, staleness/liveness notice in the failure panel, and the manual nuernberger step-7 href-locator mitigation |
| `1796416554661-version-chip-git-tag.md` | v0.7 cycle: replace the hardcoded `0.1.0` with the build-time git state in the UI version chip (R1–R8 rules locked 2026-12-04), plus the missing manual-task-mode CHANGELOG bullet |

All other plans are archived: the closing drive (Phases 1–5 done 2026-12-03 —
4.2 kabeldeutschland + 4.1 buhl converted to the phased `login` method,
runs 57/58 + 59/60; datev/nuernberger/winsim stay legacy per user decision
2026-12-03), its remainder execution plan, the recipe-doctor plan, the
issue-27 commitments plan (all C1–C8 delivered), and the closeout-status
plan — see `completed/`.

