"""Fetch, extract, inspect, render, batches and the pass-through proxy."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .. import operations, schemas
from ..config import settings
from ..fetcher import fetch
from ..privacy import redact_text
from ..solvers.captcha import solve_captcha
from .deps import bearer, caller, within_budget

router = APIRouter()


@router.post("/v1/fetch", response_model=schemas.FetchResponse)
async def v1_fetch(req: schemas.FetchRequest, owner: str = Depends(caller)):
    await within_budget(owner)
    return await operations.run_fetch(req, owner)


@router.post("/v1/extract", response_model=schemas.ExtractResponse)
async def v1_extract(req: schemas.ExtractRequest, owner: str = Depends(caller)):
    await within_budget(owner)
    return await operations.run_extract(req, owner)


@router.post("/v1/inspect", response_model=schemas.InspectResponse)
async def v1_inspect(req: schemas.InspectRequest, owner: str = Depends(caller)):
    await within_budget(owner)
    return await operations.run_inspect(req, owner)


@router.post("/v1/render", response_model=schemas.RenderResponse)
async def v1_render(req: schemas.RenderRequest, owner: str = Depends(caller)):
    await within_budget(owner)
    return await operations.run_render(req, owner)


@router.post("/v1/batch", response_model=schemas.BatchResponse)
async def v1_batch(req: schemas.BatchRequest, owner: str = Depends(caller)):
    if len(req.requests) > settings.batch_max_urls:
        raise HTTPException(
            400, f"a batch takes at most {settings.batch_max_urls} requests, use /v1/jobs")
    await within_budget(owner, len(req.requests))
    slots = asyncio.Semaphore(req.concurrency)

    async def one(position: int, item: dict) -> dict:
        async with slots:
            try:
                result = await operations.run(req.action, item, owner)
            except Exception as error:
                return {"position": position, "ok": False,
                        "error": redact_text(str(error))[:500]}
            return {"position": position, "ok": result["outcome"] == "ok", "result": result}

    items = await asyncio.gather(*(one(n, item) for n, item in enumerate(req.requests)))
    succeeded = sum(item["ok"] for item in items)
    return {"total": len(items), "succeeded": succeeded, "failed": len(items) - succeeded,
            "items": items}


@router.post("/v1/solve_captcha")
async def v1_solve_captcha(req: schemas.CaptchaRequest, owner: str = Depends(caller)):
    await within_budget(owner)
    result = await solve_captcha(req.type, **req.model_dump(exclude={"type"}))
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


@router.api_route(
    "/proxy/{full_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def transparent_proxy(full_path: str, request: Request, owner: str = Depends(caller)):
    """Forward a request: GET /proxy/https://api.example.com/v1/things"""
    await within_budget(owner)
    target, options = _proxy_target(request)
    if not target.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "path must be a full http(s) URL")

    headers = {k: v for k, v in request.headers.items() if k.lower() not in NOT_FORWARDED}
    if bearer(headers.get("authorization")) in settings.api_key_set:
        del headers["authorization"]
    body = await request.body()

    ttl = options.get("lb_cache_ttl", "0")
    result = await fetch(
        url=target, method=request.method, headers=headers, body=body or None, owner=owner,
        force_solver=options.get("lb_force_solver") or None,
        use_proxy=options.get("lb_use_proxy", "1").lower() not in {"0", "false", "no"},
        route=options.get("lb_route") or None,
        region=options.get("lb_region") or None,
        session_id=options.get("lb_session_id") or None,
        impersonate=options.get("lb_impersonate") or None,
        cache_ttl=int(ttl) if ttl.isdigit() else 0,
    )
    if not result["status"]:
        return JSONResponse({"detail": result["error"], "outcome": result["outcome"],
                             "trace_id": result["trace_id"]}, status_code=502)

    response = Response(content=result["body"], status_code=result["status"])
    for name, value in result["header_list"]:
        if name.lower() not in NOT_RETURNED:
            response.headers.append(name, value)
    # Stops proxied pages from running scripts with the gateway's origin.
    response.headers.append("content-security-policy", "sandbox")
    response.headers["x-limitbreak-trace"] = result["trace_id"]
    return response
