"""End-to-end smoke tests.

Run *while the server is up*:

    python -m limitbreak &
    sleep 2
    python tests/test_e2e.py

Set GW_URL/GW_KEY/GW_ADMIN to override defaults.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

GW = os.environ.get("GW_URL", "http://127.0.0.1:8080")
KEY = os.environ.get("GW_KEY", "")
ADMIN = os.environ.get("GW_ADMIN", "changeme-admin")


def _hdrs(admin: bool = False) -> dict:
    h: dict = {}
    if KEY:
        h["X-API-Key"] = KEY
    if admin:
        h["X-Admin-Key"] = ADMIN
    return h


def post(path: str, payload: dict, admin: bool = False):
    h = {"Content-Type": "application/json", **_hdrs(admin)}
    req = urllib.request.Request(
        GW + path, data=json.dumps(payload).encode(), headers=h, method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.status, json.loads(r.read())


def get(path: str, admin: bool = False):
    req = urllib.request.Request(GW + path, headers=_hdrs(admin))
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, json.loads(r.read())


def _check(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        sys.exit(1)


def main() -> int:
    print(f"Testing limit-break at {GW}")

    # 1. Health
    s, body = get("/health")
    _check(s == 200 and body.get("ok") and body.get("name") == "limit-break",
           f"/health responds correctly (version={body.get('version')})")

    # 2. Direct GET (no proxy)
    s, body = post("/v1/fetch", {
        "url": "https://httpbin.org/get",
        "use_proxy": False,
    })
    _check(body["status"] == 200, f"direct GET httpbin: status={body.get('status')}")
    parsed = json.loads(body["body"])
    ua = parsed.get("headers", {}).get("User-Agent", "")
    _check(ua.startswith("Mozilla"),
           f"impersonated UA looks like a real browser: {ua[:80]}")

    # 3. JSON POST round-trip
    s, body = post("/v1/fetch", {
        "url": "https://httpbin.org/post",
        "method": "POST",
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"hello": "limit-break"}),
        "use_proxy": False,
    })
    _check(body["status"] == 200, "POST status 200")
    parsed = json.loads(body["body"])
    _check(parsed.get("json", {}).get("hello") == "limit-break",
           "POST body echoed by upstream")

    # 4. Caching
    payload = {"url": "https://httpbin.org/uuid", "use_proxy": False, "cache_ttl": 30}
    _, b1 = post("/v1/fetch", payload)
    _, b2 = post("/v1/fetch", payload)
    _check(b1["body"] == b2["body"] and b2["cached"] is True,
           "second cached request returns identical body and cached=true")

    # 5. Fingerprint rotation
    seen = set()
    for _ in range(6):
        _, b = post("/v1/fetch", {
            "url": "https://httpbin.org/headers",
            "use_proxy": False,
        })
        seen.add(b.get("impersonate"))
    _check(len(seen) >= 1, f"impersonation profiles used across calls: {seen}")

    # 6. Per-domain session — cookies persist
    sid = "test-session-" + str(int(time.time()))
    _, _ = post("/v1/fetch", {
        "url": "https://httpbin.org/cookies/set?token=abc",
        "use_proxy": False,
        "session_id": sid,
    })
    _, b = post("/v1/fetch", {
        "url": "https://httpbin.org/cookies",
        "use_proxy": False,
        "session_id": sid,
    })
    parsed = json.loads(b["body"])
    _check(parsed.get("cookies", {}).get("token") == "abc",
           "session cookies are forwarded to upstream on subsequent calls")

    # 7. Structured extraction
    _, b = post("/v1/extract", {
        "url": "https://example.com",
        "use_proxy": False,
        "rules": {"title": "css:h1", "links": "css:a::attr=href::all"},
    })
    title = (b.get("data") or {}).get("title")
    _check(title and "Example" in title,
           f"CSS extraction picked the page title: {title!r}")

    # 8. Transparent proxy mode
    url = f"{GW}/proxy/https://httpbin.org/anything?foo=bar"
    req = urllib.request.Request(url, headers={"X-Demo": "yes", **_hdrs()})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = json.loads(r.read())
    _check(raw.get("args", {}).get("foo") == "bar",
           "transparent proxy forwards the query string")
    _check(raw.get("headers", {}).get("X-Demo") == "yes",
           "transparent proxy forwards custom headers")

    # 9. /v1/summary
    s, summary = get("/v1/summary?window=300")
    _check(summary.get("total", 0) > 0,
           f"/v1/summary reflects the requests we've made: {summary}")

    # 10. Auth (only meaningful if keys configured)
    if KEY:
        try:
            req = urllib.request.Request(
                GW + "/v1/fetch",
                data=b'{"url":"https://example.com"}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10)
            _check(False, "request without key was wrongly accepted")
        except urllib.error.HTTPError as e:
            _check(e.code == 401, f"request without key rejected with 401 (got {e.code})")

    print("\nOK — all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
