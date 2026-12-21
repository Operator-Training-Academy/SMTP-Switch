"""Integration checks against a disposable PostgreSQL database per test."""

import asyncio
import os

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import create_async_engine

from smtp_switch.db.import_sqlite import import_sqlite
from smtp_switch.db.models import (
    Account,
    ApplicationProfile,
    Base,
    ManagedProvider,
    Message,
    ProviderQuota,
)
from smtp_switch.dispatch.rate_limiter import RateLimiter
from tests.conftest import provider

pytestmark = pytest.mark.skipif(not os.getenv("TEST_POSTGRES_URL"), reason="PostgreSQL only")


async def test_import_with_spool_and_credentials(db, settings, tmp_path_dir, monkeypatch):
    source = tmp_path_dir / "old.db"
    spool = settings.dispatch.spool_dir
    path = spool / "test.eml"
    path.write_bytes(b"mail")
    key = Fernet.generate_key()
    encrypted = Fernet(key).encrypt(provider("relay", 587).model_dump_json().encode())
    reader = create_async_engine(f"sqlite+aiosqlite:///{source}")
    async with reader.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(insert(Account).values(id=22, username="app", password_hash="hash"))
        await conn.execute(insert(ApplicationProfile).values(account_id=22, options={"a": 1}))
        await conn.execute(insert(ManagedProvider).values(
            name="relay", encrypted_config=encrypted.decode()))
        await conn.execute(insert(Message).values(
            id=3, from_addr="sender@example.com", spool_path=str(path), size=4,
            rcpt_to=["recipient@example.com"]))
        await conn.execute(insert(ProviderQuota).values(
            provider="relay", period_key="2026-01", scope="month", count=23))
    await reader.dispose()
    monkeypatch.setenv("SMTP_SWITCH_MASTER_KEY", Fernet.generate_key().decode())
    with pytest.raises(RuntimeError, match="MASTER_KEY"):
        await import_sqlite(source, spool)
    monkeypatch.setenv("SMTP_SWITCH_MASTER_KEY", key.decode())
    counts = await import_sqlite(source, spool)
    assert counts["messages"] == 1
    async with db.session_scope() as session:
        assert (await session.get(Account, 22)).password_hash == "hash"
        assert (await session.get(ApplicationProfile, 22)).options == {"a": 1}
        assert (await session.get(Message, 3)).rcpt_to == ["recipient@example.com"]
        acct = Account(username="new", password_hash="hash")
        session.add(acct)
        await session.flush()
        assert acct.id == 23
    with pytest.raises(ValueError, match="not empty"):
        await import_sqlite(source, spool)


async def test_postgres_serializes_independent_reservations(db, settings):
    settings.providers = [provider("relay", 587, per_month=2)]
    attempts = await asyncio.gather(*(
        RateLimiter(settings).try_reserve("relay") for _ in range(8)
    ))
    assert sum(r is not None for r in attempts) == 2
