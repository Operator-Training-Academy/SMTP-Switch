"""Exercise real SMTP ingress through local HTTP endpoints and SMTP fallback."""

import base64
from uuid import UUID, uuid4

import httpx
import pytest
from aiohttp import web
from cryptography.fernet import Fernet
from pydantic import ValidationError

from smtp_switch.config import ProviderAPI, ProviderConfig
from smtp_switch.db.models import DashboardUser, Message, MessageStatus
from smtp_switch.db.session import session_scope
from smtp_switch.main import Application
from smtp_switch.providers import http
from smtp_switch.security import hash_password
from smtp_switch.web.app import create_app
from smtp_switch.web.queries import get_message
from tests.conftest import make_settings, provider
from tests.fakeprovider import FakeProvider
from tests.test_integration_delivery import _only_message_id, _send, _wait_status

ORIGIN = "sender@example.com"
TO = "dest@example.com"
RAW = f"From: {ORIGIN}\r\nTo: {TO}\r\nSubject: Hello\r\n\r\nbody".encode()


@pytest.mark.parametrize("adapter", ["resend", "smtp2go", "onesignal"])
def test_compatibility_and_envelope_privacy(adapter):
    api = ProviderAPI(adapter=adapter, key="example", app_id=uuid4(), allow_subscriptions=True)
    assert http.payload(api, RAW, ORIGIN, ["hidden@example.com"]) is None
    assert http.payload(api, RAW, ORIGIN, [TO, "hidden@example.com"]) is None
    assert http.payload(api, b"Bcc: other@example.com\r\n" + RAW, ORIGIN, [TO]) is None
    assert http.payload(api, RAW, "bounce@example.com", [TO]) is None
    data = http.payload(api, RAW, ORIGIN, [TO])
    if adapter == "smtp2go":
        assert base64.b64decode(data["mime_email"]) == RAW
        assert not data["fastaccept"]
    elif adapter == "onesignal":
        assert data["email_to"] == [TO] and data["email_body"] == "<pre>body</pre>"
    else:
        assert data["to"] == [TO] and data["text"] == "body"


def test_no_implicit_consent_or_partial_success():
    with pytest.raises(ValidationError):
        ProviderAPI(adapter="onesignal", key="key", app_id=uuid4())
    response = http.classify("onesignal", 200, {"id": "", "errors": ["unsubscribed"]}, "")
    assert response.classification == "rejected"
    partial = {"data": {"failed": 1, "succeeded": 1, "failures": ["failure"]}}
    assert http.classify("smtp2go", 200, partial, "").classification == "uncertain"


@pytest.fixture
async def gateway(tmp_path_dir, monkeypatch):
    requests = []
    answer = {"status": 200, "data": {"id": "accepted"}}

    async def accept(request):
        requests.append((request.headers, await request.json()))
        return web.json_response(answer["data"], status=answer["status"],
                                 headers={"Retry-After": "120"})

    server = web.Application()
    server.router.add_post("/send", accept)
    runner = web.AppRunner(server)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    for key in http.ENDPOINTS:
        monkeypatch.setitem(http.ENDPOINTS, key, f"http://127.0.0.1:{runner.addresses[0][1]}/send")
    monkeypatch.setenv("SMTP_SWITCH_MASTER_KEY", Fernet.generate_key().decode())
    sink = FakeProvider()
    await sink.start()
    settings = make_settings(tmp_path_dir, [provider("backup", sink.port, priority=90)])
    settings.web.allow_private_relays = True
    node = Application(settings, with_web=False)
    ctx = await node.start()
    async with session_scope() as db:
        db.add(DashboardUser(username="admin", password_hash=hash_password("password")))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(ctx)),
                                     base_url="http://test") as client:
            await client.post("/api/login", json={"username": "admin", "password": "password"})
            yield ctx, sink, client, requests, answer
    finally:
        await node.stop()
        await sink.stop()
        await runner.cleanup()


@pytest.mark.parametrize("response,expected", [
    (200, "sent"), (401, "sent"), (429, "sent"), (503, "uncertain"), (422, "deadletter"),
])
async def test_shared_quota_and_handoff(gateway, response, expected):
    ctx, sink, client, requests, answer = gateway
    answer["status"] = response
    config = provider("dual", sink.port, priority=1, per_day=1).model_dump()
    config.update(transport="api_smtp", api={"adapter": "resend", "key": "top-secret"})
    assert (await client.post("/api/providers", json=config)).status_code == 201
    for url in ("/providers", "/api/overview", "/api/providers/dual"):
        result = await client.get(url)
        assert result.status_code == 200 and "top-secret" not in result.text
    await _send(ctx.ingress.port)
    mid = await _only_message_id()
    msg = await _wait_status(mid, expected)
    _, attempts = await get_message(mid)
    assert attempts[0].handoff.http_status == response
    assert requests[0][0]["Idempotency-Key"] == attempts[0].handoff.token
    assert requests[0][0]["Authorization"] == "Bearer top-secret"
    assert (await client.get(f"/messages/{mid}")).status_code == 200
    if response == 200:
        assert attempts[0].handoff.remote_id == "accepted" and sink.count == 0
    elif response == 401:
        assert sink.count == 1 and attempts[1].handoff.transport == "smtp"
        assert msg.provider_used == "dual"
    elif response == 429:
        assert ctx.breaker.cooling("dual") and msg.provider_used == "backup"
    else:
        assert sink.count == 0 and len(attempts) == 1
    if response in (200, 401):
        assert (await ctx.rate_limiter.check("dual")).quota_used["per_day"] == 1
        await _send(ctx.ingress.port)
        second = await _wait_status(await _only_message_id(), MessageStatus.SENT)
        assert second.provider_used == "backup" and len(requests) == 1
    if response == 503:
        assert (await client.post(f"/api/messages/{mid}/requeue")).status_code == 409
        assert (await client.post(f"/api/messages/{mid}/resolve/sent")).status_code == 200
        await _wait_status(mid, MessageStatus.SENT)


