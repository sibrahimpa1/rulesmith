"""Editing rules against stored captures: point at an element, see what changes, save a new version.

A draft is a base version plus a list of edits. The server keeps no draft state, so undo is dropping an
edit, and saving on top of a version that moved on is a merge: edits to untouched fields are carried over,
edits to fields that changed in the meantime are reported.
"""

from __future__ import annotations

import copy
import hashlib
from collections import OrderedDict
from collections.abc import Sequence
from typing import Annotated, Any, Literal

import cssselect
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field

from rulesmith import monitor, service
from rulesmith.analyze.generator import build_container, build_field, build_pagination, field_targets
from rulesmith.analyze.heuristic import Region, Slot, _build_repeated, _relpath, analyze
from rulesmith.analyze.selectors import element_candidates, verify_field_candidates
from rulesmith.dom import RSID, Doc, read, wrap
from rulesmith.engine import RunResult, extract_field, replay_ruleset
from rulesmith.quality import changed, index_records
from rulesmith.repair import RepairStep, repair_entity
from rulesmith.rules.models import Container, EntityRule, FieldRule, RuleSet, Selector, Transform
from rulesmith.rules.transforms import transforms_for_type, type_compat
from rulesmith.schema import SchemaField
from rulesmith.scoring import build_profiles, score_run
from rulesmith.snapshots import Snapshot
from rulesmith.store import Store
from rulesmith.strength import best_chain, container_strength, field_strength, variants

UserError = service.UserError


class SelectorIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    css: str | None = Field(None, max_length=500)
    xpath: str | None = Field(None, max_length=500)
    attr: str = Field("text", max_length=80, pattern=r"^[A-Za-z_][\w:.-]*$")
    stability: float | None = Field(None, ge=0, le=1)
    strategy: str | None = Field(None, max_length=40)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Literal["field", "container", "next"]
    entity: str = Field(max_length=100)
    field: str | None = Field(None, max_length=100)
    selectors: list[SelectorIn] = Field(min_length=1, max_length=5)
    transforms: Annotated[list[Transform] | None, Field(max_length=6)] = None


def to_selector(s: SelectorIn) -> Selector:
    if bool(s.css) == bool(s.xpath):
        raise UserError("give a CSS selector or an XPath, not both")
    try:
        if s.css:
            cssselect.parse(s.css)
        else:
            if "re:" in (s.xpath or ""):
                raise UserError("regular expressions are not supported in XPath here")
            etree.XPath(s.xpath or "")
    except (cssselect.SelectorError, etree.XPathError) as exc:
        raise UserError(f"not a valid selector: {s.css or s.xpath}") from exc
    return Selector(
        css=s.css, xpath=s.xpath, attr=s.attr, stability=s.stability, strategy=s.strategy or "manual"
    )


def _schema_field(app: str, page: str, entity: str, name: str) -> SchemaField | None:
    cfg = service.config_for(app, page)
    if not cfg or not cfg.schema:
        return None
    ent = next((e for e in cfg.schema.entities if e.name == entity), None)
    return next((f for f in ent.fields if f.name == name), None) if ent else None


def apply_edits(base: RuleSet, edits: Sequence[Edit]) -> RuleSet:
    rs = copy.deepcopy(base)
    for ed in edits:
        try:
            e = rs.entity(ed.entity)
        except KeyError as exc:
            raise UserError(f"no entity called {ed.entity}") from exc
        sels = [to_selector(s) for s in ed.selectors]
        if ed.target == "container":
            if e.kind != "list":
                raise UserError(f"{e.name} is a single record")
            e.container = Container(selectors=sels)
            page = next(p for p in rs.pages if e in p.entities)
            for w in page.wait_for:
                if (
                    w.selector
                    and base.entity(e.name).container
                    and _same_wait(w.selector, base.entity(e.name))
                ):
                    w.selector = Selector(css=sels[0].css, xpath=sels[0].xpath)
        elif ed.target == "next":
            if not e.pagination or e.pagination.type != "next_button":
                raise UserError(f"{e.name} has no next button")
            e.pagination.next = sels
        else:
            f = next((x for x in e.fields if x.name == ed.field), None)
            if f is None:
                sf = _schema_field(rs.app, rs.name, e.name, ed.field or "")
                if sf is None:
                    raise UserError(f"{e.name} has no field called {ed.field}")
                f = FieldRule(name=sf.name, type=sf.type, description=sf.description, selectors=sels,
                              required=sf.required)  # fmt: skip
                e.fields.append(f)
            f.selectors = sels
            if ed.transforms is not None:
                known = [t for x in base.entities() for y in x[1].fields for t in y.transforms]
                if any(t.op == "regex" and t not in known for t in ed.transforms):
                    raise UserError("regex steps can only be added in the rules file")
                f.transforms = list(ed.transforms)
    return rs


