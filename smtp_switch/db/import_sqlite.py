"""Offline, one-way copy into an empty PostgreSQL schema."""

import os
from pathlib import Path
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, inspect, select, text, tuple_
from sqlalchemy.ext.asyncio import create_async_engine

from smtp_switch.config import ProviderConfig
from smtp_switch.db.models import Base
from smtp_switch.db.session import get_engine


def _validate(table: str, row: dict, spool: Path) -> None:
    if table == "managed_providers":
        try:
            key = Fernet(os.environ["SMTP_SWITCH_MASTER_KEY"])
            raw = key.decrypt(row["encrypted_config"].encode())
            if ProviderConfig.model_validate_json(raw).name != row["name"]:
                raise ValueError
        except (KeyError, InvalidToken, ValueError):
            raise RuntimeError("Invalid provider or wrong SMTP_SWITCH_MASTER_KEY") from None
    if table == "messages":
        path = Path(row["spool_path"]).resolve()
        if (not path.is_relative_to(spool) or not path.is_file()
                or path.stat().st_size != row["size"]):
            raise RuntimeError(f"Check spool mount and size for message {row['id']}")
        if row["status"] == "sending":
            raise RuntimeError("Resolve in-flight SQLite deliveries before migrating")


async def import_sqlite(source: Path, spool: Path) -> dict[str, int]:
    target = get_engine()
    if target.dialect.name != "postgresql":
        raise ValueError("Import requires a PostgreSQL destination")
    path = quote(str(source.resolve(strict=True)))
    spool = spool.resolve()
    reader = create_async_engine(f"sqlite+aiosqlite:///file:{path}?mode=ro&uri=true")
    tables = Base.metadata.sorted_tables
    counts: dict[str, int] = {}
    try:
        async with reader.connect() as src, target.begin() as dest:
            await src.execute(text("BEGIN"))
            names = await src.run_sync(lambda conn: set(inspect(conn).get_table_names()))
            if not {"messages", "accounts", "dashboard_users"} <= names:
                raise ValueError("Not an SMTP-Switch SQLite database")
            if names - set(Base.metadata.tables) - {"alembic_version"}:
                raise ValueError("Unrecognized source tables; check schema version")
            if (await src.execute(text("PRAGMA foreign_key_check"))).first():
                raise ValueError("SQLite foreign key check failed")
            for table in tables:
                await dest.execute(text(f'LOCK TABLE "{table.name}" IN ACCESS EXCLUSIVE MODE'))
                if await dest.scalar(select(1).select_from(table).limit(1)):
                    raise ValueError(f"Destination is not empty: {table.name}")
            for table in tables:
                if table.name not in names:
                    continue  # Older releases lack the newer dashboard tables.
                keys = list(table.primary_key.columns)
                rows = await src.stream(select(table))
                total = 0
                async for batch in rows.mappings().partitions(500):
                    values = [dict(row) for row in batch]
                    for row in values:
                        _validate(table.name, row, spool)
                    await dest.execute(table.insert(), values)
                    expected = {tuple(r[k.name] for k in keys): r for r in values}
                    query = select(table).where(tuple_(*keys).in_(list(expected)))
                    saved = await dest.execute(query)
                    for item in saved.mappings():
                        if dict(item) != expected.pop(tuple(item[k.name] for k in keys)):
                            raise RuntimeError(f"Row mismatch in {table.name}")
                    if expected:
                        raise RuntimeError(f"Missing rows in {table.name}")
                    total += len(values)
                if total != await dest.scalar(select(func.count()).select_from(table)):
                    raise RuntimeError(f"Count mismatch in {table.name}")
                counts[table.name] = total
                if total and "id" in table.c:
                    await dest.execute(text(
                        f"SELECT setval(pg_get_serial_sequence(:name, 'id'), max(id)) "
                        f'FROM "{table.name}"'
                    ), {"name": table.name})
    finally:
        await reader.dispose()
    return counts
