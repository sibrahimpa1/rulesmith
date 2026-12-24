"""End-to-end orchestration: explore -> understand -> generate -> validate (-> repair)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from rulesmith import __version__
from rulesmith.analyze.generator import GenerationNotes, PageState, build_page
from rulesmith.analyze.heuristic import PageAnalysis, analyze
from rulesmith.analyze.mapping import EntityMatch, infer_schema, map_schema
from rulesmith.browser import Browser, Capture
from rulesmith.config import settings
from rulesmith.dom import Doc
from rulesmith.engine import RunResult, extract_entity, run_ruleset
from rulesmith.rules.models import Action, DetailRelation, Generator, PageRule, RuleSet
from rulesmith.schema import BusinessSchema, snake
from rulesmith.scoring import ScoreReport, build_profiles, score_run

log = logging.getLogger(__name__)
Progress = Callable[[str], None]


def _noop(_: str) -> None:
    pass


@dataclass
class Exploration:
    url: str
    states: list[PageState]
    capture: Capture
    analyses: list[PageAnalysis]

    def summary(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "states": [s.label for s in self.states],
            "page_type": self.analyses[0].page_type,
            "analysis": self.analyses[0].summary(),
            "extra_states": [a.summary() for a in self.analyses[1:]],
        }


@dataclass
class GenerationResult:
    ruleset: RuleSet
    schema: BusinessSchema
    exploration: Exploration
    notes: GenerationNotes
    engine: str
    llm_transcript: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Validation:
    run: RunResult
    report: ScoreReport

    def highlights(self, page_id: str | None = None) -> list[dict[str, Any]]:
        """Bounding boxes of extracted elements on the first page's screenshot."""
        page_id = page_id or next(iter(self.run.captures), "")
        cap = self.run.captures.get(page_id)
        if not cap:
            return []
        out = []
        start_doc_url = cap.url
        for name, er in self.run.entities.items():
            if er.page_id and er.page_id != page_id:
                continue  # element ids are per captured page
            for i, hits in enumerate(er.hits):
                for fname, h in hits.items():
                    if h.rsid and h.rsid in cap.boxes and (er.kind == "single" or i < 40):
                        out.append(
                            {
                                "entity": name,
                                "field": fname,
                                "item": i,
                                "box": cap.boxes[h.rsid],
                                "ok": h.value is not None,
                                "value": h.value
                                if h.value is None or isinstance(h.value, (int, float, bool))
                                else str(h.value)[:60],
                            }
                        )
            for i, rs in enumerate(er.item_rsids):
                if rs and rs in cap.boxes and i < 40:
                    out.append(
                        {
                            "entity": name,
                            "field": None,
                            "item": i,
                            "box": cap.boxes[rs],
                            "ok": True,
                            "value": None,
                        }
                    )
        del start_doc_url
        return out


def explore(
    browser: Browser, url: str, steps: list[Action], discover_tabs: bool = True, progress: Progress = _noop
) -> Exploration:
    progress(f"opening {url}")
    page = browser.open(url, steps, [])
    try:
        cap = browser.capture(page, screenshot=True, aria=True)
        doc = Doc(cap.html, cap.url)
        states = [PageState([], doc, analyze(doc, cap.title), "initial")]
        progress(f"page type: {states[0].analysis.page_type}; {len(states[0].analysis.regions)} regions")
        if discover_tabs:
            for action, tcap in browser.discover_tabs(page):
                tdoc = Doc(tcap.html, tcap.url)
                states.append(PageState([action], tdoc, analyze(tdoc, tcap.title), tcap.state))
                progress(f"explored {tcap.state}")
    finally:
        page.context.close()
    return Exploration(url=url, states=states, capture=cap, analyses=[s.analysis for s in states])


def start_entities(schema: BusinessSchema) -> list[str]:
    detail_targets = {e.detail.entity for e in schema.entities if e.detail}
    return [e.name for e in schema.entities if e.name not in detail_targets] or [schema.entities[0].name]


def heuristic_page(
    page_id: str,
    url: str,
    exp: Exploration,
    schema: BusinessSchema,
    entity_names: list[str],
    steps: list[Action],
    notes: GenerationNotes,
    profiles: dict[str, dict[str, dict]] | None = None,
) -> tuple[PageRule | None, list[EntityMatch]]:
    matches = map_schema(schema, exp.analyses, profiles=profiles, only=entity_names)
    page = build_page(page_id, url, exp.states, matches, schema.entities, steps, notes)
    return page, matches