def _same_wait(sel: Selector, e: EntityRule) -> bool:
    return bool(e.container) and any((sel.css, sel.xpath) == (s.css, s.xpath) for s in e.container.selectors)  # type: ignore[union-attr]


def diff_edits(old: RuleSet, new: RuleSet) -> list[dict[str, Any]]:
    """The edits that turn `old` into `new`."""
    out: list[dict[str, Any]] = []

    def dump(sels: list[Selector]) -> list[dict[str, Any]]:
        return [s.model_dump(exclude_none=True) for s in sels]

    for _, b in new.entities():
        a = old.entity(b.name)
        if a.container and b.container and a.container != b.container:
            out.append({"target": "container", "entity": b.name, "selectors": dump(b.container.selectors)})
        if a.pagination and b.pagination and b.pagination.next and a.pagination.next != b.pagination.next:
            out.append({"target": "next", "entity": b.name, "selectors": dump(b.pagination.next)})
        for f in b.fields:
            g = next((x for x in a.fields if x.name == f.name), None)
            if g is None or g.selectors != f.selectors or g.transforms != f.transforms:
                out.append(
                    {"target": "field", "entity": b.name, "field": f.name, "selectors": dump(f.selectors),
                     "transforms": [t.model_dump() for t in f.transforms]}
                )  # fmt: skip
    return out


# ----------------------------------------------------------------------------------- extraction, cached


class _Cache:
    def __init__(self, size: int) -> None:
        self.size = size
        self.d: OrderedDict[Any, Any] = OrderedDict()

    def get(self, key: Any, make: Any) -> Any:
        if key in self.d:
            try:
                self.d.move_to_end(key)
                return self.d[key]
            except KeyError:
                pass
        val = make()
        self.d[key] = val
        while len(self.d) > self.size:
            self.d.popitem(last=False)
        return val


_runs = _Cache(200)
_variants = _Cache(12)


def rules_key(rs: RuleSet) -> str:
    slim = rs.model_dump_json(
        include={"pages", "start_page"},
        exclude={
            "pages": {
                "__all__": {"entities": {"__all__": {"fields": {"__all__": {"profile", "confidence"}}}}}
            }
        },
    )
    return hashlib.sha1(slim.encode()).hexdigest()


def extract(rs: RuleSet, snap: Snapshot) -> RunResult:
    return _runs.get((str(snap.path), rules_key(rs)), lambda: replay_ruleset(rs, snap.docs()))


def evaluate(rs: RuleSet, snap: Snapshot) -> dict[str, Any]:
    """Records with, for every value, where it is on the page and which selector found it."""
    run = extract(rs, snap)
    out = []
    for p, e in rs.entities():
        er = run.entities.get(e.name)
        rows = []
        for i, rec in enumerate(er.records[:300] if er else []):
            n = er.docs[i] if er and i < len(er.docs) else 0
            boxes = snap.boxes(p.id, n) if n < len(snap.pages.get(p.id, [])) else {}
            hits = er.hits[i] if er else {}
            item = er.item_rsids[i] if er and i < len(er.item_rsids) else None
            rows.append(
                {
                    "page": n,
                    "box": boxes.get(item or ""),
                    "values": {
                        f.name: {
                            "v": rec.get(f.name),
                            "raw": (hits[f.name].raw or "")[:200] if f.name in hits else None,
                            "by": hits[f.name].selector_index if f.name in hits else None,
                            "box": boxes.get(hits[f.name].rsid or "") if f.name in hits else None,
                            **(
                                {"error": hits[f.name].error} if f.name in hits and hits[f.name].error else {}
                            ),
                        }
                        for f in e.fields
                    },
                }
            )
        out.append(
            {"entity": e.name, "page_id": p.id, "total": len(er.records) if er else 0, "records": rows}
        )
    return {"entities": out}


