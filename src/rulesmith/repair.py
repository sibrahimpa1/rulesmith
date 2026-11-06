"""Validate -> diagnose -> repair -> re-test loop.

Strategies, tried per failing element of the rules:
  container       re-detect the repeated item group (truth- or profile-anchored) and rebuild its selectors
  pagination      re-locate the "next page" control
  promote         a fallback selector that works better becomes the primary
  value_anchor    (labels available) find the slot whose values match the labelled values, learn transforms
  semantic        (no labels) re-map the field by label/type/profile similarity on the current DOM
  llm             (Claude engine) ask the agent to propose selectors, verified like every other candidate

Each candidate is scored offline on the rendered pages; accepted changes are re-tested live in
the browser with exponential backoff between iterations.
"""

from __future__ import annotations

import copy
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from lxml import etree

from rulesmith.analyze.generator import build_container, build_field, build_pagination, wait_for_entity
from rulesmith.analyze.heuristic import PageAnalysis, Region, Slot, _build_repeated, analyze
from rulesmith.analyze.mapping import assign, field_slot_score
from rulesmith.browser import Browser
from rulesmith.dom import Doc
from rulesmith.engine import EntityResult, RunResult, extract_entity
from rulesmith.rules.models import EntityRule, FieldRule, ParseBool, RuleSet
from rulesmith.rules.transforms import (
    TransformError,
    apply_transforms,
    classify_value,
    coerce,
    normalize_ws,
    shape_family,
    transforms_for_type,
)
from rulesmith.schema import SchemaEntity, SchemaField
from rulesmith.scoring import (
    EntityScore,
    FieldScore,
    ScoreReport,
    _field_score,
    _norm_url,
    truth_for,
    values_equal,
)

log = logging.getLogger(__name__)


@dataclass
class RepairStep:
    iteration: int
    entity: str
    field: str | None
    diagnosis: str | None
    strategy: str
    before: float
    after: float
    old: str | None
    new: str | None
    accepted: bool


@dataclass
class RepairResult:
    ruleset: RuleSet
    before: ScoreReport
    after: ScoreReport
    steps: list[RepairStep] = field(default_factory=list)
    iterations: int = 0
    validation: Any = None

    def to_json(self) -> dict[str, Any]:
        return {
            "before": self.before.accuracy,
            "after": self.after.accuracy,
            "iterations": self.iterations,
            "steps": [asdict(s) for s in self.steps],
        }


def _schema_field(f: FieldRule) -> SchemaField:
    return SchemaField(name=f.name, type=f.type, description=f.description, required=f.required)


def _entity_score(
    entity: EntityRule, docs: list[Doc], truth: list[dict] | None
) -> tuple[EntityResult, dict[str, FieldScore]]:
    er = extract_entity(docs, entity)
    return er, {f.name: _field_score(entity, f, er, truth) for f in entity.fields}


def _quality(fs: FieldScore, profile: dict | None, er: EntityResult) -> float:
    """Labelled accuracy, or (no labels) coverage x validity x similarity to the field's baseline profile."""
    if fs.accuracy is not None:
        return fs.accuracy
    q = fs.coverage * fs.type_validity
    if not profile:
        return q
    vals = [r.get(fs.field) for r in er.records if r.get(fs.field) is not None]
    raws = [h[fs.field].raw for h in er.hits if fs.field in h and h[fs.field].raw]
    if profile.get("samples"):
        norm = _norm_url if fs.field and _is_url(vals) else (lambda v: normalize_ws(str(v)).casefold())
        got = {norm(v) for v in vals}
        old = {norm(v) for v in profile["samples"]}
        overlap = len(got & old) / max(1, min(len(got), len(old))) if got else 0
        q *= 0.5 + 0.5 * overlap
    if raws and profile.get("shape"):
        shapes = Counter(classify_value(r) for r in raws if r)
        if shape_family(shapes.most_common(1)[0][0]) != shape_family(profile["shape"]):
            q *= 0.5
    if profile.get("true_ratio") is not None and vals:
        ratio = sum(1 for v in vals if v is True) / len(vals)
        if abs(ratio - profile["true_ratio"]) > 0.25:
            q *= 0.5
    old_distinct = profile.get("distinct") or 0
    if 0 < old_distinct <= 5:
        new_distinct = len({str(v) for v in vals})
        if not old_distinct - 1 <= new_distinct <= old_distinct + 2 or (
            old_distinct > 1 and new_distinct == 1
        ):
            q *= 0.5
    return q


