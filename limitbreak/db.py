from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import settings

_lock = threading.RLock()
_db: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS proxies (
    url TEXT PRIMARY KEY,
    scheme TEXT NOT NULL,
    source TEXT NOT NULL,
    healthy INTEGER NOT NULL DEFAULT 0,
    last_check REAL NOT NULL DEFAULT 0,
    latency_ms REAL,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    cooldown_until REAL NOT NULL DEFAULT 0,
    added_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_proxies_healthy ON proxies(healthy, cooldown_until);
CREATE INDEX IF NOT EXISTS idx_proxies_lastcheck ON proxies(last_check);

CREATE TABLE IF NOT EXISTS request_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    api_key TEXT,
    method TEXT,
    url TEXT,
    host TEXT,
    status INTEGER,
    proxy TEXT,
    impersonate TEXT,
    solver TEXT,
    attempts INTEGER,
    ms REAL,
    cached INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON request_logs(ts);
CREATE INDEX IF NOT EXISTS idx_logs_host ON request_logs(host);

CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    expires_at REAL NOT NULL,
    status INTEGER,
    headers TEXT,
    body BLOB
);
CREATE INDEX IF NOT EXISTS idx_cache_expires ON cache(expires_at);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT NOT NULL,
    host TEXT NOT NULL,
    cookies_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (session_id, host)
);

CREATE TABLE IF NOT EXISTS host_state (
    host TEXT PRIMARY KEY,
    cf_clearance TEXT,
    user_agent TEXT,
    updated_at REAL NOT NULL DEFAULT 0
);
"""


def get_db() -> sqlite3.Connection:
    global _db
    with _lock:
        if _db is None:
            Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(settings.db_path, check_same_thread=False, timeout=15)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(SCHEMA)
            db.commit()
            _db = db
    return _db


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    db = get_db()
    with _lock:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise


def cache_get(key: str) -> dict | None:
    row = get_db().execute(
        "SELECT status, headers, body FROM cache WHERE key = ? AND expires_at >= ?",
        (key, time.time()),
    ).fetchone()
    if not row:
        return None
    return {
        "status": row["status"],
        "header_list": [tuple(pair) for pair in json.loads(row["headers"])],
        "body": bytes(row["body"] or b""),
    }


def cache_set(key: str, status: int, header_list: list, body: bytes, ttl: int) -> None:
    if ttl <= 0 or len(body) > settings.cache_max_body_bytes:
        return
    with tx() as db:
        db.execute(
            "INSERT OR REPLACE INTO cache(key, expires_at, status, headers, body) "
            "VALUES (?,?,?,?,?)",
            (key, time.time() + ttl, status, json.dumps(header_list), body),
        )


def cache_clear() -> int:
    with tx() as db:
        return db.execute("DELETE FROM cache").rowcount


def sweep() -> None:
    """Drop expired cache entries and old request logs."""
    cutoff = time.time() - settings.log_retention_days * 86400
    with tx() as db:
        db.execute("DELETE FROM cache WHERE expires_at < ?", (time.time(),))
        db.execute("DELETE FROM request_logs WHERE ts < ?", (cutoff,))


LOG_COLUMNS = (
    "api_key", "method", "url", "host", "status", "proxy", "impersonate",
    "solver", "attempts", "ms", "cached", "bytes", "error",
)


def log_request(**fields: Any) -> None:
    columns = [name for name in LOG_COLUMNS if name in fields]
    values = [time.time()] + [fields[name] for name in columns]
    names = ",".join(["ts", *columns])
    marks = ",".join("?" * len(values))
    try:
        with tx() as db:
            db.execute(f"INSERT INTO request_logs({names}) VALUES ({marks})", values)
    except sqlite3.Error:
        pass  # a failed log line must not fail the request


def recent_logs(limit: int = 50, host: str | None = None) -> list[dict]:
    where = "WHERE host = ?" if host else ""
    params = (host, limit) if host else (limit,)
    rows = get_db().execute(
        "SELECT ts, method, url, host, status, proxy, impersonate, solver, "
        f"attempts, ms, cached, bytes, error FROM request_logs {where} "
        "ORDER BY id DESC LIMIT ?",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def log_summary(window_seconds: int = 3600) -> dict:
    row = get_db().execute(
        "SELECT COUNT(*) AS total, "
        "SUM(status BETWEEN 200 AND 399) AS ok, SUM(cached) AS cached, "
        "AVG(ms) AS avg_ms FROM request_logs WHERE ts >= ?",
        (time.time() - window_seconds,),
    ).fetchone()
    total = row["total"] or 0
    ok = row["ok"] or 0
    return {
        "window_seconds": window_seconds,
        "total": total,
        "ok": ok,
        "cached": row["cached"] or 0,
        "success_rate": ok / total if total else None,
        "avg_ms": round(row["avg_ms"] or 0.0, 2),
    }


def session_cookies_get(session_id: str, host: str) -> dict[str, str]:
    if not settings.sessions_enabled:
        return {}
    row = get_db().execute(
        "SELECT cookies_json FROM sessions WHERE session_id=? AND host=?",
        (session_id, host),
    ).fetchone()
    return json.loads(row["cookies_json"]) if row else {}


def session_cookies_set(session_id: str, host: str, cookies: dict[str, str]) -> None:
    if not settings.sessions_enabled:
        return
    with tx() as db:
        db.execute(
            "INSERT OR REPLACE INTO sessions(session_id, host, cookies_json, updated_at) "
            "VALUES (?,?,?,?)",
            (session_id, host, json.dumps(cookies), time.time()),
        )


def host_state_get(host: str) -> dict[str, Any]:
    row = get_db().execute(
        "SELECT cf_clearance, user_agent FROM host_state WHERE host=?", (host,)
    ).fetchone()
    return dict(row) if row else {}


def host_state_set(host: str, *, cf_clearance: str, user_agent: str | None = None) -> None:
    with tx() as db:
        db.execute(
            "INSERT OR REPLACE INTO host_state(host, cf_clearance, user_agent, updated_at) "
            "VALUES (?,?,?,?)",
            (host, cf_clearance, user_agent or host_state_get(host).get("user_agent"),
             time.time()),
        )
