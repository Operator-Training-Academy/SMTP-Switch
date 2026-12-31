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
Maileroo remains SMTP-only for sending. Delivery tracking uses Maileroo's signed
webhooks. TurboSMTP remains SMTP-only because its transactional REST submission
contract is not included here.

## Delivery tracking

SMTP-Switch always records whether it queued, retried, or handed a message to a
provider. Provider delivery status is separate and stays unavailable until tracking
is enabled on that provider. Open **Providers → Edit → Delivery tracking**. For
SMTP-only providers the editor uses the saved preset or an exact match against
a built-in SMTP hostname. Webhook-only tracking needs no REST credentials.

Expand **Setup instructions** for the selected provider's steps and documentation.
Copy generated credentials before saving. Later edits show a placeholder; leave
the field blank to keep the stored secret. Changing the secret also requires
updating the other end of the connection.

| Provider | What to configure |
|---|---|
| SendPulse, Brevo, OneSignal | Custom header `X-Webhook-Secret` with the generated value, no prefix |
| SMTP2GO | `Authorization` with **Copy header value** (includes `Bearer `), or **Copy token** for a token-only field |
| Mailjet, Postmark | HTTP Basic: username `smtp-switch` and **Copy password**. For a full `Authorization` field use **Copy header value** instead. |
| Mailtrap, MailerSend, Maileroo | Paste the provider's signing secret into SMTP-Switch. The provider sends `Mailtrap-Signature`, `Signature` or `x-maileroo-signature` automatically. |
| Resend, AhaSend | Paste the complete signing secret including its prefix. Forward the provider's ID, timestamp and signature headers unchanged. |
| Mailgun | Paste the Webhook Signing Key. Mailgun signs the timestamp and token in the JSON `signature` object. |

Signed providers can save tracking before the signing secret exists. SMTP-Switch
then generates the webhook URL and leaves the secret unset. The dashboard shows
**Webhook pending secret**. Except for MailerSend, while the secret is missing the callback
URL answers `200 {"ok": true, "pending_secret": true}` and records nothing.
After the provider-issued secret is pasted, signature checks apply as usual.

For **MailerSend**, follow this order:

1. Enable tracking in SMTP-Switch and save with the signing secret blank.
2. Copy the public HTTPS URL to **MailerSend → Email → Domains → Manage → Webhooks**.
   Select activity events and save. MailerSend sends a signed
   [URL validation request](https://developers.mailersend.com/api/v1/account/webhooks#url-validation).
3. Reopen the provider editor. **Last URL validation** records a signed `webhook.test`
   ping, including when you edit an existing webhook. It does not confirm delivery.
4. Paste MailerSend's individual **Signing Secret** into SMTP-Switch and save again.
   Live events require that secret. MailerSend sets `Signature` automatically.
   SMTP-Switch matches `data.message_id` to the SMTP queue ID or API message ID.

For **Maileroo** (`smtp.maileroo.com`), check **Receive provider delivery updates**.
Save tracking, copy the webhook URL, then in Maileroo open **Events** and add that
URL. Paste the shared secret. Maileroo signs each JSON body with HMAC-SHA256 in
`x-maileroo-signature`. SMTP-Switch maps `failed` to a hard bounce and
`complained` to a complaint.

SMTP-Switch maps Resend `email.bounced` and `email.complained`, and AhaSend
`message.bounced`, to bounce or complaint status. OneSignal `message.push.sent`
test callbacks are acknowledged without recording a delivery status.

For **SendPulse**, open **Account settings → Webhooks → Add webhook**. Paste the
public HTTPS URL. Under [Additional headers → Add header](https://sendpulse.com/knowledge-base/app-directory/outgoing-webhooks#add-headers),
put `X-Webhook-Secret` in **Name** and the copied secret in **Value**. Leave
`X-Signature` to SendPulse. Choose events under **SMTP**, save both settings,
then use **Edit → Test request**. Reopen the provider editor to check **Last
webhook received**. This includes authenticated JSON tests; **Last matched
webhook** requires an event linked to a retained message.

For **Brevo** (`smtp-relay.brevo.com`), check **Receive provider delivery updates**.
Copy the URL and generated secret before saving. In Brevo, add a transactional
webhook using the public HTTPS URL and individual JSON events. Set the custom
header name to `X-Webhook-Secret` and paste the secret as its value, without a
`Bearer` prefix. Save the provider in SMTP-Switch before testing. Copying the URL
later preserves the secret. To replace it, choose **Regenerate secret**, copy it,
save, and update Brevo's header.

Check **Last matched webhook** in the editor after sending a message. Brevo must
report a matching SMTP queue identifier or original `Message-ID` and the envelope
recipient. Missing, rewritten or ambiguous IDs can prevent a match. HTTP 200 alone
does not confirm a match. SMTP queue IDs are never used as API lookup IDs.

Elastic Email's free plan has no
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
