"""Which destinations the gateway may connect to. Unknown means no."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from .config import settings

# Ranges that are not marked private by every Python version but must stay unreachable.
EXTRA_BLOCKED = [
    ipaddress.ip_network(value)
    for value in ("100.64.0.0/10", "192.88.99.0/24", "64:ff9b::/96", "64:ff9b:1::/48",
                  "2002::/16", "2001::/32")
]


class BlockedTarget(ValueError):
    pass


class Unresolvable(BlockedTarget):
    pass


@dataclass(frozen=True)
class Target:
    url: str
    scheme: str
    host: str
    port: int
    addresses: tuple[str, ...]

    @property
    def pin(self) -> str | None:
        """A curl RESOLVE entry, so the connection goes to the address that was checked."""
        if not self.addresses or _as_ip(self.host) is not None:
            return None
        listed = ",".join(f"[{ip}]" if ":" in ip else ip for ip in self.addresses)
        return f"{_ascii_host(self.host)}:{self.port}:{listed}"


def _ascii_host(host: str) -> str:
    try:
        return host.encode("idna").decode()
    except UnicodeError:
        return host


def _as_ip(value: str):
    try:
        return ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return None


def is_public_ip(address: str) -> bool:
    ip = _as_ip(address)
    if ip is None:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped:
        ip = mapped
    if any(ip in network for network in EXTRA_BLOCKED if network.version == ip.version):
        return False
    return ip.is_global and not ip.is_multicast


def resolve(host: str, port: int) -> tuple[str, ...]:
    """Every address a name has. Raises Unresolvable instead of guessing."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise Unresolvable(f"could not resolve {host}") from error
    addresses = tuple(dict.fromkeys(info[4][0] for info in found))
    if not addresses:
        raise Unresolvable(f"could not resolve {host}")
    return addresses


def tidy_url(url: str) -> str:
    """Accept the stray spaces that callers commonly leave in URLs."""
    return url.strip().replace(" ", "%20")


def parse_target(url: str) -> Target:
    """Validate the shape of a URL without looking up its name."""
    if any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise BlockedTarget("URL contains control characters")
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as error:
        raise BlockedTarget(f"invalid URL: {error}") from error
    if scheme not in {"http", "https"}:
        raise BlockedTarget("only http and https URLs are allowed")
    # Parsers disagree on backslashes and repeated @ before the path, so never allow them.
    if not parts.hostname or "\\" in parts.netloc or parts.netloc.count("@") > 1:
        raise BlockedTarget("URL has no valid host")
    return Target(url, scheme, parts.hostname, port, ())


def check_target(url: str) -> Target:
    """Return where to connect, or raise BlockedTarget. Blocks on DNS."""
    target = parse_target(url)
    if settings.allow_private_targets:
        return target
    addresses = resolve(target.host, target.port)
    if not all(is_public_ip(address) for address in addresses):
        raise BlockedTarget(
            f"{target.host} is a private or local address "
            "(set LIMITBREAK_ALLOW_PRIVATE_TARGETS=true to allow it)"
        )
    return Target(url, target.scheme, target.host, target.port, addresses)
