"""Public provider callbacks. Authenticated by the provider secret, not the dashboard session."""

import json

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from smtp_switch.db.models import DeliveryAttempt, Handoff, Message
from smtp_switch.db.session import session_scope
from smtp_switch.tracking import provider_event, record_provider, verify_signature

router = APIRouter()


@router.post("/webhooks/{name}/{endpoint_id}")
async def receive(request: Request, name: str, endpoint_id: str):
    body = await request.body()
    if len(body) > 65536:
        raise HTTPException(413, "Webhook payload is too large")
    cfg = request.app.state.ctx.registry.get(name)
    adapter = None
    if cfg:
        adapter = cfg.tracking_adapter or (cfg.api.adapter if cfg.api else None)
    if (not cfg or cfg.tracking == "off" or cfg.webhook_id != endpoint_id or not cfg.webhook_secret
            or not adapter):
        raise HTTPException(404, "Unknown webhook")
    headers = dict(request.headers)
    if not verify_signature(adapter, cfg.webhook_secret, body, headers):
        raise HTTPException(401, "Webhook authentication failed")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(422, "Expected a JSON webhook") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "Expected a JSON object")
    parsed = provider_event(adapter, payload)
    if parsed is None:
        return {"ok": True, "ignored": True}
    status, remote, recipient, detail = parsed
    message_id = await _message_id(remote, payload)
    if message_id is None:
        return {"ok": True, "matched": False}
    external = headers.get("webhook-id") or None
    await record_provider(message_id, name, status, detail=detail, recipient=recipient,
                          external_id=external)
    return {"ok": True}


async def _message_id(remote: str, payload: dict) -> int | None:
    candidates = [remote, str(payload.get("message-id") or ""), str(payload.get("MessageID") or "")]
    async with session_scope() as db:
        for candidate in [item for item in candidates if item]:
            attempt_id = await db.scalar(select(Handoff.attempt_id).where(
                (Handoff.remote_id == candidate) | (Handoff.token == candidate)))
            if attempt_id is not None:
                return await db.scalar(select(DeliveryAttempt.message_id).where(
                    DeliveryAttempt.id == attempt_id))
            matched = await db.scalar(select(Message.id).where(
                Message.message_id_header == candidate))
            if matched is not None:
                return matched
    return None
