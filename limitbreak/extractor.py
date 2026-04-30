"""Lightweight HTML → JSON extractor.

Used by the ``/v1/extract`` endpoint. We accept a dict of field name → rule,
where rule is one of:

  - ``css:selector``                — return text content of the first match
  - ``css:selector::attr=href``     — return a single attribute
  - ``css:selector::all``           — return text of all matches as a list
  - ``css:selector::attr=src::all`` — list of attribute values
  - ``xpath:expr``                  — XPath, single string result
  - ``xpath:expr::all``             — XPath, list of string results
  - ``regex:pattern``               — first regex group on raw HTML
  - ``regex:pattern::all``          — list of first-group matches

CSS selection uses ``selectolax`` if installed (fast, lxml-free) and falls back
to a tiny BeautifulSoup-style search built on ``html.parser`` if not.
"""

from __future__ import annotations

import importlib.util
import re
from typing import Any
from urllib.parse import urljoin


def _has(pkg: str) -> bool:
    return importlib.util.find_spec(pkg) is not None


def _abs(base_url: str, value: str | None) -> str | None:
    if value is None:
        return None
    if not base_url:
        return value
    try:
        return urljoin(base_url, value)
    except Exception:
        return value


def _parse_rule(rule: str) -> tuple[str, str, dict]:
    """Return (kind, expr, options) from a rule string."""
    if ":" not in rule:
        raise ValueError(f"rule must start with css:/xpath:/regex:, got {rule!r}")
    kind, _, rest = rule.partition(":")
    kind = kind.strip().lower()
    parts = rest.split("::")
    expr = parts[0]
    opts: dict = {}
    for p in parts[1:]:
        if p == "all":
            opts["all"] = True
        elif p.startswith("attr="):
            opts["attr"] = p.split("=", 1)[1]
        elif p == "html":
            opts["html"] = True
    return kind, expr, opts


def _css_extract_selectolax(html: str, expr: str, opts: dict, base_url: str):
    from selectolax.parser import HTMLParser  # type: ignore
    tree = HTMLParser(html)
    nodes = tree.css(expr)
    if not nodes:
        return [] if opts.get("all") else None

    def value(n):
        if "attr" in opts:
            v = n.attributes.get(opts["attr"])
            return _abs(base_url, v) if opts["attr"] in {"href", "src"} else v
        if opts.get("html"):
            return n.html
        return (n.text() or "").strip()

    if opts.get("all"):
        return [value(n) for n in nodes]
    return value(nodes[0])


def _css_extract_fallback(html: str, expr: str, opts: dict, base_url: str):
    """Very limited CSS support without selectolax: ``tag``, ``tag.class``,
    ``tag#id``, and ``tag[attr=value]``. Good enough for simple scraping;
    install selectolax for real parsing."""
    from html.parser import HTMLParser as _HTMLParser

    tag = expr
    cls = id_ = None
    attr_eq: tuple[str, str] | None = None
    m = re.match(r"^([\w-]+)?(\.[\w-]+)?(#[\w-]+)?(\[(\w+)=([^\]]+)\])?$", expr.strip())
    if m:
        tag = m.group(1)
        cls = m.group(2)[1:] if m.group(2) else None
        id_ = m.group(3)[1:] if m.group(3) else None
        if m.group(4):
            attr_eq = (m.group(5), m.group(6).strip("\"'"))

    class Collector(_HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.matches: list[dict] = []
            self._stack: list[dict] = []

        def handle_starttag(self, t, attrs):
            d = dict(attrs)
            if (not tag or t == tag) \
                    and (not cls or cls in (d.get("class") or "").split()) \
                    and (not id_ or id_ == d.get("id")) \
                    and (not attr_eq or d.get(attr_eq[0]) == attr_eq[1]):
                node = {"tag": t, "attrs": d, "text": []}
                self.matches.append(node)
                self._stack.append(node)

        def handle_endtag(self, t):
            if self._stack and self._stack[-1]["tag"] == t:
                self._stack.pop()

        def handle_data(self, data):
            if self._stack:
                self._stack[-1]["text"].append(data)

    p = Collector()
    p.feed(html)
    nodes = p.matches
    if not nodes:
        return [] if opts.get("all") else None

    def value(n):
        if "attr" in opts:
            v = n["attrs"].get(opts["attr"])
            return _abs(base_url, v) if opts["attr"] in {"href", "src"} else v
        return ("".join(n["text"])).strip()

    if opts.get("all"):
        return [value(n) for n in nodes]
    return value(nodes[0])


def _xpath_extract(html: str, expr: str, opts: dict, base_url: str):
    if not _has("lxml"):
        raise RuntimeError("xpath rules require lxml: pip install lxml")
    from lxml import html as lh  # type: ignore
    tree = lh.fromstring(html)
    if base_url:
        tree.make_links_absolute(base_url, resolve_base_href=True)
    res = tree.xpath(expr)
    if not res:
        return [] if opts.get("all") else None

    def to_text(node):
        if isinstance(node, str):
            return node
        if hasattr(node, "text_content"):
            return (node.text_content() or "").strip()
        return str(node)

    if opts.get("all"):
        return [to_text(n) for n in res]
    return to_text(res[0])


def _regex_extract(html: str, expr: str, opts: dict, base_url: str):
    pat = re.compile(expr, re.DOTALL | re.IGNORECASE)
    if opts.get("all"):
        ms = pat.findall(html)
        out = []
        for m in ms:
            out.append(m if isinstance(m, str) else (m[0] if m else ""))
        return out
    m = pat.search(html)
    if not m:
        return None
    return m.group(1) if m.groups() else m.group(0)


def extract(html: str, rules: dict[str, str], base_url: str = "") -> dict[str, Any]:
    """Apply ``rules`` to ``html`` and return the resulting dict.

    Unknown rule kinds yield ``None``; individual rule failures don't crash
    the whole extraction.
    """
    out: dict[str, Any] = {}
    for field, rule in rules.items():
        try:
            kind, expr, opts = _parse_rule(rule)
            if kind == "css":
                if _has("selectolax"):
                    out[field] = _css_extract_selectolax(html, expr, opts, base_url)
                else:
                    out[field] = _css_extract_fallback(html, expr, opts, base_url)
            elif kind == "xpath":
                out[field] = _xpath_extract(html, expr, opts, base_url)
            elif kind == "regex":
                out[field] = _regex_extract(html, expr, opts, base_url)
            else:
                out[field] = None
        except Exception as e:
            out[field] = {"error": str(e)}
    return out
