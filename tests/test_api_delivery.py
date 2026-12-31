"""Exercise real SMTP ingress through local HTTP endpoints and SMTP fallback."""

import base64
import hmac
import json
from uuid import UUID, uuid4

import httpx
import pytest
from aiohttp import web
from cryptography.fernet import Fernet
from pydantic import ValidationError

from smtp_switch.config import DiscoveredAPI, ProviderAPI, ProviderConfig
from smtp_switch.db.models import DashboardUser, Message, MessageStatus
from smtp_switch.db.session import session_scope
from smtp_switch.dispatch import sender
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


async def test_mailersend_activity_matches_smtp_queue_id(gateway):
    ctx, sink, client, _, _ = gateway
    form = provider("sender", sink.port, priority=1).model_dump()
    secret = "individual-signing-secret"
    form.update(tracking="auto", tracking_adapter="mailersend", webhook_id="callback",
                webhook_secret=secret)
    assert (await client.post("/api/providers", json=form)).status_code == 201
    await _send(ctx.ingress.port)
    mid = await _only_message_id()
    await _wait_status(mid, "sent")
    path = "/webhooks/sender/callback"
    data = {"id": "activity-id", "message_id": "fake", "email_id": "email-id", "recipient": TO}
    for event, expected in [("delivered", "delivered"), ("hard_bounced", "hard bounce")]:
        raw = json.dumps({"type": f"activity.{event}", "data": data}).encode()
        signature = hmac.digest(secret.encode(), raw, "sha256").hex()
        reply = await client.post(path, content=raw, headers={"Signature": signature})
        assert reply.status_code == 200 and reply.json() == {"ok": True}
        message, attempts = await get_message(mid)
        assert message.status == "sent" and message.provider_status == expected
        assert len(attempts) == sink.count == 1


async def test_brevo_smtp_webhook_only_matches_unique_accepted_mail(gateway):
    ctx, sink, client, _, _ = gateway
    for name in ("primary", "other"):
        form = provider(name, sink.port, priority=1 if name == "primary" else 2).model_dump()
        form.update(tracking="auto", tracking_adapter="brevo", webhook_id="callback",
                    webhook_secret=f"{name}-secret")
        assert (await client.post("/api/providers", json=form)).status_code == 201

    await _send(ctx.ingress.port)
    mid = await _only_message_id()
    sent = await _wait_status(mid, "sent")
    assert sent.provider_status == "awaiting update"
    assert (await get_message(mid))[1][0].handoff.remote_id == "fake"
    await ctx.dispatcher._poll_delivery()
    event = {"event": "delivered", "message-id": "<hi@example.com>", "email": TO}

    async def notify(name="primary", **changes):
        return await client.post(f"/webhooks/{name}/callback", json={**event, **changes},
                                 headers={"X-Webhook-Secret": f"{name}-secret"})

    assert (await client.post("/webhooks/primary/callback", json=event)).status_code == 401
    assert not (await notify("other")).json()["matched"]
    assert not (await notify(email="wrong@example.com")).json()["matched"]
    assert (await notify(event="undelivered")).json()["ignored"]
    assert (await get_message(mid))[0].provider_status == "awaiting update"
    assert (await notify()).status_code == 200
    assert (await get_message(mid))[0].provider_status == "delivered"
    assert (await client.get("/api/providers/primary")).json()["last_webhook"]
    assert (await notify(event="hard_bounce", **{"message-id": "fake"})).status_code == 200
    assert (await notify(event="opened")).status_code == 200
    msg, attempts = await get_message(mid)
    assert msg.status == "sent" and msg.provider_status == "hard bounce"
    assert len(attempts) == sink.count == 1
    await _send(ctx.ingress.port)
    await _wait_status(await _only_message_id(), "sent")
    assert not (await notify()).json()["matched"]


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


def test_status_icon_does_not_invent_delivery():
    from smtp_switch.tracking import status_icon
    assert status_icon("sent", "unavailable") == ("✓", "wait")
    assert status_icon("dead letter", "delivered") == ("✕", "bad")
    assert status_icon("sent", "delivered") == ("✓✓", "wait")
    assert status_icon("sent", "hard bounce") == ("↩", "bad")


