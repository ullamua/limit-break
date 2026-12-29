"""Background jobs that survive restarts, schedules and signed webhooks."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import uuid

from . import events, operations
from . import transport as wire
from .config import settings
from .db import db
from .guard import check_target
from .privacy import redact_text, seal, unseal

log = logging.getLogger("limitbreak.jobs")

LEASE_SECONDS = 60
FINISHED = ("completed", "failed", "cancelled")
JOB_COLUMNS = "id, action, status, total, done, failed, created_at, updated_at, error"


def _check(action: str, requests: list[dict], webhook: str | None) -> None:
    if len(requests) > settings.job_max_urls:
        raise ValueError(f"a job takes at most {settings.job_max_urls} requests")
    for position, item in enumerate(requests):
        try:
            operations.validate(action, item)
        except ValueError as error:
            raise ValueError(f"request {position}: {error}") from error
    if webhook:
        check_target(webhook)


def submit(owner: str, action: str, requests: list[dict], webhook: str | None = None) -> dict:
    _check(action, requests, webhook)
    job_id, now = uuid.uuid4().hex[:16], time.time()
    db.run(
        "INSERT INTO jobs(id, owner, action, status, created_at, updated_at, total, payload) "
        "VALUES (?,?,?,'queued',?,?,?,?)",
        (job_id, owner, action, now, now, len(requests),
         seal(json.dumps({"requests": requests, "webhook": webhook}))),
    )
    events.emit(owner, "job.queued", {"id": job_id, "total": len(requests)})
    return get(owner, job_id)


def get(owner: str, job_id: str, offset: int = 0, limit: int = 0) -> dict | None:
    job = db.one(f"SELECT {JOB_COLUMNS} FROM jobs WHERE owner = ? AND id = ?", (owner, job_id))
    if job and limit:
        rows = db.all("SELECT position, state, result FROM job_items WHERE job_id = ? "
                      "ORDER BY position LIMIT ? OFFSET ?", (job_id, limit, offset))
        for row in rows:
            text = unseal(row["result"]) if row["result"] else None
            row["result"] = json.loads(text) if text else None
        job["items"] = rows
    return job


def listing(owner: str, limit: int = 100) -> list[dict]:
    return db.all(f"SELECT {JOB_COLUMNS} FROM jobs WHERE owner = ? "
                  "ORDER BY created_at DESC LIMIT ?", (owner, limit))


def counts(owner: str | None = None) -> dict[str, int]:
    where, params = ("WHERE owner = ?", (owner,)) if owner else ("", ())
    rows = db.all(f"SELECT status, COUNT(*) AS n FROM jobs {where} GROUP BY status", params)
    return {row["status"]: row["n"] for row in rows}


def cancel(owner: str, job_id: str) -> dict | None:
    now = time.time()
    db.run("UPDATE jobs SET status = 'cancelled', updated_at = ? "
           "WHERE owner = ? AND id = ? AND status = 'queued'", (now, owner, job_id))
    db.run("UPDATE jobs SET status = 'cancelling', updated_at = ? "
           "WHERE owner = ? AND id = ? AND status = 'running'", (now, owner, job_id))
    return get(owner, job_id)


def _claim(worker: str) -> dict | None:
    now = time.time()
    lock = " FOR UPDATE SKIP LOCKED" if db.kind == "postgres" else ""
    with db.tx():
        row = db.one(
            "SELECT * FROM jobs WHERE status = 'queued' "
            "OR (status IN ('running', 'cancelling') AND lease_until < ?) "
            f"ORDER BY created_at LIMIT 1{lock}", (now,))
        if not row:
            return None
        status = "cancelling" if row["status"] == "cancelling" else "running"
        db.run("UPDATE jobs SET status = ?, worker = ?, lease_until = ?, updated_at = ? "
               "WHERE id = ?", (status, worker, now + LEASE_SECONDS, now, row["id"]))
    return {**row, "status": status}


def _set_item(job_id: str, position: int, state: str, result: dict | None = None) -> None:
    sealed = seal(json.dumps(result)) if result is not None else None
    db.run("INSERT INTO job_items(job_id, position, state, result) VALUES (?,?,?,?) "
           "ON CONFLICT(job_id, position) DO UPDATE SET state = excluded.state, "
           "result = excluded.result", (job_id, position, state, sealed))


def _tally(job_id: str) -> None:
    row = db.one(
        "SELECT SUM(CASE WHEN state = 'done' THEN 1 ELSE 0 END) AS done, "
        "SUM(CASE WHEN state = 'failed' THEN 1 ELSE 0 END) AS failed "
        "FROM job_items WHERE job_id = ?", (job_id,))
    db.run("UPDATE jobs SET done = ?, failed = ?, updated_at = ? WHERE id = ?",
           (int(row["done"] or 0), int(row["failed"] or 0), time.time(), job_id))


def _repeatable(action: str, item: dict) -> bool:
    method = str(item.get("method", "GET")).upper()
    return action == "render" or method not in ("POST", "PATCH") or bool(
        item.get("idempotency_key"))


async def _run_item(job: dict, position: int, item: dict) -> None:
    _set_item(job["id"], position, "started")
    try:
        result = await operations.run(job["action"], item, job["owner"])
        state = "done" if result.get("outcome") == "ok" else "failed"
    except asyncio.CancelledError:
        raise
    except Exception as error:
        state, result = "failed", {"error": redact_text(str(error))[:500]}
    _set_item(job["id"], position, state, result)
    _tally(job["id"])
    events.emit(job["owner"], "job.item", {"id": job["id"], "position": position, "state": state})


async def _hold_lease(job: dict, worker: str, work: asyncio.Task) -> None:
    """Renew the lease and watch for cancellation while the items run."""
    last = time.monotonic()
    while not work.done():
        await asyncio.sleep(0.5)
        row = db.one("SELECT status, worker FROM jobs WHERE id = ?", (job["id"],))
        if not row or row["worker"] != worker or row["status"] == "cancelling":
            work.cancel()
            return
        if time.monotonic() - last > LEASE_SECONDS / 4:
            db.run("UPDATE jobs SET lease_until = ? WHERE id = ? AND worker = ?",
                   (time.time() + LEASE_SECONDS, job["id"], worker))
            last = time.monotonic()


async def execute(job: dict, worker: str) -> None:
    text = unseal(job["payload"])
    if text is None:
        db.run("UPDATE jobs SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
               ("sealed with a different secret key", time.time(), job["id"]))
        return
    payload = json.loads(text)
    states = {row["position"]: row["state"] for row in db.all(
        "SELECT position, state FROM job_items WHERE job_id = ?", (job["id"],))}
    slots = asyncio.Semaphore(max(1, settings.job_item_concurrency))

    async def one(position: int, item: dict) -> None:
        async with slots:
            await _run_item(job, position, item)

    pending = []
    for position, item in enumerate(payload["requests"]):
        state = states.get(position)
        if state in ("done", "failed"):
            continue
        if state == "started" and not _repeatable(job["action"], item):
            _set_item(job["id"], position, "failed",
                      {"error": "interrupted after sending, not repeated"})
            continue
        pending.append((position, item))

    if job["status"] != "cancelling":
        work = asyncio.ensure_future(asyncio.gather(*(one(*entry) for entry in pending)))
        watcher = asyncio.create_task(_hold_lease(job, worker, work))
        try:
            await work
        except asyncio.CancelledError:
            if not watcher.done():  # the worker itself is stopping
                work.cancel()
                watcher.cancel()
                raise
        finally:
            watcher.cancel()

    current = db.one("SELECT status, worker FROM jobs WHERE id = ?", (job["id"],))
    if not current or current["worker"] != worker:
        return
    _tally(job["id"])
    status = "cancelled" if current["status"] == "cancelling" else "completed"
    db.run("UPDATE jobs SET status = ?, updated_at = ?, lease_until = 0 WHERE id = ?",
           (status, time.time(), job["id"]))
    summary = get(job["owner"], job["id"])
    events.emit(job["owner"], f"job.{status}", {k: summary[k] for k in
                                               ("id", "total", "done", "failed")})
    if payload.get("webhook"):
        await deliver(payload["webhook"], summary)


def sign(body: bytes) -> str:
    secret = (settings.webhook_secret or settings.secret_key or settings.admin_key).encode()
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


async def deliver(url: str, summary: dict) -> bool:
    """Receivers can de-duplicate on the delivery id, which is the same for every try."""
    body = json.dumps(summary).encode()
    headers = {"Content-Type": "application/json",
               "X-Limitbreak-Delivery": f"{summary['id']}-{summary['status']}"}
    if settings.webhook_secret or settings.secret_key:
        headers["X-Limitbreak-Signature"] = sign(body)
    for attempt in range(3):
        try:
            reply = await asyncio.to_thread(
                wire.send, "POST", url, headers, body, [], profile=settings.default_profile,
                timeout=15, max_bytes=65536, follow=False)
            if 200 <= reply.status < 300:
                return True
        except Exception as error:
            log.info("webhook delivery failed: %s", redact_text(str(error)))
        await asyncio.sleep(2 ** attempt)
    return False


def schedule(owner: str, every_seconds: int, action: str, requests: list[dict],
             webhook: str | None = None) -> dict:
    _check(action, requests, webhook)
    schedule_id, now = uuid.uuid4().hex[:16], time.time()
    db.run(
        "INSERT INTO schedules(id, owner, every_seconds, next_run, payload, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (schedule_id, owner, every_seconds, now + every_seconds,
         seal(json.dumps({"action": action, "requests": requests, "webhook": webhook})), now),
    )
    return {"id": schedule_id, "every_seconds": every_seconds, "next_run": now + every_seconds}


def schedules(owner: str) -> list[dict]:
    return db.all("SELECT id, every_seconds, next_run, last_job, created_at FROM schedules "
                  "WHERE owner = ? ORDER BY created_at", (owner,))


def unschedule(owner: str, schedule_id: str) -> int:
    return db.run("DELETE FROM schedules WHERE owner = ? AND id = ?", (owner, schedule_id))


def run_due_schedules() -> int:
    started = 0
    for row in db.all("SELECT * FROM schedules WHERE next_run <= ?", (time.time(),)):
        # Moving next_run first means only one process can take this run.
        if not db.run("UPDATE schedules SET next_run = ? WHERE id = ? AND next_run = ?",
                      (time.time() + row["every_seconds"], row["id"], row["next_run"])):
            continue
        previous = row["last_job"] and get(row["owner"], row["last_job"])
        text = unseal(row["payload"])
        if text is None or (previous and previous["status"] not in FINISHED):
            continue
        payload = json.loads(text)
        try:
            job = submit(row["owner"], payload["action"], payload["requests"], payload["webhook"])
        except ValueError as error:
            log.warning("schedule %s could not start: %s", row["id"], redact_text(str(error)))
            continue
        db.run("UPDATE schedules SET last_job = ? WHERE id = ?", (job["id"], row["id"]))
        started += 1
    return started


class Workers:
    def __init__(self) -> None:
        self._tasks: list[asyncio.Task] = []
        self.name = uuid.uuid4().hex[:12]

    def start(self, count: int) -> None:
        if count <= 0 or self._tasks:
            return
        self._tasks = [asyncio.create_task(self._work(f"{self.name}-{n}")) for n in range(count)]
        self._tasks.append(asyncio.create_task(self._tick()))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        # Hand unfinished jobs back at once instead of waiting for the lease to run out.
        db.run("UPDATE jobs SET lease_until = 0 WHERE worker LIKE ? "
               "AND status IN ('running', 'cancelling')", (f"{self.name}-%",))
        self._tasks = []

    async def _work(self, worker: str) -> None:
        while True:
            job = None
            try:
                job = _claim(worker)
                if job:
                    await execute(job, worker)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("job worker error")
            if not job:
                await asyncio.sleep(1)

    async def _tick(self) -> None:
        while True:
            try:
                run_due_schedules()
            except Exception:
                log.exception("scheduler error")
            await asyncio.sleep(5)


workers = Workers()
