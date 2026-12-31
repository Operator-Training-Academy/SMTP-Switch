"""SMTP-Switch submission history and optional provider delivery tracking.

Provider events update only the provider status. They never queue another send.
"""

from __future__ import annotations

import base64
import hmac
import json
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select

from smtp_switch.config import ProviderConfig
from smtp_switch.db.models import DeliveryAttempt, DeliveryEvent, Handoff, Message
from smtp_switch.db.session import session_scope
from smtp_switch.providers.catalog import CATALOG
from smtp_switch.util import utcnow

FAILURES = ("complaint", "blocked", "rejected", "hard bounce", "soft bounce", "deferred")
PROGRESS = ("clicked", "viewed", "delivered", "awaiting update", "not submitted", "unknown")
WEBHOOK_AUTH = {
    "sendpulse": ("custom", "X-Webhook-Secret"),
    "brevo": ("custom", "X-Webhook-Secret"),
    "onesignal": ("custom", "X-Webhook-Secret"),
    "smtp2go": ("bearer", "Authorization"),
    "mailjet": ("basic", "Authorization"),
    "postmark": ("basic", "Authorization"),
    "mailtrap": ("signature", "Mailtrap-Signature"),
    "mailersend": ("signature", "Signature"),
    "ahasend": ("signature", "webhook-signature"),
    "resend": ("signature", "svix-signature"),
    "mailgun": ("signature", "signature.signature"),
    "maileroo": ("signature", "x-maileroo-signature"),
}
WEBHOOK_PROVIDERS = WEBHOOK_AUTH.keys()
POLL_ONLY = {"elasticemail"}
# SMTP-only providers that still have a signed webhook adapter.
TRACKING_HOSTS = {"smtp.maileroo.com": "maileroo"}
TEST_EVENTS = {
    "onesignal": {"message.push.sent"},
    "mailersend": {"webhook.test"},
}


def tracking_adapter(cfg: ProviderConfig) -> str | None:
    if cfg.api:
        return cfg.api.adapter
    if cfg.tracking_adapter or not cfg.smtp:
        return cfg.tracking_adapter
    # Older SMTP-only records have no preset ID. Never infer one from a display name.
    host = cfg.smtp.host.lower().rstrip(".")
    if host in TRACKING_HOSTS:
        return TRACKING_HOSTS[host]
    for preset in CATALOG:
        adapter = preset.get("adapter")
        if preset.get("host") == host and isinstance(adapter, str):
            return adapter
    return None


def tracking_mode(cfg: ProviderConfig) -> str:
    adapter = tracking_adapter(cfg)
    webhook = adapter in WEBHOOK_PROVIDERS
    polling = bool(cfg.api and adapter in POLL_URLS)
    if not webhook and not polling:
        return "Unavailable"
    if cfg.tracking == "off":
        return "Not configured"
    if webhook and cfg.webhook_id:
        if not cfg.webhook_secret:
            return "Webhook pending secret"
        return "Webhook + API fallback" if polling else "Webhook only"
    return "Polling only" if polling else "Unavailable"


def switch_label(status: str, attempts: int = 0) -> str:
    if status == "deadletter":
        return "dead letter"
    if status == "queued" and attempts:
        return "retrying"
    return status or "queued"


def status_icon(switch: str, provider: str) -> tuple[str, str]:
    """Return the Signal-style mark and its color. Unavailable provider data is omitted."""
    if switch == "dead letter":
        return "✕", "bad"
    if provider in {"", "unavailable"}:
        return {
            "received": ("◷", "wait"), "queued": ("◷", "wait"), "sending": ("↗", "wait"),
            "retrying": ("↻", "warn"), "sent": ("✓", "wait"), "uncertain": ("?", "warn"),
        }.get(switch, ("◷", "wait"))
    if provider in FAILURES:
        return {
            "complaint": ("⚑", "bad"), "blocked": ("⊘", "bad"), "rejected": ("✕", "bad"),
            "hard bounce": ("↩", "bad"), "soft bounce": ("↩", "warn"),
            "deferred": ("✓✓", "warn"),
        }[provider]
    if provider == "clicked":
        return "✓✓", "info"
    if provider == "viewed":
        return "✓✓", "info"
    if provider == "delivered":
        return "✓✓", "wait"
    if provider == "unknown":
        return "?", "wait"
    return "✓", "wait"


