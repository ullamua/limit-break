"""Smart request engine.

The order of operations for every request:

  1. Cache lookup (GET/HEAD only, opt-in via cache_ttl).
  2. Per-host token bucket (rate limit per upstream host).
  3. Inject session cookies + cached cf_clearance for this host.
  4. Pick a healthy proxy + a random browser fingerprint (curl_cffi).
  5. On retry: drop the bad proxy, try a fresh one + new fingerprint.
  6. On Cloudflare/JS challenge: optionally fall back to FlareSolverr,
     then to a stealth headless browser. Cache the resulting cf_clearance.
  7. Persist any new cookies into the session jar.
  8. Cache successful responses (GET/HEAD) when the caller asked for it.

Everything is wrapped in retries with exponential backoff and jitter.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from typing import Any, Optional
from urllib.parse import urlparse

from .config import settings
from .db import (
    cache_get, cache_set, log_request,
    session_cookies_get, session_cookies_set,
    host_state_get, host_state_set,
)
from .proxies import pool
from .solvers import (
    flaresolverr_available, flaresolverr_fetch,
    browser_solver_available, browser_solver_fetch,
)

log = logging.getLogger("limitbreak.fetcher")


# Browser fingerprints supported by curl_cffi. Rotated at random per attempt.
IMPERSONATE_PROFILES = [
    "chrome131", "chrome124", "chrome120", "chrome116", "chrome110",
    "safari17_0", "safari17_2_ios", "safari15_5",
    "firefox133", "edge101",
]

ACCEPT_LANGUAGES = [
    "en-US,en;q=0.9",
    "en-GB,en;q=0.9",
    "en-US,en;q=0.8,es;q=0.6",
    "en-US,en;q=0.9,fr;q=0.7",
    "en-US,en;q=0.9,de;q=0.7",
    "en-CA,en;q=0.9,fr-CA;q=0.7",
]

CHALLENGE_MARKERS = (
    b"cf-mitigated",
    b"Just a moment...",
    b"challenge-platform",
    b"_cf_chl_opt",
    b"cdn-cgi/challenge-platform",
    b"DDoS-Guard",
    b"ddos-guard",
    b"<title>Attention Required",
    b"please verify you are a human",
    b"Checking your browser before accessing",
    b"window._cf_chl_opt",
)

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}


def _cache_key(method: str, url: str, body: bytes | None) -> str:
    h = hashlib.sha256()
    h.update(method.upper().encode())
    h.update(b"\x00")
    h.update(url.encode())
    if body:
        h.update(b"\x00")
        h.update(body)
    return h.hexdigest()


def _detect_challenge(status: int, content: bytes, headers: dict) -> bool:
    if status in (403, 503, 429, 520, 521, 522, 523, 524, 525, 526, 527):
        snippet = content[:16384] if content else b""
        for m in CHALLENGE_MARKERS:
            if m in snippet:
                return True
        lower_keys = {k.lower(): v for k, v in headers.items()}
        if "cf-mitigated" in lower_keys:
            return True
        server = (lower_keys.get("server") or "").lower()
        if "cloudflare" in server and status in (403, 503):
            # Soft signal; only treat as challenge if body contains anything HTML-ish
            if b"<html" in snippet.lower() or b"<!doctype" in snippet.lower():
                return True
    return False


def _backoff(attempt: int) -> float:
    base = settings.retry_backoff_base * (2 ** (attempt - 1))
    jitter = random.random() * 0.4
    return min(settings.retry_backoff_cap, base + jitter)


def _merge_cookies(into: dict[str, str], cookie_header: str) -> dict[str, str]:
    """Parse a Set-Cookie header (or Cookie string) into ``into``."""
    if not cookie_header:
        return into
    # Use a tiny parser — we just need name=value pairs, attributes are ignored.
    for part in cookie_header.split(","):
        chunk = part.split(";", 1)[0].strip()
        if "=" in chunk:
            name, value = chunk.split("=", 1)
            name = name.strip()
            value = value.strip()
            if name and value and name not in {"path", "domain", "expires",
                                                "max-age", "secure", "httponly",
                                                "samesite"}:
                into[name] = value
    return into


def _cookies_to_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k and v)


def _host_of(url: str) -> str:
    try:
        return urlparse(url).hostname or ""
    except Exception:
        return ""


async def fetch(
    url: str,
    method: str = "GET",
    headers: Optional[dict] = None,
    body: Optional[bytes | str] = None,
    impersonate: Optional[str] = None,
    cache_ttl: int = 0,
    use_proxy: bool = True,
    timeout: Optional[float] = None,
    api_key: Optional[str] = None,
    max_retries: Optional[int] = None,
    session_id: Optional[str] = None,
    enable_solver: bool = True,
    force_solver: Optional[str] = None,  # "flaresolverr" | "browser" | None
) -> dict[str, Any]:
    """Make a request through the smart engine. See module docstring."""
    method = method.upper()
    headers = dict(headers or {})
    timeout = timeout or settings.request_timeout
    max_retries = max_retries if max_retries is not None else settings.max_retries
    host = _host_of(url)

    body_bytes: bytes | None
    if body is None:
        body_bytes = None
    elif isinstance(body, str):
        body_bytes = body.encode()
    else:
        body_bytes = body

    # ---- 1. Cache lookup ----
    ckey = None
    if cache_ttl > 0 and method in {"GET", "HEAD"}:
        ckey = _cache_key(method, url, body_bytes)
        hit = cache_get(ckey)
        if hit:
            log_request(api_key=api_key, method=method, url=url, host=host,
                        status=hit["status"], proxy=None, impersonate=None,
                        solver=None, attempts=0, ms=0, cached=1,
                        bytes=len(hit["body"]), error=None)
            return {**hit, "cached": True, "attempts": 0,
                    "proxy": None, "impersonate": None, "solver": None,
                    "ms": 0.0}

    # ---- 2. Token-bucket rate limit per host ----
    if host:
        await pool.acquire_host_token(host)

    # ---- 3. Inject session cookies + cached cf_clearance ----
    state = host_state_get(host) if host else {}
    session_cookies = session_cookies_get(session_id, host) if session_id else {}
    if state.get("cf_clearance"):
        session_cookies.setdefault("cf_clearance", state["cf_clearance"])
    if session_cookies:
        existing = headers.get("Cookie") or headers.get("cookie") or ""
        merged: dict[str, str] = {}
        for chunk in existing.split(";"):
            if "=" in chunk:
                k, v = chunk.split("=", 1)
                merged[k.strip()] = v.strip()
        merged.update(session_cookies)
        headers["Cookie"] = _cookies_to_header(merged)

    lower = {k.lower() for k in headers.keys()}
    if "accept-language" not in lower:
        headers["Accept-Language"] = random.choice(ACCEPT_LANGUAGES)
    if "accept" not in lower:
        headers["Accept"] = (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,*/*;q=0.8"
        )

    # ---- 4. Force solver if asked ----
    if force_solver == "flaresolverr":
        return await _via_flaresolverr(url, method, headers, body_bytes,
                                        host, host_state_get(host), api_key)
    if force_solver == "browser":
        return await _via_browser(url, headers, host, api_key)

    # ---- 5. Main retry loop with curl_cffi ----
    tried_proxies: set[str] = set()
    last_err: str | None = None
    last_status = 0
    last_headers: dict = {}
    last_body: bytes = b""
    used_proxy: str | None = None
    used_imp: str | None = None
    t_start = time.perf_counter()

    # Lazy import — keeps the module import-safe even if curl_cffi is missing
    # (e.g. tests that exercise the dashboard or extractor).
    from curl_cffi import requests as cc_requests  # type: ignore

    for attempt in range(1, max_retries + 1):
        proxy_url = pool.pick(exclude=tried_proxies) if use_proxy else None
        if use_proxy and not proxy_url and not settings.direct_fallback:
            last_err = "no_proxies_available"
            break
        imp = impersonate or random.choice(IMPERSONATE_PROFILES)

        kwargs: dict[str, Any] = {
            "method": method,
            "url": url,
            "headers": headers,
            "timeout": timeout,
            "impersonate": imp,
            "allow_redirects": settings.follow_redirects,
            "verify": False,
        }
        if proxy_url:
            kwargs["proxies"] = {"http": proxy_url, "https": proxy_url}
        if body_bytes is not None:
            kwargs["data"] = body_bytes

        t0 = time.perf_counter()
        try:
            # When the caller is using a session, route through curl_cffi.Session
            # so cookies are tracked across the entire redirect chain (the
            # stateless `requests.request` helper drops them). The Session
            # object — not the Response — is what holds the final cookie jar.
            session_cookie_jar: dict[str, str] | None = None
            if session_id:
                def _do_session_request() -> tuple[Any, dict[str, str]]:
                    s = cc_requests.Session()
                    try:
                        for ck, cv in session_cookies.items():
                            try:
                                s.cookies.set(ck, cv)
                            except Exception:
                                pass
                        resp = s.request(**kwargs)
                        try:
                            jar = {k: v for k, v in dict(s.cookies).items() if k}
                        except Exception:
                            jar = {}
                        return resp, jar
                    finally:
                        try:
                            s.close()
                        except Exception:
                            pass
                r, session_cookie_jar = await asyncio.to_thread(_do_session_request)
            else:
                r = await asyncio.to_thread(cc_requests.request, **kwargs)
            elapsed = (time.perf_counter() - t0) * 1000
            content = r.content or b""
            resp_headers = {k: v for k, v in r.headers.items()}
            challenge = _detect_challenge(r.status_code, content, resp_headers)

            if proxy_url:
                tried_proxies.add(proxy_url)
                pool.report(
                    proxy_url,
                    ok=(r.status_code < 500 and not challenge),
                    cooldown=60 if challenge else (30 if r.status_code in RETRYABLE_STATUS else 0),
                )

            last_status, last_headers, last_body = r.status_code, resp_headers, content
            used_proxy, used_imp = proxy_url, imp

            # Persist any cookies the upstream sent us, into the session jar.
            # Pull from r.cookies (which captures cookies set across redirects
            # when using a Session) AND from the final Set-Cookie header.
            if session_id:
                new_cookies = dict(session_cookies)
                if session_cookie_jar:
                    new_cookies.update(session_cookie_jar)
                try:
                    for k, v in dict(r.cookies).items():
                        if k:
                            new_cookies[k] = v
                except Exception:
                    pass
                set_cookie = resp_headers.get("set-cookie") or resp_headers.get("Set-Cookie")
                if set_cookie:
                    new_cookies = _merge_cookies(new_cookies, set_cookie)
                if new_cookies != session_cookies:
                    session_cookies_set(session_id, host, new_cookies)
                if "cf_clearance" in new_cookies:
                    host_state_set(host, cf_clearance=new_cookies["cf_clearance"])

            if challenge:
                last_err = f"challenge_detected_status_{r.status_code}"
                # Don't waste more retries — try the solver chain.
                break

            if r.status_code in RETRYABLE_STATUS:
                last_err = f"upstream_status_{r.status_code}"
                await asyncio.sleep(_backoff(attempt))
                continue

            # Success.
            result = {
                "status": r.status_code, "headers": resp_headers, "body": content,
                "cached": False, "attempts": attempt, "proxy": proxy_url,
                "impersonate": imp, "solver": None, "ms": elapsed,
            }
            if ckey and r.status_code == 200:
                cache_set(ckey, r.status_code, resp_headers, content, cache_ttl)
            log_request(api_key=api_key, method=method, url=url, host=host,
                        status=r.status_code, proxy=proxy_url, impersonate=imp,
                        solver=None, attempts=attempt, ms=elapsed,
                        cached=0, bytes=len(content), error=None)
            return result
        except Exception as e:
            elapsed = (time.perf_counter() - t0) * 1000
            last_err = f"{type(e).__name__}: {e}"
            if proxy_url:
                tried_proxies.add(proxy_url)
                pool.report(proxy_url, ok=False, cooldown=120)
            await asyncio.sleep(_backoff(attempt))
            continue

    # ---- 6. Solver fallback ----
    if enable_solver and last_err and "challenge" in last_err:
        if flaresolverr_available():
            try:
                return await _via_flaresolverr(url, method, headers, body_bytes,
                                                host, host_state_get(host), api_key)
            except Exception as e:
                log.info("flaresolverr fallback failed: %s", e)
        if browser_solver_available():
            try:
                return await _via_browser(url, headers, host, api_key)
            except Exception as e:
                log.info("browser solver fallback failed: %s", e)

    # All paths exhausted.
    total_ms = (time.perf_counter() - t_start) * 1000
    log_request(api_key=api_key, method=method, url=url, host=host,
                status=last_status, proxy=used_proxy, impersonate=used_imp,
                solver=None, attempts=max_retries, ms=total_ms,
                cached=0, bytes=len(last_body), error=last_err)
    return {
        "status": last_status, "headers": last_headers, "body": last_body,
        "cached": False, "attempts": max_retries,
        "proxy": used_proxy, "impersonate": used_imp, "solver": None,
        "ms": total_ms, "error": last_err or "exhausted_retries",
    }


async def _via_flaresolverr(url: str, method: str, headers: dict,
                            body_bytes: bytes | None, host: str,
                            state: dict, api_key: Optional[str]) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = await flaresolverr_fetch(url, method=method, headers=headers,
                                    body=body_bytes)
    elapsed = (time.perf_counter() - t0) * 1000
    cookies = res.get("cookies") or {}
    if cookies.get("cf_clearance"):
        host_state_set(host, cf_clearance=cookies["cf_clearance"],
                       user_agent=res.get("user_agent") or "")
    log_request(api_key=api_key, method=method, url=url, host=host,
                status=res["status"], proxy=None, impersonate=None,
                solver="flaresolverr", attempts=1, ms=elapsed,
                cached=0, bytes=len(res["body"]), error=None)
    return {
        "status": res["status"], "headers": res["headers"], "body": res["body"],
        "cached": False, "attempts": 1, "proxy": None, "impersonate": None,
        "solver": "flaresolverr", "ms": elapsed,
    }


async def _via_browser(url: str, headers: dict, host: str,
                       api_key: Optional[str]) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = await browser_solver_fetch(url, headers=headers)
    elapsed = (time.perf_counter() - t0) * 1000
    cookies = res.get("cookies") or {}
    if cookies.get("cf_clearance"):
        host_state_set(host, cf_clearance=cookies["cf_clearance"],
                       user_agent=res.get("user_agent") or "")
    log_request(api_key=api_key, method="GET", url=url, host=host,
                status=res["status"], proxy=None, impersonate=None,
                solver=res.get("solver", "browser"), attempts=1, ms=elapsed,
                cached=0, bytes=len(res["body"]), error=None)
    return {
        "status": res["status"], "headers": res["headers"], "body": res["body"],
        "cached": False, "attempts": 1, "proxy": None, "impersonate": None,
        "solver": res.get("solver", "browser"), "ms": elapsed,
    }
