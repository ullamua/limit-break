"""Small client for a limit-break gateway. Standard library only."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote, urlencode

__version__ = "2.0.0"
FINISHED = ("completed", "failed", "cancelled")


class LimitBreakError(Exception):
    """The gateway refused the call. The site's own status is in the reply, not here."""

    def __init__(self, status: int, detail: Any):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


class LimitBreak:
    def __init__(self, url: str = "http://127.0.0.1:8080", api_key: str | None = None,
                 timeout: float = 120.0):
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def request(self, method: str, path: str, body: dict | None = None,
                query: dict | None = None) -> Any:
        url = self.url + path
        if query:
            url += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as reply:
                return json.loads(reply.read())
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", "replace")
            try:
                text = json.loads(text)["detail"]
            except (ValueError, KeyError, TypeError):
                pass
            raise LimitBreakError(error.code, text) from None

    def health(self) -> dict:
        return self.request("GET", "/health")

    def fetch(self, url: str, **options) -> dict:
        return self.request("POST", "/v1/fetch", {"url": url, **options})

    def extract(self, url: str, rules: dict | None = None, **options) -> dict:
        return self.request("POST", "/v1/extract", {"url": url, "rules": rules or {}, **options})

    def inspect(self, url: str, **options) -> dict:
        return self.request("POST", "/v1/inspect", {"url": url, **options})

    def render(self, url: str, **options) -> dict:
        return self.request("POST", "/v1/render", {"url": url, **options})

    def batch(self, requests: list[dict], action: str = "fetch", concurrency: int = 8) -> dict:
        return self.request("POST", "/v1/batch", {
            "action": action, "requests": requests, "concurrency": concurrency})

    def submit(self, requests: list[dict], action: str = "fetch",
               webhook: str | None = None) -> dict:
        return self.request("POST", "/v1/jobs", {
            "action": action, "requests": requests, "webhook": webhook})

    def job(self, job_id: str, offset: int = 0, limit: int = 50) -> dict:
        return self.request("GET", f"/v1/jobs/{quote(job_id)}",
                            query={"offset": offset, "limit": limit})

    def cancel(self, job_id: str) -> dict:
        return self.request("POST", f"/v1/jobs/{quote(job_id)}/cancel")

    def wait(self, job_id: str, every: float = 1.0, timeout: float = 600.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            job = self.job(job_id)
            if job["status"] in FINISHED:
                return job
            if time.monotonic() > deadline:
                raise TimeoutError(f"job {job_id} is still {job['status']}")
            time.sleep(every)