def choose_provider_status(current: str, incoming: str) -> str:
    if current in {"", "unavailable"}:
        return incoming
    if current == "awaiting update" and incoming == "unknown":
        return incoming
    if current in {"soft bounce", "deferred"} and incoming in {"delivered", "viewed", "clicked"}:
        return incoming
    if incoming in {"soft bounce", "deferred"} and current in {"delivered", "viewed", "clicked"}:
        return current
    current_failed = current in FAILURES
    incoming_failed = incoming in FAILURES
    if incoming_failed and not current_failed:
        return incoming
    if current_failed and not incoming_failed:
        return current
    if incoming_failed and current_failed:
        return incoming if FAILURES.index(incoming) < FAILURES.index(current) else current
    if incoming in PROGRESS and current in PROGRESS:
        return incoming if PROGRESS.index(incoming) < PROGRESS.index(current) else current
    return current


async def record_switch(message_id: int, status: str, detail: str | None = None) -> None:
    async with session_scope() as db:
        db.add(DeliveryEvent(message_id=message_id, source="smtp-switch", status=status,
                             detail=(detail or "")[:500] or None))


async def record_provider(
    message_id: int, source: str, status: str, *, detail: str | None = None,
    recipient: str | None = None, external_id: str | None = None,
) -> bool:
    """Store a provider event. Returns False when the same external id was already stored."""
    async with session_scope() as db:
        if external_id and await db.scalar(select(DeliveryEvent.id).where(
                DeliveryEvent.source == source, DeliveryEvent.external_id == external_id)):
            return False
        msg = await db.get(Message, message_id, with_for_update=True)
        if (not msg or msg.status != "sent" or msg.provider_used != source
                or msg.provider_status == "unavailable"):
            return False
        db.add(DeliveryEvent(
            message_id=message_id, source=source, status=status,
            detail=(detail or "")[:500] or None, recipient=recipient, external_id=external_id,
        ))
        msg.provider_status = choose_provider_status(msg.provider_status, status)
    return True


async def message_for_remote(provider: str, remote_id: str, recipient: str | None) -> int | None:
    """Only match the current accepted handoff. Reused Message-IDs can be ambiguous."""
    bare = remote_id.strip().removeprefix("<").removesuffix(">")
    if not bare or len(bare) > 512 or (recipient and len(recipient) > 320):
        return None
    ids = (bare, f"<{bare}>")
    latest = select(func.max(DeliveryAttempt.id)).where(
        DeliveryAttempt.message_id == Message.id).correlate(Message).scalar_subquery()
    match = or_(Handoff.remote_id.in_(ids), Handoff.token == bare)
    if recipient:
        match = or_(match, (Handoff.transport == "smtp") & Message.message_id_header.in_(ids))
    stmt = (select(Message.id, Message.rcpt_to).join(DeliveryAttempt, DeliveryAttempt.id == latest)
            .join(Handoff, Handoff.attempt_id == DeliveryAttempt.id)
            .where(Message.status == "sent", Message.provider_used == provider,
                   Message.provider_status != "unavailable", DeliveryAttempt.provider == provider,
                   DeliveryAttempt.result == "sent", match))
    async with session_scope() as db:
        rows = await db.execute(stmt)
        matches = [mid for mid, addresses in rows if recipient is None or recipient in addresses]
        return matches[0] if len(matches) == 1 else None


def _fresh(timestamp: str) -> bool:
    return (timestamp.isascii() and timestamp.isdigit() and len(timestamp) <= 11
            and abs(time.time() - int(timestamp)) <= 300)


def verify_signature(adapter: str, secret: str, body: bytes, headers: dict[str, str]) -> bool:
    if not secret or adapter not in WEBHOOK_AUTH:
        return False
    method, header = WEBHOOK_AUTH[adapter]
    lowered = {name.lower(): value for name, value in headers.items()}
    key = secret.encode()
    presented = lowered.get(header.lower(), "")
    if method != "signature":
        # Preserve existing custom headers and bearer tokens for shared-secret providers.
        supplied = lowered.get("x-webhook-secret") or lowered.get("authorization", "")
        if hmac.compare_digest(supplied.removeprefix("Bearer ").encode(), key):
            return True
        if method == "basic":
            expected = b"Basic " + base64.b64encode(b"smtp-switch:" + key)
            return hmac.compare_digest(expected, presented.encode())
        if adapter != "sendpulse":
            return False
        presented = lowered.get("x-signature", "").removeprefix("sha256=")
    if adapter in {"ahasend", "resend"}:
        prefix = "svix" if adapter == "resend" else "webhook"
        event_id = lowered.get(f"{prefix}-id", "")
        stamp = lowered.get(f"{prefix}-timestamp", "")
        if not event_id or not _fresh(stamp):
            return False
        if adapter == "resend":
            try:
                key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
            except ValueError:
                return False
            if not key:
                return False
        signed = f"{event_id}.{stamp}.".encode() + body
        expected = b"v1," + base64.b64encode(hmac.digest(key, signed, "sha256"))
        return any(hmac.compare_digest(expected, item) for item in presented.encode().split())
    if adapter == "mailgun":
        try:
            signature = json.loads(body)["signature"]
            stamp, token = str(signature["timestamp"]), signature["token"]
            presented = signature["signature"]
        except (KeyError, TypeError, ValueError, RecursionError):
            return False
        if not (_fresh(stamp) and isinstance(token, str) and token and isinstance(presented, str)):
            return False
        # Mailgun signs the timestamp and token, not the event body.
        body = (stamp + token).encode()
    return hmac.compare_digest(hmac.digest(key, body, "sha256").hex().encode(), presented.encode())


