"""Minimal example showing every common use of limit-break from Python.

Run alongside the gateway:
    python -m limitbreak &
    python examples/python_client.py
"""

from __future__ import annotations

import json
import os
import urllib.request

GATEWAY = os.environ.get("LIMITBREAK_URL", "http://127.0.0.1:8080")
API_KEY = os.environ.get("LIMITBREAK_API_KEY", "")


def _post(path: str, payload: dict) -> dict:
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["X-API-Key"] = API_KEY
    req = urllib.request.Request(
        GATEWAY + path, data=json.dumps(payload).encode(),
        headers=headers, method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def fetch(url: str, **kw):
    """JSON fetch — most flexible, returns the upstream body + metadata."""
    return _post("/v1/fetch", {"url": url, **kw})


def extract(url: str, rules: dict, **kw):
    """Fetch a page and pull structured data out of it."""
    return _post("/v1/extract", {"url": url, "rules": rules, **kw})


if __name__ == "__main__":
    # 1. Plain GET (no proxy needed for this example)
    res = fetch("https://httpbin.org/headers", use_proxy=False)
    print("status:", res["status"], "ms:", round(res["ms"], 1))

    # 2. POST with JSON
    res = fetch("https://httpbin.org/post", method="POST",
                headers={"Content-Type": "application/json"},
                body=json.dumps({"hello": "limit-break"}),
                use_proxy=False)
    print("post echo:", json.loads(res["body"])["json"])

    # 3. Caching — second call comes back instantly with cached=true
    res1 = fetch("https://httpbin.org/uuid", use_proxy=False, cache_ttl=60)
    res2 = fetch("https://httpbin.org/uuid", use_proxy=False, cache_ttl=60)
    print("cached?", res2["cached"], "same body?", res1["body"] == res2["body"])

    # 4. Sticky session — cookies persist across calls with same session_id
    res = fetch("https://httpbin.org/cookies/set?token=abc",
                use_proxy=False, session_id="my-session")
    res = fetch("https://httpbin.org/cookies",
                use_proxy=False, session_id="my-session")
    print("session cookies seen by upstream:",
          json.loads(res["body"])["cookies"])

    # 5. Structured extraction (requires `pip install selectolax` for CSS,
    #    or `pip install lxml` for XPath).
    res = extract("https://example.com", {
        "title": "css:h1",
        "links": "css:a::attr=href::all",
    }, use_proxy=False)
    print("extracted:", res["data"])
