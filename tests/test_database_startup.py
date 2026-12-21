from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest

from smtp_switch.db.session import _wait_for_postgres


async def test_unavailable_database_has_bounded_retries(monkeypatch):
    engine = MagicMock()
    engine.connect.side_effect = ConnectionRefusedError()
    delay = AsyncMock()
    monkeypatch.setattr("smtp_switch.db.session.asyncio.sleep", delay)
    with pytest.raises(RuntimeError, match="3 attempts"):
        await _wait_for_postgres(engine, 2)
    assert engine.connect.call_count == 3
    assert delay.await_count == 2


async def test_bad_password_fails_without_retry():
    engine = MagicMock()
    engine.connect.side_effect = asyncpg.InvalidPasswordError()
    with pytest.raises(RuntimeError, match="authentication failed"):
        await _wait_for_postgres(engine, 5)
    assert engine.connect.call_count == 1
