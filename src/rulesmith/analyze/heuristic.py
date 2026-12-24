"""Offline page understanding: find data regions and the value "slots" inside them.

Region kinds
  repeated  - sibling elements with the same signature (cards, rows, list items)
  table     - <tr> rows / ARIA role=row rows, with column headers
  pairs     - label -> value pairs anywhere on the page (dt/dd, th/td, label[for], "Label:" value, KPI tiles)
  page      - salient single values (headings, itemprop, semantic classes, form values)

A Slot is "the same position in every item" (or one position on the page) plus the raw
values found there and semantic label tokens used to map it to business fields.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from lxml import etree

from rulesmith.analyze.selectors import TEST_ATTRS, stable_classes, value_like
from rulesmith.dom import IGNORED_TAGS, RSID, Doc, iter_elements, own_text, read, text_of, wrap
from rulesmith.rules.transforms import classify_value, normalize_ws

STOP = {
    "the",
    "of",
    "a",
    "an",
    "at",
    "in",
    "on",
    "for",
    "and",
    "to",
    "by",
    "per",
    "is",
    "with",
    "vs",
    "last",
    "period",
}
NOISE = {
    "card",
    "item",
    "tile",
    "wrapper",
    "container",
    "inner",
    "box",
    "block",
    "section",
    "row",
    "col",
    "cell",
    "grid",
    "list",
    "component",
    "wrap",
    "content",
    "body",
    "main",
    "text",
    "data",
    "js",
    "el",
    "ui",
    "product",
}
VALUE_ATTRS = ("href", "src", "value", "datetime", "content", "title", "alt", "aria-label")
TAG_HINTS = {
    "h1": {"title", "name", "heading"},
    "h2": {"title", "name", "heading"},
    "h3": {"title", "name", "heading"},
    "h4": {"title", "name"},
    "time": {"date", "time"},
    "a": set(),
    "address": {"address"},
    "del": {"old"},
    "s": {"old"},
    "img": {"image", "photo"},
    "small": set(),
}
ATTR_HINTS = {
    "href": {"url", "link"},
    "src": {"image", "src"},
    "datetime": {"date"},
    "value": set(),
    "alt": {"name"},
}

BUILTIN_SYNONYMS: dict[str, list[str]] = {
    "name": ["title", "product name", "full name", "heading"],
    "full_name": ["name", "contact name", "profile name"],
    "price": ["cost", "amount", "current price", "sale price"],
    "url": ["link", "href", "details"],
    "rating": ["stars", "rated", "score"],
    "review_count": ["reviews", "review count", "ratings count", "count"],
    "in_stock": ["stock", "availability", "available", "inventory"],
    "sku": ["product id", "item number", "code", "article number"],
    "category": ["department", "type", "collection"],
    "email": ["mail", "e-mail"],
    "phone": ["tel", "telephone", "mobile"],
    "company": ["organization", "account", "employer"],
    "job_title": ["title", "position", "role", "profile title"],
    "owner": ["assigned to", "rep", "account owner"],
    "stage": ["status", "pipeline stage", "deal stage"],
    "deal_value": ["value", "amount", "deal amount", "deal size"],
    "created_at": ["created", "created on", "date added"],
    "lead_score": ["score", "lead score"],
    "order_id": ["order", "order number", "id"],
    "customer": ["client", "buyer"],
    "total": ["amount", "sum", "order total"],
    "items": ["qty", "quantity", "item count"],
    "status": ["state"],
    "date": ["created", "placed"],
    "revenue": ["sales", "gmv", "income"],
    "orders": ["order count", "number of orders"],
    "conversion_rate": ["conversion", "cr"],
    "avg_order_value": ["aov", "average order value", "avg order value"],
    "description": ["desc", "details", "summary", "about"],
    "brand": ["manufacturer", "make", "vendor"],
    "weight_kg": ["weight"],
    "warranty_years": ["warranty", "guarantee"],
    "subject": ["title", "summary"],
    "outcome": ["result", "status"],
    "type": ["kind", "channel"],
}


def _singular(t: str) -> str:
    if len(t) > 3 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    parts = re.split(r"[^0-9a-zA-Z]+", s.lower())
    return {_singular(p) for p in parts if p and p not in STOP and not p.isdigit() and len(p) > 1}


def class_tokens(el: etree._Element) -> set[str]:
    out: set[str] = set()
    for c in stable_classes(el):
        out |= tokens(c)
    return out - NOISE


@dataclass
class Slot:
    id: str
    source: str  # "text" or an attribute name
    elements: list[etree._Element | None]
    values: list[str | None]
    labels: dict[str, float] = field(default_factory=dict)
    label_text: str | None = None  # header / dt / label text
    header: tuple[str, str, str] | None = None
    tag: str = ""
    composite: bool = False

    @property
    def present(self) -> list[str]:
        return [v for v in self.values if v]

    @property
    def coverage(self) -> float:
        return len(self.present) / max(1, len(self.values))

    def add_labels(self, toks: set[str], w: float) -> None:
        for t in toks:
            self.labels[t] = max(self.labels.get(t, 0), w)

    def sample(self, n: int = 3) -> list[str]:
        return [v[:80] for v in self.present[:n]]


@dataclass
class Region:
    id: str
    kind: str  # repeated | table | pairs | page
    items: list[etree._Element]
    slots: list[Slot]
    name_hint: str = ""
    heading: str = ""

    @property
    def size(self) -> int:
        return len(self.items)

    def describe(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "items": self.size,
            "name_hint": self.name_hint,
            "heading": self.heading,
            "slots": [
                {
                    "id": s.id,
                    "source": s.source,
                    "label": s.label_text,
                    "labels": sorted(s.labels, key=lambda t: -s.labels[t])[:5],
                    "coverage": round(s.coverage, 2),
                    "sample": s.sample(),
                }
                for s in self.slots
            ],
        }


@dataclass
class PageAnalysis:
    url: str
    title: str
    page_type: str
    regions: list[Region]
    next_controls: list[etree._Element]
    buttons: list[str]
    forms: list[dict]

    def region(self, rid: str) -> Region:
        return next(r for r in self.regions if r.id == rid)

    def summary(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "page_type": self.page_type,
            "regions": [r.describe() for r in self.regions],
            "pagination_controls": [
                normalize_ws(text_of(e)) or e.get("aria-label") for e in self.next_controls
            ],
            "buttons": self.buttons[:20],
            "forms": self.forms,
        }


# --------------------------------------------------------------------------------------- helpers


def _sig(el: etree._Element) -> tuple:
    cls = stable_classes(el)
    return (
        el.tag,
        cls[0] if cls else "",
        el.get("role") or "",
        el.get("data-component") or "",
        next((el.get(a) for a in TEST_ATTRS if el.get(a)), ""),
    )


def _in_chrome(el: etree._Element) -> bool:
    cur: etree._Element | None = el
    while cur is not None:
        if cur.tag in {"nav", "header", "footer"} or cur.get("role") in {
            "navigation",
            "banner",
            "contentinfo",
        }:
            return True
        cur = cur.getparent()
    return False


def _has_alnum(s: str) -> bool:
    return bool(re.search(r"[0-9A-Za-zÀ-ž]", s))


def _relpath(root: etree._Element, el: etree._Element) -> tuple:
    steps = []
    cur = el
    while cur is not root and cur is not None:
        parent = cur.getparent()
        if parent is None:
            break
        sig = _sig(cur)
        same = [c for c in parent if isinstance(c.tag, str) and _sig(c) == sig]
        steps.append((*sig[:2], same.index(cur)))
        cur = parent
    return tuple(reversed(steps))


def _value_attrs(el: etree._Element) -> list[str]:
    out = [a for a in VALUE_ATTRS if el.get(a) is not None]
    out += [
        a
        for a in el.attrib
        if a.startswith("data-") and a != RSID and a not in TEST_ATTRS and a != "data-component"
    ]
    return out


def _nearest_heading(el: etree._Element) -> str:
    cur: etree._Element | None = el
    for _ in range(4):
        if cur is None:
            break
        if cur.get("aria-label"):
            return cur.get("aria-label") or ""
        prev = cur.getprevious()
        while prev is not None:
            if isinstance(prev.tag, str) and prev.tag in {"h1", "h2", "h3", "h4"}:
                return normalize_ws(text_of(prev))
            prev = prev.getprevious()
        cur = cur.getparent()
    return ""


def _common_value_words(values: list[str]) -> set[str]:
    toks = [tokens(re.sub(r"[\d.,$€£%()]+", " ", v)) for v in values if v]
    if len(toks) < 2:
        return set()
    cnt = Counter(t for ts in toks for t in ts)
    return {t for t, n in cnt.items() if n >= 0.8 * len(toks)}


# --------------------------------------------------------------------------------------- regions


def find_repeated(doc: Doc) -> list[Region]:
    body = doc.root.root.find(".//body")
    if body is None:
        body = doc.root.root
    regions: list[Region] = []
    for parent in iter_elements(body):
        kids = [c for c in parent if isinstance(c.tag, str) and c.tag not in IGNORED_TAGS]
        if len(kids) < 3 or _in_chrome(parent):
            continue
        groups: dict[tuple, list[etree._Element]] = defaultdict(list)
        for k in kids:
            groups[_sig(k)].append(k)
        for items in groups.values():
            if len(items) < 3:
                continue
            leaves = [sum(1 for e in iter_elements(i) if _has_alnum(own_text(e))) for i in items]
            if statistics.median(leaves) < 2:
                continue
            regions.append(_build_repeated(doc, items, len(regions)))
    regions = [r for r in regions if r.slots]
    return regions


def _header_info(items: list[etree._Element]) -> tuple[list[str], tuple[str, str, str]] | None:
    first = items[0]
    if first.tag == "tr":
        table = next((a for a in first.iterancestors("table")), None)
        if table is None:
            return None
        ths = table.xpath(".//tr[th and not(td)][1]/th")
        if len(ths) >= 2 and first.find("td") is not None:
            return [normalize_ws(text_of(t)) for t in ths], (
                "td",
                "ancestor::table[1]//tr[th and not(td)][1]",
                "th",
            )
    if first.get("role") == "row":
        grid = next(
            (a for a in first.iterancestors() if a.get("role") in {"grid", "table", "treegrid"}), None
        )
        if grid is None:
            return None
        hs = grid.xpath(".//*[@role='row'][*[@role='columnheader']][1]/*[@role='columnheader']")
        if hs:
            cell_role = "gridcell" if first.xpath("./*[@role='gridcell']") else "cell"
            return [normalize_ws(text_of(h)) for h in hs], (
                f'*[@role="{cell_role}"]',
                f'ancestor::*[@role="{grid.get("role")}"][1]//*[@role="row"][*[@role="columnheader"]][1]',
                '*[@role="columnheader"]',
            )
    return None


def _build_repeated(doc: Doc, items: list[etree._Element], n: int) -> Region:
    hdr = _header_info(items)
    per_item: list[dict[tuple, etree._Element]] = []
    header_slots: dict[int, list[etree._Element | None]] = {}
    for item in items:
        m: dict[tuple, etree._Element] = {}
        cells = []
        if hdr:
            cells = [
                c
                for c in item
                if isinstance(c.tag, str) and (c.tag in {"td", "th"} or c.get("role") in {"gridcell", "cell"})
            ]
        for el in iter_elements(item):
            in_cell = next((c for c in cells if c is el or el in c.iterancestors()), None)
            path = _relpath(item, el)
            ot = own_text(el)
            if _has_alnum(ot) and in_cell is None and el.tag not in {"button", "option", "label"}:
                m[(path, "text")] = el
            for a in _value_attrs(el):
                m[(path, a)] = el
        for i, c in enumerate(cells):
            header_slots.setdefault(i, []).append(c)
        per_item.append(m)
    # pad header slots for rows with fewer cells
    for col in header_slots.values():
        col.extend([None] * (len(items) - len(col)))

    counts = Counter(k for m in per_item for k in m)
    min_count = max(2, int(0.5 * len(items) + 0.5))
    slots: list[Slot] = []
    item_root_tokens = class_tokens(items[0])
    for key, cnt in counts.items():
        if cnt < min_count:
            continue
        path, source = key
        els = [m.get(key) for m in per_item]
        vals = [read(wrap(e), source) if e is not None else None for e in els]
        present = [v for v in vals if v]
        distinct = set(present)
        if source not in {"text", "href", "src", "value"} and len(distinct) <= 1:
            # constant attribute -> label for its element, not a value
            continue
        if source == "text" and len(distinct) <= 1 and len(present) > 2:
            continue  # constant copy such as "Add to cart"
        if (
            source in {"title", "alt", "aria-label"}
            and not any(value_like(v) for v in present)
            and len(distinct) <= 1
        ):
            continue
        el0 = next(e for e in els if e is not None)
        s = Slot(id=f"r{n}.s{len(slots)}", source=source, elements=els, values=vals, tag=el0.tag)
        _label_slot(s, el0, items[0], item_root_tokens)
        s.composite = source == "text" and any(_has_alnum(own_text(c)) for c in el0.iter() if c is not el0)
        slots.append(s)
    if hdr:
        names, triple = hdr
        for i, col in header_slots.items():
            if i >= len(names) or not names[i]:
                continue
            vals = [read(wrap(c), "text") if c is not None else None for c in col]
            s = Slot(
                id=f"r{n}.c{i}",
                source="text",
                elements=col,
                values=vals,
                label_text=names[i],
                header=triple,
                tag=col[0].tag if col[0] is not None else "td",
            )
            s.add_labels(tokens(names[i]), 1.0)
            slots.append(s)
    kind = "table" if hdr else "repeated"
    hint = next((items[0].get(a) for a in [*TEST_ATTRS, "data-component"] if items[0].get(a)), None) or (
        stable_classes(items[0])[0] if stable_classes(items[0]) else items[0].tag
    )
    return Region(
        id=f"r{n}",
        kind=kind,
        items=items,
        slots=slots,
        name_hint=hint,
        heading=_nearest_heading(items[0].getparent()),
    )


def _label_slot(s: Slot, el: etree._Element, item: etree._Element, root_tokens: set[str]) -> None:
    s.add_labels(class_tokens(el) - root_tokens if el is not item else set(), 1.0)
    for a in (*TEST_ATTRS, "itemprop", "name", "data-field", "id"):
        v = el.get(a)
        if v and not value_like(v):
            s.add_labels(tokens(v) - NOISE, 1.0)
    for a in ("aria-label", "title"):
        v = el.get(a)
        if v and not value_like(v) and s.source != a:
            s.add_labels(tokens(v), 1.0)
    if s.source.startswith("data-"):
        words = tokens(s.source[5:])
        s.add_labels(words - NOISE or words, 1.0)
    s.add_labels(ATTR_HINTS.get(s.source, set()), 1.0)
    if s.source == "text" or s.source in ("aria-label", "title"):
        s.add_labels(TAG_HINTS.get(el.tag, set()), 0.5)
        for a, v in el.attrib.items():
            if a.startswith("data-") and not v and a != RSID:  # <span data-price>
                s.add_labels(tokens(a[5:]) - NOISE, 0.9)
    cur = el.getparent()
    if s.source == "text" and cur is not None and cur is not item and not normalize_ws(own_text(cur)):
        s.add_labels(TAG_HINTS.get(cur.tag, set()), 0.5)  # <h3><a>name</a></h3>
    while cur is not None and cur is not item and el is not item:
        s.add_labels(class_tokens(cur) - root_tokens, 0.6)
        for a in ("itemprop", *TEST_ATTRS):
            if cur.get(a):
                s.add_labels(tokens(cur.get(a)) - NOISE, 0.6)
        if cur.get("aria-label") and not value_like(cur.get("aria-label") or ""):
            s.add_labels(tokens(cur.get("aria-label")), 0.6)
        cur = cur.getparent()
    present = s.present
    distinct = {v.casefold() for v in present}
    if 1 < len(distinct) <= 5 and len(present) >= 3:
        for v in distinct:
            s.add_labels(tokens(v), 0.5)
    if s.source != "href":  # "item.html?sku=..." is a link to the item, not its number
        s.add_labels(_common_value_words(present), 0.8)


def find_pairs(doc: Doc, skip: set[etree._Element]) -> Region:
    root = doc.root.root
    slots: list[Slot] = []
    used: set[int] = set()

    def add(label: str, el: etree._Element | None, source: str = "text") -> None:
        if el is None or id(el) in used or el in skip:
            return
        label = normalize_ws(label).rstrip(":").strip()
        if not label or len(label) > 40:
            return
        val = read(wrap(el), source)
        if not val:
            return
        used.add(id(el))
        s = Slot(
            id=f"p{len(slots)}", source=source, elements=[el], values=[val], label_text=label, tag=el.tag
        )
        s.add_labels(tokens(label), 1.0)
        s.add_labels(class_tokens(el), 0.5)
        slots.append(s)

    for dt in root.iter("dt"):
        dd = dt.getnext()
        while dd is not None and dd.tag != "dd":
            dd = dd.getnext()
        add(text_of(dt), dd)
    for tr in root.iter("tr"):
        ths, tds = tr.findall("th"), tr.findall("td")
        if len(ths) == 1 and len(tds) == 1:
            add(text_of(ths[0]), tds[0])
    for lab in root.iter("label"):
        target = lab.get("for")
        if target:
            el = next(iter(root.xpath(f"//*[@id='{target}']")), None)
            if el is not None:
                add(text_of(lab), el, "value" if el.tag in {"input", "select", "textarea"} else "text")
    for el in iter_elements(root):
        if _in_chrome(el):
            continue
        ot = own_text(el)
        kids = [c for c in el if isinstance(c.tag, str)]
        if ot.endswith(":") and kids:
            add(ot, kids[0])
            continue
        if el.tag in {"dt", "th", "label", "dd", "td"} or not _has_alnum(ot) or kids:
            continue
        nxt = el.getnext()
        parent = el.getparent()
        if nxt is None or parent is None or not isinstance(nxt.tag, str):
            continue
        siblings = [c for c in parent if isinstance(c.tag, str)]
        if not 2 <= len(siblings) <= 4 or siblings[0] is not el:
            continue
        ntext = normalize_ws(text_of(nxt))
        labelish = _is_label_el(el)
        if (
            len(ot) <= 30
            and len(ot.split()) <= 4
            and (re.search(r"\d", ntext) or labelish)
            and not re.search(r"\d{2,}", ot)
        ):
            add(ot, nxt)
    return Region(id="pairs", kind="pairs", items=[root], slots=slots, name_hint="details")


def find_page_slots(doc: Doc, skip: set[etree._Element]) -> Region:
    root = doc.root.root
    body = root.find(".//body")
    slots: list[Slot] = []
    for el in iter_elements(body if body is not None else root):
        if el in skip or _in_chrome(el) or el.tag in {"button", "option", "label", "script"}:
            continue
        ot = own_text(el)
        semantic = el.get("itemprop") or el.tag in {"h1", "h2", "h3"} or class_tokens(el) or el.get("id")
        if _has_alnum(ot) and semantic:
            s = Slot(
                id=f"g{len(slots)}", source="text", elements=[el], values=[read(wrap(el), "text")], tag=el.tag
            )
            _label_slot(s, el, root, set())
            slots.append(s)
        for a in ("content", "value", "datetime"):
            if el.get(a) and (el.get("itemprop") or el.tag in {"input", "meta", "time"}):
                s = Slot(id=f"g{len(slots)}", source=a, elements=[el], values=[el.get(a)], tag=el.tag)
                _label_slot(s, el, root, set())
                slots.append(s)
    return Region(id="page", kind="page", items=[root], slots=slots, name_hint="page")


NEXT_RE = re.compile(r"^\s*(next|next page|go to next page|›|»|>|→|weiter|sljedeća)\s*$", re.I)


def find_next_controls(doc: Doc) -> list[etree._Element]:
    out = []
    for el in doc.root.root.iter("a", "button"):
        txt = normalize_ws(text_of(el))
        lab = el.get("aria-label") or el.get("title") or ""
        cls = el.get("class") or ""
        if (
            NEXT_RE.match(txt)
            or NEXT_RE.match(lab)
            or el.get("rel") == "next"
            or re.search(r"(^|[\s_-])next($|[\s_-])", cls)
        ):
            out.append(el)
    return out


def classify_page(regions: list[Region], forms: list[dict], next_controls: list) -> str:
    rep = [r for r in regions if r.kind in {"repeated", "table"}]
    pairs = next((r for r in regions if r.kind == "pairs"), None)
    n_pairs = len(pairs.slots) if pairs else 0
    big_tables = [r for r in rep if r.kind == "table" and r.size >= 5]
    cards = [r for r in rep if r.kind == "repeated" and r.size >= 6 and len(r.slots) >= 3]
    kpi_like = pairs and sum(
        1
        for s in pairs.slots
        if classify_value(s.values[0] or "") in {"currency", "integer", "percent", "decimal"}
    )
    if forms and any(f["inputs"] >= 2 and f.get("password") for f in forms) and not rep:
        return "form"
    if big_tables and kpi_like and kpi_like >= 3:
        return "dashboard"
    if n_pairs >= 5 and not cards:
        return "detail"
    if big_tables and not cards:
        return "table"
    if cards or (rep and next_controls):
        return "list"
    if n_pairs >= 3:
        return "detail"
    if forms:
        return "form"
    return "unknown"


LABEL_CLASS = {"label", "key", "caption", "term"}


def _is_label_el(el: etree._Element) -> bool:
    return el.tag in {"dt", "th", "label"} or bool(
        LABEL_CLASS & {t for c in stable_classes(el) for t in tokens(c)}
    )


def _is_pair_row(item: etree._Element) -> bool:
    """A row that is one label + one value (dt/dd, th/td, or label-classed element + sibling)."""
    if item.find(".//dt") is not None or (item.find(".//th") is not None and item.find(".//td") is not None):
        return True
    kids = [c for c in item if isinstance(c.tag, str)]
    return len(kids) == 2 and _is_label_el(kids[0])


def analyze(doc: Doc, title: str = "") -> PageAnalysis:
    regions = find_repeated(doc)
    # Big repeated regions own their items; pairs inside them belong to them
    skip: set[etree._Element] = set()
    for r in regions:
        pair_rows = all(_is_pair_row(it) for it in r.items)
        if (r.size >= 5 or r.kind == "table") and not pair_rows:
            for it in r.items:
                skip.update(it.iter())
    pairs = find_pairs(doc, skip)
    page = find_page_slots(doc, skip)
    forms = []
    for f in doc.root.root.iter("form"):
        inputs = f.xpath(".//input[not(@type='hidden')]|.//select|.//textarea")
        forms.append(
            {
                "inputs": len(inputs),
                "password": bool(f.xpath(".//input[@type='password']")),
                "id": f.get("id"),
                "fields": [i.get("name") or i.get("id") for i in inputs],
            }
        )
    nexts = find_next_controls(doc)
    all_regions = [*regions, *([pairs] if pairs.slots else []), page]
    buttons = [normalize_ws(text_of(b)) or (b.get("aria-label") or "") for b in doc.root.root.iter("button")]
    return PageAnalysis(
        url=doc.url,
        title=title,
        page_type=classify_page(all_regions, forms, nexts),
        regions=all_regions,
        next_controls=nexts,
        buttons=list(dict.fromkeys(b for b in buttons if b)),
        forms=forms,
    )
