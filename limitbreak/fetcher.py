"""The request engine: policy, cache, budgets, route, retries and fallbacks."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import random
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from . import browser as _browser  # noqa: F401  (registers the browser fetcher)
from . import events, sessions
from . import transport as wire
from .config import settings
from .db import cache_get, cache_set, log_request
from .detect import Detection, classify
from .guard import BlockedTarget, Unresolvable, check_target, parse_target, tidy_url
from .metrics import metrics
from .plugins import Fetcher, registry
from .privacy import fingerprint, redact_proxy, redact_text, redact_url
from .proxies import failure_kind, pool
from .ratelimit import breaker, limiter
from .solvers import flaresolverr as _flaresolverr  # noqa: F401  (registers its fetcher)

log = logging.getLogger("limitbreak.fetcher")

ROUTES = ("auto", "direct", "strict", "pinned", "failover")
IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
# curl errors raised before the request leaves us, so sending it again cannot repeat it
NOT_SENT_CURL_CODES = {5, 6, 7, 35, 97}
CREDENTIAL_HEADERS = {"authorization", "cookie", "proxy-authorization", "x-api-key", "api-key",
                      "x-auth-token"}
DIRECT = "direct"


class SolverUnavailable(RuntimeError):
    pass


class SolverFailed(RuntimeError):
    pass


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


@dataclass
class Trace:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    started: float = field(default_factory=time.perf_counter)
    stages: list = field(default_factory=list)
    attempts: list = field(default_factory=list)

    def stage(self, name: str) -> None:
        self.stages.append([name, round(self.elapsed(), 1)])

    def elapsed(self) -> float:
        return (time.perf_counter() - self.started) * 1000


@dataclass
class Request:
    """Everything decided about one call, kept together while it runs."""

    url: str
    method: str
    headers: dict
    body: bytes | None
    owner: str
    host: str
    trace: Trace
    deadline: float
    session: sessions.Session | None = None
    session_id: str | None = None
    route: str = "auto"
    region: str | None = None
    cache_key: str | None = None
    stale: dict | None = None

    @property
    def public_proxy_ok(self) -> bool:
        """Public proxies never see credentials, sessions or anything being sent."""
        return (self.method in ("GET", "HEAD") and not self.body and self.session is None
                and not {k.lower() for k in self.headers} & CREDENTIAL_HEADERS
                and "@" not in urlsplit(self.url).netloc)


def _result(request: Request, *, status: int = 0, header_list: list | None = None,
            body: bytes = b"", url: str | None = None, proxy: str | None = None,
            impersonate: str | None = None, solver: str | None = None, cached: bool = False,
            detection: Detection | None = None, outcome: str | None = None,
            error: str | None = None, extras: dict | None = None) -> dict[str, Any]:
    header_list = header_list or []
    vendor = detection.vendor if detection else None
    return {
        "trace_id": request.trace.id,
        "status": status,
        "outcome": outcome or outcome_for(status, detection),
        "headers": dict(header_list),
        "header_list": header_list,
        "body": body,
        "url": url or request.url,
        "attempts": len(request.trace.attempts),
        "ms": 0.0 if cached else request.trace.elapsed(),
        "proxy": redact_proxy(proxy),
        "route": request.route,
        "impersonate": impersonate,
        "solver": solver,
        "cached": cached,
        "blocked_by": vendor,
        "detection": detection.as_dict() if detection else None,
        "history": request.trace.attempts,
        "error": redact_text(error),
        "extras": extras or {},
    }


def outcome_for(status: int, detection: Detection | None = None) -> str:
    if detection and detection.is_challenge:
        return "challenge_required"
    if status == 0:
        return "network_error"
    if status == 429:
        return "rate_limited"
    if status in (401, 403, 451) or (detection and detection.family == "access_denied"):
        return "access_denied"
    if status >= 500:
        return "server_error"
    if status >= 400:
        return "http_error"
    return "ok"


def _finish(request: Request, result: dict) -> dict:
    request.trace.stage("completed")
    log_request(
        trace_id=request.trace.id, owner=request.owner, method=request.method,
        url=redact_url(request.url), host=request.host, status=result["status"],
        outcome=result["outcome"], proxy=result["proxy"], impersonate=result["impersonate"],
        solver=result["solver"], attempts=result["attempts"], ms=result["ms"],
        cached=int(result["cached"]), bytes=len(result["body"]), error=result["error"],
        trace=json.dumps({"stages": request.trace.stages, "attempts": request.trace.attempts,
                          "detection": result["detection"], "route": request.route}),
    )
    metrics.observe(result["outcome"], result["ms"] / 1000, len(result["body"]), result["cached"])
    registry.notify({key: result[key] for key in ("trace_id", "status", "outcome", "ms")}
                    | {"host": request.host, "owner": request.owner})
    return result


def _hand_over(request: Request, result: dict) -> None:
    """Record that a person has to look at this one, or that someone just did."""
    if result["solver"] == "window" and result["outcome"] == "ok":
        for item in events.handoffs(request.owner):
            if item["host"] == request.host:
                events.resolve_handoff(request.owner, item["id"], "resolved", "solved in window")
    if result["outcome"] == "challenge_required":
        events.open_handoff(request.owner, request.url, request.host, "challenge_required",
                            result["blocked_by"], request.session_id)


def _cache_key(request: Request) -> str:
    headers = sorted((k.lower(), v) for k, v in request.headers.items())
    parts = [request.owner, request.method, request.url, (request.body or b"").hex(), headers,
             request.session_id]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _backoff(attempt: int) -> float:
    ceiling = settings.retry_backoff_base * (2 ** (attempt - 1))
    return min(settings.retry_backoff_cap, ceiling * (0.5 + random.random() / 2))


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


def _header(header_list: list, name: str) -> str:
    return next((value for key, value in header_list if key.lower() == name), "")


def _no_store(header_list: list) -> bool:
    return "no-store" in _header(header_list, "cache-control").lower()


def _choose_proxy(request: Request, tried: set[str], attempt: int, limit: int,
                  transport_failures: int) -> tuple[str | None, str | None]:
    """Return (proxy, problem). A proxy of None with no problem means connect directly."""
    route, public_ok = request.route, request.public_proxy_ok
    pinned = request.session.proxy if request.session else None

    def pick() -> str | None:
        return pool.pick(request.host, exclude=tried, public_ok=public_ok, region=request.region)

    if route == "direct":
        return None, None
    if route == "pinned":
        if pinned == DIRECT:
            return None, None
        if pinned:
            if pool.usable(pinned, public_ok):
                return pinned, None
            return None, "the proxy pinned to this session is not usable"
        proxy = pick()
        if proxy or settings.direct_fallback:
            return proxy, None
        return None, "no usable proxy"
    if route == "strict":
        if pinned and pinned != DIRECT and pinned not in tried and pool.usable(pinned, public_ok):
            return pinned, None
        proxy = pick()
        return (proxy, None) if proxy else (None, "no usable proxy")
    if route == "failover":
        if not transport_failures:
            return None, None
        return pick(), None

    # auto: keep a session on its route, otherwise the best proxy with a direct last resort
    if pinned and attempt == 1:
        if pinned == DIRECT:
            return None, None
        if pool.usable(pinned, public_ok):
            return pinned, None
    if attempt == limit and limit > 1 and tried and settings.direct_fallback:
        return None, None
    proxy = pick()
    if proxy or settings.direct_fallback:
        return proxy, None
    return None, "no usable proxy"


async def _attempts(request: Request, profile: str, timeout: float, limit: int,
                    retry_safe: bool) -> dict:
    trace = request.trace
    tried: set[str] = set()
    failures = 0
    proxy: str | None = None
    last: dict[str, Any] = {}
    error = "exhausted_retries"

    for attempt in range(1, limit + 1):
        proxy, problem = _choose_proxy(request, tried, attempt, limit, failures)
        if problem:
            return _result(request, outcome="no_usable_proxy", error=problem, impersonate=profile,
                           **last)
        left = request.deadline - time.monotonic()
        if left <= 0:
            return _result(request, outcome="timeout", error="total deadline passed", proxy=proxy,
                           impersonate=profile, **last)
        if proxy:
            tried.add(proxy)
        entry = {"n": attempt, "route": redact_proxy(proxy) or DIRECT, "profile": profile}
        trace.attempts.append(entry)
        trace.stage("connecting")
        began = time.perf_counter()
        cookies = request.session.cookies if request.session else []

        try:
            with pool.hold(proxy):
                reply = await _in_thread(
                    wire.send, request.method, request.url, request.headers, request.body,
                    cookies, profile=profile, timeout=min(timeout, left), proxy=proxy,
                )
        except BlockedTarget as exc:
            if not isinstance(exc, Unresolvable):
                raise
            entry["error"] = str(exc)
            return _result(request, error=f"dns: {exc}", impersonate=profile, **last)
        except wire.TooLarge as exc:
            entry["error"] = str(exc)
            return _result(request, outcome="too_large", error=str(exc), proxy=proxy,
                           impersonate=profile)
        except wire.TooManyRedirects as exc:
            entry["error"] = str(exc)
            return _result(request, outcome="invalid_response", error=str(exc), proxy=proxy,
                           impersonate=profile)
        except Exception as exc:
            if "impersonat" in type(exc).__name__.lower():
                raise BlockedTarget(f"unsupported impersonate profile: {profile}") from exc
            kind = "timeout" if isinstance(exc, TimeoutError) else failure_kind(exc)
            error = f"{type(exc).__name__}: {exc}"
            entry.update(error=redact_text(error), ms=round((time.perf_counter() - began) * 1000))
            failures += 1
            if proxy:
                pool.report(proxy, request.host, transport_ok=False, problem=kind)
            else:
                breaker.record(request.host, ok=False)
            last = {"outcome_hint": "timeout" if kind == "timeout" else "network_error"}
            if attempt >= limit or not (retry_safe or _never_sent(exc)):
                break
            wait = _backoff(attempt)
            if time.monotonic() + wait >= request.deadline:
                break
            await asyncio.sleep(wait)
            last = {}
            continue

        elapsed = (time.perf_counter() - began) * 1000
        status, header_list = reply.status, reply.header_list
        trace.stage("response_received")
        detection = classify(status, dict(header_list), reply.body)
        outcome = outcome_for(status, detection)
        trace.stage("classified")
        entry.update(status=status, ms=round(elapsed))
        last = {"status": status, "header_list": header_list, "body": reply.body,
                "url": reply.url, "detection": detection}

        if proxy:
            if status == 407:  # the proxy itself refused us, nothing reached the site
                pool.report(proxy, request.host, transport_ok=False, problem="connect")
                failures += 1
                error = "the proxy refused the request (407)"
                last = {"outcome_hint": "network_error"}
                if attempt >= limit:
                    break
                last = {}
                continue
            else:
                # Missing pages and bad logins say nothing about the proxy either way.
                content = None if status in (401, 404, 410) else outcome == "ok"
                pool.report(proxy, request.host, transport_ok=True, content_ok=content,
                            latency_ms=elapsed, size=len(reply.body))
        breaker.record(request.host, ok=status < 500 or outcome == "challenge_required")

        if request.session:
            sessions.save(request.session, sent=cookies, held=reply.cookies)

        refusal = detection and (detection.is_challenge or detection.confidence >= 0.5
                                 or status in (401, 403, 451)) and detection.family != "rate_limit"
        if refusal:
            # A deliberate answer: it is not retried from another address.
            label = detection.vendor or detection.family
            return _result(request, proxy=proxy, impersonate=profile,
                           error=f"blocked_by_{label}_status_{status}", **last)
        if status in RETRYABLE_STATUS:
            error = f"upstream_status_{status}"
            if attempt >= limit or not retry_safe:
                break
            asked = _retry_after(_header(header_list, "retry-after"))
            if asked is not None and asked > settings.retry_backoff_cap:
                break  # hand the reply back instead of retrying too early
            wait = _backoff(attempt) if asked is None else asked
            if time.monotonic() + wait >= request.deadline:
                break
            await asyncio.sleep(wait)
            continue

        if request.session and not request.session.proxy and request.route in ("auto", "pinned"):
            request.session.proxy = proxy or DIRECT
            sessions.save(request.session)
        return _result(request, proxy=proxy, impersonate=profile, **last)

    hint = last.pop("outcome_hint", None)
    return _result(request, outcome=hint, error=error, proxy=proxy, impersonate=profile, **last)


def _fetcher_for(name: str, method: str, proxy: str | None) -> str | None:
    """Why this fetcher cannot take the request, or None if it can."""
    fetcher = registry.fetchers.get(name)
    if fetcher is None:
        return f"unknown solver: {name}"
    if not fetcher.available():
        return fetcher.unavailable_reason
    if method not in fetcher.methods:
        return f"{name} only supports {' and '.join(fetcher.methods)}"
    if proxy and urlsplit(proxy).scheme not in fetcher.proxy_schemes:
        return f"{name} cannot route through a {urlsplit(proxy).scheme} proxy"
    return None


async def _via_fetcher(request: Request, fetcher: Fetcher, proxy: str | None,
                       options: dict) -> dict:
    began = time.perf_counter()
    entry = {"n": len(request.trace.attempts) + 1, "route": redact_proxy(proxy) or DIRECT,
             "solver": fetcher.name}
    request.trace.attempts.append(entry)
    cookies = request.session.cookies if request.session else []
    try:
        page = await fetcher.fetch(
            request.url, method=request.method, headers=request.headers, body=request.body,
            cookies=cookies, proxy=proxy, options=options,
        )
    except BlockedTarget:
        raise
    except Exception as error:
        summary = redact_text(str(error).strip().split("\n", 1)[0][:200])
        entry["error"] = summary
        raise SolverFailed(f"{fetcher.name} failed: {summary}") from error

    # Fetchers follow redirects themselves, so check where they ended up.
    await asyncio.to_thread(check_target, page.url or request.url)
    detection = classify(page.status, page.headers, page.body)
    if page.extras.get("answered") is False:
        detection = Detection("interactive_challenge", None, 1.0,
                              ["the check was not completed in the window"])
    entry.update(status=page.status, ms=round((time.perf_counter() - began) * 1000))
    if request.session:
        sessions.save(request.session, sent=cookies, held=page.cookies)
    return _result(
        request, status=page.status, header_list=list(page.headers.items()), body=page.body,
        url=page.url, proxy=proxy, solver=page.name or fetcher.name, detection=detection,
        extras=page.extras,
    )


def _solver_proxy(request: Request) -> str | None:
    """The proxy a fallback has to use to respect the chosen route."""
    if request.route not in ("strict", "pinned"):
        return None
    pinned = request.session.proxy if request.session else None
    if pinned and pinned != DIRECT:
        return pinned
    if pinned == DIRECT:
        return None
    proxy = pool.pick(request.host, public_ok=request.public_proxy_ok, region=request.region)
    if not proxy and request.route == "strict":
        raise SolverUnavailable("no usable proxy for this strict request")
    return proxy


async def _fallbacks(request: Request, result: dict, options: dict) -> dict:
    """On a challenge page, try the other fetchers that are set up."""
    ordered = sorted(registry.fetchers.items(), key=lambda entry: entry[1].needs_person)
    for name, fetcher in ordered:
        if not fetcher.fallback:
            continue
        try:
            proxy = _solver_proxy(request)
            if _fetcher_for(name, request.method, proxy):
                continue
            solved = await _via_fetcher(request, fetcher, proxy, options)
        except Exception as error:
            log.warning("%s fallback failed: %s", name, redact_text(str(error)))
            continue
        if solved["outcome"] != "challenge_required":
            return solved
    result["ms"] = request.trace.elapsed()
    result["attempts"] = len(request.trace.attempts)
    return result


async def fetch(
    url: str,
    method: str = "GET",
    headers: dict | None = None,
    body: bytes | str | None = None,
    *,
    impersonate: str | None = None,
    accept_language: str | None = None,
    cache_ttl: int = 0,
    use_proxy: bool = True,
    route: str | None = None,
    region: str | None = None,
    timeout: float | None = None,
    total_timeout: float | None = None,
    api_key: str | None = None,
    owner: str | None = None,
    max_retries: int | None = None,
    idempotency_key: str | None = None,
    session_id: str | None = None,
    enable_solver: bool = True,
    force_solver: str | None = None,
    wait_selector: str | None = None,
    render: dict | None = None,
) -> dict[str, Any]:
    method = method.upper()
    url = tidy_url(url)
    headers = dict(headers or {})
    if isinstance(body, str):
        body = body.encode()
    route = route or ("auto" if use_proxy else "direct")
    if route not in ROUTES:
        raise ValueError(f"route must be one of {', '.join(ROUTES)}")
    if route == "pinned" and not session_id:
        raise ValueError("the pinned route needs a session_id")
    owner = owner or fingerprint(api_key)

    trace = Trace()
    trace.stage("queued")
    host = parse_target(url).host
    request = Request(
        url=url, method=method, headers=headers, body=body, owner=owner, host=host, trace=trace,
        deadline=time.monotonic() + (total_timeout or settings.total_timeout),
        route=route, region=region, session_id=session_id,
    )
    metrics.in_flight += 1
    try:
        return await _run(
            request, impersonate=impersonate, accept_language=accept_language,
            cache_ttl=cache_ttl, timeout=timeout, max_retries=max_retries,
            idempotency_key=idempotency_key, enable_solver=enable_solver,
            force_solver=force_solver,
            options={**(render or {}), **({"wait_selector": wait_selector}
                                          if wait_selector else {})},
        )
    except asyncio.CancelledError:
        _finish(request, _result(request, outcome="cancelled", error="cancelled"))
        raise
    finally:
        metrics.in_flight -= 1


async def _run(request: Request, *, impersonate, accept_language, cache_ttl, timeout,
               max_retries, idempotency_key, enable_solver, force_solver, options) -> dict:
    trace, method = request.trace, request.method
    try:
        await asyncio.to_thread(check_target, request.url)
    except Unresolvable as error:
        return _finish(request, _result(request, error=f"dns: {error}"))
    except BlockedTarget as error:
        _finish(request, _result(request, outcome="blocked_target", error=str(error)))
        raise
    trace.stage("policy_check")

    if request.session_id:
        request.session = sessions.load(request.owner, request.session_id, profile=impersonate,
                                        language=accept_language)

    if cache_ttl > 0 and method in ("GET", "HEAD") and not force_solver:
        request.cache_key = _cache_key(request)
        hit = cache_get(request.cache_key)
        if hit and hit.pop("fresh"):
            return _finish(request, _result(request, cached=True, **hit))
        request.stale = hit

    if not breaker.allow(request.host):
        return _finish(request, _result(
            request, outcome="circuit_open",
            error=f"{request.host} keeps failing, waiting before trying again"))
    if not await limiter.wait_for_host(request.host, request.deadline):
        return _finish(request, _result(
            request, outcome="rate_limited", error="local rate budget would exceed the deadline"))

    present = {k.lower() for k in request.headers}
    profile = impersonate or (request.session.profile if request.session
                              else settings.default_profile)
    if "accept-language" not in present:
        request.headers["Accept-Language"] = accept_language or (
            request.session.language if request.session else settings.accept_language)

    if force_solver:
        proxy = _solver_proxy(request)
        reason = _fetcher_for(force_solver, method, proxy)
        if reason:
            raise SolverUnavailable(reason)
        trace.stage("route_selected")
        result = await _via_fetcher(request, registry.fetchers[force_solver], proxy, options)
        _hand_over(request, result)
        return _finish(request, result)

    if idempotency_key and "idempotency-key" not in present:
        request.headers["Idempotency-Key"] = idempotency_key
    # Writes that are not idempotent are only repeated when the server can de-duplicate them.
    retry_safe = method in IDEMPOTENT_METHODS or bool(
        idempotency_key or "idempotency-key" in present)
    limit = max(1, settings.max_retries if max_retries is None else max_retries)

    if request.stale:
        stored = request.stale["header_list"]
        for validator, condition in (("etag", "If-None-Match"),
                                     ("last-modified", "If-Modified-Since")):
            value = _header(stored, validator)
            if value and condition.lower() not in present:
                request.headers[condition] = value

    trace.stage("route_selected")
    result = await _attempts(request, profile, timeout or settings.request_timeout, limit,
                             retry_safe)

    if result["status"] == 304 and request.stale:
        stored = request.stale
        cache_set(request.cache_key, stored["status"], stored["header_list"], stored["body"],
                  cache_ttl)
        result.update(status=stored["status"], header_list=stored["header_list"],
                      headers=dict(stored["header_list"]), body=stored["body"], cached=True,
                      outcome="ok")
    elif (request.cache_key and result["status"] == 200 and result["outcome"] == "ok"
          and not _no_store(result["header_list"])):
        cache_set(request.cache_key, 200, result["header_list"], result["body"], cache_ttl)

    if result["outcome"] == "challenge_required" and enable_solver:
        result = await _fallbacks(request, result, options)
    _hand_over(request, result)
    return _finish(request, result)
