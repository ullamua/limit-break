"""Start the gateway (python -m limitbreak), then run this file."""

from __future__ import annotations

import json
import os
import urllib.request

GATEWAY = os.environ.get("LIMITBREAK_URL", "http://127.0.0.1:8080")
API_KEY = os.environ.get("LIMITBREAK_API_KEY", "")


def post(path: str, payload: dict) -> dict:
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["X-API-Key"] = API_KEY
    request = urllib.request.Request(
        GATEWAY + path, data=json.dumps(payload).encode(), headers=headers
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


if __name__ == "__main__":
    page = post("/v1/fetch", {"url": "https://example.com", "use_proxy": False})
    print("status:", page["status"], "ms:", round(page["ms"]))

    data = post("/v1/extract", {
        "url": "https://example.com",
        "use_proxy": False,
        "rules": {"title": "css:title", "text": "css:p"},
    })
    print("extracted:", data["data"])
