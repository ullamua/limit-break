from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import settings

_lock = threading.RLock()
_db: sqlite3.Connection | None = None


def _connect() -> sqlite3.Connection:
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(settings.db_path, check_same_thread=False, timeout=15)
    c.row_factory = sqlite3.Row
    # WAL gives us decent read concurrency under uvicorn's threaded worker model.
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA temp_store=MEMORY")
    c.execute("PRAGMA mmap_size=134217728")
    return c


def get_db() -> sqlite3.Connection:
    global _db
    if _db is None:
        with _lock:
            if _db is None:
                _db = _connect()
                init_db(_db)
    return _db


def init_db(c: sqlite3.Connection) -> None:
    c.executescript(
        """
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
    )
    c.commit()


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    c = get_db()
    with _lock:
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


# ---- Cache helpers ----------------------------------------------------------

def cache_get(key: str) -> dict | None:
    c = get_db()
    row = c.execute(
        "SELECT status, headers, body, expires_at FROM cache WHERE key = ?", (key,)
    ).fetchone()
    if not row:
        return None
    if row["expires_at"] < time.time():
        with tx() as c2:
            c2.execute("DELETE FROM cache WHERE key = ?", (key,))
        return None
    return {
        "status": row["status"],
        "headers": json.loads(row["headers"]),
        "body": bytes(row["body"]) if row["body"] is not None else b"",
    }


def cache_set(key: str, status: int, headers: dict, body: bytes, ttl: int) -> None:
    if ttl <= 0:
        return
    if len(body) > settings.cache_max_body_bytes:
        return
    with tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO cache(key, expires_at, status, headers, body) "
            "VALUES (?,?,?,?,?)",
            (key, time.time() + ttl, status, json.dumps(headers), body),
        )


def cache_sweep() -> int:
    with tx() as c:
        cur = c.execute("DELETE FROM cache WHERE expires_at < ?", (time.time(),))
        return cur.rowcount


# ---- Request log ------------------------------------------------------------

_LOG_COLS = {
    "ts", "api_key", "method", "url", "host", "status", "proxy",
    "impersonate", "solver", "attempts", "ms", "cached", "bytes", "error",
}


def log_request(**kw: Any) -> None:
    kw.setdefault("ts", time.time())
    kw = {k: v for k, v in kw.items() if k in _LOG_COLS}
    cols = ",".join(kw.keys())
    qs = ",".join(["?"] * len(kw))
    try:
        with tx() as c:
            c.execute(f"INSERT INTO request_logs({cols}) VALUES ({qs})", tuple(kw.values()))
    except Exception:
        # Logging must never crash the request path.
        pass


def recent_logs(limit: int = 50, host: str | None = None) -> list[dict]:
    c = get_db()
    if host:
        rows = c.execute(
            "SELECT ts, method, url, host, status, proxy, impersonate, solver, "
            "attempts, ms, cached, bytes, error FROM request_logs "
            "WHERE host = ? ORDER BY id DESC LIMIT ?",
            (host, limit),
        ).fetchall()
    else:
        rows = c.execute(
            "SELECT ts, method, url, host, status, proxy, impersonate, solver, "
            "attempts, ms, cached, bytes, error FROM request_logs "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def log_summary(window_seconds: int = 3600) -> dict:
    c = get_db()
    cutoff = time.time() - window_seconds
    row = c.execute(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN status BETWEEN 200 AND 399 THEN 1 ELSE 0 END) AS ok, "
        "SUM(CASE WHEN cached=1 THEN 1 ELSE 0 END) AS cached, "
        "AVG(ms) AS avg_ms FROM request_logs WHERE ts >= ?",
        (cutoff,),
    ).fetchone()
    total = row["total"] or 0
    ok = row["ok"] or 0
    cached = row["cached"] or 0
    avg_ms = row["avg_ms"] or 0.0
    return {
        "window_seconds": window_seconds,
        "total": total,
        "ok": ok,
        "cached": cached,
        "success_rate": (ok / total) if total else None,
        "avg_ms": round(avg_ms, 2),
    }


# ---- Sessions (per-domain cookie jars) -------------------------------------

def session_cookies_get(session_id: str, host: str) -> dict[str, str]:
    if not settings.sessions_enabled or not session_id:
        return {}
    row = get_db().execute(
        "SELECT cookies_json FROM sessions WHERE session_id=? AND host=?",
        (session_id, host),
    ).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["cookies_json"])
    except Exception:
        return {}


def session_cookies_set(session_id: str, host: str, cookies: dict[str, str]) -> None:
    if not settings.sessions_enabled or not session_id or not cookies:
        return
    with tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO sessions(session_id, host, cookies_json, updated_at) "
            "VALUES (?,?,?,?)",
            (session_id, host, json.dumps(cookies), time.time()),
        )


# ---- Per-host clearance reuse ---------------------------------------------

def host_state_get(host: str) -> dict[str, Any]:
    row = get_db().execute(
        "SELECT cf_clearance, user_agent, updated_at FROM host_state WHERE host=?",
        (host,),
    ).fetchone()
    return dict(row) if row else {}


def host_state_set(host: str, *, cf_clearance: str | None = None,
                   user_agent: str | None = None) -> None:
    cur = host_state_get(host)
    cf = cf_clearance if cf_clearance is not None else cur.get("cf_clearance")
    ua = user_agent if user_agent is not None else cur.get("user_agent")
    with tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO host_state(host, cf_clearance, user_agent, updated_at) "
            "VALUES (?,?,?,?)",
            (host, cf, ua, time.time()),
        )
