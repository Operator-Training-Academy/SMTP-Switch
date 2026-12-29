"""FastAPI application factory for the dashboard + REST API."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from smtp_switch import __version__
from smtp_switch.db.session import ping
from smtp_switch.logging_setup import get_logger
from smtp_switch.runtime import RuntimeContext
from smtp_switch.web.security import SessionManager, ensure_bootstrap_user

log = get_logger("web.app")

_HERE = Path(__file__).parent
TEMPLATES = Jinja2Templates(directory=str(_HERE / "templates"))
TEMPLATES.env.globals["version"] = __version__


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.setup_token = await ensure_bootstrap_user()
    yield


def create_app(ctx: RuntimeContext) -> FastAPI:
    app = FastAPI(
        title="smtp-switch",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=_lifespan,
    )
    app.state.ctx = ctx
    app.state.setup_token = None
    app.state.sessions = SessionManager(ctx.settings.web)
    app.state.templates = TEMPLATES

    app.mount("/static", StaticFiles(directory=str(_HERE / "static")), name="static")

    from smtp_switch.web import admin, api, views, webhooks

    app.include_router(views.router)
    app.include_router(webhooks.router)
    app.include_router(api.router, prefix="/api")
    app.include_router(admin.router, prefix="/api")

    @app.middleware("http")
    async def protect_dashboard(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            expected = ctx.settings.web.public_origin or str(request.base_url).rstrip("/")
            if (origin and origin != expected) or (
                request.headers.get("sec-fetch-site") == "cross-site"
            ):
                return JSONResponse({"detail": "Cross-origin request rejected"}, 403)
        response = await call_next(request)
        if response.status_code == 401 and not request.url.path.startswith(("/api/", "/webhooks/")):
            return RedirectResponse("/login", status_code=302)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Never echo credential-bearing request bodies, even on validation failure.
        err = exc.errors()[0]
        field = ".".join(str(k) for k in err["loc"])
        return JSONResponse({"detail": f"{field}: {err['msg']}"}, 422)

    @app.get("/healthz", response_class=PlainTextResponse)
    async def healthz() -> str:
        await ping()
        return "ok"

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        if not ctx.settings.metrics.enabled:
            return PlainTextResponse("metrics disabled", status_code=404)
        return PlainTextResponse(generate_latest().decode(), media_type=CONTENT_TYPE_LATEST)

    return app
