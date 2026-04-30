"""Unit tests that don't need a running server.

Run with:
    python tests/test_unit.py
"""

from __future__ import annotations

import os
import sys
import tempfile

# Force a writable DB before any module loads it.
os.environ["LIMITBREAK_DB_PATH"] = os.path.join(
    tempfile.gettempdir(), "limitbreak-unit.db"
)
os.environ["LIMITBREAK_ENABLE_FREE_PROXIES"] = "false"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from limitbreak.extractor import extract  # noqa: E402
from limitbreak.fetcher import _detect_challenge, _cache_key, _merge_cookies  # noqa: E402
from limitbreak.proxies import _normalize  # noqa: E402


def _check(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        sys.exit(1)


def test_proxy_normalize() -> None:
    _check(_normalize("1.2.3.4:8080") == "http://1.2.3.4:8080",
           "_normalize adds default scheme")
    _check(_normalize("socks5://1.2.3.4:1080") == "socks5://1.2.3.4:1080",
           "_normalize keeps socks5")
    _check(_normalize("not a proxy") is None, "_normalize rejects garbage")
    _check(_normalize("# comment") is None, "_normalize skips comments")
    _check(_normalize("ftp://1.2.3.4:21") is None,
           "_normalize rejects unsupported schemes")


def test_challenge_detection() -> None:
    _check(_detect_challenge(403, b"<html>Just a moment...<script>...", {}),
           "detects classic Cloudflare interstitial")
    _check(_detect_challenge(503, b"x" * 50, {"cf-mitigated": "challenge"}),
           "detects via cf-mitigated header")
    _check(not _detect_challenge(200, b"<html>ok</html>", {}),
           "200 OK is not a challenge")
    _check(not _detect_challenge(404, b"not found", {}),
           "404 is not a challenge")


def test_cache_key_stable() -> None:
    a = _cache_key("GET", "https://x.com/?a=1", b"")
    b = _cache_key("GET", "https://x.com/?a=1", b"")
    _check(a == b, "cache key is deterministic")
    _check(_cache_key("GET", "https://x.com/?a=1", b"")
           != _cache_key("POST", "https://x.com/?a=1", b""),
           "method changes the cache key")


def test_merge_cookies() -> None:
    out = _merge_cookies({}, "session=abc; Path=/; HttpOnly, theme=dark; Path=/")
    _check(out.get("session") == "abc" and out.get("theme") == "dark",
           f"_merge_cookies parsed two cookies: {out}")


def test_extractor_css_fallback() -> None:
    html = (
        "<html><body><h1>Hello</h1>"
        "<a href='/a'>A</a><a href='/b'>B</a></body></html>"
    )
    out = extract(html, {
        "title": "css:h1",
        "links": "css:a::attr=href::all",
    }, base_url="https://example.com")
    _check(out["title"] == "Hello", f"CSS extracts title: {out!r}")
    _check(isinstance(out["links"], list) and len(out["links"]) == 2,
           f"CSS extracts list of links: {out!r}")


def test_extractor_regex() -> None:
    out = extract("price: $19.99 today", {"price": r"regex:\$([0-9.]+)"})
    _check(out["price"] == "19.99", f"regex extracts capture group: {out!r}")


def main() -> int:
    test_proxy_normalize()
    test_challenge_detection()
    test_cache_key_stable()
    test_merge_cookies()
    test_extractor_css_fallback()
    test_extractor_regex()
    print("\nOK — unit tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
