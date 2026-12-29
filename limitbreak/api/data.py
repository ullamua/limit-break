"""Jobs, sessions, profiles, handoffs, logs and live events."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, StreamingResponse

from .. import events, jobs, schemas, sessions
from ..db import db, log_summary, recent_logs, trace_get
from ..extract import profiles
from ..metrics import metrics
from ..proxies import pool
from ..ratelimit import breaker, limiter
from .deps import caller, within_budget

router = APIRouter(prefix="/v1")


def _found(value, what: str):
    if not value:
        raise HTTPException(404, f"no such {what}")
    return value


@router.post("/jobs", response_model=schemas.Job, status_code=202)
async def create_job(req: schemas.JobRequest, owner: str = Depends(caller)):
    await within_budget(owner, min(len(req.requests), 50))
    return await asyncio.to_thread(jobs.submit, owner, req.action, req.requests, req.webhook)


@router.get("/jobs", response_model=list[schemas.Job])
async def list_jobs(owner: str = Depends(caller)):
    return jobs.listing(owner)


@router.get("/jobs/{job_id}", response_model=schemas.Job)
async def get_job(job_id: str, owner: str = Depends(caller), offset: int = Query(0, ge=0),
                  limit: int = Query(50, ge=0, le=200)):
    return _found(jobs.get(owner, job_id, offset, limit), "job")


@router.post("/jobs/{job_id}/cancel", response_model=schemas.Job)
async def cancel_job(job_id: str, owner: str = Depends(caller)):
    return _found(jobs.cancel(owner, job_id), "job")


@router.post("/schedules", status_code=201)
async def create_schedule(req: schemas.ScheduleRequest, owner: str = Depends(caller)):
    return await asyncio.to_thread(jobs.schedule, owner, req.every_seconds, req.action,
                                   req.requests, req.webhook)


@router.get("/schedules")
async def list_schedules(owner: str = Depends(caller)):
    return jobs.schedules(owner)


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(schedule_id: str, owner: str = Depends(caller)):
    return {"deleted": _found(jobs.unschedule(owner, schedule_id), "schedule")}


@router.get("/sessions")
async def list_sessions(owner: str = Depends(caller)):
    return sessions.listing(owner)


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, owner: str = Depends(caller)):
    return sessions.describe(_found(sessions.find(owner, session_id), "session"))


@router.get("/sessions/{session_id}/cookies")
async def export_cookies(session_id: str, owner: str = Depends(caller)):
    return {"cookies": _found(sessions.find(owner, session_id), "session").cookies}


@router.put("/sessions/{session_id}/cookies")
async def import_cookies(session_id: str, req: schemas.CookieImport,
                         owner: str = Depends(caller)):
    return sessions.describe(sessions.import_cookies(owner, session_id, req.cookies))


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, owner: str = Depends(caller)):
    return {"deleted": _found(sessions.delete(owner, session_id), "session")}


@router.delete("/sessions")
async def purge_sessions(owner: str = Depends(caller)):
    return {"deleted": sessions.purge(owner)}


@router.get("/profiles")
async def list_profiles(owner: str = Depends(caller)):
    return profiles.listing(owner)


@router.get("/profiles/{name}")
async def get_profile(name: str, owner: str = Depends(caller), version: int | None = None):
    return _found(profiles.get(owner, name, version), "profile")


@router.put("/profiles/{name}")
async def put_profile(name: str, req: schemas.ProfileBody, owner: str = Depends(caller)):
    return profiles.save(owner, name, req.rules, req.host_pattern)


@router.delete("/profiles/{name}")
async def delete_profile(name: str, owner: str = Depends(caller)):
    return {"deleted": _found(profiles.delete(owner, name), "profile")}


@router.get("/handoffs")
async def list_handoffs(owner: str = Depends(caller), status: str | None = "open"):
    return events.handoffs(owner, None if status == "all" else status)


@router.post("/handoffs/{handoff_id}/resolve")
async def resolve_handoff(handoff_id: str, req: schemas.HandoffResolution,
                          owner: str = Depends(caller)):
    _found(events.resolve_handoff(owner, handoff_id, req.status, req.note), "open handoff")
    return {"ok": True}


@router.get("/logs")
async def logs(owner: str = Depends(caller), limit: int = Query(50, ge=1, le=500),
               host: str | None = None, outcome: str | None = None):
    return recent_logs(owner, limit=limit, host=host, outcome=outcome)


@router.get("/traces/{trace_id}")
async def trace(trace_id: str, owner: str = Depends(caller)):
    return _found(trace_get(owner, trace_id), "trace")


@router.get("/summary")
async def summary(owner: str = Depends(caller), window: int = Query(3600, ge=60, le=86400 * 7)):
    return log_summary(owner, window)


@router.get("/domains")
async def domains(owner: str = Depends(caller)):
    return db.all(
        "SELECT host, COUNT(*) AS requests, "
        "SUM(CASE WHEN outcome = 'ok' THEN 1 ELSE 0 END) AS ok, MAX(ts) AS last_seen "
        "FROM request_logs WHERE owner = ? GROUP BY host ORDER BY requests DESC LIMIT 200",
        (owner,))


@router.get("/domains/{host}")
async def domain(host: str, owner: str = Depends(caller),
                 window: int = Query(86400, ge=60, le=86400 * 7)):
    host = host.lower()
    rate, burst = limiter.budget(host)
    profile = profiles.match(owner, host)
    return {
        "host": host,
        "budget": {"rps": rate, "burst": burst},
        "circuit": breaker.state(host),
        "profile": profile["name"] if profile else None,
        "open_handoffs": [h for h in events.handoffs(owner) if h["host"] == host],
        "summary": log_summary(owner, window, host),
        "recent": recent_logs(owner, limit=20, host=host),
    }


@router.get("/proxies/stats")
async def proxy_stats(owner: str = Depends(caller)):
    return pool.stats()


@router.get("/proxies")
async def proxy_list(owner: str = Depends(caller), limit: int = Query(200, ge=1, le=1000)):
    return pool.listing(limit)


@router.get("/metrics", response_class=PlainTextResponse)
async def prometheus(owner: str = Depends(caller)):
    return PlainTextResponse(metrics.render(pool.stats(), jobs.counts()),
                             media_type="text/plain; version=0.0.4")


@router.get("/events")
async def event_stream(request: Request, owner: str = Depends(caller),
                       after: int | None = Query(None, ge=0)):
    """Server sent events. Pass the last id you saw as ?after= to resume."""
    resume = request.headers.get("last-event-id", "")
    last = int(resume) if resume.isdigit() else after
    if last is None:
        last = events.latest_id(owner)

    async def stream():
        nonlocal last
        quiet = 0
        yield ": connected\n\n"
        while not await request.is_disconnected():
            found = events.since(owner, last)
            for event in found:
                last = event["id"]
                yield (f"id: {event['id']}\nevent: {event['topic']}\n"
                       f"data: {json.dumps(event['data'])}\n\n")
            quiet = 0 if found else quiet + 1
            if quiet >= 15:
                quiet = 0
                yield ": keepalive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
