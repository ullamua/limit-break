"""Client for paid CAPTCHA solving services. Nothing is sent until you set a key."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlencode, urlsplit

from ..config import settings
from ..plugins import registry

log = logging.getLogger("limitbreak.captcha")

POLL_SECONDS = 2.0
TOKEN_TYPES = ("recaptcha_v2", "recaptcha_v3", "hcaptcha", "turnstile")

# Providers sharing the createTask / getTaskResult protocol.
TASK_APIS: dict[str, tuple[str, dict[str, str]]] = {
    "capsolver": ("https://api.capsolver.com", {
        "recaptcha_v2": "ReCaptchaV2TaskProxyless",
        "recaptcha_v3": "ReCaptchaV3TaskProxyless",
        "hcaptcha": "HCaptchaTaskProxyless",
        "turnstile": "AntiTurnstileTaskProxyless",
    }),
    "anticaptcha": ("https://api.anti-captcha.com", {
        "recaptcha_v2": "RecaptchaV2TaskProxyless",
        "recaptcha_v3": "RecaptchaV3TaskProxyless",
        "hcaptcha": "HCaptchaTaskProxyless",
        "turnstile": "TurnstileTaskProxyless",
    }),
    "kaptra": ("https://api.kaptra.ai", {
        "recaptcha_v2": "ReCaptchaV2Task",
        "recaptcha_v3": "ReCaptchaV3Task",
        "turnstile": "AntiTurnstileTask",
        "image": "ImageToTextTask",
        "aws_waf_grid": "AwsWafClassification",
    }),
}


class CaptchaError(RuntimeError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def captcha_provider_configured() -> bool:
    return bool(settings.captcha_provider) and bool(settings.captcha_api_key)


def supported_types(provider: str) -> tuple[str, ...]:
    if provider in registry.captcha:
        return registry.captcha[provider][0]
    if provider == "2captcha":
        return TOKEN_TYPES
    return tuple(TASK_APIS[provider][1]) if provider in TASK_APIS else ()


def _kaptra_proxy(value: str) -> str:
    """Kaptra wants host:port or host:port:user:pass."""
    if "://" not in value:
        if value.count(":") in (1, 3) and "@" not in value:
            return value
        value = f"http://{value}"
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        host = port = None
    if not host or not port or parts.scheme not in ("http", "https") or ":" in host:
        raise CaptchaError("proxy must look like http://user:pass@host:port", 400)
    if not parts.username:
        return f"{host}:{port}"
    password = parts.password or ""
    if ":" in parts.username + password:
        raise CaptchaError("Kaptra cannot take ':' in a proxy username or password", 400)
    return f"{host}:{port}:{parts.username}:{password}"


def _require(params: dict, *names: str) -> None:
    missing = [name for name in names if not params.get(name)]
    if missing:
        raise CaptchaError(f"missing field(s): {', '.join(missing)}", 400)


def _build_task(provider: str, kind: str, params: dict) -> dict[str, Any]:
    task: dict[str, Any] = {"type": TASK_APIS[provider][1][kind]}
    if kind == "image":
        _require(params, "image")
        return {**task, "body": params["image"]}
    if kind == "aws_waf_grid":
        _require(params, "images", "question")
        return {**task, "images": params["images"], "question": params["question"]}

    _require(params, "sitekey", "page_url")
    task.update(websiteURL=params["page_url"], websiteKey=params["sitekey"])
    if kind == "recaptcha_v3" and params.get("action"):
        task["pageAction"] = params["action"]

    if provider != "kaptra":
        if kind == "recaptcha_v3" and params.get("min_score") is not None:
            task["minScore"] = params["min_score"]
        return task

    proxy = params.get("proxy") or settings.captcha_proxy
    if not proxy:
        raise CaptchaError(
            f"Kaptra needs a proxy for {kind}: send 'proxy' or set LIMITBREAK_CAPTCHA_PROXY", 400
        )
    task["proxy"] = _kaptra_proxy(proxy)
    if kind == "turnstile":
        task.update({key: params[key] for key in ("action", "cdata") if params.get(key)})
    else:
        if params.get("enterprise"):
            task["enterprise"] = True
        if kind == "recaptcha_v2" and params.get("invisible"):
            task["isInvisible"] = True
    return task


def _call(url: str, payload: dict | None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    # Query strings can hold the API key, so they never appear in errors.
    where = url.split("?", 1)[0]
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:300]
        raise CaptchaError(f"HTTP {error.code} from {where}: {detail}") from error
    except (OSError, ValueError) as error:
        raise CaptchaError(f"could not reach {where}: {type(error).__name__}") from error


async def _request(url: str, payload: dict | None = None) -> dict:
    return await asyncio.to_thread(_call, url, payload)


def _check_reply(provider: str, reply: dict) -> None:
    # Some providers report a failed task with errorId 0 and status "failure".
    if reply.get("errorId") or reply.get("status") in ("failure", "failed"):
        code = reply.get("errorCode") or "unknown error"
        raise CaptchaError(f"{provider}: {code} {reply.get('errorDescription') or ''}".strip())


async def _solve_with_tasks(provider: str, task: dict) -> dict:
    base = TASK_APIS[provider][0]
    key = settings.captcha_api_key
    deadline = time.monotonic() + settings.captcha_timeout

    reply = await _request(f"{base}/createTask", {"clientKey": key, "task": task})
    _check_reply(provider, reply)
    task_id = reply.get("taskId")

    while reply.get("status") != "ready":
        if not task_id:
            raise CaptchaError(f"{provider} returned no taskId")
        if time.monotonic() > deadline:
            raise CaptchaError(f"{provider} timed out", 504)
        await asyncio.sleep(POLL_SECONDS)
        reply = await _request(f"{base}/getTaskResult", {"clientKey": key, "taskId": task_id})
        _check_reply(provider, reply)

    return reply.get("solution") or {}


async def _solve_with_2captcha(kind: str, params: dict) -> dict:
    _require(params, "sitekey", "page_url")
    recaptcha = kind.startswith("recaptcha")
    query: dict[str, Any] = {
        "key": settings.captcha_api_key,
        "method": "userrecaptcha" if recaptcha else kind,
        "googlekey" if recaptcha else "sitekey": params["sitekey"],
        "pageurl": params["page_url"],
        "json": 1,
    }
    if kind == "recaptcha_v3":
        query["version"] = "v3"
        if params.get("min_score") is not None:
            query["min_score"] = params["min_score"]
        if params.get("action"):
            query["action"] = params["action"]

    deadline = time.monotonic() + settings.captcha_timeout
    reply = await _request(f"https://2captcha.com/in.php?{urlencode(query)}")
    if reply.get("status") != 1:
        raise CaptchaError(f"2captcha rejected the task: {reply.get('request')}")

    poll = urlencode({"key": settings.captcha_api_key, "action": "get", "json": 1,
                      "id": reply["request"]})
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL_SECONDS)
        result = await _request(f"https://2captcha.com/res.php?{poll}")
        if result.get("status") == 1:
            return {"token": result["request"]}
        if result.get("request") not in ("CAPCHA_NOT_READY", "CAPTCHA_NOT_READY"):
            raise CaptchaError(f"2captcha: {result.get('request')}")
    raise CaptchaError("2captcha timed out", 504)


async def solve_captcha(kind: str, **params: Any) -> dict[str, Any]:
    """Return {"token": str | None, "solution": dict} from the configured provider."""
    if not captcha_provider_configured():
        raise CaptchaError(
            "set LIMITBREAK_CAPTCHA_PROVIDER and LIMITBREAK_CAPTCHA_API_KEY first", 503
        )
    provider = settings.captcha_provider.strip().lower()
    supported = supported_types(provider)
    if not supported:
        raise CaptchaError(f"unknown captcha provider: {provider}", 503)
    if kind not in supported:
        raise CaptchaError(f"{provider} supports: {', '.join(supported)}", 400)
    if provider in registry.captcha:
        return await registry.captcha[provider][1](kind, params)
    if provider != "kaptra" and (params.get("enterprise") or params.get("invisible")):
        raise CaptchaError("enterprise and invisible are only supported with kaptra", 400)

    log.info("sending %s task to %s", kind, provider)
    if provider == "2captcha":
        solution = await _solve_with_2captcha(kind, params)
    else:
        solution = await _solve_with_tasks(provider, _build_task(provider, kind, params))

    if kind == "image":
        token = solution.get("text")
    else:
        token = solution.get("gRecaptchaResponse") or solution.get("token")
    if kind != "aws_waf_grid" and not token:
        raise CaptchaError(f"{provider} returned an empty solution")
    return {"token": token, "solution": solution}