def describe(rs: RuleSet) -> list[dict[str, Any]]:
    """The rules as the editor shows them, plus schema fields that have no rule yet."""
    cfg = service.config_for(rs.app, rs.name)
    out = []
    for p, e in rs.entities():
        have = {f.name for f in e.fields}
        sent = (
            next((x for x in cfg.schema.entities if x.name == e.name), None) if cfg and cfg.schema else None
        )
        out.append(
            {
                "entity": e.name,
                "kind": e.kind,
                "key": e.key,
                "page_id": p.id,
                "container": [s.model_dump(exclude_none=True) for s in e.container.selectors]
                if e.container
                else None,
                "next": [s.model_dump(exclude_none=True) for s in e.pagination.next]
                if e.pagination and e.pagination.next
                else None,
                "fields": [
                    {
                        "name": f.name,
                        "type": f.type,
                        "required": f.required,
                        "selectors": [s.model_dump(exclude_none=True) for s in f.selectors],
                        "transforms": [t.model_dump() for t in f.transforms],
                    }
                    for f in e.fields
                ]
                + [
                    {
                        "name": f.name,
                        "type": f.type,
                        "required": f.required,
                        "selectors": [],
                        "transforms": [],
                    }
                    for f in (sent.fields if sent else [])
                    if f.name not in have
                ],
            }
        )
    return out


# ----------------------------------------------------------------------------------- impact on earlier pages


def impact(store: Store, rs: RuleSet, limit: int = 20) -> list[dict[str, Any]]:
    """For every stored capture: how the draft's values compare with what was published that day.
    A held run published nothing, so it is compared with the last data before it."""
    out = []
    snaps = monitor.snapshots()
    known: dict[str, Any] = {}
    for r in reversed(store.runs(rs.app, rs.name, limit)):
        if not r["captured"]:
            continue
        try:
            snap = snaps.load(rs.app, rs.name, r["id"])
        except FileNotFoundError:
            continue
        run = extract(rs, snap)
        good = r["status"] in {"ok", "warn"} or bool(r["accepted"])
        if good:
            known = r["data"]
        cells: dict[str, Any] = {}
        for _, e in rs.entities():
            er = run.entities.get(e.name)
            got = index_records(e, er.records) if er else {}
            ref = index_records(e, known.get(e.name) or [])
            for f in e.fields:
                vals = {k: v.get(f.name) for k, v in got.items()}
                have = sum(v is not None for v in vals.values())
                cell = {"n": len(got), "have": have}
                if ref:
                    old = {k: v.get(f.name) for k, v in ref.items() if v.get(f.name) is not None}
                    cell |= {
                        "same": sum(
                            vals.get(k) is not None and not changed(f, v, vals[k]) for k, v in old.items()
                        ),
                        "lost": sum(k in vals and vals[k] is None for k in old),
                        "absent": sum(k not in vals for k in old),
                        "changed": sum(
                            vals.get(k) is not None and changed(f, v, vals[k]) for k, v in old.items()
                        ),
                        "of": len(old),
                    }
                cells[f"{e.name}.{f.name}"] = cell
        out.append({"run": r["id"], "compared": good, "cells": cells})
    return out


# ----------------------------------------------------------------------------------- strength


def _truths(
    rs: RuleSet, e: EntityRule, page_id: str, snap: Snapshot
) -> tuple[Doc | None, list[Any], list[dict]]:
    """First captured page, ids of its records, and the values the current rules read there."""
    docs = snap.docs().get(page_id) or []
    er = extract(rs, snap).entities.get(e.name)
    if not docs or not er:
        return None, [], []
    if e.kind == "list" and e.container:
        rows = [i for i in range(len(er.records)) if er.docs[i] == 0]
        return docs[0], [er.item_rsids[i] for i in rows], [er.records[i] for i in rows]
    return docs[0], [], er.records[:1]


