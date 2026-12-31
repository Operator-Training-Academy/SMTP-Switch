"""Dashboard + API smoke tests via an in-process ASGI client."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from smtp_switch.db.models import DashboardUser
from smtp_switch.db.session import session_scope
from smtp_switch.main import Application
from smtp_switch.security import hash_password
from smtp_switch.web.app import create_app
from smtp_switch.web.security import ensure_bootstrap_user
from tests.conftest import make_settings, provider

pytestmark = pytest.mark.asyncio


async def _client(tmp_path_dir, **limits):
    settings = make_settings(tmp_path_dir, [provider("primary", 9999, priority=10, **limits)])
    settings.dispatch.spool_dir.mkdir(parents=True, exist_ok=True)
    app_obj = Application(settings, with_ingress=False, with_web=False)
    await app_obj.start()
    async with session_scope() as db:
        db.add(DashboardUser(username="tester", password_hash=hash_password("password123")))
    fastapi_app = create_app(app_obj.ctx)
    await ensure_bootstrap_user()  # no-op: user already exists
    transport = httpx.ASGITransport(app=fastapi_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    return app_obj, client


async def test_requires_auth_then_logs_in(tmp_path_dir):
    app_obj, client = await _client(tmp_path_dir)
    try:
        r = await client.get("/api/overview")
        assert r.status_code == 401

        r = await client.post(
            "/api/login", json={"username": "tester", "password": "password123"}
        )
        assert r.status_code == 200
        assert client.cookies.get("smtp_switch_session")

        r = await client.get("/api/overview")
        assert r.status_code == 200
        body = r.json()
        assert "queue" in body and "providers" in body
        assert body["providers"][0]["name"] == "primary"
        assert "<time datetime=" not in (await client.get("/providers")).text
    finally:
        await client.aclose()
        await app_obj.stop()


@pytest.mark.parametrize(("anchor", "year", "end", "march"), [
    (29, 2027, 28, 29), (30, 2028, 29, 30), (31, 2027, 28, 31), ("last", 2028, 29, 31),
])
async def test_short_month_capacity(tmp_path_dir, monkeypatch, anchor, year, end, march):
    now = datetime(year, 2, end - 1, 23, 59, 59)
    monkeypatch.setattr("smtp_switch.dispatch.rate_limiter.utcnow", lambda: now)
    app, client = await _client(tmp_path_dir, per_month=1, month_reset_day=anchor)
    try:
        await client.post("/api/login", json={"username": "tester", "password": "password123"})
        limiter = app.ctx.rate_limiter
        reservation = await limiter.try_reserve("primary")
        assert reservation is not None
        await limiter.commit(reservation)
        assert await limiter.try_reserve("primary") is None
        page = (await client.get("/providers")).text
        assert f"{end} Feb {year}, 00:00 UTC" in page
        label = {29: "29th", 30: "30th", 31: "31st", "last": "Last day"}[anchor]
        assert f"Reset schedule: {label} of each month" in page
        now = datetime(year, 2, end)
        check = await limiter.check("primary")
        assert check.allowed and check.resets_at["per_month"] == datetime(year, 3, march)
        assert await limiter.try_reserve("primary") is not None
    finally:
        await client.aclose()
        await app.stop()


@pytest.mark.parametrize("reset_day", [1, 15])
async def test_provider_quota_rollover(tmp_path_dir, monkeypatch, reset_day):
    now = datetime(2026, 12, 31, 23, 59)
    monkeypatch.setattr("smtp_switch.dispatch.rate_limiter.utcnow", lambda: now)
    app_obj, client = await _client(
        tmp_path_dir, per_day=1, per_month=1000, month_reset_day=reset_day, max_concurrent=3
    )
    try:
        await client.post("/api/login", json={"username": "tester", "password": "password123"})
        limiter = app_obj.ctx.rate_limiter
        reservation = await limiter.try_reserve("primary")
        assert reservation is not None
        await limiter.commit(reservation)
        page = (await client.get("/providers")).text
        assert "SMTP · 127.0.0.1:9999 · Plaintext" in page
        assert "1 / 1 used" in page and "0 left" in page
        assert "1 / 1,000 used" in page and "999 left" in page
        assert f"{reset_day} Jan 2027, 00:00 UTC" in page
        assert "concurrent: 0 / 3" in page

        now = datetime(2027, 1, 1)
        data = (await client.get("/api/overview")).json()["providers"][0]
        windows = {w["window"]: w for w in data["windows"]}
        assert windows["per_day"]["used"] == 0
        assert windows["per_day"]["resets_at"] == "2027-01-02T00:00:00Z"
        month = windows["per_month"]
        if reset_day == 1:
            assert month["used"] == 0
            assert month["resets_at"] == "2027-02-01T00:00:00Z"
        else:
            assert month["used"] == 1
            assert month["resets_at"] == "2027-01-15T00:00:00Z"
        assert "resets_at" not in windows["concurrent"]
    finally:
        await client.aclose()
        await app_obj.stop()


async def test_healthz_and_metrics_are_public(tmp_path_dir):
    app_obj, client = await _client(tmp_path_dir)
    try:
        assert (await client.get("/healthz")).status_code == 200
        m = await client.get("/metrics")
        assert m.status_code == 200
        assert "smtp_switch_messages_received_total" in m.text
    finally:
        await client.aclose()
        await app_obj.stop()


async def test_reported_version_matches_package_metadata(tmp_path_dir):
    from importlib.metadata import version

    from smtp_switch import __version__

    assert __version__ == version("smtp-switch") == "0.5.3"
    app_obj, client = await _client(tmp_path_dir)
    try:
        await client.post("/api/login", json={"username": "tester", "password": "password123"})
        settings = (await client.get("/settings")).text
        providers = (await client.get("/providers")).text
        assert f"SMTP-Switch {__version__}" in settings
        assert f"/static/app.css?v={__version__}" in settings
        assert f"/static/providers.js?v={__version__}" in providers
    finally:
        await client.aclose()
        await app_obj.stop()


async def test_account_crud_and_provider_toggle(tmp_path_dir):
    app_obj, client = await _client(tmp_path_dir)
    try:
        await client.post(
            "/api/login", json={"username": "tester", "password": "password123"}
        )
        r = await client.post(
            "/api/accounts",
            json={"username": "billing", "password": "supersecret", "description": "x"},
        )
        assert r.status_code == 200
        r = await client.get("/api/accounts")
        assert [a["username"] for a in r.json()["accounts"]] == ["billing"]

        r = await client.post("/api/providers/primary/disable")
        assert r.status_code == 200
        assert app_obj.ctx.registry.is_enabled("primary") is False

        r = await client.post("/api/providers/primary/enable")
        assert app_obj.ctx.registry.is_enabled("primary") is True

        r = await client.post("/api/providers/nope/disable")
        assert r.status_code == 404
    finally:
        await client.aclose()
        await app_obj.stop()
