# Bourse Direct engine boundary

This boundary implements the [issue #51 agreement](https://github.com/s-t-e-f-a-n/BillCollector/issues/51#issuecomment-6560326064).
It does not contain or qualify a provider collector. The recipes project owns
the portal selectors, HTML parser and source identity proofs.

## Install the candidate

Install the reviewed catalog Python file as
`apps/recipes_playwright/bourse_direct_adapter.py`, next to the recipes.
`config.RECIPE_DIR` is the fixed installation directory. YAML cannot select a
module, path, entry point or another provider. There is no plugin discovery or
registration API. This is trusted application code. Review it with its recipe;
the capabilities below are an integration interface, not a Python sandbox.
Do not install untrusted Python through the recipe editor.
The file must be owned by the runtime user and must not be group- or
world-writable. A normal `0644` file passes this check. The image build removes
group/world write bits from the installed adapter file.

The file declares a literal `CHAINS` dictionary and `collect(api, options)`:

```python
CHAINS = {
    'calendar_html': [
        {'method': 'frame_locator', 'arguments': [{'selector': 'iframe#calendar'}]},
        {'method': 'locator', 'arguments': [{'selector': 'body'}]},
        {'method': 'inner_html'},
    ],
    'select_account': [
        {'method': 'frame_locator', 'arguments': [{'selector': 'iframe#calendar'}]},
        {'method': 'locator', 'arguments': [{'selector': 'select#nc'}]},
        {'method': 'select_option', 'arguments': [{'value': 'synthetic'}]},
    ],
}

def collect(api, options):
    # Implement the provider checks described below in the recipes project.
    raise NotImplementedError('A qualified provider adapter is required')
```

These selectors are examples, not portal evidence. The Python module may use
standard-library parsers. Keep Playwright access in its declared chains and the
engine's authenticated read methods. Do not import another browser, collector,
vault client or variable engine. Do not hide collection in injected JavaScript.

Load, save and run start parse the literal declaration without importing or
executing the module. Every chain passes the installed Playwright C3 signature
and argument gate. Reserved engine actions are prohibited inside adapter chains.
The engine also validates its authenticated-request chain. Run start freezes the
source and manifest before display, vault or browser access. A concurrent catalog
change cannot replace the code of an admitted run.

## Recipe

Use one service and one task for one account. Before collection, navigate through
ordinary C3 methods and execute one native `login` block. Follow
[SAFE_LOGIN.md](SAFE_LOGIN.md) for stored sessions, password submission and optional
fresh TOTP phases. Its final success locator must prove the authenticated session.
The adapter receives no credential resolver, vault client, task database or login
callback. Request pacing is exposed only as an engine-owned callable; clock selection
and storage remain outside the adapter. The runner admits collection only after the
native login proof succeeds.

Add this standalone top-level step after that login block:

```yaml
- step: 3
  notice_identity:
    query_parameters: [nc, type, year, month, day]
  methods:
    - method: bourse_direct
      arguments:
        - account_type: PEA
          max_months: 120
          max_items: 200
          timeout_ms: 7200000
```

The fixed identity fields `nc`, `type`, `year`, `month`, and `day` belong to the
engine contract. They are provider-specific and hard-coded in the engine.
Changing these fields requires an engine change and upstream agreement; a
recipe-only change cannot redefine them. See the accepted
[issue #59 boundary](https://github.com/s-t-e-f-a-n/BillCollector/issues/59#issuecomment-6644532027).

The exact options are required. `account_type` is `PEA` or `PEA-PME`.
Bounds are positive integers: at most 120 months, 200 offered items and
7,200,000 milliseconds. No locator prefix, graceful mode, nesting or second
collection is allowed. The historical locator -> `bourse_direct` YAML must be
replaced. No invocation options are introduced. The separate native login block
must include each pacing wait in its submit budget; the shipped recipe allows
70,000 ms per login phase, and a shorter budget can expire before dispatch.

Add `collect_statements: true` to collect monthly statements in the same task
and session. Omit the option or set it to `false` for notices only. The catalog
file must declare a single literal `SUPPORTS_STATEMENTS = True` to admit the
opt-in during preflight. The statement identity fields are fixed in the engine
as `nc`, `type`, and `dt`. Use the date in the offered document link. See the
[monthly-statement agreement](https://github.com/s-t-e-f-a-n/BillCollector/issues/51#issuecomment-7569458334).

## Acquisition interface

| Member | Contract |
| --- | --- |
| `api.dates` | Native immutable `DateContext`: `date_from` and `today`, fixed at run start. |
| `api.months` | Descending `(year, month)` tuples for every complete month intersecting the inclusive date window. Rejects an insufficient month budget before adapter execution. |
| `api.call(name, *, paced=False, **arguments)` | Execute a declared Page-rooted chain. Optional keyword arguments replace the final method's arguments. Validate the resulting chain with C3 before dispatch. `paced=True` waits for the shared document slot immediately before the final method dispatch and then rechecks the deadline. No variable expansion occurs here. Return data only, never a raw browser object. |
| `api.remaining_ms()` | Remaining total acquisition deadline. Raises after expiry. All engine calls check it. Playwright calls with a timeout parameter receive a positive timeout capped to this deadline. |
| `api.offered(count)` | Count all offered notice items before reading that month, including repeats. Reject a combined total above `max_items`. An empty month counts zero and still requires source proof. |
| `api.offered(count, statements=True)` | Report the verified statement period inventory once when statement collection is enabled, even when it is empty. Charge the count against the same offered-item limit. |
| `api.read(url, *, pdf=False, paced=None)` | Read unchanged bytes through the current authenticated context. Require the entry page's origin, no redirects, exact response URL, HTTP 200 and 1 byte..20 MiB. Dispose each response. Total reads, including originals, are at most `2 * max_items`. PDF reads always wait for the document slot; HTML waits only when `paced=True`, so notice HTML remains unpaced. |
| `api.save_original(url, filename)` | Read the offered PDF through the same transport. Require `%PDF-` and a plain `.pdf` basename. Pass unchanged bytes and source URL to native `track_download`, with the step's notice identity. Save at most the counted offered items. |
| `api.submit_statement_period(chain, url, account=…, period=…)` | Execute a declared `frame_locator → locator → select_option` chain for one offered period. Wait for the shared document slot immediately before `Fetch.enable` and the no-replay marker. The native browser submits exactly one matching form POST from the authenticated frame. Require the exact same-origin action URL, form fields `nc` and `RlvCombo`, HTTP 200 without redirects, and 1 byte..20 MiB within the acquisition deadline. Return the response bytes. |
| `api.save_statement(url, filename)` | Save an offered original from the verified statement inventory using the same read and publication limits and the fixed statement identity. |

The module must not retain a browser object or implement blocking work outside
these calls. The time budget is enforced at capability boundaries, not by a
Python process sandbox. Calls that return API objects must end in a data read.
Use `read` and `save_original` for source documents so their transport and bounds
apply. Do not fetch originals through a browser chain or a separate HTTP client.

Before each month, prove the offered account and month. Keep PEA and PEA-PME
distinct. Follow offered controls. Prove an explicit empty listing. Reject
ambiguous identity or source drift. Count every offered item. Follow notice HTML
to its unique offered `Format PDF` URL and verify account, type and date before
`save_original`. Read every original before notice-revision comparison. Do not
use a daily source key to skip corrections.

For statements, prove the account mapping by the selected account label.
Declare C3 chains that prove the form, selected account and offered inventory
before using the submission method. Pass the exact browser action URL.
Prove the account, expected period and offered document in the returned HTML.
Each period may submit at most once. Leave the statement PDF URL and parsing
in the adapter. Notices and statements share the offered-item, deadline and
authenticated read budgets. A period submission has its own cap inside that
shared offered-item limit.

The step runs once automatically. A failure enters the existing runner pause;
an operator resume is an explicit new attempt after inspection. Errors contain
no provider values. No new pending state or receipts are added. Native Run
results remain unchanged, including failure for a completed empty run. Native
at-least-once delivery and `task_id:sha256` keys remain unchanged. Full and
incremental invocations use the same task, recipe and history. This adapter
always reads each offered original before revision comparison. It does not use
`download_all` incremental source keys to skip a notice or its corrections.
The existing `download_all` options `incremental` and `unpack: pdf` keep their
upstream behavior. They are not adapter options. The adapter accepts original
PDFs only; it does not unwrap ZIP transports.

## Request pacing (issue #80)

Pacing exists only when the runner prepared a Bourse Direct candidate. Other
recipes, stored-session proof, verify-only resume, notice HTML and calendar
navigation do not call it. Intervals are installation-wide, independent login
and document clocks, read from Settings/environment at each dispatch; they are
not adapter invocation options. See [configuration](CONFIGURATION.md#bourse-direct-request-pacing-issue-80)
for keys, floors and legacy cutover.

| Dispatch | Clock and boundary |
| --- | --- |
| Native candidate login submit | Login slot after the existing attempt reservation and immediately before submit. The submit, pacing wait and following proof share one deadline. |
| Explicit login retry submit | The same login clock after preparation and hash checkpoints, immediately before the submit executor. Verify-only and an already-proven session bypass it. |
| `read(..., pdf=True)` / `save_original` / `save_statement` | Document slot immediately before the authenticated request. PDF pacing is automatic. |
| `read(..., paced=True)` | Document slot for statement HTML. Ordinary notice HTML omits the flag and remains unpaced. |
| `call(..., paced=True)` | Document slot immediately before the chain's final method dispatch; statement account submission uses this form. |
| `submit_statement_period(...)` | Document slot immediately before `Fetch.enable`, the no-replay marker, selection and navigation. Expiry leaves the period unmarked and sends no form POST. |

A missing row initializes a conservative full-interval wait. Short `BEGIN
IMMEDIATE` compare-and-swap transactions commit reservation slots; sleeping is
outside the transaction and every wakeup re-reads the row. Timestamps are
captured inside the write transaction and never move backwards. Losers re-read
instead of dispatching together. Each caller rechecks its remaining deadline
after waiting and immediately before dispatch, so expiry means zero dispatch.
Reservation slots are separated by the configured interval; scheduling may
delay a dispatch but never intentionally moves it before its slot.

These are engine guarantees, not real-portal qualification. The recipes project
must still prove the actual provider's request inventory and minimum intervals
on the exact engine commit.

## Isolated engine proof

Install `apps/requirements.txt` and pytest in an isolated environment. From the
checkout root, use the browser cache that matches Playwright 1.63.0:

```sh
PLAYWRIGHT_BROWSERS_PATH=/path/to/browser-cache \
BC_BROWSER_DIR=/path/to/browser-cache \
<isolated-python> -m pytest tests/test_bc_bourse_direct_boundary.py \
  tests/test_bc_pacing.py tests/test_bc_ui_settings.py \
  tests/test_bc_method_validation.py tests/test_notice_identity.py \
  tests/test_bc_login.py tests/test_bc_login_recovery.py \
  tests/test_bc_calendar.py tests/test_bc_collection.py \
  tests/test_bc_runner.py tests/test_bc_incremental.py tests/test_bc_archives.py -q
```

The boundary suite installs a synthetic catalog file in a temporary directory.
It proves all C3 gates, rejection before resources, no preflight execution,
frozen source, the actual adapter dispatch, native session proof, authenticated
original reads, unchanged stored bytes, regenerated repeats, material corrections,
source drift, empty proof, bounds and single automatic execution. The pacing
suite adds fake-clock first-wait/early-wake/deadline cases, exact concurrent
reservation-slot spacing, timestamp capture after lock acquisition, configuration
precedence and floors, idempotent legacy-file seeds, candidate bypass, native and
retry submit ordering, zero-dispatch deadlines, and all-or-nothing Settings saves.
Existing suites cover native password/TOTP, dates, collection and notice compatibility.
The native-runner scenarios also check persisted Run outcomes, delivery keys,
and a second run combining adapter reads with incremental ZIP extraction.
The adapter rereads originals while `download_all` skips its known ZIP key.
No provider login, vault, production or private original is used. The recipes
project must still qualify its actual provider file and YAML on this exact
engine commit. The retained negative probe remains a historical-baseline proof.

Recovery: revert this focused engine commit and remove this action from any
unpublished recipe candidate. The additive `ProviderRequestClock` table and
official pacing Settings keys may remain unused; legacy JSON files are never
modified. No live-state repair is needed. Removing clock rows restores the
conservative full-interval first wait.
