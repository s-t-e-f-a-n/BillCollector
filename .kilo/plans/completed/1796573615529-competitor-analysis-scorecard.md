# Plan: competitor analysis + value-scorecard re-anchoring

## Context & decision

- **Decision (user-confirmed 2026-12-06): "Full proposal."** Add a new value
  category **Safety & non-interference**; re-anchor the scorecard's comparables
  to the real competitor set; re-score Onboarding 35→30, Provider coverage
  45→40, End-user UX 60→55; keep Recipe contributor UX 70 / Foundation 75 /
  Security 80 / Reliability 85; remove no category; write the full analysis to
  a new `.private/competitor-analysis.md`.
- **Source of the analysis:** live READMEs fetched 2026-12-06 (PaperPull,
  papermill, paperless-bank) + market search (GetMyInvoices, DocGenie, enterprise
  RPA) + BC's own `README.md` and `doc/RECIPE_METHODS.md`.
- **Key verified finding:** BC's C3 recipe gate is a **method-validity**
  allowlist (rejects unknown/invalid Playwright calls) — **not** an
  action-safety guarantee. A recipe `get_by_role(button, name="Pay now") →
  click` is a *valid* Playwright chain, so it passes C3 and runs. PaperPull, by
  contrast, ships an enforced **"read-only by construction"** guarantee. This is
  what justifies the new **Safety** category (BC = lag).
- This is a **doc-only** change (no source). It is independent of the triage
  plan's pending Task 3 (queue) and Task 4 (#52 draft); it edits only the
  "Value categories" + "Value scorecard" sections.

## Deliverable 1 — create `.private/competitor-analysis.md` (NEW file)

The `.private/` dir currently holds only `notes.txt`. Create the file with the
content below, verbatim.

