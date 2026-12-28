"""Rules for which URLs the gateway may visit and how secrets are shown."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

from .config import settings


class BlockedTarget(ValueError):
    pass


def is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped:
        ip = mapped
    return ip.is_global and not ip.is_multicast


def tidy_url(url: str) -> str:
    """Accept the stray spaces that callers commonly leave in URLs."""
    return url.strip().replace(" ", "%20")


def check_target(url: str) -> None:
    """Raise BlockedTarget unless the URL is safe to request. Blocks on DNS."""
    if any(ord(char) <= 32 for char in url):
        raise BlockedTarget("URL contains control characters")
    try:
        parts = urlsplit(url)
        port = parts.port or 80
    except ValueError as error:
        raise BlockedTarget(f"invalid URL: {error}") from error
    if parts.scheme.lower() not in {"http", "https"}:
        raise BlockedTarget("only http and https URLs are allowed")
    # Parsers disagree on backslashes before the path, so never allow them there.
    if not parts.hostname or "\\" in parts.netloc:
        raise BlockedTarget("URL has no valid host")
    if settings.allow_private_targets:
        return

    try:
        found = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return  # unresolvable names fail on their own when requested
    if not all(is_public_ip(info[4][0]) for info in found):
        raise BlockedTarget(
            f"{parts.hostname} is a private or local address "
            "(set LIMITBREAK_ALLOW_PRIVATE_TARGETS=true to allow it)"
        )


def redact_proxy(url: str | None) -> str | None:
    if not url or "@" not in url:
        return url
    parts = urlsplit(url)
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, f"***@{host}", parts.path, "", ""))