def _is_url(vals: list) -> bool:
    return bool(vals) and all(
        isinstance(v, str) and ("/" in v or ".html" in v) and " " not in v for v in vals[:5]
    )


# ----------------------------------------------------------------------------- slot pools


def _container_items(doc: Doc, entity: EntityRule) -> list[etree._Element]:
    if not entity.container:
        return []
    _, found = doc.select_any(entity.container.selectors)
    return [f.root for f in found]


def _slot_pool(doc: Doc, entity: EntityRule, analysis: PageAnalysis) -> tuple[Region | None, list[Slot]]:
    if entity.kind == "list":
        items = _container_items(doc, entity)
        if len(items) < 2:
            return None, []
        region = _build_repeated(doc, items, 90)
        return region, region.slots
    pool = [s for r in analysis.regions if r.kind in {"pairs", "page"} for s in r.slots]
    region = next((r for r in analysis.regions if r.kind == "pairs"), analysis.regions[-1])
    return region, pool


def _aligned_truth(
    entity: EntityRule, region: Region | None, doc: Doc, truth: list[dict] | None
) -> list[dict | None]:
    if truth is None:
        return []
    if entity.kind == "single":
        return [truth[0]]
    n = region.size if region else 0
    if entity.key:
        key_field = entity.field(entity.key)
        er = extract_entity([doc], entity)
        keys = [r.get(entity.key) for r in er.records]
        index = {normalize_ws(str(t.get(entity.key))).casefold(): t for t in truth}
        aligned = [index.get(normalize_ws(str(k)).casefold()) if k is not None else None for k in keys]
        if sum(a is not None for a in aligned) >= max(1, n // 2) and len(aligned) == n:
            return aligned
        del key_field
    return [truth[i] if i < len(truth) else None for i in range(n)]


def _slot_accuracy(slot: Slot, f: FieldRule, aligned: list[dict | None]) -> tuple[float, list]:
    """How well a slot reproduces the labelled values, with type-appropriate transforms."""
    raws = slot.values
    chains = [f.transforms, transforms_for_type(f.type, slot.present)]
    if f.type == "boolean":
        mapping: dict[str, set[bool]] = {}
        for raw, t in zip(raws, aligned, strict=False):
            if raw and t is not None and f.name in t:
                mapping.setdefault(normalize_ws(raw).casefold(), set()).add(bool(t[f.name]))
        # a real boolean source has few distinct raw values, each seen several times
        if (
            mapping
            and len(mapping) <= 4
            and all(len(v) == 1 for v in mapping.values())
            and len([r for r in raws if r]) >= 2 * len(mapping)
        ):
            trues = [k for k, v in mapping.items() if True in v]
            if trues and len(trues) < len(mapping):
                chains.insert(0, [ParseBool(true_values=trues)])
    best, best_chain = 0.0, chains[0]
    for chain in chains:
        ok = n = 0
        for raw, t in zip(raws, aligned, strict=False):
            if t is None or f.name not in t:
                continue
            n += 1
            try:
                v = coerce(apply_transforms(raw, chain), f.type) if raw else None
            except (TransformError, ValueError, TypeError):
                v = None
            ok += values_equal(t[f.name], v, f.type)
        acc = ok / n if n else 0.0
        if acc > best:
            best, best_chain = acc, chain
    return best, list(best_chain)


# ----------------------------------------------------------------------------- strategies


def _try_promote(entity: EntityRule, fidx: int, docs: list[Doc], truth: list[dict] | None) -> list[FieldRule]:
    f = entity.fields[fidx]
    out = []
    for i in range(1, len(f.selectors)):
        cand = f.model_copy(deep=True)
        cand.selectors = [f.selectors[i]] + [s for j, s in enumerate(f.selectors) if j != i]
        out.append(cand)
    return out


def _try_slots(
    entity: EntityRule,
    fidx: int,
    doc: Doc,
    analysis: PageAnalysis,
    truth: list[dict] | None,
    profile: dict | None,
) -> list[tuple[str, FieldRule]]:
    f = entity.fields[fidx]
    region, pool = _slot_pool(doc, entity, analysis)
    if region is None or not pool:
        return []
    sf = _schema_field(f)
    ranked: list[tuple[float, Slot, list]] = []
    if truth is not None:
        aligned = _aligned_truth(entity, region, doc, truth)
        for s in pool:
            acc, chain = _slot_accuracy(s, f, aligned)
            if acc > 0:
                ranked.append((acc, s, chain))
        strategy = "value_anchor"
    else:
        others = {x.name for x in entity.fields if x.name != f.name}
        del others
        for s in pool:
            sc, *_ = field_slot_score(sf, s, profile)
            ranked.append((sc, s, transforms_for_type(f.type, s.present)))
        strategy = "semantic"
    ranked.sort(key=lambda x: -x[0])
    out = []
    for _, slot, chain in ranked[:4]:
        fr, _warn = build_field(doc, region, slot, sf, entity.kind)
        if fr is None:
            continue
        fr.transforms = chain
        fr.required = f.required
        out.append((strategy, fr))
    return out


def _repair_container(
    entity: EntityRule,
    doc: Doc,
    analysis: PageAnalysis,
    truth: list[dict] | None,
    sentity: SchemaEntity,
    profiles: dict[str, dict] | None,
) -> EntityRule | None:
    best: tuple[float, Region] | None = None
    for r in analysis.regions:
        if r.kind not in {"repeated", "table"} or r.size < 2:
            continue
        if truth is not None:
            # how many labelled string values appear inside the region's items (in order)
            str_fields = [f.name for f in entity.fields if f.type in {"string"}] or [
                f.name for f in entity.fields
            ]
            hits = 0
            for i, item in enumerate(r.items[: len(truth)]):
                text = normalize_ws(" ".join(item.itertext())).casefold()
                hits += sum(
                    1
                    for fn in str_fields
                    if fn in truth[i] and normalize_ws(str(truth[i][fn])).casefold() in text
                )
            score = hits / max(1, min(len(r.items), len(truth)) * len(str_fields))
        else:
            fm = assign(sentity, r.slots, profiles or {})
            score = sum(m.score for m in fm if m.slot) / max(1, len(fm))
        if best is None or score > best[0]:
            best = (score, r)
    if best is None or best[0] <= 0.2:
        return None
    container = build_container(doc, best[1])
    if container is None:
        return None
    new = entity.model_copy(deep=True)
    new.container = container
    return new


def _llm_candidates(
    entity: EntityRule, f: FieldRule, doc: Doc, diag: str | None, use_llm: bool
) -> list[FieldRule]:
    if not use_llm:
        return []
    try:
        from rulesmith.llm.agent import RuleAgent

        return RuleAgent().repair_field(entity, f, doc, diag)
    except Exception as exc:  # LLM path is best-effort; heuristics already ran
        log.warning("llm repair failed: %s", exc)
        return []


# ----------------------------------------------------------------------------- loop


def repair_entity(
    rs: RuleSet,
    page_id: str,
    entity: EntityRule,
    escore: EntityScore,
    docs: list[Doc],
    ground_truth: dict | None,
    iteration: int,
    steps: list[RepairStep],
    use_llm: bool = False,
    threshold: float = 0.95,
) -> bool:
    page = rs.page(page_id)
    truth = truth_for(ground_truth, entity)
    doc = docs[0]
    analysis = analyze(doc)
    changed = False
    idx = next(i for i, e in enumerate(page.entities) if e.name == entity.name)
    profiles = {f.name: f.profile for f in entity.fields if f.profile}
    sentity = SchemaEntity(
        name=entity.name, kind=entity.kind, key=entity.key, fields=[_schema_field(f) for f in entity.fields]
    )

    # 1. container
    if entity.kind == "list" and (
        escore.extracted_records == 0
        or (escore.record_recall or 1) < 0.5
        or len(_container_items(doc, entity)) < 2
    ):
        new = _repair_container(entity, doc, analysis, truth, sentity, profiles)
        old_desc = entity.container.selectors[0].describe() if entity.container else None
        if new is not None and new.container:
            page.entities[idx] = entity = new
            page.wait_for = [wait_for_entity(e) for e in page.entities]
            steps.append(
                RepairStep(
                    iteration,
                    entity.name,
                    None,
                    "container_missing",
                    "container",
                    0,
                    1,
                    old_desc,
                    new.container.selectors[0].describe(),
                    True,
                )
            )
            changed = True
        else:
            steps.append(
                RepairStep(
                    iteration,
                    entity.name,
                    None,
                    "container_missing",
                    "container",
                    0,
                    0,
                    old_desc,
                    None,
                    False,
                )
            )
            return False

    # 2. pagination
    if (
        entity.pagination
        and entity.pagination.next
        and not any(doc.select(s) for s in entity.pagination.next)
    ):
        pag = build_pagination(doc, analysis, entity.pagination.max_pages)
        if pag:
            steps.append(
                RepairStep(
                    iteration,
                    entity.name,
                    None,
                    "pagination_missing",
                    "pagination",
                    0,
                    1,
                    entity.pagination.next[0].describe(),
                    pag.next[0].describe() if pag.next else None,
                    True,
                )
            )
            entity.pagination = pag
            changed = True

    # 3. fields
    er, scores = _entity_score(entity, docs, truth)
    for fidx, f in enumerate(list(entity.fields)):
        fs = scores[f.name]
        cur_q = _quality(fs, f.profile, er)
        if cur_q >= threshold and fs.diagnosis != "fallback_used":
            continue
        candidates: list[tuple[str, FieldRule]] = [
            ("promote", c) for c in _try_promote(entity, fidx, docs, truth)
        ]
        candidates += _try_slots(entity, fidx, doc, analysis, truth, f.profile)
        candidates += [
            ("llm", c) for c in _llm_candidates(entity, f, doc, fs.diagnosis, use_llm and cur_q < threshold)
        ]
        best_q, best_c, best_s = cur_q, None, None
        for strategy, cand in candidates:
            trial = entity.model_copy(deep=True)
            cand = cand.model_copy(
                update={"name": f.name, "profile": f.profile, "description": f.description}
            )
            trial.fields[fidx] = cand
            ter, tscores = _entity_score(trial, docs, truth)
            q = _quality(tscores[f.name], f.profile, ter)
            stab = cand.selectors[0].stability or 0.0
            better = q > best_q + 1e-9
            tie_more_stable = (
                best_c is not None and abs(q - best_q) <= 1e-9 and stab > (best_c.selectors[0].stability or 0)
            )
            promote_fallback = (
                q >= best_q and fs.diagnosis == "fallback_used" and best_c is None and strategy == "promote"
            )
            if better or tie_more_stable or promote_fallback:
                best_q, best_c, best_s = q, cand, strategy
        if best_c is not None and truth is None and best_q < 0.6:
            best_c, best_s = None, "rejected_weak"  # without labels, only accept convincing candidates
            best_q = cur_q
        if best_c is not None:
            # keep a still-valid old primary as the last fallback
            old_primary = f.selectors[0]
            sels = list(best_c.selectors)
            if all(s.describe() != old_primary.describe() for s in sels) and len(sels) < 3 and cur_q > 0.5:
                sels.append(old_primary)
            best_c.selectors = sels[:3]
            entity.fields[fidx] = best_c
            changed = True
        steps.append(
            RepairStep(
                iteration,
                entity.name,
                f.name,
                fs.diagnosis,
                best_s or "none",
                round(cur_q, 4),
                round(best_q, 4),
                f.selectors[0].describe(),
                best_c.selectors[0].describe() if best_c else None,
                best_c is not None,
            )
        )
    return changed


def repair(
    ruleset: RuleSet,
    browser: Browser,
    ground_truth: dict | None = None,
    url: str | None = None,
    max_iterations: int = 3,
    threshold: float = 0.95,
    use_llm: bool = False,
    progress: Callable[[str], None] = lambda _: None,
    initial: Any = None,
) -> RepairResult:
    from rulesmith.pipeline import validate

    rs = copy.deepcopy(ruleset)
    val = initial or validate(rs, browser, ground_truth, url, threshold)
    before = val.report
    steps: list[RepairStep] = []
    it = 0
    for it in range(1, max_iterations + 1):
        if val.report.passed:
            break
        progress(
            f"repair iteration {it}: {len(val.report.failing)} failing fields, accuracy {val.report.accuracy:.1%}"
        )
        changed = False
        for es in val.report.entities:
            if not any(f.quality < threshold or f.diagnosis == "fallback_used" for f in es.fields):
                continue
            page = next(p for p in rs.pages for e in p.entities if e.name == es.name)
            docs = _docs_for(val.run, page.id)
            if not docs:
                continue
            entity = next(e for e in page.entities if e.name == es.name)
            changed |= repair_entity(
                rs, page.id, entity, es, docs, ground_truth, it, steps, use_llm, threshold
            )
        if not changed:
            progress("no further improvement found")
            break
        time.sleep(min(0.25 * 2 ** (it - 1), 4.0))  # backoff before re-testing the live app
        val = validate(rs, browser, ground_truth, url, threshold)
        progress(f"re-test after iteration {it}: accuracy {val.report.accuracy:.1%}")
    rs.generator.repaired = rs.generator.repaired or any(s.accepted for s in steps)
    return RepairResult(
        ruleset=rs, before=before, after=val.report, steps=steps, iterations=it, validation=val
    )


def _docs_for(run: RunResult, page_id: str) -> list[Doc]:
    return run.docs.get(page_id, [])
