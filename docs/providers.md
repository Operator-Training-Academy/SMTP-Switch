# SMTP and REST delivery

Applications submit ordinary SMTP. Under **Providers → Add provider**, choose a preset,
enter one account's credentials, configure limits, then enable it. Existing SMTP-only
records need no changes. Dashboard secrets stay encrypted with `SMTP_SWITCH_MASTER_KEY`.

| Adapter | API input | Setup |
|---|---|---|
| [SMTP2GO](https://developers.smtp2go.com/reference/send-mime-email) | Base64 of the original MIME message, `fastaccept: false` | Key with MIME sending permission |
| [Resend](https://resend.com/docs/api-reference/emails/send-email) | Text, HTML, simple alternatives and file attachments | Sending API key |
| [OneSignal](https://documentation.onesignal.com/reference/email) | Single HTML body or escaped plain text | App ID, App API key and explicit consent to create subscriptions for new addresses; API only |

Choose **API first** or **SMTP first** for dual accounts. Use the credentials for the
same upstream account in both sections. A single provider ID shares quotas and concurrency;
separate IDs do not share counters. **Test API** calls a non-sending endpoint and may
require extra read permissions. It cannot prove the sender or key is authorized to send.

All three APIs require one envelope recipient matching the single visible To address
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
