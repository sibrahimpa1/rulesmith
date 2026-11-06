"""Map detected slots to business-schema fields, or infer a schema when none is given."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from rulesmith.analyze.heuristic import BUILTIN_SYNONYMS, PageAnalysis, Region, Slot, tokens
from rulesmith.rules.transforms import (
    classify_value,
    normalize_ws,
    shape_family,
    suggest_type_and_transforms,
    type_compat,
)
from rulesmith.schema import BusinessSchema, SchemaEntity, SchemaField, snake

MIN_SCORE = 0.42


@dataclass
class FieldMatch:
    field: SchemaField
    slot: Slot | None
    score: float = 0.0
    name_score: float = 0.0
    type_score: float = 0.0
    profile_score: float = 0.0

    def to_json(self) -> dict[str, Any]:
        return {
            "field": self.field.name,
            "slot": self.slot.id if self.slot else None,
            "label": (self.slot.label_text or ", ".join(sorted(self.slot.labels)[:4])) if self.slot else None,
            "score": round(self.score, 3),
            "name_score": round(self.name_score, 3),
            "type_score": round(self.type_score, 3),
            "sample": self.slot.sample() if self.slot else [],
        }


@dataclass
class EntityMatch:
    entity: SchemaEntity
    region: Region | None
    fields: list[FieldMatch] = field(default_factory=list)
    state_index: int = 0

    @property
    def score(self) -> float:
        return sum(f.score for f in self.fields if f.slot)

    @property
    def missing(self) -> list[str]:
        return [f.field.name for f in self.fields if f.slot is None]

    def to_json(self) -> dict[str, Any]:
        return {
            "entity": self.entity.name,
            "region": self.region.id if self.region else None,
            "region_kind": self.region.kind if self.region else None,
            "items": self.region.size if self.region else 0,
            "fields": [f.to_json() for f in self.fields],
            "missing": self.missing,
        }


def phrases_for(f: SchemaField) -> list[str]:
    return [f.name, *f.synonyms, *BUILTIN_SYNONYMS.get(f.name, [])]


def name_score(f: SchemaField, slot: Slot) -> float:
    best = 0.0
    strong = max(1, sum(1 for w in slot.labels.values() if w >= 0.9))
    label_norm = normalize_ws(slot.label_text or "").casefold()
    for p in phrases_for(f):
        ft = tokens(p)
        if not ft:
            continue
        overlap = sum(slot.labels.get(t, 0.0) for t in ft)
        recall = overlap / len(ft)
        precision = min(1.0, overlap / strong)
        best = max(best, 0.7 * recall + 0.3 * precision)
        if label_norm and (label_norm == p.casefold().replace("_", " ") or tokens(label_norm) == ft):
            best = max(best, 1.15)
    return best


def profile_score(slot: Slot, profile: dict[str, Any] | None) -> float:
    """Similarity of a slot's values to the values a field produced before (drift repair w/o labels)."""
    if not profile:
        return 0.0
    old = {normalize_ws(str(v)).casefold() for v in profile.get("samples", []) if v is not None}
    new = {normalize_ws(v).casefold() for v in slot.present}
    overlap = len(old & new) / max(1, min(len(old), len(new))) if old and new else 0.0
    shapes = Counter(classify_value(v) for v in slot.present)
    top = shapes.most_common(1)[0][0] if shapes else "empty"
    shape_ok = 1.0 if shape_family(top) == shape_family(profile.get("shape")) else 0.0
    return 0.7 * overlap + 0.3 * shape_ok


def field_slot_score(
    f: SchemaField, slot: Slot, profile: dict[str, Any] | None = None
) -> tuple[float, float, float, float]:
    ns = name_score(f, slot)
    ts = type_compat(f.type, slot.present)
    ps = profile_score(slot, profile)
    score = 0.65 * ns + 0.35 * ts
    if profile:
        score = max(score, 0.5 * ps + 0.3 * ts + 0.2 * ns)
    if slot.composite:
        score *= 0.85
    score *= 0.6 + 0.4 * slot.coverage
    if f.type in {"number", "integer"} and ts < 0.3:
        score *= 0.3
    if f.type == "url" and slot.source != "href" and ts < 0.5:
        score *= 0.3
    return score, ns, ts, ps


def assign(
    entity: SchemaEntity,
    slots: list[Slot],
    profiles: dict[str, dict] | None = None,
    taken: set[str] | None = None,
) -> list[FieldMatch]:
    taken = set(taken or ())
    scored = []
    for f in entity.fields:
        for s in slots:
            if s.id in taken:
                continue
            sc, ns, ts, ps = field_slot_score(f, s, (profiles or {}).get(f.name))
            if sc >= MIN_SCORE:
                scored.append((sc, ns, ts, ps, f.name, s))
    scored.sort(key=lambda x: -x[0])
    chosen: dict[str, FieldMatch] = {}
    used: set[str] = set()
    for sc, ns, ts, ps, fname, s in scored:
        if fname in chosen or s.id in used:
            continue
        f = next(x for x in entity.fields if x.name == fname)
        chosen[fname] = FieldMatch(f, s, sc, ns, ts, ps)
        used.add(s.id)
    return [chosen.get(f.name) or FieldMatch(f, None) for f in entity.fields]


