"""Storage. SQLite by default, PostgreSQL when LIMITBREAK_DATABASE_URL is set."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

from .config import settings
from .privacy import fingerprint, seal

SCHEMA_VERSION = 2

TABLES = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS proxies (
    url TEXT PRIMARY KEY,
    scheme TEXT NOT NULL,
    source TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'user',
    region TEXT,
    healthy INTEGER NOT NULL DEFAULT 0,
    last_check {float} NOT NULL DEFAULT 0,
    last_ok {float} NOT NULL DEFAULT 0,
    latency_ms {float},
    latencies TEXT NOT NULL DEFAULT '[]',
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    content_ok INTEGER NOT NULL DEFAULT 0,
    content_fail INTEGER NOT NULL DEFAULT 0,
    timeout_count INTEGER NOT NULL DEFAULT 0,
    tls_failures INTEGER NOT NULL DEFAULT 0,
    bytes_total {big} NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    cooldown_until {float} NOT NULL DEFAULT 0,
    quarantined_until {float} NOT NULL DEFAULT 0,
    added_at {float} NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_proxies_pick ON proxies(healthy, tier, cooldown_until);
CREATE INDEX IF NOT EXISTS idx_proxies_lastcheck ON proxies(last_check);

CREATE TABLE IF NOT EXISTS proxy_hosts (
    url TEXT NOT NULL,
    host TEXT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 0,
    fail INTEGER NOT NULL DEFAULT 0,
    updated_at {float} NOT NULL,
    PRIMARY KEY (url, host)
);

CREATE TABLE IF NOT EXISTS request_logs (
    id {serial},
    ts {float} NOT NULL,
    trace_id TEXT,
    owner TEXT,
    method TEXT,
    url TEXT,
    host TEXT,
    status INTEGER,
    outcome TEXT,
    proxy TEXT,
    impersonate TEXT,
    solver TEXT,
    attempts INTEGER,
    ms {float},
    cached INTEGER NOT NULL DEFAULT 0,
    bytes {big} NOT NULL DEFAULT 0,
    error TEXT,
    trace TEXT
);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON request_logs(ts);
CREATE INDEX IF NOT EXISTS idx_logs_host ON request_logs(owner, host);
CREATE INDEX IF NOT EXISTS idx_logs_trace ON request_logs(trace_id);

CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    expires_at {float} NOT NULL,
    stale_until {float} NOT NULL DEFAULT 0,
    status INTEGER,
    headers TEXT,
    body {blob}
);
CREATE INDEX IF NOT EXISTS idx_cache_stale ON cache(stale_until);

CREATE TABLE IF NOT EXISTS sessions (
    owner TEXT NOT NULL,
    session_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    language TEXT NOT NULL,
    proxy TEXT,
    cookies TEXT NOT NULL,
    created_at {float} NOT NULL,
    last_used_at {float} NOT NULL,
    expires_at {float} NOT NULL,
    PRIMARY KEY (owner, session_id)
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at {float} NOT NULL,
    updated_at {float} NOT NULL,
    lease_until {float} NOT NULL DEFAULT 0,
    worker TEXT,
    total INTEGER NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);

CREATE TABLE IF NOT EXISTS job_items (
    job_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    state TEXT NOT NULL,
    result TEXT,
    PRIMARY KEY (job_id, position)
);

CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    every_seconds INTEGER NOT NULL,
    next_run {float} NOT NULL,
    payload TEXT NOT NULL,
    last_job TEXT,
    created_at {float} NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id {serial},
    ts {float} NOT NULL,
    owner TEXT NOT NULL,
    topic TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_owner ON events(owner, id);

CREATE TABLE IF NOT EXISTS handoffs (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    host TEXT NOT NULL,
    url TEXT NOT NULL,
    reason TEXT NOT NULL,
    vendor TEXT,
    session_id TEXT,
    status TEXT NOT NULL,
    note TEXT,
    created_at {float} NOT NULL,
    resolved_at {float}
);
CREATE INDEX IF NOT EXISTS idx_handoffs_open ON handoffs(owner, status, host);

CREATE TABLE IF NOT EXISTS profiles (
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    host_pattern TEXT,
    rules TEXT NOT NULL,
    created_at {float} NOT NULL,
    PRIMARY KEY (owner, name, version)
);

CREATE TABLE IF NOT EXISTS domain_budgets (
    host TEXT PRIMARY KEY,
    rps {float} NOT NULL,
    burst INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    id {serial},
    ts {float} NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);
"""

