"""Read-side helpers shared by the HTML views and the JSON API."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from smtp_switch.applications import ApplicationOptions, new_profile, usage
from smtp_switch.db.models import (
    Account,
    ApplicationProfile,
    DeliveryAttempt,
    Message,
    MessageStatus,
)
from smtp_switch.db.session import session_scope
from smtp_switch.dispatch.health import health_key
from smtp_switch.providers.http import ENDPOINTS
from smtp_switch.runtime import RuntimeContext
from smtp_switch.tracking import tracking_mode
from smtp_switch.util import utcnow


async def queue_counts() -> dict[str, int]:
    async with session_scope() as db:
        rows = (
            await db.execute(select(Message.status, func.count()).group_by(Message.status))
        ).all()
    out = {s.value: 0 for s in MessageStatus}
    for status, count in rows:
        out[str(status)] = count
    return out


async def throughput(minutes: int = 60) -> dict[str, int]:
    since = utcnow() - timedelta(minutes=minutes)
    async with session_scope() as db:
        sent = (
            await db.execute(
                select(func.count()).select_from(Message).where(
                    Message.status == MessageStatus.SENT, Message.sent_at >= since
                )
            )
        ).scalar_one()
        received = (
            await db.execute(
                select(func.count()).select_from(Message).where(Message.received_at >= since)
            )
        ).scalar_one()
        deadlettered = (
            await db.execute(
                select(func.count()).select_from(Message).where(
                    Message.status == MessageStatus.DEADLETTER, Message.received_at >= since
                )
            )
        ).scalar_one()
    return {"window_minutes": minutes, "received": received, "sent": sent,
            "deadlettered": deadlettered}


async def provider_overview(ctx: RuntimeContext) -> list[dict[str, Any]]:
    breaker_snap = ctx.breaker.snapshot()
    out: list[dict[str, Any]] = []
    for cfg in ctx.registry.all():
        check = await ctx.rate_limiter.check(cfg.name, config=cfg)
        limits = cfg.limits
        limit_map = {
            "per_second": limits.per_second,
            "per_minute": limits.per_minute,
            "per_hour": limits.per_hour,
            "per_day": limits.per_day,
            "per_month": limits.per_month,
            "concurrent": limits.max_concurrent,
        }
        windows = []
        for window, limit in limit_map.items():
            if limit is None:
                continue
            room = (check.headroom or {}).get(window, limit)
            entry: dict[str, Any] = {
                "window": window,
                "limit": limit,
                "used": check.quota_used.get(window, max(0, limit - room)),
                "headroom": room,
            }
            if window in check.resets_at:
                reset = check.resets_at[window]
                entry["resets_at"] = reset.isoformat() + "Z"
                entry["reset_label"] = reset.strftime("%d %b %Y, %H:%M UTC").lstrip("0")
            windows.append(entry)
        period = [item["headroom"] for item in windows
                  if item["window"] in {"per_day", "per_month"}]
        methods = cfg.transport.split("_")
        states = {t: breaker_snap.get(health_key(cfg.name, t), {}) for t in methods}
        bs = states[methods[0]]
        available = any(ctx.breaker.is_available(health_key(cfg.name, t)) for t in methods)
        smtp = cfg.smtp
        mode = ("TLS" if smtp.tls else "STARTTLS" if smtp.starttls else "Plaintext") if smtp else ""
        cooling = ctx.breaker.cooling(cfg.name)
        out.append({
            "name": cfg.name,
            "display_name": cfg.display_name or cfg.name,
            "managed": cfg.name in ctx.registry.managed,
            "tracking_mode": tracking_mode(cfg),
            "quota_unit": cfg.quota_unit,
            "month_reset_day": limits.month_reset_day,
            "priority": cfg.priority,
            "enabled": ctx.registry.is_enabled(cfg.name),
            "config_enabled": cfg.enabled,
            "breaker": bs.get("status", "closed"),
            "consecutive_failures": bs.get("consecutive_failures", 0),
            "last_failure_at": bs.get("last_failure_at"),
            "last_success_at": bs.get("last_success_at"),
            "inflight": ctx.rate_limiter.inflight(cfg.name),
            "accepting": (ctx.registry.is_enabled(cfg.name) and check.allowed
                          and available and not cooling),
            "blocking_window": check.blocking_window,
            "windows": windows,
            "quota_remaining": min(period) if period else None,
            "transport": " → ".join(methods).upper(),
            "methods": {t: states[t].get("status", "closed") for t in methods},
            "cooldown": ctx.breaker.cooldowns.get(cfg.name) if cooling else None,
            "api_endpoint": (cfg.api.discovered.endpoint if cfg.api and cfg.api.discovered
                             else ENDPOINTS.get(cfg.api.adapter) if cfg.api else None),
            "api_state": cfg.api.discovered.state if cfg.api and cfg.api.discovered else None,
            "tls_mode": mode,
            "smtp_host": f"{smtp.host}:{smtp.port}" if smtp else None,
        })
    return out


async def applications(ctx: RuntimeContext) -> list[dict]:
    now = utcnow()
    result = []
    async with session_scope() as db:
        rows = await db.execute(select(Account, ApplicationProfile).outerjoin(
            ApplicationProfile).order_by(Account.username))
        for account, profile in rows:
            if profile is None:
                profile = await new_profile(db, account, now)
            options = ApplicationOptions.model_validate(profile.options)
            counts = usage(profile, now)
            status = "Active"
            if not account.enabled:
                status = "Disabled"
            elif ctx.ingress and ctx.ingress.accounts.recent_failure(account.username):
                status = "Authentication error"
            elif any(getattr(options, k) and v >= getattr(options, k) for k, v in counts.items()):
                status = "Quota reached"
            elif not account.last_used_at:
                status = "Awaiting connection"
            elif now - account.last_used_at > timedelta(days=1):
                status = "Inactive"
            result.append({
                "id": account.id, "username": account.username, "enabled": account.enabled,
                "description": account.description, "priority": profile.priority,
                "last_used_at": account.last_used_at, "created_at": account.created_at,
                "options": options.model_dump(), "counts": counts, "status": status,
            })
    return result


async def list_messages(
    *, status: str | None = None, q: str | None = None, limit: int = 50, offset: int = 0,
    application: str | None = None, provider: str | None = None,
) -> list[Message]:
    stmt = select(Message).order_by(Message.received_at.desc()).limit(limit).offset(offset)
    if status:
        stmt = stmt.where(Message.status == status)
    if application:
        stmt = stmt.where(Message.submitting_account == application)
    if provider:
        stmt = stmt.where(Message.provider_used == provider)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            Message.from_addr.ilike(like)
            | Message.subject.ilike(like)
            | Message.message_id_header.ilike(like)
        )
    async with session_scope() as db:
        return list((await db.execute(stmt)).scalars().all())


async def get_message(message_id: int) -> tuple[Message, list[DeliveryAttempt]] | None:
    async with session_scope() as db:
        msg = await db.get(Message, message_id)
        if msg is None:
            return None
        attempts = list(
            (
                await db.execute(
                    select(DeliveryAttempt)
                    .where(DeliveryAttempt.message_id == message_id)
                    .order_by(DeliveryAttempt.attempt_no)
                )
            ).scalars().all()
        )
        db.expunge(msg)
        for a in attempts:
            db.expunge(a)
        return msg, attempts
