"""Request and response shapes. These define the v1 contract in docs/openapi.json."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

Route = Literal["auto", "direct", "strict", "pinned", "failover"]
Action = Literal["fetch", "extract", "inspect", "render"]


class FetchRequest(BaseModel):
    url: str
    method: str = Field("GET", pattern=r"^[A-Za-z]+$")
    headers: dict[str, str] = Field(default_factory=dict)
    body: str | None = None
    body_b64: bool = False
    return_b64: bool = False
    impersonate: str | None = None
    accept_language: str | None = None
    cache_ttl: int = Field(0, ge=0)
    use_proxy: bool = True
    route: Route | None = None
    region: str | None = None
    timeout: float | None = Field(None, gt=0, le=600)
    total_timeout: float | None = Field(None, gt=0, le=900)
    max_retries: int | None = Field(None, ge=0, le=20)
    idempotency_key: str | None = Field(None, max_length=200)
    session_id: str | None = None
    enable_solver: bool = True
    force_solver: str | None = None


class ExtractRequest(FetchRequest):
    rules: dict[str, str] = Field(default_factory=dict)
    profile: str | None = None

    @model_validator(mode="after")
    def has_rules(self):
        if not self.rules and not self.profile:
            raise ValueError("send rules or a profile name")
        return self


class InspectRequest(FetchRequest):
    profile: str | None = "auto"


class RenderOptions(BaseModel):
    wait_selector: str | None = None
    screenshot: bool = False
    full_page: bool = False
    downloads: bool = False
    viewport: dict[str, int] | None = None
    locale: str | None = None
    timezone: str | None = None


class RenderRequest(RenderOptions):
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    session_id: str | None = None
    route: Route | None = None
    region: str | None = None


class Detection(BaseModel):
    family: str
    vendor: str | None
    confidence: float
    evidence: list[str]
    snippet: str = ""


class Outcome(BaseModel):
    trace_id: str
    status: int
    outcome: str
    url: str
    cached: bool
    attempts: int
    proxy: str | None
    solver: str | None = None
    blocked_by: str | None = None
    detection: Detection | None = None
    ms: float
    error: str | None = None


class FetchResponse(Outcome):
    headers: dict[str, str]
    body: str
    body_b64: bool
    route: str
    impersonate: str | None
    history: list[dict[str, Any]] = Field(default_factory=list)


class ExtractResponse(Outcome):
    data: dict[str, Any]
    missing: list[str]
    confidence: float
    profile: str | None = None
    profile_version: int | None = None


class InspectResponse(Outcome):
    document: dict[str, Any]
    profile: dict[str, Any] | None = None


class RenderResponse(Outcome):
    headers: dict[str, str]
    body: str
    body_b64: bool
    screenshot: str | None = None
    console: list[dict[str, Any]] = Field(default_factory=list)
    failed_requests: list[dict[str, Any]] = Field(default_factory=list)
    blocked_requests: list[str] = Field(default_factory=list)
    downloads: list[dict[str, Any]] = Field(default_factory=list)


class BatchRequest(BaseModel):
    action: Action = "fetch"
    requests: list[dict[str, Any]] = Field(min_length=1)
    concurrency: int = Field(8, ge=1, le=32)


class BatchItem(BaseModel):
    position: int
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None


class BatchResponse(BaseModel):
    total: int
    succeeded: int
    failed: int
    items: list[BatchItem]


class JobRequest(BaseModel):
    action: Action = "fetch"
    requests: list[dict[str, Any]] = Field(min_length=1)
    webhook: str | None = None


class ScheduleRequest(JobRequest):
    every_seconds: int = Field(ge=60, le=31 * 86400)


class Job(BaseModel):
    id: str
    action: str
    status: str
    total: int
    done: int
    failed: int
    created_at: float
    updated_at: float
    error: str | None = None
    items: list[dict[str, Any]] | None = None


class CaptchaRequest(BaseModel):
    type: Literal[
        "recaptcha_v2", "recaptcha_v3", "hcaptcha", "turnstile", "image", "aws_waf_grid"
    ]
    sitekey: str | None = None
    page_url: str | None = None
    image: str | None = None
    images: list[str] | None = None
    question: str | None = None
    min_score: float | None = None
    action: str | None = None
    cdata: str | None = None
    enterprise: bool = False
    invisible: bool = False
    proxy: str | None = None


class ProxyEntry(BaseModel):
    proxy: str
    tier: Literal["user", "managed"] = "user"
    region: str | None = None


class CookieImport(BaseModel):
    cookies: list[dict[str, Any]] = Field(min_length=1, max_length=500)


class ProfileBody(BaseModel):
    rules: dict[str, str]
    host_pattern: str | None = None


class Budget(BaseModel):
    rps: float = Field(gt=0, le=1000)
    burst: int = Field(ge=1, le=10000)


class HandoffResolution(BaseModel):
    status: Literal["resolved", "dismissed"] = "resolved"
    note: str = ""
