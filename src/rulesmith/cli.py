"""rulesmith command line."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.syntax import Syntax
from rich.table import Table

from rulesmith import __version__, service
from rulesmith.config import DEFAULT_PORT, PROJECT_ROOT, load_apps, settings
from rulesmith.rules.models import Action, ruleset_json_schema
from rulesmith.schema import load_schema
from rulesmith.scoring import ScoreReport

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="AI agent that generates, validates and self-repairs web scraping rules.",
)
registry_app = typer.Typer(no_args_is_help=True, help="Inspect and manage the rules registry.")
demo_app = typer.Typer(no_args_is_help=True, help="Bundled demo target apps.")
schema_app = typer.Typer(no_args_is_help=True, help="Rule-format JSON Schema.")
app.add_typer(registry_app, name="registry")
app.add_typer(demo_app, name="demo")
app.add_typer(schema_app, name="schema")
console = Console()


def _progress(msg: str) -> None:
    console.print(f"› {msg}", markup=False, highlight=False)


def describe_change(c: dict) -> str:
    where = ".".join(x for x in (c.get("entity"), c.get("field")) if x) or c.get("page", "")
    if "old" in c:
        return f"{c['kind']} {where}: {c['old']} -> {c['new']}"
    return f"{c['kind']} {where}"


def _score_table(report: ScoreReport, title: str) -> Table:
    t = Table(title=f"{title} — {report.mode} accuracy {report.accuracy:.1%}", show_lines=False)
    for col in ("entity", "field", "accuracy", "coverage", "type ok", "fallback", "confidence", "diagnosis"):
        t.add_column(col, justify="right" if col not in {"entity", "field", "diagnosis"} else "left")
    for f in report.fields:
        acc = "—" if f.accuracy is None else f"{f.accuracy:.0%}"
        color = "green" if f.quality >= report.threshold else "red"
        t.add_row(
            f.entity,
            f.field,
            f"[{color}]{acc}[/{color}]",
            f"{f.coverage:.0%}",
            f"{f.type_validity:.0%}",
            f"{f.fallback_rate:.0%}",
            f"{f.confidence:.2f}",
            f.diagnosis or "",
        )
    return t


@app.callback()
def main(verbose: Annotated[bool, typer.Option("-v", "--verbose")] = False) -> None:
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )


@app.command()
def version() -> None:
    """Print the version and the engine that would be used."""
    s = settings()
    console.print(
        f"rulesmith {__version__} · engine={s.engine} (RULESMITH_LLM={s.llm}) · model={s.model} · home={s.home}"
    )


@app.command()
def apps() -> None:
    """List configured apps and their pages."""
    t = Table("app", "page", "url", "schema", "labels")
    for a in load_apps().values():
        for p in a.pages:
            t.add_row(a.name, p.id, a.url_for(p), p.schema_path, "yes" if p.ground_truth else "no")
    console.print(t)


@app.command()
def generate(
    url: Annotated[str | None, typer.Argument(help="Page URL (omit when using --app/--page)")] = None,
    schema: Annotated[
        Path | None, typer.Option(help="Business schema (YAML/JSON). Omit to infer one.")
    ] = None,
    app_name: Annotated[
        str | None, typer.Option("--app", help="App name (config in apps/ or a new name)")
    ] = None,
    page: Annotated[
        str | None, typer.Option(help="Page id inside the app config / name for the rules")
    ] = None,
    engine: Annotated[str | None, typer.Option(help="claude | heuristic | replay (default: auto)")] = None,
    truth: Annotated[Path | None, typer.Option(help="Labelled ground-truth JSON for scoring")] = None,
    steps: Annotated[Path | None, typer.Option(help="YAML/JSON list of setup actions (login etc.)")] = None,
    repair: Annotated[bool, typer.Option(help="Self-repair failing fields after validation")] = True,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Approve an inferred schema without asking")
    ] = False,
) -> None:
    """Explore a page, generate rules, validate them and self-repair. Saves a new registry version."""
    if app_name and page and not url:
        t = service.target_from_config(app_name, page)
    else:
        if not url:
            raise typer.BadParameter("give a URL, or --app and --page of a configured app")
        import yaml

        from rulesmith.pipeline import host_of

        step_list = [Action.model_validate(x) for x in yaml.safe_load(steps.read_text())] if steps else []
        t = service.Target(
            app=app_name or host_of(url),
            name=page or "page",
            url=url,
            schema=load_schema(schema) if schema else None,
            steps=step_list,
            ground_truth=json.loads(truth.read_text()) if truth else None,
        )
    if truth:
        t.ground_truth = json.loads(truth.read_text())
    res = service.do_generate(t, engine, auto_repair=repair, approve=yes, progress=_progress)
    if res["status"] == "needs_approval":
        console.print("[yellow]No schema was given. Inferred business schema:[/yellow]")
        console.print(Syntax(res["schema"], "yaml"))
        if not typer.confirm("Use this schema?"):
            out = PROJECT_ROOT / "schemas" / f"inferred-{t.app}-{t.name}.yaml"
            out.write_text(res["schema"])
            console.print(f"Saved to {out}; edit it and run again with --schema {out}")
            raise typer.Exit(1)
        res = service.do_generate(t, engine, auto_repair=repair, approve=True, progress=_progress)
    console.print(_score_table(res["report"], f"{t.app}/{t.name} v{res['version']}"))
    if res["repair"] is not None:
        console.print(
            f"self-repair: {res['repair'].before.accuracy:.1%} → {res['repair'].after.accuracy:.1%} "
            f"in {res['repair'].iterations} iteration(s)"
        )
    console.print(
        f"[green]saved[/green] {t.app}/{t.name} v{res['version']} (engine: {res['ruleset'].generator.engine})"
    )


@app.command()
def validate(
    app_name: Annotated[str, typer.Argument(metavar="APP")],
    page: Annotated[str, typer.Argument()],
    url: Annotated[str | None, typer.Option(help="Run against another URL (e.g. a new release)")] = None,
    version: Annotated[int | None, typer.Option()] = None,
    truth: Annotated[str, typer.Option(help="auto | labelled | llm | none")] = "auto",
    show_data: Annotated[bool, typer.Option("--data", help="Print extracted records")] = False,
) -> None:
    """Run registered rules with the reference extractor and score them per field."""
    res = service.do_validate(app_name, page, version, url, truth, _progress)
    console.print(_score_table(res["report"], f"{app_name}/{page} v{res['ruleset'].version}"))
    if res["validation"].run.errors:
        console.print(f"[yellow]page errors:[/yellow] {res['validation'].run.errors}")
    if show_data:
        console.print_json(json.dumps(res["data"], default=str)[:20000])


@app.command()
def repair(
    app_name: Annotated[str, typer.Argument(metavar="APP")],
    page: Annotated[str, typer.Argument()],
    url: Annotated[str | None, typer.Option()] = None,
    labels: Annotated[bool, typer.Option(help="Use the labelled fixture if the app config has one")] = True,
) -> None:
    """Diagnose failing fields and repair them (saves a new version when accuracy improves)."""
    res = service.do_repair(app_name, page, url, labels, progress=_progress)
    console.print(_score_table(res["after"], f"{app_name}/{page} after repair"))
    console.print(f"accuracy {res['before'].accuracy:.1%} → {res['after'].accuracy:.1%}")
    if res["saved"]:
        console.print(f"[green]saved[/green] v{res['ruleset'].version}")
        console.print(Syntax(res["diff"] or "(no changes)", "diff"))


@app.command()
def drift(
    app_name: Annotated[str, typer.Argument(metavar="APP")],
    page: Annotated[str, typer.Argument()],
    url: Annotated[
        str | None, typer.Option(help="URL of the changed page (default: the rules' start URL)")
    ] = None,
    fix: Annotated[
        bool, typer.Option("--repair/--no-repair", help="Propose repaired rules when drift is found")
    ] = True,
    labels: Annotated[bool, typer.Option(help="Allow the repair to use labelled fixtures")] = False,
) -> None:
    """Detect drift on the live page and propose a rule update with a diff."""
    res = service.do_drift(app_name, page, url, fix, labels, _progress)
    d = res["drift"]
    color = {"none": "green", "low": "yellow", "high": "red"}[d.severity]
    console.print(f"drift: [{color}]{d.severity}[/{color}]")
    for name, sigs in d.entity_signals.items():
        console.print(f"  [bold]{name}[/bold]: {'; '.join(sigs)}")
    for f in d.fields:
        console.print(f"  {f.entity}.{f.field} ({f.severity}): {'; '.join(f.signals)}", markup=False)
    if res.get("proposal"):
        p = res["proposal"]
        console.print(
            f"\nproposed {p.app}/{p.name} v{p.version}: consistency score "
            f"{res['repair'].before.accuracy:.1%} → {res['repair'].after.accuracy:.1%}"
        )
        for c in res["changes"]:
            console.print(f"  • {describe_change(c)}", markup=False)
        console.print(Syntax(res["diff"], "diff"))
        console.print(f"accept with: rulesmith registry promote {p.app} {p.name} {p.version}")


@app.command("run")
def run_cmd(app_name: Annotated[str, typer.Argument(metavar="APP")], page: str) -> None:
    """Visit a page, check the data and publish or hold it. Exit code 2 when it was held."""
    import uuid

    from rulesmith.monitor import run_site
    from rulesmith.store import Store

    store = Store(service.settings().home / "rulesmith.db")
    rid = uuid.uuid4().hex[:12]
    res = run_site(store, app_name, page, rid, _progress)
    for f in (store.run(rid) or {}).get("findings", []):
        console.print(f"  {f['level']:4} {f['field'] or f['entity']}: {f['text']}")
    if res["status"] == "fail":
        raise typer.Exit(2)


@app.command(name="export")
def export_cmd(
    app_name: Annotated[str, typer.Argument(metavar="APP")],
    page: Annotated[str, typer.Argument()],
    adapter: Annotated[str, typer.Option(help="native | crawl4ai | scrapy | <plugin>")] = "native",
    version: Annotated[int | None, typer.Option()] = None,
    out: Annotated[Path | None, typer.Option("-o", "--out")] = None,
) -> None:
    """Export rules through an output adapter."""
    from rulesmith.adapters import get_adapter

    rs = service.registry().load(app_name, page, version)
    text = get_adapter(adapter).export(rs)
    if out:
        out.write_text(text)
        console.print(f"wrote {out}")
    else:
        print(text)


@app.command(name="eval")
def eval_cmd(
    engine: Annotated[str, typer.Option(help="heuristic | claude | replay")] = "heuristic",
    out: Annotated[Path, typer.Option()] = PROJECT_ROOT / "eval",
    examples: Annotated[bool, typer.Option(help="Write final rules to examples/rules/")] = True,
) -> None:
    """Accuracy before/after self-repair on every bundled demo app, plus the breaking-change scenario."""
    from rulesmith.evaluation import run_eval, to_markdown

    res = run_eval(engine, out, PROJECT_ROOT / "examples" / "rules" if examples else None, progress=_progress)
    console.print(to_markdown(res))
    console.print(f"results written to {out}")


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = DEFAULT_PORT,
) -> None:
    """Run the HTTP API + web UI (the demo apps are served under /demo)."""
    import os

    import uvicorn

    from rulesmith import demo_seed
    from rulesmith.auth import tokens

    if host not in {"127.0.0.1", "localhost", "::1"} and not tokens():
        console.print(
            f"Set RULESMITH_TOKEN before listening on {host}: without it anyone could use this server."
        )
        raise typer.Exit(2)
    os.environ.setdefault("RULESMITH_DEMO_URL", f"http://127.0.0.1:{port}/demo")
    if demo_seed.install():
        console.print("Loaded the demo history. RULESMITH_SEED=0 starts empty.")
    uvicorn.run(
        "rulesmith.api:create_app",
        factory=True,
        host=host,
        port=port,
        log_level="info",
        timeout_graceful_shutdown=10,
    )


@demo_app.command("serve")
def demo_serve(port: Annotated[int, typer.Option()] = DEFAULT_PORT) -> None:
    """Serve only the demo target apps on http://127.0.0.1:PORT/demo/."""
    import uvicorn

    from rulesmith.demo_server import demo_app as make

    console.print(f"demo apps on http://127.0.0.1:{port}/demo/")
    uvicorn.run(make(), host="127.0.0.1", port=port, log_level="warning")