def test_regional_probes_do_not_use_the_global_host():
    eu = ProviderAPI(adapter="mailtrap", key="key", region="eu")
    assert http._probe_target(eu) == ("GET", "https://eu.mailtrap.io/api/accounts")
    assert http._probe_target(ProviderAPI(adapter="mailtrap", key="key")) == (
        "GET", "https://mailtrap.io/api/accounts",
    )
    echo = http._probe_target(ProviderAPI(adapter="smtp2go", key="key", region="eu"))
    assert echo == ("POST", "https://eu-api.smtp2go.com/v3/api/echo")
    mailjet = ProviderAPI(adapter="mailjet", key="key", secret="secret")
    assert http._probe_target(mailjet) == ("GET", "https://api.mailjet.com/v3/REST/sender")
    elastic = ProviderAPI(adapter="elasticemail", key="key")
    assert http._probe_target(elastic) == ("GET", "https://api.elasticemail.com/v5/domains")
    ahasend = ProviderAPI(adapter="ahasend", key="key", account_id="acct")
    assert http._probe_target(ahasend) == (
        "GET", "https://api.ahasend.com/v2/accounts/acct/domains",
    )
    assert http._probe_target(ProviderAPI(adapter="brevo", key="key")) == (
        "GET", "https://api.brevo.com/v3/account",
    )
    mailgun = ProviderAPI(adapter="mailgun", key="key", domain="mg.example.test", region="eu")
    assert http._probe_target(mailgun) == (
        "GET", "https://api.eu.mailgun.net/v3/domains/mg.example.test",
    )
    assert http._probe_target(ProviderAPI(adapter="mailersend", key="key")) == (
        "GET", "https://api.mailersend.com/v1/domains",
    )
    assert http._probe_target(ProviderAPI(adapter="postmark", key="key")) == (
        "GET", "https://api.postmarkapp.com/server",
    )
    send_urls = set(http.ENDPOINTS.values())
    for adapter, (_method, url) in http.PROBES.items():
        assert url not in send_urls
        assert adapter in http.API_SPECS
    assert set(http.API_SPECS) - set(http.PROBES) == {"sendpulse"}
    assert http._probe_target(ProviderAPI(
        adapter="discovered", key="key", discovered={
            "endpoint": "https://api.example.com/send", "auth": "bearer",
            "auth_header": "Authorization",
            "mapping": {"from": "from", "to": "to", "subject": "subject", "text": "text"},
            "response_id_path": "id",
        },
    )) is None


def test_emaillabs_contract_and_response():
    api = ProviderAPI(adapter="emaillabs", key="app", secret="auth", smtp_account="1.smtp")
    body = http.payload(api, RAW, ORIGIN, [TO])
    assert http._endpoint(api) == "https://api.emaillabs.io/v2.1/email"
    assert body["smtpAccount"] == "1.smtp"
    assert body["content"] == {"text": "body"}
    assert body["headers"] == {"X-TRACKING-OFF": "1"}
    assert "text" not in body and body["from"] == {"email": ORIGIN}
    accepted = {"meta": {"numberOfErrors": 0}, "data": [{"to": [{"messageId": "lab-1"}]}]}
    assert http.classify("emaillabs", 200, accepted, "").remote_id == "lab-1"
    rejected = {"errors": [{"code": "E-1"}], "meta": {"numberOfErrors": 1}}
    assert http.classify("emaillabs", 200, rejected, "").classification == "rejected"


@pytest.mark.parametrize(
    ("adapter", "credentials", "region", "stream", "endpoint", "header", "value"),
    [
        ("smtp2go", {}, "eea", None, "https://eu2-api.smtp2go.com/v3/email/mime",
         "X-Smtp2go-Api-Key", "key"),
        ("smtp2go", {}, "au", None, "https://au-api.smtp2go.com/v3/email/mime",
         "X-Smtp2go-Api-Key", "key"),
        ("brevo", {}, "global", None, "https://api.brevo.com/v3/smtp/email", "api-key", "key"),
        ("mailjet", {"secret": "secret"}, "global", None, "https://api.mailjet.com/v3.1/send",
         "Authorization", "Basic " + base64.b64encode(b"key:secret").decode()),
        ("mailtrap", {}, "eu", "bulk", "https://bulk.api.eu.mailtrap.io/api/send",
         "Authorization", "Bearer key"),
        ("resend", {}, "global", None, "https://api.resend.com/emails",
         "Authorization", "Bearer key"),
        ("mailgun", {"domain": "mg.example.test"}, "eu", None,
         "https://api.eu.mailgun.net/v3/mg.example.test/messages", "Authorization",
         "Basic " + base64.b64encode(b"api:key").decode()),
        ("elasticemail", {}, "global", None, "https://api.elasticemail.com/v5/emails/transactional",
         "X-Auth-Token", "key"),
        ("ahasend", {"account_id": "account"}, "global", None,
         "https://api.ahasend.com/v2/accounts/account/messages", "Authorization", "Bearer key"),
        ("mailersend", {}, "global", None, "https://api.mailersend.com/v1/email",
         "Authorization", "Bearer key"),
        ("postmark", {}, "global", None, "https://api.postmarkapp.com/email",
         "X-Postmark-Server-Token", "key"),
        ("emaillabs", {"secret": "secret", "smtp_account": "1.smtp"}, "global", None,
         "https://api.emaillabs.io/v2.1/email", "Application-Key", "key"),
        ("onesignal", {}, "global", None, "https://api.onesignal.com/notifications?c=email",
         "Authorization", "Key key"),
    ],
)
async def test_builtin_endpoint_and_auth(
    adapter, credentials, region, stream, endpoint, header, value,
):
    api = ProviderAPI(
        adapter=adapter, key="key", region=region, stream=stream, app_id=uuid4(),
        allow_subscriptions=True, **credentials,
    )
    headers = await http.headers(api)
    assert http._endpoint(api) == endpoint
    assert headers[header] == value
    if adapter == "emaillabs":
        assert headers["Authorization"] == "secret"


