# Contributing to BillCollector

Thank you for your interest in contributing. There are two ways:

- **Recipes** — the YAML browser automation for a web portal you use. The
  lowest barrier to entry, no code required: see
  [Configure BillCollector](README.md#configure-billcollector) in the README,
  and share your recipes. Recipes stay inside the closed safety surface of the
  [method contract](doc/RECIPE_METHODS.md#2-dispatch-model-the-playwright-surface)
  (deny-by-default method allowlist, control-word and document gates).
- **Code** — bug fixes, features, test coverage, and tooling.

## How development works

BillCollector is trunk-based with release tags:

- **`main`** is the latest branch of the public repository: the state the
  project publishes. You branch from it and target your PRs at it.
- **Release tags** (e.g. `v0.4`) mark validated releases.
- There is **no CI pipeline yet**: changes are validated in the [local
  regression test environment](README.md#local-regression-test-environment)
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

- The database schema, the control protocol, the recipe contract, and the exit
  codes are shared interfaces. A change to any of them is agreed in an issue
  before code; a PR that touches one references that issue.
- The recipe contract includes the closed safety surface
  ([doc/RECIPE_METHODS.md](doc/RECIPE_METHODS.md) section 2): a recipe may
  name only the allowlisted Playwright methods, `press` sends only
  `Enter`/`Tab`, locator targets must not name a blocklisted control word,
  and only `pdf`/`csv`/`xlsx`/`zip` downloads are archived. Expanding any of
  these sets is a contract change agreed in an issue — there is no
  per-recipe override.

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
  Chromium (see the README for debugging).
- Verify your change from the repository root:

  ```bash
  apps/.venv/bin/python tests/run_regression.py --ini tests/bc_regression.ini
  ```