def _variants_for(snap: Snapshot, page_id: str, doc: Doc, ids: list[Any]) -> list[Any]:
    key = (str(snap.path), page_id, hashlib.sha1("|".join(map(str, ids)).encode()).hexdigest())
    return _variants.get(key, lambda: variants(doc, ids))


def strengths(rs: RuleSet, snap: Snapshot) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for p, e in rs.entities():
        doc, ids, recs = _truths(rs, e, p.id, snap)
        if doc is None or not recs:
            continue
        vs = _variants_for(snap, p.id, doc, ids)
        if e.container and ids:
            out[e.name] = container_strength(e.container, ids, vs).to_json()
        for f in e.fields:
            truth = [r.get(f.name) for r in recs][:12]
            if any(t is not None for t in truth):
                out[f"{e.name}.{f.name}"] = field_strength(f, truth, vs).to_json()
    return out


# ----------------------------------------------------------------------------------- point and click


def _by_id(doc: Doc, element: str) -> etree._Element:
    if not element.isdigit():
        raise UserError("unknown element")
    found = doc.root.root.xpath(f"//*[@{RSID}='{element}']")
    if not found:
        raise UserError("that element is not in this capture")
    return found[0]


def _inside(el: etree._Element, items: Sequence[etree._Element]) -> etree._Element | None:
    pool = {id(i): i for i in items}
    cur: etree._Element | None = el
    while cur is not None:
        if id(cur) in pool:
            return pool[id(cur)]
        cur = cur.getparent()
    return None


def _slots_for(el: etree._Element, region: Region, item: etree._Element | None) -> list[Slot]:
    """Every way to read the clicked element in all records: its text and each attribute that carries data."""
    cur: etree._Element | None = el
    while cur is not None:
        hits = [s for s in region.slots if any(x is cur for x in s.elements)]
        if hits:
            return hits
        if cur is item or item is None:
            break
        cur = cur.getparent()
    inner = [s for s in region.slots if any(x is not None and el in x.iterancestors() for x in s.elements)]
    if len({id(s.elements[0]) for s in inner}) == 1:
        return inner
    if item is None:
        return [Slot(id="pick", source="text", elements=[el], values=[read(wrap(el))], tag=str(el.tag))]
    path = _relpath(item, el)
    same: list[etree._Element | None] = []
    for it in region.items:
        same.append(next((x for x in it.iter() if isinstance(x.tag, str) and _relpath(it, x) == path), None))
    vals = [read(wrap(x)) if x is not None else None for x in same]
    return [Slot(id="pick", source="text", elements=same, values=vals, tag=str(el.tag))]


def pick(rs: RuleSet, snap: Snapshot, entity: str, name: str, page: int, element: str) -> dict[str, Any]:
    """Turn a click into rules: the edits to apply and, per way of reading the element, what it would give."""
    p, e = next(((p, e) for p, e in rs.entities() if e.name == entity), (None, None))
    if p is None or e is None:
        raise UserError(f"no entity called {entity}")
    docs = snap.docs().get(p.id) or []
    if not 0 <= page < len(docs):
        raise UserError("that page is not in this capture")
    doc = docs[page]
    el = _by_id(doc, element)
    old = next((f for f in e.fields if f.name == name), None)
    sf = _schema_field(rs.app, rs.name, entity, name)
    if old is None and sf is None:
        raise UserError(f"{entity} has no field called {name}")
    ftype = old.type if old else sf.type  # type: ignore[union-attr]
    sfield = SchemaField(name=name, type=ftype, required=old.required if old else True)
    edits: list[dict[str, Any]] = []
    item: etree._Element | None = None
    if e.kind == "list":
        assert e.container
        _, found = doc.select_any(e.container.selectors)
        items = [x.root for x in found]
        item = _inside(el, items)
        if item is None or len(items) < 2:
            regions = [
                r
                for r in analyze(doc).regions
                if r.kind in {"repeated", "table"} and _inside(el, r.items) is not None
            ]
            if not regions:
                raise UserError("that element is not inside a repeated record")
            # the outermost group is the record; groups inside it are details of one record
            region = min(regions, key=lambda r: len(list(_inside(el, r.items).iterancestors())))  # type: ignore[union-attr]
            box = build_container(doc, region)
            if box is None:
                raise UserError("no stable way to find these records")
            edits.append(
                {"target": "container", "entity": entity,
                 "selectors": [s.model_dump(exclude_none=True) for s in box.selectors]}
            )  # fmt: skip
            item = _inside(el, region.items)
            pag = e.pagination
            if pag and pag.next and not any(doc.select(x) for x in pag.next):
                fresh = build_pagination(doc, analyze(doc), pag.max_pages)
                if fresh and fresh.next:
                    edits.append(
                        {
                            "target": "next",
                            "entity": entity,
                            "selectors": [x.model_dump(exclude_none=True) for x in fresh.next],
                        }
                    )
        else:
            region = _build_repeated(doc, items, 0)
    else:
        region = Region(id="page", kind="page", items=[doc.root.root], slots=[], name_hint="")
        region.slots = [s for r in analyze(doc).regions if r.kind in {"pairs", "page"} for s in r.slots]

    ids = [i.get(RSID) for i in region.items] if e.kind == "list" else []
    vs = _variants_for(snap, p.id, doc, ids)
    choices = []
    seen: set[str] = set()
    for slot in _slots_for(el, region, item):
        if slot.source in seen:
            continue
        seen.add(slot.source)
        choice = _choice(doc, region, slot, sfield, e.kind, old, vs)
        if choice:
            choices.append(choice)
    choices.sort(key=lambda c: (-round(c["fit"], 1), -c["filled"], c["source"] != "text"))
    if not choices:
        raise UserError("no selector finds that element in every record")
    return {"edits": edits, "choices": choices[:5]}


