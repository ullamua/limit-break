from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _default_db_path() -> str:
    if os.path.isdir("/data") and os.access("/data", os.W_OK):
        return "/data/limitbreak.db"
    return str(Path.cwd() / "limitbreak.db")


def split_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    """Every option is an environment variable prefixed with LIMITBREAK_."""

    model_config = SettingsConfigDict(
        env_prefix="LIMITBREAK_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Access
    host: str = ""
    port: int = 8080
    log_level: str = "info"
    api_keys: str = ""
    admin_key: str = ""
    cors_origins: str = ""
    allow_open: bool = False
    per_key_rps: float = 0.0
    request_max_body_bytes: int = 25 * 1024 * 1024

    # Safety
    allow_private_targets: bool = False
    verify_tls: bool = True
    secret_key: str = ""
    log_retention_days: int = 7
    debug_log_urls: bool = False

    # Storage
    db_path: str = ""
    database_url: str = ""
    redis_url: str = ""
    sessions_enabled: bool = True
    session_ttl_days: int = 30
    cache_max_body_bytes: int = 5 * 1024 * 1024
    cache_sweep_seconds: int = 300

    # Proxies
    user_proxies: str = ""
    managed_proxies: str = ""
    enable_free_proxies: bool = False
    direct_fallback: bool = True
    free_proxy_refresh_seconds: int = 1800
    proxy_health_timeout: float = 8.0
    proxy_health_concurrency: int = 60
    proxy_health_batch: int = 300
    proxy_health_recheck_seconds: int = 600
    proxy_max_concurrency: int = 16

    # Requests
    request_timeout: float = 25.0
    total_timeout: float = 90.0
    max_concurrency: int = 100
    max_retries: int = 5
    retry_backoff_base: float = 0.6
    retry_backoff_cap: float = 12.0
    per_host_rps: float = 4.0
    per_host_burst: int = 10
    follow_redirects: bool = True
    max_response_bytes: int = 25 * 1024 * 1024
    default_profile: str = "chrome142"
    accept_language: str = "en-US,en;q=0.9"
    breaker_failures: int = 10
    breaker_cooldown: float = 30.0

    # Browser and other fallbacks
    enable_browser_solver: bool = False
    browser_solver_timeout: int = 45
    browser_solver_headless: bool = True
    browser_executable: str = ""
    # Open a window on this desktop when a site asks for a person.
    handoff_window: bool = False
    handoff_timeout: int = 180
    handoff_keep_open: bool = False  # wait for the window to be closed, for logging in
    browser_worker_url: str = ""
    browser_worker_token: str = ""
    browser_max_pages: int = 4
    browser_recycle_after: int = 50
    browser_max_download_bytes: int = 10 * 1024 * 1024
    flaresolverr_url: str = ""
    flaresolverr_timeout: int = 60
    captcha_provider: str = ""
    captcha_api_key: str = ""
    captcha_timeout: int = 150
    captcha_proxy: str = ""

    # Jobs and processing
    job_workers: int = 2
    job_item_concurrency: int = 4
    job_retention_days: int = 7
    webhook_secret: str = ""
    batch_max_urls: int = 50
    job_max_urls: int = 1000
    enable_ocr: bool = False
    enable_transcription: bool = False
    transcription_model: str = "base"
    max_document_pages: int = 200
    max_image_pixels: int = 25_000_000
    max_media_seconds: int = 1800
    plugins: str = ""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.db_path:
            self.db_path = _default_db_path()
        # Without API keys the gateway stays on this machine unless told otherwise.
        if not self.host:
            self.host = "0.0.0.0" if self.api_key_set else "127.0.0.1"

    @property
    def api_key_set(self) -> set[str]:
        return set(split_list(self.api_keys))

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins:
            return split_list(self.cors_origins)
        # Any origin is fine once callers have to present a key.
        return ["*"] if self.api_key_set else []

    @property
    def admin_enabled(self) -> bool:
        # Placeholder values copied from examples must never unlock admin routes.
        return bool(self.admin_key) and not self.admin_key.startswith("changeme")

    def startup_problem(self, host: str) -> str | None:
        if host not in LOOPBACK and not self.api_key_set and not self.allow_open:
            return (
                f"refusing to listen on {host} without authentication. Set LIMITBREAK_API_KEYS, "
                "or LIMITBREAK_ALLOW_OPEN=true if something else protects this port."
            )
        return None


settings = Settings()
