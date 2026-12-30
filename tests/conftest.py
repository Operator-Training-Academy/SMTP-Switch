"""Shared fixtures: an isolated settings object + initialised in-memory-ish DB."""

from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

import asyncpg
import httpx
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

from smtp_switch.config import (
    DispatchConfig,
    IngressConfig,
    ProviderConfig,
    ProviderLimits,
    ProviderSMTP,
    Settings,
)
from smtp_switch.db import session as db_session
from smtp_switch.main import Application
from smtp_switch.web.app import create_app


def make_settings(tmp: Path, providers: list[ProviderConfig] | None = None) -> Settings:
    return Settings(
        ingress=IngressConfig(
            host="127.0.0.1",
            port=0,
            require_auth=False,
            allowed_ips=["127.0.0.1/32", "::1/128"],
        ),
        dispatch=DispatchConfig(
            spool_dir=tmp / "spool",
            workers=2,
            poll_interval_seconds=0.1,
            no_capacity_backoff_seconds=1,
        ),
        providers=providers or [],
        database={"url": os.getenv("SWITCH_TEST_URL", f"sqlite+aiosqlite:///{tmp}/switch.db")},
        logging={"level": "WARNING", "json": True},
    )


def provider(
    name: str, port: int, *, priority: int = 100, **limit_kwargs
) -> ProviderConfig:
    return ProviderConfig(
        name=name,
        priority=priority,
        smtp=ProviderSMTP(host="127.0.0.1", port=port, starttls=False, verify_cert=False),
        limits=ProviderLimits(**limit_kwargs),
    )


@pytest_asyncio.fixture
async def tmp_path_dir(monkeypatch):
    with tempfile.TemporaryDirectory(prefix="smtpswitch-test-") as tmp:
        base = os.getenv("TEST_POSTGRES_URL")
        if not base:
            yield Path(tmp)
            return
        admin = await asyncpg.connect(base)
        name = f"test_{uuid.uuid4().hex}"
        try:
            await admin.execute(f'CREATE DATABASE "{name}"')
            url = make_url(base).set(database=name, drivername="postgresql+asyncpg")
            monkeypatch.setenv("SWITCH_TEST_URL", url.render_as_string(hide_password=False))
            yield Path(tmp)
        finally:
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            await admin.close()


@pytest_asyncio.fixture
async def settings(tmp_path_dir):
    s = make_settings(tmp_path_dir)
    s.dispatch.spool_dir.mkdir(parents=True, exist_ok=True)
    yield s


@pytest_asyncio.fixture
async def db(settings):
    await db_session.prepare(settings)
    yield db_session
    await db_session.dispose_engine()


@pytest_asyncio.fixture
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
