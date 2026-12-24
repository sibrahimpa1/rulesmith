"""Crawl4AI `JsonCssExtractionStrategy` / `JsonXPathExtractionStrategy` schemas, one per entity."""

from __future__ import annotations

import json
from typing import Any

from rulesmith.rules.models import EntityRule, FieldRule, RuleSet, Selector


def _pick(selectors: list[Selector], kind: str) -> Selector | None:
    return next((s for s in selectors if (s.css if kind == "css" else s.xpath)), None)


def _field(f: FieldRule, kind: str) -> dict[str, Any] | None:
    s = _pick(f.selectors, kind)
    if s is None:
        return None
    loc = s.css if kind == "css" else s.xpath
    out: dict[str, Any] = {"name": f.name, "selector": loc}
    if s.attr == "text":
        out["type"] = "text"
    elif s.attr == "html":
        out["type"] = "html"
    else:
        out["type"] = "attribute"
        out["attribute"] = s.attr
    if f.transforms:
        # Crawl4AI only knows simple transforms; keep the full chain for post-processing.
        out["x-rulesmith-transforms"] = [t.model_dump() for t in f.transforms]
        out["x-rulesmith-type"] = f.type
    return out


def entity_schema(e: EntityRule) -> dict[str, Any]:
    # choose the locator family that covers most fields
    kinds = [k for k in ("css", "xpath") if not e.container or _pick(e.container.selectors, k)]
    best_kind = max(kinds, key=lambda k: sum(1 for f in e.fields if _pick(f.selectors, k)))
    base = "body"
    if e.container:
        c = _pick(e.container.selectors, best_kind)
        base = (c.css or c.xpath if c else None) or "body"
    fields = [x for x in (_field(f, best_kind) for f in e.fields) if x]
    skipped = [f.name for f in e.fields if not _pick(f.selectors, best_kind)]
    out = {
        "name": e.name,
        "baseSelector": base,
        "fields": fields,
        "x-rulesmith-strategy": "JsonCssExtractionStrategy"
        if best_kind == "css"
        else "JsonXPathExtractionStrategy",
    }
    if skipped:
        out["x-rulesmith-skipped"] = skipped
    return out


class Crawl4AIAdapter:
    name = "crawl4ai"
    description = "Crawl4AI JsonCss/JsonXPath extraction schemas (one per entity)"
    media_type = "application/json"
    extension = "crawl4ai.json"

    def export(self, ruleset: RuleSet) -> str:
        pages = []
        for p in ruleset.pages:
            pages.append(
                {
                    "page": p.id,
                    "url": p.url,
                    "wait_for": [(w.selector.css or w.selector.xpath) for w in p.wait_for if w.selector],
                    "schemas": [entity_schema(e) for e in p.entities],
                }
            )
        return json.dumps(
            {"source": f"{ruleset.app}/{ruleset.name} v{ruleset.version}", "pages": pages}, indent=2
        )