def _event_name(payload: dict) -> str:
    raw = payload.get("event")
    if isinstance(raw, dict):
        raw = raw.get("kind") or raw.get("type") or raw.get("name")
    event = str(raw or payload.get("type") or payload.get("event_type")
                or payload.get("event_kind") or payload.get("RecordType") or "").lower()
    nested = payload.get("data")
    if not event and isinstance(nested, dict):
        event = str(nested.get("type") or nested.get("event") or nested.get("kind") or "").lower()
    return event


def webhook_test(adapter: str, payload: dict) -> bool:
    """True for provider setup/test callbacks that should be acknowledged, not recorded."""
    return _event_name(payload) in TEST_EVENTS.get(adapter, ())


def _address(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, list) and value and isinstance(value[0], str) and value[0]:
        return value[0]
    return None


def provider_event(adapter: str, payload: dict) -> tuple[str, str, str | None, str | None] | None:
    """Return status, external id, recipient, and detail. None if the body is not an event."""
    if webhook_test(adapter, payload):
        return None
    if adapter == "mailersend":
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        status = {
            "activity.sent": "awaiting update", "activity.delivered": "delivered",
            "activity.deferred": "deferred", "activity.hard_bounced": "hard bounce",
            "activity.soft_bounced": "soft bounce", "activity.spam_complaint": "complaint",
            "activity.suppressed": "blocked", "activity.opened": "viewed",
            "activity.opened_unique": "viewed", "activity.clicked": "clicked",
            "activity.clicked_unique": "clicked",
        }.get(str(payload.get("type", "")))
        mid, address = data.get("message_id"), _address(data.get("recipient"))
        if not status or not isinstance(mid, str) or not mid or not address:
            return None
        meta = data.get("meta")
        reason = meta.get("bounce_reason") if isinstance(meta, dict) else None
        return status, mid, address, str(reason or "")[:240] or None
    if adapter == "brevo":
        status = {
            "delivered": "delivered", "deferred": "deferred", "softbounce": "soft bounce",
            "hardbounce": "hard bounce", "spam": "complaint", "blocked": "blocked",
            "invalid": "rejected", "error": "rejected", "opened": "viewed",
            "uniqueopened": "viewed", "click": "clicked", "clicked": "clicked",
        }.get(str(payload.get("event", "")).lower().replace("_", ""))
        mid, address = payload.get("message-id"), payload.get("email")
        if not status or not isinstance(mid, str) or not isinstance(address, str) or not address:
            return None
        return status, mid, address, str(payload.get("reason") or "")[:240] or None
    if adapter == "mailgun":
        data = payload.get("event-data")
        if not isinstance(data, dict):
            return None
        message = data.get("message")
        fields = message.get("headers") if isinstance(message, dict) else None
        if not isinstance(fields, dict):
            return None
        payload = {**data, "message-id": fields.get("message-id")}
        if payload.get("event") == "failed" and payload.get("severity") == "temporary":
            payload["event"] = "deferred"
    event = _event_name(payload)
    raw = payload.get("data")
    nested = raw if isinstance(raw, dict) else {}
    event_data = payload.get("event_data")
    maileroo = event_data if isinstance(event_data, dict) else {}
    status = _event_status(event)
    if event == "bounce" and (adapter == "mailtrap" or payload.get("hard_bounce") is True):
        status = "hard bounce"
    if adapter == "resend" and event == "email.bounced":
        bounce = nested.get("bounce")
        kind = str(bounce.get("type") or "").lower() if isinstance(bounce, dict) else ""
        status = "soft bounce" if kind == "temporary" else "hard bounce"
    if adapter == "maileroo" and event == "failed":
        status = "hard bounce"
    if adapter == "maileroo" and event == "rejected":
        status = "rejected"
    if status is None:
        return None
    remote = str(payload.get("message_id") or payload.get("MessageID") or payload.get("email_id")
                 or payload.get("message-id") or payload.get("message_reference_id")
                 or nested.get("id") or nested.get("message_id") or nested.get("email_id") or "")
    recipient = (_address(payload.get("email")) or _address(payload.get("recipient"))
                 or _address(payload.get("rcpt")) or _address(payload.get("Recipient"))
                 or _address(nested.get("recipient")) or _address(nested.get("to"))
                 or _address(maileroo.get("to")))
    detail = str(payload.get("error") or payload.get("response") or payload.get("Details")
                 or nested.get("reason") or maileroo.get("reason")
                 or maileroo.get("reject_reason") or "")[:240] or None
    if adapter == "resend" and not detail:
        bounce = nested.get("bounce")
        if isinstance(bounce, dict):
            detail = str(bounce.get("message") or "")[:240] or None
    if adapter == "ahasend" and not detail:
        attempt = nested.get("delivery_attempt")
        if isinstance(attempt, dict):
            detail = str(attempt.get("response") or attempt.get("description") or "")[:240] or None
    return status, remote, recipient, detail


