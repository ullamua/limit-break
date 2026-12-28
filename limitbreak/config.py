from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_db_path() -> str:
    if os.path.isdir("/data") and os.access("/data", os.W_OK):
        return "/data/limitbreak.db"
    return str(Path.cwd() / "limitbreak.db")


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    """Every option is an environment variable prefixed with LIMITBREAK_."""

    model_config = SettingsConfigDict(
        env_prefix="LIMITBREAK_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = ""
    port: int = 8080
    log_level: str = "info"
    request_max_body_bytes: int = 25 * 1024 * 1024

    api_keys: str = ""
    admin_key: str = ""
    cors_origins: str = ""
    allow_private_targets: bool = False
    verify_tls: bool = True

    db_path: str = ""
    sessions_enabled: bool = True
    log_retention_days: int = 7
    cache_max_body_bytes: int = 5 * 1024 * 1024
    cache_sweep_seconds: int = 300

    enable_free_proxies: bool = True
    free_proxy_refresh_seconds: int = 1800
    proxy_health_timeout: float = 6.0
    proxy_health_concurrency: int = 60
    proxy_health_batch: int = 300
    proxy_health_recheck_seconds: int = 600
    user_proxies: str = ""
    direct_fallback: bool = True

    request_timeout: float = 25.0
    max_concurrency: int = 100
    max_retries: int = 5
    retry_backoff_base: float = 0.6
    retry_backoff_cap: float = 12.0
    per_host_rps: float = 4.0
    per_host_burst: int = 10
    follow_redirects: bool = True

    flaresolverr_url: str = ""
    flaresolverr_timeout: int = 60
    enable_browser_solver: bool = False
    browser_solver_timeout: int = 45
    browser_solver_headless: bool = True

    captcha_provider: str = ""
    captcha_api_key: str = ""
    captcha_timeout: int = 150
    captcha_proxy: str = ""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.db_path:
            self.db_path = _default_db_path()
        # Without API keys the gateway stays on this machine unless told otherwise.
        if not self.host:
            self.host = "0.0.0.0" if self.api_key_set else "127.0.0.1"

    @property
    def api_key_set(self) -> set[str]:
        return set(_split(self.api_keys))

    @property
    def user_proxy_list(self) -> list[str]:
        return _split(self.user_proxies)

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins:
            return _split(self.cors_origins)
        # Any origin is fine once callers have to present a key.
        return ["*"] if self.api_key_set else []

    @property
    def admin_enabled(self) -> bool:
        # Placeholder values copied from examples must never unlock admin routes.
        return bool(self.admin_key) and not self.admin_key.startswith("changeme")


settings = Settings()
