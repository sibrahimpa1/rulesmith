"""Turn schema matches into a verified rulesmith/v1 RuleSet (heuristic engine)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from lxml import etree

from rulesmith.analyze.heuristic import PageAnalysis, Region, Slot
from rulesmith.analyze.mapping import EntityMatch
from rulesmith.analyze.selectors import (
    Candidate,
    container_candidates,
    element_candidates,
    verify_container_candidates,
    verify_field_candidates,
)
from rulesmith.dom import Doc
from rulesmith.rules.models import (
    Action,
    Container,
    EntityRule,
    FieldRule,
    PageRule,
    PageType,
    Pagination,
    Selector,
    WaitCondition,
)
from rulesmith.rules.transforms import TransformError, apply_transforms, coerce, transforms_for_type
from rulesmith.schema import SchemaEntity, SchemaField

MAX_SELECTORS = 3


@dataclass
class PageState:
    """One explored state of a page: the actions that led to it and its rendered DOM."""

    actions: list[Action]
    doc: Doc
    analysis: PageAnalysis
    label: str = "initial"


@dataclass
class GenerationNotes:
    matches: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def pick_diverse(cands: list[Candidate], n: int = MAX_SELECTORS) -> list[Selector]:
    """Best candidate first; fallbacks prefer a *different* strategy, but only among reasonably
    strong candidates (a brittle structural path never beats a strong same-strategy alternative)."""
    if not cands:
        return []
    out: list[Candidate] = [cands[0]]
    strong = [c for c in cands[1:] if c.score >= 0.6 * cands[0].score]
    rest = [c for c in cands[1:] if c not in strong]
    for c in strong:
        if len(out) == n:
            break
        if c.selector.strategy not in {o.selector.strategy for o in out}:
            out.append(c)
    for c in strong + rest:
        if len(out) == n:
            break
        if c not in out:
            out.append(c)
    return [c.selector for c in out]


def field_targets(
    region: Region, slot: Slot, kind: str
) -> list[tuple[etree._Element | None, etree._Element | None]]:
    if kind == "list":
        return list(zip(region.items, slot.elements, strict=False))
    return [(None, slot.elements[0])]


def build_field(
    doc: Doc, region: Region, slot: Slot, sf: SchemaField, kind: str
) -> tuple[FieldRule | None, str | None]:
    targets = field_targets(region, slot, kind)
    cands: list[Candidate] = []
    seen: set[str] = set()
    for scope, el in [t for t in targets if t[1] is not None][:3]:
        assert el is not None
        for c in element_candidates(el, scope, slot.source, label=slot.label_text, header=slot.header):
            if c.key() not in seen:
                seen.add(c.key())
                cands.append(c)
    scored = verify_field_candidates(doc, cands, targets)
    if not scored:
        return None, f"no verified selector for field '{sf.name}'"
    transforms = transforms_for_type(sf.type, slot.present)
    ok = 0
    for v in slot.present:
        try:
            if coerce(apply_transforms(v, transforms, doc.url), sf.type) is not None:
                ok += 1
        except (TransformError, ValueError):
            pass
    validity = ok / max(1, len(slot.present))
    best = scored[0]
    confidence = round(min(1.0, best.score) * (0.5 + 0.5 * validity) * (0.5 + 0.5 * slot.coverage), 3)
    return (
        FieldRule(
            name=sf.name,
            type=sf.type,
            description=sf.description,
            selectors=pick_diverse(scored),
            transforms=transforms,
            required=sf.required,
            confidence=confidence,
        ),
        None if validity > 0.5 else f"field '{sf.name}': only {validity:.0%} of values convert to {sf.type}",
    )


def build_container(doc: Doc, region: Region) -> Container | None:
    scored = verify_container_candidates(doc, container_candidates(region.items), region.items)
    return Container(selectors=pick_diverse(scored)) if scored else None


def build_pagination(doc: Doc, analysis: PageAnalysis, max_pages: int = 10) -> Pagination | None:
    if not analysis.next_controls:
        return None
    el = analysis.next_controls[0]
    cands = element_candidates(el, None, "text")
    text = " ".join(el.itertext()).strip()
    from rulesmith.analyze.selectors import Candidate as C
    from rulesmith.analyze.selectors import xp_str

    if text:
        cands.append(
            C(
                Selector(
                    xpath=f"//{el.tag}[normalize-space(.)={xp_str(text)}]", stability=0.8, strategy="text"
                ),
                0.8,
            )
        )
    if el.get("rel") == "next":
        cands.insert(0, C(Selector(css=f"{el.tag}[rel=next]", stability=0.95, strategy="rel"), 0.95))
    scored = verify_field_candidates(doc, cands, [(None, el)])
    if not scored:
        return None
    return Pagination(type="next_button", next=pick_diverse(scored), max_pages=max_pages)


def build_entity(
    state: PageState, em: EntityMatch, sentity: SchemaEntity, notes: GenerationNotes
) -> EntityRule | None:
    doc = state.doc
    region = em.region
    if region is None:
        notes.warnings.append(f"entity '{sentity.name}': no matching region found")
        return None
    fields: list[FieldRule] = []
    for fm in em.fields:
        if fm.slot is None:
            notes.warnings.append(f"entity '{sentity.name}': field '{fm.field.name}' not found on the page")
            continue
        fr, warn = build_field(doc, region, fm.slot, fm.field, sentity.kind)
        if warn:
            notes.warnings.append(warn)
        if fr is not None:
            fr.confidence = round((fr.confidence or 0) * min(1.0, 0.6 + 0.4 * fm.score), 3)
            fields.append(fr)
    if not fields:
        return None
    container = None
    pagination = None
    if sentity.kind == "list":
        container = build_container(doc, region)
        if container is None:
            notes.warnings.append(f"entity '{sentity.name}': could not build a container selector")
            return None
        pagination = build_pagination(doc, state.analysis)
    key = sentity.key if sentity.key in {f.name for f in fields} else None
    return EntityRule(
        name=sentity.name,
        kind=sentity.kind,
        container=container,
        key=key,
        fields=fields,
        pagination=pagination,
    )


def wait_for_entity(e: EntityRule) -> WaitCondition:
    sel = e.container.selectors[0] if e.container else e.fields[0].selectors[0]
    return WaitCondition(type="selector", selector=Selector(css=sel.css, xpath=sel.xpath), timeout_ms=10_000)


def build_page(
    page_id: str,
    url: str,
    states: list[PageState],
    matches: list[EntityMatch],
    entities: list[SchemaEntity],
    base_actions: list[Action],
    notes: GenerationNotes,
) -> PageRule | None:
    rules: list[EntityRule] = []
    needed_states: set[int] = set()
    for em in matches:
        sent = next(e for e in entities if e.name == em.entity.name)
        state = states[em.state_index]
        er = build_entity(state, em, sent, notes)
        notes.matches.append({**em.to_json(), "state": state.label})
        if er:
            rules.append(er)
            needed_states.add(em.state_index)
    if not rules:
        return None
    actions = list(base_actions)
    for i in sorted(needed_states):
        for a in states[i].actions:
            if a not in actions:
                actions.append(a)
    page_type = states[0].analysis.page_type
    return PageRule(
        id=page_id,
        url=url,
        page_type=cast(PageType, page_type if page_type != "form" else "detail"),
        actions=actions,
        wait_for=[wait_for_entity(r) for r in rules],
        entities=rules,
    )
