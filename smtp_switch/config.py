"""Configuration models and loader.

Config is read from a YAML file (path via ``SMTP_SWITCH_CONFIG`` env var, default
``config.yaml``). Any leaf value may be overridden by an environment variable of
the form ``SMTP_SWITCH_<SECTION>__<KEY>`` (double underscore = nesting), which is
handy for injecting secrets in a container.
"""

from __future__ import annotations

import ipaddress
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)
from pydantic_settings.sources import InitSettingsSource
from sqlalchemy.engine import URL

DEFAULT_CONFIG_PATH = "config.yaml"
ENV_PREFIX = "SMTP_SWITCH_"

PositiveInt = Annotated[int, Field(gt=0)]
NonNegInt = Annotated[int, Field(ge=0)]
Port = Annotated[int, Field(ge=1, le=65535)]


def advertised_host(value: str) -> str:
    value = value.strip().lower()
    if not value:
        return value
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        from smtp_switch.providers.catalog import hostname

        if hostname(value) != value:
            raise ValueError("Enter a hostname without a port or URL") from None
    else:
        if address.is_unspecified:
            raise ValueError("A wildcard bind address is not a client hostname")
    return value


class TLSConfig(BaseModel):
    cert_file: Path | None = None
    key_file: Path | None = None
    require_starttls: bool = False
    check_interval: NonNegInt = 3600
    expiry_warning: NonNegInt = 30

    @model_validator(mode="after")
    def _check_pair(self) -> TLSConfig:
        if bool(self.cert_file) ^ bool(self.key_file):
            raise ValueError("tls.cert_file and tls.key_file must be set together")
        if self.require_starttls and not self.cert_file:
            raise ValueError("tls.require_starttls is true but no cert_file/key_file given")
        return self

    @property
    def enabled(self) -> bool:
        return self.cert_file is not None


