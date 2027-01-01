# BillCollector

![BillCollector EyeCatcher](doc/BillCollector_EyeCatcher.jpg)

> BillCollector is the automated front end for processing important documents in personal web portals that previously had to be tediously downloaded by hand: invoices and documents that service providers store in their online accounts are retrieved automatically and stored locally in a download folder, ready to be consumed by a document management system like Paperless-ngx.

## Features

- **Self-hosted daemon with a web UI** - schedules each task on its own cron expression, supervises every run, and needs no shell access to the daemon.
- **Live run view** - every run is watchable live over noVNC in the browser, with the executing recipe step highlighted as the run advances.
- **Pause and step in** - a run that fails pauses and asks for your help: solve the CAPTCHA, click the right element, repair the recipe in the editor, and resume.
- **Recipe catalog + Contribute / Push** - verified maintainer and community recipes with run evidence; publish your own through the quality-gated one-click or copy-paste PR paths.
- **Credential-provider contract** - Vaultwarden / Bitwarden remains the default adapter, with a provider-neutral interface for future credential providers; login data is fetched at run time and substituted into the browser session in memory.
- **Optional Yily credential provider** - the daemon can read per-task credentials from Yily with a host-side read-only PAT; Vaultwarden remains the default.
- **Manual tasks** - for portals that cannot be automated: a user-driven browser session over noVNC, with optional capture that trains a recipe proposal.
- **Optional ntfy notifications** - opt-in pushes with deep links to the live session; run your own push server in the same stack if you like.
- **Docker** - a reference Compose service with a pinned seccomp profile, and a one-command installer for the published image.

## How it works

Your server runs the BillCollector daemon (in Docker), which exposes a download folder to the server's file system. For each scheduled run, the daemon gets the secret login data through the selected credential-provider adapter (Vaultwarden by default), drives a Chromium browser (via Playwright) through the service provider's online portal following the configured YAML recipes, and downloads the documents. Every step of every run is recorded in a local SQLite database (`apps/db/bc.db`) - the method chain that was executed, the interactive elements that were found, and the result - which makes failed runs diagnosable and is the foundation for the planned self-healing features.

![BillCollector Ecosystem](doc/BillCollector.svg)

## Your data stays local

BillCollector runs entirely on your hardware and keeps your data there:

- **Credentials never touch disk or the image.** Login data is read from your Vaultwarden vault at run time through the Bitwarden API and substituted into the browser session in memory; nothing is written into the image, the download folder, or the local database.
- **No telemetry.** The daemon sends no usage, run, or diagnostic data anywhere. Its only outbound calls are to the portals it collects from, your vault API, and - when you opt in - the ntfy push server.
- **Notifications are opt-in.** A fresh installation sends no pushes; you enable them by setting an ntfy topic in Settings, and you can run your own push server instead of the public ntfy.sh.
- **Your documents stay yours.** Collected documents land in a local download folder you own, ready for consumption by your own document management system.

## Quick Start

Prerequisites (details in [doc/PREREQUISITES.md](doc/PREREQUISITES.md)):

- A Docker environment with the Compose plugin.
- A self-hosted Vaultwarden (or Bitwarden) vault with its `bw serve` API, unlocked.
- Optionally, public HTTPS for account management: Duck DNS + Nginx Proxy Manager + Let's Encrypt.

Vaultwarden remains the default and Yily is the optional registered credential-provider adapter. The generic contract preserves its existing configuration and exact task identity while allowing future providers to be added without rewriting runner or UI call sites. Onboarding and Settings explain missing host tokens and sanitized Yily connection failures without exposing credentials.

Chromium's sandbox is required by the daemon: the reference Compose service includes a pinned seccomp profile (see [doc/CHROMIUM_SANDBOX.md](doc/CHROMIUM_SANDBOX.md)).

Install (full walkthrough in [doc/QUICKSTART.md](doc/QUICKSTART.md)):

- **Run the published image** - one command, no clone and no local build:

  ```bash
  mkdir billcollector && cd billcollector
  curl -fsSL https://raw.githubusercontent.com/s-t-e-f-a-n/BillCollector/main/install_published_image.sh | bash
  ```