```markdown
# BillCollector — competitor analysis

Date: 2026-12-06 · Status: reference analysis for the v0.7 value scorecard
Scope: what BC is, the comparable tool set (open + closed source), per-competitor
README diffs, a feature matrix, and the scorecard impact. Private working
document (`.private/`); not published to the GitHub mirror.

## 1. What BillCollector is (for a self-contained comparison)

BC is a self-hosted daemon + web UI that, on a per-task cron schedule, logs in
to personal web portals (bank, utility, telco, insurance), downloads the
documents (invoices, statements, notices) they hold, and hands them to a local
folder for consumption by a DMS such as Paperless-ngx.

- Automation: Playwright/Chromium driven by a declarative YAML **recipe** per
  portal (a chain of Playwright locator/action methods), validated by a schema +
  a method contract (C3).
- Credentials: read from Vaultwarden at run time via the Bitwarden API,
  substituted in memory; never written to disk, the image, or the DB. No
  telemetry; opt-in ntfy push only.
- Human-in-the-loop: a stuck step (3 failed attempts), a failed download, or a
  `wait_user` step **pauses** the run, stores a machine-readable pause context,
  pushes an ntfy deep link, and exposes a live noVNC browser view + a "Copilot"
  intervention page (screenshot, numbered elements, click/fill/press actions,
  resume/cancel). A manual-mode task runs a user-driven browser session that can
  capture a recipe proposal.
- State: every run's steps, found elements, and result are recorded in SQLite.
- Safety model: download-centric design + bounded collection actions + a C3
  method-*validity* gate. (No enforced action-*safety* guarantee — see §3.)

## 2. The comparable set

No tool matches all of BC's properties at once. The comparables cluster into
five groups.

### 2.1 Open source — multi-portal, self-hosted (the real peer set)

**PaperPull** (`rheeloaded/paperpull`, AGPL-3.0, Python; desktop Win/macOS +
Docker "PaperPull Server").
- 101 supported providers, US-centric plus ~10 German (Amazon Visa/Openbank Pay,
  BBVA, DKB, 1822direkt, ING, Renault Bank, Raisin, Scalable, Sparkasse Pforzheim
  Calw, Trade Republic, Consorsbank).
- Core design: **you sign in yourself** in a real browser window (password, 2FA,
  device approval), then PaperPull attaches over CDP and **only reads /
  downloads**. It stores no password; the provider's own profile holds the
  session.
- **"Read-only by construction"** (a headline trust feature): every app carries a
  `FORBIDDEN_CONTROL_RE` blocklist (pay/transfer/buy/sell/delete/change), an
  optional `is_safe_control()`, a document allowlist `SAFE_DOC_CONTROL_RE`,
  deny-by-default, a host allowlist, and a repo-wide test that checks every app's
  guard.
- Turns PDFs into **spreadsheets** (receipt line items; statement transactions,
  checked against printed balances).
- State: three plain-text files (`discovery.json`, `progress.json`, a document
  index CSV); `downloaded_ok` is sticky and keyed to the document (not the file),
  so a re-run is safe even after deleting PDFs.
- A per-provider "Record a trip" capture for shell providers; a control panel
  (Accounts page: per-provider status + one button), a welcome screen with a
  sample archive, and a 77-second demo.
- Free (sponsor/Ko-fi), AGPL-3.0; signed desktop build optional.

**papermill** (`DASPRiD/papermill`, BSD-2, Rust; CLI, prebuilt binaries).
- 2 portals (Vodafone DE, O2 DE). A `Source` (portal) → `Sink` (Paperless-ngx or
  filesystem) model, both instanced; a binding holds per-sink metadata.
- Credentials in the OS keyring; the setup wizard verifies them against the live
  portal before saving.
- State: SQLite, one row per `(source, sink, invoice)` → rerun-safe and
  backfill-clean. Cron-friendly; Ctrl-C finishes the in-flight invoice.
- `papermill-trace` companion captures Chromium network traffic for
  reverse-engineering a portal.
- No daemon UI, no human-in-the-loop, no declarative recipe/trainer (a portal is
  a code `Source` trait, not a shareable YAML).

**paperless-bank** (`jabbrwcky/paperless-bank`, MIT, Go; single binary).
- Fetches documents from bank inbox/postbox **APIs** (Comdirect today) →
  Paperless-ngx. Uses the bank API, not browser automation.
- State lives in Paperless-ngx (documents present by original filename are
  skipped) → rerun-safe; a per-bank sync watermark is a performance optimization.
- `auth` walks the TAN challenge (P_TAN, photoTAN push, M_TAN/SMS) and caches a
  token so `sync` runs unattended; `serve` adds interval sync + a localhost web
  UI to complete an auth challenge, with an explicit opt-in `--auto-reauth` for
  triggering a real login.
- No persistent DB (state via Paperless); single-user; out of scope for
  classification beyond bank metadata.

### 2.2 Open source — single-portal one-offs (the long tail)

Each does BC's job for **one** portal, without scheduling + vault + HITL + recipe
portability:
- `cbrand/vodafone-billing-downloader` (Go, MIT) — vodafone.de → dir or Paperless.
- `OllieJC/oebd` (Python, Unlicense) — Octopus Energy; Docker daemon mode; built
  for Paperless.
- `wesleyzloza/nicor-bills` (Node, MIT) — Nicor Gas/Southern Co bulk bills.
- `uragit/bill-download` (Ruby/WaTiR, GPL-3.0, ~2013) — per-utility scripts (PGE,
  NV Energy, Comcast, CallCentric, AT&T).
- *(Namesake, not a competitor: `Mohit7982/BillCollector` — a different,
  less-developed Python repo that shares the name.)*

### 2.3 Closed source — cloud SaaS ("set and forget"; they hold the credentials)

**GetMyInvoices** (getmyinvoices.com, EU).
- "10,000+ supported online portals, 50+ integrations, 20,000+ customers, 10+
  years." Checks accounts on a schedule, downloads statements automatically.
- Login details "stored encrypted and cannot be viewed by GetMyInvoices staff"
  (server-side). Export as file or file+metadata.
- The most direct *product* competitor in the EU/DE on the "stop manually
  downloading from portals" value prop — but **cloud-hosted, not local-first**.

**DocGenie** (docgenie.cloud).
- "Automatically fetch bank statements & bills from thousands of institutions.
  No logins, no 2FA codes." Connect accounts; they retrieve + categorize + store
  in their cloud. Same "autopilot" pitch, cloud, credentials server-side.

### 2.4 Closed source — enterprise RPA (general-purpose; build this workflow)

**UiPath**, **Microsoft Power Automate**, **Automation Anywhere**, **Blue Prism**
(and regional: GenRPA/Jinbay, ElectroNeek, MuleSoft RPA).
- Multiple published case studies are exactly BC's use case: bot logs into a bank
  portal → downloads the statement → parses → reconciles, scheduled via an
  orchestrator, 2FA modeled as a wait step or SMS/push gateway, credentials from
  an orchestrator credential store.
- Can do BC's job, but you build a workflow per portal (visual XAML, not
  declarative YAML), it's desktop/orchestrator-centric and enterprise-priced. BC
  is a purpose-built, lightweight, self-hosted single-purpose version.

### 2.5 Substrate + downstream (not collector comparables)

- **Playwright / Selenium / Scrapy, Apify / Browserless** — the technology BC is
  built on (and that a user could hand-roll); they provide no scheduling, vault
  integration, HITL, or recipe system.
- **Paperless-ngx** — BC's delivery target. It ingests from a watch folder +
  email/IMAP but does **not** log into portals → a complement, not a collector
  comparable.

## 3. Per-competitor README diffs (what moves the scorecard)

- **PaperPull — read-only-by-construction.** BC has no equivalent. BC's C3 gate
  rejects *invalid* methods but not a *valid-but-dangerous* click; a recipe
  `get_by_role(button, name="Pay now") → click` would pass validation and be
  executed. PaperPull blocks dangerous control words + requires a document
  allowlist + deny-by-default + a repo-wide test. → drives the new **Safety**
  category (BC lag).
- **PaperPull — spreadsheets / data export.** BC is document-only (PDF → DMS). A
  distinct value BC does not offer; not a category to add, but a positioning
  difference (BC is the DMS play, not the data play).
- **PaperPull — 101 providers incl. ~10 German; no per-portal binary gate.** BC
  has 7 (+5 in queue → 12), EU/DE-centric, per-portal binary, no discovery. →
  lowers **Provider coverage**.
- **PaperPull — desktop control panel + welcome/sample + demo + 3-step install.**
  A polished end-user bar BC's web UI doesn't fully meet (no visual health
  center). But BC's live noVNC + session page + step screenshots are a
  differentiator PaperPull's interactive model doesn't show. → **End-user UX**
  mid.
- **PaperPull — interactive sign-in (no unattended login).** BC's scheduled
  unattended login + HITL fallback is the inverse: BC automates the login
  PaperPull leaves to you, and adds a recoverable pause. BC's core differentiator
  vs the closest OSS peer.
- **GetMyInvoices — zero-config SaaS + ~10k EU portals + server-side creds.** Sets
  a high onboarding bar (BC needs a 3-service compose stack + exact vault naming +
  first-run manual session). → lowers **Onboarding**. Also the clearest statement
  of the local-first trade-off: BC's privacy posture is the reason onboarding is
  heavier.
- **papermill / paperless-bank — portal→Paperless, rerun-safe, keyring/API creds,
  TAN handling.** Architecturally the same shape as BC (source → Paperless sink,
  rerun-safe) but single/2-portal, no daemon UI, no HITL, no declarative recipe.
  Confirms "rerun-safe / dedup" is table stakes (BC's Reliability edge is
  crash-recovery + resume + C4–C8 contract, not dedup alone).
- **UiPath et al. — the general-purpose ceiling.** BC is a purpose-built,
  self-hosted, recipe-shareable subset of what an RPA bot would do for this one
  workflow, without the enterprise cost or per-portal build.

## 4. Feature matrix

| Dimension | BillCollector | PaperPull | papermill | paperless-bank | GetMyInvoices | RPA (UiPath) |
|---|---|---|---|---|---|---|
| Scheduled unattended login | Yes (per-task cron) | No (you sign in each run) | Yes (cron) | Yes (serve) | Yes (server-side) | Yes (orchestrator) |
| Credential handling | Vaultwarden at runtime, never to disk | No stored password (session profile) | OS keyring | Config + token cache | Encrypted, server-side | Orchestrator store |
| Human-in-the-loop | Pause + noVNC + ntfy deep link + resume | You are the loop | No | Web UI for auth challenge | No | Wait steps / SMS gateway |
| Enforced read-only guarantee | No (C3 = method-validity) | Yes (blocklist+allowlist+test) | No | n/a (API, download-only) | n/a (retrieval only) | Depends on bot |
| Declarative recipe / extensibility | YAML + schema + C3 + trainer | `provider_site.py` + Record a trip | Code `Source` trait + trace | Code `DocumentSource` trait | None | Visual workflow (XAML) |
| Community registry / sharing | Planned (recipe library) + PR model | Issues/PRs, contributor apps | PRs | PRs | None | Marketplace |
| Paperless-ngx delivery | Yes (consumer + download folder) | Yes | Yes (sink) | Yes | Via integrations | Custom |
| Data / spreadsheet export | No (docs → DMS) | Yes | No | No | Some | Custom |
| Local-first / self-hosted | Yes | Yes (desktop + Docker) | Yes (binary) | Yes (binary) | No (cloud) | On-prem possible |
| UI / dashboard | 5-page web UI + session page | Desktop control panel + server web | None (CLI) | Minimal (serve status) | SaaS dashboard | Orchestrator console |

## 5. Scorecard impact (v0.7, 2026-12-06)

- **Comparables anchor** re-pointed to the set in §2. Paperless-ngx reclassified
  as downstream DMS, not a collector comparable.
- **New value category: "Safety & non-interference"** — end users/self-hosters who
  hand over live financial logins; assurance the tool never pays/transfers/
  deletes/changes a setting. BC = **lag (25)**: no enforced read-only guarantee
  (no control-word blocklist, no document allowlist, no deny-by-default, no
  repo-wide safety test). Actionable as a recipe-contract extension.
- **Re-scores** (against the new comparables): Onboarding 35→30; Provider
  coverage 45→40; End-user UX 60→55. Kept: Recipe contributor UX 70, Foundation
  75, Security 80, Reliability 85.
- **Focus reading:** Onboarding (30) + Provider coverage (40) remain growth
  constraints; **Safety (25) is a new third gap**.

## 6. Sources (fetched 2026-12-06)

- PaperPull — https://github.com/rheeloaded/paperpull (README, provider table,
  SECURITY.md refs)
- papermill — https://github.com/DASPRiD/papermill (README)
- paperless-bank — https://github.com/jabbrwcky/paperless-bank (README,
  Architecture.md refs)
- GetMyInvoices — https://www.getmyinvoices.com (portal pages, "proven
  performance" stats)
- DocGenie — http://docgenie.cloud/
- RPA use cases — UiPath community + bank statement download/reconciliation case
  studies; Power Automate; Automation Anywhere; Blue Prism; GenRPA/Jinbay
- BC baseline — README.md, doc/RECIPE_METHODS.md (C3 method contract),
  .kilo/plans/completed/1796565013382-post-v07-community-triage.md (scorecard)
```