def _read_slot(doc: Doc, slot: Slot, probe: FieldRule) -> list[Any]:
    """What an element says in every record, read directly rather than through a selector."""
    here = probe.model_copy(update={"selectors": [Selector(xpath=".", attr=slot.source)]})
    return [extract_field(doc, here, wrap(x)).value if x is not None else None for x in slot.elements]


def _choice(
    doc: Doc, region: Region, slot: Slot, sf: SchemaField, kind: str, old: FieldRule | None, vs: list[Any]
) -> dict[str, Any] | None:
    targets = field_targets(region, slot, kind)
    pool: dict[str, Selector] = {}
    for scope, el in [t for t in targets if t[1] is not None][:3]:
        for c in verify_field_candidates(
            doc,
            element_candidates(el, scope, slot.source, label=slot.label_text, header=slot.header),
            targets,
        ):
            pool.setdefault(c.key(), c.selector)
    if not pool:
        return None
    rule, _ = build_field(doc, region, slot, sf, kind)
    transforms = transforms_for_type(sf.type, slot.present)
    if old and old.type == "boolean":
        transforms = old.transforms
    probe = FieldRule(name=sf.name, type=sf.type, selectors=list(pool.values())[:1], transforms=transforms)
    scopes = [wrap(i) for i in region.items] if kind == "list" else [None]
    truth = _read_slot(doc, slot, probe)
    # keep selectors that never read something else on the page as it is
    sels = [
        s for s in pool.values()
        if all(
            (got := extract_field(doc, probe.model_copy(update={"selectors": [s]}), sc).value) is None or got == t
            for sc, t in zip(scopes, truth, strict=False)
        )
    ]  # fmt: skip
    if not sels or all(t is None for t in truth):
        return None
    chain, strength, single = best_chain(probe, sels[:10], truth[:12], vs)
    return {
        "source": slot.source,
        "selectors": [s.model_dump(exclude_none=True) for s in chain],
        "transforms": [
            t.model_dump() for t in (rule.transforms if rule and sf.type != "boolean" else transforms)
        ],
        "strength": strength.to_json(),
        "filled": sum(t is not None for t in truth),
        "of": len(truth),
        "fit": type_compat(sf.type, slot.present),
        "sample": [t for t in truth if t is not None][:4],
        "others": [
            {**s.model_dump(exclude_none=True), "score": round(st.strength, 3), "wrong": round(st.wrong, 3)}
            for s, st in sorted(zip(sels[:10], single, strict=False), key=lambda x: -x[1].strength)
        ],
    }


