"""Evaluation harness: accuracy before / after self-repair on the bundled demo apps.

Scenarios
  generate   per app page: generate rules, score against the labelled fixture, self-repair, score again
  drift      the catalogue rules generated on shop v1 are run against the breaking v2 release:
             no repair, repair with labels, and repair without labels (profile-anchored)
"""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from rulesmith.browser import Browser
from rulesmith.config import load_apps, settings
from rulesmith.demo_server import serve_demo
from rulesmith.pipeline import generate, validate
from rulesmith.repair import repair
from rulesmith.scoring import build_profiles, score_run

Progress = Callable[[str], None]


@dataclass
class Row:
    scenario: str
    app: str
    page: str
    engine: str
    fields: int
    records: int
    before: float
    after: float
    repair_steps: int
    seconds: float
    notes: list[str] = field(default_factory=list)


def _demo_env(base: str) -> None:
    import os

    os.environ["RULESMITH_DEMO_URL"] = base


def run_eval(
    engine: str = "heuristic",
    out_dir: Path | None = None,
    examples_dir: Path | None = None,
    progress: Progress = print,
) -> dict[str, Any]:
    rows: list[Row] = []
    with serve_demo() as base:
        _demo_env(base)
        apps = load_apps()
        generated: dict[tuple[str, str], Any] = {}
        with Browser() as b:
            for app in apps.values():
                if app.name.endswith("-v2"):
                    continue
                for t in app.pages:
                    from rulesmith.schema import load_schema

                    progress(f"[generate] {app.name}/{t.id}")
                    t0 = time.time()
                    gt = app.ground_truth(t)
                    gen = generate(
                        app.name,
                        t.id,
                        app.url_for(t),
                        b,
                        load_schema(app.resolve(t.schema_path)),
                        t.steps,
                        engine,
                        t.explore.discover_tabs,
                        t.explore.follow_detail,
                        t.explore.max_pages,
                    )
                    val = validate(gen.ruleset, b, gt, update_profiles=True)
                    before = val.report.accuracy
                    rep = repair(gen.ruleset, b, gt, initial=val, use_llm=engine != "heuristic")
                    build_profiles(rep.validation.run, rep.ruleset)
                    after_report = rep.after
                    records = sum(
                        len(e.records)
                        for n, e in rep.validation.run.entities.items()
                        if n in {x.name for x in after_report.entities}
                    )
                    rows.append(
                        Row(
                            "generate",
                            app.name,
                            t.id,
                            gen.engine,
                            len(after_report.fields),
                            records,
                            before,
                            after_report.accuracy,
                            sum(s.accepted for s in rep.steps),
                            round(time.time() - t0, 1),
                            gen.notes.warnings[:5],
                        )
                    )
                    progress(f"    accuracy {before:.1%} -> {after_report.accuracy:.1%}")
                    if examples_dir:
                        examples_dir.mkdir(parents=True, exist_ok=True)
                        rs = rep.ruleset.model_copy(deep=True)
                        for p in rs.pages:
                            if p.url:
                                p.url = p.url.replace(base, "http://127.0.0.1:8640/demo")
                        (examples_dir / f"{app.name}.{t.id}.json").write_text(
                            rs.model_dump_json(indent=2, exclude_none=True)
                        )
                    generated[(app.name, t.id)] = rep.ruleset

            for v2 in [a for a in apps.values() if a.name.endswith("-v2")]:
                base_app = v2.name[: -len("-v2")]
                for t in v2.pages:
                    base_rules = generated.get((base_app, t.id))
                    if base_rules is None:
                        continue
                    url, gt = v2.url_for(t), v2.ground_truth(t)
                    for labelled in (True, False):
                        mode = "labels" if labelled else "no labels"
                        progress(
                            f"drift: {base_app}/{t.id} rules on the {v2.name} release, repair with {mode}"
                        )
                        t0 = time.time()
                        rs = copy.deepcopy(base_rules)
                        val = validate(rs, b, gt, url=url)
                        rep = repair(rs, b, gt if labelled else None, url=url, use_llm=engine != "heuristic")
                        # always score the outcome against the labels, whatever the repair could see
                        final = score_run(rep.validation.run, rep.ruleset, gt)
                        records = sum(
                            len(e.records)
                            for n, e in rep.validation.run.entities.items()
                            if n in {x.name for x in final.entities}
                        )
                        rows.append(
                            Row(
                                f"drift ({mode})",
                                v2.name,
                                t.id,
                                base_rules.generator.engine,
                                len(final.fields),
                                records,
                                val.report.accuracy,
                                final.accuracy,
                                sum(s.accepted for s in rep.steps),
                                round(time.time() - t0, 1),
                            )
                        )
                        progress(f"    accuracy {val.report.accuracy:.1%} -> {final.accuracy:.1%}")
                        if examples_dir and not labelled:
                            rr = rep.ruleset.model_copy(deep=True)
                            for p in rr.pages:
                                if p.url:
                                    p.url = p.url.replace(base, "http://127.0.0.1:8640/demo")
                            (examples_dir / f"{base_app}.{t.id}.repaired-for-v2.json").write_text(
                                rr.model_dump_json(indent=2, exclude_none=True)
                            )
    result = {
        "engine": engine,
        "model": settings().model if engine != "heuristic" else None,
        "rows": [asdict(r) for r in rows],
        "summary": {
            "generate_before": _mean([r.before for r in rows if r.scenario == "generate"]),
            "generate_after": _mean([r.after for r in rows if r.scenario == "generate"]),
            "drift_before": _mean([r.before for r in rows if r.scenario.startswith("drift")]),
            "drift_after": _mean([r.after for r in rows if r.scenario.startswith("drift")]),
        },
    }
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"results-{engine}.json").write_text(json.dumps(result, indent=2))
        (out_dir / f"results-{engine}.md").write_text(to_markdown(result))
    return result


def _mean(xs: list[float]) -> float:
    return round(sum(xs) / len(xs), 4) if xs else 0.0


def to_markdown(result: dict[str, Any]) -> str:
    lines = [
        "| Scenario | App / page | Engine | Fields | Records | Accuracy before repair | After self-repair | Repairs | Time |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in result["rows"]:
        lines.append(
            f"| {r['scenario']} | {r['app']} / {r['page']} | {r['engine']} | {r['fields']} | {r['records']} | "
            f"{r['before']:.1%} | **{r['after']:.1%}** | {r['repair_steps']} | {r['seconds']}s |"
        )
    return "\n".join(lines) + "\n"