## Deliverable 2 — scorecard edits in `.kilo/plans/completed/1796565013382-post-v07-community-triage.md`

Apply **only** the four edits below. Do not touch the plan's Task 1–5 status
rows, the queue table, or the #52 draft section.

### Edit A — "Value categories" table: add a Safety row

After the `| Foundation | ... |` row, add:

```
| Safety & non-interference | end users + self-hosters who hand over live financial logins: assurance the tool never pays, transfers, deletes, or changes a setting |
```

### Edit B — scorecard scale / comparables anchor

Replace:

```
tools. Comparables: Paperless-ngx (+ mail/forwarded ingestion), personal
Playwright scrapers (single portal, no daemon), commercial doc-AI (cloud
OCR/ingestion). No direct equivalent does scheduled portal collection +
Paperless delivery.
```

with:

```
tools. Comparables (full analysis in `.private/competitor-analysis.md`):
PaperPull (OSS, 101 providers, interactive-login CDP attach, read-only-by-
construction, spreadsheets; US + DE), papermill (OSS, 2 DE telco portals,
CLI→Paperless, OS-keyring creds), paperless-bank (OSS, Comdirect bank-API→
Paperless, TAN handling), single-portal scripts (vodafone-billing-downloader,
oebd, nicor-bills), GetMyInvoices (cloud SaaS, ~10k EU portals, creds stored
server-side), DocGenie (cloud SaaS, multi-institution), enterprise RPA (UiPath
/ Power Automate / Automation Anywhere / Blue Prism). Paperless-ngx is the
downstream DMS, not a collector comparable. No comparable combines scheduled
unattended login + local-first + human-in-the-loop + declarative recipes +
Paperless delivery.
```

