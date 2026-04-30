"""HTTP server (FastAPI)."""

from __future__ import annotations

import asyncio
import base64
import logging
from contextlib import asynccontextmanager
from typing import Any, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from . import __version__
from .config import settings
from .dashboard import DASHBOARD_HTML
from .db import (
    cache_sweep, get_db, log_summary, recent_logs,
)
from .extractor import extract as html_extract
from .fetcher import fetch
from .proxies import pool
from .solvers import flaresolverr_available, browser_solver_available
from .solvers.captcha import captcha_provider_configured, solve_captcha

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("limitbreak")


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

async def _cache_sweep_loop():
    while True:
        try:
            cache_sweep()
        except Exception:
            pass
        await asyncio.sleep(settings.cache_sweep_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_db()
    await pool.start()
    sweep = asyncio.create_task(_cache_sweep_loop())
    log.info("limit-break %s ready on %s:%s (db=%s, free_proxies=%s)",
             __version__, settings.host, settings.port,
             settings.db_path, settings.enable_free_proxies)
    try:
        yield
    finally:
        sweep.cancel()
        await pool.stop()


app = FastAPI(
    title="limit-break",
    description=(
        "Self-hosted scraping & API gateway with browser TLS impersonation, "
        "auto-rotating proxy pool, smart retries, per-host throttling, "
        "Cloudflare challenge fallback, sessions, and HTML extraction."
    ),
    version=__version__,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=False,
)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def _check_key(api_key: Optional[str]) -> None:
    keys = settings.api_key_set
    if not keys:
        return  # auth disabled
    if not api_key or api_key not in keys:
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


def _check_admin(api_key: Optional[str]) -> None:
    if not settings.admin_key or api_key != settings.admin_key:
        raise HTTPException(status_code=403, detail="admin key required")


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class FetchRequest(BaseModel):
    url: str
    method: str = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    body: Optional[str] = None
    body_b64: bool = False
    impersonate: Optional[str] = None
    cache_ttl: int = 0
    use_proxy: bool = True
    timeout: Optional[float] = None
    max_retries: Optional[int] = None
    return_b64: bool = False
    session_id: Optional[str] = None
    enable_solver: bool = True
    force_solver: Optional[str] = None  # "flaresolverr" | "browser"


class FetchResponse(BaseModel):
    status: int
    headers: dict[str, str]
    body: str
    body_b64: bool
    cached: bool
    attempts: int
    proxy: Optional[str]
    impersonate: Optional[str]
    solver: Optional[str] = None
    ms: float
    error: Optional[str] = None


class ExtractRequest(BaseModel):
    url: str
    rules: dict[str, str]
    method: str = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    cache_ttl: int = 0
    use_proxy: bool = True
    impersonate: Optional[str] = None
    session_id: Optional[str] = None
    force_solver: Optional[str] = None


class RenderRequest(BaseModel):
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    wait_selector: Optional[str] = None
    session_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Public endpoints
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def root():
    return HTMLResponse(DASHBOARD_HTML)


@app.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
async def dashboard():
    return HTMLResponse(DASHBOARD_HTML)


@app.get("/health")
async def health():
    return {
        "ok": True,
        "name": "limit-break",
        "version": __version__,
        "proxies": pool.stats(),
        "solvers": {
            "flaresolverr": flaresolverr_available(),
            "browser": browser_solver_available(),
            "captcha_provider": settings.captcha_provider or None,
            "captcha_configured": captcha_provider_configured(),
        },
        "auth_enabled": bool(settings.api_key_set),
    }


# ---------------------------------------------------------------------------
# /v1/fetch — JSON-in JSON-out
# ---------------------------------------------------------------------------

def _encode_body(body_bytes: bytes, force_b64: bool) -> tuple[str, bool]:
    if force_b64:
        return base64.b64encode(body_bytes).decode(), True
    try:
        return body_bytes.decode("utf-8"), False
    except UnicodeDecodeError:
        return base64.b64encode(body_bytes).decode(), True


@app.post("/v1/fetch", response_model=FetchResponse)
async def v1_fetch(req: FetchRequest, x_api_key: Optional[str] = Header(default=None)):
    _check_key(x_api_key)
    body_in: bytes | str | None = None
    if req.body is not None:
        body_in = base64.b64decode(req.body) if req.body_b64 else req.body

    res = await fetch(
        url=req.url, method=req.method, headers=req.headers, body=body_in,
        impersonate=req.impersonate, cache_ttl=req.cache_ttl,
        use_proxy=req.use_proxy, timeout=req.timeout,
        max_retries=req.max_retries, api_key=x_api_key,
        session_id=req.session_id, enable_solver=req.enable_solver,
        force_solver=req.force_solver,
    )
    body_bytes: bytes = res.get("body") or b""
    body_out, b64 = _encode_body(body_bytes, req.return_b64)
    return FetchResponse(
        status=res["status"], headers=res["headers"], body=body_out, body_b64=b64,
        cached=res["cached"], attempts=res["attempts"], proxy=res.get("proxy"),
        impersonate=res.get("impersonate"), solver=res.get("solver"),
        ms=res.get("ms", 0.0), error=res.get("error"),
    )


# ---------------------------------------------------------------------------
# /v1/extract — fetch + structured extraction
# ---------------------------------------------------------------------------

@app.post("/v1/extract")
async def v1_extract(req: ExtractRequest, x_api_key: Optional[str] = Header(default=None)):
    _check_key(x_api_key)
    res = await fetch(
        url=req.url, method=req.method, headers=req.headers,
        impersonate=req.impersonate, cache_ttl=req.cache_ttl,
        use_proxy=req.use_proxy, api_key=x_api_key,
        session_id=req.session_id, force_solver=req.force_solver,
    )
    body_bytes: bytes = res.get("body") or b""
    try:
        html = body_bytes.decode("utf-8", errors="replace")
    except Exception:
        html = ""
    extracted = html_extract(html, req.rules, base_url=req.url)
    return {
        "status": res["status"],
        "url": req.url,
        "ms": res.get("ms", 0.0),
        "attempts": res["attempts"],
        "proxy": res.get("proxy"),
        "solver": res.get("solver"),
        "cached": res["cached"],
        "error": res.get("error"),
        "data": extracted,
    }


# ---------------------------------------------------------------------------
# /v1/render — JS-rendered fetch via browser solver
# ---------------------------------------------------------------------------

@app.post("/v1/render")
async def v1_render(req: RenderRequest, x_api_key: Optional[str] = Header(default=None)):
    _check_key(x_api_key)
    if not browser_solver_available():
        raise HTTPException(
            status_code=503,
            detail="browser solver not enabled — install patchright or playwright "
                   "and set LIMITBREAK_ENABLE_BROWSER_SOLVER=true",
        )
    res = await fetch(
        url=req.url, headers=req.headers, force_solver="browser",
        api_key=x_api_key, session_id=req.session_id, use_proxy=False,
    )
    body_bytes: bytes = res.get("body") or b""
    body_out, b64 = _encode_body(body_bytes, force_b64=False)
    return {
        "status": res["status"], "headers": res["headers"], "body": body_out,
        "body_b64": b64, "ms": res.get("ms", 0.0), "solver": res.get("solver"),
        "error": res.get("error"),
    }


# ---------------------------------------------------------------------------
# /v1/solve_captcha — optional paid CAPTCHA solver passthrough
# ---------------------------------------------------------------------------

class CaptchaRequest(BaseModel):
    type: str = Field(..., description="recaptcha_v2 | recaptcha_v3 | hcaptcha | turnstile")
    sitekey: str
    page_url: str
    min_score: Optional[float] = None
    action: Optional[str] = None


@app.post("/v1/solve_captcha")
async def v1_solve_captcha(req: CaptchaRequest,
                           x_api_key: Optional[str] = Header(default=None)):
    _check_key(x_api_key)
    if not captcha_provider_configured():
        raise HTTPException(
            status_code=503,
            detail="no captcha provider configured — set "
                   "LIMITBREAK_CAPTCHA_PROVIDER and LIMITBREAK_CAPTCHA_API_KEY "
                   "(this costs real money — see README)",
        )
    try:
        token = await solve_captcha(
            type=req.type, sitekey=req.sitekey, page_url=req.page_url,
            min_score=req.min_score, action=req.action,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))
    return {"ok": True, "token": token, "provider": settings.captcha_provider}