class IngressConfig(BaseModel):
    public_host: str = ""
    docker_host: str = ""
    public_port: Port | None = None
    published_address: str = ""
    guide_port: Port | None = None
    guide_docker_host: str = ""
    _hosts = field_validator("public_host", "docker_host")(advertised_host)
    host: str = "0.0.0.0"
    port: NonNegInt = 2525  # 0 => bind an ephemeral port (tests)
    hostname: str = "smtp-switch.local"
    tls: TLSConfig = Field(default_factory=TLSConfig)
    allowed_ips: list[str] = Field(default_factory=lambda: ["127.0.0.1/32", "::1/128"])
    max_message_bytes: PositiveInt = 26_214_400  # 25 MiB
    require_auth: bool = True

    @field_validator("allowed_ips")
    @classmethod
    def _validate_cidrs(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("Provide at least one source IP or subnet")
        for entry in v:
            ipaddress.ip_network(entry, strict=False)
        return v

    @property
    def allowed_networks(self) -> list[ipaddress._BaseNetwork]:
        return [ipaddress.ip_network(e, strict=False) for e in self.allowed_ips]


class RetryConfig(BaseModel):
    base_delay_seconds: PositiveInt = 30
    max_delay_seconds: PositiveInt = 3600
    max_attempts: PositiveInt = 12
    max_age_hours: PositiveInt = 48
    jitter_ratio: float = Field(default=0.2, ge=0, le=1)

    @model_validator(mode="after")
    def _order(self) -> RetryConfig:
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueError("retry.max_delay_seconds must be >= base_delay_seconds")
        return self


class DispatchConfig(BaseModel):
    workers: PositiveInt = 4
    spool_dir: Path = Path("./data/spool")
    claim_batch_size: PositiveInt = 20
    poll_interval_seconds: float = Field(default=1.0, gt=0)
    failover_per_tick: PositiveInt = 3
    no_capacity_backoff_seconds: PositiveInt = 20
    retry: RetryConfig = Field(default_factory=RetryConfig)
    # Housekeeping: how long to keep terminal messages (and their spooled bodies)
    # before a background sweep deletes them. 0 disables the sweep.
    sent_retention_hours: NonNegInt = 168      # 7 days
    deadletter_retention_hours: NonNegInt = 720  # 30 days


class ProviderLimits(BaseModel):
    max_concurrent: PositiveInt | None = None
    per_second: PositiveInt | None = None
    per_minute: PositiveInt | None = None
    per_hour: PositiveInt | None = None
    per_day: PositiveInt | None = None
    per_month: PositiveInt | None = None
    month_reset_day: Annotated[int, Field(ge=1, le=31)] | Literal["last"] = 1

    @property
    def sliding_windows(self) -> dict[str, tuple[int, int]]:
        """window name -> (span_seconds, limit) for limits enforced via send_log."""
        out: dict[str, tuple[int, int]] = {}
        if self.per_second:
            out["per_second"] = (1, self.per_second)
        if self.per_minute:
            out["per_minute"] = (60, self.per_minute)
        if self.per_hour:
            out["per_hour"] = (3600, self.per_hour)
        return out

    @property
    def max_window_span(self) -> int:
        spans = [span for span, _ in self.sliding_windows.values()]
        return max(spans) if spans else 0


class ProviderSMTP(BaseModel):
    host: str
    port: PositiveInt = 587
    starttls: bool = True
    tls: bool = False  # implicit TLS (port 465 style); mutually exclusive with starttls
    username: str | None = None
    password: str | None = None
    timeout_seconds: PositiveInt = 30
    verify_cert: bool = True

    @model_validator(mode="after")
    def _tls_mode(self) -> ProviderSMTP:
        if self.tls and self.starttls:
            raise ValueError("provider smtp: set only one of tls (implicit) or starttls")
        return self


DEMO_API_ENABLED = False


class DiscoveredAPI(BaseModel):
    """An operator-reviewed JSON API contract derived from an OpenAPI document."""

    endpoint: str
    auth: Literal["bearer", "api_key_header"]
    auth_header: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9-]+$")
    mapping: dict[str, str] = Field(min_length=4, max_length=8)
    response_id_path: str = Field(min_length=1, max_length=255)
    state: Literal["draft", "tested", "approved"] = "draft"

    @field_validator("endpoint")
    @classmethod
    def _endpoint(cls, value: str) -> str:
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.query or parts.fragment):
            raise ValueError("Discovered API endpoint must be HTTPS without credentials or query")
        advertised_host(parts.hostname)
        return value

    @field_validator("mapping")
    @classmethod
    def _mapping(cls, value: dict[str, str]) -> dict[str, str]:
        allowed = {"from", "to", "subject", "text", "html", "reply_to"}
        if not {"from", "to", "subject"}.issubset(value) or not ({"text", "html"} & set(value)):
            raise ValueError("Discovered API mapping requires from, to, subject and text or html")
        if set(value) - allowed or any(not path or any(not part.replace("_", "").isalnum()
                for part in path.split(".")) for path in value.values()):
            raise ValueError("Invalid discovered API mapping")
        return value

    @field_validator("response_id_path")
    @classmethod
    def _response_id_path(cls, value: str) -> str:
        if any(not part.replace("_", "").isalnum() for part in value.split(".")):
            raise ValueError("Invalid discovered API response ID path")
        return value


