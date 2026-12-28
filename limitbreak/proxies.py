from __future__ import annotations

import asyncio
import functools
import logging
import random
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from urllib.parse import urlparse

from .config import settings
from .db import get_db, tx
from .guard import is_public_ip

log = logging.getLogger("limitbreak.proxies")


# Public lists. An entry is only used after it passes a health check.
FREE_PROXY_SOURCES = [
    "https://api.proxyscrape.com/v2/?request=getproxies&protocol=http&timeout=5000&country=all&ssl=all&anonymity=all",
    "https://api.proxyscrape.com/v2/?request=getproxies&protocol=socks4&timeout=5000",
    "https://api.proxyscrape.com/v2/?request=getproxies&protocol=socks5&timeout=5000",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks4.txt",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks4.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt",
    "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/http.txt",
    "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/socks5.txt",
    "https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt",
    "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-http.txt",
    "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-socks5.txt",
    "https://raw.githubusercontent.com/mmpx12/proxy-list/master/http.txt",
    "https://raw.githubusercontent.com/mmpx12/proxy-list/master/socks5.txt",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/all/data.txt",
]

HEALTHCHECK_URLS = [
    "https://httpbin.org/ip",
    "https://api.ipify.org?format=json",
    "https://ifconfig.me/ip",
    "https://www.cloudflare.com/cdn-cgi/trace",
]


def _normalize(line: str, default_scheme: str = "http") -> Optional[str]:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if "://" not in line:
        line = f"{default_scheme}://{line}"
    try:
        parsed = urlparse(line)
        if not parsed.hostname or not parsed.port:
            return None
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https", "socks4", "socks5", "socks5h"}:
        return None
    return line


def _is_public_proxy(url: str) -> bool:
    """Public lists must not be able to point us at our own network."""
    host = urlparse(url).hostname or ""
    try:
        return is_public_ip(host)
    except ValueError:
        return host != "localhost"