# ---------------------------------------------------------------------------
# /proxy/<url> — transparent passthrough
# ---------------------------------------------------------------------------

_HOP_BY_HOP = {
    "host", "x-api-key", "content-length", "connection",
    "accept-encoding", "proxy-connection", "transfer-encoding",
    "te", "trailer", "upgrade", "keep-alive",
}


@app.api_route(
    "/proxy/{full_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
async def transparent_proxy(full_path: str, request: Request,
                            x_api_key: Optional[str] = Header(default=None)):
    """Drop-in transparent proxy.

    Use the upstream URL as the path: ``GET /proxy/https://api.example.com/v1/x``.
    Method, query string, headers, and body are forwarded; the upstream response
    is returned as-is.
    """
    _check_key(x_api_key)
    target = full_path
    if request.url.query:
        target += "?" + request.url.query
    if not target.startswith("http"):
        raise HTTPException(400, "path must be a full http(s) URL")

    fwd_headers = {
        k: v for k, v in request.headers.items() if k.lower() not in _HOP_BY_HOP
    }
    body = await request.body()
    res = await fetch(
        url=target, method=request.method, headers=fwd_headers,
        body=body if body else None, api_key=x_api_key,
    )
    headers_out = {
        k: v for k, v in (res.get("headers") or {}).items()
        if k.lower() not in {"content-encoding", "transfer-encoding",
                              "content-length", "connection"}
    }
    return Response(content=res.get("body") or b"",
                    status_code=res["status"] or 502, headers=headers_out)


# ---------------------------------------------------------------------------
# Pool / stats
# ---------------------------------------------------------------------------

@app.get("/v1/proxies/stats")
async def proxies_stats(x_api_key: Optional[str] = Header(default=None)):
    _check_key(x_api_key)
    return pool.stats()


@app.get("/v1/summary")
async def summary(window: int = Query(3600, ge=60, le=86400 * 7),
                  x_api_key: Optional[str] = Header(default=None)):
    _check_key(x_api_key)
    return log_summary(window)


@app.get("/v1/logs")
async def logs(limit: int = Query(50, ge=1, le=500),
               host: Optional[str] = None,
               x_api_key: Optional[str] = Header(default=None)):
    _check_key(x_api_key)
    return recent_logs(limit=limit, host=host)


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

@app.post("/v1/admin/proxies/refresh")
async def admin_refresh(x_admin_key: Optional[str] = Header(default=None)):
    _check_admin(x_admin_key)
    n = await pool.refresh_free_proxies()
    return {"added": n, **pool.stats()}


@app.post("/v1/admin/proxies/healthcheck")
async def admin_healthcheck(limit: int = 200,
                            x_admin_key: Optional[str] = Header(default=None)):
    _check_admin(x_admin_key)
    await pool._healthcheck_batch(limit=limit)
    return {"ok": True, **pool.stats()}


@app.get("/v1/admin/logs")
async def admin_logs(limit: int = 50,
                     x_admin_key: Optional[str] = Header(default=None)):
    _check_admin(x_admin_key)
    return recent_logs(limit=limit)


# ---------------------------------------------------------------------------
# Custom error handler — keep responses JSON
# ---------------------------------------------------------------------------

@app.exception_handler(Exception)
async def all_exception_handler(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url)
    return JSONResponse(
        status_code=500,
        content={"detail": "internal error", "error": f"{type(exc).__name__}: {exc}"},
    )
