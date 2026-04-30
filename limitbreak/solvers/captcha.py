"""Optional paid CAPTCHA-solving service plug-in.

This module is **off by default** and **breaks the "free, no paid services"
guarantee** if you turn it on. It exists because some sites use interactive
image CAPTCHAs (reCAPTCHA v2 with image challenges, hCaptcha image puzzles,
Cloudflare Turnstile in interactive mode) that no free, fully-automated
solver can defeat.

To enable, set one of:

    LIMITBREAK_CAPTCHA_PROVIDER=2captcha    LIMITBREAK_CAPTCHA_API_KEY=xxx
    LIMITBREAK_CAPTCHA_PROVIDER=capsolver   LIMITBREAK_CAPTCHA_API_KEY=xxx
    LIMITBREAK_CAPTCHA_PROVIDER=anticaptcha LIMITBREAK_CAPTCHA_API_KEY=xxx

Both ``2captcha`` and ``capsolver`` cost roughly $1–3 per 1,000 solves
(check current pricing on their sites). You bring your own API key —
limit-break never makes you pay anything.

Supported challenge types:
    - reCAPTCHA v2  (sitekey + page URL → response token)
    - reCAPTCHA v3  (sitekey + page URL + min_score → response token)
    - hCaptcha      (sitekey + page URL → response token)
    - Cloudflare Turnstile (sitekey + page URL → response token)

The solver returns the response token. limit-break's browser solver picks
this up, injects it into the page (typically into a hidden ``g-recaptcha-response``
or ``h-captcha-response`` textarea), and submits the form so the rest of
the request can proceed.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from ..config import settings

log = logging.getLogger("limitbreak.solvers.captcha")

CaptchaType = Literal["recaptcha_v2", "recaptcha_v3", "hcaptcha", "turnstile"]


def captcha_provider_configured() -> bool:
    return bool(settings.captcha_provider) and bool(settings.captcha_api_key)


async def solve_captcha(
    *,
    type: CaptchaType,
    sitekey: str,
    page_url: str,
    min_score: float | None = None,
    action: str | None = None,
) -> str:
    """Submit a CAPTCHA to the configured paid provider, poll for the answer.

    Returns the response token (e.g. the value to put in ``g-recaptcha-response``).
    Raises :class:`RuntimeError` on failure or timeout.
    """
    if not captcha_provider_configured():
        raise RuntimeError(
            "no captcha provider configured — set LIMITBREAK_CAPTCHA_PROVIDER "
            "and LIMITBREAK_CAPTCHA_API_KEY (this costs real money)"
        )

    provider = (settings.captcha_provider or "").lower()
    if provider == "2captcha":
        return await _solve_via_2captcha(type, sitekey, page_url, min_score, action)
    if provider == "capsolver":
        return await _solve_via_capsolver(type, sitekey, page_url, min_score, action)
    if provider == "anticaptcha":
        return await _solve_via_anticaptcha(type, sitekey, page_url, min_score, action)
    raise RuntimeError(f"unknown captcha provider: {provider!r}")


async def _http_json(method: str, url: str, *, json: dict | None = None,
                     timeout: int = 30) -> dict:
    """Tiny dependency-free HTTP+JSON client (we don't want to require httpx
    just for this optional module)."""
    import urllib.request, urllib.error, json as _json
    data = _json.dumps(json).encode() if json is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    def _do() -> dict:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return _json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"HTTP {e.code} {url}: {body}") from e
    return await asyncio.to_thread(_do)


# ---------------------- 2captcha.com -----------------------------------------

async def _solve_via_2captcha(t: CaptchaType, sitekey: str, page_url: str,
                              min_score: float | None,
                              action: str | None) -> str:
    method = {
        "recaptcha_v2": "userrecaptcha",
        "recaptcha_v3": "userrecaptcha",
        "hcaptcha":     "hcaptcha",
        "turnstile":    "turnstile",
    }[t]
    params: dict[str, Any] = {
        "key": settings.captcha_api_key,
        "method": method,
        "googlekey" if t.startswith("recaptcha") else "sitekey": sitekey,
        "pageurl": page_url,
        "json": 1,
    }
    if t == "recaptcha_v3":
        params["version"] = "v3"
        if min_score is not None: params["min_score"] = min_score
        if action: params["action"] = action

    import urllib.parse
    submit = ("https://2captcha.com/in.php?"
              + urllib.parse.urlencode(params))
    log.info("2captcha: submitting %s task", t)
    res = await _http_json("GET", submit)
    if res.get("status") != 1:
        raise RuntimeError(f"2captcha submit failed: {res!r}")
    captcha_id = res["request"]

    poll = (f"https://2captcha.com/res.php?key={settings.captcha_api_key}"
            f"&action=get&json=1&id={captcha_id}")
    for _ in range(60):  # up to ~3 minutes
        await asyncio.sleep(3)
        r = await _http_json("GET", poll)
        if r.get("status") == 1:
            return r["request"]
        if r.get("request") not in ("CAPCHA_NOT_READY", "CAPTCHA_NOT_READY"):
            raise RuntimeError(f"2captcha poll error: {r!r}")
    raise RuntimeError("2captcha timed out after 3 minutes")


# ---------------------- capsolver.com ----------------------------------------

async def _solve_via_capsolver(t: CaptchaType, sitekey: str, page_url: str,
                               min_score: float | None,
                               action: str | None) -> str:
    task_type = {
        "recaptcha_v2": "ReCaptchaV2TaskProxyless",
        "recaptcha_v3": "ReCaptchaV3TaskProxyless",
        "hcaptcha":     "HCaptchaTaskProxyless",
        "turnstile":    "AntiTurnstileTaskProxyless",
    }[t]
    task: dict[str, Any] = {
        "type": task_type,
        "websiteURL": page_url,
        "websiteKey": sitekey,
    }
    if t == "recaptcha_v3":
        if min_score is not None: task["minScore"] = min_score
        if action: task["pageAction"] = action

    create = await _http_json("POST", "https://api.capsolver.com/createTask", json={
        "clientKey": settings.captcha_api_key, "task": task,
    })
    if create.get("errorId"):
        raise RuntimeError(f"capsolver createTask: {create!r}")
    tid = create["taskId"]

    for _ in range(60):
        await asyncio.sleep(2)
        r = await _http_json("POST", "https://api.capsolver.com/getTaskResult", json={
            "clientKey": settings.captcha_api_key, "taskId": tid,
        })
        if r.get("errorId"):
            raise RuntimeError(f"capsolver getTaskResult: {r!r}")
        if r.get("status") == "ready":
            sol = r.get("solution", {})
            return (sol.get("gRecaptchaResponse")
                    or sol.get("token")
                    or sol.get("captchaResponse")
                    or "")
    raise RuntimeError("capsolver timed out")


# ---------------------- anti-captcha.com -------------------------------------

async def _solve_via_anticaptcha(t: CaptchaType, sitekey: str, page_url: str,
                                 min_score: float | None,
                                 action: str | None) -> str:
    task_type = {
        "recaptcha_v2": "RecaptchaV2TaskProxyless",
        "recaptcha_v3": "RecaptchaV3TaskProxyless",
        "hcaptcha":     "HCaptchaTaskProxyless",
        "turnstile":    "TurnstileTaskProxyless",
    }[t]
    task: dict[str, Any] = {
        "type": task_type,
        "websiteURL": page_url,
        "websiteKey": sitekey,
    }
    if t == "recaptcha_v3":
        if min_score is not None: task["minScore"] = min_score
        if action: task["pageAction"] = action

    create = await _http_json("POST", "https://api.anti-captcha.com/createTask", json={
        "clientKey": settings.captcha_api_key, "task": task,
    })
    if create.get("errorId"):
        raise RuntimeError(f"anti-captcha createTask: {create!r}")
    tid = create["taskId"]

    for _ in range(60):
        await asyncio.sleep(3)
        r = await _http_json("POST", "https://api.anti-captcha.com/getTaskResult", json={
            "clientKey": settings.captcha_api_key, "taskId": tid,
        })
        if r.get("errorId"):
            raise RuntimeError(f"anti-captcha getTaskResult: {r!r}")
        if r.get("status") == "ready":
            sol = r.get("solution", {})
            return (sol.get("gRecaptchaResponse")
                    or sol.get("token")
                    or "")
    raise RuntimeError("anti-captcha timed out")
