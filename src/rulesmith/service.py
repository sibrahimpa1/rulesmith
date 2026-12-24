"""High-level operations shared by the CLI and the HTTP API. Everything lands in the registry."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from rulesmith.browser import Browser, origin_of
from rulesmith.config import AppConfig, PageTarget, env_names, env_scope, load_apps, settings
from rulesmith.demo_server import port_open, serve_demo
from rulesmith.dom import Doc, text_of
from rulesmith.guard import Budget
from rulesmith.maintain import detect_drift, ruleset_diff, semantic_changes
from rulesmith.pipeline import GenerationResult, Validation, generate, validate
from rulesmith.registry import Registry
from rulesmith.repair import repair
from rulesmith.rules.models import Action, RuleSet
from rulesmith.schema import BusinessSchema, load_schema
from rulesmith.scoring import build_profiles

log = logging.getLogger(__name__)
Progress = Callable[[str], None]


class UserError(ValueError):
    """A problem the caller can fix; its message is shown as is."""


def registry() -> Registry:
    return Registry(settings().home / "registry")


@contextlib.contextmanager
def ensure_demo(*urls: str | None) -> Iterator[None]:
    """Start the bundled demo apps when a target points at them and nothing is listening."""
    demo = urlparse(settings().demo_url)
    needs = any(u and urlparse(u).netloc == demo.netloc for u in urls)
    if needs and demo.port and demo.hostname in {"127.0.0.1", "localhost"} and not port_open(demo.port):
        with serve_demo(demo.port):
            yield
    else:
        yield


def browser_for(app: str, target: Target | None = None, max_pages: int = 200) -> Browser:
    """A browser that may type only this app's own login variables, on this app's own site."""
    scope = env_scope(app)
    if target:
        for name in env_names(target.steps):
            scope.setdefault(name, {origin_of(target.url)})
    return Browser(budget=Budget(max_pages=max_pages), env_scope=scope)


@dataclass
class Target:
    app: str
    name: str
    url: str
    schema: BusinessSchema | None
    steps: list[Action]
    ground_truth: dict[str, Any] | None
    discover_tabs: bool = True
    follow_detail: bool = True
    max_pages: int = 10


def target_from_config(app_name: str, page_id: str) -> Target:
    apps = load_apps()
    if app_name not in apps:
        raise UserError(f"unknown app '{app_name}' (configured: {', '.join(apps)})")
    app: AppConfig = apps[app_name]
    t: PageTarget = app.page(page_id)
    return Target(
        app=app.name,
        name=t.id,
        url=app.url_for(t),
        schema=load_schema(app.resolve(t.schema_path)),
        steps=t.steps,
        ground_truth=app.ground_truth(t),
        discover_tabs=t.explore.discover_tabs,
        follow_detail=t.explore.follow_detail,
        max_pages=t.explore.max_pages,
    )


def config_for(app: str, name: str) -> Target | None:
    try:
        return target_from_config(app, name)
    except (KeyError, UserError):
        return None


def _report(gen: GenerationResult | None, val: Validation, rep: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "validation": val.report.to_json(),
        "highlights": val.highlights(),
        "screenshot_size": list(next(iter(val.run.captures.values())).size) if val.run.captures else None,
        "data": {k: (v[:30] if isinstance(v, list) else v) for k, v in val.run.data().items()},
        "errors": val.run.errors,
        "seconds": val.run.seconds,
    }
    if gen:
        out["generation"] = {
            "engine": gen.engine,
            "page_type": gen.exploration.analyses[0].page_type,
            "matches": gen.notes.matches,
            "warnings": gen.notes.warnings,
            "schema": gen.schema.model_dump(exclude_none=True),
            "exploration": gen.exploration.summary(),
            "llm_tool_calls": len(gen.llm_transcript),
        }
    if rep is not None:
        out["repair"] = rep.to_json()
    return out


def _screenshot(val: Validation) -> bytes | None:
    cap = next(iter(val.run.captures.values()), None)
    return cap.screenshot if cap else None


def do_generate(
    t: Target,
    engine: str | None = None,
    auto_repair: bool = True,
    approve: bool = True,
    progress: Progress = lambda _: None,
    op_id: str | None = None,
) -> dict[str, Any]:
    with ensure_demo(t.url), browser_for(t.app, t) as b:
        gen = generate(
            t.app,
            t.name,
            t.url,
            b,
            t.schema,
            t.steps,
            engine,
            t.discover_tabs,
            t.follow_detail,
            t.max_pages,
            progress,
        )
        if gen.schema.inferred and not approve:
            return {
                "status": "needs_approval",
                "schema": gen.schema.to_yaml(),
                "exploration": gen.exploration.summary(),
            }
        progress("validating generated rules")
        val = validate(gen.ruleset, b, t.ground_truth, update_profiles=True)
        progress(f"accuracy before repair: {val.report.accuracy:.1%} ({val.report.mode})")
        rs, rep = gen.ruleset, None
        if auto_repair and not val.report.passed:
            rep = repair(
                rs, b, t.ground_truth, progress=progress, initial=val, use_llm=gen.engine != "heuristic"
            )
            rs, val = rep.ruleset, rep.validation
            build_profiles(val.run, rs)
            progress(f"accuracy after repair: {val.report.accuracy:.1%}")
        saved = registry().save(rs, _report(gen, val, rep), _screenshot(val), note="generated", op_id=op_id)
    return {"status": "ok", "ruleset": saved, "report": val.report, "repair": rep, "version": saved.version}


def do_validate(
    app: str,
    name: str,
    version: int | None = None,
    url: str | None = None,
    truth: str = "auto",
    progress: Progress = lambda _: None,
) -> dict[str, Any]:
    reg = registry()
    rs = reg.load(app, name, version)
    cfg = config_for(app, name)
    gt = cfg.ground_truth if cfg and truth in {"auto", "labelled"} else None
    with ensure_demo(url or rs.page(rs.start_page).url), browser_for(app) as b:
        if truth == "llm":
            gt = _llm_truth(rs, b, cfg, url)
        val = validate(rs, b, gt, url)
    return {"ruleset": rs, "report": val.report, "validation": val, "data": val.run.data()}


def _llm_truth(rs: RuleSet, b: Browser, cfg: Target | None, url: str | None) -> dict[str, Any]:
    from rulesmith.llm.agent import RuleAgent

    if not cfg or not cfg.schema:
        raise ValueError("LLM-read ground truth needs the app's business schema")
    from rulesmith.engine import run_page

    caps, _ = run_page(b, rs.page(rs.start_page), url or rs.page(rs.start_page).url or "", screenshot=True)
    text = "\n\n--- next page ---\n\n".join(text_of(Doc(c.html).root.root) for c in caps)
    names = [e.name for e in rs.page(rs.start_page).entities]
    return RuleAgent().read_ground_truth(text, caps[0].screenshot, cfg.schema, names)


def do_repair(
    app: str,
    name: str,
    url: str | None = None,
    labelled: bool = True,
    use_llm: bool | None = None,
    progress: Progress = lambda _: None,
    op_id: str | None = None,
) -> dict[str, Any]:
    reg = registry()
    rs = reg.load(app, name)
    cfg = config_for(app, name)
    gt = cfg.ground_truth if (cfg and labelled) else None
    llm = settings().engine == "claude" if use_llm is None else use_llm
    with ensure_demo(url or rs.page(rs.start_page).url), browser_for(app) as b:
        rep = repair(rs, b, gt, url=url, progress=progress, use_llm=llm)
        improved = rep.after.accuracy > rep.before.accuracy
        saved = rs
        if improved:
            build_profiles(rep.validation.run, rep.ruleset)
            saved = reg.save(
                rep.ruleset,
                _report(None, rep.validation, rep),
                _screenshot(rep.validation),
                note=f"repair of v{rs.version}",
                parent=rs.version,
                op_id=op_id,
            )
    return {
        "before": rep.before,
        "after": rep.after,
        "repair": rep,
        "ruleset": saved,
        "saved": improved,
        "diff": ruleset_diff(rs, saved) if improved else "",
        "changes": semantic_changes(rs, saved) if improved else [],
    }


def do_drift(
    app: str,
    name: str,
    url: str | None = None,
    auto_repair: bool = True,
    labelled: bool = False,
    progress: Progress = lambda _: None,
    op_id: str | None = None,
) -> dict[str, Any]:
    """Check the live page against the active rules; propose (not activate) a repaired version."""
    reg = registry()
    rs = reg.load(app, name)
    cfg = config_for(app, name)
    gt = cfg.ground_truth if (cfg and labelled) else None
    with ensure_demo(url or rs.page(rs.start_page).url), browser_for(app) as b:
        val = validate(rs, b, gt, url)
        drift = detect_drift(rs, val.run, val.report)
        progress(f"drift: {drift.severity}")
        out: dict[str, Any] = {"drift": drift, "report": val.report, "proposal": None}
        if drift.drifted and auto_repair:
            rep = repair(
                rs, b, gt, url=url, progress=progress, initial=val, use_llm=settings().engine == "claude"
            )
            build_profiles(rep.validation.run, rep.ruleset)
            new = rep.ruleset
            if url:
                new.page(new.start_page).url = url
            proposal = reg.save(
                new,
                {**_report(None, rep.validation, rep), "drift": drift.to_json()},
                _screenshot(rep.validation),
                status="proposed",
                note=f"drift repair of v{rs.version}",
                parent=rs.version,
                op_id=op_id,
            )
            out.update(
                proposal=proposal,
                repair=rep,
                diff=ruleset_diff(rs, proposal),
                changes=semantic_changes(rs, proposal),
            )
    return out


def schema_from_file(path: str | Path | None) -> BusinessSchema | None:
    return load_schema(path) if path else None
