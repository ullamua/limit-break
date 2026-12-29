from __future__ import annotations

import hmac
import math

from fastapi import Header, HTTPException, Request

from ..config import settings
from ..privacy import fingerprint
from ..ratelimit import limiter


def matches(value: str, secret: str) -> bool:
    return hmac.compare_digest(value.encode(), secret.encode())


def bearer(authorization: str | None) -> str | None:
    scheme, _, token = (authorization or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


def caller(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> str:
    """The owner id for this request. Sessions, jobs and logs are scoped to it."""
    keys = settings.api_key_set
    if not keys:
        return fingerprint(None)
    for candidate in (x_api_key, bearer(authorization)):
        if candidate and any(matches(candidate, key) for key in keys):
            return fingerprint(candidate)
    raise HTTPException(status_code=401, detail="invalid or missing API key")


async def within_budget(owner: str, cost: int = 1) -> None:
    rate = settings.per_key_rps
    if rate <= 0:
        return
    for taken in range(cost):
        wait = await limiter.reserve(f"key:{owner}", rate, max(int(rate * 2), cost, 1))
        if wait:
            for _ in range(taken + 1):
                await limiter.give_back(f"key:{owner}")
            raise HTTPException(429, "rate limit for this API key",
                                headers={"Retry-After": str(math.ceil(wait))})


def admin(request: Request, x_admin_key: str | None = Header(default=None)) -> str:
    if not settings.admin_enabled:
        raise HTTPException(403, "admin routes are off: set LIMITBREAK_ADMIN_KEY")
    if not x_admin_key or not matches(x_admin_key, settings.admin_key):
        raise HTTPException(403, "admin key required")
    return f"admin@{request.client.host if request.client else 'unknown'}"
