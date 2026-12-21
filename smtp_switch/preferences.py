"""Operator-editable settings. Deployment secrets and listener bindings stay external."""

from pydantic import BaseModel, Field, field_validator

from smtp_switch.config import (
    CircuitBreakerConfig,
    IngressConfig,
    Port,
    RetryConfig,
    Settings,
    advertised_host,
)
from smtp_switch.db.models import Preference
from smtp_switch.db.session import session_scope


class Preferences(BaseModel):
    public_host: str = ""
    guide_docker_host: str = ""
    guide_port: Port | None = None
    _hosts = field_validator("public_host", "guide_docker_host")(advertised_host)
    allowed_ips: list[str] = Field(min_length=1)
    retry: RetryConfig
    breaker: CircuitBreakerConfig
    sent_retention_hours: int = Field(ge=0, le=876000)
    deadletter_retention_hours: int = Field(ge=0, le=876000)
    failover_per_tick: int = Field(ge=1, le=1000)
    no_capacity_backoff_seconds: int = Field(ge=1, le=86400)

    @field_validator("allowed_ips")
    @classmethod
    def validate_ips(cls, value: list[str]) -> list[str]:
        return IngressConfig(allowed_ips=value).allowed_ips

    def apply(self, settings: Settings) -> None:
        if self.public_host or "public_host" in self.model_fields_set:
            settings.ingress.public_host = self.public_host
        settings.ingress.guide_docker_host = self.guide_docker_host
        settings.ingress.guide_port = self.guide_port
        settings.ingress.allowed_ips = self.allowed_ips
        settings.dispatch.retry = self.retry
        settings.dispatch.sent_retention_hours = self.sent_retention_hours
        settings.dispatch.deadletter_retention_hours = self.deadletter_retention_hours
        settings.dispatch.failover_per_tick = self.failover_per_tick
        settings.dispatch.no_capacity_backoff_seconds = self.no_capacity_backoff_seconds
        # CircuitBreaker holds this config object for the lifetime of the process.
        for key, value in self.breaker.model_dump().items():
            setattr(settings.circuit_breaker, key, value)


async def load_preferences(settings: Settings) -> None:
    async with session_scope() as db:
        row = await db.get(Preference, "settings")
        if row:
            Preferences.model_validate(row.value).apply(settings)
