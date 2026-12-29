"""Metadata, main article text, links, images and tables from an HTML page."""

from __future__ import annotations

import json
import re
from urllib.parse import urljoin

from lxml import etree
from lxml import html as lxml_html

LIMIT = 500  # per list, so one huge page cannot produce an unbounded reply
NOISE = "script style noscript template nav header footer aside form iframe svg button".split()
NOISE_HINT = re.compile(r"(comment|cookie|banner|sidebar|promo|advert|share|related|menu|popup)",
                        re.IGNORECASE)


def _text(node) -> str:
    return " ".join((node.text_content() or "").split())


def parse(page: str):
    parser = lxml_html.HTMLParser(encoding="utf-8")
    try:
        return lxml_html.fromstring(page.encode("utf-8", "replace") or b"<html></html>",
                                    parser=parser)
    except (etree.ParserError, ValueError):
        return lxml_html.fromstring(b"<html></html>", parser=parser)


def _meta(tree) -> dict[str, str]:
    values: dict[str, str] = {}
    for node in tree.iter("meta"):
        key = node.get("property") or node.get("name") or node.get("itemprop")
        content = node.get("content")
        if key and content:
            values.setdefault(key.strip().lower(), content.strip())
    return values


def _json_ld(tree) -> list:
    found: list = []
    for node in tree.xpath('//script[@type="application/ld+json"]'):
        try:
            data = json.loads(node.text or "")
        except (ValueError, RecursionError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("@graph"), list):
                found.extend(item["@graph"])
            else:
                found.append(item)
    return found[:50]


def _ld_value(items: list, key: str) -> str | None:
    for item in items:
        if not isinstance(item, dict):
            continue
        value = item.get(key)
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, dict):
            value = value.get("name")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _first(*values) -> str | None:
    return next((value.strip() for value in values if value and value.strip()), None)


def _metadata(tree, url: str) -> dict:
    meta = _meta(tree)
    linked = _json_ld(tree)
    canonical = tree.xpath('//link[translate(@rel,"CANONICAL","canonical")="canonical"]/@href')
    title = tree.findtext(".//title")
    return {
        "title": _first(meta.get("og:title"), title, _ld_value(linked, "headline")),
        "description": _first(meta.get("description"), meta.get("og:description"),
                              _ld_value(linked, "description")),
        "canonical_url": urljoin(url, canonical[0]) if canonical else None,
        "language": _first(tree.get("lang"), meta.get("og:locale"),
                           _ld_value(linked, "inLanguage")),
        "author": _first(meta.get("author"), meta.get("article:author"),
                         _ld_value(linked, "author")),
        "published": _first(meta.get("article:published_time"), meta.get("datepublished"),
                            meta.get("date"), _ld_value(linked, "datePublished")),
        "modified": _first(meta.get("article:modified_time"), meta.get("datemodified"),
                           _ld_value(linked, "dateModified")),
        "site_name": meta.get("og:site_name"),
        "open_graph": {k[3:]: v for k, v in meta.items() if k.startswith("og:")},
        "twitter": {k[8:]: v for k, v in meta.items() if k.startswith("twitter:")},
        "json_ld": linked,
    }


def _without_noise(tree):
    body = tree.find("body")
    root = lxml_html.fromstring(lxml_html.tostring(body if body is not None else tree))
    doomed = []
    for node in root.iter():
        if not isinstance(node.tag, str) or node is root:
            continue
        hint = f"{node.get('class') or ''} {node.get('id') or ''}"
        if (node.tag in NOISE or node.get("hidden") is not None
                or node.get("aria-hidden") == "true"
                or (node.tag in ("div", "section", "ul") and NOISE_HINT.search(hint))):
            doomed.append(node)
    for node in doomed:
        if node.getparent() is not None:
            node.drop_tree()
    return root


def _article(tree) -> tuple[object, float, str]:
    """The node most likely to hold the content, how sure we are, and why."""
    root = _without_noise(tree)
    for query, confidence in (("//article", 0.9), ('//main|//*[@role="main"]', 0.8)):
        found = root.xpath(query)
        if found:
            best = max(found, key=lambda node: len(_text(node)))
            if len(_text(best)) > 200:
                return best, confidence, "semantic element"

    scores: dict = {}
    for paragraph in root.iter("p", "pre", "li", "blockquote"):
        length = len(_text(paragraph))
        if length < 40:
            continue
        linked = sum(len(_text(a)) for a in paragraph.iter("a"))
        worth = length - 2 * linked
        parent = paragraph.getparent()
        if parent is None:
            continue
        scores[parent] = scores.get(parent, 0) + worth
        if parent.getparent() is not None:
            scores[parent.getparent()] = scores.get(parent.getparent(), 0) + worth / 2
    if scores:
        return max(scores, key=scores.get), 0.6, "densest text block"
    return root, 0.3, "whole body"


def _paragraphs(node) -> str:
    blocks = []
    for child in node.iter("h1", "h2", "h3", "h4", "p", "li", "pre", "blockquote"):
        if any(parent.tag in ("p", "li", "blockquote", "pre") for parent in child.iterancestors()):
            continue
        text = _text(child)
        if text:
            blocks.append(text)
    return "\n\n".join(blocks) or _text(node)


def _table(node) -> dict:
    rows = [[_text(cell) for cell in row.xpath("./th|./td")] for row in node.xpath(".//tr")]
    rows = [row for row in rows if row][:LIMIT]
    header = rows[0] if rows and node.xpath(".//tr[1]/th") else []
    return {"caption": _first(node.findtext("caption")), "header": header,
            "rows": rows[1:] if header else rows}


def document(page: str, url: str) -> dict:
    tree = parse(page)
    base = tree.xpath("//base/@href")
    root_url = urljoin(url, base[0]) if base else url
    metadata = _metadata(tree, root_url)
    node, confidence, method = _article(tree)
    text = _paragraphs(node)

    links = []
    for anchor in tree.xpath("//a[@href]")[:LIMIT]:
        links.append({"url": urljoin(root_url, anchor.get("href").strip()),
                      "text": _text(anchor)[:200], "rel": anchor.get("rel")})
    images = []
    for image in tree.iter("img"):
        source = image.get("src") or image.get("data-src")
        if not source or source.startswith("data:"):
            continue
        figure = next(image.iterancestors("figure"), None)
        caption = figure.findtext("figcaption") if figure is not None else None
        images.append({"url": urljoin(root_url, source.strip()), "alt": image.get("alt"),
                       "caption": _first(caption)})
        if len(images) >= LIMIT:
            break

    return {
        "metadata": metadata,
        "content": {
            "text": text,
            "word_count": len(text.split()),
            "headings": [{"level": int(n.tag[1]), "text": _text(n)}
                         for n in tree.iter("h1", "h2", "h3", "h4", "h5", "h6")][:LIMIT],
            "links": links,
            "images": images,
            "tables": [_table(t) for t in tree.xpath("//table[not(.//table)]")[:50]],
            "lists": [[_text(item) for item in items.findall("li")][:LIMIT]
                      for items in node.iter("ul", "ol")][:50],
        },
        "confidence": {"text": confidence if text else 0.0, "method": method},
    }
