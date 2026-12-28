"""FlareSolverr integration: https://github.com/FlareSolverr/FlareSolverr"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from typing import Any

from ..config import settings


def flaresolverr_available() -> bool:
    return bool(settings.flaresolverr_url)


def _endpoint() -> str:
    base = settings.flaresolverr_url.rstrip("/")
    return base.removesuffix("/v1") + "/v1"


def _post(payload: dict, timeout: int) -> dict:
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


async def flaresolverr_fetch(url: str, method: str = "GET", headers: dict | None = None,
                             body: bytes | None = None) -> dict[str, Any]:
    method = method.upper()
    if method not in {"GET", "POST"}:
        raise RuntimeError(f"FlareSolverr only supports GET and POST, not {method}")

    payload: dict[str, Any] = {
        "cmd": f"request.{method.lower()}",
        "url": url,
        "maxTimeout": settings.flaresolverr_timeout * 1000,
    }
    if method == "POST":
        # FlareSolverr only accepts form encoded bodies.
        payload["postData"] = (body or b"").decode("utf-8")

    reply = await asyncio.to_thread(_post, payload, settings.flaresolverr_timeout + 10)
    if reply.get("status") != "ok":
        raise RuntimeError(f"flaresolverr error: {reply.get('message')}")

    solution = reply.get("solution", {})
    jar = solution.get("cookies") or []
    cookies = {c["name"]: c.get("value", "") for c in jar if c.get("name")}
    return {
        "status": int(solution.get("status", 0)),
        "headers": solution.get("headers") or {},
        "body": (solution.get("response") or "").encode("utf-8"),
        "cookies": cookies,
        "user_agent": solution.get("userAgent", ""),
        "url": solution.get("url", url),
    }
