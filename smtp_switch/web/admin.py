"""Dashboard administration. Provider credentials never appear in read responses."""

import asyncio
import secrets
from uuid import uuid4

import aiosmtplib
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from smtp_switch.config import ProviderConfig
from smtp_switch.db.models import DashboardUser, DeliveryEvent, Preference
from smtp_switch.db.session import session_scope
from smtp_switch.dispatch.sender import public_socket
from smtp_switch.preferences import Preferences
from smtp_switch.providers import http
from smtp_switch.providers.catalog import catalog, hostname, preset
from smtp_switch.providers.discovery import discover, discover_api
from smtp_switch.security import hash_password
from smtp_switch.tracking import POLL_URLS, WEBHOOK_AUTH, tracking_adapter
from smtp_switch.web.api import LoginBody, login
from smtp_switch.web.security import require_user
from smtp_switch.web.webhooks import MAILERSEND_TEST_KEY

router = APIRouter()


class Administrator(LoginBody):
    username: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")
    password: str = Field(min_length=12, max_length=512)


class Enrollment(Administrator):
    token: str


@router.post("/setup")
async def setup(request: Request, body: Enrollment):
    state = request.app.state
    async with state.ctx.registry.lock:
        if not state.setup_token or not secrets.compare_digest(
            body.token.encode(), state.setup_token.encode()
        ):
            raise HTTPException(403, "Invalid or expired setup token")
        async with session_scope() as db:
            if await db.scalar(select(DashboardUser.id).limit(1)) is not None:
                raise HTTPException(409, "Already configured")
            hashed = hash_password(body.password)
            db.add(DashboardUser(username=body.username, password_hash=hashed))
        state.setup_token = None
    return await login(request, body)


@router.post("/administrators", status_code=201)
async def add_admin(request: Request, body: Administrator, user: str = Depends(require_user)):
    async with request.app.state.ctx.registry.lock, session_scope() as db:
        if await db.scalar(select(DashboardUser.id).where(DashboardUser.username == body.username)):
            raise HTTPException(409, "Administrator already exists")
        hashed = await asyncio.to_thread(hash_password, body.password)
        db.add(DashboardUser(username=body.username, password_hash=hashed))
    return {"ok": True}


@router.post("/administrators/{admin_id}/toggle")
async def toggle_admin(request: Request, admin_id: int, user: str = Depends(require_user)):
    async with request.app.state.ctx.registry.lock, session_scope() as db:
        admin = await db.get(DashboardUser, admin_id)
        if not admin:
            raise HTTPException(404, "Unknown administrator")
        if admin.username == user:
            raise HTTPException(409, "Cannot disable your own account")
        admin.enabled = not admin.enabled
    return {"ok": True}


@router.put("/settings")
async def settings(request: Request, body: Preferences, user: str = Depends(require_user)):
    ctx = request.app.state.ctx
    if not ctx.settings.ingress.require_auth:
        raise HTTPException(409, "Enable SMTP authentication before managing ingress in the UI")
    async with session_scope() as db:
        await db.merge(Preference(key="settings", value=body.model_dump()))
    body.apply(ctx.settings)
    return {"ok": True}


@router.post("/certificate/reload")
async def reload_certificate(request: Request, user: str = Depends(require_user)):
    ingress = request.app.state.ctx.ingress
    if not ingress or not await ingress.reload_certificate():
        raise HTTPException(422, "Check mounted files, hostname, dates and key. No change applied.")
    return {"ok": True}


@router.get("/catalog")
async def list_presets(user: str = Depends(require_user)):
    return await catalog()


@router.get("/discover")
async def lookup(domain: str, user: str = Depends(require_user)):
    try:
        return await discover(hostname(domain))
    except ValueError:
        raise HTTPException(422, "Enter a valid provider domain") from None


@router.get("/discover-api")
async def lookup_api(url: str, user: str = Depends(require_user)):
    try:
        return await discover_api(url)
    except ValueError:
        raise HTTPException(422, "Enter an HTTPS provider or OpenAPI URL") from None


class ProviderForm(ProviderConfig):
    enabled: bool = False
    preset_domain: str | None = None
    keep_credentials: bool = False
    keep_api_key: bool = False


