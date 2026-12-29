"""Pick a reader by content type and return one document shape for all of them."""

from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import re
import zlib
from typing import Any

from lxml import etree

from ..config import settings
from ..plugins import registry
from . import html, workers

log = logging.getLogger("limitbreak.extract")

SCHEMA = "limitbreak.document/1"
ROWS = 10_000
ENTRIES = 5_000


def decode_text(body: bytes, content_type: str = "") -> str:
    match = re.search(r"charset=[\"']?([\w.-]+)", content_type, re.IGNORECASE)
    if not match:
        match = re.search(rb"<meta[^>]+charset=[\"']?([\w.-]+)", body[:2048], re.IGNORECASE)
    if match:
        name = match.group(1)
        try:
            return body.decode(name.decode() if isinstance(name, bytes) else name, "replace")
        except LookupError:
            pass
    return body.decode("utf-8-sig", "replace")


def detect_kind(content_type: str, url: str, body: bytes) -> str:
    mime = content_type.split(";")[0].strip().lower()
    path = url.split("?", 1)[0].lower()
    head = body[:1024].lstrip()
    lowered = head[:600].lower()
    if mime == "application/pdf" or head.startswith(b"%PDF-"):
        return "pdf"
    if mime.startswith("image/") and mime != "image/svg+xml":
        return "image"
    if mime.startswith(("audio/", "video/")):
        return "media"
    if path.endswith(".xml.gz") and body[:2] == b"\x1f\x8b":
        return "xml"
    if mime.endswith("json") or (mime in ("", "text/plain") and head[:1] in (b"{", b"[")):
        return "json"
    if mime in ("text/csv", "text/tab-separated-values") or path.endswith((".csv", ".tsv")):
        return "csv"
    if mime == "text/html" or b"<!doctype html" in lowered or b"<html" in lowered:
        return "html"
    if "xml" in mime or "rss" in mime or head.startswith(b"<?xml"):
        return "xml"
    if mime.startswith("text/") or not mime:
        return "text" if b"\x00" not in body[:4096] else "binary"
    return "binary"


def _local(tag: Any) -> str:
    return etree.QName(tag).localname.lower() if isinstance(tag, str) else ""


def _child(node, *names: str) -> str | None:
    for child in node:
        if _local(child.tag) in names:
            text = " ".join("".join(child.itertext()).split())
            if text:
                return text
            if child.get("href"):
                return child.get("href")
    return None


def _inflate(body: bytes) -> bytes:
    with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
        data = stream.read(settings.max_response_bytes + 1)
    if len(data) > settings.max_response_bytes:
        raise ValueError("compressed file expands past the size limit")
    return data


def _tree_to_data(node, depth: int = 0) -> Any:
    children = [child for child in node if isinstance(child.tag, str)]
    attributes = {f"@{_local(k)}": v for k, v in node.attrib.items()}
    text = (node.text or "").strip()
    if not children:
        return {**attributes, "#text": text} if attributes else text
    if depth >= 30:
        return "(nested too deeply)"
    out: dict[str, Any] = dict(attributes)
    for child in children[:ENTRIES]:
        name, value = _local(child.tag), _tree_to_data(child, depth + 1)
        if name not in out:
            out[name] = value
        else:
            out[name] = out[name] if isinstance(out[name], list) else [out[name]]
            out[name].append(value)
    return out


def _xml(body: bytes, content_type: str, url: str) -> dict:
    if body[:2] == b"\x1f\x8b":
        body = _inflate(body)
    # Entities stay unexpanded and nothing is loaded from outside the document.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                             huge_tree=False, recover=True)
    root = etree.fromstring(body, parser)
    if root is None:
        raise ValueError("not a readable XML document")
    kind = _local(root.tag)

    if kind in ("rss", "feed", "rdf"):
        channel = next((c for c in root if _local(c.tag) == "channel"), root)
        items = [n for n in root.iter() if _local(n.tag) in ("item", "entry")][:ENTRIES]
        return {
            "kind": "feed",
            "metadata": {"title": _child(channel, "title"),
                         "description": _child(channel, "description", "subtitle")},
            "content": {"items": [{
                "title": _child(item, "title"),
                "url": _child(item, "link"),
                "published": _child(item, "pubdate", "published", "date", "updated"),
                "author": _child(item, "author", "creator"),
                "summary": _child(item, "description", "summary", "content"),
                "id": _child(item, "guid", "id"),
            } for item in items]},
        }
    if kind in ("urlset", "sitemapindex"):
        entries = [{"url": _child(n, "loc"), "modified": _child(n, "lastmod")}
                   for n in root if _local(n.tag) in ("url", "sitemap")]
        return {"kind": "sitemap", "metadata": {"index": kind == "sitemapindex"},
                "content": {"urls": entries[:50_000]}}
    return {"kind": "xml", "metadata": {"root": kind},
            "content": {"data": _tree_to_data(root)}}


def _html(body: bytes, content_type: str, url: str) -> dict:
    return {"kind": "html", **html.document(decode_text(body, content_type), url)}


def _json(body: bytes, content_type: str, url: str) -> dict:
    return {"kind": "json", "metadata": {},
            "content": {"data": json.loads(decode_text(body, content_type))}}


def _csv(body: bytes, content_type: str, url: str) -> dict:
    text = decode_text(body, content_type)
    delimiter = "\t" if "tab" in content_type or url.split("?")[0].endswith(".tsv") else None
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(text[:4096], delimiters=",;|\t").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = []
    for row in reader:
        rows.append(row)
        if len(rows) > ROWS:
            break
    truncated = len(rows) > ROWS
    header = rows[0] if rows else []
    return {"kind": "csv", "metadata": {"columns": len(header), "truncated": truncated},
            "content": {"header": header, "rows": rows[1:ROWS]}}


def _text(body: bytes, content_type: str, url: str) -> dict:
    text = decode_text(body, content_type)
    return {"kind": "text", "metadata": {},
            "content": {"text": text, "word_count": len(text.split())}}


READERS = {"html": _html, "json": _json, "xml": _xml, "csv": _csv, "text": _text,
           "pdf": workers.read_pdf, "image": workers.read_image, "media": workers.read_media}


def inspect(body: bytes, content_type: str, url: str) -> dict:
    """Always returns the same keys. Problems are listed, never guessed around."""
    warnings: list[str] = []
    result: dict[str, Any] = {"kind": "binary", "metadata": {}, "content": {}}
    try:
        for matches, build in registry.adapters:
            if matches(content_type, url, body):
                result = build(body, content_type, url)
                break
        else:
            kind = detect_kind(content_type, url, body)
            if kind in READERS:
                result = READERS[kind](body, content_type, url)
            else:
                warnings.append(f"no reader for {content_type or 'this content'}")
    except (ValueError, OSError, zlib.error, etree.XMLSyntaxError, RecursionError) as error:
        warnings.append(f"could not read the content: {error}")
    warnings += result.pop("warnings", [])
    metadata = result.get("metadata") or {}
    missing = [name for name in ("title", "description", "author", "published", "language")
               if result.get("kind") == "html" and not metadata.get(name)]
    return {"schema": SCHEMA, "url": url, "content_type": content_type, "bytes": len(body),
            **result, "missing": missing, "warnings": warnings}
