# Contributing to BillCollector

Thank you for your interest in contributing. There are two ways:

- **Recipes** — the YAML browser automation for a web portal you use. The
  lowest barrier to entry, no code required: see
   [Configure BillCollector](doc/CONFIGURATION.md),
  and share your recipes. Recipes stay inside the closed safety surface of the
  [method contract](doc/RECIPE_METHODS.md#2-dispatch-model-the-playwright-surface)
  (deny-by-default method allowlist, control-word and document gates).
- **Code** — bug fixes, features, test coverage, and tooling.

## How you can help

- **Star this project** on GitHub.
- **Share** it with your network.
- **Contribute** recipes for more web services - see how to [Configure BillCollector](doc/CONFIGURATION.md) and get familiar with the YAML recipes. Publish a verified recipe upstream via the one-click or copy-paste paths in [Publishing a verified recipe](doc/RECIPE_AUTHORING.md#publishing-a-verified-recipe). Share your recipes 🙂🙂🙂
- **Contribute code** - fork this repository, create a branch from `main`, and open a pull request against `main`. There is no CI pipeline yet: changes are validated in the [local regression test environment](doc/DEVELOPMENT.md#local-regression-test-environment) and in production runs before being integrated. The contribution rules (ownership, PR requirements, proof, security, AI-assisted code) are in [this file](#rules).
- **Discuss** your ideas for improvements, more use cases and any comments by leaving notes in the Discussion area.

> 💡 **Tip**  
> Make yourself familiar with the Playwright [Locator API](https://playwright.dev/python/docs/locators): BillCollector recipes are nothing but chains of locator calls and actions.  
> `helpers/BillCollectorCreateRecipe_pw.py -g --url <url> --service <name>` opens a headed recorder for a new service: it records element metadata only - never the values you type or paste - and offers the vault credentials on the display clipboard (`u` / `p` / `o` at the terminal prompt, `Ctrl+V` in the browser). Pass the challenge, log in, trigger the download, then give a post-login success marker (an element visible only when logged in) and a validated YAML recipe is written - see [Training a protected-login recipe](doc/RECIPE_AUTHORING.md#training-a-protected-login-recipe).  
> The helper's `-t` path still translates an existing `playwright codegen` file: it maps the credential fills to variables, aborts on a surviving literal (residual-credential scan), and splits a found login into the phased `login` block when you give a success marker. The raw codegen writes every fill value to its output file - keep it gitignored.  
> In service (an existing portal on the daemon), a [manual task session](doc/MANUAL_TASKS.md) supersedes this workflow: the session browser runs on the task's production profile with real downloads, and the captured session trains the recipe proposal directly. The helper stays for offline and dev use.

## Contributors

External contributions are welcome and credited:

- [flowcool](https://github.com/flowcool) — secret-free vault request diagnostics (PR #11), Docker build context hardening that keeps private runtime artifacts out of the image (PR #12), the vault transport: in-process DNS vetting with requests pinned to validated local targets (PR #13), and Playwright image hardening that validates Python dependencies at build time and strips the pip/wheel installers from the runtime image (PR #16).

## How development works

BillCollector is trunk-based with release tags:

- **`main`** is the latest branch of the public repository: the state the
  project publishes. You branch from it and target your PRs at it.
- **Release tags** (e.g. `v0.4`) mark validated releases.
- There is **no CI pipeline yet**: changes are validated in the [local
   regression test environment](doc/DEVELOPMENT.md#local-regression-test-environment)
   and in production runs before being integrated.

Open an **issue** before starting a feature — and always before touching a
shared interface (see [Shared interfaces](#shared-interfaces) below).

## Rules

### Ownership

- You own the behaviour of the work item you take on: the issue defines the
  behaviour, its acceptance tests, and its operational/security constraints.
  "Done" in your lane means those acceptance criteria pass.
- The maintainer owns the architecture, the daemon, and the UI, and keeps the
  final word on architecture. Architecture decisions are recorded in the issue.

### Shared interfaces

- The database schema, the control protocol, the recipe contract, the
  credential-provider contract, and the exit codes are shared interfaces. A
  change to any of them is agreed in an issue before code; a PR that touches
  one references that issue.
- The recipe contract includes the closed safety surface
  ([doc/RECIPE_METHODS.md](doc/RECIPE_METHODS.md) section 2): a recipe may
  name only the allowlisted Playwright methods, `press` sends only
  `Enter`/`Tab`, locator targets must not name a blocklisted control word,
  and only `pdf`/`csv`/`xlsx`/`zip` downloads are archived. Expanding any of
  these sets is a contract change agreed in an issue — there is no
  per-recipe override.
- The credential-provider contract (`apps/billcollector/secrets.py`) is shared
  by automatic and manual runs, setup/onboarding, Settings, and recipe
  login-URL/catalog review. Adapters preserve the exact stored
  `(service, user)` identity and opaque provider context, expose every login
  URI through `uris` with `uri` retained only as first-URI compatibility, and
  fail recipe-driven credential input closed when origin metadata is absent.
  Provider HTTP and naming details stay inside the adapter, and API URL/Host
  values use scoped transport rather than process-wide environment mutation.
  Core maintainers own the generic contract; adapter-specific compatibility
  has a named maintainer. The deprecated batch path remains Vaultwarden-only
  unless a new issue explicitly changes it. Normal public `check_status()` and
  `check_connection()` results are closed to `(True, "ready")` for a healthy
  usable provider, `(True, "locked")` for a reachable locked provider, and
  `(False, None)` for an unconfigured provider or normal failed status result.
  Any other returned result is a contract violation. Transport/protocol
  failures and invalid or unknown responses raise bounded, sanitized
  `CredentialProviderError` and fail closed; exceptions are not a fourth
  status. Vaultwarden's low-level `unlocked` vocabulary is translated only at
  its adapter and legacy boundaries. An interactive `check_connection()` may
  also use that exceptional path for actionable partial configuration: Yily
  with URL/environment configured but no host `YILY_READ_TOKEN` raises a fixed
  missing-token error for onboarding; `check_status()` returns `(False, None)`
  for the same effective configuration, and completely empty required values
  in `check_connection()` still return `(False, None)`. Errors and
  notifications must not expose tokens, URLs, response bodies, or redirect
  targets. Every adapter must pass the shared conformance suite in
  `tests/test_credential_provider_contract.py`. The current contract and its
  H-1/H-2/H-3 amendments are tracked in
  [issue #88](https://github.com/s-t-e-f-a-n/BillCollector/issues/88).

### Pull requests

- Small PRs: one focused change per PR.
- Target `main` — the latest branch of the public repository.
- The PR states the intended behaviour and how to verify it: the command to
  run and the expected result.

### Proof

- Every PR ships with a test or check that proves the behaviour: a regression
  scenario, a unit test, a schema validation, or a documented manual run.

### Security

- No secrets in logs, tests, or artifacts (recipes, config samples, test data,
  screenshots).
- No new network exposure (ports, services, outbound endpoints) without review.

### AI-assisted code

- AI-assisted code is welcome. Declare it in the PR. You remain responsible
  for it: correct, properly licensed, defensible in review.

## Local development

The [recipe author guide](doc/RECIPE_AUTHORING.md) includes a credential-free
example and a focused Chromium check. See the [quick start](doc/QUICKSTART.md)
and [symptom guide](doc/TROUBLESHOOTING.md) for daemon setup and diagnosis.

- `bash install_local.sh playwright` sets up the Python environment and
   Chromium (see [doc/DEVELOPMENT.md](doc/DEVELOPMENT.md) for debugging).
- Verify your change from the repository root:

  ```bash
  apps/.venv/bin/python tests/run_regression.py --ini tests/bc_regression.ini
  ```
