"""Run the dashboard with an isolated DB and two loopback SMTP sinks."""

import asyncio
import os
import secrets
import sys
from pathlib import Path

from aiohttp import web
from cryptography.fernet import Fernet

from smtp_switch import config
from smtp_switch.config import Settings
from smtp_switch.main import Application
from smtp_switch.providers import http
from smtp_switch.providers.catalog import CATALOG
from tests.fakeprovider import FakeProvider

ROOT = Path(os.getenv("DEMO_ROOT", Path(__file__).resolve().parents[1] / "data" / "local"))


async def simulate(request: web.Request) -> web.Response:
    scenario = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if scenario == "deny":
        return web.json_response({}, status=401)
    if request.method == "GET":
        return web.json_response({"ok": True})
    await request.read()
    if scenario in ("quota", "throttle"):
        return web.json_response({}, status=402 if scenario == "quota" else 429,
                                 headers={"Retry-After": "60"})
    if scenario == "timeout":
        await asyncio.sleep(125)
    if scenario in ("reject", "error"):
        return web.json_response({}, status=422 if scenario == "reject" else 503)
    result: dict = {"id": "demo-" + request.headers["Idempotency-Key"]}
    if scenario == "partial":
        result["errors"] = ["partial acceptance"]
    return web.json_response(result)


async def simulator(port: int = 1027) -> web.AppRunner:
    app = web.Application(client_max_size=50 * 1024 * 1024)
    app.router.add_post("/emails", simulate)
    app.router.add_get("/probe", simulate)
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner


async def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    for key in list(os.environ):
        if key.startswith("SMTP_SWITCH_"):
            del os.environ[key]
    keyfile = ROOT / "master.key"
    if not keyfile.exists():
        with keyfile.open("xb") as f:
            f.write(Fernet.generate_key())
    os.environ["SMTP_SWITCH_MASTER_KEY"] = keyfile.read_text().strip()
    token = ROOT / "setup-token.txt"
    token.write_text(secrets.token_urlsafe(24) + "\n")
    os.environ["SMTP_SWITCH_SETUP_TOKEN"] = token.read_text().strip()
    settings = Settings(
        ingress={"host": "127.0.0.1"},
        web={"port": 18080, "session_secret": secrets.token_urlsafe(32),
             "allow_private_relays": True},
        dispatch={"spool_dir": ROOT / "spool"},
        database={"url": os.getenv(
            "DEMO_DATABASE_URL", f"sqlite+aiosqlite:///{ROOT / 'switch.db'}"
        )},
    )
    if "--migrate" in sys.argv:
        from smtp_switch.db import session
        from smtp_switch.db.import_sqlite import import_sqlite

        await session.prepare(settings)
        try:
            print("Verified import:", await import_sqlite(ROOT / "switch.db", ROOT / "spool"))
        finally:
            await session.dispose_engine()
        return
    runner = await simulator()
    config.DEMO_API_ENABLED = True
    http.ENDPOINTS["demo"] = "http://127.0.0.1:1027/emails"
    http.PROBES["demo"] = ("GET", "http://127.0.0.1:1027/probe")
    CATALOG.insert(0, {"label": "Local API", "domain": "api.test", "adapter": "demo",
                       "api_only": True, "hint": "Simulated delivery · use scenario as API key"})
    sinks = [FakeProvider(port=1025), FakeProvider(port=1026)]
    for i, sink in enumerate(sinks, start=1):
        await sink.start()
        CATALOG.insert(i-1, {
            "label": f"Local test {i}", "domain": f"local-{i}.test", "host": sink.host,
            "port": sink.port, "mode": "plain", "hint": "Local sink · leave credentials blank",
        })
    print(f"Dashboard http://127.0.0.1:18080/login · first-run token: {token}", flush=True)
    try:
        await Application(settings).run()
    finally:
        await runner.cleanup()
        for sink in sinks:
            await sink.stop()


if __name__ == "__main__":
    asyncio.run(main())
