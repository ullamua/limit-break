"""HTTP API."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import logging
import re
from contextlib import asynccontextmanager
from typing import Literal, Optional
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from . import __version__
from .config import settings
from .dashboard import DASHBOARD_HTML
from .db import cache_clear, get_db, log_summary, recent_logs, sweep
from .extractor import extract as extract_html
from .fetcher import SolverFailed, SolverUnavailable, fetch
from .guard import BlockedTarget
from .proxies import pool
from .solvers import browser_solver_available, flaresolverr_available
from .solvers.captcha import CaptchaError, captcha_provider_configured, solve_captcha

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("limitbreak")

Solver = Literal["flaresolverr", "browser"]


async def _sweep_loop() -> None:
    while True:
        try:
            sweep()
        except Exception as error:
            log.warning("cleanup failed: %s", error)
        await asyncio.sleep(settings.cache_sweep_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_db()
    await pool.start()
    cleanup = asyncio.create_task(_sweep_loop())
    log.info("limit-break %s ready (db=%s, free_proxies=%s)",
             __version__, settings.db_path, settings.enable_free_proxies)
    try:
        yield
    finally:
        cleanup.cancel()
        await pool.stop()


app = FastAPI(
    title="limit-break",
    description="Self-hosted gateway for fetching and extracting web pages.",
    version=__version__,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def limit_body_size(request: Request, call_next):
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > settings.request_max_body_bytes:
        return JSONResponse({"detail": "request body too large"}, status_code=413)
    return await call_next(request)


def _matches(value: str, secret: str) -> bool:
    return hmac.compare_digest(value.encode(), secret.encode())


def _bearer(authorization: Optional[str]) -> Optional[str]:
    scheme, _, token = (authorization or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


def require_key(
    x_api_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> Optional[str]:
    keys = settings.api_key_set
    if not keys:
        return None
    for candidate in (x_api_key, _bearer(authorization)):
        if candidate and any(_matches(candidate, key) for key in keys):
            return candidate
    raise HTTPException(status_code=401, detail="invalid or missing API key")


def require_admin(x_admin_key: Optional[str] = Header(default=None)) -> None:
    if not settings.admin_enabled:
        raise HTTPException(403, "admin routes are off: set LIMITBREAK_ADMIN_KEY")
    if not x_admin_key or not _matches(x_admin_key, settings.admin_key):
        raise HTTPException(403, "admin key required")


class FetchRequest(BaseModel):
    url: str
    method: str = Field("GET", pattern=r"^[A-Za-z]+$")
    headers: dict[str, str] = Field(default_factory=dict)
    body: Optional[str] = None
    body_b64: bool = False
    impersonate: Optional[str] = None
    cache_ttl: int = Field(0, ge=0)
    use_proxy: bool = True
    timeout: Optional[float] = Field(None, gt=0)
    max_retries: Optional[int] = Field(None, ge=0)
    return_b64: bool = False
    session_id: Optional[str] = None
    enable_solver: bool = True
    force_solver: Optional[Solver] = None


class FetchResponse(BaseModel):
    status: int
    url: str
    headers: dict[str, str]
    body: str
    body_b64: bool
    cached: bool
    attempts: int
    proxy: Optional[str]
    impersonate: Optional[str]
    solver: Optional[str] = None
    blocked_by: Optional[str] = None
    ms: float
    error: Optional[str] = None


class ExtractRequest(FetchRequest):
    rules: dict[str, str]


class RenderRequest(BaseModel):
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    wait_selector: Optional[str] = None
    session_id: Optional[str] = None


class ProxyEntry(BaseModel):
    proxy: str


def _encode_body(body: bytes, force_b64: bool = False) -> tuple[str, bool]:
    if not force_b64:
        try:
            return body.decode("utf-8"), False
        except UnicodeDecodeError:
            pass
    return base64.b64encode(body).decode(), True


async def _run(req: FetchRequest, api_key: Optional[str]) -> dict:
    body: bytes | str | None = req.body
    if body is not None and req.body_b64:
        try:
            body = base64.b64decode(body, validate=True)
        except binascii.Error as error:
            raise HTTPException(400, f"body is not valid base64: {error}") from error
    options = req.model_dump(exclude={"body", "body_b64", "return_b64", "rules"})
    return await fetch(body=body, api_key=api_key, **options)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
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


@app.post("/v1/fetch", response_model=FetchResponse)
async def v1_fetch(req: FetchRequest, api_key: Optional[str] = Depends(require_key)):
    result = await _run(req, api_key)
    body, is_b64 = _encode_body(result["body"], req.return_b64)
    return FetchResponse(**{**result, "body": body, "body_b64": is_b64})


@app.post("/v1/extract")
async def v1_extract(req: ExtractRequest, api_key: Optional[str] = Depends(require_key)):
    result = await _run(req, api_key)
    page = result["body"].decode("utf-8", errors="replace")
    data = await asyncio.to_thread(extract_html, page, req.rules, result["url"])
    keys = ("status", "url", "ms", "attempts", "proxy", "solver", "cached", "blocked_by", "error")
    return {**{key: result[key] for key in keys}, "data": data}


@app.post("/v1/render")
async def v1_render(req: RenderRequest, api_key: Optional[str] = Depends(require_key)):
    result = await fetch(
        url=req.url, headers=req.headers, force_solver="browser", api_key=api_key,
        session_id=req.session_id, use_proxy=False, wait_selector=req.wait_selector,
    )
    body, is_b64 = _encode_body(result["body"])
    keys = ("status", "url", "headers", "ms", "solver", "blocked_by", "error")
    return {**{key: result[key] for key in keys}, "body": body, "body_b64": is_b64}


class CaptchaRequest(BaseModel):
    type: Literal[
        "recaptcha_v2", "recaptcha_v3", "hcaptcha", "turnstile", "image", "aws_waf_grid"
    ]
    sitekey: Optional[str] = None
    page_url: Optional[str] = None
    image: Optional[str] = None
    images: Optional[list[str]] = None
    question: Optional[str] = None
    min_score: Optional[float] = None
    action: Optional[str] = None
    cdata: Optional[str] = None
    enterprise: bool = False
    invisible: bool = False
    proxy: Optional[str] = None


@app.post("/v1/solve_captcha", dependencies=[Depends(require_key)])
async def v1_solve_captcha(req: CaptchaRequest):
    params = req.model_dump(exclude={"type"})
    result = await solve_captcha(req.type, **params)
    return {"ok": True, "provider": settings.captcha_provider, **result}


# Headers that describe this connection to the gateway and must not travel upstream.
NOT_FORWARDED = {
    "host", "x-api-key", "x-admin-key", "content-length", "connection",
    "accept-encoding", "proxy-connection", "proxy-authorization", "transfer-encoding",
    "te", "trailer", "upgrade", "keep-alive", "x-forwarded-for", "x-forwarded-host",
    "x-forwarded-proto", "x-real-ip",
}
NOT_RETURNED = {"content-encoding", "transfer-encoding", "content-length", "connection"}


def _proxy_target(request: Request) -> tuple[str, dict[str, str]]:
    """Rebuild the upstream URL from the raw request so encoding is preserved."""
    raw = request.scope.get("raw_path", b"").decode("latin-1") or request.url.path
    target = raw.split("?", 1)[0].partition("/proxy/")[2]
    if not target.lower().startswith(("http:", "https:")):
        target = unquote(target)
    target = re.sub(r"^(https?):/+", r"\1://", target, flags=re.IGNORECASE)

    options, query = {}, []
    for part in request.scope.get("query_string", b"").decode("latin-1").split("&"):
        if part.startswith("lb_"):
            name, _, value = part.partition("=")
            options[name] = unquote(value)
        elif part:
            query.append(part)
    if query:
        target += "?" + "&".join(query)
    return target, options


@app.api_route(
    "/proxy/{full_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
async def transparent_proxy(full_path: str, request: Request,
                            api_key: Optional[str] = Depends(require_key)):
    """Forward a request: GET /proxy/https://api.example.com/v1/things"""
    target, options = _proxy_target(request)
    if not target.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "path must be a full http(s) URL")

    headers = {k: v for k, v in request.headers.items() if k.lower() not in NOT_FORWARDED}
    if _bearer(headers.get("authorization")) in settings.api_key_set:
        del headers["authorization"]
    body = await request.body()
    if len(body) > settings.request_max_body_bytes:
        raise HTTPException(413, "request body too large")

    solver = options.get("lb_force_solver") or None
    if solver not in (None, "flaresolverr", "browser"):
        raise HTTPException(400, "lb_force_solver must be flaresolverr or browser")
    ttl = options.get("lb_cache_ttl", "0")
    result = await fetch(
        url=target, method=request.method, headers=headers, body=body or None,
        api_key=api_key, force_solver=solver,
        use_proxy=options.get("lb_use_proxy", "1").lower() not in {"0", "false", "no"},
        session_id=options.get("lb_session_id") or None,
        impersonate=options.get("lb_impersonate") or None,
        cache_ttl=int(ttl) if ttl.isdigit() else 0,
    )
    if not result["status"]:
        return JSONResponse({"detail": result["error"]}, status_code=502)

    response = Response(content=result["body"], status_code=result["status"])
    for name, value in result["header_list"]:
        if name.lower() not in NOT_RETURNED:
            response.headers.append(name, value)
    # Stops proxied pages from running scripts with the gateway's origin.
    response.headers.append("content-security-policy", "sandbox")
    return response


