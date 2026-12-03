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

All other plans are archived: the closing drive (Phases 1–5 done 2026-12-03 —
4.2 kabeldeutschland + 4.1 buhl converted to the phased `login` method,
runs 57/58 + 59/60; datev/nuernberger/winsim stay legacy per user decision
2026-12-03), its remainder execution plan, the recipe-doctor plan, the
issue-27 commitments plan (all C1–C8 delivered), and the closeout-status
plan — see `completed/`.

