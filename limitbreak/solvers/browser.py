"""Headless browser rendering with Patchright or Playwright.

    pip install patchright && patchright install chromium
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import time
from typing import Any

from ..config import settings
from ..guard import BlockedTarget, check_target

log = logging.getLogger("limitbreak.solvers.browser")


def _has(pkg: str) -> bool:
    return importlib.util.find_spec(pkg) is not None


def browser_solver_available() -> bool:
    if not settings.enable_browser_solver:
        return False
    return _has("patchright") or _has("playwright")


_CHALLENGE_SIGNATURES = (
    "just a moment",
    "checking your browser",
    "enable javascript and cookies",
    "cf-challenge-running",
    "cf_chl_opt",
    "_cf_chl_",
    "ddos-guard/js-challenge",
    "geo.captcha-delivery.com",
    "px-captcha",
)


def _looks_like_challenge(html: str) -> bool:
    h = html.lower()
    return any(sig in h for sig in _CHALLENGE_SIGNATURES)


async def browser_solver_fetch(url: str, *, headers: dict | None = None,
                               proxy: str | None = None,
                               wait_selector: str | None = None) -> dict[str, Any]:
    """Render ``url`` in a headless browser, waiting for any challenge page to clear."""
    if not browser_solver_available():
        raise RuntimeError(
            "browser solver not available: install patchright or playwright "
            "and set LIMITBREAK_ENABLE_BROWSER_SOLVER=true"
        )

    if _has("patchright"):
        from patchright.async_api import async_playwright  # type: ignore
        flavor = "patchright"
    else:
        from playwright.async_api import async_playwright  # type: ignore
        flavor = "playwright"

    launch_kwargs: dict[str, Any] = {"headless": settings.browser_solver_headless}
    if proxy:
        launch_kwargs["proxy"] = {"server": proxy}

    overall_timeout = settings.browser_solver_timeout
    nav_timeout_ms = min(overall_timeout, 30) * 1000

    async with async_playwright() as p:
        browser = await p.chromium.launch(**launch_kwargs)
        try:
            ctx = await browser.new_context(
                user_agent=(headers or {}).get(
                    "User-Agent",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                ),
                ignore_https_errors=not settings.verify_tls,
                viewport={"width": 1280, "height": 800},
                locale="en-US",
            )
            if headers:
                await ctx.set_extra_http_headers(
                    {k: v for k, v in headers.items() if k.lower() != "user-agent"}
                )

            async def guard_request(route):
                target = route.request.url
                if target.startswith(("http:", "https:")):
                    try:
                        await asyncio.to_thread(check_target, target)
                    except BlockedTarget:
                        await route.abort()
                        return
                await route.continue_()

            await ctx.route("**/*", guard_request)
            page = await ctx.new_page()
            try:
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=nav_timeout_ms
                )
            except Exception as e:
                raise RuntimeError(f"browser navigation failed: {e}") from e

            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass

            deadline = time.monotonic() + (overall_timeout - 5)
            content = ""
            was_challenged = False
            for _ in range(60):
                try:
                    content = await page.content()
                except Exception:
                    content = ""
                if not _looks_like_challenge(content):
                    break
                was_challenged = True
                if time.monotonic() > deadline:
                    break
                try:
                    frame = page.frame_locator(
                        "iframe[src*='challenges.cloudflare'], iframe[src*='turnstile']"
                    )
                    box = frame.locator("input[type=checkbox]").first
                    if await box.is_visible(timeout=500):
                        await box.click(timeout=2000)
                except Exception:
                    pass
                await asyncio.sleep(1.0)

            if wait_selector:
                try:
                    await page.wait_for_selector(wait_selector, timeout=10000)
                    content = await page.content()
                except Exception:
                    pass

            cookies_list = await ctx.cookies()
            ua = await page.evaluate("() => navigator.userAgent")

            final_status = response.status if response else 0
            response_headers = dict(response.headers) if response else {}
            # A page still showing a challenge must not be reported as a success.
            still_challenged = _looks_like_challenge(content)
            if still_challenged and final_status == 200:
                final_status = 403
            elif was_challenged and not still_challenged and final_status in (403, 503):
                final_status = 200

            final_url = page.url
            await ctx.close()
            return {
                "url": final_url,
                "status": final_status,
                "headers": response_headers,
                "body": content.encode("utf-8"),
                "cookies": {c["name"]: c["value"] for c in cookies_list},
                "user_agent": ua,
                "solver": flavor,
                "challenge_solved": not still_challenged,
            }
        finally:
            await browser.close()