class ProxyPool:
    """The database-backed proxy pool and its background refresh loop."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task] = set()
        self._buckets: dict[str, tuple[float, float]] = {}
        self._buckets_lock = asyncio.Lock()
        self._executor: ThreadPoolExecutor | None = None

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_background(self, function, *args, **kwargs):
        # A separate pool, so slow proxy checks never queue user requests.
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=settings.proxy_health_concurrency,
                thread_name_prefix="proxy-check",
            )
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, functools.partial(function, *args, **kwargs)
        )

    async def start(self) -> None:
        for proxy in settings.user_proxy_list:
            if not self.add(proxy, source="user"):
                log.warning("ignoring invalid entry in LIMITBREAK_USER_PROXIES")
        if settings.enable_free_proxies:
            self._spawn(self._refresh_loop())

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._executor:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def add(self, proxy: str, source: str = "manual") -> bool:
        url = _normalize(proxy)
        if not url:
            return False
        with tx() as db:
            db.execute(
                "INSERT OR IGNORE INTO proxies(url, scheme, source, healthy, added_at) "
                "VALUES (?,?,?,1,?)",
                (url, urlparse(url).scheme, source, time.time()),
            )
        return True

    async def _refresh_loop(self) -> None:
        await asyncio.sleep(2)
        while True:
            try:
                await self.refresh_free_proxies()
            except Exception as error:
                log.warning("proxy refresh failed: %s", error)
            await asyncio.sleep(settings.free_proxy_refresh_seconds)

    async def refresh_free_proxies(self) -> int:
        from curl_cffi import requests as cc_requests

        added = 0
        for source in FREE_PROXY_SOURCES:
            try:
                response = await self._run_background(
                    cc_requests.get, source, timeout=20, impersonate="chrome131"
                )
                if response.status_code != 200:
                    continue
                scheme = "socks5" if "socks5" in source else (
                    "socks4" if "socks4" in source else "http")
                now = time.time()
                rows = []
                for line in response.text.splitlines():
                    url = _normalize(line, scheme)
                    if url and _is_public_proxy(url):
                        rows.append((url, urlparse(url).scheme, source, now))
                with tx() as db:
                    before = db.total_changes
                    db.executemany(
                        "INSERT OR IGNORE INTO proxies(url, scheme, source, added_at) "
                        "VALUES (?,?,?,?)",
                        rows,
                    )
                    added += db.total_changes - before
            except Exception as error:
                log.debug("source %s failed: %s", source, error)
        log.info("free proxy pool refreshed: %d new entries", added)
        self._spawn(self.healthcheck_batch(limit=settings.proxy_health_batch))
        return added

    async def healthcheck_batch(self, limit: int) -> None:
        cutoff = time.time() - settings.proxy_health_recheck_seconds
        rows = get_db().execute(
            "SELECT url FROM proxies WHERE last_check < ? "
            "ORDER BY last_check ASC, RANDOM() LIMIT ?",
            (cutoff, limit),
        ).fetchall()
        slots = asyncio.Semaphore(settings.proxy_health_concurrency)

        async def check(url: str) -> None:
            async with slots:
                await self.healthcheck_one(url)

        await asyncio.gather(*(check(row["url"]) for row in rows), return_exceptions=True)

    async def healthcheck_one(self, url: str) -> bool:
        from curl_cffi import requests as cc_requests

        started = time.perf_counter()
        try:
            response = await self._run_background(
                cc_requests.get,
                random.choice(HEALTHCHECK_URLS),
                timeout=settings.proxy_health_timeout,
                proxies={"http": url, "https": url},
                impersonate="chrome131",
                verify=settings.verify_tls,
            )
            ok = response.status_code == 200 and bool(response.content)
        except Exception:
            ok = False
        latency = (time.perf_counter() - started) * 1000
        with tx() as db:
            db.execute(
                "UPDATE proxies SET healthy=?, last_check=?, latency_ms=? WHERE url=?",
                (int(ok), time.time(), latency if ok else None, url),
            )
        return ok

    def pick(self, exclude: set[str] | None = None) -> Optional[str]:
        """Pick a healthy proxy, preferring high success ratio and low latency."""
        rows = get_db().execute(
            "SELECT url FROM proxies WHERE healthy = 1 AND cooldown_until < ? "
            "ORDER BY (success_count * 1.0 / (success_count + failure_count + 1)) DESC, "
            "COALESCE(latency_ms, 99999) ASC LIMIT 80",
            (time.time(),),
        ).fetchall()
        candidates = [row["url"] for row in rows if row["url"] not in (exclude or set())]
        if not candidates:
            return None
        return random.choice(candidates[: max(3, len(candidates) // 2)])

    def report(self, proxy: str, ok: bool, cooldown: float = 0) -> None:
        column = "success_count" if ok else "failure_count"
        until = 0 if ok or not cooldown else time.time() + cooldown
        with tx() as db:
            db.execute(
                f"UPDATE proxies SET {column} = {column} + 1, cooldown_until = ? WHERE url = ?",
                (until, proxy),
            )

    def stats(self) -> dict:
        c = get_db()
        total = c.execute("SELECT COUNT(*) AS n FROM proxies").fetchone()["n"]
        healthy = c.execute(
            "SELECT COUNT(*) AS n FROM proxies WHERE healthy=1"
        ).fetchone()["n"]
        cooldown = c.execute(
            "SELECT COUNT(*) AS n FROM proxies WHERE cooldown_until > ?",
            (time.time(),),
        ).fetchone()["n"]
        by_scheme = c.execute(
            "SELECT scheme, COUNT(*) AS n FROM proxies WHERE healthy=1 GROUP BY scheme"
        ).fetchall()
        return {
            "total": total,
            "healthy": healthy,
            "cooldown": cooldown,
            "by_scheme": {r["scheme"]: r["n"] for r in by_scheme},
        }

    async def acquire_host_token(self, host: str) -> None:
        """Sleep just long enough to respect the configured per-host RPS budget."""
        cap = float(settings.per_host_burst)
        rate = float(settings.per_host_rps)
        if rate <= 0:
            return
        async with self._buckets_lock:
            now = time.monotonic()
            tokens, last = self._buckets.get(host, (cap, now))
            tokens = min(cap, tokens + (now - last) * rate)
            wait = 0.0
            if tokens < 1.0:
                wait = (1.0 - tokens) / rate
                tokens = 0.0
            else:
                tokens -= 1.0
            self._buckets[host] = (tokens, now + wait)
        if wait > 0:
            await asyncio.sleep(wait)


pool = ProxyPool()
