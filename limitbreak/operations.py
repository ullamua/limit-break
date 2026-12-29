"""The four actions, shared by the API, batches, jobs and the command line."""

from __future__ import annotations

import asyncio
import base64
import binascii
from urllib.parse import urlsplit

from .extract import decode_text, inspect, profiles
from .fetcher import fetch
from .plugins import registry
from .schemas import ExtractRequest, FetchRequest, InspectRequest, RenderRequest

MODELS = {"fetch": FetchRequest, "extract": ExtractRequest, "inspect": InspectRequest,
          "render": RenderRequest}
OUTCOME_KEYS = ("trace_id", "status", "outcome", "url", "cached", "attempts", "proxy", "solver",
                "blocked_by", "detection", "ms", "error")


def validate(action: str, data: dict):
    return MODELS[action].model_validate(data)


def encode_body(body: bytes, force_b64: bool = False) -> tuple[str, bool]:
    if not force_b64:
        try:
            return body.decode("utf-8"), False
        except UnicodeDecodeError:
            pass
    return base64.b64encode(body).decode(), True


def _content_type(result: dict) -> str:
    return next((v for k, v in result["header_list"] if k.lower() == "content-type"), "")


async def _fetch(request: FetchRequest, owner: str) -> dict:
    body: bytes | str | None = request.body
    if body is not None and request.body_b64:
        try:
            body = base64.b64decode(body, validate=True)
        except binascii.Error as error:
            raise ValueError(f"body is not valid base64: {error}") from error
    options = request.model_dump(include=set(FetchRequest.model_fields) - {
        "body", "body_b64", "return_b64"})
    return await fetch(body=body, owner=owner, **options)


async def run_fetch(request: FetchRequest, owner: str) -> dict:
    result = await _fetch(request, owner)
    body, is_b64 = encode_body(result["body"], request.return_b64)
    keys = (*OUTCOME_KEYS, "headers", "route", "impersonate", "history")
    return {**{key: result[key] for key in keys}, "body": body, "body_b64": is_b64}


def _saved_profile(owner: str, name: str | None, url: str) -> dict | None:
    if not name:
        return None
    if name == "auto":
        return profiles.match(owner, urlsplit(url).hostname or "")
    found = profiles.get(owner, name)
    if not found:
        raise ValueError(f"no profile called {name}")
    return found


async def run_extract(request: ExtractRequest, owner: str) -> dict:
    saved = _saved_profile(owner, request.profile, request.url)
    rules = {**(saved["rules"] if saved else {}), **request.rules}
    if not rules:
        raise ValueError("no rules: no saved profile matches this address")
    result = await _fetch(request, owner)
    page = decode_text(result["body"], _content_type(result))
    applied = await asyncio.to_thread(profiles.apply, page, rules, result["url"])
    return {
        **{key: result[key] for key in OUTCOME_KEYS}, **applied,
        "profile": saved["name"] if saved else None,
        "profile_version": saved["version"] if saved else None,
    }


async def run_inspect(request: InspectRequest, owner: str) -> dict:
    result = await _fetch(request, owner)
    content_type = _content_type(result)
    document = await asyncio.to_thread(inspect, result["body"], content_type, result["url"])
    saved = _saved_profile(owner, request.profile, result["url"])
    applied = None
    if saved:
        page = decode_text(result["body"], content_type)
        applied = await asyncio.to_thread(profiles.apply, page, saved["rules"], result["url"])
        applied |= {"name": saved["name"], "version": saved["version"]}
    if result["outcome"] != "ok":
        document["warnings"].append(f"the page was not delivered normally: {result['outcome']}")
    return {**{key: result[key] for key in OUTCOME_KEYS}, "document": document,
            "profile": applied}


async def run_render(request: RenderRequest, owner: str) -> dict:
    options = request.model_dump(
        include={"wait_selector", "screenshot", "full_page", "downloads", "viewport", "locale",
                 "timezone"}, exclude_none=True)
    result = await fetch(
        url=request.url, headers=request.headers, force_solver="browser", owner=owner,
        session_id=request.session_id, route=request.route or "direct", region=request.region,
        render=options,
    )
    body, is_b64 = encode_body(result["body"])
    extras = result["extras"]
    return {
        **{key: result[key] for key in (*OUTCOME_KEYS, "headers")},
        "body": body,
        "body_b64": is_b64,
        "screenshot": extras.get("screenshot"),
        "console": extras.get("console", []),
        "failed_requests": extras.get("failed_requests", []),
        "blocked_requests": extras.get("blocked_requests", []),
        "downloads": extras.get("downloads", []),
    }


RUNNERS = {"fetch": run_fetch, "extract": run_extract, "inspect": run_inspect,
           "render": run_render}


async def run(action: str, data: dict, owner: str) -> dict:
    registry.load()
    return await RUNNERS[action](validate(action, data), owner)
