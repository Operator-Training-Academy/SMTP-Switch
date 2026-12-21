"""Exercise the dashboard on a fresh node with real loopback SMTP traffic."""

import asyncio
import smtplib

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from smtp_switch.db.models import ManagedProvider, Message
from smtp_switch.db.session import session_scope
from smtp_switch.main import Application
from smtp_switch.web.app import create_app
from tests.conftest import make_settings
from tests.fakeprovider import FakeProvider
from tests.send_demo import send_pair
from tests.test_integration_delivery import _wait_status


@pytest.fixture
async def dashboard(tmp_path_dir, monkeypatch):
    monkeypatch.setenv("SMTP_SWITCH_MASTER_KEY", Fernet.generate_key().decode())
    settings = make_settings(tmp_path_dir)
    settings.ingress.require_auth = True
    settings.web.allow_private_relays = True
    node = Application(settings, with_web=False)
    ctx = await node.start()
    web = create_app(ctx)
    try:
        async with web.router.lifespan_context(web), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=web), base_url="http://test"
        ) as client:
            assert (await client.get("/api/catalog")).status_code == 401
            data = {"username": "test", "password": "testing only", "token": "invalid"}
            assert (await client.post("/api/setup", json=data)).status_code == 403
            data["token"] = web.state.setup_token
            assert (await client.post("/api/setup", json=data)).status_code == 200
            assert (await client.post("/api/setup", json=data)).status_code == 403
            assert (await client.get("/settings")).status_code == 200
            yield node, client
    finally:
        await node.stop()


async def test_manage_encrypted_provider(dashboard):
    node, client = dashboard
    data = {"name": "first", "preset_domain": "example.org", "smtp": {
        "host": "mail.example.org", "username": "secretlogin", "password": "secretvalue",
    }}
    r = await client.post("/api/providers", json=data, headers={"Origin": "https://bad.example"})
    assert r.status_code == 403
    assert (await client.post("/api/providers", json=data)).status_code == 201
    assert (await client.post("/api/providers", json=data)).status_code == 409
    async with session_scope() as db:
        row = await db.get(ManagedProvider, "first")
        assert "secretvalue" not in row.encrypted_config
    for path in ["/api/overview", "/api/providers/first", "/providers", "/api/catalog"]:
        res = await client.get(path)
        assert res.status_code == 200
        assert "secretvalue" not in res.text and "secretlogin" not in res.text
    await node.stop()
    ctx = await node.start()
    assert ctx.registry.get("first").smtp.password == "secretvalue"
    assert not ctx.registry.is_enabled("first")


async def test_disable_revokes_administrator_access(dashboard):
    _, client = dashboard
    original = httpx.Cookies(client.cookies)
    other = {"username": "second", "password": "second-testing-password"}
    assert (await client.post("/api/administrators", json=other)).status_code == 201
    assert "second" in (await client.get("/settings")).text
    assert (await client.post("/api/administrators/1/toggle")).status_code == 409
    assert (await client.post("/api/login", json=other)).status_code == 200
    secondary = httpx.Cookies(client.cookies)
    client.cookies = original
    assert (await client.post("/api/administrators/2/toggle")).status_code == 200
    client.cookies = secondary
    assert (await client.get("/api/overview")).status_code == 401


async def test_dynamic_routing_and_recipient_quotas(dashboard):
    node, client = dashboard
    a, b = FakeProvider(), FakeProvider()
    await a.start()
    await b.start()
    try:
        for i, sink in enumerate((a, b), 1):
            data = {"name": f"relay{i}", "priority": i, "enabled": True,
                    "quota_unit": "recipient", "limits": {"per_day": 1, "per_month": 2},
                    "smtp": {"host": sink.host, "port": sink.port, "starttls": False}}
            assert (await client.post("/api/provider-test", json=data)).status_code == 200
            assert sink.count == 0
            assert (await client.post("/api/providers", json=data)).status_code == 201
        ctx = node.ctx
        assert await ctx.dispatcher.router.select(recipients=2) is None
        account = {"username": "sender", "password": "demo-sender-pass"}
        assert (await client.post("/api/accounts", json=account)).status_code == 200
        await asyncio.to_thread(send_pair, **account, port=ctx.ingress.port)
        async with session_scope() as db:
            ids = (await db.scalars(select(Message.id))).all()
        delivered = [await _wait_status(mid, "sent") for mid in ids]
        assert {msg.provider_used for msg in delivered} == {"relay1", "relay2"}
        assert a.count == b.count == 1
        data["limits"]["per_day"] = 3
        assert (await client.put("/api/providers/relay2", json=data)).status_code == 200
        assert (await ctx.rate_limiter.check("relay2")).headroom["per_day"] == 2
        assert (await client.delete("/api/providers/relay2")).status_code == 200
        assert ctx.registry.get("relay2") is None
        msg = next(m for m in delivered if m.provider_used == "relay2")
        history = (await client.get(f"/api/messages/{msg.id}")).json()
        assert history["message"]["provider_used"] == "relay2"
    finally:
        await a.stop()
        await b.stop()


async def test_application_guide_restrictions_and_usage(dashboard):
    node, client = dashboard
    a, b = FakeProvider(), FakeProvider()
    await a.start()
    await b.start()
    try:
        for i, sink in enumerate((a, b), 1):
            data = {"name": f"relay{i}", "priority": i, "enabled": True,
                    "smtp": {"host": sink.host, "port": sink.port, "starttls": False}}
            assert (await client.post("/api/providers", json=data)).status_code == 201
        credentials = {"username": "moodle", "password": "unique-demo-pass"}
        options = {"name": "Moodle Production", "kind": "Moodle", "per_day": 1,
                   "providers": ["relay2"], "sender_domains": ["example.test"]}
        response = await client.post("/api/accounts", json={**credentials, "options": options})
        assert response.status_code == 200
        with pytest.raises(smtplib.SMTPDataError) as error:
            await asyncio.to_thread(send_pair, **credentials, port=node.ctx.ingress.port)
        assert error.value.smtp_code == 452
        async with session_scope() as db:
            mid = (await db.scalars(select(Message.id))).one()
        assert (await _wait_status(mid, "sent")).provider_used == "relay2"
        assert a.count == 0 and b.count == 1
        page = (await client.get("/applications")).text
        assert "Moodle Production" in page and "Quota reached" in page
        assert credentials["password"] not in page
        assert "Dashboard administrators" not in page
        messages = await client.get("/api/messages?application=moodle&provider=relay2")
        assert len(messages.json()["messages"]) == 1
        assert not (await client.get("/api/messages?application=other")).json()["messages"]
        await client.delete(f"/api/messages/{mid}")
        profile = (await client.get("/api/accounts")).json()["accounts"][0]
        assert profile["counts"]["per_day"] == profile["counts"]["per_month"] == 1
    finally:
        await a.stop()
        await b.stop()
