"""Maintenance: detect drift between a rule set's baseline profile and the live page, and
describe proposed rule updates as a semantic change list plus a unified JSON diff."""

from __future__ import annotations

import difflib
import json
from dataclasses import asdict, dataclass, field
from typing import Any

from rulesmith.engine import RunResult
from rulesmith.rules.models import FieldRule, RuleSet
from rulesmith.scoring import ScoreReport


@dataclass
class FieldDrift:
    entity: str
    field: str
    severity: str  # none | low | high
    signals: list[str]


@dataclass
class DriftReport:
    drifted: bool
    severity: str
    fields: list[FieldDrift] = field(default_factory=list)
    entity_signals: dict[str, list[str]] = field(default_factory=dict)
    page_errors: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def detect_drift(ruleset: RuleSet, run: RunResult, report: ScoreReport) -> DriftReport:
    fields: list[FieldDrift] = []
    ent_signals: dict[str, list[str]] = {}
    scores = {(f.entity, f.field): f for f in report.fields}
    for _, e in ruleset.entities():
        er = run.entities.get(e.name)
        n = len(er.records) if er else 0
        sigs: list[str] = []
        base_records = next((f.profile.get("records") for f in e.fields if f.profile), None)
        if e.kind == "list" and n == 0:
            sigs.append("container matched nothing")
        elif base_records and e.kind == "list" and abs(n - base_records) / base_records > 0.5:
            sigs.append(f"record count {base_records} -> {n}")
        if sigs:
            ent_signals[e.name] = sigs
        for f in e.fields:
            fs = scores.get((e.name, f.name))
            if fs is None:
                continue
            s: list[str] = []
            sev = "none"
            base = f.profile or {}
            if fs.coverage == 0:
                s.append("no values extracted")
                sev = "high"
            elif base.get("coverage") and fs.coverage < base["coverage"] - 0.1:
                s.append(f"coverage {base['coverage']:.0%} -> {fs.coverage:.0%}")
                sev = "high"
            if fs.type_errors:
                s.append(f"{fs.type_errors} values fail type '{f.type}'")
                sev = "high"
            if fs.accuracy is not None and fs.accuracy < report.threshold:
                s.append(f"accuracy {fs.accuracy:.0%} vs labels")
                sev = "high"
            if fs.fallback_rate > 0:
                s.append(f"primary selector failed, fallback used for {fs.fallback_rate:.0%} of values")
                sev = "low" if sev == "none" else sev
            if s:
                fields.append(FieldDrift(e.name, f.name, sev, s))
    sev = (
        "high" if any(f.severity == "high" for f in fields) or ent_signals else ("low" if fields else "none")
    )
    return DriftReport(
        drifted=sev != "none",
        severity=sev,
        fields=fields,
        entity_signals=ent_signals,
        page_errors=list(run.errors),
    )


def _comparable(rs: RuleSet) -> dict[str, Any]:
    d = rs.model_dump(mode="json", exclude_none=True)
    d.pop("generator", None)
    d.pop("version", None)
    for p in d["pages"]:
        if p.get("url"):
            p["url"] = "<start url>"
        for e in p["entities"]:
            for f in e["fields"]:
                f.pop("profile", None)
                f.pop("confidence", None)
    return d


def ruleset_diff(old: RuleSet, new: RuleSet) -> str:
    a = json.dumps(_comparable(old), indent=2, ensure_ascii=False).splitlines()
    b = json.dumps(_comparable(new), indent=2, ensure_ascii=False).splitlines()
    return "\n".join(
        difflib.unified_diff(
            a,
            b,
            f"{old.app}/{old.name} v{old.version}",
            f"{new.app}/{new.name} v{new.version}",
            lineterm="",
            n=2,
        )
    )


def chain(f: FieldRule) -> list[str]:
    """What a field reads, in order. How a selector was found does not make it a different rule."""
    return [s.describe() for s in f.selectors]


def semantic_changes(old: RuleSet, new: RuleSet) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p_new in new.pages:
        try:
            p_old = old.page(p_new.id)
        except KeyError:
            out.append({"kind": "page_added", "page": p_new.id})
            continue
        if [w.model_dump() for w in p_old.wait_for] != [w.model_dump() for w in p_new.wait_for]:
            out.append({"kind": "wait_changed", "page": p_new.id})
        for e_new in p_new.entities:
            e_old = next((e for e in p_old.entities if e.name == e_new.name), None)
            if e_old is None:
                out.append({"kind": "entity_added", "entity": e_new.name})
                continue
            if (
                e_old.container
                and e_new.container
                and e_old.container.selectors[0] != e_new.container.selectors[0]
            ):
                out.append(
                    {
                        "kind": "container",
                        "entity": e_new.name,
                        "old": e_old.container.selectors[0].describe(),
                        "new": e_new.container.selectors[0].describe(),
                    }
                )
            po, pn = e_old.pagination, e_new.pagination
            if po and pn and po.next and pn.next and po.next[0] != pn.next[0]:
                out.append(
                    {
                        "kind": "pagination",
                        "entity": e_new.name,
                        "old": po.next[0].describe(),
                        "new": pn.next[0].describe(),
                    }
                )
            for f_new in e_new.fields:
                f_old = next((f for f in e_old.fields if f.name == f_new.name), None)
                if f_old is None:
                    out.append({"kind": "field_added", "entity": e_new.name, "field": f_new.name})
                    continue
                if chain(f_old)[0] != chain(f_new)[0]:
                    out.append(
                        {
                            "kind": "selector",
                            "entity": e_new.name,
                            "field": f_new.name,
                            "old": f_old.selectors[0].describe(),
                            "new": f_new.selectors[0].describe(),
                        }
                    )
                elif chain(f_old) != chain(f_new):
                    out.append(
                        {
                            "kind": "fallbacks",
                            "entity": e_new.name,
                            "field": f_new.name,
                            "old": ", ".join(chain(f_old)[1:]) or None,
                            "new": ", ".join(chain(f_new)[1:]) or None,
                        }
                    )
                if [t.model_dump() for t in f_old.transforms] != [t.model_dump() for t in f_new.transforms]:
                    out.append(
                        {
                            "kind": "transforms",
                            "entity": e_new.name,
                            "field": f_new.name,
                            "old": [t.op for t in f_old.transforms],
                            "new": [t.op for t in f_new.transforms],
                        }
                    )
    return out