@app.get("/v1/proxies/stats", dependencies=[Depends(require_key)])
async def proxies_stats():
    return pool.stats()


@app.get("/v1/summary", dependencies=[Depends(require_key)])
async def summary(window: int = Query(3600, ge=60, le=86400 * 7)):
    return log_summary(window)


@app.get("/v1/logs", dependencies=[Depends(require_key)])
async def logs(limit: int = Query(50, ge=1, le=500), host: Optional[str] = None):
    return recent_logs(limit=limit, host=host)


@app.post("/v1/admin/proxies/refresh", dependencies=[Depends(require_admin)])
async def admin_refresh():
    added = await pool.refresh_free_proxies()
    return {"added": added, **pool.stats()}


@app.post("/v1/admin/proxies/add", dependencies=[Depends(require_admin)])
async def admin_add_proxy(entry: ProxyEntry):
    if not pool.add(entry.proxy):
        raise HTTPException(400, "expected something like http://user:pass@host:port")
    return pool.stats()


@app.post("/v1/admin/proxies/healthcheck", dependencies=[Depends(require_admin)])
async def admin_healthcheck(limit: int = Query(200, ge=1, le=2000)):
    await pool.healthcheck_batch(limit=limit)
    return {"ok": True, **pool.stats()}


@app.post("/v1/admin/cache/clear", dependencies=[Depends(require_admin)])
async def admin_clear_cache():
    return {"cleared": cache_clear()}


@app.get("/v1/admin/logs", dependencies=[Depends(require_admin)])
async def admin_logs(limit: int = Query(50, ge=1, le=500)):
    return recent_logs(limit=limit)


@app.exception_handler(BlockedTarget)
async def blocked_target_handler(request: Request, error: BlockedTarget):
    return JSONResponse({"detail": str(error)}, status_code=400)


@app.exception_handler(SolverUnavailable)
async def solver_unavailable_handler(request: Request, error: SolverUnavailable):
    return JSONResponse({"detail": str(error)}, status_code=503)


@app.exception_handler(SolverFailed)
async def solver_failed_handler(request: Request, error: SolverFailed):
    log.warning("%s", error)
    return JSONResponse({"detail": str(error)}, status_code=502)


@app.exception_handler(CaptchaError)
async def captcha_error_handler(request: Request, error: CaptchaError):
    return JSONResponse({"detail": str(error)}, status_code=error.status)


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, error: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "internal error, see the server log"}, status_code=500)
