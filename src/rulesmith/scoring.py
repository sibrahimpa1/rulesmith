"""Accuracy scoring of an extraction run.

Two modes:
  labelled     - compare against ground truth (a labelled fixture, or values read by the LLM)
  consistency  - no truth available: coverage, type validity and selector health only
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from dataclasses import field as dc_field
from typing import Any
from urllib.parse import urlparse

from rulesmith.engine import EntityResult, RunResult
from rulesmith.rules.models import EntityRule, FieldRule, RuleSet
from rulesmith.rules.transforms import classify_value, normalize_ws


@dataclass
class Failure:
    index: int
    expected: Any
    got: Any
    raw: str | None = None


@dataclass
class FieldScore:
    entity: str
    field: str
    expected: int
    extracted: int
    correct: int | None
    type_errors: int
    primary_hits: int
    accuracy: float | None
    coverage: float
    type_validity: float
    fallback_rate: float
    confidence: float
    diagnosis: str | None
    failures: list[Failure] = dc_field(default_factory=list)

    @property
    def quality(self) -> float:
        return self.accuracy if self.accuracy is not None else self.coverage * self.type_validity


@dataclass
class EntityScore:
    name: str
    kind: str
    expected_records: int | None
    extracted_records: int
    fields: list[FieldScore]

    @property
    def record_recall(self) -> float | None:
        if not self.expected_records:
            return None
        return min(1.0, self.extracted_records / self.expected_records)


@dataclass
class ScoreReport:
    mode: str
    entities: list[EntityScore]
    threshold: float = 0.95
    missing: list[str] = dc_field(default_factory=list)  # labelled fields that have no rule

    @property
    def fields(self) -> list[FieldScore]:
        return [f for e in self.entities for f in e.fields]

    @property
    def accuracy(self) -> float:
        fs = self.fields
        return round(sum(f.quality for f in fs) / (len(fs) + len(self.missing)), 4) if fs else 0.0

    @property
    def failing(self) -> list[FieldScore]:
        return [f for f in self.fields if f.quality < self.threshold]

    @property
    def passed(self) -> bool:
        return not self.failing and not self.missing

    def to_json(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "accuracy": self.accuracy,
            "passed": self.passed,
            "threshold": self.threshold,
            "missing": self.missing,
            "entities": [
                {
                    **{k: v for k, v in asdict(e).items() if k != "fields"},
                    "record_recall": e.record_recall,
                    "fields": [
                        {
                            **asdict(f),
                            "failures": [asdict(x) for x in f.failures[:5]],
                            "quality": round(f.quality, 4),
                        }
                        for f in e.fields
                    ],
                }
                for e in self.entities
            ],
        }


def _norm_url(u: Any) -> str:
    p = urlparse(str(u))
    return (p.path.rsplit("/", 1)[-1] + ("?" + p.query if p.query else "")).lower()


def values_equal(expected: Any, got: Any, ftype: str) -> bool:
    if expected is None:
        return got is None
    if got is None:
        return False
    if ftype in {"number", "integer"}:
        try:
            return abs(float(expected) - float(got)) <= 0.011
        except (TypeError, ValueError):
            return False
    if ftype == "boolean":
        return bool(expected) == got
    if ftype == "url":
        return _norm_url(expected) == _norm_url(got)
    return normalize_ws(str(expected)).casefold() == normalize_ws(str(got)).casefold()


def _align(
    entity: EntityRule, truth: list[dict[str, Any]], got: list[dict[str, Any]]
) -> list[tuple[dict, dict | None]]:
    key = entity.key
    if key and truth and key in truth[0]:
        index = {normalize_ws(str(r.get(key))).casefold(): r for r in got if r.get(key) is not None}
        return [(t, index.get(normalize_ws(str(t.get(key))).casefold())) for t in truth]
    return [(t, got[i] if i < len(got) else None) for i, t in enumerate(truth)]


def _field_score(entity: EntityRule, f: FieldRule, er: EntityResult, truth: list[dict] | None) -> FieldScore:
    hits = [h.get(f.name) for h in er.hits]
    n_items = len(er.records)
    extracted = sum(1 for r in er.records if r.get(f.name) is not None)
    type_errors = sum(
        1 for h in hits if h and h.error and h.error not in {"no selector matched", "container not found"}
    )
    primary = sum(1 for h in hits if h and h.selector_index == 0 and h.value is not None)
    fallback = sum(1 for h in hits if h and h.selector_index and h.value is not None)
    correct: int | None = None
    failures: list[Failure] = []
    expected = n_items
    if truth is not None:
        expected = len(truth)
        pairs = _align(entity, truth, er.records)
        correct = 0
        raw_by_rec = {
            id(r): (hit.raw if (hit := h.get(f.name)) else None)
            for r, h in zip(er.records, er.hits, strict=False)
        }
        for i, (t, g) in enumerate(pairs):
            if f.name not in t:
                expected -= 1
                continue
            gv = g.get(f.name) if g else None
            if values_equal(t[f.name], gv, f.type):
                correct += 1
            else:
                failures.append(Failure(i, t[f.name], gv, raw_by_rec.get(id(g)) if g else None))
    denom = max(1, expected)
    coverage = min(1.0, extracted / denom) if expected else 0.0
    validity = 1.0 - type_errors / max(1, n_items)
    accuracy = None if correct is None else (correct / denom if expected else 1.0)
    stab = f.selectors[0].stability or 0.6
    primary_rate = primary / max(1, extracted)
    if accuracy is not None:
        conf = 0.7 * accuracy + 0.15 * primary_rate + 0.15 * stab
    else:
        conf = coverage * validity * (0.7 + 0.3 * primary_rate) * (0.8 + 0.2 * stab)
    diagnosis = None
    if n_items == 0:
        diagnosis = "container_missing" if entity.kind == "list" else "no_match"
    elif extracted == 0 and type_errors:
        diagnosis = "type_error"
    elif extracted == 0:
        diagnosis = "no_match"
    elif accuracy is not None and accuracy < 1.0 and coverage >= 0.999:
        diagnosis = "wrong_value"
    elif type_errors:
        diagnosis = "type_error"
    elif coverage < 0.999 and f.required:
        diagnosis = "partial"
    elif accuracy is not None and accuracy < 1.0:
        diagnosis = "wrong_value"
    elif fallback:
        diagnosis = "fallback_used"
    return FieldScore(
        entity=entity.name,
        field=f.name,
        expected=expected,
        extracted=extracted,
        correct=correct,
        type_errors=type_errors,
        primary_hits=primary,
        accuracy=None if accuracy is None else round(accuracy, 4),
        coverage=round(coverage, 4),
        type_validity=round(validity, 4),
        fallback_rate=round(fallback / max(1, extracted), 4),
        confidence=round(max(0.0, min(1.0, conf)), 3),
        diagnosis=diagnosis,
        failures=failures,
    )


def truth_for(ground_truth: dict[str, Any] | None, entity: EntityRule) -> list[dict] | None:
    if not ground_truth or entity.name not in ground_truth:
        return None
    t = ground_truth[entity.name]
    return [t] if isinstance(t, dict) else list(t)


def score_run(
    run: RunResult,
    ruleset: RuleSet,
    ground_truth: dict[str, Any] | None = None,
    threshold: float = 0.95,
    entities: list[str] | None = None,
) -> ScoreReport:
    out = []
    labelled = False
    missing: list[str] = []
    for page, e in ruleset.entities():
        if entities is not None and e.name not in entities:
            continue
        er = run.entities.get(e.name) or EntityResult(name=e.name, kind=e.kind)
        truth = truth_for(ground_truth, e)
        if truth is None and ground_truth is not None and page.id != ruleset.start_page:
            continue  # linked detail pages are only scored when they are labelled
        labelled |= truth is not None
        have = {f.name for f in e.fields}
        missing += sorted({f"{e.name}.{k}" for r in truth or [] for k in r} - {f"{e.name}.{k}" for k in have})
        out.append(
            EntityScore(
                name=e.name,
                kind=e.kind,
                expected_records=len(truth) if truth is not None else None,
                extracted_records=len(er.records),
                fields=[_field_score(e, f, er, truth) for f in e.fields],
            )
        )
    return ScoreReport(
        mode="labelled" if labelled else "consistency", entities=out, threshold=threshold, missing=missing
    )


def build_profiles(run: RunResult, ruleset: RuleSet) -> None:
    """Store per-field baseline statistics in the rules (used later for drift detection)."""
    for _, e in ruleset.entities():
        er = run.entities.get(e.name)
        if not er:
            continue
        for f in e.fields:
            hits = [h.get(f.name) for h in er.hits]
            raws = [h.raw for h in hits if h and h.raw]
            vals = [r.get(f.name) for r in er.records if r.get(f.name) is not None]
            shapes = Counter(classify_value(r) for r in raws)
            samples = list(dict.fromkeys(str(v) for v in vals))[:12]
            f.profile = {
                "records": len(er.records),
                "coverage": round(len(vals) / max(1, len(er.records)), 4),
                "primary_rate": round(
                    sum(1 for h in hits if h and h.selector_index == 0 and h.value is not None)
                    / max(1, len(vals)),
                    4,
                ),
                "shape": shapes.most_common(1)[0][0] if shapes else "empty",
                "distinct": len(set(map(str, vals))),
                "samples": samples,
                "raw_samples": list(dict.fromkeys(raws))[:6],
            }
            if f.type == "boolean" and vals:
                f.profile["true_ratio"] = round(sum(1 for v in vals if v is True) / len(vals), 4)