DIALECTS = {
    "sqlite": {"serial": "INTEGER PRIMARY KEY AUTOINCREMENT", "float": "REAL",
               "big": "INTEGER", "blob": "BLOB"},
    "postgres": {"serial": "BIGSERIAL PRIMARY KEY", "float": "DOUBLE PRECISION",
                 "big": "BIGINT", "blob": "BYTEA"},
}


class Database:
    """One small interface over both engines. SQL uses ? placeholders."""

    def __init__(self) -> None:
        self.kind = "postgres" if settings.database_url else "sqlite"
        # SQLite shares one connection. PostgreSQL gets one per thread and needs no lock.
        self._lock = threading.RLock() if self.kind == "sqlite" else nullcontext()
        self._init_lock = threading.RLock()
        self._local = threading.local()
        self._sqlite: sqlite3.Connection | None = None
        self._ready = False

    def _open_sqlite(self) -> sqlite3.Connection:
        path = Path(settings.db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        connection = sqlite3.connect(path, check_same_thread=False, timeout=15,
                                     isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    def _connection(self):
        if self.kind == "sqlite":
            if self._sqlite is None:
                self._sqlite = self._open_sqlite()
            return self._sqlite
        connection = getattr(self._local, "connection", None)
        if connection is None or connection.closed:
            import psycopg
            from psycopg.rows import dict_row

            # Without this a SQL_ASCII database hands text back as bytes.
            connection = psycopg.connect(settings.database_url, autocommit=True,
                                         row_factory=dict_row, client_encoding="utf8")
            self._local.connection = connection
        return connection

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.kind == "postgres" else sql

    def init(self) -> None:
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            connection = self._connection()
            with self.tx():
                if self.kind == "postgres":
                    # Only one process may create or migrate the schema at a time.
                    connection.execute("SELECT pg_advisory_xact_lock(72696274)")
                legacy = self._set_aside_legacy_tables()
                for statement in TABLES.format(**DIALECTS[self.kind]).split(";"):
                    if statement.strip():
                        connection.execute(statement)
                if legacy:
                    self._import_legacy()
                connection.execute(self._sql(
                    "INSERT INTO meta(name, value) VALUES ('schema', ?) "
                    "ON CONFLICT(name) DO UPDATE SET value = excluded.value"
                ), (str(SCHEMA_VERSION),))
            self._ready = True

    def _set_aside_legacy_tables(self) -> bool:
        """Rename 1.x tables so the 2.0 ones can be created next to them."""
        if self.kind != "sqlite":
            return False
        connection = self._connection()
        found = {row[1] for row in connection.execute("PRAGMA table_info(proxies)")}
        if not found or "tier" in found:
            return False
        for name in ("proxies", "request_logs", "cache", "sessions"):
            for index in connection.execute(f"PRAGMA index_list({name})").fetchall():
                if not index[1].startswith("sqlite_"):
                    connection.execute(f"DROP INDEX {index[1]}")
            connection.execute(f"ALTER TABLE {name} RENAME TO legacy_{name}")
        return True

    def _import_legacy(self) -> None:
        """Keep proxies you added yourself and saved session cookies. Drop the rest."""
        connection = self._connection()
        connection.execute(
            "INSERT OR IGNORE INTO proxies(url, scheme, source, tier, healthy, added_at) "
            "SELECT url, scheme, source, 'user', healthy, added_at FROM legacy_proxies "
            "WHERE source IN ('user', 'manual')"
        )
        jars: dict[tuple[str, str], list[dict]] = {}
        for row in connection.execute("SELECT session_id, host, cookies_json FROM legacy_sessions"):
            prefix, _, rest = row["session_id"].partition(":")
            # 1.1 stored keyed sessions as "<12 hex chars>:<name>".
            keyed = bool(re.fullmatch("[0-9a-f]{12}", prefix)) and bool(rest)
            owner, name = (prefix, rest) if keyed else ("local", row["session_id"])
            jars.setdefault((owner, name), []).extend(
                {"name": key, "value": value, "domain": row["host"], "path": "/",
                 "secure": False, "expires": None}
                for key, value in json.loads(row["cookies_json"]).items()
            )
        owners = {fingerprint(key)[:12]: fingerprint(key) for key in settings.api_key_set}
        now = time.time()
        for (owner, name), cookies in jars.items():
            connection.execute(
                "INSERT OR IGNORE INTO sessions(owner, session_id, profile, language, proxy, "
                "cookies, created_at, last_used_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (owners.get(owner, owner), name, settings.default_profile,
                 settings.accept_language, None, seal(json.dumps(cookies)), now, now,
                 now + settings.session_ttl_days * 86400),
            )
        for name in ("proxies", "request_logs", "cache", "sessions"):
            connection.execute(f"DROP TABLE legacy_{name}")
        connection.execute("DROP TABLE IF EXISTS host_state")

    @contextmanager
    def tx(self) -> Iterator[None]:
        with self._lock:
            connection = self._connection()
            if self.kind == "postgres":
                with connection.transaction():
                    yield
                return
            if connection.in_transaction:
                yield
                return
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            connection.execute("COMMIT")

    def _execute(self, sql: str, params: tuple, fetch: bool):
        self.init()
        with self._lock:
            cursor = self._connection().execute(self._sql(sql), params)
            if fetch:
                return [dict(row) for row in cursor.fetchall()]
            return cursor.rowcount

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        return self._execute(sql, params, fetch=True)

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self._execute(sql, params, fetch=True)
        return rows[0] if rows else None

    def run(self, sql: str, params: tuple = ()) -> int:
        return self._execute(sql, params, fetch=False)

    def many(self, sql: str, rows: list[tuple]) -> int:
        if not rows:
            return 0
        self.init()
        with self._lock, self.tx():
            connection = self._connection()
            if self.kind == "postgres":
                with connection.cursor() as cursor:
                    cursor.executemany(self._sql(sql), rows)
                    return cursor.rowcount
            return connection.executemany(sql, rows).rowcount

    def backup(self, destination: str) -> None:
        if self.kind != "sqlite":
            raise RuntimeError("use pg_dump to back up PostgreSQL")
        self.init()
        os.close(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        target = sqlite3.connect(destination)
        with self._lock, target:
            self._connection().backup(target)
        target.close()

    def close(self) -> None:
        with self._lock:
            if self._sqlite is not None:
                self._sqlite.close()
                self._sqlite = None
            connection = getattr(self._local, "connection", None)
            if connection is not None:
                connection.close()
                self._local.connection = None
            self._ready = False


db = Database()


def cache_get(key: str) -> dict | None:
    """The stored reply. "fresh" is False once the TTL has passed."""
    row = db.one("SELECT status, headers, body, expires_at FROM cache "
                 "WHERE key = ? AND stale_until >= ?", (key, time.time()))
    if not row:
        return None
    return {
        "status": row["status"],
        "header_list": [tuple(pair) for pair in json.loads(row["headers"])],
        "body": bytes(row["body"] or b""),
        "fresh": row["expires_at"] >= time.time(),
    }


def cache_set(key: str, status: int, header_list: list, body: bytes, ttl: int) -> None:
    if ttl <= 0 or len(body) > settings.cache_max_body_bytes:
        return
    now = time.time()
    validators = {name.lower() for name, _ in header_list} & {"etag", "last-modified"}
    stale = now + ttl + (86400 if validators else 0)
    db.run(
        "INSERT INTO cache(key, expires_at, stale_until, status, headers, body) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET expires_at = excluded.expires_at, "
        "stale_until = excluded.stale_until, status = excluded.status, "
        "headers = excluded.headers, body = excluded.body",
        (key, now + ttl, stale, status, json.dumps(header_list), body),
    )


def cache_clear() -> int:
    return db.run("DELETE FROM cache")


LOG_COLUMNS = (
    "trace_id", "owner", "method", "url", "host", "status", "outcome", "proxy",
    "impersonate", "solver", "attempts", "ms", "cached", "bytes", "error", "trace",
)


def log_request(**fields: Any) -> None:
    columns = ["ts", *(name for name in LOG_COLUMNS if name in fields)]
    values = [time.time(), *(fields[name] for name in columns[1:])]
    marks = ",".join("?" * len(values))
    try:
        db.run(f"INSERT INTO request_logs({','.join(columns)}) VALUES ({marks})", tuple(values))
    except Exception:  # a failed log line must not fail the request
        pass


def recent_logs(owner: str | None, limit: int = 50, host: str | None = None,
                outcome: str | None = None) -> list[dict]:
    """Newest first. owner=None returns every caller's rows and is for admins only."""
    where, params = [], []
    for column, value in (("owner", owner), ("host", host), ("outcome", outcome)):
        if value:
            where.append(f"{column} = ?")
            params.append(value)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    return db.all(
        "SELECT ts, trace_id, method, url, host, status, outcome, proxy, impersonate, solver, "
        f"attempts, ms, cached, bytes, error FROM request_logs {clause} "
        "ORDER BY id DESC LIMIT ?",
        (*params, limit),
    )


def trace_get(owner: str, trace_id: str) -> dict | None:
    row = db.one("SELECT * FROM request_logs WHERE owner = ? AND trace_id = ?", (owner, trace_id))
    if row:
        row.pop("id", None)
        row["trace"] = json.loads(row["trace"] or "null")
    return row


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(share * len(ordered)))], 1)


