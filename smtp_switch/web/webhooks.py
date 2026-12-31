"""Public provider callbacks. Authenticated by the provider secret, not the dashboard session."""

import hashlib
import json

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from smtp_switch.db.models import Preference
from smtp_switch.db.session import session_scope
from smtp_switch.tracking import (
    WEBHOOK_AUTH,
    WEBHOOK_PROVIDERS,
    message_for_remote,
    provider_event,
    record_provider,
    tracking_adapter,
    verify_signature,
    webhook_test,
)
from smtp_switch.util import utcnow

router = APIRouter()

# Public URL-validation key, never a credential for activity events.
# https://developers.mailersend.com/api/v1/account/webhooks#url-validation
MAILERSEND_TEST_KEY = "test_Am3L1GuOIc4blLUuHqAPxxwkZaJyEk8G"


async def _receipt(key: str) -> None:
    async with session_scope() as db:
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        value = {"received": utcnow().isoformat(timespec="seconds")}
        stmt = insert(Preference).values(key=key, value=value)
        await db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))


@router.post("/webhooks/{name}/{endpoint_id}")
async def receive(request: Request, name: str, endpoint_id: str):
    cfg = request.app.state.ctx.registry.get(name)
    adapter = tracking_adapter(cfg) if cfg else None
    if (not cfg or cfg.tracking == "off" or cfg.webhook_id != endpoint_id
            or not adapter or adapter not in WEBHOOK_PROVIDERS):
        raise HTTPException(404, "Unknown webhook")
    if not cfg.webhook_secret and adapter != "mailersend":
        # Creation pings from signature providers arrive before the secret exists.
        if WEBHOOK_AUTH.get(adapter, ("",))[0] != "signature":
            raise HTTPException(404, "Unknown webhook")
        return {"ok": True, "pending_secret": True}
    body = b""
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise HTTPException(413, "Webhook payload is too large")
        body += chunk
    headers = dict(request.headers)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Expected a JSON webhook") from None
    if (adapter == "mailersend" and isinstance(payload, dict)
            and payload.get("type") == "webhook.test"):
        if not verify_signature(adapter, MAILERSEND_TEST_KEY, body, headers):
            raise HTTPException(401, "Invalid MailerSend validation signature")
        await _receipt(f"validation:{name}:{endpoint_id}")
        return {"ok": True, "validated": True}
    if (not cfg.webhook_secret
            or (adapter == "mailersend" and cfg.webhook_secret == MAILERSEND_TEST_KEY)
            or not verify_signature(adapter, cfg.webhook_secret, body, headers)):
        raise HTTPException(401, "Webhook authentication failed")
    if isinstance(payload, dict):
        events = payload.get("events", [payload]) if adapter == "mailtrap" else [payload]
    elif adapter == "mailjet" and isinstance(payload, list):
        events = payload
    else:
        raise HTTPException(422, "Expected a JSON object")
    if not isinstance(events, list) or not all(isinstance(item, dict) for item in events):
        raise HTTPException(422, "Expected JSON events")

    # A provider's test callback may be authenticated but have no message identifier.
    await _receipt(f"webhook:{name}:{endpoint_id}")

    recognized = matched = False
    for event in events:
        if webhook_test(adapter, event):
            recognized = True
            continue
        parsed = provider_event(adapter, event)
        if parsed is None:
            continue
        recognized = True
        status, remote, recipient, detail = parsed
        message_id = await message_for_remote(name, remote, recipient)
        if message_id is None:
            continue
        matched = True
        if adapter == "mailgun":
            identity = event["signature"]["token"]
        elif adapter in {"ahasend", "resend"}:
            identity = headers["svix-id" if adapter == "resend" else "webhook-id"]
        elif adapter == "maileroo":
            identity = str(event.get("event_id") or json.dumps(event, sort_keys=True))
        else:
            identity = json.dumps(event, sort_keys=True)
        external = hashlib.sha256(identity.encode()).hexdigest()
        await record_provider(message_id, name, status, detail=detail, recipient=recipient,
                              external_id=external)
    if not recognized:
        return {"ok": True, "ignored": True}
    if not matched:
        return {"ok": True, "matched": False}
    return {"ok": True}
