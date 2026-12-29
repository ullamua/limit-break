"""FlareSolverr integration: https://github.com/FlareSolverr/FlareSolverr"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from typing import Any
from urllib.parse import unquote, urlsplit

from ..config import settings
from ..plugins import Fetcher, Page, registry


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


def _proxy_option(proxy: str) -> dict:
    parts = urlsplit(proxy)
    option = {"url": f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"}
    if parts.username:
        option["username"] = unquote(parts.username)
        option["password"] = unquote(parts.password or "")
    return option


async def flaresolverr_fetch(url: str, *, method: str, headers: dict, body: bytes | None,
                             cookies: list[dict], proxy: str | None, options: dict) -> Page:
    payload: dict[str, Any] = {
        "cmd": f"request.{method.lower()}",
        "url": url,
        "maxTimeout": settings.flaresolverr_timeout * 1000,
    }
    if method == "POST":
        # FlareSolverr only accepts form encoded bodies.
        payload["postData"] = (body or b"").decode("utf-8")
    if cookies:
        host = urlsplit(url).hostname or ""
        payload["cookies"] = [
            {"name": c["name"], "value": c["value"]} for c in cookies
            if host == c["domain"].lstrip(".") or host.endswith("." + c["domain"].lstrip("."))
        ]
    if proxy:
        payload["proxy"] = _proxy_option(proxy)

    reply = await asyncio.to_thread(_post, payload, settings.flaresolverr_timeout + 10)
    if reply.get("status") != "ok":
        raise RuntimeError(f"flaresolverr error: {reply.get('message')}")

    solution = reply.get("solution", {})
    final = solution.get("url") or url
    jar = [
        {"name": c["name"], "value": c.get("value", ""),
         "domain": (c.get("domain") or urlsplit(final).hostname or "").lower(),
         "path": c.get("path") or "/", "secure": bool(c.get("secure")),
         "expires": c.get("expires") or c.get("expiry")}
        for c in solution.get("cookies") or [] if c.get("name")
    ]
    content = (solution.get("response") or "").encode("utf-8")
    if len(content) > settings.max_response_bytes:
        raise RuntimeError("flaresolverr reply is larger than the response limit")
    return Page(status=int(solution.get("status", 0)), headers=solution.get("headers") or {},
                body=content, url=final, cookies=jar, name="flaresolverr")


registry.add_fetcher(Fetcher(
    name="flaresolverr", fetch=flaresolverr_fetch, available=flaresolverr_available,
    proxy_schemes=("http", "socks4", "socks5"), methods=("GET", "POST"),
    unavailable_reason="set LIMITBREAK_FLARESOLVERR_URL to use FlareSolverr",
))
