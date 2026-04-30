from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Optional
from urllib.parse import urlparse

from .config import settings
from .db import get_db, tx

log = logging.getLogger("limitbreak.proxies")


# Curated public sources of free proxies. We never trust them blindly — every
# one has to pass a health check before it joins the rotation.
FREE_PROXY_SOURCES = [
    # ProxyScrape
    "https://api.proxyscrape.com/v2/?request=getproxies&protocol=http&timeout=5000&country=all&ssl=all&anonymity=all",
    "https://api.proxyscrape.com/v2/?request=getproxies&protocol=socks4&timeout=5000",
    "https://api.proxyscrape.com/v2/?request=getproxies&protocol=socks5&timeout=5000",
    # TheSpeedX/PROXY-List
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks4.txt",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt",
    # monosans/proxy-list
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks4.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt",
    # ShiftyTR/Proxy-List
    "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/http.txt",
    "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/socks5.txt",
    # hookzof/socks5_list
    "https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt",
    # jetkai/proxy-list
    "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-http.txt",
    "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-socks5.txt",
    # mmpx12/proxy-list
    "https://raw.githubusercontent.com/mmpx12/proxy-list/master/http.txt",
    "https://raw.githubusercontent.com/mmpx12/proxy-list/master/socks5.txt",
    # proxifly/free-proxy-list (mirrors a lot of others, useful as redundancy)
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/all/data.txt",
]

# Lightweight endpoints we use to verify that a proxy actually forwards traffic.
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
        u = urlparse(line)
        if not u.hostname or not u.port:
            return None
        if u.scheme not in {"http", "https", "socks4", "socks5", "socks5h"}:
            return None
        return line
    except Exception:
        return None


class ProxyPool:
    """Owns the database-backed proxy pool plus its background refresh loop."""

    def __init__(self) -> None:
        self._refresh_task: asyncio.Task | None = None
        self._stopping = False
        # Per-host token buckets used by the picker to throttle aggressive callers.
        self._buckets: dict[str, tuple[float, float]] = {}
        self._buckets_lock = asyncio.Lock()

    async def start(self) -> None:
        self._seed_user_proxies()
        if settings.enable_free_proxies:
            self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def stop(self) -> None:
        self._stopping = True
        if self._refresh_task:
            self._refresh_task.cancel()

    def _seed_user_proxies(self) -> None:
        for p in settings.user_proxy_list:
            n = _normalize(p)
            if not n:
                continue
            scheme = urlparse(n).scheme
            with tx() as c:
                c.execute(
                    "INSERT OR IGNORE INTO proxies(url, scheme, source, healthy, added_at) "
                    "VALUES (?,?,?,1,?)",
                    (n, scheme, "user", time.time()),
                )

    async def _refresh_loop(self) -> None:
        # Small delay so the API can come up first.
        await asyncio.sleep(2)
        while not self._stopping:
            try:
                await self.refresh_free_proxies()
            except Exception as e:  # pragma: no cover - background task
                log.warning("refresh failed: %s", e)
            await asyncio.sleep(settings.free_proxy_refresh_seconds)

    async def refresh_free_proxies(self) -> int:
        # Imported lazily so the module loads even if curl_cffi isn't yet available.
        from curl_cffi import requests as cc_requests  # type: ignore

        added = 0
        for src in FREE_PROXY_SOURCES:
            try:
                r = await asyncio.to_thread(
                    cc_requests.get, src, timeout=20, impersonate="chrome131"
                )
                if r.status_code != 200:
                    continue
                if "socks5" in src:
                    default_scheme = "socks5"
                elif "socks4" in src:
                    default_scheme = "socks4"
                else:
                    default_scheme = "http"
                for line in r.text.splitlines():
                    n = _normalize(line, default_scheme)
                    if not n:
                        continue
                    scheme = urlparse(n).scheme
                    with tx() as c:
                        cur = c.execute(
                            "INSERT OR IGNORE INTO proxies(url, scheme, source, added_at) "
                            "VALUES (?,?,?,?)",
                            (n, scheme, src, time.time()),
                        )
                        added += cur.rowcount
            except Exception as e:
                log.debug("source %s failed: %s", src, e)
        log.info("Refreshed free proxy pool: %d new entries", added)
        # Schedule a health-check pass on freshly-seen and stale entries.
        asyncio.create_task(self._healthcheck_batch(limit=settings.proxy_health_batch))
        return added

    async def _healthcheck_batch(self, limit: int) -> None:
        cutoff = time.time() - settings.proxy_health_recheck_seconds
        rows = get_db().execute(
            "SELECT url FROM proxies WHERE last_check < ? "
            "ORDER BY last_check ASC, RANDOM() LIMIT ?",
            (cutoff, limit),
        ).fetchall()
        sem = asyncio.Semaphore(settings.proxy_health_concurrency)

        async def check(url: str):
            async with sem:
                await self.healthcheck_one(url)

        await asyncio.gather(*(check(r["url"]) for r in rows), return_exceptions=True)

    async def healthcheck_one(self, url: str) -> bool:
        from curl_cffi import requests as cc_requests  # type: ignore

        target = random.choice(HEALTHCHECK_URLS)
        t0 = time.perf_counter()
        ok = False
        try:
            r = await asyncio.to_thread(
                cc_requests.get,
                target,
                timeout=settings.proxy_health_timeout,
                proxies={"http": url, "https": url},
                impersonate="chrome131",
            )
            ok = r.status_code == 200 and len(r.content or b"") > 0
        except Exception:
            ok = False
        latency = (time.perf_counter() - t0) * 1000
        with tx() as c:
            c.execute(
                "UPDATE proxies SET healthy=?, last_check=?, latency_ms=? WHERE url=?",
                (1 if ok else 0, time.time(), latency if ok else None, url),
            )
        return ok

    def pick(self, exclude: set[str] | None = None,
             scheme_pref: str | None = None) -> Optional[str]:
        """Pick a healthy proxy, preferring high success ratio + low latency."""
        exclude = exclude or set()
        now = time.time()
        sql = (
            "SELECT url FROM proxies "
            "WHERE healthy = 1 AND cooldown_until < ? "
        )
        params: list = [now]
        if scheme_pref:
            sql += "AND scheme = ? "
            params.append(scheme_pref)
        sql += (
            "ORDER BY (success_count*1.0 / (success_count+failure_count+1)) DESC, "
            "         COALESCE(latency_ms, 99999) ASC "
            "LIMIT 80"
        )
        rows = get_db().execute(sql, tuple(params)).fetchall()
        candidates = [r["url"] for r in rows if r["url"] not in exclude]
        if not candidates:
            return None
        # Weighted random within the top half so we don't hammer one proxy.
        top = candidates[: max(3, len(candidates) // 2)]
        return random.choice(top)

    def report(self, proxy: str, ok: bool, cooldown: float = 0) -> None:
        col = "success_count" if ok else "failure_count"
        with tx() as c:
            if ok:
                c.execute(
                    f"UPDATE proxies SET {col}={col}+1, cooldown_until=0 WHERE url=?",
                    (proxy,),
                )
            else:
                c.execute(
                    f"UPDATE proxies SET {col}={col}+1, "
                    f"cooldown_until=? WHERE url=?",
                    (time.time() + cooldown if cooldown else 0, proxy),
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

    # ---- Per-host token bucket --------------------------------------------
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
