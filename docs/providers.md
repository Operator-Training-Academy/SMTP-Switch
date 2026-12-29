# SMTP and REST delivery

Applications submit ordinary SMTP. Under **Providers → Add provider**, choose a preset,
enter one account's credentials, configure limits, then enable it. Existing SMTP-only
records need no changes. Dashboard secrets stay encrypted with `SMTP_SWITCH_MASTER_KEY`.

| Adapter | API input | Setup |
|---|---|---|
| [SMTP2GO](https://developers.smtp2go.com/reference/send-mime-email) | Base64 of the original MIME message, `fastaccept: false` | Key with MIME sending permission |
| [SendPulse](https://sendpulse.com/integrations/api/smtp) | Plain text and HTML body | OAuth client ID and client secret |
| [Brevo](https://developers.brevo.com/reference/sendtransacemail) | Plain text and HTML body | Transactional API key |
| [Mailjet](https://dev.mailjet.com/email/reference/send-emails/) | Plain text and HTML body | API key and secret key |
| [Mailtrap](https://api-docs.mailtrap.io/docs/mailtrap-api-docs/1cd36ca1ad66c-send-email) | Plain text and HTML body | Sending API token |
| [Resend](https://resend.com/docs/api-reference/emails/send-email) | Text, HTML, simple alternatives and file attachments | Sending API key |
| [Mailgun](https://documentation.mailgun.com/docs/mailgun/api-reference/openapi-final/tag/Messages/) | Plain text, HTML and file attachments | Sending API key and verified sending domain |
| [Elastic Email](https://elasticemail.com/developers/api-documentation) | Plain text and HTML body | API key |
| [AhaSend](https://ahasend.com/docs/api) | Plain text and HTML body | API key and account ID |
| [MailerSend](https://developers.mailersend.com/api/v1/email.html) | Plain text and HTML body | Sending API token |
| [Postmark](https://postmarkapp.com/developer/api/email-api) | Plain text and HTML body | Server API token |
| [EmailLabs](https://vercom.gitbook.io/emaillabs-api-docs/emails) | `content.text` / `content.html` on `POST /v2.1/email` | Application key, authorization key and SMTP account |
| [OneSignal](https://documentation.onesignal.com/reference/email) | Single HTML body or escaped plain text | App ID, App API key and explicit consent to create subscriptions for new addresses; API only |

Built-in adapters are fixed and reviewed. Choosing a preset fills its endpoint and
shows only the credentials that adapter needs. SMTP2GO can use the global, US, EU, EEA
or AU API host. Mailgun and Mailtrap can use their EU hosts. Mailtrap Test API reads
`/api/accounts` on `mailtrap.io` or `eu.mailtrap.io`; it does not call the send endpoint.
Mailtrap `bulk` uses the bulk API host; Postmark defaults to the `outbound` stream.
Maileroo and TurboSMTP remain
SMTP-only because their transactional REST submission contracts are not included here.

## Delivery tracking

SMTP-Switch always records whether it queued, retried, or handed a message to a
provider. Provider delivery status is separate and stays unavailable until tracking
is enabled on that provider. The editor generates a webhook URL and secret. Paste
both into the provider when it can use a webhook. Elastic Email's free plan has no
webhooks, so its delivery status has to come from its API. A bounce or deferral
after acceptance does not make SMTP-Switch send the message again.

## Unknown providers

A website alone is not enough to infer an API. **Discover API from OpenAPI** reads one
public HTTPS OpenAPI 3.x JSON document. It does not follow redirects, does not fetch
external `$ref`s, and does not send credentials. SMTP lookup is separate and uses DNS
SRV, Thunderbird ISPDB and provider autoconfig XML.

A selected operation is an untrusted draft. Save it disabled, then use **Test API** on
the provider card. That action asks for one recipient and sends a real email. After a
successful test, **Approve API** records the reviewed contract. Only an approved
contract can be enabled. Editing the endpoint, authentication or field mapping returns
it to draft and disables it. The dashboard cannot mark a contract approved by itself.

Choose **API first** or **SMTP first** for dual accounts. Use the credentials for the
same upstream account in both sections. A single provider ID shares quotas and concurrency;
separate IDs do not share counters. **Test API** calls a non-sending endpoint and may
require extra read permissions. It cannot prove the sender or key is authorized to send.

All API adapters require one envelope recipient matching the single visible To address
and an envelope sender matching From. Cc, Bcc, resent mail or envelope mismatches
need SMTP. Structured adapters also skip signatures, unsupported headers and MIME
structures. Use SMTP for strict header, bounce or MIME preservation. Incompatible
messages move to a compatible transport when available; configure an SMTP fallback
for general-purpose mail. An API-only pool can dead-letter incompatible submissions.

The gateway tries the alternate transport for an incompatible message or a known
connection/authentication failure before submission. Explicit account throttles
pause the entire account across restarts (`Retry-After`, default 60 seconds) and
allow the next account to take the message. Suppression and invalid recipient
responses stop delivery. Both transports have independent circuit breakers.

**Messages → uncertain** contains submissions interrupted during handoff, ambiguous
timeouts, malformed success responses and unconfirmed server errors. The gateway
retains the reservation and does not replay these. Use the attempt's submission ID,
provider ID when available, sender, recipient and timestamp to check provider activity.
Only after verification, confirm acceptance or explicitly retry. A retry creates a new
submission ID. Resend receives it as `Idempotency-Key` and OneSignal as `idempotency_key`.

## Local API simulator

Use the demo's **Local API** preset (loopback port 1027). Enter a scenario in the API key
field: `accept`, `deny`, `throttle`, `quota`, `reject`, `partial`, `error` or `timeout`.
For `timeout`, set the API timeout to one second. To exercise fallback, select API first,
use `deny` and configure SMTP at `127.0.0.1:1025`, plaintext, no credentials. Restrict the
test application to the local providers and run `.venv/bin/python -m tests.send_demo`.
Real presets send real mail. The simulator is excluded from production deployments.
