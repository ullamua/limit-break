"""Operator actions. Each change is written to the audit log."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import schemas
from ..db import audit, cache_clear, db, recent_logs
from ..privacy import redact_proxy
from ..proxies import parse_proxy, pool
from ..ratelimit import breaker, limiter
from .deps import admin

router = APIRouter(prefix="/v1")


@router.post("/admin/proxies/refresh")
async def refresh(actor: str = Depends(admin)):
    added = await pool.refresh_free_proxies()
    audit(actor, "proxies.refresh", f"added {added}")
    return {"added": added, **pool.stats()}


@router.post("/admin/proxies/add")
async def add_proxy(entry: schemas.ProxyEntry, actor: str = Depends(admin)):
    if not pool.add(entry.proxy, tier=entry.tier, region=entry.region):
        raise HTTPException(400, "expected something like http://user:pass@host:port")
    audit(actor, "proxies.add", f"{entry.tier} {redact_proxy(entry.proxy)}")
    return pool.stats()


@router.delete("/admin/proxies/{proxy_id}")
async def remove_proxy(proxy_id: str, actor: str = Depends(admin)):
    if not pool.remove(proxy_id):
        raise HTTPException(404, "no such proxy")
    audit(actor, "proxies.remove", proxy_id)
    return pool.stats()


@router.post("/admin/proxies/healthcheck")
async def healthcheck(actor: str = Depends(admin), limit: int = Query(200, ge=1, le=2000)):
    await pool.healthcheck_batch(limit=limit)
    audit(actor, "proxies.healthcheck", str(limit))
    return {"ok": True, **pool.stats()}


@router.post("/proxies/test")
async def test_proxy(entry: schemas.ProxyEntry, actor: str = Depends(admin)):
    parsed = parse_proxy(entry.proxy)
    if not parsed:
        raise HTTPException(400, "expected something like http://user:pass@host:port")
    audit(actor, "proxies.test", redact_proxy(parsed[0]) or "")
    return await pool.healthcheck_one(parsed[0])


@router.post("/admin/cache/clear")
async def clear_cache(actor: str = Depends(admin)):
    cleared = cache_clear()
    audit(actor, "cache.clear", str(cleared))
    return {"cleared": cleared}


@router.get("/admin/logs")
async def all_logs(actor: str = Depends(admin), limit: int = Query(50, ge=1, le=500)):
    return recent_logs(None, limit=limit)


@router.put("/admin/domains/{host}")
async def set_budget(host: str, req: schemas.Budget, actor: str = Depends(admin)):
    db.run("INSERT INTO domain_budgets(host, rps, burst) VALUES (?,?,?) ON CONFLICT(host) "
           "DO UPDATE SET rps = excluded.rps, burst = excluded.burst",
           (host.lower(), req.rps, req.burst))
    limiter.forget_budgets()
    audit(actor, "domain.budget", f"{host} {req.rps}/{req.burst}")
    return {"host": host.lower(), **req.model_dump()}


@router.delete("/admin/domains/{host}")
async def clear_budget(host: str, actor: str = Depends(admin)):
    db.run("DELETE FROM domain_budgets WHERE host = ?", (host.lower(),))
    limiter.forget_budgets()
    breaker.record(host.lower(), ok=True)
    audit(actor, "domain.reset", host)
    return {"ok": True}


@router.get("/admin/audit")
async def audit_log(actor: str = Depends(admin), limit: int = Query(100, ge=1, le=500)):
    return db.all("SELECT ts, actor, action, detail FROM audit ORDER BY id DESC LIMIT ?",
                  (limit,))