def _event_status(event: str) -> str | None:
    text = event.replace("_", " ").replace(".", " ")
    if "not delivered" in text or "permanent fail" in text:
        return "rejected"
    if "temporary fail" in text:
        return "deferred"
    if any(word in text for word in ("complaint", "complain", "spam")):
        return "complaint"
    if "suppress" in text or "block" in text:
        return "blocked"
    if "hard bounce" in text or "hardbounce" in text:
        return "hard bounce"
    if "soft bounce" in text or "softbounce" in text or text == "bounce":
        return "soft bounce"
    if "bounced" in text:
        return "soft bounce" if "soft" in text else "hard bounce"
    if any(word in text for word in ("defer", "delayed", "transient")):
        return "deferred"
    if any(word in text for word in ("reject", "failed", "undeliver")):
        return "rejected"
    if "click" in text:
        return "clicked"
    if "open" in text or "view" in text:
        return "viewed"
    if "deliver" in text or text in {"sent", "processed", "received", "accepted"}:
        return "delivered" if "deliver" in text else "awaiting update"
    return None


def poll_deadline(adapter: str, sent_at: datetime) -> datetime:
    days = {"mailtrap": 3, "elasticemail": 3, "smtp2go": 5, "mailersend": 1, "mailgun": 1,
            "ahasend": 7, "resend": 30, "postmark": 45, "mailjet": 90, "brevo": 30,
            "sendpulse": 30, "onesignal": 30}.get(adapter, 3)
    return sent_at + timedelta(days=days)


POLL_URLS = {
    "elasticemail": "https://api.elasticemail.com/v5/events/messages/{remote_id}",
    "resend": "https://api.resend.com/emails/{remote_id}",
    "brevo": "https://api.brevo.com/v3/smtp/statistics/events?messageId={remote_id}",
    "postmark": "https://api.postmarkapp.com/messages/outbound/{remote_id}/details",
    "ahasend": "https://api.ahasend.com/v2/accounts/{account_id}/messages/{remote_id}",
    "mailersend": "https://api.mailersend.com/v1/email/{remote_id}",
    "mailjet": "https://api.mailjet.com/v3/REST/messagehistory/{remote_id}",
    "mailtrap": "https://mailtrap.io/api/email_logs/{remote_id}",
}


def poll_url(adapter: str, remote_id: str, account_id: str = "",
             region: str = "global") -> str | None:
    template = POLL_URLS.get(adapter)
    if not template or not remote_id:
        return None
    url = template.format(remote_id=remote_id, account_id=account_id)
    if adapter == "mailtrap" and region == "eu":
        url = url.replace("://mailtrap.io", "://eu.mailtrap.io")
    if adapter == "mailgun" and region == "eu":
        url = url.replace("api.mailgun.net", "api.eu.mailgun.net")
    return url


def polling_due(sent_at: datetime | None, now: datetime | None = None) -> bool:
    if sent_at is None:
        return False
    now = now or utcnow()
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    age = now - sent_at
    if age < timedelta(minutes=1) or age > timedelta(days=90):
        return False
    return age < timedelta(hours=1) or int(age.total_seconds()) % 1800 < 70
