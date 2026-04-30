"""limit-break — self-hosted scraping & API gateway that defeats blocks.

Features:
  - Browser-grade TLS / JA3 / JA4 / HTTP/2 fingerprints (curl_cffi).
  - Auto-rotating free proxy pool (5+ public sources, health-checked).
  - Per-domain cookie jars + sticky sessions.
  - Per-host token-bucket rate limiter.
  - Automatic Cloudflare / DDoS-Guard challenge fallback via:
        1. curl_cffi with browser fingerprint
        2. FlareSolverr (if reachable)
        3. Patchright / Playwright stealth (if installed)
  - HTML extraction (CSS selectors, XPath, regex) → JSON.
  - Built-in web dashboard for monitoring & live request testing.
  - Drop-in transparent proxy mode: just prefix the URL.
  - Free, unlimited, self-hostable. No paid services required.
"""

__version__ = "1.0.0"
__all__ = ["__version__"]