def _one_recipient(value: str) -> str:
    value = value.strip()
    if (any(sep in value for sep in ",; \t\r\n<>") or value.count("@") != 1
            or any(part == "" or "." not in value.split("@", 1)[1] for part in value.split("@"))):
        raise HTTPException(422, "Enter one recipient email address")
    return value


def lock_discovered(cfg: ProviderConfig, old: ProviderConfig | None) -> ProviderConfig:
    """Clients cannot skip draft -> tested -> approved. Contract edits restart the review."""
    api = cfg.api
    if not api or api.adapter != "discovered" or not api.discovered:
        return cfg
    previous = old.api.discovered if old and old.api and old.api.adapter == "discovered" else None
    submitted = api.discovered
    unchanged = bool(previous and previous.endpoint == submitted.endpoint
                     and previous.auth == submitted.auth
                     and previous.auth_header == submitted.auth_header
                     and previous.mapping == submitted.mapping
                     and previous.response_id_path == submitted.response_id_path)
    state = previous.state if unchanged and previous else "draft"
    discovered = submitted.model_copy(update={"state": state})
    return cfg.model_copy(update={
        "enabled": cfg.enabled and state == "approved",
        "api": api.model_copy(update={"discovered": discovered}),
    })


def ensure_tracking(cfg: ProviderConfig, old: ProviderConfig | None) -> ProviderConfig:
    adapter = tracking_adapter(cfg)
    cfg.tracking_adapter = adapter
    if adapter == "mailersend" and cfg.webhook_secret == MAILERSEND_TEST_KEY:
        raise HTTPException(422, "Use the individual MailerSend signing secret or leave blank")
    if not adapter or adapter not in WEBHOOK_AUTH:
        if cfg.tracking == "auto" and not (cfg.api and adapter in POLL_URLS):
            raise HTTPException(422, "Tracking unavailable for this provider and transport")
        cfg.webhook_id = cfg.webhook_secret = None
        return cfg
    if old and tracking_adapter(old) == adapter:
        cfg.webhook_secret = cfg.webhook_secret or old.webhook_secret
        cfg.webhook_id = old.webhook_id or cfg.webhook_id
    if cfg.tracking == "auto":
        # Signature providers issue the secret only after the webhook URL exists.
        if WEBHOOK_AUTH[adapter][0] != "signature":
            cfg.webhook_secret = cfg.webhook_secret or secrets.token_urlsafe(32)
        cfg.webhook_id = cfg.webhook_id or secrets.token_urlsafe(16)
    return cfg


def build_config(ctx, body: ProviderForm, existing: str | None = None) -> ProviderConfig:
    cfg = ProviderConfig.model_validate(body.model_dump(exclude={"preset_domain"}))
    smtp = cfg.smtp
    if len(cfg.name) > 64:
        raise HTTPException(422, "Provider ID must be at most 64 characters")
    old = ctx.registry.get(existing) if existing else None
    if existing and (not old or existing != cfg.name or existing not in ctx.registry.managed):
        raise HTTPException(409, "Only saved dashboard providers can be edited")
    if body.keep_api_key:
        if not cfg.api or not old or not old.api:
            raise HTTPException(422, "Re-enter API credentials after changing provider settings")
        fields = ("adapter", "domain", "region", "account_id", "smtp_account", "stream", "app_id",
                  "discovered")
        if any(getattr(cfg.api, field) != getattr(old.api, field) for field in fields):
            raise HTTPException(422, "Re-enter API credentials after changing provider settings")
        cfg.api.key = old.api.key
        cfg.api.secret = old.api.secret
    if not smtp:
        if body.preset_domain or body.keep_credentials:
            raise HTTPException(422, "This method has no SMTP settings")
        return ensure_tracking(lock_discovered(cfg, old), old)
    try:
        if hostname(smtp.host) != smtp.host.lower():
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Enter a gateway hostname without a URL or port") from None
    if len(cfg.name) > 64 or smtp.port > 65535 or smtp.timeout_seconds > 120:
        raise HTTPException(422, "Check ID (64 characters), port and timeout (max 120s)")
    if body.keep_credentials:
        keys = ("host", "port", "tls", "starttls", "verify_cert")
        if not old or not old.smtp or any(getattr(old.smtp, k) != getattr(smtp, k) for k in keys):
            raise HTTPException(422, "Re-enter credentials after changing connection details")
        smtp.username = old.smtp.username
        smtp.password = old.smtp.password
    if bool(smtp.username) != bool(smtp.password):
        raise HTTPException(422, "Supply both SMTP username and password or neither")
    if not ctx.settings.web.allow_private_relays and (
        not smtp.verify_cert or not (smtp.tls or smtp.starttls)
    ):
        raise HTTPException(422, "Public relays require verified TLS")
    return ensure_tracking(lock_discovered(cfg, old), old)