### Edit C — scorecard table: re-score 3 rows + add Safety row

- **Onboarding row** — change `35` → `30`, and append to the Evidence cell:
  `; PaperPull ships a 3-step desktop installer + sample archive, GetMyInvoices is zero-config SaaS`.
- **Provider coverage row** — change `45` → `40`, and append to the Evidence cell:
  `; PaperPull ships 101 (incl. ~10 German), GetMyInvoices ~10k`.
- **End-user UX row** — change `60` → `55`, and set the Evidence cell to:
  `five-page Web UI, status badges, ntfy deep links, pause/intervention page, live noVNC + step screenshots; gaps: no visual health center, no data/spreadsheet export, YAML recipe editing; PaperPull ships a polished desktop control panel + status view`.
- **After the `| Reliability | 85 | ... |` row**, add:

```
| Safety & non-interference | 25 | download-centric design + bounded collection actions + C3 method-validity gate, but **no enforced read-only guarantee** (no control-word blocklist, no document allowlist, no deny-by-default, no repo-wide safety test); a valid-but-dangerous click (e.g. "Pay now") would pass C3 and run; PaperPull markets read-only-by-construction | **lag** — new gap from competitor analysis; actionable as a recipe-contract extension |
```

### Edit D — "Focus reading": add Safety to the Invest bullet

