"""Static DOM access over rendered HTML (parsel/lxml).

The browser renders the page; everything after that (analysis, selector testing, extraction,
scoring) runs on the captured HTML, which makes candidate testing fast and deterministic.
Every element in a capture carries a `data-rs-id` attribute so it can be mapped back to its
on-screen bounding box.
"""

from __future__ import annotations

from collections.abc import Iterable

from lxml import etree
from parsel import Selector as PSel

from rulesmith.rules.models import Selector
from rulesmith.rules.transforms import normalize_ws

RSID = "data-rs-id"
IGNORED_TAGS = {"script", "style", "noscript", "template", "svg", "path", "head", "meta", "link"}


class Doc:
    def __init__(self, html: str, url: str = "") -> None:
        self.html = html
        self.url = url
        self.root = PSel(text=html)

    # -- selection ---------------------------------------------------------------------------
    def select(self, sel: Selector, scope: PSel | None = None) -> list[PSel]:
        base = scope if scope is not None else self.root
        try:
            if sel.css:  # "p::text" is valid here and gives strings, not elements
                return [s for s in base.css(sel.css) if isinstance(s.root, etree._Element)]
            xp = sel.xpath or ""
            if scope is not None and not xp.startswith((".", "(")):
                xp = "." + xp if xp.startswith("/") else xp
            return [s for s in base.xpath(xp) if isinstance(s.root, etree._Element)]
        except (ValueError, etree.XPathError, Exception):  # invalid selector -> no match
            return []

    def select_any(
        self, sels: Iterable[Selector], scope: PSel | None = None
    ) -> tuple[int | None, list[PSel]]:
        for i, s in enumerate(sels):
            found = self.select(s, scope)
            if found:
                return i, found
        return None, []


def read(el: PSel, attr: str = "text") -> str | None:
    if attr == "text":
        return normalize_ws(text_of(el.root))
    if attr == "html":
        return el.get()
    if attr == "own_text":
        return normalize_ws(own_text(el.root))
    v = el.root.get(attr) if isinstance(el.root, etree._Element) else None
    return None if v is None else normalize_ws(v)


def text_of(node: etree._Element) -> str:
    parts: list[str] = []

    def walk(n: etree._Element) -> None:
        if not isinstance(n.tag, str) or n.tag in IGNORED_TAGS:
            return  # the caller reads the tail
        if n.text:
            parts.append(n.text)
        for c in n:
            walk(c)
            if c.tail:
                parts.append(c.tail)

    if node.text:
        parts.append(node.text)
    for c in node:
        walk(c)
        if c.tail:
            parts.append(c.tail)
    return " ".join(p.strip() for p in parts if p.strip())


def own_text(node: etree._Element) -> str:
    parts = [node.text or ""] + [c.tail or "" for c in node]
    return " ".join(p.strip() for p in parts if p.strip())


def rsid(el: PSel | etree._Element) -> str | None:
    node = el.root if isinstance(el, PSel) else el
    return node.get(RSID) if isinstance(node, etree._Element) else None


def wrap(node: etree._Element) -> PSel:
    return PSel(root=node, type="html")


def iter_elements(node: etree._Element) -> Iterable[etree._Element]:
    for n in node.iter():
        if isinstance(n.tag, str) and n.tag not in IGNORED_TAGS:
            yield n


def is_hidden(node: etree._Element) -> bool:
    cur: etree._Element | None = node
    while cur is not None:
        if cur.get("hidden") is not None or cur.get("aria-hidden") == "true":
            return True
        style = (cur.get("style") or "").replace(" ", "")
        if "display:none" in style:
            return True
        cur = cur.getparent()
    return False
