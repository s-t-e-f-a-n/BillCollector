# Open plans: status and move-to-completed steps (verified 2026-11-29)

> Status: EXECUTED (2026-11-29) — item 1 done: R4.1 close-out plus
> findings 1–3 housekeeping (V2.2 chunk archived, README refreshed) in
> one doc-only commit; items 2–3 remain, owned by the Turnstile plan
> (Phase 2.1) and the closing drive (Phases 4–5). Archived to
> `completed/`.

Report, not implementation. All six files in `.kilo/plans/` root are
git-tracked, tree clean, HEAD = `ff6d85d`. Per `.kilo/plans/README.md` the
move-to-completed rule is: delivered/superseded/consumed → move the file to
`completed/`, update the README table and cross-references (moved files gain
the `completed/` prefix), doc-only commit + push.

## Inventory

| Plan file | Status 2026-11-29 | Remaining | Step that moves it to `completed/` |
|---|---|---|---|
| `completed/1795368409827-manual-task-mode.md` | **90% done** — V2.1/V2.2/V2.3 DONE (runs 36/42/45+47), R2.1–R2.4 DONE (promoted `873ff5c`, mirror `4cbabc7`, v0.6 GHCR republished, NAS on `114f8a8` + green run 156), P.1–P.3 DONE (freenet pilot run 157 green, task stays manual) | **R4.1 only** | **R4.1 close-out** (plan line 981): final one-line state note → drop the plan's row from the README Active table → move file to `completed/` → commit + push (doc-only, user-confirmed) |
| `roadmap/1795365759338-freenet-turnstile-gate.md` | **Phase 1 DONE 2026-11-29** — outcome (a): Turnstile widget resolved for a real human in no-CDP Chrome on the NAS container (via pilot run 157). Next: **Phase 2.1 nodriver probe** (NAS, 2 attempts) | Phase 2 to terminal outcome: winning probe (zero-human path; the adapter is new scope) or exhaustion of 2.1/2.3/2.4 → user decision (CDP-free layer plan, or accept manual / out of scope) | **Definition of done** section (plan line 188): freenet run completes + PDF in Downloads (already met by run 157), the winning path + every phase outcome recorded against the doctor plan's checklist item 4, the doctor plan's forensics section updated (incl. the `pat`-401 reframing) — then the README rule move (the plan has no explicit housekeeping step) |
| `completed/1792819039884-recipe-doctor-implementation.md` | **4/7 green** (buhl, datev, nuernberger, winsim); 1und1 inactive (excluded from the green target, user decision 2026-11-21); **freenet: per-service DoD met by the manual pilot** (run 157 `success` + `new_documents`, 11 PDFs consumed; task stays manual); **kabeldeutschland: not started** (Option D re-authoring against vodafone.de/meinvodafone — the long pole) | kabeldeutschland green + C7 protected-login conversions (locked: scheduled with the doctor runs to reuse portal access windows) | **Wrap-up section** (plan line 558, "after all six active services are green; 1und1 inactive"): (1) commit recipe fixes + doctor prompt enhancement (dev-commits, user confirms) → (2) update Status, **move file to `completed/`**, update README. Binding condition per the close-open-plans drive Phase 5: six services **green + converted** |
| `completed/1792861675256-issue27-maintainer-commitments.md` | **C1–C6 + C8 delivered** (C6 released as v0.6 2026-11-16) | **C7 only** (F05 protected-login conversion): dashboard protected-vs-legacy label + all six active service recipes converted to the phased `login` method with real-provider validation; needs per-provider portal windows | The plan's Status section (line 266): "Plan stays Active until C7 is delivered." Executed per the **close-open-plans drive Phase 5 step 1**: update C7 Status (date, commits) → Status → all commitments delivered → **move to `completed/`** → README update |
| `completed/1795257347341-close-open-plans.md` (the Closing Drive) | **Phases 1–3 DONE 2026-11-21** (both UI plans closed; dev tip promoted to Gitea `main` + mirrored; tag v0.7 / release / NAS production deploy deferred) | **Phase 4** (portal batch: kabeldeutschland Option D + the C7 conversions for the six active services; 1und1 excluded) + **Phase 5** (close the doctor + issue-27 plans) | After Phase 5 completes: the drive's own archive step — the intro rule (line 6): "Each phase ends with an explicit archive/housekeeping step per `.kilo/plans/README.md` (move to `completed/`, update the README table and cross-references, doc-only commit + push)." The drive file itself is consumed and moves in that final pass |
| `completed/1795891079672-v2-2-vault-clipboard-assist.md` (V2.2 chunk) | **Consumed** — its chunk V2.2 is DONE (attempt 3, run 42, 2026-11-28; all three clipboard checks passed) and recorded in the master plan | none — execution finished | No execution step. The README housekeeping rule itself: move the consumed chunk file to `completed/` (it is not in the README Active table, so no table row change) |

## Cross-cutting findings

1. **Housekeeping gap (the V2.2 chunk):** `1795891079672` is consumed but
   still sits in the plans root. It cross-references the master plan
   (lines 4, 197) — the move adds the `completed/` prefix to those two
   references.
2. **R4.1 cross-reference note:** R4.1 says the README row is "the only
   cross-reference to this file — verified 2026-11-28", but the V2.2 chunk
   file (created the same day) also references the master plan. If R4.1
   moves the master plan first, the chunk's references dangle. Cleanest
   order: archive the V2.2 chunk in the same (or a preceding) doc commit as
   R4.1, fixing its two references.
3. **README is stale in two rows:** the `close-open-plans` drive (active,
   Phases 4–5 pending) has no Active-table row; the manual-task-mode row
   still says "Status 2026-11-27 … open: local integration validation, NAS
   deploy, freenet pilot, close-out" (only R4.1 remains — the row is dropped
   by R4.1 anyway); the doctor row's freenet note ("next: linuxgl
   WebGL-spoof test + manual noVNC A/B") predates the 2026-11-22 linuxgl
   rejection (test #7) and the 2026-11-29 pilot outcome (a).
4. **Completed plans** (`completed/1792862814701-…`, `1793551618380-…`,
   `1793834018138-…`, `1793836337863-…`, `1794427909584-…`,
   `1794655634347-…`) contain historical references to the open plan IDs;
   per the README rule they gain the `completed/` prefix when the
   referenced plan moves — a `grep` pass over `completed/` belongs in each
   close-out commit.

## What can happen next (ordering)

1. **R4.1** (manual-task-mode) — the only remaining executable step with no
   dependency; recommend folding in finding 1–3 housekeeping (V2.2 chunk
   archive + README refresh) into the same doc-only commit.
2. **Turnstile Phase 2.1** (nodriver probe, NAS) — next step of Track 1;
   consumes challenge budget (probe hygiene: ≤2–3 attempts/session).
3. **Portal windows** (drive Phase 4: kabeldeutschland re-authoring + the C7
   conversions for the six active services, 1und1 excluded) → **Phase 5**
   closes the doctor plan, the issue-27 plan, and the drive itself in one
   housekeeping pass.

## Out of scope

- No execution of any close-out step in this session (plan-mode report only).
- The deferred release cycle (tag v0.7 / release notes / NAS production
  deploy of the UI work) — deploy-skill gates, user decision.
- The optional deferred freenet capture re-run (generate the `wait_user`
  proposal) — its own session, only valuable if freenet later switches to
  auto (Turnstile Phase 2 outcome).