class ProviderAPI(BaseModel):
    model_config = {"extra": "forbid"}
    adapter: Literal[
        "smtp2go", "sendpulse", "brevo", "mailjet", "mailtrap", "resend", "mailgun",
        "elasticemail", "ahasend", "mailersend", "postmark", "emaillabs", "onesignal",
        "discovered", "demo",
    ]
    key: str = Field(repr=False, min_length=1, max_length=4096, pattern=r"^[!-~]+$")
    secret: str | None = Field(default=None, repr=False, min_length=1, max_length=4096,
                               pattern=r"^[!-~]+$")
    domain: str | None = None
    region: Literal["global", "us", "eu", "eea", "au"] = "global"
    account_id: str | None = Field(default=None, max_length=255, pattern=r"^[!-~]+$")
    smtp_account: str | None = Field(default=None, max_length=255, pattern=r"^[!-~]+$")
    stream: str | None = Field(default=None, max_length=255, pattern=r"^[!-~]+$")
    app_id: UUID | None = None
    allow_subscriptions: bool = False
    discovered: DiscoveredAPI | None = None
    tracking: Literal["off", "auto"] = "off"
    webhook_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    webhook_secret: str | None = Field(default=None, repr=False, min_length=8, max_length=255,
                                       pattern=r"^[!-~]+$")
    timeout_seconds: int = Field(default=30, ge=1, le=120)

    @field_validator("domain")
    @classmethod
    def _domain(cls, value: str | None) -> str | None:
        return advertised_host(value) if value else None

    @model_validator(mode="after")
    def consent(self) -> ProviderAPI:
        if self.adapter == "demo" and (not DEMO_API_ENABLED or self.key not in {
            "accept", "deny", "throttle", "timeout", "error", "reject", "partial", "quota"
        }):
            raise ValueError("Invalid simulator scenario or simulator not enabled")
        if self.adapter == "onesignal" and not (self.app_id and self.allow_subscriptions):
            raise ValueError("OneSignal requires an App ID and explicit subscription consent")
        if self.adapter in {"sendpulse", "mailjet", "emaillabs"} and not self.secret:
            raise ValueError(f"{self.adapter} requires an API secret")
        if self.adapter == "mailgun" and not self.domain:
            raise ValueError("Mailgun requires a sending domain")
        if self.adapter == "ahasend" and not self.account_id:
            raise ValueError("AhaSend requires an account ID")
        if self.adapter == "emaillabs" and not self.smtp_account:
            raise ValueError("EmailLabs requires an SMTP account")
        if self.adapter == "discovered" and not self.discovered:
            raise ValueError("Discovered API requires an approved API contract")
        if self.adapter != "discovered" and self.discovered:
            raise ValueError("Only discovered APIs may include a discovered API contract")
        return self


class ProviderConfig(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    transport: Literal["smtp", "api", "api_smtp", "smtp_api"] = "smtp"
    quota_unit: Literal["message", "recipient"] = "message"
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    enabled: bool = True
    priority: int = 100
    smtp: ProviderSMTP | None = None
    api: ProviderAPI | None = None
    tracking: Literal["off", "auto"] = "off"
    tracking_adapter: str | None = Field(default=None, max_length=32)
    webhook_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    webhook_secret: str | None = Field(default=None, repr=False, min_length=8, max_length=255,
                                       pattern=r"^[!-~]+$")
    limits: ProviderLimits = Field(default_factory=ProviderLimits)

    @model_validator(mode="after")
    def check_transports(self) -> ProviderConfig:
        if ("smtp" in self.transport) != bool(self.smtp):
            raise ValueError("SMTP configuration must match the delivery method")
        if ("api" in self.transport) != bool(self.api):
            raise ValueError("API configuration must match the delivery method")
        if self.api and self.api.adapter == "onesignal" and self.smtp:
            raise ValueError("OneSignal is API only")
        if (self.api and self.api.adapter == "discovered" and self.api.discovered
                and self.enabled and self.api.discovered.state != "approved"):
            raise ValueError("Discovered API must be approved before it can be enabled")
        return self


class CircuitBreakerConfig(BaseModel):
    failure_threshold: PositiveInt = 5
    cooldown_seconds: PositiveInt = 120
    half_open_max_probes: PositiveInt = 1


class WebConfig(BaseModel):
    public_origin: str = ""

    @field_validator("public_origin")
    @classmethod
    def _origin(cls, value: str) -> str:
        value = value.rstrip("/")
        if value:
            parts = urlsplit(value)
            if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                    or parts.path or parts.query or parts.fragment):
                raise ValueError("Expected the HTTPS dashboard origin without a path")
        return value

    host: str = "127.0.0.1"
    port: NonNegInt = 8080  # 0 => bind an ephemeral port (tests)
    session_secret: str = Field(default="change-me-in-config", min_length=8)
    session_ttl_seconds: PositiveInt = 86_400
    allow_private_relays: bool = False


