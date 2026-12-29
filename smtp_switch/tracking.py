"""SMTP-Switch submission history and optional provider delivery tracking.

Provider events update only the provider status. They never queue another send.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from smtp_switch.db.models import DeliveryEvent, Handoff, Message
from smtp_switch.db.session import session_scope
from smtp_switch.util import utcnow

FAILURES = ("complaint", "blocked", "rejected", "hard bounce", "soft bounce", "deferred")
PROGRESS = ("clicked", "viewed", "delivered", "awaiting update", "not submitted", "unknown")
WEBHOOK_PROVIDERS = {
    "sendpulse", "onesignal", "brevo", "mailjet", "mailtrap", "resend", "smtp2go",
    "ahasend", "mailersend", "postmark", "mailgun",
}
SIGNED = {"sendpulse", "mailtrap", "resend", "ahasend", "mailersend", "mailgun"}
POLL_ONLY = {"elasticemail"}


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
        msg = await db.get(Message, message_id)
        if msg is None:
            return False
        db.add(DeliveryEvent(
            message_id=message_id, source=source, status=status,
            detail=(detail or "")[:500] or None, recipient=recipient, external_id=external_id,
        ))
        msg.provider_status = choose_provider_status(msg.provider_status, status)
    return True


async def message_for_remote(remote_id: str) -> int | None:
    async with session_scope() as db:
        attempt_id = await db.scalar(select(Handoff.attempt_id).where(
            (Handoff.remote_id == remote_id) | (Handoff.token == remote_id)))
        if attempt_id is None:
            found = await db.scalar(select(Message.id).where(
                Message.message_id_header == remote_id))
            return found
        from smtp_switch.db.models import DeliveryAttempt
        return await db.scalar(select(DeliveryAttempt.message_id).where(
            DeliveryAttempt.id == attempt_id))


def verify_signature(adapter: str, secret: str, body: bytes, headers: dict[str, str]) -> bool:
    lowered = {key.lower(): value for key, value in headers.items()}
    supplied = lowered.get("x-webhook-secret") or lowered.get("authorization", "")
    if supplied == secret or supplied == f"Bearer {secret}":
        return True
    if adapter not in SIGNED:
        return False
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    presented = lowered.get("x-signature") or lowered.get("mailtrap-signature") or lowered.get(
        "signature") or lowered.get("webhook-signature") or ""
    presented = presented.removeprefix("sha256=")
    if adapter == "ahasend":
        signed = f"{lowered.get('webhook-id', '')}.{lowered.get('webhook-timestamp', '')}.".encode()
        digest = hmac.new(secret.encode(), signed + body, hashlib.sha256).hexdigest()
    if adapter == "mailgun":
        digest = hmac.new(
            secret.encode(),
            (lowered.get("timestamp", "") + lowered.get("token", "")).encode(),
            hashlib.sha256,
        ).hexdigest()
        presented = lowered.get("signature", presented)
    return hmac.compare_digest(digest, presented)


def provider_event(adapter: str, payload: dict) -> tuple[str, str, str | None, str | None] | None:
    """Return status, external id, recipient, and detail. None if the body is not an event."""
    event = str(payload.get("event") or payload.get("type") or payload.get("event_type")
                or payload.get("RecordType") or "").lower()
    raw = payload.get("data")
    nested = raw if isinstance(raw, dict) else {}
    event = event or str(nested.get("type") or "").lower()
    if not event and isinstance(payload.get("events"), list) and payload["events"]:
        item = payload["events"][0]
        if isinstance(item, dict):
            return provider_event(adapter, item)
    status = _event_status(event)
    if status is None:
        return None
    remote = str(payload.get("message_id") or payload.get("MessageID") or payload.get("email_id")
                 or nested.get("id") or nested.get("message_id") or nested.get("email_id") or "")
    recipient = str(payload.get("email") or payload.get("recipient") or payload.get("rcpt")
                    or nested.get("recipient") or "") or None
    detail = str(payload.get("error") or payload.get("response") or payload.get("Details")
                 or nested.get("reason") or "")[:240] or None
    return status, remote[:255], recipient, detail


def _event_status(event: str) -> str | None:
    text = event.replace("_", " ").replace(".", " ")
    if any(word in text for word in ("complaint", "spam")):
        return "complaint"
    if "suppress" in text or "block" in text:
        return "blocked"
    if "hard bounce" in text or "hardbounce" in text:
        return "hard bounce"
    if "soft bounce" in text or "softbounce" in text or text == "bounce":
        return "soft bounce"
    if any(word in text for word in ("defer", "delayed", "transient")):
        return "deferred"
    if any(word in text for word in ("reject", "failed", "undeliver")):
        return "rejected"
    if "click" in text:
        return "clicked"
    if "open" in text or "view" in text:
        return "viewed"
    if "deliver" in text or text in {"sent", "processed", "received"}:
        return "delivered" if "deliver" in text else "awaiting update"
    return None


def poll_deadline(adapter: str, sent_at: datetime) -> datetime:
    days = {"mailtrap": 3, "elasticemail": 3, "smtp2go": 5, "mailersend": 1, "mailgun": 1,
            "ahasend": 7, "resend": 30, "postmark": 45, "mailjet": 90, "brevo": 30,
            "sendpulse": 30, "onesignal": 30}.get(adapter, 3)
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=UTC)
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
