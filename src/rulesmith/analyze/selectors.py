"""Selector candidate generation and scoring.

Preference order (stability weight):
  data-testid/data-test/data-qa (1.0) > itemprop / data-field / name (0.95) >
  header/label-anchored XPath (0.9) > aria-label / role (0.85) > non-generated #id (0.85) >
  semantic class (0.75) > class chain (0.7) > tag-only (0.55) > structural nth-of-type (0.4)

Candidates are always *verified* against the captured DOM: a candidate only survives if it
selects exactly the intended element(s) in every item where the target exists.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from lxml import etree

from rulesmith.dom import RSID, Doc, rsid, wrap
from rulesmith.rules.models import Selector
from rulesmith.rules.transforms import normalize_ws

TEST_ATTRS = ["data-testid", "data-test", "data-qa", "data-cy", "data-test-id"]
SEMANTIC_ATTRS = ["itemprop", "data-field", "name", "data-component", "data-role"]
HASH_CLASS = re.compile(
    r"^(css|sc|jsx|emotion|styled|tw|svelte)-[\w-]+$"
    r"|^[A-Za-z]+_[A-Za-z]+__[A-Za-z0-9_-]{5}$"  # CSS-modules  Card_title__3xYz9
    r"|^_(?=[\w-]*\d)[\w-]{4,}$"  # _a1b2c
    r"|^[a-z]{1,3}[0-9][a-z0-9]{3,}$"  # a1b2c3
    r"|^(?=[a-zA-Z0-9]*\d)(?=[a-zA-Z0-9]*[a-zA-Z])[a-zA-Z0-9]{8,}$"  # long random tokens with digits
)
GENERATED_ID = re.compile(r"^(?:[a-z]+[-_])?\d{3,}$|^:r\w+:$|^[a-f0-9-]{12,}$|^(ember|react|vue|ng)\d+")
STATE_CLASS = re.compile(
    r"(^|-|_)(active|selected|open|disabled|hidden|visible|is-|has-|out|on|off)($|-|_)|--"
)


def is_stable_class(c: str) -> bool:
    return bool(c) and not HASH_CLASS.search(c) and not STATE_CLASS.search(c) and len(c) < 40


def stable_classes(el: etree._Element) -> list[str]:
    return [c for c in (el.get("class") or "").split() if is_stable_class(c)]


def css_str(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def xp_str(v: str) -> str:
    if '"' not in v:
        return f'"{v}"'
    if "'" not in v:
        return f"'{v}'"
    parts = v.split('"')
    return "concat(" + ", '\"', ".join(f'"{p}"' for p in parts) + ")"


def value_like(v: str) -> bool:
    """Attribute values that carry data (digits, long text) make bad *locators*."""
    return bool(re.search(r"\d", v)) or len(v) > 40


@dataclass
class Candidate:
    selector: Selector
    weight: float
    score: float = 0.0

    def key(self) -> str:
        return (self.selector.css or self.selector.xpath or "") + "|" + self.selector.attr


def _sel(
    css: str | None = None, xpath: str | None = None, attr: str = "text", w: float = 0.5, strategy: str = ""
) -> Candidate:
    return Candidate(Selector(css=css, xpath=xpath, attr=attr, stability=round(w, 2), strategy=strategy), w)


def element_candidates(
    el: etree._Element,
    scope: etree._Element | None,
    attr: str = "text",
    label: str | None = None,
    header: tuple[str, str, str] | None = None,
) -> list[Candidate]:
    """Locators for `el`, relative to `scope` (an item root) or the document when scope is None.

    label:  text of an associated label element (dt/th/label/sibling) -> label-anchored XPath
    header: (cell_xpath_step, header_row_xpath_from_item, header_cell_step) for column cells
    """
    tag = el.tag if isinstance(el.tag, str) else "*"
    out: list[Candidate] = []
    rel = scope is not None
    if el is scope:
        return [_sel(xpath=".", attr=attr, w=1.0, strategy="self")]

    for a in TEST_ATTRS:
        v = el.get(a)
        if v and not value_like(v):
            out.append(_sel(css=f"[{a}={css_str(v)}]", attr=attr, w=1.0, strategy="testid"))
    for a in SEMANTIC_ATTRS:
        v = el.get(a)
        if v and not value_like(v):
            out.append(_sel(css=f"{tag}[{a}={css_str(v)}]", attr=attr, w=0.95, strategy=a))
    if header:
        cell_step, header_row, header_cell = header
        out.append(
            _sel(
                xpath=f"./{cell_step}[count({header_row}/{header_cell}[normalize-space(.)={xp_str(label or '')}]"
                f"/preceding-sibling::{header_cell}) + 1]",
                attr=attr,
                w=0.9,
                strategy="header",
            )
        )
    elif label:
        lab = xp_str(label)
        prefix = ".//" if rel else "//"
        if tag == "dd":
            out.append(
                _sel(
                    xpath=f"{prefix}dt[normalize-space(.)={lab}]/following-sibling::dd[1]",
                    attr=attr,
                    w=0.9,
                    strategy="label",
                )
            )
        elif tag == "td":
            out.append(
                _sel(
                    xpath=f"{prefix}tr[th[normalize-space(.)={lab}]]/td[1]",
                    attr=attr,
                    w=0.9,
                    strategy="label",
                )
            )
        elif el.get("id"):
            out.append(
                _sel(
                    xpath=f"{prefix}*[@id=//label[normalize-space(.)={lab}]/@for]",
                    attr=attr,
                    w=0.9,
                    strategy="label",
                )
            )
        out.append(
            _sel(
                xpath=f"{prefix}*[normalize-space(text())={lab}]/following-sibling::*[1]",
                attr=attr,
                w=0.85,
                strategy="label",
            )
        )
        out.append(
            _sel(
                xpath=f"{prefix}*[starts-with(normalize-space(text()), {lab})]/*[1]",
                attr=attr,
                w=0.8,
                strategy="label",
            )
        )
    aria = el.get("aria-label")
    if aria and not value_like(aria):
        out.append(_sel(css=f"{tag}[aria-label={css_str(aria)}]", attr=attr, w=0.85, strategy="aria"))
    role = el.get("role")
    if role and role not in {"presentation", "none"}:
        out.append(_sel(css=f"[role={css_str(role)}]", attr=attr, w=0.6, strategy="role"))
    eid = el.get("id")
    if eid and not GENERATED_ID.search(eid):
        out.append(
            _sel(
                css=f"#{eid}" if re.fullmatch(r"[A-Za-z][\w-]*", eid) else f"[id={css_str(eid)}]",
                attr=attr,
                w=0.85,
                strategy="id",
            )
        )
    if (
        attr not in ("text", "html", "own_text")
        and el.get(attr) is not None
        and not attr.startswith("data-rs")
    ):
        out.append(_sel(css=f"{tag}[{attr}]", attr=attr, w=0.6, strategy="attr-presence"))
    for a, v in el.attrib.items():
        if (
            a.startswith("data-")
            and a not in {RSID, *TEST_ATTRS, *SEMANTIC_ATTRS}
            and not re.search(r"\d", a)
        ):
            out.append(_sel(css=f"[{a}]", attr=attr, w=0.7 if v else 0.88, strategy="data-attr"))
    classes = stable_classes(el)
    for cls in classes[:3]:
        out.append(_sel(css=f"{tag}.{cls}", attr=attr, w=0.75, strategy="class"))
        out.append(_sel(css=f".{cls}", attr=attr, w=0.72, strategy="class"))
    parent = el.getparent()
    if parent is not None and parent is not scope and classes == []:
        pcls = stable_classes(parent)
        for pc in pcls[:2]:
            out.append(_sel(css=f".{pc} > {tag}", attr=attr, w=0.7, strategy="class-chain"))
    if tag in {"h1", "h2", "h3", "h4", "a", "img", "time", "input", "del", "s", "small", "dd", "td", "p"}:
        out.append(_sel(css=tag, attr=attr, w=0.55, strategy="tag"))
    out.append(_sel(xpath=structural_xpath(el, scope), attr=attr, w=0.4, strategy="structural"))
    # dedupe
    seen: set[str] = set()
    uniq = []
    for c in out:
        if c.key() not in seen:
            seen.add(c.key())
            uniq.append(c)
    return uniq


def structural_xpath(el: etree._Element, scope: etree._Element | None) -> str:
    steps = []
    cur: etree._Element | None = el
    while cur is not None and cur is not scope and isinstance(cur.tag, str) and cur.tag != "html":
        parent = cur.getparent()
        tag = cur.tag
        if parent is None:
            steps.append(tag)
            break
        same = [c for c in parent if c.tag == tag]
        steps.append(f"{tag}[{same.index(cur) + 1}]" if len(same) > 1 else tag)
        cur = parent
    path = "/".join(reversed(steps))
    return (
        f"./{path}" if scope is not None else f"/html/{path}" if not path.startswith("html") else f"/{path}"
    )


def verify_field_candidates(
    doc: Doc,
    cands: Sequence[Candidate],
    targets: Sequence[tuple[etree._Element | None, etree._Element | None]],
) -> list[Candidate]:
    """Score candidates by how often they select exactly the target element.

    targets: (scope_item_or_None, target_element_or_None) for each item.
    """
    scored = []
    present = [(s, t) for s, t in targets if t is not None]
    if not present:
        return []
    for c in cands:
        hits: float = 0
        for scope, target in present:
            els = doc.select(c.selector, wrap(scope) if scope is not None else None)
            if els and rsid(els[0]) == target.get(RSID):
                hits += 1 if len(els) == 1 or c.selector.xpath else 0.85
        # a selector that fires in items where the target is absent is a precision problem
        false_pos = 0
        for scope, target in targets:
            if target is None and scope is not None and doc.select(c.selector, wrap(scope)):
                false_pos += 1
        recall = hits / len(present)
        # weak locators (tag-only, structural) must be exact on every item; strong ones may miss a few
        if recall < 0.8 or (c.weight <= 0.55 and recall < 1.0):
            continue
        penalty = false_pos / max(1, len(targets))
        c.score = round(recall * c.weight * (1 - penalty), 4)
        if c.score > 0:
            scored.append(c)
    scored.sort(key=lambda c: (-c.score, len(c.key())))
    return scored


def container_candidates(items: Sequence[etree._Element]) -> list[Candidate]:
    first = items[0]
    tag = first.tag if isinstance(first.tag, str) else "*"
    out: list[Candidate] = []
    for a in TEST_ATTRS:
        v = first.get(a)
        if v and all(i.get(a) == v for i in items):
            out.append(_sel(css=f"[{a}={css_str(v)}]", w=1.0, strategy="testid"))
    for a in [*SEMANTIC_ATTRS, "itemtype"]:
        v = first.get(a)
        if v and all(i.get(a) == v for i in items):
            out.append(_sel(css=f"{tag}[{a}={css_str(v)}]", w=0.95, strategy=a))
    role = first.get("role")
    common = set(stable_classes(first))
    for i in items[1:]:
        common &= set(stable_classes(i))
    for c in sorted(common):
        out.append(_sel(css=f"{tag}.{c}", w=0.8, strategy="class"))
        if role:
            out.append(_sel(css=f"[role={css_str(role)}].{c}", w=0.82, strategy="role+class"))
    parent = first.getparent()
    if parent is not None:
        anchors = []
        for a in TEST_ATTRS:
            if parent.get(a):
                anchors.append((f"[{a}={css_str(parent.get(a) or '')}]", 0.92))
        if parent.get("aria-label"):
            anchors.append((f"{parent.tag}[aria-label={css_str(parent.get('aria-label') or '')}]", 0.85))
        pid = parent.get("id")
        if pid and not GENERATED_ID.search(pid):
            anchors.append((f"#{pid}", 0.82))
        for c in stable_classes(parent)[:2]:
            anchors.append((f"{parent.tag}.{c}", 0.75))
        if parent.get("role"):
            anchors.append((f"[role={css_str(parent.get('role') or '')}]", 0.7))
        for anchor_css, w in anchors:
            out.append(_sel(css=f"{anchor_css} > {tag}", w=w, strategy="parent-anchor"))
            if role:
                out.append(
                    _sel(css=f"{anchor_css} > {tag}[role={css_str(role)}]", w=w, strategy="parent-anchor")
                )
            if first.get("data-component"):
                pass
        if role:
            out.append(_sel(css=f"[role={css_str(role)}]", w=0.55, strategy="role"))
        # anchors further up: "table.activity > tbody > tr", "#orders > div > article"
        chain = [tag]
        anc = parent
        for _depth in range(3):
            if anc is None or not isinstance(anc.tag, str) or anc.tag in {"html", "body"}:
                break
            anchor = _anchor(anc)
            if anchor and anc is not parent:
                out.append(
                    _sel(
                        css=f"{anchor[0]} > {' > '.join(chain)}",
                        w=anchor[1] - 0.05,
                        strategy="ancestor-anchor",
                    )
                )
            chain.insert(0, anc.tag)
            anc = anc.getparent()
    out.append(_sel(xpath=_structural_group_xpath(first), w=0.4, strategy="structural"))
    seen: set[str] = set()
    return [c for c in out if not (c.key() in seen or seen.add(c.key()))]  # type: ignore[func-returns-value]


def _anchor(el: etree._Element) -> tuple[str, float] | None:
    for a in TEST_ATTRS:
        if el.get(a):
            return f"[{a}={css_str(el.get(a) or '')}]", 0.92
    eid = el.get("id")
    if eid and not GENERATED_ID.search(eid) and re.fullmatch(r"[A-Za-z][\w-]*", eid):
        return f"#{eid}", 0.85
    if el.get("aria-label") and not value_like(el.get("aria-label") or ""):
        return f"{el.tag}[aria-label={css_str(el.get('aria-label') or '')}]", 0.85
    cls = stable_classes(el)
    if cls:
        return f"{el.tag}.{cls[0]}", 0.8
    return None


def _structural_group_xpath(first: etree._Element) -> str:
    parent = first.getparent()
    assert parent is not None
    p = structural_xpath(parent, None)
    cls = (first.get("class") or "").split()
    if cls:
        return f"{p}/{first.tag}[contains(concat(' ', normalize-space(@class), ' '), ' {cls[0]} ')]"
    return f"{p}/{first.tag}"


def verify_container_candidates(
    doc: Doc, cands: Sequence[Candidate], items: Sequence[etree._Element]
) -> list[Candidate]:
    want = {i.get(RSID) for i in items}
    scored = []
    for c in cands:
        got = {rsid(e) for e in doc.select(c.selector)}
        if not got:
            continue
        tp = len(want & got)
        precision, recall = tp / len(got), tp / len(want)
        if precision < 0.98 or recall < 0.9:
            continue
        f1 = 2 * precision * recall / (precision + recall)
        c.score = round(f1 * c.weight, 4)
        scored.append(c)
    scored.sort(key=lambda c: (-c.score, len(c.key())))
    return scored


def document_candidates_for_text(
    doc: Doc, pattern: re.Pattern[str], tags: tuple[str, ...] = ("button", "a")
) -> list[etree._Element]:
    found = []
    for el in doc.root.root.iter(*tags):
        txt = normalize_ws("".join(el.itertext()))
        lab = el.get("aria-label") or el.get("title") or ""
        cls = el.get("class") or ""
        if (
            pattern.search(txt)
            or pattern.search(lab)
            or el.get("rel") == "next"
            or re.search(r"\bnext\b", cls, re.I)
        ):
            found.append(el)
    return found
