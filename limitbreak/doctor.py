"""limitbreak doctor: say what works and what does not."""

from __future__ import annotations

import asyncio
import shutil

from .browser import window_available
from .browser.engine import engine, installed
from .config import settings
from .db import db
from .guard import resolve
from .privacy import cipher, redact_text
from .proxies import pool
from .solvers.flaresolverr import flaresolverr_available


class Report:
    def __init__(self) -> None:
        self.failed = False

    def line(self, state: str, name: str, detail: str = "") -> None:
        self.failed |= state == "FAIL"
        print(f"{state:5} {name:14} {redact_text(detail) or ''}")

    def check(self, name: str, action, *, optional: bool = False) -> None:
        try:
            self.line("ok", name, action() or "")
        except Exception as error:
            summary = str(error).strip().split("\n", 1)[0][:200]
            self.line("warn" if optional else "FAIL", name, summary)


def _database() -> str:
    db.init()
    db.run("INSERT INTO meta(name, value) VALUES ('doctor', 'ok') "
           "ON CONFLICT(name) DO UPDATE SET value = 'ok'")
    return db.kind if db.kind == "postgres" else f"sqlite at {settings.db_path}"


def _tls() -> str:
    from curl_cffi import requests as cc_requests

    reply = cc_requests.get("https://example.com", impersonate=settings.default_profile,
                            timeout=15, verify=settings.verify_tls)
    return f"status {reply.status_code} with profile {settings.default_profile}"


def _browser() -> str:
    async def start():
        engine._lock = asyncio.Lock()
        await engine._ensure()
        await engine.close()

    asyncio.run(start())
    return f"{installed()} can start Chromium"


def _redis() -> str:
    from redis import Redis

    Redis.from_url(settings.redis_url, socket_timeout=3).ping()
    return "reachable"


def _flaresolverr() -> str:
    import urllib.request

    with urllib.request.urlopen(settings.flaresolverr_url, timeout=10) as reply:
        return f"status {reply.status}"


def run(offline: bool = False) -> int:
    report = Report()
    problem = settings.startup_problem(settings.host)
    report.line("FAIL" if problem else "ok", "access",
                problem or (f"{len(settings.api_key_set)} API keys, admin routes "
                            f"{'on' if settings.admin_enabled else 'off'}"))
    report.check("database", _database)
    report.check("encryption", lambda: cipher() and "secret key loaded")
    for name, value in (("verify_tls", not settings.verify_tls),
                        ("private", settings.allow_private_targets),
                        ("debug_urls", settings.debug_log_urls)):
        if value:
            report.line("warn", name, "a safety default has been turned off")
    if not offline:
        report.check("dns", lambda: f"example.com -> {resolve('example.com', 443)[0]}")
        report.check("tls", _tls)
    if settings.redis_url:
        report.check("redis", _redis)
    if settings.browser_worker_url or settings.enable_browser_solver:
        if settings.browser_worker_url:
            report.line("ok", "browser", "using a separate worker")
        else:
            report.check("browser", _browser)
    else:
        report.line("ok", "browser", "off")
    if settings.handoff_window:
        report.line("ok" if window_available() else "warn", "window",
                    "opens when a site asks for a person" if window_available()
                    else "needs a desktop session and patchright or playwright")
    if flaresolverr_available():
        report.check("flaresolverr", _flaresolverr, optional=True)

    pool.load_configured()
    stats = pool.stats()
    report.line("ok", "proxies", f"{stats['total']} known, {stats['healthy']} healthy")
    if not offline:
        rows = db.all("SELECT url FROM proxies WHERE tier <> 'public' LIMIT 5")

        async def test():
            return await asyncio.gather(*(pool.healthcheck_one(r["url"]) for r in rows))

        for result in asyncio.run(test()) if rows else []:
            report.line("ok" if result["ok"] else "warn", "proxy",
                        f"{result['proxy']} {result['problem'] or ''}")

    for enabled, tool in ((settings.enable_ocr, "tesseract"),
                          (settings.enable_transcription, "ffprobe")):
        if enabled:
            report.line("ok" if shutil.which(tool) else "warn", tool,
                        shutil.which(tool) or "not installed")
    return 1 if report.failed else 0
