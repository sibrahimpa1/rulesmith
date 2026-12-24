"""How much site change can a selector take?

A captured page is changed the way front-end releases change pages (classes renamed, wrappers added,
elements moved, ...), the selectors run on every variant, and the values are compared with the originals.
Two numbers come out per field:

  strength  weighted share of variants in which the field still reads the right value
  wrong     weighted share in which it silently reads something else, which is worse than reading nothing

`best_chain` tries every ordered combination of up to three selectors and keeps the one that survives most.
The weights are a judgement about how often each kind of change happens, not a measurement.
"""

from __future__ import annotations

import copy
import hashlib
import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

from rulesmith.analyze.selectors import SEMANTIC_ATTRS, TEST_ATTRS
from rulesmith.dom import IGNORED_TAGS, RSID, Doc, rsid, wrap
from rulesmith.engine import extract_field
from rulesmith.rules.models import Container, FieldRule, Selector

WRONG_COST = 2.0
MAX_ITEMS = 12


def _h(text: str, seed: int) -> int:
    return int(hashlib.sha1(f"{seed}:{text}".encode()).hexdigest()[:8], 16)


def _elements(root: etree._Element) -> list[etree._Element]:
    body = root.find(".//body")
    return [e for e in (body if body is not None else root).iter() if isinstance(e.tag, str)]


def _content(root: etree._Element) -> list[etree._Element]:
    return [e for e in _elements(root) if e.tag not in IGNORED_TAGS and e.tag != "body"]


def rename_classes(root: etree._Element, seed: int) -> None:
    """seed 0 renames every class (CSS-in-JS move); other seeds rename about half of the names."""
    for e in _elements(root):
        if e.get("class"):
            e.set(
                "class",
                " ".join(
                    f"x{_h(c, seed):08x}" if seed == 0 or _h(c, seed) % 2 else c
                    for c in e.get("class", "").split()
                ),
            )


def rename_test_ids(root: etree._Element, seed: int) -> None:
    for e in _elements(root):
        for a in TEST_ATTRS:
            v = e.get(a)
            if v and (seed == 0 or _h(v, seed) % 2):
                e.set(a, f"t-{_h(v, 7) % 9973}")


def rename_ids(root: etree._Element, seed: int) -> None:
    for e in _elements(root):
        if e.get("id"):
            e.set("id", f"i-{_h(e.get('id', ''), seed) % 99991}")


def rename_data(root: etree._Element, seed: int) -> None:
    """Rename markers such as itemprop="price" and data-price. Attributes that hold data keep it."""
    for e in _elements(root):
        for a in SEMANTIC_ATTRS:
            v = e.get(a)
            if v and (seed == 0 or _h(v, seed) % 2):
                e.set(a, f"{v}-{_h(v, 5) % 97}")
        for a in [k for k in e.attrib if k.startswith("data-") and k != RSID and k not in TEST_ATTRS]:
            if a not in SEMANTIC_ATTRS and not e.get(a):
                del e.attrib[a]
                e.set(f"{a}-{_h(a, 5) % 97}", "")


def drop_aria(root: etree._Element, _seed: int) -> None:
    """Region names change ("Parts" to "All parts"); labels that carry a value stay."""
    for e in _elements(root):
        v = e.get("aria-label")
        if v and not any(ch.isdigit() for ch in v):
            e.set("aria-label", f"All {v.lower()}")


def add_wrappers(root: etree._Element, seed: int) -> None:
    for e in _content(root):
        parent = e.getparent()
        if parent is None or e.tag in {"tr", "td", "th", "tbody", "thead", "li", "dt", "dd", "option"}:
            continue
        if len(e) == 0 and _h(e.get(RSID, ""), seed) % 2:
            box = etree.Element("div")
            box.tail, e.tail = e.tail, None
            parent.replace(e, box)
            box.append(e)


def add_siblings(root: etree._Element, seed: int, items: Sequence[etree._Element] = ()) -> None:
    """A badge appears at the top of some records."""
    for i, item in enumerate(items):
        if (i + seed) % 2:
            continue
        badge = etree.Element("span")
        badge.set("class", "promo")
        badge.text = "New"
        item.insert(0, badge)


