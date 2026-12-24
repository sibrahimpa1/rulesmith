"""Checks on the data a run extracted, judged against earlier good runs.

Every finding says what changed, how much, on which records, and where the cause most likely is:
"rules" (the page moved under the selectors) or "site" (the page is the same, its values are not).
A run with a failed check is held: it does not replace the last good data.
"""

from __future__ import annotations

import itertools
import math
import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from dataclasses import field as dc_field
from typing import Any
from urllib.parse import urlsplit

from lxml import etree

from rulesmith.engine import EntityResult, RunResult
from rulesmith.rules.models import EntityRule, FieldRule, RuleSet

JUMP = 3.0  # a value that moves more than this factor between two runs is suspicious
Level = str  # "warn" | "fail"


@dataclass
class Finding:
    entity: str
    field: str | None
    check: str
    level: Level
    cause: str  # rules | site
    text: str
    rows: list[dict[str, Any]] = dc_field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def key(self) -> tuple[str, str | None, str]:
        return self.entity, self.field, self.check


@dataclass
class Past:
    """An earlier accepted run."""

    metrics: dict[str, Any]
    data: dict[str, list[dict[str, Any]]]


def _number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _fingerprint(run: RunResult, er: EntityResult) -> list[str]:
    """The markup paths inside the first few records, used to tell a redesign from a data change."""
    docs = run.docs.get(er.page_id) or []
    if not docs:
        return []
    root = docs[0].root.root
    wanted = {i for i in er.item_rsids[:5] if i}
    roots = (
        [e for e in root.iter() if isinstance(e.tag, str) and e.get("data-rs-id") in wanted] if wanted else []
    )
    if not roots:
        body = root.find(".//body")
        roots = [body if body is not None else root]
    paths: set[str] = set()

    def walk(e: etree._Element, prefix: str) -> None:
        cls = ".".join(sorted((e.get("class") or "").split())[:3])
        here = f"{prefix}/{e.tag}{'.' + cls if cls else ''}"
        paths.add(here[-160:])
        if len(paths) < 400:
            for c in e:
                if isinstance(c.tag, str) and c.tag not in {"script", "style", "svg"}:
                    walk(c, here)

    for r in roots:
        walk(r, "")
    return sorted(paths)


def measure(run: RunResult, ruleset: RuleSet) -> dict[str, Any]:
    """Compact statistics per entity and field. Stored with every run and used as history."""
    out: dict[str, Any] = {}
    for _, e in ruleset.entities():
        er = run.entities.get(e.name)
        if er is None:
            continue
        n = len(er.records)
        fields: dict[str, Any] = {}
        for f in e.fields:
            vals = [r.get(f.name) for r in er.records if r.get(f.name) is not None]
            hits = [h[f.name] for h in er.hits if f.name in h]
            bad = sum(1 for h in hits if h.error and h.value is None and h.raw)
            nums = [float(v) for v in vals if isinstance(v, int | float) and not isinstance(v, bool)]
            fields[f.name] = {
                "coverage": round(len(vals) / n, 4) if n else 0.0,
                "bad_type": round(bad / n, 4) if n else 0.0,
                "fallback": round(sum(1 for h in hits if h.value is not None and h.selector_index) / n, 4)
                if n
                else 0.0,
                "distinct": len({str(v) for v in vals}),
                **({"median": round(statistics.median(nums), 4)} if nums else {}),
            }
        out[e.name] = {
            "records": n,
            "container": er.container_index,
            "shape": _fingerprint(run, er) if n else [],
            "fields": fields,
        }
    return out


def similarity(a: Sequence[str], b: Sequence[str]) -> float:
    x, y = set(a), set(b)
    return len(x & y) / len(x | y) if x or y else 1.0


def keyed(e: EntityRule, records: Sequence[dict[str, Any]]) -> bool:
    """Every record can be told apart: it has a key and no two share one."""
    keys = {str(r[e.key]) for r in records if e.key and r.get(e.key) is not None}
    return bool(e.key) and len(keys) == len(records)