- **Build from source** - clone the repository and build the image:

  ```bash
  git clone https://github.com/s-t-e-f-a-n/BillCollector.git
  cd BillCollector
  docker compose up -d --build
  ```

First launch: open the UI (default `http://<your-host>:8766/`), walk the onboarding wizard (credential provider, tasks, first run - every step is skippable), and add a task from the dashboard. A failed or paused run? See [doc/TROUBLESHOOTING.md](doc/TROUBLESHOOTING.md).

## Documentation

| File | Description |
|---|---|
| [doc/PREREQUISITES.md](doc/PREREQUISITES.md) | Docker, Vaultwarden, and the optional public-HTTPS setup (Duck DNS + Nginx Proxy Manager + Let's Encrypt). |
| [doc/QUICKSTART.md](doc/QUICKSTART.md) | Install the daemon (published image or from source), start it, and check the first run. |
| [doc/CONFIGURATION.md](doc/CONFIGURATION.md) | Daemon mode and environment variables, the credential-provider contract, Vaultwarden/Bitwarden, the per-service config (INI, vault item, recipe), and ntfy notifications. |
| [doc/WEB_UI.md](doc/WEB_UI.md) | What every UI page does: login, onboarding, dashboard, tasks, recipes, the live session, downloads, and settings. |
| [doc/MANUAL_TASKS.md](doc/MANUAL_TASKS.md) | Manual-mode tasks: user-driven browser sessions over noVNC, and capture into recipe proposals. |
| [doc/MIGRATION.md](doc/MIGRATION.md) | Moving a cron setup to the daemon, and the deprecated legacy batch mode. |
| [doc/DEVELOPMENT.md](doc/DEVELOPMENT.md) | Local development: the F5 debug workflow, the regression test environment, Docker build checks, and deployment. |
| [doc/RECIPE_AUTHORING.md](doc/RECIPE_AUTHORING.md) | Authoring, training, testing, and publishing YAML recipes. |
| [doc/RECIPE_METHODS.md](doc/RECIPE_METHODS.md) | The closed recipe method contract: the allowed Playwright surface and validation rules. |
| [doc/SAFE_LOGIN.md](doc/SAFE_LOGIN.md) | The phased `login` step and the budget that blocks repeated login failures. |
| [doc/DOWNLOAD_RECOVERY.md](doc/DOWNLOAD_RECOVERY.md) | Download delivery states, retry, recovery, and the consumer contract. |
| [doc/NOTICE_IDENTITY.md](doc/NOTICE_IDENTITY.md) | The opt-in notice-identity deduplication for PDF revisions. |
| [doc/REPLACEMENT_CALENDARS.md](doc/REPLACEMENT_CALENDARS.md) | The `replacement_calendar` action for monthly replacement calendars. |
| [doc/CHROMIUM_SANDBOX.md](doc/CHROMIUM_SANDBOX.md) | Chromium sandbox prerequisites and isolated checks (the pinned seccomp profile). |
| [doc/BOURSE_DIRECT_ADAPTER.md](doc/BOURSE_DIRECT_ADAPTER.md) | The trusted Bourse Direct adapter boundary. |
| [doc/vault_transport.md](doc/vault_transport.md) | Why `VAULT_HOST` is no longer used: in-process DNS vetting of the vault API. |
| [doc/TROUBLESHOOTING.md](doc/TROUBLESHOOTING.md) | Symptom guide for failed, paused, and stuck runs. |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to contribute recipes and code: rules, proof, security. |
| [CHANGELOG.md](CHANGELOG.md) | History of feature updates and changes. |

## Contributing

Contributions are welcome in two ways: share recipes for the web services you use (no code required), or contribute code. The contribution rules (ownership, shared interfaces, PR requirements, proof, security, AI-assisted code) and the ways to help are in [CONTRIBUTING.md](CONTRIBUTING.md).

## License

BillCollector is licensed under the MIT License - see [LICENSE](LICENSE).