async def test_onesignal_consent_and_key_retention(gateway):
    ctx, sink, client, requests, answer = gateway
    form = {"name": "one", "transport": "api", "priority": 1, "enabled": True,
            "api": {"adapter": "onesignal", "key": "private-one", "app_id": str(uuid4())}}
    failure = await client.post("/api/providers", json=form)
    assert failure.status_code == 422 and "private-one" not in failure.text
    form["api"]["allow_subscriptions"] = True
    assert (await client.post("/api/providers", json=form)).status_code == 201
    form["keep_api_key"] = True
    form["api"]["key"] = "stored"
    assert (await client.put("/api/providers/one", json=form)).status_code == 200
    await _send(ctx.ingress.port)
    await _wait_status(await _only_message_id(), MessageStatus.SENT)
    auth, data = requests[0]
    assert auth["Authorization"] == "Key private-one"
    assert UUID(data["idempotency_key"]).version == 4
    assert not sink.count


async def test_smtp_connect_failure_falls_back_to_api(gateway):
    ctx, sink, client, requests, answer = gateway
    cfg = ProviderConfig(name="mixed", transport="smtp_api", priority=1,
                         smtp=provider("local", 1).smtp,
                         api=ProviderAPI(adapter="smtp2go", key="smtp2go-test"))
    answer["data"] = {"data": {"succeeded": 1, "failed": 0, "failures": [], "email_id": "id"}}
    await ctx.registry.save(cfg)
    await _send(ctx.ingress.port)
    mid = await _only_message_id()
    await _wait_status(mid, MessageStatus.SENT)
    _, attempts = await get_message(mid)
    assert [a.handoff.transport for a in attempts] == ["smtp", "smtp2go"]
    assert not sink.count and requests[0][0]["X-Smtp2go-Api-Key"] == "smtp2go-test"


async def test_crash_recovery_does_not_replay_pending_handoff(gateway):
    ctx, sink, client, requests, answer = gateway
    async with session_scope() as db:
        msg = Message(status="sending", from_addr=ORIGIN, rcpt_to=[TO], spool_path="unused")
        db.add(msg)
    await ctx.dispatcher._begin_attempt(msg.id, "backup", "smtp", str(uuid4()))
    await ctx.dispatcher._recover_orphans()
    held, attempts = await get_message(msg.id)
    assert held.status == "uncertain" and held.provider_used == "backup"
    assert attempts[0].result == "uncertain" and not sink.count


@pytest.mark.parametrize(
    ("adapter", "credentials", "expected_field"),
    [
        ("sendpulse", {"secret": "secret"}, "email"),
        ("brevo", {}, "sender"),
        ("mailjet", {"secret": "secret"}, "Messages"),
        ("mailtrap", {}, "from"),
        ("mailgun", {"domain": "mg.example.test"}, "from"),
        ("elasticemail", {}, "Recipients"),
        ("ahasend", {"account_id": "account"}, "recipients"),
        ("mailersend", {}, "from"),
        ("postmark", {}, "From"),
        ("emaillabs", {"secret": "secret", "smtp_account": "smtp-account"}, "smtpAccount"),
    ],
)
def test_named_adapter_payloads(adapter: str, credentials: dict[str, str], expected_field: str):
    api = ProviderAPI(adapter=adapter, key="key", **credentials)
    body = http.payload(api, RAW, ORIGIN, [TO])

    assert body is not None
    assert expected_field in body


@pytest.mark.parametrize(
    ("adapter", "credentials"),
    [
        ("sendpulse", {}),
        ("mailjet", {}),
        ("mailgun", {}),
        ("ahasend", {}),
        ("emaillabs", {"secret": "secret"}),
    ],
)
def test_named_adapter_required_credentials(adapter: str, credentials: dict[str, str]):
    with pytest.raises(ValidationError):
        ProviderAPI(adapter=adapter, key="key", **credentials)


@pytest.mark.parametrize(
    ("adapter", "data", "headers", "result"),
    [
        ("brevo", {"messageId": "brevo-1"}, {}, "sent"),
        ("mailjet", {"Messages": [{"Status": "success", "To": [{"MessageID": 1}]}]}, {}, "sent"),
        ("mailtrap", {"success": True, "message_ids": ["mailtrap-1"]}, {}, "sent"),
        ("sendpulse", {"result": True, "data": {"id": "sendpulse-1"}}, {}, "sent"),
        ("postmark", {"ErrorCode": 0, "MessageID": "postmark-1"}, {}, "sent"),
        ("mailersend", {}, {"x-message-id": "mailersend-1"}, "sent"),
        ("mailjet", {"Messages": [{"Status": "error"}]}, {}, "rejected"),
        ("sendpulse", {"result": False}, {}, "rejected"),
    ],
)
def test_named_adapter_response_classification(
    adapter: str, data: dict, headers: dict[str, str], result: str,
):
    outcome = http.classify(adapter, 200, data, "", headers)

    assert outcome.classification == result