SWAP = {"span": "div", "h2": "h3", "h3": "h4", "p": "div", "strong": "b", "article": "div", "section": "div"}


def swap_tags(root: etree._Element, _seed: int) -> None:
    for e in _content(root):
        if e.tag in SWAP:
            e.tag = SWAP[e.tag]


def reorder(root: etree._Element, _seed: int, items: Sequence[etree._Element] = ()) -> None:
    """Move the first block of every record to the end (columns move together with their headers)."""
    rows = {id(i): i for i in items}
    for i in items:
        for t in i.iterancestors("table"):
            rows.update({id(r): r for r in t.iter("tr")})
        parent = i.getparent()
        if i.get("role") == "row" and parent is not None:
            rows.update({id(r): r for r in parent if r.get("role") == "row"})
    for r in rows.values():
        if len(r) > 1:
            r.append(r[0])


def reword_labels(root: etree._Element, _seed: int) -> None:
    for e in _content(root):
        if e.tag in {"dt", "th", "label"} or e.get("role") == "columnheader":
            for t in [e, *e.iter()]:
                if t.text and t.text.strip():
                    t.text = f"{t.text.strip()} info"
                    break


@dataclass(frozen=True)
class Change:
    id: str
    label: str
    weight: float
    apply: Callable[..., None]
    seeds: tuple[int, ...] = (0,)
    scoped: bool = False


CHANGES = [
    Change("classes", "Classes renamed", 3, rename_classes, (0, 1, 2)),
    Change("test_ids", "Test ids renamed", 2, rename_test_ids, (0, 1)),
    Change("wrappers", "Wrappers added", 2, add_wrappers, (0, 1)),
    Change("siblings", "Badge added", 2, add_siblings, (0, 1), scoped=True),
    Change("order", "Order changed", 1.5, reorder, scoped=True),
    Change("tags", "Tags swapped", 1.5, swap_tags),
    Change("data", "Data attributes renamed", 1.5, rename_data, (0, 1)),
    Change("aria", "Aria labels reworded", 1, drop_aria),
    Change("ids", "Ids renamed", 1, rename_ids),
    Change("labels", "Labels reworded", 1, reword_labels),
]


@dataclass
class Variant:
    change: Change
    weight: float
    doc: Doc
    scopes: list[Any]


def _scopes(doc: Doc, item_ids: Sequence[str | None]) -> list[Any]:
    if not item_ids:
        return [None]
    by_id = {e.get(RSID): e for e in doc.root.root.iter() if isinstance(e.tag, str)}
    return [wrap(by_id[i]) for i in item_ids if i and i in by_id]


def variants(doc: Doc, item_ids: Sequence[str | None]) -> list[Variant]:
    out = []
    ids = list(item_ids)[:MAX_ITEMS]
    for ch in CHANGES:
        for seed in ch.seeds:
            root = copy.deepcopy(doc.root.root)
            if ch.scoped:
                by_id = {e.get(RSID): e for e in root.iter() if isinstance(e.tag, str)}
                ch.apply(root, seed, [by_id[i] for i in ids if i in by_id])
            else:
                ch.apply(root, seed)
            d = Doc("<html></html>", doc.url)
            d.root = wrap(root)
            out.append(Variant(ch, ch.weight / len(ch.seeds), d, _scopes(d, ids)))
    return out


# one entry per variant, then per record: 1 right, 0 nothing, -1 wrong
Outcome = list[list[int]]


def outcomes(f: FieldRule, sel: Selector, truth: Sequence[Any], vs: Sequence[Variant]) -> Outcome:
    probe = f.model_copy(update={"selectors": [sel]})
    out = []
    for v in vs:
        row = []
        for scope, want in zip(v.scopes, truth, strict=False):
            got = extract_field(v.doc, probe, scope).value
            row.append(0 if got is None else 1 if got == want else -1)
        out.append(row)
    return out


