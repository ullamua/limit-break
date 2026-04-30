"""FlareSolverr integration.

FlareSolverr (https://github.com/FlareSolverr/FlareSolverr) is a free OSS
proxy that uses an undetected headless browser to resolve Cloudflare /
DDoS-Guard challenges and return the resulting cookies + HTML.

When `LIMITBREAK_FLARESOLVERR_URL` is set, limit-break will route challenge
requests there as a fallback. We extract the resulting `cf_clearance` cookie
and reuse it for subsequent direct requests so we don't need to bother
FlareSolverr every time.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from urllib.parse import urlparse

import urllib.request
import urllib.error

from ..config import settings

log = logging.getLogger("limitbreak.solvers.flaresolverr")


def flaresolverr_available() -> bool:
    return bool(settings.flaresolverr_url)


def _post_sync(url: str, payload: dict, timeout: int) -> dict:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


async def flaresolverr_fetch(url: str, method: str = "GET",
                             headers: dict | None = None,
                             body: bytes | None = None,
                             proxy: str | None = None) -> dict[str, Any]:
    """Send a request through FlareSolverr.

    Returns a dict with ``status``, ``headers``, ``body`` (bytes), ``cookies``
    (dict), ``user_agent`` (str). Raises on transport / config errors.
    """
    if not flaresolverr_available():
        raise RuntimeError("flaresolverr_url not configured")

    base = settings.flaresolverr_url.rstrip("/")
    endpoint = base + "/v1"

    cmd = "request.get" if method.upper() == "GET" else "request.post"
    payload: dict[str, Any] = {
        "cmd": cmd,
        "url": url,
        "maxTimeout": settings.flaresolverr_timeout * 1000,
    }
    if proxy:
        payload["proxy"] = {"url": proxy}
    if body and method.upper() != "GET":
        # FlareSolverr only supports application/x-www-form-urlencoded for POST.
        if isinstance(body, (bytes, bytearray)):
            try:
                payload["postData"] = body.decode("utf-8")
            except UnicodeDecodeError:
                raise RuntimeError("FlareSolverr requires UTF-8 POST bodies")
        else:
            payload["postData"] = str(body)

    res = await asyncio.to_thread(
        _post_sync, endpoint, payload, settings.flaresolverr_timeout + 10
    )

    if res.get("status") != "ok":
        raise RuntimeError(f"flaresolverr error: {res.get('message')}")

    sol = res.get("solution", {})
    status = int(sol.get("status", 0))
    cookies_list = sol.get("cookies", []) or []
    cookies = {c.get("name", ""): c.get("value", "") for c in cookies_list if c.get("name")}
    response_headers = sol.get("headers") or {}
    body_text = sol.get("response") or ""
    return {
        "status": status,
        "headers": response_headers,
        "body": body_text.encode("utf-8") if isinstance(body_text, str) else body_text,
        "cookies": cookies,
        "user_agent": sol.get("userAgent", ""),
        "url": sol.get("url", url),
    }


async def ping_flaresolverr() -> bool:
    """Quick reachability check used by the dashboard."""
    if not flaresolverr_available():
        return False
    base = settings.flaresolverr_url.rstrip("/")
    try:
        await asyncio.to_thread(
            urllib.request.urlopen, base, None, 5  # type: ignore[arg-type]
        )
        return True
    except Exception:
        return False
