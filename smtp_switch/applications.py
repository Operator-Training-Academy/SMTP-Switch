"""Application policies and UTC submission counts independent of spool retention."""

from datetime import datetime
from ipaddress import ip_network
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtp_switch.config import Port, PositiveInt, advertised_host
from smtp_switch.db.models import Account, ApplicationProfile, Message, SubmissionPolicy
from smtp_switch.ingress.auth import peer_allowed
from smtp_switch.providers.catalog import hostname


class ApplicationOptions(BaseModel):
    name: str = Field(default="", max_length=120)
    kind: str = Field(default="Generic SMTP", max_length=64)
    location: Literal["auto", "docker", "host", "lan", "remote", "custom"] = "auto"
    custom_host: str = ""
    custom_port: Port | None = None
    _host = field_validator("custom_host")(advertised_host)
    sender: str = Field(default="", max_length=320, pattern=r"^$|^[^\s@]+@[^\s@]+$")
    per_day: PositiveInt | None = None
    per_month: PositiveInt | None = None
    per_minute: PositiveInt | None = None
    allowed_ips: list[str] = Field(default_factory=list)
    sender_domains: list[str] = Field(default_factory=list)
    providers: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_location(self):
        if self.location == "custom" and not (self.custom_host and self.custom_port):
            raise ValueError("Custom connections require a hostname and port")
        return self

    @field_validator("allowed_ips")
    @classmethod
    def validate_ips(cls, values: list[str]) -> list[str]:
        return [str(ip_network(v, strict=False)) for v in values]

    @field_validator("sender_domains")
    @classmethod
    def validate_domains(cls, values: list[str]) -> list[str]:
        for value in values:
            if hostname(value) != value.lower():
                raise ValueError("Use sender domains without URLs or ports")
        return [v.lower() for v in values]


def usage(profile: ApplicationProfile, now: datetime) -> dict[str, int]:
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    return {
        "per_minute": profile.minute_count if profile.period == stamp else 0,
        "per_day": profile.day_count if profile.period[:10] == stamp[:10] else 0,
        "per_month": profile.month_count if profile.period[:7] == stamp[:7] else 0,
    }


async def new_profile(db: AsyncSession, acct: Account, now: datetime) -> ApplicationProfile:
    """Seed pre-upgrade accounts from the retained submissions, once."""
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month, day, minute = (await db.execute(select(
        func.count(),
        func.count().filter(Message.received_at >= start.replace(day=now.day)),
        func.count().filter(Message.received_at >= now.replace(second=0, microsecond=0)),
    ).select_from(Message).where(
        Message.submitting_account == acct.username,
        Message.received_at >= max(acct.created_at, start),
    ))).one()
    profile = ApplicationProfile(
        account_id=acct.id, options={}, priority=100, period=now.strftime("%Y-%m-%dT%H:%M"),
        minute_count=minute, day_count=day, month_count=month,
    )
    db.add(profile)
    return profile


class SubmissionRejected(Exception):
    pass


async def record_submission(db: AsyncSession, username: str, now: datetime, peer, msg: Message):
    # Lock the parent even when a legacy account has no profile yet.
    acct = await db.scalar(select(Account).where(Account.username == username).with_for_update())
    if not acct or not acct.enabled:
        raise SubmissionRejected("550 5.7.1 Application disabled or removed")
    profile = await db.get(ApplicationProfile, acct.id)
    if not profile:
        # The just-flushed message is included in the initial count for CLI accounts.
        await new_profile(db, acct, now)
        return
    settings = ApplicationOptions.model_validate(profile.options)
    if not peer_allowed(peer, [ip_network(ip) for ip in settings.allowed_ips]):
        raise SubmissionRejected("550 5.7.1 Source IP not allowed for this application")
    domain = msg.from_addr.rpartition("@")[2].lower()
    if settings.sender_domains and domain not in settings.sender_domains:
        raise SubmissionRejected("550 5.7.1 Envelope sender domain not allowed")
    counts = usage(profile, now)
    for window, used in counts.items():
        limit = getattr(settings, window)
        if limit and used >= limit:
            raise SubmissionRejected(f"452 4.7.0 Application limit reached: {window}")
    profile.period = now.strftime("%Y-%m-%dT%H:%M")
    profile.minute_count = counts["per_minute"] + 1
    profile.day_count = counts["per_day"] + 1
    profile.month_count = counts["per_month"] + 1
    if settings.providers or profile.priority != 100:
        db.add(SubmissionPolicy(message_id=msg.id, priority=profile.priority,
                                providers=settings.providers))