def harden(rs: RuleSet, snap: Snapshot, entity: str, name: str) -> dict[str, Any]:
    """Keep what the field reads today and look for the chain that would survive the most page changes."""
    e = next(e for _, e in rs.entities() if e.name == entity)
    f = next((x for x in e.fields if x.name == name), None)
    er = extract(rs, snap).entities.get(entity)
    if f is None or er is None:
        raise UserError("nothing to strengthen here")
    for i, hits in enumerate(er.hits):
        if name in hits and hits[name].rsid and hits[name].value is not None and er.docs[i] == 0:
            attr = f.selectors[hits[name].selector_index or 0].attr
            res = pick(rs, snap, entity, name, 0, hits[name].rsid or "")
            choice = next((c for c in res["choices"] if c["source"] == attr), res["choices"][0])
            return {"edits": res["edits"], "choices": [choice]}
    raise UserError("this field reads nothing on this capture")


# ----------------------------------------------------------------------------------- automatic repair


def auto_repair(store: Store, rs: RuleSet, snap: Snapshot) -> dict[str, Any]:
    """The repair loop on a stored capture. Returns edits, so a person can review and undo each one."""
    work = copy.deepcopy(rs)
    # what "right" looks like comes from the last good data, not from the version's first day
    past = monitor.history(store, rs.app, rs.name)
    if past:
        _refresh_profiles(work, past[-1].data)
    before = {(x.entity, x.field): x for x in score_run(replay_ruleset(work, snap.docs()), work).fields}
    steps: list[RepairStep] = []
    for it in range(1, 4):
        run = replay_ruleset(work, snap.docs())
        report = score_run(run, work)
        changed = False
        for es in report.entities:
            p = next(p for p in work.pages for x in p.entities if x.name == es.name)
            docs = run.docs.get(p.id) or []
            if docs and any(x.quality < 0.95 or x.diagnosis == "fallback_used" for x in es.fields):
                changed |= repair_entity(work, p.id, work.entity(es.name), es, docs, None, it, steps)
        if not changed:
            break
    agreement = _match_known(work, snap, past[-1].data) if past else {}
    _strengthen(work, rs, snap)
    after = {(x.entity, x.field): x for x in score_run(replay_ruleset(work, snap.docs()), work).fields}
    return {
        "edits": diff_edits(rs, work),
        "fields": [
            {"entity": k[0], "field": k[1], "before": round(before[k].coverage, 3) if k in before else 0,
             "after": round(v.coverage, 3), "agrees": agreement.get(k)}
            for k, v in after.items()
        ],
    }  # fmt: skip


def closeness(ftype: str, old: Any, new: Any) -> float:
    """1 for the same value, partial credit for numbers that moved a little, 0 otherwise."""
    if new is None:
        return 0.0
    if isinstance(old, int | float) and isinstance(new, int | float) and not isinstance(old, bool):
        if old == new:
            return 1.0
        if old * new <= 0:
            return 0.0
        return 0.9 * (min(abs(old), abs(new)) / max(abs(old), abs(new))) ** 2
    return float(not changed(FieldRule(name="x", type=ftype, selectors=[Selector(css="x")]), old, new))


def _agreement(ftype: str, want: Sequence[Any], got: Sequence[Any]) -> float:
    pairs = [(a, b) for a, b in zip(want, got, strict=True) if a is not None]
    return sum(closeness(ftype, a, b) for a, b in pairs) / len(pairs) if pairs else 0.0


def _pick_rows(values: Sequence[Any], rows: Sequence[int]) -> list[Any]:
    return [values[i] for i in rows]


