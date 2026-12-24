"""Reference extractor: executes a rulesmith/v1 RuleSet.

`extract_entity` is pure (rendered HTML in, records out) so candidates can be tested in
milliseconds; `run_ruleset` drives the browser (actions, waits, pagination, detail pages).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from rulesmith.browser import Browser, Capture
from rulesmith.dom import Doc, read, rsid
from rulesmith.guard import BudgetExceeded
from rulesmith.rules.models import EntityRule, FieldRule, PageRule, RuleSet
from rulesmith.rules.transforms import TransformError, apply_transforms, coerce

log = logging.getLogger(__name__)


@dataclass
class FieldHit:
    value: Any = None
    raw: str | None = None
    selector_index: int | None = None
    rsid: str | None = None
    error: str | None = None


@dataclass
class EntityResult:
    name: str
    kind: str
    records: list[dict[str, Any]] = field(default_factory=list)
    hits: list[dict[str, FieldHit]] = field(default_factory=list)
    item_rsids: list[str | None] = field(default_factory=list)
    docs: list[int] = field(default_factory=list)  # index of the captured page each record came from
    container_index: int | None = None
    pages: int = 1
    page_id: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "records": self.records, "pages": self.pages}


@dataclass
class RunResult:
    ruleset: str
    entities: dict[str, EntityResult] = field(default_factory=dict)
    captures: dict[str, Capture] = field(default_factory=dict)  # page id -> first capture
    docs: dict[str, list[Doc]] = field(default_factory=dict)  # page id -> all rendered pages
    shots: dict[str, list[Capture]] = field(default_factory=dict)  # page id -> every capture, in order
    errors: list[str] = field(default_factory=list)
    refused: str | None = None  # the site answered with an error and there was nothing to read
    seconds: float = 0.0

    def data(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, er in self.entities.items():
            out[name] = er.records[0] if er.kind == "single" and len(er.records) == 1 else er.records
        return out


def extract_field(doc: Doc, f: FieldRule, scope: Any = None) -> FieldHit:
    for i, sel in enumerate(f.selectors):
        els = doc.select(sel, scope)
        if not els:
            continue
        if f.multiple:
            raws = [r for r in (read(e, sel.attr) for e in els) if r]
            if not raws:
                continue
            try:
                vals = [coerce(apply_transforms(r, f.transforms, doc.url), f.type) for r in raws]
            except (TransformError, ValueError, TypeError) as exc:
                return FieldHit(raw=raws[0], selector_index=i, rsid=rsid(els[0]), error=str(exc))
            return FieldHit(value=vals, raw=raws[0], selector_index=i, rsid=rsid(els[0]))
        el = els[0]
        raw = read(el, sel.attr)
        if raw is None or raw == "":
            continue
        try:
            value = coerce(apply_transforms(raw, f.transforms, doc.url), f.type)
        except (TransformError, ValueError, TypeError) as exc:
            # a fallback selector may still produce a valid value
            if i + 1 < len(f.selectors):
                continue
            return FieldHit(raw=raw, selector_index=i, rsid=rsid(el), error=str(exc))
        if value is None:
            continue
        return FieldHit(value=value, raw=raw, selector_index=i, rsid=rsid(el))
    return FieldHit(error="no selector matched")


def extract_entity(docs: list[Doc], entity: EntityRule) -> EntityResult:
    res = EntityResult(name=entity.name, kind=entity.kind, pages=len(docs))
    if entity.kind == "single":
        doc = docs[0]
        scope = None
        if entity.container:
            res.container_index, found = doc.select_any(entity.container.selectors)
            scope = found[0] if found else None
            if scope is None:
                res.hits.append({f.name: FieldHit(error="container not found") for f in entity.fields})
                res.records.append({f.name: None for f in entity.fields})
                res.docs.append(0)
                return res
        hits = {f.name: extract_field(doc, f, scope) for f in entity.fields}
        res.hits.append(hits)
        res.records.append({k: h.value for k, h in hits.items()})
        res.docs.append(0)
        return res

    assert entity.container
    seen_keys: set[Any] = set()
    # the later capture of a scrolled page shows the first records again
    scrolled = entity.pagination is not None and entity.pagination.type == "infinite_scroll"
    seen_items: set[str] = set()
    for n, doc in enumerate(docs):
        idx, items = doc.select_any(entity.container.selectors)
        if res.container_index is None:
            res.container_index = idx
        for item in items:
            hits = {f.name: extract_field(doc, f, item) for f in entity.fields}
            rec = {k: h.value for k, h in hits.items()}
            if not any(v is not None for v in rec.values()):
                continue
            if scrolled and rsid(item):
                same = f"{rsid(item)} {rec!r}"
                if same in seen_items:
                    continue
                seen_items.add(same)
            if entity.key and rec.get(entity.key) is not None:
                if rec[entity.key] in seen_keys:
                    continue
                seen_keys.add(rec[entity.key])
            res.records.append(rec)
            res.hits.append(hits)
            res.item_rsids.append(rsid(item))
            res.docs.append(n)
    return res


def _paginated_entity(page: PageRule) -> EntityRule | None:
    return next((e for e in page.entities if e.pagination), None)


def run_page(
    browser: Browser,
    page_rule: PageRule,
    url: str,
    screenshot: bool | str = True,
    capture_all: bool = True,
) -> tuple[list[Capture], dict[str, EntityResult]]:
    waits = [w.model_copy(update={"timeout_ms": min(w.timeout_ms, 5000)}) for w in page_rule.wait_for]
    pw_page = browser.open(url, page_rule.actions, waits, soft=True)
    try:
        pag_entity = _paginated_entity(page_rule)
        caps = list(
            browser.paginate(
                pw_page,
                pag_entity.pagination if pag_entity and capture_all else None,
                waits,
                screenshot_first=screenshot,
                screenshot_rest="jpeg" if screenshot == "jpeg" else False,
            )
        )
    finally:
        pw_page.context.close()
    docs = [Doc(c.html, c.url) for c in caps]
    results = {}
    for e in page_rule.entities:
        results[e.name] = extract_entity(docs if e is pag_entity else docs[:1], e)
        results[e.name].page_id = page_rule.id
    return caps, results


def merge_detail(out: RunResult, page_id: str, link: str, results: dict[str, EntityResult]) -> None:
    """Collect the records of one linked page into the run-level entity."""
    for name, er in results.items():
        agg = out.entities.setdefault(name, EntityResult(name=name, kind="list", pages=0, page_id=page_id))
        for rec, hits in zip(er.records, er.hits, strict=False):
            agg.records.append({**rec, "_url": link})
            agg.hits.append(hits)
            agg.docs.append(agg.pages)
        agg.pages += 1


def replay_ruleset(ruleset: RuleSet, docs: dict[str, list[Doc]]) -> RunResult:
    """The same extraction as `run_ruleset`, on pages that were captured earlier. No browser."""
    out = RunResult(ruleset=f"{ruleset.app}/{ruleset.name}", docs=docs)
    start = ruleset.page(ruleset.start_page)
    pages = docs.get(start.id) or []
    paged = _paginated_entity(start)
    for e in start.entities:
        out.entities[e.name] = (
            extract_entity(pages if e is paged else pages[:1], e)
            if pages
            else (EntityResult(name=e.name, kind=e.kind))
        )
        out.entities[e.name].page_id = start.id
    for e in start.entities:
        if e.detail:
            detail = ruleset.page(e.detail.page)
            for doc in docs.get(detail.id, []):
                merge_detail(
                    out, detail.id, doc.url, {x.name: extract_entity([doc], x) for x in detail.entities}
                )
    return out


def run_ruleset(
    ruleset: RuleSet,
    browser: Browser,
    url: str | None = None,
    follow_details: bool = True,
    max_detail: int | None = None,
    screenshot: bool | str = True,
) -> RunResult:
    t0 = time.time()
    out = RunResult(ruleset=f"{ruleset.app}/{ruleset.name}")
    start = ruleset.page(ruleset.start_page)
    start_url = url or start.url
    if not start_url:
        raise ValueError("start page has no url")
    browser.errors.clear()
    browser.refused = None
    caps, results = run_page(browser, start, start_url, screenshot=screenshot)
    out.errors.extend(browser.errors)
    out.captures[start.id] = caps[0]
    out.docs[start.id] = [Doc(c.html, c.url) for c in caps]
    out.shots[start.id] = caps
    out.entities.update(results)
    if not any(v is not None for er in results.values() for r in er.records for v in r.values()):
        out.refused = browser.refused

    if follow_details:
        for e in start.entities:
            if not e.detail:
                continue
            detail_page = ruleset.page(e.detail.page)
            links = [r.get(e.detail.link_field) for r in results[e.name].records]
            limit = min(e.detail.max_items, max_detail or e.detail.max_items)
            for link in [x for x in links if x][:limit]:
                try:
                    dcaps, dres = run_page(
                        browser,
                        detail_page,
                        str(link),
                        screenshot="jpeg" if screenshot == "jpeg" else False,
                        capture_all=False,
                    )
                except BudgetExceeded as exc:
                    out.errors.append(str(exc))
                    break
                except Exception as exc:  # keep going; report per-link failures
                    out.errors.append(f"detail {link}: {exc}")
                    continue
                out.captures.setdefault(detail_page.id, dcaps[0])
                out.docs.setdefault(detail_page.id, []).append(Doc(dcaps[0].html, dcaps[0].url))
                out.shots.setdefault(detail_page.id, []).append(dcaps[0])
                merge_detail(out, detail_page.id, str(link), dres)
    out.seconds = round(time.time() - t0, 2)
    return out
