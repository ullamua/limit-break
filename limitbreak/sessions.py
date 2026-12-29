"""Sessions: one owner's cookies, client profile and route, encrypted at rest."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

from .config import settings
from .db import db
from .privacy import seal, unseal

log = logging.getLogger("limitbreak.sessions")

VALID_ID = re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")


@dataclass
class Session:
    owner: str
    session_id: str
    profile: str
    language: str
    proxy: str | None = None
    cookies: list[dict] = field(default_factory=list)
    created_at: float = 0.0
    last_used_at: float = 0.0
    expires_at: float = 0.0


def clean_cookie(cookie: dict) -> dict:
    name, domain = str(cookie.get("name") or ""), str(cookie.get("domain") or "").lower()
    if not name or not domain.lstrip("."):
        raise ValueError("every cookie needs a name and a domain")
    expires = cookie.get("expires")
    return {
        "name": name,
        "value": str(cookie.get("value") or ""),
        "domain": domain,
        "path": str(cookie.get("path") or "/"),
        "secure": bool(cookie.get("secure")),
        "expires": float(expires) if expires and float(expires) > 0 else None,
    }


def _identity(cookie: dict) -> tuple[str, str, str]:
    return cookie["name"], cookie["domain"], cookie["path"]


def _live(cookies: list[dict]) -> list[dict]:
    now = time.time()
    return [c for c in cookies if not c.get("expires") or c["expires"] > now]


def _from_row(row: dict) -> Session:
    cookies: list[dict] = []
    text = unseal(row["cookies"])
    if text is None:
        log.warning("session cookies were sealed with another secret and are ignored")
    else:
        cookies = _live(json.loads(text))
    return Session(row["owner"], row["session_id"], row["profile"], row["language"],
                   row["proxy"], cookies, row["created_at"], row["last_used_at"],
                   row["expires_at"])


def find(owner: str, session_id: str) -> Session | None:
    row = db.one("SELECT * FROM sessions WHERE owner = ? AND session_id = ? AND expires_at > ?",
                 (owner, session_id, time.time()))
    return _from_row(row) if row else None


def load(owner: str, session_id: str, profile: str | None = None,
         language: str | None = None) -> Session:
    """Fetch or create a session. Profile and language only change when asked."""
    if not VALID_ID.match(session_id):
        raise ValueError("session_id may use letters, digits and _.:@- (128 at most)")
    existing = find(owner, session_id) if settings.sessions_enabled else None
    if existing:
        existing.profile = profile or existing.profile
        existing.language = language or existing.language
        return existing
    now = time.time()
    return Session(owner, session_id, profile or settings.default_profile,
                   language or settings.accept_language, created_at=now, last_used_at=now,
                   expires_at=now + settings.session_ttl_days * 86400)


def save(session: Session, sent: list[dict] | None = None,
         held: list[dict] | None = None) -> None:
    """Store a session, applying only what changed between sent and held cookies.

    Requests sharing a session can overlap, so the stored jar is merged, not replaced.
    """
    if not settings.sessions_enabled:
        return
    now = time.time()
    with db.tx():
        current = find(session.owner, session.session_id)
        jar = {_identity(c): c for c in (current.cookies if current else session.cookies)}
        if sent is not None and held is not None:
            before = {_identity(c): c["value"] for c in sent}
            after = {_identity(c): c for c in held}
            for key in before.keys() - after.keys():
                jar.pop(key, None)
            for key, cookie in after.items():
                if before.get(key) != cookie["value"]:
                    jar[key] = cookie
        session.cookies = list(jar.values())
        _write(session, now)


def _write(session: Session, now: float) -> None:
    session.last_used_at = now
    session.expires_at = now + settings.session_ttl_days * 86400
    db.run(
        "INSERT INTO sessions(owner, session_id, profile, language, proxy, cookies, created_at, "
        "last_used_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(owner, session_id) DO UPDATE SET profile = excluded.profile, "
        "language = excluded.language, proxy = excluded.proxy, cookies = excluded.cookies, "
        "last_used_at = excluded.last_used_at, expires_at = excluded.expires_at",
        (session.owner, session.session_id, session.profile, session.language, session.proxy,
         seal(json.dumps(session.cookies)), session.created_at or now, now, session.expires_at),
    )


def import_cookies(owner: str, session_id: str, cookies: list[dict]) -> Session:
    cleaned = [clean_cookie(c) for c in cookies]
    with db.tx():
        session = load(owner, session_id)
        jar = {_identity(c): c for c in session.cookies}
        jar.update({_identity(c): c for c in cleaned})
        session.cookies = list(jar.values())
        _write(session, time.time())
    return session


def listing(owner: str) -> list[dict]:
    rows = db.all("SELECT * FROM sessions WHERE owner = ? AND expires_at > ? "
                  "ORDER BY last_used_at DESC LIMIT 500", (owner, time.time()))
    return [describe(_from_row(row)) for row in rows]


def describe(session: Session) -> dict:
    """Everything about a session except cookie values and proxy credentials."""
    from .privacy import redact_proxy

    return {
        "session_id": session.session_id,
        "profile": session.profile,
        "language": session.language,
        "proxy": redact_proxy(session.proxy),
        "cookies": len(session.cookies),
        "domains": sorted({c["domain"].lstrip(".") for c in session.cookies}),
        "created_at": session.created_at,
        "last_used_at": session.last_used_at,
        "expires_at": session.expires_at,
    }


def delete(owner: str, session_id: str) -> int:
    return db.run("DELETE FROM sessions WHERE owner = ? AND session_id = ?", (owner, session_id))


def purge(owner: str) -> int:
    return db.run("DELETE FROM sessions WHERE owner = ?", (owner,))
