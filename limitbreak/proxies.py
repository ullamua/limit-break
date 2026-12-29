"""The proxy pool: who to trust, which one to use, and how each has behaved."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import ipaddress
import json
import logging
import random
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, urlunsplit

from .config import settings, split_list
from .db import db, percentile
from .guard import Unresolvable, is_public_ip, resolve
from .privacy import redact_proxy

log = logging.getLogger("limitbreak.proxies")

SCHEMES = {"http", "https", "socks4", "socks4a", "socks5", "socks5h"}
TIERS = ("user", "managed", "public")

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
    "https://api.ipify.org?format=json",
    "https://httpbin.org/ip",
    "https://ifconfig.me/ip",
    "https://www.cloudflare.com/cdn-cgi/trace",
]


def parse_proxy(line: str, default_scheme: str = "http") -> tuple[str, str | None] | None:
    """Return (url, region). A region can be tagged on the end: http://host:port#de"""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if "://" not in line:
        line = f"{default_scheme}://{line}"
    try:
        parts = urlsplit(line)
        if parts.scheme not in SCHEMES or not parts.hostname or not parts.port:
            return None
    except ValueError:
        return None
    return urlunsplit((parts.scheme, parts.netloc, "", "", "")), parts.fragment.lower() or None


def pin_public_proxy(url: str) -> str | None:
    """Public lists must not be able to point us at our own network.

    Every address has to be public, and the stored entry is the checked address itself,
    so a name cannot later be pointed somewhere else.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
        return url if is_public_ip(host) else None
    except ValueError:
        pass
    if parts.scheme == "https":  # an address would no longer match the certificate
        return None
    try:
        addresses = resolve(host, parts.port or 0)
    except Unresolvable:
        return None
    if not all(is_public_ip(address) for address in addresses):
        return None
    address = f"[{addresses[0]}]" if ":" in addresses[0] else addresses[0]
    userinfo = parts.netloc.rpartition("@")[0]
    netloc = f"{userinfo}@{address}:{parts.port}" if userinfo else f"{address}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, "", "", ""))


def proxy_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:12]


def _is_ip_reply(text: str) -> bool:
    """A working proxy returns our exit address. Anything else was tampered with."""
    text = text.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            text = str(data.get("ip") or data.get("origin") or "").split(",")[0]
        except ValueError:
            return False
    elif "\nip=" in f"\n{text}":
        text = f"\n{text}".split("\nip=", 1)[1].split("\n", 1)[0]
    try:
        ipaddress.ip_address(text.strip())
        return True
    except ValueError:
        return False


class ProxyPool:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Task] = set()
        self._executor: ThreadPoolExecutor | None = None
        self.inflight: dict[str, int] = {}

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_background(self, function, *args, **kwargs):
        # A separate pool, so slow proxy checks never queue user requests.
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=max(1, settings.proxy_health_concurrency),
                thread_name_prefix="proxy-check",
            )
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, functools.partial(function, *args, **kwargs)
        )

    def load_configured(self) -> None:
        for tier, value in (("user", settings.user_proxies), ("managed", settings.managed_proxies)):
            for entry in split_list(value):
                if not self.add(entry, source="environment", tier=tier):
                    log.warning("ignoring an invalid %s proxy entry", tier)

    async def start(self) -> None:
        self.load_configured()
        if settings.enable_free_proxies:
            self._spawn(self._refresh_loop())
        self._spawn(self._health_loop())

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._executor:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def add(self, proxy: str, source: str = "manual", tier: str = "user",
            region: str | None = None) -> bool:
        parsed = parse_proxy(proxy)
        if not parsed or tier not in TIERS:
            return False
        url, tagged = parsed
        if tier == "public":
            url = pin_public_proxy(url)
            if not url:
                return False
        # Your own proxies are usable at once. Public ones must pass a check first.
        db.run(
            "INSERT INTO proxies(url, scheme, source, tier, region, healthy, added_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET tier = excluded.tier, "
            "source = excluded.source, region = excluded.region",
            (url, urlsplit(url).scheme, source, tier, region or tagged,
             int(tier != "public"), time.time()),
        )
        return True

    def remove(self, ident: str) -> int:
        for row in db.all("SELECT url FROM proxies"):
            if ident in (row["url"], proxy_id(row["url"])):
                db.run("DELETE FROM proxy_hosts WHERE url = ?", (row["url"],))
                return db.run("DELETE FROM proxies WHERE url = ?", (row["url"],))
        return 0

    async def _refresh_loop(self) -> None:
        await asyncio.sleep(2)
        while True:
            try:
                await self.refresh_free_proxies()
            except Exception as error:
                log.warning("proxy refresh failed: %s", error)
            await asyncio.sleep(settings.free_proxy_refresh_seconds)

    async def _health_loop(self) -> None:
        while True:
            await asyncio.sleep(min(60, settings.proxy_health_recheck_seconds))
            try:
                await self.healthcheck_batch(limit=settings.proxy_health_batch)
            except Exception as error:
                log.warning("proxy health check failed: %s", error)

    async def refresh_free_proxies(self) -> int:
        from curl_cffi import requests as cc_requests

        if not settings.enable_free_proxies:
            return 0
        before = db.one("SELECT COUNT(*) AS n FROM proxies")["n"]
        for source in FREE_PROXY_SOURCES:
            try:
                response = await self._run_background(
                    cc_requests.get, source, timeout=20, impersonate=settings.default_profile
                )
                if response.status_code != 200:
                    continue
                scheme = "socks5" if "socks5" in source else (
                    "socks4" if "socks4" in source else "http")
                rows = await self._run_background(
                    self._public_rows, response.text[:2_000_000], scheme, source
                )
                db.many(
                    "INSERT INTO proxies(url, scheme, source, tier, healthy, added_at) "
                    "VALUES (?,?,?,'public',0,?) ON CONFLICT(url) DO NOTHING",
                    rows,
                )
            except Exception as error:
                log.debug("source %s failed: %s", source, error)
        added = db.one("SELECT COUNT(*) AS n FROM proxies")["n"] - before
        log.info("free proxy pool refreshed: %d new entries", added)
        self._spawn(self.healthcheck_batch(limit=settings.proxy_health_batch))
        return added

    @staticmethod
    def _public_rows(text: str, scheme: str, source: str) -> list[tuple]:
        rows, lookups, now = [], 0, time.time()
        for line in text.splitlines():
            parsed = parse_proxy(line, scheme)
            if not parsed:
                continue
            host = urlsplit(parsed[0]).hostname or ""
            if any(char.isalpha() for char in host) and ":" not in host:
                lookups += 1
                if lookups > 50:  # public lists are addresses, so names are suspect
                    continue
            url = pin_public_proxy(parsed[0])
            if url:
                rows.append((url, urlsplit(url).scheme, source, now))
        return rows

    async def healthcheck_batch(self, limit: int) -> None:
        cutoff = time.time() - settings.proxy_health_recheck_seconds
        public = "" if settings.enable_free_proxies else "AND tier <> 'public'"
        rows = db.all(
            f"SELECT url FROM proxies WHERE last_check < ? {public} "
            "ORDER BY last_check ASC LIMIT ?",
            (cutoff, limit),
        )
        slots = asyncio.Semaphore(max(1, settings.proxy_health_concurrency))

        async def check(url: str) -> None:
            async with slots:
                await self.healthcheck_one(url)

        await asyncio.gather(*(check(row["url"]) for row in rows), return_exceptions=True)

    async def healthcheck_one(self, url: str) -> dict:
        from curl_cffi import requests as cc_requests

        row = db.one("SELECT tier FROM proxies WHERE url = ?", (url,))
        tier = row["tier"] if row else "user"
        started = time.perf_counter()
        ok, problem = False, None
        try:
            response = await self._run_background(
                cc_requests.get,
                random.choice(HEALTHCHECK_URLS),
                timeout=settings.proxy_health_timeout,
                proxies={"http": url, "https": url},
                impersonate=settings.default_profile,
                verify=settings.verify_tls,
            )
            if response.status_code != 200:
                problem = f"status {response.status_code}"
            elif not _is_ip_reply(response.text[:2000]):
                problem = "altered_content"
            else:
                ok = True
        except Exception as error:
            problem = failure_kind(error)
        latency = (time.perf_counter() - started) * 1000
        quarantine = (time.time() + 86400
                      if tier == "public" and problem in ("tls", "altered_content") else 0)
        db.run(
            "UPDATE proxies SET healthy = ?, last_check = ?, quarantined_until = ?, "
            "tls_failures = tls_failures + ? WHERE url = ?",
            (int(ok), time.time(), quarantine, int(problem == "tls"), url),
        )
        if ok:
            self._add_latency(url, latency)
        return {"proxy": redact_proxy(url), "ok": ok, "problem": problem,
                "latency_ms": round(latency, 1)}

    def _add_latency(self, url: str, latency: float) -> None:
        row = db.one("SELECT latencies FROM proxies WHERE url = ?", (url,))
        if not row:
            return
        values = (json.loads(row["latencies"]) + [round(latency, 1)])[-50:]
        db.run(
            "UPDATE proxies SET latencies = ?, latency_ms = ?, last_ok = ?, "
            "consecutive_failures = 0, cooldown_until = 0 WHERE url = ?",
            (json.dumps(values), percentile(values, 0.5), time.time(), url),
        )

    def _score(self, row: dict, host_ok: int | None, host_fail: int) -> float:
        good = row["success_count"] + row["content_ok"]
        bad = row["failure_count"] + row["content_fail"]
        overall = (good + 1) / (good + bad + 2)
        destination = overall if host_ok is None else (host_ok + 1) / (host_ok + host_fail + 2)
        latencies = json.loads(row["latencies"])
        slow = percentile(latencies, 0.95) or 4000
        speed = 1 / (1 + ((row["latency_ms"] or 4000) + slow) / 4000)
        timeouts = row["timeout_count"] / (row["success_count"] + row["failure_count"] + 1)
        load = 1 - self.inflight.get(row["url"], 0) / max(1, settings.proxy_max_concurrency)
        score = 0.4 * destination + 0.25 * overall + 0.2 * speed + 0.15 * load
        stale = time.time() - row["last_check"] > 3 * settings.proxy_health_recheck_seconds
        return max(0.01, (score - 0.2 * timeouts) * (0.85 if stale else 1))

    def pick(self, host: str = "", exclude: set[str] | None = None, public_ok: bool = True,
             region: str | None = None) -> str | None:
        """The best usable proxy from the most trusted tier that has one."""
        now = time.time()
        public_ok = public_ok and settings.enable_free_proxies
        for tier in TIERS:
            if tier == "public" and not public_ok:
                continue
            params: list = [host, tier, now, now]
            where_region = ""
            if region:
                where_region = "AND p.region = ?"
                params.append(region.lower())
            rows = db.all(
                "SELECT p.*, h.ok AS host_ok, h.fail AS host_fail FROM proxies p "
                "LEFT JOIN proxy_hosts h ON h.url = p.url AND h.host = ? "
                "WHERE p.tier = ? AND p.healthy = 1 AND p.cooldown_until < ? "
                f"AND p.quarantined_until < ? {where_region} "
                "ORDER BY p.consecutive_failures ASC, p.last_ok DESC LIMIT 200",
                tuple(params),
            )
            usable = [
                row for row in rows
                if row["url"] not in (exclude or set())
                and self.inflight.get(row["url"], 0) < settings.proxy_max_concurrency
            ]
            if not usable:
                continue
            ranked = sorted(
                ((self._score(r, r["host_ok"], r["host_fail"] or 0), r["url"]) for r in usable),
                reverse=True,
            )[:8]
            return random.choices([url for _, url in ranked],
                                  weights=[score ** 4 for score, _ in ranked])[0]
        return None

    def usable(self, url: str, public_ok: bool = True) -> bool:
        now = time.time()
        row = db.one(
            "SELECT tier FROM proxies WHERE url = ? AND healthy = 1 AND cooldown_until < ? "
            "AND quarantined_until < ?",
            (url, now, now),
        )
        return bool(row) and (public_ok or row["tier"] != "public")

    @contextlib.contextmanager
    def hold(self, url: str | None):
        if not url:
            yield
            return
        self.inflight[url] = self.inflight.get(url, 0) + 1
        try:
            yield
        finally:
            self.inflight[url] -= 1
            if not self.inflight[url]:
                del self.inflight[url]

    def report(self, url: str, host: str = "", *, transport_ok: bool,
               content_ok: bool | None = None, latency_ms: float | None = None,
               size: int = 0, problem: str | None = None) -> None:
        """Transport health and destination outcome are counted separately."""
        now = time.time()
        row = db.one("SELECT tier, consecutive_failures FROM proxies WHERE url = ?", (url,))
        if not row:
            return
        if transport_ok:
            db.run("UPDATE proxies SET success_count = success_count + 1, "
                   "bytes_total = bytes_total + ? WHERE url = ?", (size, url))
            if latency_ms is not None:
                self._add_latency(url, latency_ms)
        else:
            failures = row["consecutive_failures"] + 1
            cooldown = now + min(3600, 30 * 2 ** min(failures - 1, 7))
            public = row["tier"] == "public"
            db.run(
                "UPDATE proxies SET failure_count = failure_count + 1, "
                "consecutive_failures = ?, cooldown_until = ?, "
                "timeout_count = timeout_count + ?, tls_failures = tls_failures + ?, "
                "quarantined_until = ?, healthy = ? WHERE url = ?",
                (failures, cooldown, int(problem == "timeout"), int(problem == "tls"),
                 now + 86400 if public and problem == "tls" else 0,
                 0 if public and failures >= 4 else 1, url),
            )
        if content_ok is None:
            return
        column = "content_ok" if content_ok else "content_fail"
        db.run(f"UPDATE proxies SET {column} = {column} + 1 WHERE url = ?", (url,))
        if host:
            db.run(
                "INSERT INTO proxy_hosts(url, host, ok, fail, updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(url, host) DO UPDATE SET ok = proxy_hosts.ok + excluded.ok, "
                "fail = proxy_hosts.fail + excluded.fail, updated_at = excluded.updated_at",
                (url, host, int(content_ok), int(not content_ok), now),
            )

    def stats(self) -> dict:
        now = time.time()
        row = db.one(
            "SELECT COUNT(*) AS total, SUM(healthy) AS healthy, "
            "SUM(CASE WHEN cooldown_until > ? THEN 1 ELSE 0 END) AS cooldown, "
            "SUM(CASE WHEN quarantined_until > ? THEN 1 ELSE 0 END) AS quarantined "
            "FROM proxies", (now, now),
        )
        by_scheme = db.all(
            "SELECT scheme, COUNT(*) AS n FROM proxies WHERE healthy = 1 GROUP BY scheme")
        by_tier = db.all("SELECT tier, COUNT(*) AS n FROM proxies GROUP BY tier")
        return {
            "total": row["total"] or 0,
            "healthy": int(row["healthy"] or 0),
            "cooldown": int(row["cooldown"] or 0),
            "quarantined": int(row["quarantined"] or 0),
            "by_scheme": {r["scheme"]: r["n"] for r in by_scheme},
            "by_tier": {r["tier"]: r["n"] for r in by_tier},
        }

    def listing(self, limit: int = 200) -> list[dict]:
        rows = db.all(
            "SELECT * FROM proxies ORDER BY CASE tier WHEN 'user' THEN 0 WHEN 'managed' THEN 1 "
            "ELSE 2 END, healthy DESC, last_ok DESC LIMIT ?", (limit,))
        now = time.time()
        out = []
        for row in rows:
            latencies = json.loads(row["latencies"])
            attempts = row["success_count"] + row["failure_count"]
            content = row["content_ok"] + row["content_fail"]
            out.append({
                "id": proxy_id(row["url"]),
                "proxy": redact_proxy(row["url"]),
                "scheme": row["scheme"],
                "tier": row["tier"],
                "region": row["region"],
                "healthy": bool(row["healthy"]),
                "last_check": row["last_check"] or None,
                "last_success": row["last_ok"] or None,
                "p50_ms": percentile(latencies, 0.5),
                "p95_ms": percentile(latencies, 0.95),
                "transport_success_rate": row["success_count"] / attempts if attempts else None,
                "content_success_rate": row["content_ok"] / content if content else None,
                "timeouts": row["timeout_count"],
                "tls_failures": row["tls_failures"],
                "bytes": row["bytes_total"],
                "in_flight": self.inflight.get(row["url"], 0),
                "cooling_down": row["cooldown_until"] > now,
                "quarantined": row["quarantined_until"] > now,
            })
        return out


def failure_kind(error: Exception) -> str:
    """Sort a curl error into timeout, tls, dns or connect."""
    code = getattr(error, "code", None)
    if code == 28:
        return "timeout"
    if code in (35, 51, 53, 54, 58, 59, 60, 64, 66, 77, 80, 83, 90, 91):
        return "tls"
    if code in (5, 6):
        return "dns"
    return "connect"


pool = ProxyPool()
