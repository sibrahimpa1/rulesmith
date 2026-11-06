"""Claude tool-use agent that writes, tests and repairs rules against the captured DOM.

The agent never sees ground truth. Every selector it proposes goes through the same offline
extractor the heuristic engine uses, and its final rules are validated by the same scorer.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any

from pydantic import ValidationError

from rulesmith.analyze.generator import GenerationNotes
from rulesmith.dom import RSID, Doc, read
from rulesmith.engine import extract_entity
from rulesmith.llm.client import ClaudeClient, LLMError
from rulesmith.rules.models import Action, EntityRule, FieldRule, PageRule, Selector
from rulesmith.schema import BusinessSchema

log = logging.getLogger(__name__)
MAX_TURNS = 24

SYSTEM = """You are a senior web-scraping engineer. You turn a rendered web page into precise, durable \
extraction rules in the rulesmith/v1 JSON format for a client's scraping engine.

How to work:
1. Classify the page (list, detail, form, table, dashboard) and find where each business entity lives.
2. Locate every schema field. Use `query_selector` / `get_html` to look at the real DOM; never guess.
3. Prefer stable locators: data-testid/data-test/data-qa > itemprop/name/data-* > label- or header-anchored \
XPath (e.g. //dt[normalize-space(.)="Email"]/following-sibling::dd[1]) > aria-label/role > semantic class > \
structural position. Avoid hashed classes (css-1x2y3z, sc-abc12), ids with numbers, and nth-child chains.
4. For list entities set `container` to the repeated item element; field selectors are then RELATIVE to each \
item (CSS like `.price`, XPath starting with `./`). Give each field 2-3 selectors: primary first, then \
fallbacks built on a different strategy.
5. Read values from the right place: attr "text", or an attribute such as href, value, data-sku, aria-label.
6. Add transforms so values match the field type: parse_number for money/percent, parse_int, parse_date (ISO), \
parse_bool with true_values, strip_prefix (e.g. "mailto:"), regex.
7. Add pagination when a next-page control exists, and wait_for conditions for JS-rendered content.
8. Call `preview_rules` to test your draft, fix what fails, then call `submit_rules` exactly once.
Keep tool calls purposeful; you do not need to restate the rules in prose."""

REPAIR_SYSTEM = """You repair one failing field of a web-scraping rule. Inspect the DOM with the tools, propose \
2-3 selectors (most stable first) and transforms, check them with `test_field`, then call `submit_field`."""


def _strip_html(html: str, limit: int = 60_000) -> str:
    html = re.sub(r"<(script|style|svg|noscript)\b.*?</\1>", "", html, flags=re.S | re.I)
    html = re.sub(rf'\s{RSID}="\d+"', "", html)
    html = re.sub(r"\s+", " ", html)
    return html[:limit]


def _schema_defs(model: type) -> dict[str, Any]:
    schema = model.model_json_schema()  # type: ignore[attr-defined]
    defs = schema.pop("$defs", {})
    defs[model.__name__] = schema
    return defs


def _tool(
    name: str, description: str, props: dict[str, Any], required: list[str], defs: dict | None = None
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": props, "required": required}
    if defs:
        schema["$defs"] = defs
    return {"name": name, "description": description, "input_schema": schema, "eager_input_streaming": True}


SELECT_PROPS = {
    "css": {"type": "string", "description": "CSS selector (use this or xpath)"},
    "xpath": {"type": "string", "description": "XPath selector"},
    "attr": {"type": "string", "description": "text (default), html, or an attribute name"},
    "within_css": {
        "type": "string",
        "description": "Optional CSS of item containers; selector is evaluated inside each",
    },
    "state": {
        "type": "integer",
        "description": "Page state index (0 = initial, others = after opening a tab)",
    },
}


class RuleAgent:
    def __init__(self, replay: bool = False, client: ClaudeClient | None = None) -> None:
        self.llm = client or ClaudeClient(replay=replay)

    # ------------------------------------------------------------------ tools (shared)
    def _query(self, docs: list[Doc], inp: dict[str, Any]) -> dict[str, Any]:
        doc = docs[min(int(inp.get("state") or 0), len(docs) - 1)]
        try:
            sel = Selector(css=inp.get("css"), xpath=inp.get("xpath"), attr=inp.get("attr") or "text")
        except ValidationError as exc:
            return {"error": str(exc)}
        if inp.get("within_css"):
            items = doc.root.css(inp["within_css"])
            vals = []
            for it in items[:12]:
                found = doc.select(sel, it)
                vals.append(read(found[0], sel.attr) if found else None)
            return {"items": len(items), "values_per_item": vals}
        found = doc.select(sel)
        return {
            "count": len(found),
            "values": [read(f, sel.attr) for f in found[:10]],
            "first_html": _strip_html(found[0].get() or "", 1500) if found else None,
        }

    def _get_html(self, docs: list[Doc], inp: dict[str, Any]) -> dict[str, Any]:
        doc = docs[min(int(inp.get("state") or 0), len(docs) - 1)]
        found = doc.root.css(inp.get("css") or "body")
        return {"count": len(found), "html": _strip_html(found[0].get() or "", 8000) if found else None}

    # ------------------------------------------------------------------ generation
    def generate_page(
        self,
        page_id: str,
        url: str,
        exp: Any,
        schema: BusinessSchema,
        entity_names: list[str],
        steps: list[Action],
        notes: GenerationNotes,
    ) -> tuple[PageRule | None, list[dict[str, Any]]]:
        docs = [s.doc for s in exp.states]
        defs = _schema_defs(PageRule)
        tools = [
            _tool(
                "inspect_regions",
                "Heuristic pre-analysis: candidate repeated regions, label/value pairs, "
                "pagination controls and page-type guess for every explored page state.",
                {},
                [],
            ),
            _tool(
                "query_selector",
                "Run a CSS/XPath selector on the captured DOM and return matches and values.",
                SELECT_PROPS,
                [],
            ),
            _tool(
                "get_html",
                "Return cleaned outerHTML of the first element matching a CSS selector.",
                {"css": {"type": "string"}, "state": {"type": "integer"}},
                ["css"],
            ),
            _tool(
                "preview_rules",
                "Dry-run a draft page rule on the captured DOM; returns per-field coverage, "
                "sample values and conversion errors.",
                {"page": {"$ref": "#/$defs/PageRule"}},
                ["page"],
                defs,
            ),
            _tool(
                "submit_rules",
                "Submit the final page rule (rulesmith/v1 PageRule).",
                {"page": {"$ref": "#/$defs/PageRule"}},
                ["page"],
                defs,
            ),
        ]
        state_actions = [
            {"state": i, "label": s.label, "actions": [a.model_dump(exclude_none=True) for a in s.actions]}
            for i, s in enumerate(exp.states)
        ]
        content: list[dict[str, Any]] = []
        shot = exp.capture.screenshot
        if shot and len(shot) < 3_500_000:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(shot).decode(),
                    },
                }
            )
        content.append(
            {
                "type": "text",
                "text": "\n\n".join(
                    [
                        f"Page URL: {url}\nTitle: {exp.capture.title}\nPage id to use: {page_id}",
                        "Business schema (extract these entities on this page: "
                        + ", ".join(entity_names)
                        + "):\n"
                        + schema.model_dump_json(indent=1, exclude_none=True),
                        "Setup steps that already ran before the capture (keep them first in `actions`):\n"
                        + json.dumps([a.model_dump(exclude_none=True) for a in steps], indent=1),
                        "Explored page states (an entity found in state N needs that state's actions):\n"
                        + json.dumps(state_actions, indent=1),
                        "Accessibility snapshot:\n" + (exp.capture.aria or "")[:8000],
                        "Rendered HTML (state 0, scripts/styles removed):\n" + _strip_html(docs[0].html),
                    ]
                ),
            }
        )
        messages: list[dict[str, Any]] = [{"role": "user", "content": content}]
        transcript: list[dict[str, Any]] = []
        for _turn in range(MAX_TURNS):
            msg = self.llm.create(system=SYSTEM, tools=tools, messages=messages)
            messages.append({"role": "assistant", "content": [b.to_dict() for b in msg.content]})
            uses = [b for b in msg.content if b.type == "tool_use"]
            if not uses:
                messages.append(
                    {"role": "user", "content": "Please test with preview_rules and call submit_rules."}
                )
                continue
            results = []
            for u in uses:
                inp = u.input if isinstance(u.input, dict) else {}
                transcript.append({"tool": u.name, "input": inp})
                out, final = self._run_gen_tool(u.name, inp, exp, docs)
                if final is not None:
                    notes.warnings.extend(final[1])
                    return final[0], transcript
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": u.id,
                        "content": json.dumps(out, default=str)[:20_000],
                        **({"is_error": True} if "error" in out else {}),
                    }
                )
            messages.append({"role": "user", "content": results})
        raise LLMError("agent did not submit rules within the turn limit")

    def _run_gen_tool(self, name: str, inp: dict[str, Any], exp: Any, docs: list[Doc]) -> tuple[dict, Any]:
        if name == "inspect_regions":
            return {"states": [a.summary() for a in exp.analyses]}, None
        if name == "query_selector":
            return self._query(docs, inp), None
        if name == "get_html":
            return self._get_html(docs, inp), None
        if name in {"preview_rules", "submit_rules"}:
            try:
                page = PageRule.model_validate(inp.get("page") or {})
            except ValidationError as exc:
                return {"error": f"invalid PageRule: {exc}"}, None
            preview = {e.name: self._preview_entity(docs, e) for e in page.entities}
            if name == "preview_rules":
                return {"preview": preview}, None
            warns = [
                f"{en}.{fn}: {v['error']}"
                for en, p in preview.items()
                for fn, v in p["fields"].items()
                if v.get("error")
            ]
            return {}, (page, warns)
        return {"error": f"unknown tool {name}"}, None

    @staticmethod
    def _preview_entity(docs: list[Doc], e: EntityRule) -> dict[str, Any]:
        best = None
        for d in docs:
            er = extract_entity([d], e)
            if best is None or len(er.records) > len(best.records):
                best = er
        assert best is not None
        fields = {}
        for f in e.fields:
            vals = [r.get(f.name) for r in best.records]
            errs = [h[f.name].error for h in best.hits if h[f.name].error]
            fields[f.name] = {
                "coverage": f"{sum(v is not None for v in vals)}/{len(vals)}",
                "sample": vals[:4],
                **({"error": errs[0]} if errs else {}),
            }
        return {"records": len(best.records), "fields": fields}

    # ------------------------------------------------------------------ repair
    def repair_field(
        self, entity: EntityRule, f: FieldRule, doc: Doc, diagnosis: str | None
    ) -> list[FieldRule]:
        defs = _schema_defs(FieldRule)
        tools = [
            _tool("query_selector", "Run a selector on the current DOM.", SELECT_PROPS, []),
            _tool(
                "get_html",
                "Cleaned outerHTML of the first match of a CSS selector.",
                {"css": {"type": "string"}},
                ["css"],
            ),
            _tool(
                "test_field",
                "Extract the candidate field from every item and report values/errors.",
                {"field": {"$ref": "#/$defs/FieldRule"}},
                ["field"],
                defs,
            ),
            _tool(
                "submit_field",
                "Submit the repaired field rule.",
                {"field": {"$ref": "#/$defs/FieldRule"}},
                ["field"],
                defs,
            ),
        ]
        scope = ""
        if entity.container:
            _, items = doc.select_any(entity.container.selectors)
            scope = "\n".join(_strip_html(i.get() or "", 3000) for i in items[:2])
        prompt = (
            f"Entity '{entity.name}' ({entity.kind}). Container selectors: "
            f"{[s.describe() for s in entity.container.selectors] if entity.container else 'none'}\n"
            f"Failing field (diagnosis: {diagnosis}):\n{f.model_dump_json(indent=1, exclude_none=True)}\n\n"
            + (f"First items:\n{scope}\n\n" if scope else "")
            + "Page HTML:\n"
            + _strip_html(doc.html, 40_000)
        )
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        for _ in range(10):
            msg = self.llm.create(system=REPAIR_SYSTEM, tools=tools, messages=messages, max_tokens=16_000)
            messages.append({"role": "assistant", "content": [b.to_dict() for b in msg.content]})
            uses = [b for b in msg.content if b.type == "tool_use"]
            if not uses:
                break
            results = []
            for u in uses:
                inp: dict[str, Any] = u.input if isinstance(u.input, dict) else {}
                if u.name in {"test_field", "submit_field"}:
                    try:
                        field_in = inp.get("field")
                        raw_field: dict[str, Any] = field_in if isinstance(field_in, dict) else {}
                        cand = FieldRule.model_validate({**raw_field, "name": f.name})
                    except ValidationError as exc:
                        results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": u.id,
                                "content": str(exc),
                                "is_error": True,
                            }
                        )
                        continue
                    if u.name == "submit_field":
                        return [cand]
                    trial = entity.model_copy(deep=True)
                    trial.fields = [cand if x.name == f.name else x for x in trial.fields]
                    out: dict[str, Any] = self._preview_entity([doc], trial)["fields"][f.name]
                elif u.name == "get_html":
                    out = self._get_html([doc], inp)
                else:
                    out = self._query([doc], inp)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": u.id,
                        "content": json.dumps(out, default=str)[:15_000],
                    }
                )
            messages.append({"role": "user", "content": results})
        return []

    # ------------------------------------------------------------------ LLM-read ground truth
    def read_ground_truth(
        self, capture_text: str, screenshot: bytes | None, schema: BusinessSchema, entities: list[str]
    ) -> dict[str, Any]:
        """Ask Claude to read the expected values off the page (used when no labelled fixture exists)."""
        props: dict[str, Any] = {}
        for e in schema.entities:
            if e.name not in entities:
                continue
            fprops = {f.name: {"type": [_json_type(f.type), "null"]} for f in e.fields}
            obj = {
                "type": "object",
                "properties": fprops,
                "required": list(fprops),
                "additionalProperties": False,
            }
            props[e.name] = obj if e.kind == "single" else {"type": "array", "items": obj}
        out_schema = {
            "type": "object",
            "properties": props,
            "required": list(props),
            "additionalProperties": False,
        }
        content: list[dict[str, Any]] = []
        if screenshot and len(screenshot) < 3_500_000:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(screenshot).decode(),
                    },
                }
            )
        content.append(
            {
                "type": "text",
                "text": "Read these entities exactly as shown on the page. Numbers as plain "
                "numbers (no currency symbols), dates as YYYY-MM-DD, booleans true/false, links as the href.\n"
                f"Schema:\n{schema.model_dump_json(exclude_none=True)}\n\nVisible page text:\n{capture_text[:60_000]}",
            }
        )
        msg = self.llm.create(
            messages=[{"role": "user", "content": content}],
            max_tokens=32_000,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": out_schema}},
        )
        text = next((b.text for b in msg.content if b.type == "text"), "{}")
        return json.loads(text)


def _json_type(t: str) -> str:
    return {"integer": "integer", "number": "number", "boolean": "boolean"}.get(t, "string")
