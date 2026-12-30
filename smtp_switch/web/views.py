"""Server-rendered dashboard pages. Mutations are done by app.js against /api."""

from __future__ import annotations

import asyncio
import shutil

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from smtp_switch import __version__
from smtp_switch.db.session import database_info
from smtp_switch.providers.http import API_SPECS
from smtp_switch.tracking import POLL_URLS, WEBHOOK_AUTH, status_icon, switch_label
from smtp_switch.web import queries
from smtp_switch.web.security import optional_user, require_user

router = APIRouter()


def _tpl(request: Request):
    return request.app.state.templates


def _ctx(request: Request):
    return request.app.state.ctx


def _certificate(ctx):
    if ctx.ingress and ctx.ingress.certificate:
        return ctx.ingress.certificate.status(ctx.settings.ingress)
    return None


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, user: str | None = Depends(optional_user)):
    if user:
        return RedirectResponse("/", status_code=302)
    setup = bool(request.app.state.setup_token)
    return _tpl(request).TemplateResponse(request, "login.html", {
        "title": "Create administrator" if setup else "Sign in", "setup": setup,
    })


@router.get("/", response_class=HTMLResponse)
async def overview_page(request: Request, user: str = Depends(require_user)):
    ctx = _ctx(request)
    return _tpl(request).TemplateResponse(
        request,
        "overview.html",
        {
            "title": "Overview",
            "certificate": _certificate(ctx),
            "user": user,
            "queue": await queries.queue_counts(),
            "throughput": await queries.throughput(60),
            "providers": await queries.provider_overview(ctx),
        },
    )


@router.get("/messages", response_class=HTMLResponse)
async def messages_page(
    request: Request,
    status: str | None = None,
    q: str | None = None,
    application: str | None = None,
    provider: str | None = None,
    offset: int = 0,
    user: str = Depends(require_user),
):
    rows = await queries.list_messages(status=status, q=q, limit=50, offset=offset,
                                       application=application, provider=provider)
    shown = []
    for msg in rows:
        label = switch_label(msg.status, msg.attempts)
        provider_state = msg.provider_status or "unavailable"
        icon, tone = status_icon(label, provider_state)
        shown.append({
            "id": msg.id, "received_at": msg.received_at,
            "submitting_account": msg.submitting_account, "from_addr": msg.from_addr,
            "rcpt_to": msg.rcpt_to, "subject": msg.subject, "attempts": msg.attempts,
            "provider_used": msg.provider_used, "switch_status": label,
            "provider_status": provider_state, "icon": icon, "icon_tone": tone,
        })
    return _tpl(request).TemplateResponse(
        request,
        "messages.html",
        {
            "title": "Messages",
            "user": user,
            "messages": shown,
            "status": status or "",
            "q": q or "",
            "application": application or "",
            "provider": provider or "",
            "offset": offset,
            "next_offset": offset + 50 if len(rows) == 50 else None,
            "prev_offset": max(0, offset - 50) if offset else None,
        },
    )


@router.get("/messages/{message_id}", response_class=HTMLResponse)
async def message_page(request: Request, message_id: int, user: str = Depends(require_user)):
    found = await queries.get_message(message_id)
    if found is None:
        return _tpl(request).TemplateResponse(
            request, "not_found.html", {"title": "Not found", "user": user}, status_code=404
        )
    msg, attempts = found
    return _tpl(request).TemplateResponse(
        request,
        "message_detail.html",
        {"title": f"Message {message_id}", "user": user, "msg": msg, "attempts": attempts},
    )


@router.get("/providers", response_class=HTMLResponse)
async def providers_page(request: Request, user: str = Depends(require_user)):
    return _tpl(request).TemplateResponse(
        request,
        "providers.html",
        {
            "title": "Providers",
            "user": user,
            "providers": await queries.provider_overview(_ctx(request)),
            "can_save": bool(_ctx(request).registry.cipher),
            "api_specs": {
                **{key: dict(spec, webhook=WEBHOOK_AUTH.get(key), polling=key in POLL_URLS)
                   for key, spec in API_SPECS.items()},
                **{key: {"webhook": auth, "polling": False, "webhook_only": True}
                   for key, auth in WEBHOOK_AUTH.items() if key not in API_SPECS},
            },
            "version": __version__,
            "private": _ctx(request).settings.web.allow_private_relays,
            "next_priority": max((p.priority for p in _ctx(request).registry.all()), default=0)+10,
        },
    )


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, user: str = Depends(require_user)):
    from sqlalchemy import select

    from smtp_switch.db.models import Account, DashboardUser
    from smtp_switch.db.session import session_scope

    ctx = _ctx(request)
    async with session_scope() as db:
        account = await db.scalar(select(Account.id).where(Account.enabled.is_(True)).limit(1))
        admins = (await db.scalars(select(DashboardUser).order_by(DashboardUser.username))).all()
    spool = ctx.settings.dispatch.spool_dir
    spool_size = await asyncio.to_thread(
        lambda: sum(p.stat().st_size for p in spool.rglob("*.eml") if p.is_file())
    )
    return _tpl(request).TemplateResponse(request, "settings.html", {
        "database": await database_info(), "version": __version__, "spool_size": spool_size,
        "free": shutil.disk_usage(spool).free if spool.exists() else None,
        "listening": bool(ctx.ingress),
        "title": "Settings", "user": user, "settings": ctx.settings,
        "certificate": _certificate(ctx),
        "admins": admins,
        "has_provider": bool(ctx.registry.enabled_providers()), "has_account": bool(account),
    })


@router.get("/applications", response_class=HTMLResponse)
@router.get("/accounts", response_class=HTMLResponse, include_in_schema=False)
async def accounts_page(request: Request, user: str = Depends(require_user)):
    ctx = _ctx(request)
    ing = ctx.settings.ingress
    loopback = ing.host in ("localhost", "127.0.0.1", "::1")
    internal_port = ctx.ingress.port if ctx.ingress else ing.port
    docker_host = ing.guide_docker_host or ing.docker_host
    external_port = ing.guide_port or ing.public_port or internal_port
    local = ing.host if loopback else "127.0.0.1"
    external_host = ing.public_host or (
        ing.host if not loopback and ing.host not in ("0.0.0.0", "::") else ""
    )
    default = "docker" if docker_host else "lan" if external_host and not loopback else "host"
    endpoints = {
        "docker": {"host": docker_host or "smtp-switch", "port": internal_port},
        "host": {"host": local, "port": ing.public_port or internal_port},
        "lan": {"host": external_host, "port": external_port},
        "remote": {"host": external_host, "port": external_port},
    }
    accounts = await queries.applications(ctx)
    editor_data = [{k: row[k] for k in (
        "id", "username", "enabled", "options", "description", "priority"
    )} for row in accounts]
    return _tpl(request).TemplateResponse(request, "accounts.html", {
        "title": "Applications", "user": user, "accounts": accounts, "editor_data": editor_data,
        "connection": {
            **endpoints[default], "default": default, "endpoints": endpoints,
            "loopback": loopback, "published": ing.published_address,
            "docker": bool(ing.docker_host), "required": ing.tls.require_starttls,
            "tls": ing.tls.enabled, "auth": ing.require_auth,
        },
        "running": bool(ctx.ingress), "loopback": loopback,
        "provider_ids": [p.name for p in ctx.registry.all()],
    })