def _match_known(work: RuleSet, snap: Snapshot, data: dict[str, list[dict[str, Any]]]) -> dict[Any, float]:
    """The same records were read last time, so the right element is the one that still says roughly what
    it said. That catches a repair that found a number, but the wrong number."""
    out: dict[Any, float] = {}
    for p, e in work.entities():
        docs = snap.docs().get(p.id) or []
        if e.kind != "list" or not e.container or not e.key or not docs:
            continue
        known = index_records(e, data.get(e.name) or [])
        er = extract(work, snap).entities[e.name]
        keys = [str(r.get(e.key)) for i, r in enumerate(er.records) if er.docs[i] == 0]
        both = [i for i, k in enumerate(keys) if k in known]
        if len(both) < 3:
            continue
        _, found = docs[0].select_any(e.container.selectors)
        region = _build_repeated(docs[0], [x.root for x in found], 0)
        for f in e.fields:
            want = [known[keys[i]].get(f.name) for i in both]
            now = _agreement(f.type, want, [er.records[i].get(f.name) for i in both])
            out[(e.name, f.name)] = round(now, 3)
            if f.name == e.key or now >= 0.8:
                continue
            best, slot = max(
                (
                    (_agreement(f.type, want, _pick_rows(_read_slot(docs[0], s, _probe(f, s)), both)), s)
                    for s in region.slots
                ),
                key=lambda x: x[0],
                default=(0.0, None),
            )
            if slot is None or best < now + 0.15:
                continue
            choice = _choice(docs[0], region, slot, SchemaField(name=f.name, type=f.type), "list", f,
                             _variants_for(snap, p.id, docs[0], [i.get(RSID) for i in region.items]))  # fmt: skip
            if choice:
                f.selectors = [Selector.model_validate(x) for x in choice["selectors"]]
                f.transforms = FieldRule.model_validate(
                    f.model_dump() | {"transforms": choice["transforms"]}
                ).transforms
                out[(e.name, f.name)] = round(best, 3)
    return out


def _probe(f: FieldRule, slot: Slot) -> FieldRule:
    steps = f.transforms if f.type == "boolean" else transforms_for_type(f.type, slot.present)
    return f.model_copy(update={"transforms": steps})


def _strengthen(work: RuleSet, old: RuleSet, snap: Snapshot) -> None:
    for ed in diff_edits(old, work):
        if ed["target"] != "field":
            continue
        try:
            best = harden(work, snap, ed["entity"], ed["field"])["choices"][0]
        except UserError:
            continue
        work.entity(ed["entity"]).field(ed["field"]).selectors = [
            Selector.model_validate(s) for s in best["selectors"]
        ]


def _refresh_profiles(rs: RuleSet, data: dict[str, list[dict[str, Any]]]) -> None:
    for _, e in rs.entities():
        recs = data.get(e.name) or []
        for f in e.fields:
            vals = [r.get(f.name) for r in recs if r.get(f.name) is not None]
            if vals and f.profile is not None:
                f.profile = {**f.profile, "samples": list(dict.fromkeys(map(str, vals)))[:60],
                             "distinct": len(set(map(str, vals)))}  # fmt: skip


# ----------------------------------------------------------------------------------- saving


def save_draft(
    store: Store,
    app: str,
    page: str,
    base: int,
    edits: Sequence[Edit],
    actor: str,
    note: str | None,
    op_id: str | None,
) -> dict[str, Any]:
    if not edits:
        raise UserError("nothing to save")
    reg = service.registry()
    active = reg.index(app, page).get("active")
    base_rs = reg.load(app, page, base)
    target, merged = base_rs, False
    if active and active > base:
        now = reg.load(app, page, active)
        moved = {(d["target"], d["entity"], d.get("field")) for d in diff_edits(base_rs, now)}
        clash = sorted({(ed.field or ed.target) for ed in edits if (ed.target, ed.entity, ed.field) in moved})
        if clash:
            raise monitor.VersionConflict(f"v{active} changed {', '.join(clash)} while you were editing")
        target, merged = now, True
    rs = apply_edits(target, edits)
    rs.generator.repaired = True
    last = next((r for r in store.runs(app, page, 20) if r["captured"]), None)
    report = None
    if last:
        snap = monitor.snapshots().load(app, page, last["id"])
        run = replay_ruleset(rs, snap.docs())
        report = {"validation": score_run(run, rs).to_json()}
        build_profiles(run, rs)
    names = ", ".join(
        dict.fromkeys(ed.field or ("records" if ed.target == "container" else "next page") for ed in edits)
    )
    saved = reg.save(
        rs,
        report,
        status="proposed",
        note=(note or f"Edited {names}")[:200],
        parent=target.version,
        op_id=op_id,
    )
    store.note(app, page, actor, f"Saved v{saved.version}: {names}")
    return {"version": saved.version, "merged": merged, "parent": target.version}
