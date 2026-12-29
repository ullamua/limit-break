"""Turn HTML into JSON using one rule per field.

    css:h1                     text of the first match
    css:a::attr=href::all      an attribute from every match
    css:article::html          outer HTML
    xpath://title/text()       XPath, add ::all for a list
    regex:price: (\\d+)         first capture group, add ::all for a list
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from lxml import html as lxml_html
from selectolax.lexbor import LexborHTMLParser


def _parse_rule(rule: str) -> tuple[str, str, dict]:
    kind, colon, expr = rule.partition(":")
    kind = kind.strip().lower()
    if not colon or kind not in {"css", "xpath", "regex"}:
        raise ValueError(f"rule must start with css:, xpath: or regex:, got {rule!r}")

    # Modifiers are read from the end so that "::" inside the expression survives.
    options: dict[str, Any] = {}
    while True:
        head, separator, tail = expr.rpartition("::")
        if separator and tail in {"all", "html"}:
            options[tail] = True
        elif separator and tail.startswith("attr="):
            options["attr"] = tail[5:]
        elif not (separator and tail == "text" and kind == "css"):
            return kind, expr, options
        expr = head


def _css(page: str, expr: str, options: dict, base_url: str) -> Any:
    def value(node):
        if "attr" in options:
            found = node.attributes.get(options["attr"])
            if found is not None and base_url and options["attr"] in {"href", "src"}:
                return urljoin(base_url, found)
            return found
        if options.get("html"):
            return node.html
        return (node.text() or "").strip()

    nodes = LexborHTMLParser(page).css(expr)
    if options.get("all"):
        return [value(node) for node in nodes]
    return value(nodes[0]) if nodes else None


def _xpath(page: str, expr: str, options: dict, base_url: str) -> Any:
    parser = lxml_html.HTMLParser(encoding="utf-8")
    tree = lxml_html.fromstring(page.encode("utf-8"), parser=parser)
    if base_url:
        tree.make_links_absolute(base_url, resolve_base_href=True)

    def value(node):
        if isinstance(node, str):
            return str(node)
        return (node.text_content() or "").strip()

    found = tree.xpath(expr)
    if not isinstance(found, list):
        return found  # count(), string() and boolean() return plain values
    if options.get("all"):
        return [value(node) for node in found]
    return value(found[0]) if found else None


def _regex(page: str, expr: str, options: dict, base_url: str) -> Any:
    pattern = re.compile(expr, re.DOTALL | re.IGNORECASE)

    def value(match):
        return match.group(1) if pattern.groups else match.group(0)

    if options.get("all"):
        return [value(match) for match in pattern.finditer(page)]
    match = pattern.search(page)
    return value(match) if match else None


EXTRACTORS = {"css": _css, "xpath": _xpath, "regex": _regex}


def extract(page: str, rules: dict[str, str], base_url: str = "") -> dict[str, Any]:
    """Apply every rule. A broken rule reports its error without failing the rest."""
    out: dict[str, Any] = {}
    for field, rule in rules.items():
        try:
            kind, expr, options = _parse_rule(rule)
            out[field] = EXTRACTORS[kind](page, expr, options, base_url)
        except Exception as error:
            out[field] = {"error": str(error)}
    return out
