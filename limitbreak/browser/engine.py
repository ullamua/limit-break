"""Shared Chromium with isolated, short lived contexts and hard limits."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import logging
import time
from pathlib import Path
from typing import Any

from ..config import settings
from ..guard import check_target
from .egress import EgressProxy, chromium_args, upstream_for

log = logging.getLogger("limitbreak.browser")

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

CHALLENGE_SIGNATURES = (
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


def installed() -> str | None:
    for name in ("patchright", "playwright"):
        if importlib.util.find_spec(name) is not None:
            return name
    return None


def looks_like_challenge(html: str, status: int = 0) -> bool:
    lowered = html.lower()
    # A delivered page may simply mention these words, so 200 needs a technical marker.
    signatures = CHALLENGE_SIGNATURES[3:] if status == 200 else CHALLENGE_SIGNATURES
    return any(signature in lowered for signature in signatures)


def _launcher():
    flavor = installed()
    if flavor == "patchright":
        from patchright.async_api import async_playwright
    else:
        from playwright.async_api import async_playwright
    return flavor, async_playwright


# The page has a CAPTCHA widget that nobody has completed yet.
UNANSWERED = """() => {
    const fields = [...document.querySelectorAll(
        '[name=cf-turnstile-response], [name=g-recaptcha-response], [name=h-captcha-response]')];
    return fields.length > 0 && !fields.some((field) => field.value);
}"""


async def _wait_for_person(page, last: list, timeout: float) -> tuple[str, bool]:
    """Watch until the check is completed, the window is closed or time runs out.

    Returns the last page content and whether the check was completed.
    """
    deadline, content, passed = time.monotonic() + timeout, "", False
    while not page.is_closed():
        try:
            content = await page.content()
            status = last[-1].status if last else 0
            passed = (not looks_like_challenge(content, status)
                      and not await page.evaluate(UNANSWERED))
        except Exception:
            pass  # the page is reloading or was just closed
        if (passed and not settings.handoff_keep_open) or time.monotonic() > deadline:
            break
        await asyncio.sleep(1.0)
    return content, passed


def _to_browser_cookie(cookie: dict) -> dict:
    out = {key: cookie[key] for key in ("name", "value", "domain", "path", "secure")}
    if cookie.get("expires"):
        out["expires"] = cookie["expires"]
    return out


class BrowserEngine:
    def __init__(self, for_person: bool = False) -> None:
        self.for_person = for_person
        self._playwright = None
        self._browser = None
        self._flavor = ""
        self._served = 0
        self._active = 0
        self._lock: asyncio.Lock | None = None
        self._slots: asyncio.Semaphore | None = None

    async def _ensure(self):
        async with self._lock:
            worn_out = self._served >= settings.browser_recycle_after and self._active == 0
            if self._browser and (worn_out or not self._browser.is_connected()):
                await self._shutdown()
            if self._browser is None:
                self._flavor, start = _launcher()
                self._playwright = await start().start()
                # A placeholder proxy is required before contexts may set their own.
                self._browser = await self._playwright.chromium.launch(
                    headless=settings.browser_solver_headless and not self.for_person,
                    args=chromium_args(),
                    proxy={"server": "http://per-context"},
                    executable_path=settings.browser_executable or None,
                )
                self._served = 0
            self._served += 1
            self._active += 1
            return self._browser

    async def _shutdown(self) -> None:
        for close in (getattr(self._browser, "close", None),
                      getattr(self._playwright, "stop", None)):
            if close:
                try:
                    await close()
                except Exception:
                    pass
        self._browser = self._playwright = None

    async def close(self) -> None:
        if self._lock:
            async with self._lock:
                await self._shutdown()
        # Locks belong to the event loop they were made on.
        self._lock = self._slots = None

    async def render(self, url: str, headers: dict, cookies: list[dict], proxy: str | None,
                     options: dict) -> dict:
        if installed() is None:
            raise RuntimeError("install patchright or playwright to render pages")
        if self._lock is None:
            self._lock = asyncio.Lock()
            # A person can only work in one window at a time.
            pages = 1 if self.for_person else max(1, settings.browser_max_pages)
            self._slots = asyncio.Semaphore(pages)
        await asyncio.to_thread(check_target, url)
        upstream = upstream_for(proxy)
        budget = settings.browser_solver_timeout
        if self.for_person:
            budget = 45 + settings.handoff_timeout
        async with self._slots:
            async with EgressProxy(upstream) as egress:
                browser = await self._ensure()
                try:
                    return await asyncio.wait_for(
                        self._load(browser, egress, url, headers, cookies, options),
                        budget + 10,
                    )
                except asyncio.TimeoutError as error:
                    raise RuntimeError("browser time budget exceeded") from error
                finally:
                    self._active -= 1

    async def _load(self, browser, egress: EgressProxy, url: str, headers: dict,
                    cookies: list[dict], options: dict) -> dict:
        lowered = {k.lower(): v for k, v in headers.items()}
        context_options: dict[str, Any] = {
            "proxy": {"server": egress.url, "bypass": "<-loopback>"},
            "ignore_https_errors": not settings.verify_tls,
            "viewport": options.get("viewport") or {"width": 1280, "height": 800},
            "locale": options.get("locale") or "en-US",
            "accept_downloads": bool(options.get("downloads")),
            "service_workers": "block",
        }
        # A window in front of a person is this browser and says so.
        if "user-agent" in lowered or not self.for_person:
            context_options["user_agent"] = lowered.get("user-agent", USER_AGENT)
        if self.for_person:
            context_options["viewport"] = None
            del context_options["locale"]
        if options.get("timezone"):
            context_options["timezone_id"] = options["timezone"]
        context = await browser.new_context(**context_options)
        console: list[dict] = []
        failed: list[dict] = []
        downloads: list = []
        try:
            extra = {k: v for k, v in headers.items() if k.lower() not in ("user-agent", "cookie")}
            if extra:
                await context.set_extra_http_headers(extra)
            if cookies:
                await context.add_cookies([_to_browser_cookie(c) for c in cookies])

            async def web_only(route):
                if route.request.url.startswith(("http:", "https:", "data:", "blob:", "about:")):
                    await route.continue_()
                else:
                    await route.abort()

            await context.route("**/*", web_only)
            page = await context.new_page()
            page.on("console", lambda m: len(console) < 50 and m.type in ("error", "warning")
                    and console.append({"type": m.type, "text": m.text[:300]}))
            page.on("requestfailed", lambda r: len(failed) < 50 and failed.append(
                {"url": r.url.split("?", 1)[0][:300], "error": r.failure or ""}))
            page.on("download", downloads.append)
            navigations: list = []
            page.on("response", lambda r: r.request.is_navigation_request()
                    and r.frame == page.main_frame and navigations.append(r))

            budget = settings.browser_solver_timeout
            deadline = time.monotonic() + budget
            response = None
            try:
                response = await page.goto(url, wait_until="domcontentloaded",
                                           timeout=min(budget, 30) * 1000)
            except Exception as error:
                if not (options.get("downloads") and "download" in str(error).lower()):
                    reason = str(error).strip().split("\n", 1)[0]
                    raise RuntimeError(f"browser navigation failed: {reason}") from error
            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass

            content, challenged, answered = "", False, False
            if self.for_person:
                content, answered = await _wait_for_person(page, navigations,
                                                           settings.handoff_timeout)
                response = navigations[-1] if navigations else response
            while not self.for_person:
                try:
                    content = await page.content()
                except Exception:
                    content = ""
                if not looks_like_challenge(content, response.status if response else 0):
                    break
                # Checks that run on their own may finish. Ones needing a click are
                # reported so a person can decide what to do.
                challenged = True
                if time.monotonic() > deadline - min(budget / 2, 8):
                    break
                await asyncio.sleep(1.0)

            if options.get("wait_selector") and not page.is_closed():
                try:
                    await page.wait_for_selector(options["wait_selector"], timeout=10000)
                    content = await page.content()
                except Exception:
                    console.append({"type": "warning", "text": "wait_selector never appeared"})

            status = response.status if response else (200 if downloads else 0)
            still = looks_like_challenge(content, 200 if challenged else status)
            if still and status == 200:
                status = 403
            elif challenged and not still and status in (403, 503):
                status = 200
            body = content.encode()
            if len(body) > settings.max_response_bytes:
                raise RuntimeError("rendered page is larger than the response limit")

            extras: dict[str, Any] = {"console": console, "failed_requests": failed,
                                      "blocked_requests": egress.blocked[:50]}
            if self.for_person:
                extras["answered"] = answered
            if options.get("screenshot") and not page.is_closed():
                shot = await page.screenshot(full_page=bool(options.get("full_page")))
                if len(shot) <= settings.browser_max_download_bytes:
                    extras["screenshot"] = base64.b64encode(shot).decode()
            if downloads:
                extras["downloads"] = [await self._download(item) for item in downloads[:5]]

            held = [
                {"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c["path"],
                 "secure": c["secure"], "expires": c["expires"] if c["expires"] > 0 else None}
                for c in await context.cookies()
            ]
            return {
                "status": status,
                "headers": dict(response.headers) if response else {},
                "body": body,
                "url": page.url,
                "cookies": held,
                "extras": extras,
                "name": self._flavor,
            }
        finally:
            await context.close()

    async def _download(self, item) -> dict:
        info = {"name": item.suggested_filename, "url": item.url.split("?", 1)[0]}
        try:
            path = Path(await item.path())
            size = path.stat().st_size
            if size > settings.browser_max_download_bytes:
                return {**info, "size": size, "error": "larger than the download limit"}
            return {**info, "size": size, "data": base64.b64encode(path.read_bytes()).decode()}
        except Exception as error:
            return {**info, "error": str(error)[:200]}


engine = BrowserEngine()
window = BrowserEngine(for_person=True)