def log_summary(owner: str, window_seconds: int = 3600, host: str | None = None) -> dict:
    params: list = [owner, time.time() - window_seconds]
    clause = "WHERE owner = ? AND ts >= ?"
    if host:
        clause += " AND host = ?"
        params.append(host)
    row = db.one(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN outcome = 'ok' THEN 1 ELSE 0 END) AS ok, SUM(cached) AS cached, "
        f"AVG(ms) AS avg_ms, SUM(bytes) AS bytes FROM request_logs {clause}",
        tuple(params),
    )
    total, ok = row["total"] or 0, int(row["ok"] or 0)
    outcomes = db.all(
        f"SELECT outcome, COUNT(*) AS n FROM request_logs {clause} GROUP BY outcome",
        tuple(params),
    )
    timings = [r["ms"] for r in db.all(
        f"SELECT ms FROM request_logs {clause} AND cached = 0 ORDER BY id DESC LIMIT 2000",
        tuple(params),
    )]
    return {
        "window_seconds": window_seconds,
        "total": total,
        "ok": ok,
        "cached": int(row["cached"] or 0),
        "bytes": int(row["bytes"] or 0),
        "success_rate": ok / total if total else None,
        "avg_ms": round(float(row["avg_ms"] or 0.0), 2),
        "p50_ms": percentile(timings, 0.5),
        "p95_ms": percentile(timings, 0.95),
        "outcomes": {r["outcome"] or "unknown": r["n"] for r in outcomes},
    }


def audit(actor: str, action: str, detail: str = "") -> None:
    db.run("INSERT INTO audit(ts, actor, action, detail) VALUES (?,?,?,?)",
           (time.time(), actor, action, detail))


def sweep() -> None:
    """Apply every retention rule."""
    now = time.time()
    logs = now - settings.log_retention_days * 86400
    jobs = now - settings.job_retention_days * 86400
    db.run("DELETE FROM cache WHERE stale_until < ?", (now,))
    db.run("DELETE FROM request_logs WHERE ts < ?", (logs,))
    db.run("DELETE FROM events WHERE ts < ?", (logs,))
    db.run("DELETE FROM handoffs WHERE created_at < ?", (logs,))
    db.run("DELETE FROM proxy_hosts WHERE updated_at < ?", (logs,))
    db.run("DELETE FROM sessions WHERE expires_at < ?", (now,))
    db.run("DELETE FROM audit WHERE ts < ?", (now - 90 * 86400,))
    finished = "status IN ('completed', 'failed', 'cancelled') AND updated_at < ?"
    db.run(f"DELETE FROM job_items WHERE job_id IN (SELECT id FROM jobs WHERE {finished})", (jobs,))
    db.run(f"DELETE FROM jobs WHERE {finished}", (jobs,))