Replace the first Invest bullet with:

```
- **Invest** — Onboarding (30) and Provider coverage (40) remain the growth
  constraints; **Safety (25) is a new third gap** the competitor analysis
  reveals — the enforced read-only guarantee is a marketed trust feature
  PaperPull has and BC lacks (no control-word blocklist / document allowlist /
  deny-by-default / repo-wide safety test); actionable as a recipe-contract
  extension. Coverage has a roadmap answer (recipe library, phased); onboarding
  currently has none (paperpull phases 1/4 are out of scope for now; the recipe
  library contributes partially via provider discovery).
```

## Tasks

1. Create `.private/competitor-analysis.md` with the exact content of
   Deliverable 1 (the fenced markdown block above).
2. Apply Edits A–D to
   `.kilo/plans/completed/1796565013382-post-v07-community-triage.md` (verify each
   `oldString` matches before replacing).
3. Housekeeping: add this plan to the **Active** section of
   `.kilo/plans/README.md` (note: competitor analysis + scorecard re-anchoring;
   adds Safety gap).
4. Commit via the dev-commits skill (doc-only), push to `origin/dev`.

## Validation

- `.private/competitor-analysis.md` exists, renders, and its §5/§6 cross-referenced
  paths resolve (it references the triage plan path and `doc/RECIPE_METHODS.md`).
- Triage plan: the value-categories table has **8** rows (7 + Safety); the
  scorecard table has **8** rows with scores 30 / 40 / 55 / 70 / 75 / 80 / 85 / 25
  (Onboarding / Provider coverage / End-user UX / Recipe-UX / Foundation /
  Security / Reliability / Safety).
- The comparables anchor line now names the competitor set and reclassifies
  Paperless-ngx as downstream DMS; the Focus reading names Safety (25) as a third
  Invest gap.
- No task-status rows, the queue table, or the #52 draft section in the triage
  plan were changed.
- `git diff --stat` shows only: the new `.private/competitor-analysis.md`,
  `1796565013382-post-v07-community-triage.md`, and `.kilo/plans/README.md`.

## Out of scope

- Actually **implementing** the read-only guarantee in BC (control-word blocklist /
  document allowlist / repo-wide safety test) — a separate recipe-contract feature
  lane / roadmap item, not this doc task.
- Removing any existing value category (none proposed).
- Re-scoring Recipe contributor UX / Foundation / Security / Reliability (kept as-is).
- Changing the triage plan's pending Task 3 (queue) or Task 4 (#52 draft).
```
