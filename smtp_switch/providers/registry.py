"""Merge YAML, encrypted dashboard definitions and runtime toggles in that order."""

from __future__ import annotations

import asyncio
import os

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete, select

from smtp_switch.config import ProviderConfig, Settings
from smtp_switch.db.models import ManagedProvider, Preference, ProviderOverride
from smtp_switch.db.session import session_scope
from smtp_switch.logging_setup import get_logger

log = get_logger("providers.registry")


class ProviderRegistry:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        key = os.getenv("SMTP_SWITCH_MASTER_KEY")
        self.cipher = Fernet(key) if key else None
        self.lock = asyncio.Lock()
        self.managed: set[str] = set()
        self._by_name: dict[str, ProviderConfig] = {p.name: p for p in settings.providers}
        self._overrides: dict[str, bool | None] = {}

    async def refresh_overrides(self) -> None:
        async with session_scope() as session:
            for record in (await session.scalars(select(ManagedProvider))).all():
                if not self.cipher:
                    raise RuntimeError("Restore SMTP_SWITCH_MASTER_KEY to load saved providers")
                try:
                    raw = self.cipher.decrypt(record.encrypted_config.encode())
                    cfg = ProviderConfig.model_validate_json(raw)
                except (InvalidToken, ValueError):
                    raise RuntimeError("Cannot decrypt; check SMTP_SWITCH_MASTER_KEY") from None
                if record.name != cfg.name:
                    raise RuntimeError("Provider record mismatch")
                self._by_name[cfg.name] = cfg
                self.managed.add(cfg.name)
            rows = (await session.execute(select(ProviderOverride))).scalars().all()
            self._overrides = {r.provider: r.enabled for r in rows}

    async def save(self, cfg: ProviderConfig, preset: Preference | None = None) -> None:
        """Called under lock. Publish only after the database commit succeeds."""
        if not self.cipher:
            raise RuntimeError("Missing SMTP_SWITCH_MASTER_KEY")
        token = self.cipher.encrypt(cfg.model_dump_json().encode()).decode()
        async with session_scope() as db:
            await db.merge(ManagedProvider(name=cfg.name, encrypted_config=token))
            await db.execute(delete(ProviderOverride).where(ProviderOverride.provider == cfg.name))
            if preset:
                await db.merge(preset)
        self._by_name[cfg.name] = cfg
        self.managed.add(cfg.name)
        self._overrides.pop(cfg.name, None)

    async def remove(self, name: str) -> None:
        async with session_scope() as db:
            await db.execute(delete(ManagedProvider).where(ManagedProvider.name == name))
            await db.execute(delete(ProviderOverride).where(ProviderOverride.provider == name))
        del self._by_name[name]
        self.managed.remove(name)
        self._overrides.pop(name, None)

    async def set_enabled(self, name: str, enabled: bool | None, note: str | None = None) -> None:
        if name not in self._by_name:
            raise KeyError(name)
        async with session_scope() as session:
            row = await session.get(ProviderOverride, name)
            if row is None:
                row = ProviderOverride(provider=name)
                session.add(row)
            row.enabled = enabled
            row.note = note
        self._overrides[name] = enabled
        log.info("provider_override_set", provider=name, enabled=enabled)

    def all(self) -> list[ProviderConfig]:
        return list(self._by_name.values())

    def get(self, name: str) -> ProviderConfig | None:
        return self._by_name.get(name)

    def is_enabled(self, name: str) -> bool:
        cfg = self._by_name.get(name)
        if cfg is None:
            return False
        override = self._overrides.get(name)
        return cfg.enabled if override is None else override

    def enabled_providers(self) -> list[ProviderConfig]:
        return sorted(
            (p for p in self._by_name.values() if self.is_enabled(p.name)),
            key=lambda p: (p.priority, p.name),
        )