def safe_agent_actions(actions: list[Action], steps: list[Action], notes: GenerationNotes) -> list[Action]:
    """The model reads untrusted page text, so of the browser steps it proposes only clicks, scrolls and
    waits are kept. Navigation and typing come from the app config alone."""
    out = []
    for a in actions:
        if a in steps:
            continue
        if a.type in {"click", "scroll", "wait"} and "${" not in (a.value or ""):
            out.append(a)
        else:
            notes.warnings.append(f"dropped a '{a.type}' step proposed by the model")
    return out


def generate(
    app: str,
    name: str,
    url: str,
    browser: Browser,
    schema: BusinessSchema | None = None,
    steps: list[Action] | None = None,
    engine: str | None = None,
    discover_tabs: bool = True,
    follow_detail: bool = True,
    max_pages: int = 10,
    progress: Progress = _noop,
) -> GenerationResult:
    steps = steps or []
    engine = engine or settings().engine
    exp = explore(browser, url, steps, discover_tabs, progress)
    if schema is None:
        schema = infer_schema(exp.analyses[0], snake(name))
        progress(f"no schema given: inferred {len(schema.entities)} entities (needs approval)")
    notes = GenerationNotes()
    transcript: list[dict[str, Any]] = []
    names = start_entities(schema)
    page_id = snake(name)
    page: PageRule | None = None
    model_name = "heuristic"
    if engine in {"claude", "replay"}:
        from rulesmith.llm.agent import RuleAgent
        from rulesmith.llm.client import LLMError

        progress(f"asking {settings().model} to analyse the page ({engine})")
        try:
            page, transcript = RuleAgent(replay=engine == "replay").generate_page(
                page_id, url, exp, schema, names, steps, notes
            )
            model_name = settings().model
            if page is not None:
                page.url = url
                page.actions = steps + safe_agent_actions(page.actions, steps, notes)
        except LLMError as exc:
            notes.warnings.append(f"Claude engine unavailable ({exc}); used the heuristic engine")
            progress(f"Claude engine failed: {exc}; falling back to heuristics")
            page = None
    if page is None:
        page, _ = heuristic_page(page_id, url, exp, schema, names, steps, notes)
        model_name = "heuristic"
    if page is None:
        raise RuntimeError(
            "could not generate rules: no schema entity was found on the page; " + "; ".join(notes.warnings)
        )
    for e in page.entities:
        if e.pagination:
            e.pagination.max_pages = max_pages
    pages = [page]

    # list -> detail relation: open the first item's link and generate rules for the linked page
    for e in list(page.entities):
        sent = schema.entity(e.name)
        if not (follow_detail and sent.detail and sent.detail.link_field in {f.name for f in e.fields}):
            continue
        state = exp.states[0]
        res = extract_entity([state.doc], e)
        link = next(
            (r.get(sent.detail.link_field) for r in res.records if r.get(sent.detail.link_field)), None
        )
        if not link:
            notes.warnings.append(f"detail relation: no link found in field '{sent.detail.link_field}'")
            continue
        progress(f"following detail link {link}")
        dexp = explore(browser, str(link), [], False, progress)
        dpage, _ = heuristic_page(
            snake(sent.detail.entity), "", dexp, schema, [sent.detail.entity], [], notes
        )
        if dpage is None:
            continue
        dpage.url = None
        pages.append(dpage)
        e.detail = DetailRelation(link_field=sent.detail.link_field, page=dpage.id)

    rs = RuleSet(
        app=app,
        name=name,
        description=schema.description,
        generator=Generator(engine=model_name, rulesmith=__version__, notes=notes.warnings[:20]),
        start_page=page.id,
        pages=pages,
    )
    return GenerationResult(
        ruleset=rs, schema=schema, exploration=exp, notes=notes, engine=model_name, llm_transcript=transcript
    )


def validate(
    ruleset: RuleSet,
    browser: Browser,
    ground_truth: dict[str, Any] | None = None,
    url: str | None = None,
    threshold: float = 0.95,
    max_detail: int = 3,
    update_profiles: bool = False,
) -> Validation:
    run = run_ruleset(ruleset, browser, url=url, max_detail=max_detail)
    report = score_run(run, ruleset, ground_truth, threshold)
    for _page, e in ruleset.entities():
        for fs in report.entities:
            if fs.name != e.name:
                continue
            for f in fs.fields:
                e.field(f.field).confidence = f.confidence
    if update_profiles:
        build_profiles(run, ruleset)
    return Validation(run=run, report=report)


def host_of(url: str) -> str:
    return urlparse(url).netloc or "local"