def index_records(e: EntityRule, records: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Records by key. Without a usable key (or with repeats) by position."""
    if keyed(e, records):
        return {str(r[e.key or ""]): r for r in records}
    return {str(i): r for i, r in enumerate(records)}


def _spread(vals: Sequence[float]) -> float:
    med = statistics.median(vals)
    return 1.4826 * statistics.median([abs(v - med) for v in vals])


def changed(f: FieldRule, old: Any, new: Any) -> bool:
    if f.type == "url" and isinstance(old, str) and isinstance(new, str):
        a, b = urlsplit(old), urlsplit(new)  # the same page on another host is the same link
        return (a.path, a.query) != (b.path, b.query)
    if _number(old) and _number(new):
        return abs(old - new) > 1e-9
    return old != new


def _rows(e: EntityRule, f: FieldRule, pairs: list[tuple[str, dict, dict]]) -> list[dict[str, Any]]:
    label = next((x.name for x in e.fields if x.name in {"name", "title", "full_name", "subject"}), None)
    return [
        {
            "key": k,
            "label": new.get(label) if label else None,
            "before": old.get(f.name),
            "after": new.get(f.name),
        }
        for k, old, new in pairs[:8]
    ]


def check(
    metrics: dict[str, Any],
    data: dict[str, list[dict[str, Any]]],
    ruleset: RuleSet,
    history: Sequence[Past],
    strict: bool = False,
) -> list[Finding]:
    """`history` is oldest first. `strict` is for a candidate: a field that mostly changes fails."""
    out: list[Finding] = []
    for _, e in ruleset.entities():
        m = metrics.get(e.name)
        if m is None:
            continue
        past = [h.metrics[e.name] for h in history if e.name in h.metrics]
        counts = [p["records"] for p in past if p["records"]]
        n = m["records"]
        moved = bool(past) and similarity(past[-1]["shape"], m["shape"]) < 0.6
        empty_single = e.kind == "single" and all(x["coverage"] == 0 for x in m["fields"].values())
        if n == 0 or empty_single:
            if counts or e.kind == "single" or not past:
                was = f", {round(statistics.median(counts))} expected" if counts and e.kind == "list" else ""
                out.append(Finding(e.name, None, "records", "fail", "rules", f"Nothing found{was}"))
            continue
        if counts and e.kind == "list":
            med = statistics.median(counts)
            off = abs(n - med)
            if off > max(0.2 * med, 3 * _spread(counts), 1):
                out.append(
                    Finding(
                        e.name, None, "records", "fail" if off > 0.5 * med else "warn",
                        "rules" if moved or m["container"] else "site", f"{n} records, {round(med)} expected",
                    )
                )  # fmt: skip
        rows, last = data.get(e.name) or [], (history[-1].data.get(e.name) or []) if history else []
        records, before = index_records(e, rows), index_records(e, last)
        shared = [(k, before[k], r) for k, r in records.items() if k in before]
        by_key = e.kind == "single" or (keyed(e, rows) and keyed(e, last))
        if e.kind == "list" and by_key and before and len(shared) < 0.5 * min(len(before), len(records)):
            out.append(
                Finding(
                    e.name, e.key, "keys", "warn", "rules" if moved else "site",
                    f"Only {len(shared)} of {len(records)} records were there last time",
                )
            )  # fmt: skip
        for f in e.fields:
            out += _check_field(e, f, m, past, history, shared if by_key else [], moved, strict)
    return out


def _check_field(
    e: EntityRule,
    f: FieldRule,
    m: dict[str, Any],
    past: list[dict[str, Any]],
    history: Sequence[Past],
    shared: list[tuple[str, dict, dict]],
    moved: bool,
    strict: bool,
) -> list[Finding]:
    now = m["fields"][f.name]
    olds = [p["fields"][f.name] for p in past if f.name in p["fields"]]
    out: list[Finding] = []

    def add(name: str, level: Level, cause: str, text: str, rows: list[dict[str, Any]] | None = None) -> None:
        out.append(Finding(e.name, f.name, name, level, cause, text, rows or []))

    n = m["records"]
    usual = statistics.median([o["coverage"] for o in olds]) if olds else (1.0 if f.required else 0.0)
    drop = usual - now["coverage"]
    if now["bad_type"] > 0:
        add("type", "fail" if now["bad_type"] > 0.2 else "warn", "rules",
            f"{round(now['bad_type'] * n)} of {n} values are not a valid {f.type}")  # fmt: skip
    elif now["coverage"] == 0 and usual > 0:
        add("missing", "fail", "rules", "No values")
    elif drop > 0.05:
        add("missing", "fail" if drop > 0.3 else "warn", "rules" if moved or now["fallback"] else "site",
            f"Missing on {round((1 - now['coverage']) * n)} of {n} records")  # fmt: skip
    if now["coverage"] == 0:
        return out
    was_fallback = statistics.median([o["fallback"] for o in olds]) if olds else 0.0
    if now["fallback"] > was_fallback + 0.05:
        add(
            "fallback",
            "warn",
            "rules",
            f"First selector stopped matching on {round(now['fallback'] * n)} of {n} records",
        )
    distinct = [o["distinct"] for o in olds if o["distinct"]]
    if n >= 5 and now["distinct"] == 1 and distinct and statistics.median(distinct) >= 3:
        add("constant", "fail", "rules", "Every record has the same value")
        return out
    if f.name == e.key or not olds:
        return out

    pairs = [(k, a, b) for k, a, b in shared if a.get(f.name) is not None and b.get(f.name) is not None]
    if not pairs:
        return out
    moved_rows = [p for p in pairs if changed(f, p[1][f.name], p[2][f.name])]
    share = len(moved_rows) / len(pairs)
    # a selector that now reads another element is a rules problem even if the values look plausible
    cause = "rules" if moved or abs(now["fallback"] - olds[-1]["fallback"]) > 0.05 else "site"
    if f.type in {"number", "integer"}:
        jumps = [
            p for p in moved_rows
            if p[1][f.name] and p[2][f.name] and p[1][f.name] * p[2][f.name] > 0
            and abs(math.log(p[2][f.name] / p[1][f.name])) > math.log(JUMP)
            and abs(p[2][f.name] - p[1][f.name]) > 5
        ]  # fmt: skip
        if jumps and (len(jumps) >= 3 or len(jumps) >= 0.1 * len(pairs)):
            add("jump", "fail" if len(jumps) >= 0.2 * len(pairs) else "warn", cause,
                f"Changed more than {JUMP:g} times over on {len(jumps)} of {len(pairs)} records", _rows(e, f, jumps))  # fmt: skip
            return out
        gone = [p for p in moved_rows if f.type == "number" and p[2][f.name] <= 0 < p[1][f.name]]
        if len(gone) >= 3 and len(gone) >= 0.2 * len(pairs) and _always_positive(e, f, history):
            add(
                "jump",
                "fail",
                cause,
                f"Fell to zero on {len(gone)} of {len(pairs)} records",
                _rows(e, f, gone),
            )
            return out
    normal = _usual_change(e, f, history)
    if (strict or len(history) >= 3) and len(pairs) >= 4 and share > 0.5 and share > normal + 0.35:
        add("values", "fail" if strict else "warn", cause,
            f"Changed on {len(moved_rows)} of {len(pairs)} records", _rows(e, f, moved_rows))  # fmt: skip
    return out


def _always_positive(e: EntityRule, f: FieldRule, history: Sequence[Past]) -> bool:
    vals = [r.get(f.name) for h in history for r in h.data.get(e.name) or []]
    return all(v > 0 for v in vals if v is not None and _number(v))


def _usual_change(e: EntityRule, f: FieldRule, history: Sequence[Past]) -> float:
    """Median share of records whose value moved from one earlier run to the next."""
    shares = []
    for a, b in itertools.pairwise(history[-8:]):
        old, new = a.data.get(e.name) or [], b.data.get(e.name) or []
        if e.kind == "list" and not (keyed(e, old) and keyed(e, new)):
            continue
        x, y = index_records(e, old), index_records(e, new)
        both = [k for k in x if k in y]
        if both:
            shares.append(sum(changed(f, x[k].get(f.name), y[k].get(f.name)) for k in both) / len(both))
    return statistics.median(shares) if shares else 0.0


def verdict(findings: Sequence[Finding]) -> str:
    levels = Counter(f.level for f in findings)
    return "fail" if levels["fail"] else "warn" if levels["warn"] else "ok"