@registry_app.command("list")
def registry_list() -> None:
    t = Table("app", "rules", "active", "versions", "latest accuracy", "engine")
    for idx in service.registry().entries():
        latest = idx["versions"][-1]
        acc = latest.get("accuracy")
        t.add_row(
            idx["app"],
            idx["name"],
            str(idx.get("active")),
            ", ".join(f"v{v['version']}({v['status'][0]})" for v in idx["versions"][-6:]),
            "—" if acc is None else f"{acc:.1%}",
            latest.get("engine") or "",
        )
    console.print(t)


@registry_app.command("show")
def registry_show(
    app_name: Annotated[str, typer.Argument(metavar="APP")],
    page: str,
    version: Annotated[int | None, typer.Option()] = None,
) -> None:
    rs = service.registry().load(app_name, page, version)
    console.print(Syntax(rs.model_dump_json(indent=2, exclude_none=True), "json"))


@registry_app.command("promote")
def registry_promote(
    app_name: Annotated[str, typer.Argument(metavar="APP")], page: str, version: int
) -> None:
    from rulesmith import monitor
    from rulesmith.registry import VersionConflict
    from rulesmith.store import Store

    try:
        monitor.activate(
            Store(service.settings().home / "rulesmith.db"), app_name, page, version, "command line"
        )
    except (VersionConflict, FileNotFoundError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"[green]{app_name}/{page} v{version} is now active[/green]")


@schema_app.command("export")
def schema_export(
    out: Annotated[Path, typer.Option("-o", "--out")] = PROJECT_ROOT / "schemas" / "ruleset.v1.json",
) -> None:
    """Write the JSON Schema of the rulesmith/v1 rule format."""
    out.write_text(json.dumps(ruleset_json_schema(), indent=2) + "\n")
    console.print(f"wrote {out}")


if __name__ == "__main__":
    app()
