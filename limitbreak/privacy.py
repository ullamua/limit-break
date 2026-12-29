"""Redaction of secrets before they are stored or shown, and encryption at rest."""

from __future__ import annotations

import base64
import hashlib
import os
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from cryptography.fernet import Fernet, InvalidToken

from .config import settings

SENSITIVE_NAME = re.compile(
    r"(pass|pwd|secret|token|key|auth|sig|session|sid|jwt|cred|cookie|code|otp|nonce|ticket)",
    re.IGNORECASE,
)
LONG_OPAQUE = re.compile(r"^[A-Za-z0-9_\-.=+/]{32,}$")
URL_IN_TEXT = re.compile(r"\b(?:https?|socks4a?|socks5h?)://[^\s'\"<>]+", re.IGNORECASE)
HIDDEN = "***"


def redact_url(url: str | None) -> str | None:
    """Drop credentials and anything that looks like a secret from a URL."""
    if not url or settings.debug_log_urls:
        return url
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
        if "@" in netloc:
            netloc = f"{HIDDEN}@{netloc.rsplit('@', 1)[1]}"
        query = [
            (name, HIDDEN if value and (SENSITIVE_NAME.search(name) or LONG_OPAQUE.match(value))
             else value)
            for name, value in parse_qsl(parts.query, keep_blank_values=True)
        ]
        path = "/".join(
            HIDDEN if len(piece) >= 40 and LONG_OPAQUE.match(piece) else piece
            for piece in parts.path.split("/")
        )
        return urlunsplit((parts.scheme, netloc, path, urlencode(query, safe="*"), ""))
    except ValueError:
        return HIDDEN


def redact_proxy(url: str | None) -> str | None:
    """Proxy credentials are hidden even when debug logging is on."""
    if not url or "@" not in url:
        return url
    scheme, _, rest = url.rpartition("://")
    host = rest.rsplit("@", 1)[1]
    return f"{scheme or 'http'}://{HIDDEN}@{host}"


def redact_text(text: str | None) -> str | None:
    if not text:
        return text

    def clean(match: re.Match) -> str:
        found = match.group(0)
        if found.lower().startswith("socks") or "@" in found:
            found = redact_proxy(found) or ""
        return redact_url(found) or ""

    return URL_IN_TEXT.sub(clean, text)


def fingerprint(api_key: str | None) -> str:
    """A stable owner id for an API key. The key itself is never stored."""
    if not api_key:
        return "local"
    return hashlib.sha256(api_key.encode()).hexdigest()[:16]


_cipher: Fernet | None = None


def _load_secret() -> bytes:
    if settings.secret_key:
        return settings.secret_key.encode()
    if settings.database_url:
        raise RuntimeError("set LIMITBREAK_SECRET_KEY when LIMITBREAK_DATABASE_URL is used")
    path = Path(settings.db_path + ".key")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(handle, "wb") as file:
            file.write(Fernet.generate_key())
    return path.read_bytes().strip()


def cipher() -> Fernet:
    global _cipher
    if _cipher is None:
        digest = hashlib.sha256(_load_secret()).digest()
        _cipher = Fernet(base64.urlsafe_b64encode(digest))
    return _cipher


def seal(text: str) -> str:
    return cipher().encrypt(text.encode()).decode()


def unseal(token: str) -> str | None:
    """None when the value was written with a different secret."""
    try:
        return cipher().decrypt(token.encode()).decode()
    except InvalidToken:
        return None