@dataclass
class Strength:
    strength: float
    wrong: float
    survived: dict[str, float] = field(default_factory=dict)  # change id -> share right
    misread: dict[str, float] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "strength": round(self.strength, 3),
            "wrong": round(self.wrong, 3),
            "changes": [
                {
                    "id": c.id,
                    "label": c.label,
                    "right": round(self.survived.get(c.id, 0), 3),
                    "wrong": round(self.misread.get(c.id, 0), 3),
                }
                for c in CHANGES
            ],
        }


def chain_strength(chain: Sequence[Outcome], truth: Sequence[Any], vs: Sequence[Variant]) -> Strength:
    """The extractor takes the first selector that yields a value, so a wrong early hit hides a right later one."""
    want = [i for i, t in enumerate(truth) if t is not None]
    right = wrong = total = 0.0
    ok: dict[str, float] = {}
    bad: dict[str, float] = {}
    for n, v in enumerate(vs):
        r = w = 0
        for i in range(len(truth)):
            hit = next((o[n][i] for o in chain if i < len(o[n]) and o[n][i] != 0), 0)
            if i in want and hit == 1:
                r += 1
            elif hit == -1:
                w += 1
        share, miss = r / max(1, len(want)), w / max(1, len(truth))
        right += v.weight * share
        wrong += v.weight * miss
        total += v.weight
        ok[v.change.id] = ok.get(v.change.id, 0) + share / len(v.change.seeds)
        bad[v.change.id] = bad.get(v.change.id, 0) + miss / len(v.change.seeds)
    return Strength(right / max(total, 1e-9), wrong / max(total, 1e-9), ok, bad)


def best_chain(
    f: FieldRule, pool: Sequence[Selector], truth: Sequence[Any], vs: Sequence[Variant], size: int = 3
) -> tuple[list[Selector], Strength, list[Strength]]:
    """The strongest ordered chain of up to `size` selectors, and the strength of each one alone.
    Only selectors that read every known value on the unchanged page belong in `pool`."""
    results = [outcomes(f, s, truth, vs) for s in pool]
    single = [chain_strength([r], truth, vs) for r in results]
    ranked = sorted(range(len(pool)), key=lambda i: WRONG_COST * single[i].wrong - single[i].strength)[:9]
    best: tuple[tuple[float, float, int], tuple[int, ...], Strength] | None = None
    for k in range(1, min(size, len(ranked)) + 1):
        for combo in itertools.permutations(ranked, k):
            st = chain_strength([results[i] for i in combo], truth, vs)
            stab = sum(pool[i].stability or 0.4 for i in combo) / k
            key = (round(st.strength - WRONG_COST * st.wrong, 4), round(stab, 3), -k)
            if best is None or key > best[0]:
                best = (key, combo, st)
    if best is None:
        return [], Strength(0, 0), []
    return [pool[i] for i in best[1]], best[2], single


def field_strength(f: FieldRule, truth: Sequence[Any], vs: Sequence[Variant]) -> Strength:
    return chain_strength([outcomes(f, s, truth, vs) for s in f.selectors], truth, vs)


def container_strength(c: Container, item_ids: Sequence[str | None], vs: Sequence[Variant]) -> Strength:
    want = {i for i in list(item_ids)[:MAX_ITEMS] if i}
    everything = {i for i in item_ids if i}
    right = wrong = total = 0.0
    ok: dict[str, float] = {}
    bad: dict[str, float] = {}
    for v in vs:
        _, found = v.doc.select_any(c.selectors)
        got = {rsid(x) for x in found}
        share = len(want & got) / max(1, len(want))
        miss = len(got - everything) / max(1, len(got))
        right += v.weight * share
        wrong += v.weight * miss
        total += v.weight
        ok[v.change.id] = ok.get(v.change.id, 0) + share / len(v.change.seeds)
        bad[v.change.id] = bad.get(v.change.id, 0) + miss / len(v.change.seeds)
    return Strength(right / max(total, 1e-9), wrong / max(total, 1e-9), ok, bad)
