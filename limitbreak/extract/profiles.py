"""Saved, versioned rule sets for sites you read often."""

from __future__ import annotations

import fnmatch
import json
import re
import time

from ..db import db
from .rules import extract

NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _row(row: dict) -> dict:
    return {**row, "rules": json.loads(row["rules"])}


def save(owner: str, name: str, rules: dict[str, str], host_pattern: str | None = None) -> dict:
    if not NAME.match(name):
        raise ValueError("profile names use letters, digits and _.-")
    if not rules:
        raise ValueError("a profile needs at least one rule")
    with db.tx():
        latest = get(owner, name)
        version = latest["version"] + 1 if latest else 1
        db.run("INSERT INTO profiles(owner, name, version, host_pattern, rules, created_at) "
               "VALUES (?,?,?,?,?,?)",
               (owner, name, version, (host_pattern or "").lower() or None, json.dumps(rules),
                time.time()))
    return get(owner, name, version)


def get(owner: str, name: str, version: int | None = None) -> dict | None:
    if version is None:
        row = db.one("SELECT name, version, host_pattern, rules, created_at FROM profiles "
                     "WHERE owner = ? AND name = ? ORDER BY version DESC LIMIT 1", (owner, name))
    else:
        row = db.one("SELECT name, version, host_pattern, rules, created_at FROM profiles "
                     "WHERE owner = ? AND name = ? AND version = ?", (owner, name, version))
    return _row(row) if row else None


def listing(owner: str) -> list[dict]:
    rows = db.all(
        "SELECT p.name, p.version, p.host_pattern, p.rules, p.created_at FROM profiles p "
        "WHERE p.owner = ? AND p.version = (SELECT MAX(version) FROM profiles q "
        "WHERE q.owner = p.owner AND q.name = p.name) ORDER BY p.name", (owner,))
    return [_row(row) for row in rows]


def delete(owner: str, name: str) -> int:
    return db.run("DELETE FROM profiles WHERE owner = ? AND name = ?", (owner, name))


def match(owner: str, host: str) -> dict | None:
    """The newest profile whose pattern fits the host, preferring longer patterns."""
    fitting = [p for p in listing(owner)
               if p["host_pattern"] and fnmatch.fnmatchcase(host.lower(), p["host_pattern"])]
    return max(fitting, key=lambda p: (len(p["host_pattern"]), p["created_at"]), default=None)


def apply(page: str, rules: dict[str, str], url: str) -> dict:
    """Run rules and say plainly which fields came up empty."""
    data = extract(page, rules, url)
    missing = [name for name, value in data.items()
               if value is None or value == [] or value == ""
               or (isinstance(value, dict) and "error" in value)]
    found = len(data) - len(missing)
    return {"data": data, "missing": missing,
            "confidence": round(found / len(data), 3) if data else 0.0}
