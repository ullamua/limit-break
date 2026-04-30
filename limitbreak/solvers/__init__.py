"""Optional fallback solvers for hard challenges.

The fetcher tries plain `curl_cffi` (with browser TLS fingerprints + proxy
rotation) first. If a request looks like it hit a Cloudflare / DDoS-Guard
challenge page, it falls back through the chain below in order:

  1. FlareSolverr — if `LIMITBREAK_FLARESOLVERR_URL` is set and reachable.
  2. Browser solver (Patchright preferred, Playwright fallback) — if
     `LIMITBREAK_ENABLE_BROWSER_SOLVER=true` and the package is installed.

Both are optional. The default install is dependency-free at runtime.
"""

from .flaresolverr import flaresolverr_fetch, flaresolverr_available
from .browser import browser_solver_fetch, browser_solver_available

__all__ = [
    "flaresolverr_fetch",
    "flaresolverr_available",
    "browser_solver_fetch",
    "browser_solver_available",
]
