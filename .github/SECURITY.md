# Security Policy

BillCollector automates logins to personal web portals and retrieves
documents from them. Login data is read from your Vaultwarden/Bitwarden vault
at run time and substituted into the browser session in memory - credentials
never touch disk, the image, the logs, or the local database. Security
reports are treated with the care that model implies: please read this
policy before reporting.

## Supported versions

Security fixes are published on the default branch `main` and in the next
release tag. Published Docker images are rebuilt from validated releases;
update your daemon to the latest published image or tag after a security
fix is announced (via release notes and the Announcements discussion
category).

## Reporting a vulnerability

**Do not open a public issue for a security problem.** Use one of these
private channels instead:

1. **Preferred: private vulnerability report.** On this repository's
   *Security* tab, choose *Report a vulnerability*. This creates a private
   advisory visible only to you and the maintainer.
2. **Alternative:** a private message to the maintainer via the contact of
   the repository owner.

What to include:

- A concise description of the vulnerability and its impact.
- Steps to reproduce, or at least the affected code path.
- The affected version (release tag or commit).

What never to include: real credentials, real account data, or real
documents. Use test data. If you believe you have accidentally posted
credentials in an issue, comment, or log, use GitHub's *Remove sensitive
data* feature on that item and **rotate the credential** - treat anything
ever posted as compromised.

## What is in and out of scope

**In scope** - code in this repository:

- The daemon (apps/), the recipe engine, and the recipe method contract.
- The install and deployment scripts and Docker artifacts.
- The web UI.
- The recipe catalog validation tooling.

**Out of scope**:

- Vulnerabilities in third-party software you run (Docker, Vaultwarden,
  Chromium/Playwright, ntfy) - report those to the respective projects.
- Misconfigurations of your own environment. BillCollector is self-hosted
  and responsibility for your stack's hardening (network exposure, host
  security, vault access control) stays with you. The project's contribution
  rules explicitly prohibit new network exposure without review.

## Response

- Reports are acknowledged as soon as possible, targeting a few working days.
- Investigation and the fix stay private until a correction is available.
- Once fixed, a release note describes the fix without re-disclosing the
  report's details, and the reporter is credited (anonymously on request).
- The maintainer will never ask you for credentials, account access, or
  documents. If anyone claiming to act on this project asks for those, do
  not comply.
