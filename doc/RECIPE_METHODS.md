# Recipe method contract

The supported method surface of the daemon recipe runner. This is the
contract that recipe validation hardening (finding F08 of the product
audit, issue #27) implements against: validation must reject unknown
methods, invalid argument names/types and unsupported variables before
vault or browser access, without rejecting intentionally supported
Playwright calls.

Evidence: the dispatch loop in `apps/billcollector/runner.py`
(`_process_step`), the reserved-method handlers in `runner.py` and
`apps/billcollector/login.py`, the bounded collection actions in
`apps/billcollector/collection.py`, `apps/billcollector/dialog_rows.py`, and
`apps/billcollector/documents.py`, the schema
`apps/recipes_playwright/recipe-pw-schema.yaml`, and the shipped recipes
in `apps/recipes_playwright/`.

## 1. Document and step shape

The recipe document is validated by `apps/recipes_playwright/recipe-pw-
schema.yaml` (jsonschema, Draft 7):

```yaml
services:
  - serviceName: <string, required>     # one service per task recipe
    description: <string, optional>
    steps: [<step>, ...]                # required, executed in step-number order
```

A step:

```yaml
- step: <integer, required>             # ordering key (steps sort by it)
  description: <string, optional>       # shown in logs, pause prompts, UI
  graceful: <boolean, optional>         # true: failure is recorded, run continues
  methods: [<method entry>, ...]        # the executed method chain
  steps: [<nested step>, ...]           # only under expect_download and in login preparation
  submit: <step>                        # login only
  phases: [<phase>, ...]                # login only
```

A method entry:

```yaml
- method: <string, required>            # a Playwright method name or a reserved name
  arguments: [{<key>: <value>}, ...]    # optional; list of single-key dicts
```

Argument value types (schema): string, boolean, number, object, null.
The `arguments` list is the recipe's uniform argument form: each element
is one key/value pair. At execution the runner merges the elements into
keyword arguments (when every element is a dict) or passes them
positionally (otherwise); the merged kwargs are what the Playwright
method receives.

## 2. Dispatch model (the Playwright surface)

The runner walks a step's `methods` in order. The chain starts on the
`Page`; each method is resolved by attribute lookup on the current chain
object (`getattr(previous_result, method_name)`):

- a callable is invoked with the processed arguments; if it returns a
  value the chain continues on that value (e.g. a locator), otherwise on
  the same object;
- a non-callable attribute is read as a property (no arguments allowed).

The supported Playwright surface is **closed** (R1 safety contract,
`apps/billcollector/recipe_safety.py`): deny-by-default. A non-reserved
method a recipe names must be in the allowlist below; everything else
(`evaluate`, `route`, `keyboard`, `mouse`, `request`, `drag_to`,
`dblclick`, `tap`, `hover`, `dispatch_event`, `set_checked`, `check`,
`uncheck`, `type`, `screenshot`, `video`,
`wait_for_selector`, `set_viewport`, ...) is rejected. The chain still
starts on a `Page` and moves onto the type a chain call returns
(`Locator`, `Frame`, `FrameLocator`, `ElementHandle`) - a locator chain
such as `get_by_role` -> `first` -> `filter` -> `get_by_label` ->
`click` is valid, as is the shipped test recipe's `locator` ->
`content_frame` -> `get_by_label` -> `click`, which moves the chain onto
a `Frame` - but only the allowlisted names of those types are
reachable. The allowlist is name-based and does not derive from the
installed package: a Playwright version bump does not auto-expand the
surface; expanding the contract is an explicit change (section 6). This
is the deliberate inversion of the former open surface (the public API
of the pinned `playwright==1.63.0`), where an `Any`-returning call such
as `evaluate` re-opened the whole sync API.

### The non-reserved allowlist

| Group | Methods |
|---|---|
| Locators | `locator`, `get_by_role`, `get_by_label`, `get_by_text`, `get_by_title`, `get_by_placeholder`, `get_by_test_id`, `get_by_id` (single string `id` argument; most stable rung, emitted first by the trainer) |
| Chain-continuing | `first`, `last`, `nth`, `filter`, `get`, `content_frame`, `frame_locator` (a step's `methods:` list may chain a disambiguation rung such as `get_by_role` -> `filter(has_text=...)` -> `first`, as emitted by the trainer) |
| Read-only | `count`, `is_visible`, `inner_text`, `text_content`, `get_attribute`, `input_value` |
| Actions | `click`, `fill`, `press` (the `press` key is restricted to `Enter`, `Tab` and exact `{{OTP}}`), `select_option` (one dropdown entry by its visible `label`, plus an optional `timeout`; `value`, `index`, `element`, `force` and `no_wait_after` are refused, and the label is scanned by the control-word blocklist) |
| Page-level | `goto`, `close` |

`select_option` returns the selected values and ends the chain. It is allowed in ordinary top-level steps and nested `expect_download` steps; phased login keeps its narrower terminal-action contract and refuses it.

Eleven method names are **reserved**: the runner intercepts them before
Playwright dispatch and they are never passed to the browser API:
`login`, `wait_user`, `expect_download`, `click_until_absent`,
`download_all`, `download_filtered_rows`, `download_dialog_rows`,
`download_documents`, `replacement_calendar`, `bourse_direct`,
`bind_invoice_keys`. Their exact contracts are in section 3, [Bourse Direct
adapter](BOURSE_DIRECT_ADAPTER.md) and [Replacement
calendars](REPLACEMENT_CALENDARS.md). C3 validates calendar options with the
same offline validator used by calendar execution.

Validation rejects the closed surface, the control-word contract and
unsupported variables before vault and browser access. C3 still derives
the argument signatures and types of the allowlisted methods from the
installed pinned Playwright package - re-derive them when the pin
changes. Primitive and collection results can end a chain; their Python
methods cannot continue a recipe chain.

### The control-word blocklist

The targeting argument values of the locator methods (the `text`,
`name`, `label`, `title`, `placeholder`, `test_id`, `selector` and
`selector_or_locator` arguments, anywhere in the recipe - top-level steps,
nested `expect_download` steps, login phases/submits), the `select_option`
`label` argument, and the `bind_invoice_keys` step's `locator.selector` (a
targeting string nested in its argument object - the closed-surface
guarantee scans all targeting selectors) are scanned for dangerous control
words: a locator target must not name a control the daemon should not operate. Matching is case-insensitive whole-word
(word boundaries), so document nouns pass (`Zahlung`, `Überweisung`,
`payment`) while imperative/commitment controls are caught (`Zahlen`,
`Überweisen`, `pay`); a selector such as `a[data-action="pay"]` is
caught (boundaries at the quotes).

Seed list in `recipe_safety.py::CONTROL_WORD_BLOCKLIST` (the provider
languages DE/EN/FR):

- EN: `pay`, `transfer`, `wire`, `remit`, `delete`, `remove`,
  `deactivate`, `terminate`
- DE: `zahlen`, `überweisen`, `löschen`, `entfernen`, `deaktivieren`,
  `kündigen`
- FR: `payer`, `virement`, `supprimer`, `résilier`, `désactiver`

NOT scanned: `fill`/`press` values, step `description`s, `wait_user`
prompts, the `login` `success` locator and the `wait_user` `until`
locator (observation, not a click target). A hit is a structured
validation error naming the service, step, method, argument key and the
matched word - never the full argument value.

There is no per-recipe override: a legitimate collision (a real portal
control whose label shares a seed word, e.g. a French cookie banner's
"Supprimer") is resolved by a contract revision of the list, not a
per-recipe exemption.

### The document allowlist

A downloaded file enters the archive only when the extension of its
`suggested_filename` is in `recipe_safety.py::DOCUMENT_EXTENSION_
ALLOWLIST`: `pdf`, `csv`, `xlsx`, `zip` (deny-by-default: a missing or
unknown extension is refused). Enforcement is at the shared download
chokepoint `track_download` (`apps/billcollector/downloads.py`) - every
`expect_download` and `download_all` download goes through it - where
the refusal raises `download refused: extension '<ext>' not in the
document allowlist` and the step fails under the existing
abort/graceful semantics (a silently-missing invoice is impossible).
Stricter adapter-specific checks stay in place (the ZIP-unpack
pdf-inside check in `archives.py`, the `bourse_direct` boundary's
`.pdf` requirement).

### Enforcement (three layers)

| Layer | Where | Catches |
|---|---|---|
| Schema | `recipe-pw-schema.yaml`, the closed `playwrightMethod.method` enum | a method name outside the closed surface, at parse time (machine-checkable by the catalog CI) |
| Python gate | `validate_safety_method_surface` + `validate_control_words` (`recipe_safety.py`), wired into `validate_recipe` (`recipes.py`) as the safety contract, error prefix `invalid safety contract: ` | a non-allowlisted method, a `press` key outside `Enter`, `Tab` or exact `{{OTP}}`, an invalid `select_option` argument shape, a locator or dropdown target naming a blocklisted word - on every save, load and run-start (it holds on the doctor path too) |
| Runtime | the daemon and legacy runner dispatch checks (`runner.py` and `BillCollectorServices_pw.py`, before the `getattr` dispatch) and the `track_download` document-extension chokepoint (`downloads.py`) | a recipe that bypassed validation between gate and execution, an invalid runtime `select_option` argument shape, and a download with a non-allowlisted extension |

The guarantee these layers give is **mechanical**: a closed method
surface (no arbitrary JS, no raw keyboard/mouse, no network
interception), no declared control target matching the blocklist, and
only allowlisted document types archived. It is not a proof of portal
semantics - a control whose label avoids the seed words, or a
state-changing click a recipe makes deliberately (e.g. the bourse
recipe's device-trust checkbox), is not caught by the mechanical layer.
The semantic layer stays the review gate (pr-review, the maintainer's
click audit) and the bounded reserved adapters.

### Known exceptions

Three official catalog recipes use `evaluate` to bind invoice links to
the `data-bc-invoice-key` attribute that `download_all`'s
`key_attribute` consumes (freebox also expands an accordion; cc_genevois
re-binds on listing changes; fulli guards against an incomplete
pagination): `cc_genevois`, `freebox`, `fulli`. They are recorded known
exceptions to the closed surface (user decision 2026-12-12). The bounded
replacement is the reserved `bind_invoice_keys` method (section 3),
delivered in this change: its fixed core covers all three derivations -
row-cell key, month-year key, list-cell text-node join, accordion
expansion, dynamic re-bind and the pagination guard - with no
recipe-side JavaScript. The catalog recipes are rewritten to it in the
official `billcollector-recipes` repository once the mirror sync carries
this engine; until then the recipes-repo CI gate keeps a temporary,
per-entry exemption for exactly these three (each with its removal
trigger) and the exemption is deleted when the rewrite lands.

Compatibility fixtures intentionally use a small method subset (baseline,
section 5); the closed allowlist above, not that subset, is authoritative for
recipe authors. The repo-wide safety test (`tests/test_recipe_safety.py`)
re-checks that the non-reserved methods used across the local recipes stay a
subset of the allowlist (drift detector).

## 3. Reserved methods

### `login` (phased login, contract in doc/SAFE_LOGIN.md)

Standalone: a step whose single method is `login`, non-graceful,
top-level only (not nested under `expect_download`), at most one per
task recipe.

Arguments: one flat options object (list of single-key dicts with
unique keys):

| key | type / constraint | required |
|---|---|---|
| `success` | locator dict, see below | yes |
| `max_failures` | integer >= 1 (default 2) | no |
| `timeout_ms` | integer >= 1 (default 10000) | no |
| `session_timeout_ms` | integer >= 1 (default 1000) | no |

`success` is a locator dict with exactly one locator key - `role`,
`test_id`, `placeholder`, `label`, `text` or `selector` - whose value is
a non-empty string. Allowed extra keys: `exact` (all locator keys except
`selector` and `test_id`) and, for `role`: `name`, `checked`, `disabled`,
`expanded`, `include_hidden`, `level`, `pressed`, `selected`.

Structure: the step carries either the single-phase shorthand
(`steps` preparation + `submit`) or `phases` (a list of `{steps?,
submit, success}`; the last phase's `success` must equal the login
`success`; `phases` cannot mix with top-level `steps`/`submit`).
Preparation steps are locator chains ending in `fill`; `submit` is a
locator chain ending in `click`, `press` (argument `key: Enter`, or
the positional single-argument form `"Enter"`), or `fill` for input-triggered
submission (issue #36). The non-terminal
methods of these chains are restricted to the locator set
(`login.py::LOCATORS`): `locator`, `get_by_role`, `get_by_text`,
`get_by_label`, `get_by_test_id`, `get_by_placeholder`,
`get_by_alt_text`, `get_by_title`, `first`, `last`, `nth`, `filter`,
`content_frame` - narrower than the general Playwright surface of
section 2. Execution semantics (budget, pause/resume, blocking) are
defined in doc/SAFE_LOGIN.md.

### `wait_user`

Step-level: when any method of a step is `wait_user`, the whole step is
the wait (no other methods of the step execute). The step pauses before
execution (pause reason `wait_user`) and is consumed on resume - never
re-executed (a consumed CAPTCHA code cannot be re-entered).

Arguments (all optional):

| key | type / constraint |
|---|---|
| `prompt` | string; the pause prompt (default: the generated step prompt) |
| `until` | locator dict, see below |

`until`: the first key present selects the Playwright locator - `role`
-> `get_by_role`, `test_id` -> `get_by_test_id`, `placeholder` ->
`get_by_placeholder`, `label` -> `get_by_label`, `text` -> `get_by_text`,
`selector` -> `locator` - and the whole dict is passed as its kwargs.
With `until`, the step completes only once the locator is visible,
bounded by the pause deadline; a missed deadline re-pauses with the same
prompt.

### `expect_download`

Marks the step as a download step; no arguments. The step's method chain
executes up to the `expect_download` entry, then the step's nested
`steps` execute inside a `page.expect_download()` window; every
downloaded file goes through download tracking (sha256, per-task dedup,
consumer hook). A nested-step failure pauses the run (reason
`download_failed`) with a resume retry; cancel/timeout abort.

Bounded collection actions require a top-level step. They cannot run
under `expect_download` or in login phases.

### `click_until_absent` (bounded collection, PR #19)

Chain shape is two methods (one page locator, then the action), or three when
one leading `frame_locator` selects the frame. The locator must be one of:
`locator`, `get_by_role`, `get_by_label`, `get_by_text`, `get_by_title`,
`get_by_placeholder`, `get_by_test_id`. When the listing is in an iframe, put
one `frame_locator` (argument `selector`) before the locator.
`progress_selector` is then resolved in that frame. Inside a frame, Playwright
names the argument of `locator` `selector_or_locator`. `download_all` accepts
the same prefix; the other collection actions and the legacy batch runner do
not.

Arguments: exactly one object:

| key | type / constraint | required |
|---|---|---|
| `progress_selector` | non-empty string (CSS selector of the rows whose visible count must grow) | yes |
| `max_clicks` | integer 1..100 | yes |
| `timeout_ms` | integer 1..120000 | yes |

Semantics: clicks the live control while it is visible; after every
click the visible count of `progress_selector` must increase; a visible
disabled control is not completion (Playwright actionability wait);
fails closed when the click budget or total timeout is exhausted or the
control matches more than one element. Non-graceful, single attempt,
cannot be nested.

### `download_documents` (date-intent bounded collection)

Use one standalone, non-graceful, top-level daemon step. The legacy batch
runner refuses this action. Its `arguments` list contains one object with
`documents` and `intent` keys:

```yaml
- step: 3
  methods:
    - method: download_documents
      arguments:
        - documents:
            container: "table.invoices tbody tr"
            fields:
              date:
                selector: "td.date"
                format: "%d/%m/%Y"
                locale: "de_DE"
              id: "td.invoice-number"
              link: "a.invoice-download"
          intent:
            strategy: "all_unseen"
            sort_by: "date"
            limit: 20
            max_age_days: 90
            verify:
              min_candidates: 1
              require_date_parse: true
```

| Key | Value |
|---|---|
| `documents.container` | Required non-empty CSS selector for the visible document rows. |
| `documents.fields.date.selector` | Required non-empty row-relative CSS selector for the date cell. |
| `documents.fields.date.format` | Optional `strptime` format or the shared `DD/MM/YYYY`, `DD.MM.YYYY`, `YYYY-MM-DD` shorthand. |
| `documents.fields.date.locale` | Optional locale tag. The built-in set is `en, bg, hr, cs, da, de, et, el, es, fi, fr, ga, hu, it, lv, lt, mt, nl, pl, pt, ro, sk, sl, sv, no, ru, uk, tr, ar, he, hi`; matching uses the case-insensitive language subtag. |
| `documents.fields.id` | Optional row-relative CSS selector for a stable document identifier. |
| `documents.fields.link` | Required row-relative CSS selector for a direct download anchor. Detail-page flows and print capture are not supported. |
| `intent.strategy` | Required: `newest_only`, `all_unseen`, or `latest_n`. |
| `intent.sort_by` | `date`; this is the only Phase 2 sort key. |
| `intent.latest_n` | Integer 1..100, required exactly when `strategy` is `latest_n`; forbidden for other strategies. |
| `intent.limit` | Per-run download cap, default 20, maximum 100. Applies to every strategy. |
| `intent.max_age_days` | Optional integer 1..36500. `all_unseen` excludes rows older than `today - max_age_days`. |
| `intent.verify.min_candidates` | Integer >= 0, default 1. Fewer visible rows fail with `candidates_below_minimum`; 0 disables this guard. |
| `intent.verify.require_date_parse` | Boolean, default `true`. When false, unparseable rows are excluded rather than guessed. |
| `max_items` | Optional visible-row read bound, default 200, maximum 200. |
| `timeout_ms` | Optional total action budget, default 30000, maximum 600000. |
| `event_window_ms` | Optional per-download event window, default 1000, maximum 10000; must be less than `timeout_ms`. |

The read is bounded to 200 visible rows and completes before any download.
Every visible date cell is parsed. An explicit format uses strict `strptime`
plus a round-trip check. Except for CJK numeric date formats, the formatted
value must exactly match the normalized input. CJK formats permit
leading-zero-less numeric fields, so `2027年4月15日` matches `%Y年%m月%d日`.
Locale month names are resolved through
static, case-insensitive, accent-insensitive Unicode-normalized tables;
NFKC normalization accepts full-width and Arabic-Indic digits. No runtime
`setlocale`, `dateutil`, or locale-dependent guessing is used.

Without `format`, strict ISO `YYYY-MM-DD` is accepted. Numeric dates with
`/`, `.`, or `-` separators are accepted only when exactly one day-first or
month-first interpretation is a valid calendar date. Thus `15/04/2027` and
`04/15/2027` both mean 15 April 2027, while `03/04/2027` fails closed.
Two-digit years follow the standard `%y` convention. Set an explicit format
for portals whose day/month order is ambiguous. With
`require_date_parse: true`, any bad row—including a non-newest row—fails the
run with sanitized `date_parse_failed`; raw cell text is never included in
the error. This is not a locator repair or retry case.

After parsing, rows are sorted newest first with stable DOM order for equal
dates. The candidate key is normalized ID text when supplied, otherwise a
SHA-256 digest of the ISO date and normalized link text. Keys use the existing
task-scoped `source_key` dedupe namespace; downloaded bytes still use the
existing SHA-256 dedupe path. `newest_only` selects the top entry,
`all_unseen` selects unknown keys within the optional age window, and
`latest_n` selects the top N before key dedupe. `limit` caps actual downloads
in every strategy.

Every successfully parsed full-column observation also feeds the non-fatal
[date-order baseline](BASELINE.md#date-order-pattern). Order anomalies never
become hard failures. Existing collection methods and recipes that do not use
`download_documents` retain their previous behavior.

### `download_filtered_rows` (native invoice filters)

Use one non-graceful, standalone action. Its single argument names the
offered rows, the row-relative contract and billing date cells, ordered
typed `select` or `input` filters, and the native submit selector. Filter
values come from `contract`, `year`, `month` or `month_2d`, or a literal
string. Optional `month_names` maps the twelve values of `month`.
The date format is one of `DD/MM/YYYY`, `DD.MM.YYYY`, or `YYYY-MM-DD`.
Arguments contain CSS selectors and fixed values. The runner does not
expand expressions or credentials in this action.

The engine checks every row before the first submit, including known
keys. Two invoices in one contract month fail even if their dates differ.
For an asynchronous form, set `ready_selector` to the portal's
selection-specific readiness marker. The selector is optional for
synchronous forms. If a filter changes, a stale visible marker cannot
satisfy the wait. The engine requires a fresh transition and checks the
current filters and offered rows again before submitting.

Use `incremental: true` and `unpack: pdf`. The engine preserves
`data-bc-invoice-key=<contract>:YYYY-MM-DD` on the same task.
A verified ZIP has exactly one PDF. This receipt check requires the
exact contract and compact billing date as consecutive underscore-separated
basename fields, with no second date token. Qualify that filename
convention on the portal before use. A missing or mismatched receipt
stops the action without saving that row or automatically submitting
again. Earlier keys remain available to an independent repeat.

### `download_dialog_rows` (same-page invoice dialogs)

Use one standalone, non-graceful daemon step. The legacy batch runner
refuses this action. The action accepts one argument object. All fields
in the table are required except `allow_repeated_filenames`.

| Key | Value |
|---|---|
| `rows` | `{selector: CSS}` for the outer rows |
| `row_key` | `{attribute: name}` for the key on each row itself |
| `open` | `{selector: CSS}` for one native control inside each row |
| `dialog` | `{selector: CSS}` for the active dialog on the same page, such as `dialog[open]` |
| `items` | `{selector: CSS}` for the invoice controls inside the active dialog |
| `item_key` | `{cell_selector: CSS}` for one descendant of each invoice control |
| `close` | `{selector: CSS}` for one separate native control inside the active dialog |
| `incremental` | `true` |
| `max_rows`, `max_items` | Integers from 1 to 200. Both limits include known keys. `max_items` is the sum over all rows. |
| `timeout_ms` | Total action budget in milliseconds, from 1 to 600000 |
| `event_window_ms` | Milliseconds from 1 to 10000 and less than `timeout_ms` |
| `allow_repeated_filenames` | Boolean, default `false`. Applies only to this action. |

Use native CSS selectors. The runner applies the control-word gate to
every selector and uses literal arguments.
The step has no nested actions, recipe JavaScript, or `notice_identity`.

The engine counts all matches. Rows, the active dialog, key cells, and
controls need a rendered box with visible CSS visibility. Hidden matches
fail. Each control must be a native button or input of type `button`
or `submit`, or a link with an `href`. It must be enabled and outside
any explicitly inert or ARIA-disabled ancestor. A trial click checks
that the target is stable and can receive the native click. Preflight
checks each opener and closer and performs this trial for every invoice
control, including known ones.
The active-dialog selector must match zero elements while closed.

Preflight reads the complete ordered outer list. It opens and closes
each offered dialog once and reads its complete ordered item list. Missing
or duplicate keys, empty lists, unusable controls, list changes during
preflight, and exceeded limits fail before the first invoice click.
The engine then reopens only rows with pending invoices. It checks both
lists before each invoice click and uses the exact selected control. If
the dialog closes after a download, the engine reopens it when that row
has another pending invoice. The reopened item list must match in full.
If the dialog stays open, the engine closes it after the row.

The row key comes from the named attribute. The item key comes from the
key cell's text content. The engine trims both components and preserves
case and Unicode form. Each trimmed component has a limit of 200 characters.
The stored key is `data-bc-invoice-key=dialog-v1:` followed by compact JSON
`[outer,inner]` with Unicode preserved. For example,
`data-bc-invoice-key=dialog-v1:["offer-7","invoice-2"]`. The 512-character
limit starts after `data-bc-invoice-key=` and includes `dialog-v1:` and
the compact JSON with its escapes. Existing flat keys keep their encoding.

Monitoring starts before the first inspection and ends after cleanup.
An invoice click must produce exactly one download over its full event
window. Open, reopen, close, and the interval after each click have a
quiet window of `event_window_ms`. Any download event outside a click
window fails the action. Choose a window that covers the page's expected
download delay. Size `timeout_ms` for at least two inventory windows per
offered row, including known rows, one after opening and one after closing.
Browser actions and waits share the deadline. The engine reuses the
synchronous persistence path once it accepts a download.
New pages and main-frame navigation fail the action.

A failure aborts the run without an operator pause and leaves earlier
records committed. A later run inventories all dialogs again and can
submit only keys without a committed record. On failure, the engine
attempts to close its dialog within the remaining time and preserves the
primary error. A completed all-known inventory needs zero invoice clicks and
counts as `duplicates_only`.

Downloads use the existing document gate and persistence path. With
repeated filenames enabled, distinct content uses the normal collision
suffix. Identical bytes under distinct keys produce duplicate audit
rows and one publication.

### `download_all` (bounded collection, PR #19)

Chain shape is two methods (one page locator from the same seven methods,
then the action), or three with one leading `frame_locator` using the same
prefix as `click_until_absent`. The page remains the download owner.

Arguments: exactly one object:

| key | type / constraint | required |
|---|---|---|
| `key_attribute` | non-empty string (HTML attribute holding the stable item key) | yes |
| `max_items` | integer 1..200 | yes |
| `timeout_ms` | integer 1..600000 | yes |
| `event_window_ms` | integer 1..10000, and < `timeout_ms` | yes |
| `allow_empty` | boolean (default `false`) | no |
| `incremental` | boolean (default `false`); opt-in incremental download keys (daemon only; issue #50) | no |
| `unpack` | `pdf` only; validate one bounded regular PDF in a ZIP and save its unchanged bytes | no |

Semantics: the initial ordered key snapshot is the contract for the
whole action; the list is re-read after every click and the selected
element re-checked before use - shrink, reorder, replacement, duplicate
or empty keys, and ambiguous controls fail closed. Exactly one file per
click within the event window; popups are captured and closed; the
listing is restored after a navigating download. Persisted records stay
committed when a later item fails. With the opt-in `allow_empty` an
empty listing completes with zero records and proves the window empty
for the run outcome; without the option the fail-closed error is
unchanged. Non-graceful, single attempt, cannot be nested. See the
[ZIP transport contract](RECIPE_AUTHORING.md#pagination-empty-lists-and-downloads)
for the size limits, rejected archive types and supported scope.

### `bind_invoice_keys` (bounded collection, R2)

Standalone: a step whose single method is `bind_invoice_keys` (the
`bourse_direct` shape), non-graceful, top-level only (not nested under
`expect_download`, not in login phases). The step resolves its own
`locator` via `page.locator`; it is not a page-locator + action chain.

Arguments: exactly one object:

| key | type / constraint | required |
|---|---|---|
| `locator` | `{selector: <non-empty CSS string>}` - the invoice controls; resolved via `page.locator`, never a user-supplied JS | yes |
| `key_from` | exactly one of `{row_cell: <int >= 0>}` or `{cell_selector: <non-empty CSS string>}`; `cell_selector` accepts an optional `row_selector` (non-empty CSS string, default `li`) | yes |
| `key_format` | enum `raw` (default) / `month_year` | no |
| `key_attribute` | non-empty string; default `data-bc-invoice-key`; must match the following `download_all`'s `key_attribute` | no |
| `require_key` | boolean (default `true`) | no |
| `require_unique` | boolean (default `true`) | no |
| `allow_empty` | boolean (default `false`); zero matched controls bind nothing instead of failing | no |
| `rebind_on_change` | boolean (default `false`) | no |
| `expand` | `{selector, class_from, class_to}` - all non-empty strings | no |
| `incomplete_if` | `{selector: <non-empty string>}` | no |

Semantics: the fixed-core JS (hardcoded in `collection.py`; the YAML
values reach the page only as evaluate *arguments*, never interpolated)
first applies the optional `expand` (`classList.replace(class_from,
class_to)` over all matches), then fails closed on zero matched controls
(a bind with nothing to bind is meaningless, unless `allow_empty` is set) or an `incomplete_if` match
(a pagination-incomplete guard); it derives one key per control -
`row_cell`: the trimmed text of the Nth cell of the closest `tr`/`li`
row (`tr` via `row.cells[N]`, `li` via its direct `span.col` children);
`cell_selector`: the concatenation of the direct text-node children of
the first descendant matching the selector within the closest `li` (or the
closest `row_selector` match, for listings built from cards) - and
formats it (`raw`: trimmed text; `month_year`: NFD accent-strip + trim +
lowercase + the accent-free French month-name table -> `YYYY-MM`, a
missing/unknown month is no key), sets it as the `key_attribute` DOM
attribute (idempotent - set only when different), and returns one entry
per control: the derived key or `null` when no key is derivable (the JS
never throws on a missing key). The Python side then validates every
non-null entry (untrusted-input contract below) and fails the step on a
`null` entry when `require_key` is true (a control without a derivable
key never binds empty) or on a duplicate bound key when `require_unique`
is true (a duplicate invoice number is a portal data error - fail
loudly). `rebind_on_change` installs a page-level MutationObserver on
`document.body` (childList + subtree) that re-derives and re-sets the
keys when the listing mutates (the previous observer is disconnected;
the re-bind does not re-check zero controls - a no-op on an empty set;
re-bound keys are validated downstream by `download_all`'s snapshot
validation). The method returns the bound keys only.

Cross-step rule: a `bind_invoice_keys` step with no subsequent
`download_all` in the same service carrying the same effective
`key_attribute` (the bind's, defaulting to `data-bc-invoice-key` when
omitted) is a structured validation error (a dangling bind). The bind's
`locator` must cover every element the following `download_all` clicks
(bind's set is a superset); a mismatch fails closed via
`download_all`'s snapshot validation (an unkeyed element -> "empty item
key").

Untrusted-input contract: the bound key is portal-DOM data derived
in-page. It is validated in Python after the JS returns the keys (str,
non-empty after trim, length <= 200; a violation is a structured
`CollectionError`) and is used only for (a) the `key_attribute` DOM
attribute (set by the JS) and (b) the `source_key` DB identity
(`f"{key_attribute}={key}"`); it is never raw into a file path (the
`track_download` chokepoint's basename check covers filenames). The key
is a derived value, never an input - it is never interpolated into the
fixed JS.

The step is non-graceful, single attempt, and cannot be nested. It is
daemon-only: the legacy batch runner does not dispatch it (a recipe
carrying it fails closed at batch dispatch).

## 4. Variables

Supported placeholders:

| placeholder | resolution |
|---|---|
| `{{USERNAME}}` | the task's username from the vault item |
| `{{PASSWORD}}` | the task's password from the vault item |
| `{{OTP}}` | a fresh TOTP fetched from the vault **at substitution time** (TOTP codes go stale; fallback: the run-start credential when the item has no TOTP or the fetch fails) |

Credential placeholders are accepted only as the entire `value` of `fill`;
`{{OTP}}` is also accepted as the entire `key` or positional key of `press`
on a Frame or Locator target; Page-level OTP press is refused because the
focused frame cannot be bound safely. Every other method/key, inline string,
nested object and argument key is rejected at validation and dispatch. Before
substitution, the actual target
frame URL must match a vault item URI by scheme, effective port and exact host
or eTLD+1; missing, malformed and non-matching metadata fails closed.

Date variables expand inline inside argument strings, including nested lists
and dictionaries. A replacement value is never parsed a second time.
Validation rejects any `{{...}}` sequence that is neither an allowed
credential sink nor a supported date variable (see below), including an
unsupported sequence embedded in a longer string.

### Date variables (issue #26)

Date variables expand inside any method-argument string, including nested
lists and dictionaries; dictionary keys are unchanged.

| variable | value |
|---|---|
| `{{TODAY}}` | today's date in the daemon timezone |
| `{{DATE_TO}}` | `TODAY` |
| `{{DATE_FROM}}` | `TODAY - (window - 1)` calendar days, where *window* is the task's **Date window (inclusive days)** setting (default 90) |
| `{{TODAY-Nd}}` / `{{TODAY+Nd}}` | `TODAY` minus/plus *N* calendar days |

- Output defaults to `YYYY-MM-DD`. An optional format suffix
  (e.g. `{{DATE_FROM|%d/%m/%Y}}`) may use only `%Y`, `%m`, `%d`, `%%` and
  literal separators `-`, `/`, `.`, `_`, or ASCII space, and must contain a
  date directive. Format suffixes are not allowed on credential placeholders.
- Dates must stay within `0001-01-01` to `9999-12-31`. Unknown variables,
  malformed delimiters, invalid formats, and date overflow fail before browser
  or vault access; errors name the argument location without its value.
- The daemon timezone comes from the `TZ` environment variable (Compose
  forwards the user-selected value; unset or empty means UTC; an invalid zone
  stops daemon startup).
- One instant is captured before browser launch and stays fixed through
  retries and interactive resume.
- An exact `{{OTP}}` token may resolve to nothing when the item has no TOTP;
  replacement values remain opaque and are never parsed a second time.
- The daemon recipe editor and the run start share the same syntax
  validation (`validate_variable_recipe` in `apps/billcollector/variables.py`),
  so an invalid variable contract never reaches vault or browser access.

## 5. Validation requirements (F08)

Gate: the daemon runner already validates the recipe before display
allocation, vault preflight and browser launch (the shared `load_recipe` /
`validate_recipe` gate in `runner.py::_run_task`); the UI
validates on load and on save (`apps/billcollector/recipes.py`). The
hardening lands in these same gates (`validate_recipe` / the schema /
`validate_login_recipe`), so a rejected recipe never reaches vault or
browser access.

Already enforced by the existing gates (keep): the schema rejects
unknown top-level keys, missing `serviceName`/`steps`/`step`, non-
integer step numbers, wrong argument value types, the collection
action chain shape (exactly `[page-locator, action]`, `graceful:
false`, no nested `steps`), the collection action argument names,
types and ranges (section 3 tables), and the `phases` block shape;
`validate_login_recipe` rejects a non-standalone, nested or
multi-per-recipe `login`, `submit`/`phases` outside a login block, the
login locator-chain terminal rules, and all section-3 `login`
argument violations.

F08 and the R1 safety contract reject, before vault/browser access:

- a `method` name that is not a reserved name (section 3) and not in
  the closed safety allowlist (section 2) - for ordinary steps; for
  login chains, a non-terminal method outside the section-3 locator set;
- `press` with a key outside `Enter`, `Tab` or exact `{{OTP}}`, and a locator-target value
  naming a control-word blocklist entry (section 2);
- `wait_user` argument violations: unknown argument names, and an
  `until` that is not a locator dict or has no recognized locator key
  (including unsupported locator arguments);
- unsupported variables (any `{{...}}` sequence other than section 4,
  including one embedded in a longer string);
- a credential placeholder outside its exact `fill`/`press` sink, or a
  credential input whose actual target frame origin does not match a vault
  item URI;
- a `goto` URL that is not HTTPS, uses userinfo, or targets a loopback,
  link-local, private/reserved or local-hostname destination without the
  explicit environment opt-ins.

Report: every validation error must name the service (`serviceName`)
and the step (`step` number) - plus the method name where applicable -
so an operator or contributor can fix the recipe from the message
alone.

The offline recipe doctor can read a method-invalid recipe for repair. Its
proposed output, editor saves and runner starts use full validation. Errors
include recipe coordinates and fixed categories without argument values.

Compatibility: on 2026-12-29 all 15 recipes in the canonical external
`billcollector-recipes` catalog pass the full gate with the default policy and
no opt-ins. The repo's loopback test recipes pass with test-scoped policy
monkeypatching and the explicit public-HTTP opt-in; production has no
private-network opt-in. The `doc/SAFE_LOGIN.md` candidate uses HTTPS.

## 6. Versioning and change control

- The Playwright pin (`apps/requirements.txt`, `playwright==1.63.0`)
  bounds the argument contracts C3 derives for the allowlisted methods;
  the method surface itself is the name-based allowlist (section 2) and
  a pin bump does not expand it. A pin bump is still a contract change:
  re-derive the argument contracts and re-run the compatibility
  baseline.
- Expanding any safety set (the method allowlist, the press keys, the
  control-word blocklist, the document extensions) is a contract
  change: revise the constants in `recipe_safety.py`, the schema enum,
  this document and the repo-wide safety test in one change.
- Recipes using iframe collection or `select_option` require
  `RECIPE_SCHEMA_VERSION` 2 (`Recipe-Schema: 2` in contribution and catalog
  metadata) and an engine release containing that contract.
- Adding a reserved method is a contract change: extend this document,
  the schema, the dispatch loop and `validate_recipe` in one change.
- This document describes the daemon runner; historical batch differences,
  including iframe preflight refusal and the runtime `select_option` shape
  check, are called out where relevant.
