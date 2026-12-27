# Using the Web UI

All pages require sign-in (a session cookie set on `/login`).

## Login

The login page (`/login`): the one-time set-password form on a fresh start, then the password login.

## Onboarding

The first-start wizard (`/onboarding`), active until you finish it (while active, every other authenticated page redirects to it). Upgraded installs (a password is set and at least one task is enabled) are auto-completed on daemon start, so you normally see it once, on a fresh install:

1. **Vault** - the vault API URL (+ optional host override) with a **Check** button (the same DNS vetting + status check the run preflight makes: reachable and unlocked / reachable but locked / network error) and **Save** (the Settings keys `vault_api_url` / `vault_api_host`; empty is allowed = environment fallback). Skipping is allowed but flagged: while no URL resolves, runs fail at the vault preflight.
2. **Tasks** - the imported task list (id, service, user, cron, whether the recipe file exists) with per-task enable toggles, a per-task vault-item readiness state (the **Check vault items** action: one vault status check + one item search per task - `ok` / `missing` / `multiple` / `locked` / `unreachable` with actionable text, match state only, never credential values), an **Import from INI** button (re-runs the import: only (service, user) pairs missing from the table are added - including ones you deleted; existing tasks are left untouched), a catalog **Install** on a task whose recipe file is missing when the catalog lists its service (the full validation gate, overlay-aware; a state line shows the catalog state and a manual-mode hint where the catalog has no entry - a disabled or unreachable catalog never hides the local rows), and a **New task** form (service, user, cron, enabled, **Mode** `auto`/`manual` with the **Start URL** shown in manual mode; the recipe path and the per-task browser profile dir are derived as in the INI import).
3. **First run** - a picker over the enabled tasks (default: the first enabled) and a **Run now** button (the same enqueue path the dashboard uses), the what-to-expect text (the live session page at `/runs/<run id>`, a paused run = the portal needs your help via the session page's Copilot view, success = the document on the Downloads page), the link to the live session once the run's row exists, and **Skip and run later** (with no enabled task the Run now stays disabled and the hint points to the Tasks step - the wizard stays fully skippable).
4. **Finish** - a summary (task counts, missing recipe files, vault state) and **Finish onboarding**.

## Dashboard

The dashboard (`/`) shows all tasks with their status (color-coded, `waiting` rows highlighted), last/next run (the last-run cell shows the run's collection outcome when set), latest download, a Login column (`blocked` / `pending` while the login budget is spent or an attempt is in flight, else `protected` when the task's recipe uses the phased login method and `legacy` otherwise), and a `[N waiting]` badge for paused runs; a live log pane following the active run and a step-screenshot strip; per row the icon actions **Run now** / **Pause** / **Resume** (one morphing button: works for disabled tasks as a manual one-off, schedule untouched; disabled only while the login is blocked; while the run is active it morphs into **Pause**, which pauses it at the next step boundary, and while it is paused it morphs back into **Resume**, which resumes the paused run), **Stop** (enabled while the run is active or paused), **Edit** (cron + enabled), and **View run** (opens the task's newest run, live or ended); toolbar **Run (filtered)** (enqueues all enabled tasks in the filtered set, skipping blocked ones), **Check setup** (the aggregated readiness answer for upgraded installs in a result dialog: the vault and catalog state plus, per task in the filtered set, its vault item / recipe / login-block state - the same vault-item check as the wizard's Tasks step, match state only, and the check never raises), and **Add task**.

## Tasks

The task list (`/tasks`) has one row per task: the status badge (running / waiting / idle), the enabled flag, the cron, the last run (timestamp + result badge), and the next scheduled fire; a row click opens the task detail. No run actions live here - those stay on the dashboard and the task detail.

## Task detail

The task detail page (`/tasks/<id>`) shows the run history of one task with the per-step records, step screenshots, and downloads; each history entry shows the run result and, when set, its collection outcome (`new_documents` / `duplicates_only` / `proved_empty` / `partial` / `failed`), and carries a **View run** link to the run's session page (live view while the run is open, ended view after it finishes); the action buttons are the morphing **Run now** / **Pause** / **Resume** button (see the dashboard), **Stop** (enabled while the run is active or paused), **Reset profile** (confirm dialog), and - for a phased login - the budget state (unproven attempts / limit) and, while idle and locked, a **Clear login block** button (grants exactly one further attempt, profile and schedule preserved).

## Recipes

The recipe list (`/recipes`) has one row per recipe file: the service name (link to the recipe editor), the task count, an overlay badge for user-overlay files, a valid/invalid badge (the tooltip carries the first error line), and the Last evidence badge - the service's newest conclusive run (`success` / `failure` / `needs_attention`) as verified or failing with the run date, linked to the run's session page, or unverified when no conclusive run exists; a service with tasks but no recipe file gets a flagged row. The table merges the recipe catalog ([where recipes live](CONFIGURATION.md#where-recipes-live)): while the catalog is reachable, rows for listed services gain a **Catalog** column (the entry's `community` / `maintainer` origin badge + version) and an **Action** column (**Install** when no local file exists, **Update** when the local file differs from the catalog - confirmed before overwriting, **New task** which opens the dashboard's task dialog prefilled with the service); catalog entries without a local file get their own flagged rows with an **Install** action, and a state line shows the catalog's recipe count and fetch time (or a degraded line on a fetch failure - the local rows always render); the `test*` mock-portal rows are hidden from this table (the editor keeps working by direct URL).

## Session

The session page (`/runs/<id>`) is the live view of one run (the ntfy deep-link target): while it runs, you watch the progress; while it is paused, you get the "Copilot" view - a screenshot, the numbered interactive elements, click/fill/press/drag actions, and Resume / Cancel - plus a noVNC tab that shows the actual browser window. A step that failed and paused also offers a Repair link into the recipe editor.

## Recipe editor

The recipe editor (`/recipes/<service>`) edits the YAML recipe with schema and method-chain validation (see [recipe method contract](RECIPE_METHODS.md)); **Save** writes the local recipe file and never commits (publishing is the explicit, quality-gated **Contribute / Push** action). The [Bourse Direct adapter boundary](BOURSE_DIRECT_ADAPTER.md) uses trusted catalog code, native login and original tracking. A service without a local file that is in the catalog shows a read-only pre-install view instead: the entry's metadata (origin, version, updated, source), the recipe's step summary, a trust note, and the **Install** action; a local file whose service is in the catalog shows a small catalog card (origin, version, updated, source, state) with an **Update** action when the file differs.

## Downloads

The downloads page (`/downloads`) lists the downloaded files of all runs; a file whose sha256 was already seen for the same task is marked as a duplicate (the consumer hook is not re-run for it). The Delivery column shows each row's delivery state (downloaded / pending delivery / delivered / failed delivery with its attempt count), and a **Retry delivery** action on undelivered, non-duplicate rows re-delivers the row at-least-once on the task + sha256 key. See [download recovery](DOWNLOAD_RECOVERY.md) for the state machine and retry semantics, staged publication, recovery and the at-least-once consumer contract.

## Settings

The settings page (`/settings`) shows the fields grouped into cards (Security / Notifications / Runs / Storage & session / Vault): UI password, ntfy topic, UI base URL, pause deadline, manual session deadline, max concurrency, display start, download directory, VNC password, the vault API URL/host (an empty field shows the effective environment value in its hint), and the recipe catalog (an enable switch - on by default - plus an optional catalog source URL; empty uses the built-in URL of the official recipes repo). One Save button writes all daemon settings with all-or-nothing validation (an invalid value writes nothing and names the failing fields); the UI password keeps its own **Change password** action.

## Pausing a stuck run

A non-graceful step that still fails after three attempts, a failed download, or an explicit `wait_user` recipe step does not abort the run: it pauses (the task shows `waiting`), stores a machine-readable pause context on the run, pushes an ntfy notification with a deep link to the session page, and waits - until you resume or cancel it from the UI, or the pause deadline passes (default 30 minutes, configurable in Settings). A run can also be paused manually: while it is active, the morphing **Run now** / **Pause** button (dashboard row or task detail) signals the runner to pause at the next step boundary - the pause then behaves exactly like a portal-triggered one, and a pause requested after the last step completes the run normally. While a run is paused, the same button morphs back into **Resume** and **Stop** stays enabled, so a paused run can be resumed or stopped directly from the dashboard row or the task detail, without opening the session page. A `wait_user` step pauses before execution and is consumed on resume (not re-executed - a consumed CAPTCHA code cannot be re-entered); it can carry an optional `prompt` and an optional `until` locator, the pause then completing as soon as that element appears on the page.

## Blocking repeated login failures

A task whose recipe uses the phased `login` step (contract in [SAFE_LOGIN.md](SAFE_LOGIN.md)) consumes one attempt of a persistent budget per unproven login transaction (default limit 2, configurable per task and per recipe); reaching the limit locks the task for login runs until you clear the block from the task detail page - one attempt, schedule and profile preserved - or a later run proves the session. Locking sends one ntfy notification (deep link when the UI base URL is set), and a concurrent second start of the same task is refused by a per-task file lock held for the duration of the run.

For a cron-style single-shot run without the daemon, `python3 -m billcollector run <task_id>` executes one task run.
