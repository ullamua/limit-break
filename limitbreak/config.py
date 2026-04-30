from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_db_path() -> str:
    """Pick a writable default DB location.

    Prefers ``/data/limitbreak.db`` (Docker-friendly) when ``/data`` is writable,
    otherwise falls back to a path inside the current working directory.
    """
    if os.path.isdir("/data") and os.access("/data", os.W_OK):
        return "/data/limitbreak.db"
    return str(Path.cwd() / "limitbreak.db")


class Settings(BaseSettings):
    """All configuration is environment-driven.

    Variables are prefixed with ``LIMITBREAK_``. A ``.env`` file in the working
    directory is loaded automatically. Legacy ``PROXYFORGE_`` env vars are NOT
    read — set ``LIMITBREAK_*`` instead.
    """

    model_config = SettingsConfigDict(
        env_prefix="LIMITBREAK_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- Storage ----
    db_path: str = ""  # resolved in __init__
    sessions_enabled: bool = True

    # ---- Auth ----
    # Comma-separated list. If empty, the API is open (NOT recommended in prod).
    api_keys: str = ""
    admin_key: str = "changeme-admin"
    # Allow CORS from anywhere by default so the dashboard / browser tools work.
    cors_origins: str = "*"

    # ---- Proxy pool ----
    enable_free_proxies: bool = True
    free_proxy_refresh_seconds: int = 1800  # 30 min
    proxy_health_timeout: float = 6.0
    proxy_health_concurrency: int = 60
    proxy_health_batch: int = 300
    proxy_health_recheck_seconds: int = 600
    user_proxies: str = ""  # comma-separated http(s)/socks4/socks5 URLs
    direct_fallback: bool = True  # if pool empty, fall back to gateway IP

    # ---- Request behavior ----
    default_impersonate: str = "chrome131"
    request_timeout: float = 25.0
    max_retries: int = 5
    retry_backoff_base: float = 0.6  # seconds, multiplied by 2**attempt
    retry_backoff_cap: float = 12.0  # seconds — never sleep longer than this
    per_host_rps: float = 4.0  # token-bucket refill rate (req/sec/host)
    per_host_burst: int = 10  # token-bucket capacity per host
    follow_redirects: bool = True

    # ---- Cache ----
    cache_max_body_bytes: int = 5 * 1024 * 1024  # don't cache >5MB bodies
    cache_sweep_seconds: int = 300

    # ---- Solvers (optional fallback chain for hard challenges) ----
    # FlareSolverr URL, e.g. http://localhost:8191. Empty = disabled.
    flaresolverr_url: str = ""
    flaresolverr_timeout: int = 60
    # Patchright/Playwright stealth fallback. Requires `pip install limitbreak[browser]`.
    enable_browser_solver: bool = False
    browser_solver_timeout: int = 45
    browser_solver_headless: bool = True

    # ---- Optional paid CAPTCHA solving (OFF by default; costs real money) ----
    # Provider: "" (disabled), "2captcha", "capsolver", or "anticaptcha".
    # See limitbreak/solvers/captcha.py for the full doc.
    captcha_provider: str = ""
    captcha_api_key: str = ""

    # ---- Server ----
    host: str = "0.0.0.0"
    port: int = 8080
    log_level: str = "info"
    request_max_body_bytes: int = 25 * 1024 * 1024  # 25 MB POST bodies

    def __init__(self, **kw):
        super().__init__(**kw)
        if not self.db_path:
            object.__setattr__(self, "db_path", _default_db_path())

    # ---- Helpers ----
    @property
    def api_key_set(self) -> set[str]:
        return {k.strip() for k in self.api_keys.split(",") if k.strip()}

    @property
    def user_proxy_list(self) -> list[str]:
        return [p.strip() for p in self.user_proxies.split(",") if p.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins.strip() == "*":
            return ["*"]
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
