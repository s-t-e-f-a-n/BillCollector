# Collection baseline and staleness

BillCollector can compare a completed incremental collection with the last accepted inventory baseline. This is a non-fatal reliability signal for new entries, markup redesign, and an over-long interval without a new document. It does not change existing Run results, `HEALTHY_OUTCOMES`, or process exit codes. The contract extends the collection-outcome behavior in [issue #24](https://github.com/s-t-e-f-a-n/BillCollector/issues/24) and the incremental all-known behavior in [issue #50](https://github.com/s-t-e-f-a-n/BillCollector/issues/50).

## Scope and evidence

Evidence is captured once after a successful initial inventory and before dispatch for these daemon actions only:

- `download_all`
- `download_filtered_rows`
- `download_dialog_rows`

Legacy batch, replacement-calendar, bourse-direct, bind-invoice-keys, and pager call sites are unchanged. Shared helpers use optional callbacks, so excluded callers retain their previous behavior.

Each snapshot contains:

- **Candidate count:** visible offered rows or links, including items already known to the task.
- **DOM fingerprint:** SHA-256 over deterministic tag name, parent tag, same-tag sibling position, sorted class tokens, and direct-child tag sequence. IDs, text, URLs, and dynamic attributes are excluded.
- **Row-list digest:** the first 20 offered labels in offered order, normalized with Unicode NFC and whitespace collapsing, then sorted before SHA-256. Sorting makes order-only changes a Phase 2 concern; top-N membership or label changes are Phase 1 drift.

Raw labels and element structures remain internal to evidence capture. Run rows store counts and hashes, not portal label text. If structural readback is unsupported, the snapshot is explicitly marked `supported: false` and is not evaluated.

## Storage

Task rows gain `last_new_doc_at`, `last_candidate_count`, `last_dom_fingerprint`, `row_list_digest`, and nullable `stale_after_days` (default 40). Run rows gain `baseline_evidence_json` and `warnings_json`. A `BaselineEvent` row records each acceptance with its task, run, warning, and timestamp. Migrations are guarded and idempotent.

`baseline_evidence_json` contains the snapshots and an `evaluated` flag. Exactly one eligible snapshot is required for evaluation:

- No eligible action produces neutral `no_bounded_collection`.
- Multiple eligible actions produce neutral `multiple_bounded_actions`; BillCollector never silently chooses the last one.
- Unsupported structural readback produces neutral `unsupported_evidence`.

Neutral states display **baseline not evaluated**, emit no warning, and advance no baseline fields.

## Evaluation

A genuine new document advances `last_new_doc_at` independently. A completely clean new-document run also initializes or advances the other baseline fields.

A single-snapshot `duplicates_only` run is evaluated against the stored references:

| Warning | Condition | Reference required |
|---|---|---|
| `drift_warning` | Candidate count increased OR row-list digest changed | Candidate count or row-list digest, respectively |
| `redesign_warning` | DOM fingerprint changed | DOM fingerprint |
| `stale` | Age is strictly greater than `stale_after_days` | `last_new_doc_at` and an enabled threshold |

Exactly at the threshold is still fresh. `stale_after_days` 0 or NULL disables only staleness; drift and redesign checks continue. A missing individual reference disables only its associated check, which supports migrated tasks and aspect-specific acceptance.

Warning runs store current evidence but advance no baseline field. The same warning repeats until the state reverts or is accepted. A transient return to the stored reference clears the warning without an acceptance event. Other outcomes and neutral snapshot counts do not evaluate drift, apart from the independent genuine-new-document timestamp rule.

## Acceptance

Only the latest active warning can be accepted, and only after confirmation. Acceptance is transactional and revalidates the task, run, latest-run position, active warning, and single evaluated snapshot while holding the database lock.

| Accepted warning | Fields advanced from the accepted Run |
|---|---|
| `drift_warning` | `last_candidate_count` and `row_list_digest` |
| `redesign_warning` | `last_dom_fingerprint` |
| `stale` | `last_new_doc_at` set to the acceptance timestamp |

Every other baseline field and every other warning remains unchanged. Acceptance removes the accepted warning from the current Run and inserts one `BaselineEvent`. Stale acceptance explicitly re-arms the clock; it is not evidence that a document arrived. The next change is evaluated against the new reference and flags again. Stale runs, task/run mismatches, inactive warnings, and missing single-snapshot evidence are rejected without changes.

## Dashboard and settings

Task rows and run history show ordinary `duplicates_only` in green, `drift_warning` and `redesign_warning` in yellow, `stale` in yellow-red, and neutral **baseline not evaluated** in gray. Multiple warnings retain every name while the highest-severity state drives the color. Only the latest active warning offers **Accept**; older history is read-only.

Task create/edit provides **Stale after days**: default 40, blank = NULL, 0 = disabled, and non-negative integers only. Baseline events are listed on the task-detail page with their run, warning, and timestamp.
