"""Rendering, headless or in a window for a person, here or through a separate worker."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from ..config import settings
from ..plugins import Fetcher, Page, registry
from .engine import engine, installed, window

log = logging.getLogger("limitbreak.browser")


def available() -> bool:
    if settings.browser_worker_url:
        return True
    return settings.enable_browser_solver and installed() is not None


def has_display() -> bool:
    if sys.platform in ("darwin", "win32"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def window_available() -> bool:
    return settings.handoff_window and installed() is not None and has_display()


def _notify(host: str) -> None:
    log.warning("%s is asking for a person, opening a window", host)
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "limit-break", f"{host} wants you to pass a check"],
                       check=False, timeout=5)


def _call_worker(payload: dict) -> dict:
    request = urllib.request.Request(
        settings.browser_worker_url.rstrip("/") + "/render",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {settings.browser_worker_token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.browser_solver_timeout + 30) as reply:
            return json.loads(reply.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"browser worker answered {error.code}: {detail}") from error


async def render(url: str, *, headers: dict | None = None, cookies: list[dict] | None = None,
                 proxy: str | None = None, options: dict | None = None) -> Page:
    job = {"url": url, "headers": headers or {}, "cookies": cookies or [], "proxy": proxy,
           "options": options or {}}
    if not settings.browser_worker_url:
        return Page(**await engine.render(**job))
    data = await asyncio.to_thread(_call_worker, job)
    data["body"] = base64.b64decode(data["body"])
    return Page(**data)


async def fetch_page(url: str, *, method: str, headers: dict, body: bytes | None,
                     cookies: list[dict], proxy: str | None, options: dict) -> Page:
    return await render(url, headers=headers, cookies=cookies, proxy=proxy, options=options)


async def fetch_with_person(url: str, *, method: str, headers: dict, body: bytes | None,
                            cookies: list[dict], proxy: str | None, options: dict) -> Page:
    await asyncio.to_thread(_notify, urlsplit(url).hostname or url)
    result = await window.render(url=url, headers={}, cookies=cookies, proxy=proxy, options={})
    return Page(**{**result, "name": "window"})


registry.add_fetcher(Fetcher(
    name="browser", fetch=fetch_page, available=available, proxy_schemes=("http",),
    unavailable_reason="browser solver is off: install patchright and set "
                       "LIMITBREAK_ENABLE_BROWSER_SOLVER=true, or set "
                       "LIMITBREAK_BROWSER_WORKER_URL",
))

registry.add_fetcher(Fetcher(
    name="window", fetch=fetch_with_person, available=window_available, proxy_schemes=("http",),
    needs_person=True,
    unavailable_reason="a window needs a desktop session, patchright or playwright, and "
                       "LIMITBREAK_HANDOFF_WINDOW=true",
))