async def save(ctx, body, existing=None):
    registry = ctx.registry
    async with registry.lock:
        if not registry.cipher:
            raise HTTPException(409, "Configure SMTP_SWITCH_MASTER_KEY first")
        cfg = build_config(ctx, body, existing)
        if not existing and registry.get(cfg.name):
            raise HTTPException(409, "Provider ID already exists")
        saved = None
        if body.preset_domain:
            try:
                domain = hostname(body.preset_domain)
            except ValueError:
                raise HTTPException(422, "Invalid preset domain") from None
            smtp = cfg.smtp
            data = preset(cfg.display_name or cfg.name, domain, smtp.host)
            data.update(port=smtp.port, mode="tls" if smtp.tls else
                        "starttls" if smtp.starttls else "plain", local=True)
            saved = Preference(key="preset:" + domain, value=data)
        await registry.save(cfg, saved)
    return {"ok": True, "name": cfg.name}


@router.post("/providers", status_code=201)
async def create(request: Request, body: ProviderForm, user: str = Depends(require_user)):
    return await save(request.app.state.ctx, body)


@router.put("/providers/{name}")
async def update(
    request: Request, name: str, body: ProviderForm, user: str = Depends(require_user)
):
    return await save(request.app.state.ctx, body, name)


@router.get("/providers/{name}")
async def detail(request: Request, name: str, user: str = Depends(require_user)):
    reg = request.app.state.ctx.registry
    cfg = reg.get(name)
    if not cfg or name not in reg.managed:
        raise HTTPException(404, "Unknown dashboard provider")
    data = cfg.model_dump(exclude={
        "smtp": {"password", "username"}, "webhook_secret": True,
        "api": {"key", "secret", "webhook_secret"},
    })
    data["tracking_ready"] = bool(cfg.webhook_secret)
    data["tracking_adapter"] = tracking_adapter(cfg)
    if cfg.webhook_id:
        async with session_scope() as db:
            receipt = await db.get(Preference, f"webhook:{name}:{cfg.webhook_id}")
            data["last_webhook_received"] = receipt.value["received"] if receipt else None
            if data["tracking_adapter"] == "mailersend":
                ping = await db.get(Preference, f"validation:{name}:{cfg.webhook_id}")
                data["last_webhook_validation"] = ping.value["received"] if ping else None
            data["last_webhook"] = await db.scalar(select(func.max(DeliveryEvent.created_at)).where(
                DeliveryEvent.source == name, DeliveryEvent.external_id.is_not(None)))
    data["enabled"] = reg.is_enabled(name)
    # Some services use API keys as SMTP usernames. Do not send either field back.
    data["authenticated"] = bool(cfg.smtp and cfg.smtp.username)
    return data


@router.post("/providers/{name}/import")
async def import_config(request: Request, name: str, user: str = Depends(require_user)):
    ctx = request.app.state.ctx
    reg = ctx.registry
    async with reg.lock:
        cfg = ctx.settings.provider(name)
        if not cfg or name in reg.managed or not reg.cipher:
            raise HTTPException(409, "Import unavailable or already imported")
        await reg.save(cfg.model_copy(update={"enabled": reg.is_enabled(name)}))
    return {"ok": True}


@router.delete("/providers/{name}")
async def remove(request: Request, name: str, user: str = Depends(require_user)):
    ctx = request.app.state.ctx
    async with ctx.registry.lock:
        if ctx.settings.provider(name):
            raise HTTPException(409, "Remove the original YAML entry and restart first")
        if name not in ctx.registry.managed:
            raise HTTPException(404, "Unknown provider")
        await ctx.registry.remove(name)
    return {"ok": True}


