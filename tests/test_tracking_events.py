"""Provider event parsing, pending signed webhooks, and Maileroo callbacks."""

import hashlib
import hmac
import json

import pytest

from smtp_switch.config import ProviderConfig
from smtp_switch.tracking import provider_event, tracking_adapter, tracking_mode, webhook_test


def test_ignored_provider_events_are_mapped():
    bounced = provider_event("resend", {
        "type": "email.bounced",
        "data": {"email_id": "re_1", "to": ["dest@example.com"],
                 "bounce": {"type": "Permanent", "message": "mailbox unavailable"}},
    })
    assert bounced == ("hard bounce", "re_1", "dest@example.com", "mailbox unavailable")
    soft = provider_event("resend", {
        "type": "email.bounced",
        "data": {"email_id": "re_1", "bounce": {"type": "Temporary"}},
    })
    assert soft[0] == "soft bounce"
    complained = provider_event("resend", {
        "type": "email.complained", "data": {"email_id": "re_1", "to": ["dest@example.com"]},
    })
    assert complained == ("complaint", "re_1", "dest@example.com", None)
    ahasend = provider_event("ahasend", {
        "type": "message.bounced",
        "data": {"id": "aha-1", "recipient": "dest@example.com",
                 "delivery_attempt": {"response": "550 user unknown"}},
    })
    assert ahasend == ("hard bounce", "aha-1", "dest@example.com", "550 user unknown")
    assert webhook_test("onesignal", {"event": "message.push.sent"})
    assert webhook_test("onesignal", {"event": {"kind": "message.push.sent"}})
    assert provider_event("onesignal", {"event": "message.push.sent"}) is None
    assert webhook_test("mailersend", {"type": "webhook.test"})


def test_maileroo_events_and_pending_tracking_mode():
    delivered = provider_event("maileroo", {
        "event_type": "delivered", "message_id": "<id@maileroo.com>",
        "event_data": {"to": "dest@example.com"},
    })
    assert delivered == ("delivered", "<id@maileroo.com>", "dest@example.com", None)
    failed = provider_event("maileroo", {
        "event_type": "failed", "message_id": "<id@maileroo.com>",
        "event_data": {"to": ["dest@example.com"], "reason": "550 rejected"},
    })
    assert failed == ("hard bounce", "<id@maileroo.com>", "dest@example.com", "550 rejected")
    cfg = ProviderConfig(name="maileroo", smtp={"host": "smtp.maileroo.com"}, tracking="auto",
                         tracking_adapter="maileroo", webhook_id="endpoint")
    assert tracking_adapter(cfg) == "maileroo"
    assert tracking_mode(cfg) == "Webhook pending secret"
    cfg.webhook_secret = "maileroo-secret"
    assert tracking_mode(cfg) == "Webhook only"


@pytest.mark.asyncio
async def test_mailersend_url_validation_before_and_after_registration(dashboard):
    _, client = dashboard
    form = {"name": "sender", "smtp": {"host": "smtp.mailersend.net"}, "tracking": "auto"}
    assert (await client.post("/api/providers", json=form)).status_code == 201
    detail = (await client.get("/api/providers/sender")).json()
    assert detail["tracking_adapter"] == "mailersend"
    assert detail["webhook_id"] and not detail["tracking_ready"]
    assert "Webhook pending secret" in (await client.get("/providers")).text
    path = f"/webhooks/sender/{detail['webhook_id']}"
    ping = {"type": "webhook.test", "message": "This is a ping test message",
            "created_at": "2026-03-27T07:24:20.577080Z"}
    test_key = "test_Am3L1GuOIc4blLUuHqAPxxwkZaJyEk8G"
    delivery = {"type": "activity.delivered", "data": {"message_id": "id"}}

    async def signed(payload, key):
        raw = json.dumps(payload, indent=2).encode()
        signature = hmac.digest(key.encode(), raw, "sha256").hex()
        return await client.post(path, content=raw, headers={"Signature": signature})

    assert (await client.post(path, json=ping)).status_code == 401
    assert (await signed(ping, "wrong")).status_code == 401
    assert (await signed(delivery, test_key)).status_code == 401
    assert (await client.get("/api/providers/sender")).json()["last_webhook_validation"] is None
    assert (await signed(ping, test_key)).status_code == 200
    saved = (await client.get("/api/providers/sender")).json()
    assert saved["last_webhook_validation"] and not saved["tracking_ready"]
    assert saved["last_webhook_received"] is None and saved["last_webhook"] is None
    assert (await client.post("/webhooks/sender/wrong-id", json=ping)).status_code == 404

    secret = "mailersend-signing-secret"
    form.update(saved, webhook_secret=secret, keep_credentials=True)
    assert (await client.put("/api/providers/sender", json=form)).status_code == 200
    assert (await client.post(path, json=ping)).status_code == 401
    assert (await signed(ping, test_key)).status_code == 200
    assert (await signed(delivery, test_key)).status_code == 401
    assert (await client.get("/api/providers/sender")).json()["last_webhook_received"] is None
    assert (await signed(delivery, secret)).status_code == 200
    assert (await client.get("/api/providers/sender")).json()["last_webhook_received"]


@pytest.mark.asyncio
async def test_maileroo_webhook_matches_signed_delivery(dashboard):
    _, client = dashboard
    form = {"name": "roo", "smtp": {"host": "smtp.maileroo.com"}, "tracking": "auto",
            "webhook_secret": "maileroo-secret"}
    assert (await client.post("/api/providers", json=form)).status_code == 201
    detail = (await client.get("/api/providers/roo")).json()
    assert detail["tracking_adapter"] == "maileroo" and detail["tracking_ready"]
    path = f"/webhooks/roo/{detail['webhook_id']}"
    payload = {
        "event_id": "evt-1", "event_type": "delivered",
        "message_id": "<id@maileroo.com>", "event_data": {"to": "dest@example.com"},
    }
    raw = json.dumps(payload).encode()
    assert (await client.post(path, content=raw, headers={
        "Content-Type": "application/json",
    })).status_code == 401
    signature = hmac.new(b"maileroo-secret", raw, hashlib.sha256).hexdigest()
    unmatched = await client.post(path, content=raw, headers={
        "x-maileroo-signature": signature, "Content-Type": "application/json",
    })
    assert unmatched.status_code == 200
    assert unmatched.json() == {"ok": True, "matched": False}
    assert (await client.get("/api/providers/roo")).json()["last_webhook_received"]


@pytest.mark.asyncio
async def test_onesignal_test_event_is_recognized(dashboard):
    _, client = dashboard
    form = {
        "name": "one", "transport": "api", "tracking": "auto",
        "webhook_secret": "onesignal-secret",
        "api": {"adapter": "onesignal", "key": "rest-key",
                "app_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "allow_subscriptions": True},
    }
    assert (await client.post("/api/providers", json=form)).status_code == 201
    detail = (await client.get("/api/providers/one")).json()
    path = f"/webhooks/one/{detail['webhook_id']}"
    headers = {"X-Webhook-Secret": "onesignal-secret"}
    ignored = await client.post(path, headers=headers, json={"event": "unknown.event"})
    assert ignored.json() == {"ok": True, "ignored": True}
    recognized = await client.post(path, headers=headers, json={"event": "message.push.sent"})
    assert recognized.status_code == 200 and recognized.json() == {"ok": True, "matched": False}
