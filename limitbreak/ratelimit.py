"""Request budgets and circuit breakers. In memory, or shared through Redis."""

from __future__ import annotations

import asyncio
import logging
import time

from .config import settings
from .db import db

log = logging.getLogger("limitbreak.ratelimit")

# Takes a token and returns how long the caller has to wait for it.
TAKE_TOKEN = """
local rate, burst = tonumber(ARGV[1]), tonumber(ARGV[2])
local clock = redis.call('TIME')
local now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000
local state = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = tonumber(state[1]) or burst
local at = tonumber(state[2]) or now
tokens = math.min(burst, tokens + math.max(0, now - at) * rate) - 1
redis.call('HSET', KEYS[1], 'tokens', tokens, 'at', now)
redis.call('EXPIRE', KEYS[1], math.ceil((burst - tokens) / rate) + 1)
if tokens >= 0 then return '0' end
return tostring(-tokens / rate)
"""


class RateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, float]] = {}
        self._budgets: dict[str, tuple[float, int]] = {}
        self._budgets_at = 0.0
        self._redis = None
        self._loop = None

    def _client(self):
        if not settings.redis_url:
            return None
        loop = asyncio.get_running_loop()
        # Connections belong to the event loop that opened them.
        if self._redis is None or self._loop is not loop:
            self._loop = loop
            from redis.asyncio import Redis

            self._redis = Redis.from_url(settings.redis_url, decode_responses=True,
                                         socket_timeout=2, socket_connect_timeout=2)
        return self._redis

    def budget(self, host: str) -> tuple[float, int]:
        if time.monotonic() - self._budgets_at > 5:
            self._budgets = {row["host"]: (row["rps"], row["burst"])
                             for row in db.all("SELECT host, rps, burst FROM domain_budgets")}
            self._budgets_at = time.monotonic()
        return self._budgets.get(host, (settings.per_host_rps, settings.per_host_burst))

    def reset(self) -> None:
        self._buckets.clear()
        self._budgets_at = 0.0

    def forget_budgets(self) -> None:
        self._budgets_at = 0.0

    async def reserve(self, key: str, rate: float, burst: int) -> float:
        """Take one token. Returns the seconds to wait before using it."""
        if rate <= 0:
            return 0.0
        burst = max(1, burst)
        client = self._client()
        if client is not None:
            try:
                reply = await client.eval(TAKE_TOKEN, 1, f"limitbreak:rate:{key}", rate, burst)
                return float(reply)
            except Exception as error:  # keep serving with local limits if Redis is down
                log.warning("Redis unavailable, limiting locally: %s", type(error).__name__)
        now = time.monotonic()
        tokens, at = self._buckets.get(key, (float(burst), now))
        tokens = min(burst, tokens + (now - at) * rate) - 1
        self._buckets[key] = (tokens, now)
        if len(self._buckets) > 20000:
            self._buckets = {k: v for k, v in self._buckets.items() if now - v[1] < 60}
        return max(0.0, -tokens / rate)

    async def give_back(self, key: str) -> None:
        """Return a token that was reserved but will not be used."""
        client = self._client()
        if client is not None:
            try:
                await client.hincrbyfloat(f"limitbreak:rate:{key}", "tokens", 1)
                return
            except Exception:
                pass
        if key in self._buckets:
            tokens, at = self._buckets[key]
            self._buckets[key] = (tokens + 1, at)

    async def wait_for_host(self, host: str, deadline: float) -> bool:
        """Sleep for this host's turn. False when that would pass the deadline."""
        rate, burst = self.budget(host)
        wait = await self.reserve(f"host:{host}", rate, burst)
        if time.monotonic() + wait >= deadline:
            await self.give_back(f"host:{host}")
            return False
        if wait:
            await asyncio.sleep(wait)
        return True

    async def close(self) -> None:
        if self._redis is not None and self._loop is asyncio.get_running_loop():
            await self._redis.aclose()
        self._redis = None


class CircuitBreaker:
    """Stops one failing host from tying up every worker. Per process."""

    def __init__(self) -> None:
        self._hosts: dict[str, tuple[int, float]] = {}

    def allow(self, host: str) -> bool:
        failures, open_until = self._hosts.get(host, (0, 0.0))
        if failures < settings.breaker_failures or settings.breaker_failures <= 0:
            return True
        now = time.monotonic()
        if now < open_until:
            return False
        # Half open: let one request test the host and hold the rest back.
        self._hosts[host] = (failures, now + settings.breaker_cooldown)
        return True

    def record(self, host: str, ok: bool) -> None:
        if ok:
            self._hosts.pop(host, None)
            return
        failures = self._hosts.get(host, (0, 0.0))[0] + 1
        self._hosts[host] = (failures, time.monotonic() + settings.breaker_cooldown)
        if len(self._hosts) > 10000:
            self._hosts.pop(next(iter(self._hosts)))

    def state(self, host: str) -> dict:
        failures, open_until = self._hosts.get(host, (0, 0.0))
        opened = failures >= settings.breaker_failures > 0 and time.monotonic() < open_until
        return {"state": "open" if opened else "closed", "consecutive_failures": failures}

    def reset(self) -> None:
        self._hosts.clear()


limiter = RateLimiter()
breaker = CircuitBreaker()
