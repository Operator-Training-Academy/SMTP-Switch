# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project aims to
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html) once it reaches a
tagged release.

## 0.5.3 — unreleased

### Fixed

- MailerSend URL validation uses its documented test key during registration and
  updates. The editor shows the last URL test separately from delivery callbacks.
  Live events require the individual signing secret and match `data.message_id`.

## 0.5.2 — 2026-12-30

### Added

- Maileroo SMTP delivery tracking with HMAC-SHA256 webhook verification.

### Fixed

- Signed providers can save tracking before the webhook signing secret exists.
  The callback URL answers the provider's creation check and records nothing
  until the secret is pasted. This unblocks MailerSend webhook setup.
- Resend `email.bounced` and `email.complained`, AhaSend `message.bounced`, and
  OneSignal `message.push.sent` test callbacks are recognized.
- Tests lock the existing non-sending API probes for AhaSend, Brevo, Mailgun,
  MailerSend, and Postmark.

## 0.5.1 — unreleased

### Added

- Provider-specific webhook instructions, copyable header names and values,
  and separate timestamps for received and matched callbacks. Signed callbacks
  use provider-issued keys; Mailjet and Postmark support HTTP Basic authentication.

### Fixed

- SMTP-only providers retain their tracking settings across edits. Older records
  can recover the preset from an exact SMTP hostname match, including Brevo.
- Provider cards show the tracking mode. The editor separates URL copying from
  secret rotation and shows the most recent matched webhook.
- Webhooks now match accepted submissions by provider and message identifier,
  checking the recipient when supplied. Ambiguous matches are ignored. SMTP
  queue IDs are kept out of REST polling. Invalid webhook credentials return 401.

## 0.5.0

### Added

- Each message keeps an SMTP-Switch status and a separate provider delivery status.
  The Messages status column is an icon computed from both, with the exact text in
  the following columns. Provider tracking stays unavailable until that provider's
  webhook is configured. A later provider event never causes another send.
- Provider editors include delivery tracking. Enabling it generates a webhook URL
  and secret. Elastic Email is polling-only on the free plan.

### Fixed

- Test API now has a non-sending check for AhaSend, Brevo, Mailgun, MailerSend, and
  Postmark. Probe URLs include the account ID and domain. Discovered providers do
  not get a guessed live probe.

## 0.4.3

### Fixed

- Mailjet Test API checks `GET /v3/REST/sender` and Elastic Email Test API checks
  `GET /v5/domains`. Neither probe calls a live send endpoint. Elastic Email sending
  stays on API v5.

### Changed

- Provider cards are more compact. The list can be sorted by routing priority, name,
  or least remaining daily or monthly quota.

## 0.4.2

### Fixed

- Mailtrap Test API follows the selected region. An EU token is checked at
  `https://eu.mailtrap.io/api/accounts` instead of the global host, which rejects it.
  SMTP2GO's non-sending echo probe uses the same regional host as sending.

## 0.4.1

### Fixed

- Adding a provider no longer fails when the dashboard script expects an adapter
  select. The adapter field stays hidden, and the provider script URL includes the
  release version so a proxy cannot keep the old file.

## 0.4.0

### Added

- Provider-driven API setup. A preset shows its endpoint and only the credentials
  that adapter requires, instead of an internal adapter selector.
- OpenAPI discovery for unknown providers. Discovery reads one public HTTPS OpenAPI
  3.x JSON document, does not follow redirects or external `$ref`s, and never sends
  credentials. A selected operation is saved disabled as a draft.
- Discovered-API review lifecycle: draft, one explicit real-email test, approval,
  then enablement. Contract edits restart the review, and the dashboard cannot mark
  a contract approved by itself.
- SMTP2GO US, EU, EEA and AU endpoint selection, plus Mailgun and Mailtrap region
  previews, in the provider form.

### Changed

- EmailLabs now uses the documented `POST /v2.1/email` contract: application and
  authorization keys, SMTP account, nested `content`, and the recipient message ID.