async def test_connection(ctx, cfg, method):
    if method == "api" and cfg.api:
        if cfg.api.adapter in {"discovered", "demo"}:
            raise HTTPException(422, "No non-sending API check is available for this provider.")
        if not await http.probe(cfg.api):
            raise HTTPException(422, "API probe failed. Check key, read permissions and network.")
        return {"ok": True, "api": True}
    if method != "smtp" or not cfg.smtp:
        raise HTTPException(422, "Transport not configured")
    smtp = cfg.smtp
    try:
        async with asyncio.timeout(min(15, smtp.timeout_seconds)):
            kwargs = ({"port": smtp.port} if ctx.settings.web.allow_private_relays else
                      {"sock": await public_socket(smtp)})
            client = aiosmtplib.SMTP(
                hostname=smtp.host, use_tls=smtp.tls, start_tls=smtp.starttls,
                validate_certs=smtp.verify_cert, timeout=10, **kwargs,
            )
            try:
                await client.connect()
                if smtp.username:
                    await client.login(smtp.username, smtp.password or "")
                await client.noop()
            finally:
                client.close()
    except aiosmtplib.errors.SMTPAuthenticationError:
        raise HTTPException(422, "SMTP authentication failed") from None
    except (OSError, aiosmtplib.errors.SMTPException, ValueError):
        raise HTTPException(422, "Connection failed. Check gateway, port and TLS") from None
    return {"ok": True, "authenticated": bool(smtp.username)}


@router.post("/provider-test")
async def probe(request: Request, body: ProviderForm, method: str = "smtp",
                user: str = Depends(require_user)):
    ctx = request.app.state.ctx
    existing = body.name if body.keep_credentials or body.keep_api_key else None
    return await test_connection(ctx, build_config(ctx, body, existing), method)


@router.post("/providers/{name}/test")
async def probe_saved(request: Request, name: str, method: str = "smtp",
                      user: str = Depends(require_user)):
    ctx = request.app.state.ctx
    cfg = ctx.registry.get(name)
    if not cfg:
        raise HTTPException(404, "Unknown provider")
    return await test_connection(ctx, cfg, method)


class DiscoveredTestBody(BaseModel):
    test_recipient: str = Field(min_length=3, max_length=320)


@router.post("/providers/{name}/test-discovered")
async def test_discovered(
    request: Request, name: str, body: DiscoveredTestBody, user: str = Depends(require_user),
):
    ctx = request.app.state.ctx
    async with ctx.registry.lock:
        cfg = ctx.registry.get(name)
        if (not cfg or name not in ctx.registry.managed or not cfg.api
                or cfg.api.adapter != "discovered"):
            raise HTTPException(404, "Unknown discovered API provider")
        if not cfg.api.discovered or cfg.api.discovered.state == "approved":
            raise HTTPException(409, "Only an unapproved discovered API can be send-tested")
        recipient = _one_recipient(body.test_recipient)
        result = await http.send(
            cfg.api, http.discovered_test_payload(cfg.api, recipient), str(uuid4()))
        if not result.ok:
            raise HTTPException(422, result.detail)
        discovered = cfg.api.discovered.model_copy(update={"state": "tested"})
        api = cfg.api.model_copy(update={"discovered": discovered})
        await ctx.registry.save(cfg.model_copy(update={"api": api, "enabled": False}))
    return {"ok": True, "api": True, "state": "tested", "remote_id": result.remote_id}


@router.post("/providers/{name}/approve-discovered")
async def approve_discovered(request: Request, name: str, user: str = Depends(require_user)):
    ctx = request.app.state.ctx
    async with ctx.registry.lock:
        cfg = ctx.registry.get(name)
        if (not cfg or name not in ctx.registry.managed or not cfg.api
                or cfg.api.adapter != "discovered" or not cfg.api.discovered
                or cfg.api.discovered.state != "tested"):
            raise HTTPException(409, "A successful discovered API test is required before approval")
        api = cfg.api.model_copy(update={"discovered": cfg.api.discovered.model_copy(
            update={"state": "approved"})})
        await ctx.registry.save(cfg.model_copy(update={"api": api, "enabled": False}))
    return {"ok": True, "state": "approved"}
