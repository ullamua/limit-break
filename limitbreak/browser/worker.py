"""The browser as its own service: limitbreak browser-worker

Run it in a separate container so pages never share a filesystem or network
with the gateway.
"""

from __future__ import annotations

import base64
import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from ..config import settings
from ..guard import BlockedTarget
from .engine import engine, installed

log = logging.getLogger("limitbreak.browser")


class RenderJob(BaseModel):
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    cookies: list[dict] = Field(default_factory=list)
    proxy: str | None = None
    options: dict = Field(default_factory=dict)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await engine.close()


app = FastAPI(title="limit-break browser worker", lifespan=lifespan, docs_url=None,
              redoc_url=None, openapi_url=None)


@app.get("/health")
async def health():
    return {"ok": installed() is not None, "engine": installed()}


@app.post("/render")
async def render(job: RenderJob, authorization: str = Header(default="")):
    token = settings.browser_worker_token
    if token and not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "invalid worker token")
    try:
        result = await engine.render(**job.model_dump())
    except BlockedTarget as error:
        raise HTTPException(400, str(error)) from error
    except Exception as error:
        summary = str(error).strip().split("\n", 1)[0][:200]
        log.warning("render failed: %s", summary)
        raise HTTPException(502, summary) from error
    result["body"] = base64.b64encode(result["body"]).decode()
    return result