- Provider and discovery tests cover built-in endpoint, authentication and response
  checks, plus OpenAPI path and reference restrictions.

### Fixed

- Discovered APIs can no longer be enabled before approval, including by submitting
  `state: approved` directly.

## 0.3.0 — 2026-12-22

### Added

- Shared-network PostgreSQL by default, optional bundled PostgreSQL 18 and SQLite, offline
  migration with verification, transactional quota locks and database diagnostics.

- First-run administrator enrollment, application guides and credentials, per-application
  quotas, routing restrictions and message filters.
- Encrypted dashboard providers, provider discovery, connection tests, YAML import,
  recipient accounting and monthly reset dates through the last day of the month.
- Local demo with two SMTP sinks and a development Compose override.
- Fixed-origin transactional REST adapters for SMTP2GO, SendPulse, Brevo, Mailjet,
  Mailtrap, Resend, Mailgun, Elastic Email, AhaSend, MailerSend, Postmark, EmailLabs,
  and OneSignal. The dashboard now collects and encrypts the credentials each adapter
  requires, with adapter-specific submission and response validation.
- Provider API regression coverage for credential requirements, request payloads and
  confirmed acceptance or rejection responses.

### Changed

- Production Compose pulls from GHCR. A separate release-tag workflow validates the
  tag against source and documentation versions, smoke-tests Linux AMD64 and ARM64
  before publication, and keeps image builds out of normal CI. Both host ports
  default to loopback.
- Upgrades require a persistent `SMTP_SWITCH_MASTER_KEY`. To retain file-managed
  providers, enable the optional YAML mount. The sample is now in `docs/examples/`.
- The proxy Compose override no longer advertises `SMTP_HOSTNAME`. The SMTP network
  override exclusively provides that alias, allowing Nginx Proxy Manager dashboard
  access and SMTP application traffic to use separate Docker networks.
- Provider and networking documentation now describe the supported REST adapters,
  required credentials, and the isolated proxy/SMTP Compose layout.

## 0.1.0 — initial alpha

Initial public alpha. Core functionality is in place and covered by tests; not yet
proven at scale. See [Current project status](README.md#current-project-status).

### Added

- SMTP ingress server (`aiosmtpd`) on port 2525: source-IP allowlist (CIDR), SMTP
  AUTH with per-sending-service accounts (argon2id), optional STARTTLS with an
  option to require it before AUTH, configurable max message size, `SMTPUTF8`.
- Store-and-forward pipeline: every message is spooled to disk and written to SQLite
  before it is acknowledged.
- Durable retry queue: single-producer claim, worker pool, roughly-exponential
  jittered backoff bounded by `max_attempts` and `max_age_hours`, orphan recovery on
  startup.
- Priority-ordered provider routing with in-cycle failover (`failover_per_tick`).
- Per-provider rate limiting: sliding windows (`per_second` / `per_minute` /
  `per_hour`), fixed period counters (`per_day` / `per_month` with configurable
  `month_reset_day`), and `max_concurrent`. Reservations are taken before the
  outbound connection.
- Per-provider circuit breaker (closed / open / half-open), persisted to SQLite.
- Dead-letter state that retains the message body and full per-attempt log; requeue
  and `.eml` download from the dashboard/API.
- Retention sweep for old `sent` and `deadletter` messages and their spool files.
- Prometheus metrics at `/metrics`; `/healthz` endpoint.
- Server-rendered dashboard and a JSON REST API under `/api` (message inspection,
  requeue/delete, provider enable/disable, breaker reset, sending-account
  management). Live provider enable/disable persisted to the database.
- `smtp-switch-admin` CLI for headless bootstrap of dashboard logins and sending
  accounts.
- Structured JSON logging (`structlog`).
- Docker image (multi-stage, non-root, pinned base) and a single-node Docker Compose
  example.
- GitHub Actions CI: `ruff`, `mypy`, `pytest`, image build, and a container smoke
  test.