class DatabaseConfig(BaseModel):
    url: str = Field(default="sqlite+aiosqlite:///./data/smtp_switch.db", repr=False)
    host: str | None = None
    port: int = Field(default=5432, ge=1, le=65535)
    user: str = "smtp_switch"
    name: str = "smtp_switch"
    password: str | None = Field(default=None, repr=False)
    ssl_mode: Literal[
        "disable", "allow", "prefer", "require", "verify-ca", "verify-full"
    ] = "prefer"
    pool_size: PositiveInt = 5
    max_overflow: NonNegInt = 10
    connect_timeout: PositiveInt = 10
    connect_retries: NonNegInt = 10
    echo: bool = False
    auto_create: bool = True

    @model_validator(mode="after")
    def database_url(self) -> DatabaseConfig:
        if self.host:
            self.url = URL.create(
                "postgresql+asyncpg", self.user, self.password, self.host, self.port, self.name,
                query={"ssl": self.ssl_mode},
            ).render_as_string(hide_password=False)
        elif self.url.startswith("postgresql://"):
            self.url = self.url.replace("postgresql://", "postgresql+asyncpg://", 1)
        return self


class LoggingConfig(BaseModel):
    model_config = {"populate_by_name": True}

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_format: bool = Field(default=True, alias="json")


class MetricsConfig(BaseModel):
    enabled: bool = True


class _YamlSource(PydanticBaseSettingsSource):
    """Reads the whole settings tree from a YAML file."""

    def __init__(self, settings_cls: type[BaseSettings], data: dict):
        super().__init__(settings_cls)
        self._data = data

    def get_field_value(self, field, field_name):  # pragma: no cover - unused hook
        return self._data.get(field_name), field_name, False

    def __call__(self) -> dict:
        return self._data


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter="__",
        extra="ignore",
    )

    # Populated by load_settings() before source resolution.
    _yaml_data: dict = {}

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        yaml_data: dict = {}
        if isinstance(init_settings, InitSettingsSource):
            yaml_data = dict(init_settings.init_kwargs)
        # Priority: env vars > .env > YAML file > file secrets.
        return (
            env_settings,
            dotenv_settings,
            _YamlSource(settings_cls, yaml_data),
            file_secret_settings,
        )

    ingress: IngressConfig = Field(default_factory=IngressConfig)
    dispatch: DispatchConfig = Field(default_factory=DispatchConfig)
    providers: list[ProviderConfig] = Field(default_factory=list)
    circuit_breaker: CircuitBreakerConfig = Field(default_factory=CircuitBreakerConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    metrics: MetricsConfig = Field(default_factory=MetricsConfig)

    @model_validator(mode="after")
    def _validate_providers(self) -> Settings:
        names = [p.name for p in self.providers]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            raise ValueError(f"duplicate provider names: {sorted(dupes)}")
        return self

    @property
    def enabled_providers(self) -> list[ProviderConfig]:
        return sorted(
            (p for p in self.providers if p.enabled),
            key=lambda p: (p.priority, p.name),
        )

    def provider(self, name: str) -> ProviderConfig | None:
        return next((p for p in self.providers if p.name == name), None)


def load_settings(path: str | os.PathLike[str] | None = None) -> Settings:
    """Load settings from a YAML file, then let env vars override."""
    cfg_path = Path(path or os.environ.get(f"{ENV_PREFIX}CONFIG", DEFAULT_CONFIG_PATH))
    file_data: dict = {}
    if cfg_path.is_file():
        loaded = yaml.safe_load(cfg_path.read_text()) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"{cfg_path}: top level must be a mapping")
        file_data = loaded
    elif path is not None:
        raise FileNotFoundError(f"config file not found: {cfg_path}")
    return Settings(**file_data)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
