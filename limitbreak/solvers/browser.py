"""Headless-browser solver using Patchright (preferred) or Playwright.

Used as a *last-resort* fallback for pages where TLS impersonation alone is
not enough (Cloudflare interactive pages, sites that require JS-rendered HTML,
DDoS-Guard, etc.).

Install one of:
    pip install patchright    # recommended — stealthy Playwright fork
    pip install playwright    # vanilla — easier to detect

Then either ``patchright install chromium`` or ``playwright install chromium``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
from typing import Any

from ..config import settings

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
    "ddg-",                  # DDoS-Guard
    "datadome",
    "px-captcha",
    "perimeterx",
)


def _looks_like_challenge(html: str) -> bool:
    h = html.lower()
    return any(sig in h for sig in _CHALLENGE_SIGNATURES)


async def browser_solver_fetch(url: str, *, headers: dict | None = None,
                               proxy: str | None = None,
                               wait_selector: str | None = None) -> dict[str, Any]:
    """Render ``url`` in a stealthy headless browser and return the result.

    For challenge pages (Cloudflare, DataDome, etc.), we don't return on the
    first DOMContentLoaded — we keep polling the page until either the
    challenge HTML is gone, the URL changes, or we hit the overall timeout.
    """
    import asyncio
    import time

    if not browser_solver_available():
        raise RuntimeError(
            "browser solver not available — install patchright or playwright "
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
                ignore_https_errors=True,
                viewport={"width": 1280, "height": 800},
                locale="en-US",
            )
            if headers:
                await ctx.set_extra_http_headers(
                    {k: v for k, v in headers.items() if k.lower() != "user-agent"}
                )
            page = await ctx.new_page()
            try:
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=nav_timeout_ms
                )
            except Exception as e:
                raise RuntimeError(f"browser navigation failed: {e}") from e

            # Try to settle the network for any JS-driven challenge to run.
            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass

            # Poll for the challenge to clear. Cloudflare interstitials
            # auto-redirect or rewrite the body once the JS check passes.
            deadline = time.monotonic() + (overall_timeout - 5)
            content = ""
            for _ in range(60):
                try:
                    content = await page.content()
                except Exception:
                    content = ""
                if not _looks_like_challenge(content):
                    break
                if time.monotonic() > deadline:
                    break
                # Try clicking through the Turnstile checkbox if it's visible.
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

            # If the URL changed (CF redirected after solve), grab the response
            # status from the final navigation rather than the original.
            final_status = response.status if response else 0
            response_headers = dict(response.headers) if response else {}
            # If we still have a challenge body but a 200 status, surface that
            # honestly so the caller can decide.
            still_challenged = _looks_like_challenge(content)
            if still_challenged and final_status == 200:
                final_status = 403
            elif not still_challenged and final_status in (403, 503):
                final_status = 200

            await ctx.close()
            return {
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