def map_entity(
    entity: SchemaEntity, analysis: PageAnalysis, taken: set[str], profiles: dict[str, dict] | None = None
) -> EntityMatch:
    if entity.kind == "list":
        best: EntityMatch | None = None
        best_rank = -1.0
        ent_tokens = tokens(entity.name) | {t for syn in entity.synonyms for t in tokens(syn)}
        for r in analysis.regions:
            if r.kind not in {"repeated", "table"} or r.size < 2:
                continue
            em = EntityMatch(entity, r, assign(entity, r.slots, profiles, taken))
            bonus = 0.3 if (tokens(r.name_hint) | tokens(r.heading)) & ent_tokens else 0.0
            rank = em.score + bonus + 0.02 * min(r.size, 20)
            if rank > best_rank:
                best, best_rank = em, rank
        return best or EntityMatch(entity, None, [FieldMatch(f, None) for f in entity.fields])
    pool = [s for r in analysis.regions if r.kind in {"pairs", "page"} for s in r.slots]
    region = next((r for r in analysis.regions if r.kind == "pairs"), None) or analysis.regions[-1]
    return EntityMatch(entity, region, assign(entity, pool, profiles, taken))


def map_schema(
    schema: BusinessSchema,
    analyses: list[PageAnalysis],
    profiles: dict[str, dict[str, dict]] | None = None,
    only: list[str] | None = None,
) -> list[EntityMatch]:
    """Map every schema entity to the best region over all captured page states."""
    out = []
    taken: dict[int, set[str]] = {}
    for ent in schema.entities:
        if only is not None and ent.name not in only:
            continue
        best: EntityMatch | None = None
        for i, a in enumerate(analyses):
            em = map_entity(ent, a, taken.get(i, set()), (profiles or {}).get(ent.name))
            em.state_index = i
            if best is None or em.score > best.score + 1e-6:
                best = em
        assert best is not None
        for fmatch in best.fields:
            if fmatch.slot:
                taken.setdefault(best.state_index, set()).add(fmatch.slot.id)
        out.append(best)
    return out


# ------------------------------------------------------------------------------- schema inference


def infer_schema(analysis: PageAnalysis, name: str) -> BusinessSchema:
    """Propose a business schema from what is on the page (to be shown for approval)."""
    entities: list[SchemaEntity] = []
    lists = sorted(
        [r for r in analysis.regions if r.kind in {"repeated", "table"} and r.size >= 3],
        key=lambda r: -(r.size * len(r.slots)),
    )
    used_items: set[int] = set()
    for r in lists[:2]:
        if any(id(i) in used_items for i in r.items):
            continue
        used_items.update(id(i) for i in r.items)
        ename = snake(r.heading or r.name_hint or "items")
        ename = ename if ename.endswith("s") else ename + "s"
        fields = _fields_from_slots(r.slots)
        if fields:
            entities.append(
                SchemaEntity(
                    name=ename,
                    kind="list",
                    fields=fields,
                    description=f"Repeated {r.kind} region with {r.size} items",
                )
            )
    pairs = next((r for r in analysis.regions if r.kind == "pairs"), None)
    single_slots = list(pairs.slots) if pairs else []
    page = next((r for r in analysis.regions if r.kind == "page"), None)
    if page:
        single_slots += [
            s
            for s in page.slots
            if s.tag in {"h1"} or (any(w >= 1 for w in s.labels.values()) and s.source == "text")
        ][:6]
    if single_slots:
        fields = _fields_from_slots(single_slots[:15])
        if fields:
            entities.append(
                SchemaEntity(name="details", kind="single", fields=fields, description="Page-level values")
            )
    return BusinessSchema(
        name=name,
        entities=entities,
        inferred=True,
        approved=False,
        description=f"Inferred from {analysis.url} ({analysis.page_type} page)",
    )


def _fields_from_slots(slots: list[Slot]) -> list[SchemaField]:
    out: list[SchemaField] = []
    names: set[str] = set()
    for s in slots:
        if not s.present:
            continue
        if s.label_text:
            base = s.label_text
        elif s.labels:
            strong = sorted(s.labels.items(), key=lambda kv: (-kv[1], kv[0]))
            base = "_".join(t for t, w in strong if w >= 0.9)[:30] or strong[0][0]
        else:
            continue
        if s.source == "href":
            base = "url" if "url" not in names else f"{base}_url"
        nm = snake(base)
        if not nm or nm in names or re.fullmatch(r"\d+", nm):
            continue
        ftype, _ = suggest_type_and_transforms(s.present)
        names.add(nm)
        out.append(
            SchemaField(
                name=nm,
                type=ftype,
                synonyms=[s.label_text] if s.label_text else [],
                description=f"e.g. {s.present[0][:40]!r}",
            )
        )
    return out
