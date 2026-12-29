"""Events for the live stream, and handoffs: requests that need a person."""

from __future__ import annotations

import json
import time
import uuid

from .db import db
from .privacy import redact_url


def emit(owner: str, topic: str, data: dict) -> None:
    try:
        db.run("INSERT INTO events(ts, owner, topic, data) VALUES (?,?,?,?)",
               (time.time(), owner, topic, json.dumps(data)))
    except Exception:  # events are informational
        pass


def since(owner: str, last_id: int, limit: int = 200) -> list[dict]:
    rows = db.all("SELECT id, ts, topic, data FROM events WHERE owner = ? AND id > ? "
                  "ORDER BY id ASC LIMIT ?", (owner, last_id, limit))
    for row in rows:
        row["data"] = json.loads(row["data"])
    return rows


def latest_id(owner: str) -> int:
    row = db.one("SELECT MAX(id) AS id FROM events WHERE owner = ?", (owner,))
    return (row or {}).get("id") or 0


def open_handoff(owner: str, url: str, host: str, reason: str, vendor: str | None,
                 session_id: str | None) -> str:
    """One open handoff per owner, host and reason."""
    row = db.one("SELECT id FROM handoffs WHERE owner = ? AND host = ? AND reason = ? "
                 "AND status = 'open'", (owner, host, reason))
    if row:
        return row["id"]
    handoff_id = uuid.uuid4().hex[:16]
    db.run(
        "INSERT INTO handoffs(id, owner, host, url, reason, vendor, session_id, status, "
        "created_at) VALUES (?,?,?,?,?,?,?,'open',?)",
        (handoff_id, owner, host, redact_url(url), reason, vendor, session_id, time.time()),
    )
    emit(owner, "handoff.opened", {"id": handoff_id, "host": host, "reason": reason,
                                   "vendor": vendor})
    return handoff_id


def handoffs(owner: str, status: str | None = "open") -> list[dict]:
    where, params = "WHERE owner = ?", [owner]
    if status:
        where += " AND status = ?"
        params.append(status)
    return db.all("SELECT id, host, url, reason, vendor, session_id, status, note, created_at, "
                  f"resolved_at FROM handoffs {where} ORDER BY created_at DESC LIMIT 200",
                  tuple(params))


def resolve_handoff(owner: str, handoff_id: str, status: str, note: str = "") -> bool:
    changed = db.run("UPDATE handoffs SET status = ?, note = ?, resolved_at = ? "
                     "WHERE owner = ? AND id = ? AND status = 'open'",
                     (status, note[:500], time.time(), owner, handoff_id))
    if changed:
        emit(owner, "handoff.closed", {"id": handoff_id, "status": status})
    return bool(changed)
