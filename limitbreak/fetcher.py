"""The request engine: cache, rate limit, proxy rotation, retries and fallbacks."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import random
import time
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit

from .blocks import identify_protection
from .config import settings
from .db import (
    cache_get,
    cache_set,
    host_state_get,
    host_state_set,
    log_request,
    session_cookies_get,
    session_cookies_set,
)
from .guard import BlockedTarget, check_target, redact_proxy, tidy_url
from .proxies import pool
from .solvers import (
    browser_solver_available,
    browser_solver_fetch,
    flaresolverr_available,
    flaresolverr_fetch,
)

log = logging.getLogger("limitbreak.fetcher")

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
    b"DDoS-Guard",
    b"ddos-guard",
    b"<title>Attention Required",
    b"please verify you are a human",
    b"Checking your browser before accessing",
)

CHALLENGE_STATUS = {403, 429, 503, 520, 521, 522, 523, 524, 525, 526, 527}
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
REDIRECT_STATUS = {301, 302, 303, 307, 308}
IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}
# curl errors raised before the request leaves us, so retrying a POST is safe
NOT_SENT_CURL_CODES = {5, 6, 7, 35, 97}
SENSITIVE_HEADERS = {"authorization", "cookie", "proxy-authorization"}
MAX_REDIRECTS = 10


_executor: ThreadPoolExecutor | None = None


async def _in_thread(function, *args, **kwargs):
    # asyncio's default pool is only a few threads wide, far too small for slow sites.
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(
            max_workers=max(1, settings.max_concurrency), thread_name_prefix="fetch"
        )
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, functools.partial(function, *args, **kwargs))


class SolverUnavailable(RuntimeError):
    pass


class SolverFailed(RuntimeError):
    pass


def key_fingerprint(api_key: str | None) -> str | None:
    if not api_key:
        return None
    return hashlib.sha256(api_key.encode()).hexdigest()[:12]


def _cache_key(method: str, url: str, body: bytes | None, headers: dict | None = None,
               session: str | None = None) -> str:
    lowered = sorted((k.lower(), v) for k, v in (headers or {}).items())
    parts = [method.upper(), url, (body or b"").hex(), lowered, session]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _detect_challenge(status: int, content: bytes, headers: dict) -> bool:
    if status not in CHALLENGE_STATUS:
        return False
    snippet = content[:16384]
    if any(marker in snippet for marker in CHALLENGE_MARKERS):
        return True
    lowered = {k.lower(): v for k, v in headers.items()}
    if "cf-mitigated" in lowered:
        return True
    if "cloudflare" in lowered.get("server", "").lower() and status in (403, 503):
        return b"<html" in snippet.lower() or b"<!doctype" in snippet.lower()
    return False


def _backoff(attempt: int) -> float:
    delay = settings.retry_backoff_base * (2 ** (attempt - 1)) + random.random() * 0.4
    return min(settings.retry_backoff_cap, delay)


def _retry_after(value: str) -> float | None:
    """Seconds the server asked us to wait, from either form of Retry-After."""
    if value.strip().isdigit():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _never_sent(error: Exception) -> bool:
    code = getattr(error, "code", None)
    return code in NOT_SENT_CURL_CODES or (code == 56 and "CONNECT" in str(error))


def _host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _parse_cookie_header(value: str) -> dict[str, str]:
    pairs = (chunk.split("=", 1) for chunk in value.split(";") if "=" in chunk)
    return {name.strip(): content.strip() for name, content in pairs if name.strip()}


def _send(method: str, url: str, headers: dict, body: bytes | None,
          cookies: dict[str, str], **options: Any) -> tuple[Any, str, dict[str, str]]:
    """Perform one request, following redirects so every hop can be checked.

    Returns the response, the final URL and the cookies now held for the first host.
    """
    from curl_cffi import requests as cc_requests

    origin = _host_of(url)
    headers = dict(headers)
    cookies = dict(cookies)
    for name in [h for h in headers if h.lower() == "cookie"]:
        cookies.update(_parse_cookie_header(headers.pop(name)))

    with cc_requests.Session() as session:
        # Cookies live in the jar, scoped to the first host, so redirects elsewhere
        # never receive them.
        for name, value in cookies.items():
            session.cookies.set(name, value, domain=origin)

        for _ in range(MAX_REDIRECTS + 1):
            check_target(url)
            response = session.request(
                method, url, headers=headers, data=body, allow_redirects=False, **options
            )
            location = response.headers.get("location")
            follow = settings.follow_redirects and response.status_code in REDIRECT_STATUS
            if not (follow and location):
                held = {
                    c.name: c.value or ""
                    for c in session.cookies.jar
                    if origin == c.domain.lstrip(".") or origin.endswith("." + c.domain.lstrip("."))
                }
                return response, url, held

            target = tidy_url(urljoin(url, location))
            status = response.status_code
            if method != "HEAD" and (status == 303 or (status in (301, 302) and method == "POST")):
                method, body = "GET", None
                headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
            if _host_of(target) != _host_of(url):
                headers = {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_HEADERS}
            url = target

    raise BlockedTarget(f"more than {MAX_REDIRECTS} redirects")


def _result(*, status: int, header_list: list, body: bytes, url: str, attempts: int,
            ms: float, proxy: str | None = None, impersonate: str | None = None,
            solver: str | None = None, cached: bool = False,
            blocked_by: str | None = None, error: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "headers": dict(header_list),
        "header_list": header_list,
        "body": body,
        "url": url,
        "attempts": attempts,
        "ms": ms,
        "proxy": redact_proxy(proxy),
        "impersonate": impersonate,
        "solver": solver,
        "cached": cached,
        "blocked_by": blocked_by,
        "error": error,
    }


def _record(result: dict, method: str, request_url: str, api_key: str | None) -> dict:
    log_request(
        api_key=key_fingerprint(api_key), method=method, url=request_url,
        host=_host_of(request_url), status=result["status"], proxy=result["proxy"],
        impersonate=result["impersonate"], solver=result["solver"],
        attempts=result["attempts"], ms=result["ms"], cached=int(result["cached"]),
        bytes=len(result["body"]), error=result["error"],
    )
    return result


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
    force_solver: Optional[str] = None,
    wait_selector: Optional[str] = None,
) -> dict[str, Any]:
    method = method.upper()
    url = tidy_url(url)
    headers = dict(headers or {})
    if isinstance(body, str):
        body = body.encode()
    host = _host_of(url)
    await asyncio.to_thread(check_target, url)

    # Sessions belong to the API key that created them.
    session = None
    if session_id:
        session = f"{key_fingerprint(api_key)}:{session_id}" if api_key else session_id

    cache_key = None
    if cache_ttl > 0 and method in {"GET", "HEAD"} and not force_solver:
        cache_key = _cache_key(method, url, body, headers, session)
        hit = cache_get(cache_key)
        if hit:
            return _record(_result(url=url, attempts=0, ms=0.0, cached=True, **hit),
                           method, url, api_key)

    await pool.acquire_host_token(host)

    cookies = session_cookies_get(session, host) if session else {}
    clearance = host_state_get(host).get("cf_clearance")
    if clearance:
        cookies.setdefault("cf_clearance", clearance)

    present = {k.lower() for k in headers}
    if "accept-language" not in present:
        headers["Accept-Language"] = random.choice(ACCEPT_LANGUAGES)
    if "accept" not in present:
        headers["Accept"] = (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,*/*;q=0.8"
        )

    if force_solver:
        return await _via_solver(force_solver, url, method, headers, body, api_key,
                                 wait_selector)

    idempotent = method in IDEMPOTENT_METHODS
    if max_retries is None:
        max_retries = settings.max_retries
    else:
        idempotent = True  # the caller asked for retries explicitly
    max_retries = max(1, max_retries)

    tried: set[str] = set()
    last: dict[str, Any] = {"status": 0, "header_list": [], "body": b"", "url": url}
    error: str | None = None
    proxy: str | None = None
    profile: str | None = None
    challenged = False
    attempt = 0
    started = time.perf_counter()

    while attempt < max_retries:
        attempt += 1
        proxy = pool.pick(exclude=tried) if use_proxy else None
        if use_proxy and not proxy and not settings.direct_fallback:
            error = "no_proxies_available"
            break
        profile = impersonate or random.choice(IMPERSONATE_PROFILES)
        options: dict[str, Any] = {
            "timeout": timeout or settings.request_timeout,
            "impersonate": profile,
            "verify": settings.verify_tls,
        }
        if proxy:
            options["proxies"] = {"http": proxy, "https": proxy}
            tried.add(proxy)

        try:
            response, final_url, held = await _in_thread(
                _send, method, url, headers, body, cookies, **options
            )
        except BlockedTarget:
            raise
        except Exception as exc:
            if "impersonat" in type(exc).__name__.lower():
                raise BlockedTarget(f"unsupported impersonate profile: {profile}") from exc
            error = f"{type(exc).__name__}: {exc}"
            if proxy:
                pool.report(proxy, ok=False, cooldown=120)
                error = error.replace(proxy, redact_proxy(proxy) or "")
            if attempt >= max_retries or not (idempotent or _never_sent(exc)):
                break
            await asyncio.sleep(_backoff(attempt))
            continue

        status = response.status_code
        content = response.content or b""
        header_list = [(k, v) for k, v in response.headers.multi_items()]
        challenged = _detect_challenge(status, content, dict(header_list))
        blocked_by = identify_protection(status, dict(header_list), content)
        last = {"status": status, "header_list": header_list, "body": content,
                "url": final_url, "blocked_by": blocked_by}

        if proxy:
            cooldown = 60 if challenged else (30 if status in RETRYABLE_STATUS else 0)
            pool.report(proxy, ok=status < 500 and not challenged, cooldown=cooldown)
        if session and held != cookies:
            session_cookies_set(session, host, held)
            cookies = held
        if session and held.get("cf_clearance"):
            host_state_set(host, cf_clearance=held["cf_clearance"])

        if challenged:
            error = f"challenge_detected_status_{status}"
            break
        if blocked_by:
            # A deliberate refusal: retrying from another address is not attempted.
            error = f"blocked_by_{blocked_by}_status_{status}"
            break
        if status in RETRYABLE_STATUS:
            error = f"upstream_status_{status}"
            if attempt >= max_retries or not idempotent:
                break
            wait = _retry_after(response.headers.get("retry-after", ""))
            if wait is not None and wait > settings.retry_backoff_cap:
                break  # hand the 429/503 back instead of retrying too early
            await asyncio.sleep(_backoff(attempt) if wait is None else wait)
            continue

        result = _result(
            attempts=attempt, proxy=proxy, impersonate=profile,
            ms=(time.perf_counter() - started) * 1000, **last,
        )
        if cache_key and status == 200:
            cache_set(cache_key, status, header_list, content, cache_ttl)
        return _record(result, method, url, api_key)

    if challenged and enable_solver:
        for name, available in (("flaresolverr", flaresolverr_available),
                                ("browser", browser_solver_available)):
            if not available() or (name == "browser" and method != "GET"):
                continue
            try:
                return await _via_solver(name, url, method, headers, body, api_key,
                                         wait_selector)
            except Exception as exc:
                log.warning("%s fallback failed: %s", name, exc)

    return _record(
        _result(
            attempts=attempt, proxy=proxy, impersonate=profile,
            ms=(time.perf_counter() - started) * 1000,
            error=error or "exhausted_retries", **last,
        ),
        method, url, api_key,
    )


async def _via_solver(name: str, url: str, method: str, headers: dict, body: bytes | None,
                      api_key: str | None, wait_selector: str | None) -> dict[str, Any]:
    started = time.perf_counter()
    if name == "flaresolverr" and not flaresolverr_available():
        raise SolverUnavailable("set LIMITBREAK_FLARESOLVERR_URL to use FlareSolverr")
    if name == "browser" and not browser_solver_available():
        raise SolverUnavailable(
            "browser solver is off: install patchright and set "
            "LIMITBREAK_ENABLE_BROWSER_SOLVER=true"
        )
    try:
        if name == "flaresolverr":
            solved = await flaresolverr_fetch(url, method=method, headers=headers, body=body)
            solver = "flaresolverr"
        else:
            solved = await browser_solver_fetch(url, headers=headers, wait_selector=wait_selector)
            solver = solved.get("solver", "browser")
    except Exception as error:
        summary = str(error).strip().split("\n", 1)[0][:200]
        raise SolverFailed(f"{name} failed: {summary}") from error

    # Solvers follow redirects themselves, so check where they ended up.
    await asyncio.to_thread(check_target, solved.get("url") or url)

    host = _host_of(url)
    clearance = (solved.get("cookies") or {}).get("cf_clearance")
    if clearance:
        host_state_set(host, cf_clearance=clearance, user_agent=solved.get("user_agent"))

    result = _result(
        status=solved["status"], header_list=list(solved["headers"].items()),
        body=solved["body"], url=solved.get("url", url), attempts=1,
        ms=(time.perf_counter() - started) * 1000, solver=solver,
        blocked_by=identify_protection(solved["status"], solved["headers"], solved["body"]),
    )
    return _record(result, method, url, api_key)
