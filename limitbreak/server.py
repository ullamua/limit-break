"""The ASGI application."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from importlib.resources import files

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import __version__
from .api import admin, data, fetch
from .browser import available as browser_available
from .browser.engine import engine as browser_engine
from .browser.engine import window as browser_window
from .config import settings
from .db import db, sweep
from .fetcher import SolverFailed, SolverUnavailable
from .guard import BlockedTarget
from .jobs import workers
from .plugins import registry
from .privacy import cipher, redact_text
from .proxies import pool
from .ratelimit import limiter
from .solvers.captcha import CaptchaError, captcha_provider_configured
from .solvers.flaresolverr import flaresolverr_available

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("limitbreak")


async def _sweep_loop() -> None:
    while True:
        try:
            sweep()
        except Exception as error:
            log.warning("cleanup failed: %s", error)
        await asyncio.sleep(settings.cache_sweep_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Serverless hosts put the app on a public URL without going through the command line.
    if os.environ.get("VERCEL") and not (settings.api_key_set or settings.allow_open):
        raise RuntimeError("set LIMITBREAK_API_KEYS before deploying to Vercel")
    registry.load()
    db.init()
    cipher()
    if settings.debug_log_urls:
        log.warning("LIMITBREAK_DEBUG_LOG_URLS is on: full URLs, including any secrets in "
                    "them, are being stored in the request log")
    await pool.start()
    workers.start(settings.job_workers)
    cleanup = asyncio.create_task(_sweep_loop())
    log.info("limit-break %s ready (storage=%s, free_proxies=%s)",
             __version__, db.kind, settings.enable_free_proxies)
    try:
        yield
    finally:
        cleanup.cancel()
        await workers.stop()
        await pool.stop()
        await browser_engine.close()
        await browser_window.close()
        await limiter.close()


class BodyLimit:
    """Refuse oversized request bodies, including ones sent without a length."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = settings.request_max_body_bytes
        too_large = JSONResponse({"detail": "request body too large"}, status_code=413)
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            return await too_large(scope, receive, send)
        if length:
            return await self.app(scope, receive, send)

        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            more = message.get("more_body", False)
            if len(body) > limit:
                return await too_large(scope, receive, send)
        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        return await self.app(scope, replay, send)


app = FastAPI(
    title="limit-break",
    description="Self-hosted gateway for fetching, rendering and extracting web content.",
    version=__version__,
    lifespan=lifespan,
)
app.add_middleware(BodyLimit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)
for router in (fetch.router, data.router, admin.router):
    app.include_router(router)

WEB = files("limitbreak") / "web"
PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@app.get("/", include_in_schema=False)
@app.get("/dashboard", include_in_schema=False)
async def dashboard():
    return HTMLResponse((WEB / "dashboard.html").read_text(), headers=PAGE_HEADERS)


@app.get("/dashboard.js", include_in_schema=False)
async def dashboard_script():
    return Response((WEB / "dashboard.js").read_text(), media_type="text/javascript")


@app.get("/health")
async def health():
    return {
        "ok": True,
        "name": "limit-break",
        "version": __version__,
        "storage": db.kind,
        "proxies": pool.stats(),
        "solvers": {
            "flaresolverr": flaresolverr_available(),
            "browser": browser_available(),
            "captcha_provider": settings.captcha_provider or None,
            "captcha_configured": captcha_provider_configured(),
        },
        "plugins": registry.loaded,
        "auth_enabled": bool(settings.api_key_set),
    }


def _refusal(status: int):
    async def handler(request: Request, error: Exception):
        return JSONResponse({"detail": redact_text(str(error))}, status_code=status)
    return handler


app.add_exception_handler(BlockedTarget, _refusal(400))
app.add_exception_handler(ValueError, _refusal(400))
app.add_exception_handler(SolverUnavailable, _refusal(503))
app.add_exception_handler(SolverFailed, _refusal(502))


@app.exception_handler(CaptchaError)
async def captcha_error_handler(request: Request, error: CaptchaError):
    return JSONResponse({"detail": str(error)}, status_code=error.status)


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, error: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "internal error, see the server log"}, status_code=500)
