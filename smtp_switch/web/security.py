"""Session-cookie auth for the dashboard.

A signed (itsdangerous) cookie carries the username and an issued-at stamp.
First-run enrollment requires the temporary token from the server console.
"""

from __future__ import annotations

import os
import secrets

from fastapi import Cookie, HTTPException, Request, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import func, select

from smtp_switch.config import WebConfig
from smtp_switch.db.models import DashboardUser
from smtp_switch.db.session import session_scope
from smtp_switch.logging_setup import get_logger
from smtp_switch.security import verify_password

log = get_logger("web.security")

COOKIE_NAME = "smtp_switch_session"


class SessionManager:
    def __init__(self, cfg: WebConfig) -> None:
        self._cfg = cfg
        secret = cfg.session_secret
        if secret == "change-me-in-config" or secret.startswith("CHANGE_ME"):
            secret = secrets.token_urlsafe(32)
        self._serializer = URLSafeTimedSerializer(secret, salt="dashboard")
        self.ttl = cfg.session_ttl_seconds

    def issue(self, username: str) -> str:
        return self._serializer.dumps({"u": username})

    def verify(self, token: str | None) -> str | None:
        if not token:
            return None
        try:
            data = self._serializer.loads(token, max_age=self.ttl)
        except (BadSignature, SignatureExpired):
            return None
        return data.get("u")


async def ensure_bootstrap_user() -> str | None:
    async with session_scope() as db:
        count = (await db.execute(select(func.count()).select_from(DashboardUser))).scalar_one()
        if count:
            return None
    token = os.getenv("SMTP_SWITCH_SETUP_TOKEN")
    if not token:
        token = secrets.token_urlsafe(24)
        log.warning("dashboard_setup_token", token=token)
    return token


async def authenticate(username: str, password: str) -> str | None:
    async with session_scope() as db:
        user = (
            await db.execute(select(DashboardUser).where(DashboardUser.username == username))
        ).scalar_one_or_none()
        if user is None or not user.enabled:
            return None
        if not verify_password(user.password_hash, password):
            return None
        return user.username


def get_session_manager(request: Request) -> SessionManager:
    return request.app.state.sessions


async def require_user(
    request: Request,
    smtp_switch_session: str | None = Cookie(default=None),
) -> str:
    username = get_session_manager(request).verify(smtp_switch_session)
    if username:
        async with session_scope() as db:
            username = await db.scalar(select(DashboardUser.username).where(
                DashboardUser.username == username, DashboardUser.enabled.is_(True)
            ))
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"Location": "/login"},
        )
    return username


async def optional_user(
    request: Request,
    smtp_switch_session: str | None = Cookie(default=None),
) -> str | None:
    try:
        return await require_user(request, smtp_switch_session)
    except HTTPException:
        return None