async def test_sendpulse_uses_oauth_token(monkeypatch):
    async def token(api):
        assert api.secret == "secret"
        return "oauth-token"

    monkeypatch.setattr(http, "_sendpulse_token", token)
    api = ProviderAPI(adapter="sendpulse", key="client", secret="secret")
    assert http._endpoint(api) == "https://api.sendpulse.com/smtp/emails"
    assert await http.headers(api) == {"Authorization": "Bearer oauth-token"}


@pytest.mark.parametrize(
    ("adapter", "data", "headers", "result"),
    [
        ("brevo", {"messageId": "brevo-1"}, {}, "sent"),
        ("mailjet", {"Messages": [{"Status": "success", "To": [{"MessageID": 1}]}]}, {}, "sent"),
        ("mailtrap", {"success": True, "message_ids": ["mailtrap-1"]}, {}, "sent"),
        ("sendpulse", {"result": True, "data": {"id": "sendpulse-1"}}, {}, "sent"),
        ("postmark", {"ErrorCode": 0, "MessageID": "postmark-1"}, {}, "sent"),
        ("mailersend", {}, {"X-Message-Id": "mailersend-1"}, "sent"),
        ("mailjet", {"Messages": [{"Status": "error"}]}, {}, "rejected"),
        ("sendpulse", {"result": False}, {}, "rejected"),
        ("ahasend", {"data": [{"id": "aha-1", "status": "queued"}]}, {}, "sent"),
        ("ahasend", {"data": [{"id": "aha-1", "status": "sent"}]}, {}, "uncertain"),
        ("elasticemail", {"data": {"TransactionId": "elastic-1"}}, {}, "sent"),
        ("mailgun", {"id": "<mailgun-1>"}, {}, "sent"),
        ("emaillabs", {"data": [{"to": [{"messageId": "lab-1"}]}]}, {}, "sent"),
    ],
)
def test_named_adapter_response_classification(
    adapter: str, data: dict, headers: dict[str, str], result: str,
):
    outcome = http.classify(adapter, 200, data, "", headers)

    assert outcome.classification == result


def _discovered(state="draft", endpoint="https://api.example.com/v1/send"):
    return {
        "endpoint": endpoint, "auth": "bearer", "auth_header": "Authorization",
        "mapping": {"from": "from", "to": "to", "subject": "subject", "text": "text"},
        "response_id_path": "id", "state": state,
    }


async def test_discovered_lifecycle_cannot_skip_approval(gateway, monkeypatch):
    ctx, _sink, client, _requests, _answer = gateway
    form = {"name": "found", "display_name": "Found", "transport": "api", "priority": 1,
            "enabled": True, "api": {"adapter": "discovered", "key": "secret-key",
                                     "discovered": _discovered("approved")}}
    assert (await client.post("/api/providers", json=form)).status_code == 201
    saved = ctx.registry.get("found")
    assert saved.api.discovered.state == "draft" and not saved.enabled
    assert (await client.post("/api/providers/found/enable")).status_code == 409
    detail = await client.get("/api/providers/found")
    assert detail.status_code == 200 and "secret-key" not in detail.text
    assert detail.json()["api"]["discovered"]["endpoint"] == form["api"]["discovered"]["endpoint"]

    async def fake_send(api, body, token):
        assert body["to"] == ["ops@example.com"] and api.key == "secret-key"
        return sender.RelayResult(sender.SENT, None, "accepted", True, remote_id="remote-1")

    monkeypatch.setattr(http, "send", fake_send)
    assert (await client.post("/api/providers/found/test-discovered",
                              json={"test_recipient": "not an email"})).status_code == 422
    assert (await client.post("/api/providers/found/test-discovered",
                              json={"test_recipient": "ops@example.com"})).status_code == 200
    assert ctx.registry.get("found").api.discovered.state == "tested"
    assert (await client.post("/api/providers/found/enable")).status_code == 409
    assert (await client.post("/api/providers/found/approve-discovered")).status_code == 200
    assert ctx.registry.get("found").api.discovered.state == "approved"
    assert not ctx.registry.is_enabled("found")
    assert (await client.post("/api/providers/found/enable")).status_code == 200
    assert ctx.registry.is_enabled("found")

    changed = _discovered("approved", "https://api.example.com/v1/other")
    edited = {**form, "api": {"adapter": "discovered", "key": "secret-key", "discovered": changed}}
    assert (await client.put("/api/providers/found", json=edited)).status_code == 200
    assert ctx.registry.get("found").api.discovered.state == "draft"
    assert not ctx.registry.is_enabled("found")
    assert DiscoveredAPI.model_validate(changed).state == "approved"
