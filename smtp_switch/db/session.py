"""Async engine / session factory.

SQLite is opened in WAL mode with a busy timeout so the ingress writer, the
dispatcher workers and the web app can share the file without tripping over
``database is locked``.
"""

from __future__ import annotations

import asyncio
import re
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from smtp_switch.config import Settings
from smtp_switch.db.models import Base
from smtp_switch.logging_setup import get_logger

log = get_logger("db.session")

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def _ensure_sqlite_parent(url: str) -> None:
    """``sqlite`` won't create the directory for a file DB — do it ourselves."""
    m = re.match(r"sqlite(?:\+\w+)?:///(?!:memory:)(.+)$", url)
    if not m:
        return
    path = Path(m.group(1))
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)


def _apply_sqlite_pragmas(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()


def init_engine(settings: Settings) -> AsyncEngine:
    """Create the process-wide engine + sessionmaker (idempotent)."""
    global _engine, _sessionmaker
    if _engine is not None:
        return _engine
    is_sqlite = settings.database.url.startswith("sqlite")
    if is_sqlite:
        _ensure_sqlite_parent(settings.database.url)
    kwargs: dict = {"echo": settings.database.echo, "pool_pre_ping": True, "hide_parameters": True}
    if settings.database.url.startswith("postgresql+"):
        kwargs.update(pool_size=settings.database.pool_size,
                      max_overflow=settings.database.max_overflow,
                      connect_args={"timeout": settings.database.connect_timeout})
    _engine = create_async_engine(settings.database.url, **kwargs)
    if is_sqlite:
        _apply_sqlite_pragmas(_engine)
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_engine() -> AsyncEngine:
    if _engine is None:
        raise RuntimeError("engine not initialised; call init_engine(settings) first")
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    if _sessionmaker is None:
        raise RuntimeError("sessionmaker not initialised; call init_engine(settings) first")
    return _sessionmaker


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """A transactional session: commit on success, rollback on error."""
    maker = get_sessionmaker()
    async with maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def create_all() -> None:
    """Create any missing tables (used for tests and first-run bootstrap)."""
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


def migration_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "migrations"))
    return cfg


def _upgrade(conn: Connection) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = conn
    command.upgrade(cfg, "head")


async def _wait_for_postgres(engine: AsyncEngine, retries: int) -> None:
    for attempt in range(retries + 1):
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return
        except ssl.SSLError:
            raise RuntimeError("PostgreSQL TLS failed; check SSL mode and certificate") from None
        except (OSError, asyncpg.PostgresError, DBAPIError) as exc:
            code = getattr(getattr(exc, "orig", exc), "sqlstate", "") or ""
            if code.startswith("28"):
                raise RuntimeError("PostgreSQL authentication failed; check credentials") from None
            if code == "3D000":
                raise RuntimeError("PostgreSQL database not found; check POSTGRES_DB") from None
            if code and not code.startswith("08") and code not in {"57P03", "53300"}:
                raise
            if attempt == retries:
                raise RuntimeError(
                    f"PostgreSQL unavailable after {attempt + 1} attempts; check network and host"
                ) from None
            log.warning("postgres_connect_retry", retry=attempt + 1, retries=retries)
            await asyncio.sleep((1, 2, 4, 5)[min(attempt, 3)])


async def prepare(settings: Settings) -> None:
    engine = init_engine(settings)
    if engine.dialect.name == "postgresql":
        await _wait_for_postgres(engine, settings.database.connect_retries)
    if not settings.database.auto_create:
        return
    if engine.dialect.name == "postgresql":
        async with engine.begin() as conn:
            await conn.execute(text("SELECT pg_advisory_xact_lock(17423, 1)"))
            try:
                await conn.run_sync(_upgrade)
            except Exception as exc:
                raise RuntimeError("PostgreSQL schema migration failed") from exc
    else:
        await create_all()


async def ping() -> bool:
    async with session_scope() as session:
        await session.execute(text("SELECT 1"))
    return True


async def database_info() -> dict:
    engine = get_engine()
    async with engine.connect() as conn:
        if engine.dialect.name == "postgresql":
            version, size, revision = (await conn.execute(text(
                "SELECT current_setting('server_version'), pg_database_size(current_database()), "
                "(SELECT version_num FROM alembic_version)"
            ))).one()
            label = f"PostgreSQL {version.split()[0]}"
        else:
            version = await conn.scalar(text("SELECT sqlite_version()"))
            size = await conn.scalar(text(
                "SELECT page_count * page_size FROM pragma_page_count(), pragma_page_size()"
            ))
            label = f"SQLite {version}"
            revision = "SQLite"
        return {"engine": label, "size": size, "revision": revision,
                "pool": engine.pool.status()}


async def dispose_engine() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None
