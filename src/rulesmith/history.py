"""Every record over time, and gaps filled from stored pages.

A held visit still has its captured pages. Once rules exist that can read them, the visit is read again, judged by the
same checks against the runs before it, and takes its place in the history. The run as it was held is kept.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from rulesmith import monitor, service
from rulesmith.dom import Doc
from rulesmith.engine import replay_ruleset
from rulesmith.quality import check, measure, verdict
from rulesmith.rules.models import EntityRule, FieldRule, RuleSet
from rulesmith.store import Store

VISITS = monitor.KEEP_CAPTURES
MAX_VERSIONS = 6
MAX_ROWS = 500
NAMES = {"name", "title", "full_name", "subject"}


# ------------------------------------------------------------------------------------------ filling


def trusted_versions(store: Store, app: str, page: str) -> list[int]:
    """The active version, the one in release, then earlier active ones, newest first."""
    idx, rel = service.registry().index(app, page), store.open_release(app, page)
    first = [v for v in (idx["active"], rel["version"] if rel else None) if v]
    older = [v["version"] for v in reversed(idx["versions"]) if v["status"] == "retired"]
    return list(dict.fromkeys([*first, *older]))[:MAX_VERSIONS]


def cut_short(rs: RuleSet, docs: dict[str, list[Doc]]) -> bool:
    """The stored pages end where another one was still to come: the rules of that day could not turn the page."""
    start = rs.page(rs.start_page)
    paged = next((e for e in start.entities if e.pagination), None)
    pages = docs.get(start.id) or []
    if not pages or not paged or not paged.pagination or len(pages) >= paged.pagination.max_pages:
        return False
    for s in paged.pagination.next or []:
        found = pages[-1].select(s)
        if found:
            el = found[0].root
            return el.get("disabled") is None and el.get("aria-disabled") != "true"
    return False


def reason(run: dict[str, Any]) -> str:
    bad = next((f for f in run["findings"] or [] if f["level"] == "fail"), None)
    if bad:
        return f"{bad['field'] or bad['entity']}: {bad['text']}"
    return next(iter(run["notes"] or []), "")


def fill_gaps(store: Store, app: str, page: str, actor: str, now: float | None = None) -> dict[str, Any]:
    """Read every held visit again, oldest first, with the first version whose data passes the checks."""
    at, reg = now or time.time(), service.registry()
    rules = [reg.load(app, page, v) for v in trusted_versions(store, app, page)]
    filled, left = [], []
    for r in reversed(store.runs(app, page, VISITS)):
        if r["status"] != "fail" or r["accepted"] or r["filled"]:
            continue
        got = _read_again(store, r, rules) if r["captured"] else None
        if got and store.fill_run(r["id"], {**got, "at": at, "by": actor, "reason": reason(r)}):
            filled.append({"run": r["id"], **{k: got[k] for k in ("version", "records", "partial")}})
        else:
            left.append({"run": r["id"], "reason": reason(r)})
    if filled:
        used = ", ".join(f"v{v}" for v in sorted({f["version"] for f in filled}))
        many = "visit" if len(filled) == 1 else "visits"
        store.note(app, page, actor, f"Filled {len(filled)} {many} from stored pages with {used}", at)
    return {"filled": filled, "left": left}


def _read_again(store: Store, r: dict[str, Any], rules: list[RuleSet]) -> dict[str, Any] | None:
    app, page = r["app"], r["page"]
    try:
        docs = monitor.snapshots().load(app, page, r["id"]).docs()
    except FileNotFoundError:
        return None
    past = monitor.history(store, app, page, before=r["at"])
    for rs in rules:
        if rs.version == r["version"]:
            continue  # what it read is what was held
        run, partial = replay_ruleset(rs, docs), cut_short(rs, docs)
        metrics, data = measure(run, rs), monitor.stored(run)
        found = check(metrics, data, rs, past, strict=True)
        if partial:  # fewer records than usual is what a missing page looks like
            found = [
                f for f in found if f.check not in {"records", "keys"} or not run.entities[f.entity].records
            ]
        if verdict(found) == "fail":
            continue
        return {
            "version": rs.version,
            "status": verdict(found),
            "records": sum(m["records"] for m in metrics.values()),
            "partial": partial,
            "metrics": metrics,
            "data": data,
            "findings": [f.to_json() for f in found],
        }
    return None


# ------------------------------------------------------------------------------------------ reading


def state(r: dict[str, Any]) -> str:
    if r["filled"]:
        return "partial" if r["filled"]["partial"] else "filled"
    if r["accepted"]:
        return "accepted"
    return {"ok": "published", "warn": "published", "fail": "held"}.get(r["status"], "failed")


def _records(r: dict[str, Any], entity: str) -> list[dict[str, Any]]:
    kind = state(r)
    if kind in {"held", "failed"}:
        return []
    return ((r["filled"] if kind == "partial" else r)["data"] or {}).get(entity) or []


def _identity(e: EntityRule, r: dict[str, Any]) -> str | None:
    if r.get("_url"):  # read from a linked page
        return str(r["_url"])
    if e.kind == "single":
        return ""
    v = r.get(e.key) if e.key else None
    return None if v is None else str(v)


def _pick_field(e: EntityRule, name: str | None) -> FieldRule:
    if name:
        found = next((f for f in e.fields if f.name == name), None)
        if not found:
            raise FileNotFoundError(f"no field {name}")
        return found
    for t in ("number", "integer"):
        if f := next((f for f in e.fields if f.type == t and f.name != e.key), None):
            return f
    return next((f for f in e.fields if f.name != e.key), e.fields[0])


def _entity(app: str, page: str, name: str | None) -> tuple[EntityRule, list[str]]:
    all_ = [e for _, e in service.registry().load(app, page).entities()]
    found = next((e for e in all_ if name is None or e.name == name), None)
    if not found:
        raise FileNotFoundError(f"no records called {name}")
    return found, [e.name for e in all_]


def timeline(
    store: Store, app: str, page: str, entity: str | None = None, field: str | None = None
) -> dict[str, Any]:
    """One field of every record on every stored visit, oldest visit first. Gaps are null."""
    e, names = _entity(app, page, entity)
    f = _pick_field(e, field)
    label = next((x.name for x in e.fields if x.name in NAMES), None)
    runs = store.runs(app, page, VISITS)[::-1]
    rows: dict[str, dict[str, Any]] = {}
    for n in range(len(runs) - 1, -1, -1):  # the order of the newest visit
        for r in _records(runs[n], e.name):
            key = _identity(e, r)
            if key is None:
                continue
            row = rows.setdefault(key, {"key": key, "label": None, "values": [None] * len(runs)})
            row["label"] = row["label"] or (r.get(label) if label else None)
            if row["values"][n] is None:
                row["values"][n] = r.get(f.name)
    return {
        "entity": e.name,
        "entities": names,
        "field": f.name,
        "fields": [{"name": x.name, "type": x.type} for x in e.fields if x.name != e.key],
        "visits": [
            {
                "run": r["id"],
                "at": r["at"],
                "state": state(r),
                "version": (r["filled"] or r)["version"],
                "records": len(_records(r, e.name)),
                "reason": r["filled"]["reason"] if r["filled"] else reason(r),
            }
            for r in runs
        ],
        "total": len(rows),
        "records": list(rows.values())[:MAX_ROWS],
    }


def rows(store: Store, app: str, page: str, entity: str | None = None) -> list[dict[str, Any]]:
    """Every record of every visit, for the download."""
    e, _ = _entity(app, page, entity)
    out = []
    for r in store.runs(app, page, VISITS)[::-1]:
        when = datetime.fromtimestamp(int(r["at"]), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        out += [{"visited": when, "run": r["id"], "source": state(r), **x} for x in _records(r, e.name)]
    return out
