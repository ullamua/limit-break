"""Optional fallbacks for pages that a plain request cannot load."""

from .browser import browser_solver_available, browser_solver_fetch
from .flaresolverr import flaresolverr_available, flaresolverr_fetch

__all__ = [
    "flaresolverr_fetch",
    "flaresolverr_available",
    "browser_solver_fetch",
    "browser_solver_available",
]
