"""HTTP routes for monitored pages: runs, held data, captures, the rule workbench, releases and schedules."""

from __future__ import annotations

import csv
import io
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, HTTPException, Path
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from rulesmith import history, monitor, service, workbench
from rulesmith.config import load_apps
from rulesmith.maintain import ruleset_diff, semantic_changes
from rulesmith.rules.models import RuleSet
from rulesmith.snapshots import Snapshot
from rulesmith.store import Store
from rulesmith.workbench import Edit

Name = Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
RunId = Annotated[str, Path(pattern=r"^[A-Za-z0-9-]{1,40}$")]
ACTOR = "editor"


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    run: str = Field(pattern=r"^[A-Za-z0-9-]{1,40}$")
    edits: list[Edit] = Field(default_factory=list, max_length=60)


class Pick(Draft):
    entity: str = Field(max_length=100)
    field: str = Field(max_length=100)
    page: int = Field(0, ge=0, le=500)
    element: str = Field(pattern=r"^\d{1,9}$")


class Harden(Draft):
    entity: str = Field(max_length=100)
    field: str = Field(max_length=100)


class SaveDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    edits: list[Edit] = Field(min_length=1, max_length=60)
    note: str | None = Field(None, max_length=200)


class ReleaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    needed: int | None = Field(None, ge=1, le=20)


class ActivateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    expected: int | None = None


class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    every_minutes: int | None = Field(None, ge=15, le=60 * 24 * 30)
    max_pages: int = Field(30, ge=1, le=500)
    canary_runs: int = Field(3, ge=1, le=20)


def light(run: dict[str, Any]) -> dict[str, Any]:
    """A run without its records, for lists. `numbers` feeds the small chart."""
    keys = (
        "id",
        "version",
        "at",
        "status",
        "accepted",
        "records",
        "seconds",
        "notes",
        "captured",
        "findings",
    )
    numbers = {
        f"{e}.{f}": m["median"]
        for e, em in (run["metrics"] or {}).items()
        for f, m in em["fields"].items()
        if "median" in m
    }
    canary, filled = run["canary"], run["filled"]
    return {
        **{k: run[k] for k in keys},
        "numbers": numbers,
        "canary": {k: canary[k] for k in ("version", "result", "reasons")} if canary else None,
        "filled": {k: filled[k] for k in ("version", "at", "records", "partial", "reason")}
        if filled
        else None,
    }


def csv_cell(v: Any) -> Any:
    """Spreadsheets run text that starts like a formula, so such text gets a leading apostrophe."""
    if (isinstance(v, str) and v.lstrip()[:1] in {"=", "+", "-", "@"}) or (
        isinstance(v, str) and v[:1] in {"\t", "\r"}
    ):
        return "'" + v
    return v


def to_csv(records: list[dict[str, Any]], fields: list[str]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([csv_cell(f) for f in fields])
    for r in records:
        w.writerow(["" if r.get(f) is None else csv_cell(r.get(f)) for f in fields])
    return buf.getvalue()


def csv_file(records: list[dict[str, Any]], name: str) -> Response:
    fields = list(dict.fromkeys(k for x in records for k in x))
    return Response(
        to_csv(records, fields),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def pages_router(store: Store) -> APIRouter:
    r = APIRouter(prefix="/api/pages")

    def rules(app: str, page: str, version: int, edits: list[Edit]) -> RuleSet:
        return workbench.apply_edits(service.registry().load(app, page, version), edits)

    def capture(app: str, page: str, run: str) -> Snapshot:
        return monitor.snapshots().load(app, page, run)

    @r.get("")
    def pages() -> list[dict[str, Any]]:
        reg = {(i["app"], i["name"]): i for i in service.registry().entries()}
        out = []
        known = set()
        for a in load_apps().values():
            if not a.listed:
                continue
            for p in a.pages:
                known.add((a.name, p.id))
                out.append(
                    _summary(store, a.name, p.id, a.url_for(p), a.description, reg.get((a.name, p.id)))
                )
        for (app, page), idx in reg.items():
            if (app, page) not in known:
                out.append(_summary(store, app, page, "", None, idx))
        return out

    @r.get("/{app}/{page}")
    def detail(app: Name, page: Name) -> dict[str, Any]:
        idx = service.registry().index(app, page)
        cfg = service.config_for(app, page)
        if not idx["versions"] and cfg is None:
            raise HTTPException(404, "no such page")
        good = monitor.published(store, app, page)
        return {
            "app": app,
            "page": page,
            "url": cfg.url if cfg else None,
            "active": idx["active"],
            "versions": [{k: v for k, v in x.items() if k != "op_id"} for x in idx["versions"]],
            "site": store.site(app, page),
            "release": store.open_release(app, page),
            "releases": store.releases(app, page),
            "runs": [light(x) for x in store.runs(app, page, 30)],
            "published": {"run": good["id"], "at": good["at"], "records": good["records"]} if good else None,
            "activity": store.activity(app, page, 40),
        }

    @r.get("/{app}/{page}/runs/{run}")
    def run_detail(app: Name, page: Name, run: RunId) -> dict[str, Any]:
        found = store.run(run)
        if not found or (found["app"], found["page"]) != (app, page):
            raise HTTPException(404, "no such run")
        return {**light(found), "data": found["data"], "canary": found["canary"], "url": found["url"]}

    @r.post("/{app}/{page}/runs/{run}/accept")
    def accept(app: Name, page: Name, run: RunId) -> dict[str, Any]:
        found = store.run(run)
        if not found or (found["app"], found["page"]) != (app, page):
            raise HTTPException(404, "no such run")
        if not found["records"]:
            raise HTTPException(400, "this run has no records to publish")
        if not store.accept_run(run, ACTOR):
            raise HTTPException(409, "this run is not held")
        store.note(app, page, ACTOR, f"Published held data ({found['records']} records)")
        return light(store.run(run) or found)

    @r.delete("/{app}/{page}/runs/{run}/fill")
    def unfill(app: Name, page: Name, run: RunId) -> dict[str, Any]:
        found = store.run(run)
        if not found or (found["app"], found["page"]) != (app, page):
            raise HTTPException(404, "no such run")
        if not store.fill_run(run, None):
            raise HTTPException(409, "this visit was not filled")
        store.note(app, page, ACTOR, "Took back a filled visit")
        return light(store.run(run) or found)

    @r.post("/{app}/{page}/fill")
    def fill(app: Name, page: Name) -> dict[str, Any]:
        """Read held visits again from their stored pages with rules that work now."""
        return history.fill_gaps(store, app, page, ACTOR)

    @r.get("/{app}/{page}/history")
    def timeline(
        app: Name,
        page: Name,
        entity: str | None = None,
        field: str | None = None,
        format: Literal["json", "csv"] = "json",
    ) -> Any:
        """Every record over time. As CSV: one line per record and visit."""
        if format == "json":
            return history.timeline(store, app, page, entity, field)
        return csv_file(history.rows(store, app, page, entity), f"{app}-{page}-history.csv")

    @r.get("/{app}/{page}/data")
    def data(
        app: Name, page: Name, format: Literal["json", "csv"] = "json", entity: str | None = None
    ) -> Response:
        """The last good data. A held run never shows up here."""
        good = monitor.published(store, app, page)
        if not good:
            raise HTTPException(404, "nothing has been published yet")
        name = entity or next(iter(good["data"]), "")
        if name not in good["data"]:
            raise HTTPException(404, "no such entity")
        records = good["data"][name]
        if format == "json":
            import json

            body = json.dumps(
                {"run": good["id"], "at": good["at"], "version": good["version"], "records": records}
            )
            return Response(body, media_type="application/json")
        return csv_file(records, f"{app}-{page}.csv")

    @r.get("/{app}/{page}/captures/{run}")
    def capture_meta(app: Name, page: Name, run: RunId) -> dict[str, Any]:
        pages_ = capture(app, page, run).pages
        return {
            "pages": {
                pid: [{"url": e["url"], "size": e["size"], "shot": bool(e["shot"])} for e in entries]
                for pid, entries in pages_.items()
            }
        }

    @r.get("/{app}/{page}/captures/{run}/{page_id}/{n}.jpg", include_in_schema=False)
    def shot(app: Name, page: Name, run: RunId, page_id: Name, n: int) -> FileResponse:
        f = capture(app, page, run).shot(page_id, n)
        if not f:
            raise HTTPException(404, "no picture")
        return FileResponse(f, media_type="image/jpeg", headers={"cache-control": "private, max-age=3600"})

    @r.get("/{app}/{page}/captures/{run}/{page_id}/{n}/elements", include_in_schema=False)
    def elements(app: Name, page: Name, run: RunId, page_id: Name, n: int) -> dict[str, list[int]]:
        snap = capture(app, page, run)
        if not 0 <= n < len(snap.pages.get(page_id, [])):
            raise HTTPException(404, "no such page")
        return snap.boxes(page_id, n)

    # -- workbench -----------------------------------------------------------------------------
    @r.post("/{app}/{page}/bench/evaluate")
    def evaluate(app: Name, page: Name, d: Draft) -> dict[str, Any]:
        rs = rules(app, page, d.version, d.edits)
        return {"rules": workbench.describe(rs), **workbench.evaluate(rs, capture(app, page, d.run))}

    @r.post("/{app}/{page}/bench/impact")
    def impact(app: Name, page: Name, d: Draft) -> list[dict[str, Any]]:
        return workbench.impact(store, rules(app, page, d.version, d.edits))

    @r.post("/{app}/{page}/bench/strength")
    def strength(app: Name, page: Name, d: Draft) -> dict[str, Any]:
        return workbench.strengths(rules(app, page, d.version, d.edits), capture(app, page, d.run))

    @r.post("/{app}/{page}/bench/pick")
    def pick(app: Name, page: Name, d: Pick) -> dict[str, Any]:
        rs = rules(app, page, d.version, d.edits)
        return workbench.pick(rs, capture(app, page, d.run), d.entity, d.field, d.page, d.element)

    @r.post("/{app}/{page}/bench/harden")
    def harden(app: Name, page: Name, d: Harden) -> dict[str, Any]:
        rs = rules(app, page, d.version, d.edits)
        return workbench.harden(rs, capture(app, page, d.run), d.entity, d.field)

    @r.post("/{app}/{page}/bench/repair")
    def repair(app: Name, page: Name, d: Draft) -> dict[str, Any]:
        rs = rules(app, page, d.version, d.edits)
        return workbench.auto_repair(store, rs, capture(app, page, d.run))

    @r.post("/{app}/{page}/bench/save")
    def save(
        app: Name,
        page: Name,
        d: SaveDraft,
        idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
    ) -> dict[str, Any]:
        return workbench.save_draft(store, app, page, d.version, d.edits, ACTOR, d.note, idempotency_key)

    @r.get("/{app}/{page}/compare/{old}/{new}")
    def compare(app: Name, page: Name, old: int, new: int) -> dict[str, Any]:
        reg = service.registry()
        a, b = reg.load(app, page, old), reg.load(app, page, new)
        return {"changes": semantic_changes(a, b), "diff": ruleset_diff(a, b)}

    # -- releases and schedule -----------------------------------------------------------------
    @r.post("/{app}/{page}/release")
    def release(app: Name, page: Name, body: ReleaseIn) -> dict[str, Any]:
        return monitor.start_release(store, app, page, body.version, ACTOR, body.needed)

    @r.delete("/{app}/{page}/release")
    def stop(app: Name, page: Name) -> dict[str, Any]:
        monitor.stop_release(store, app, page, ACTOR)
        return {"release": None}

    @r.post("/{app}/{page}/activate")
    def activate(app: Name, page: Name, body: ActivateIn) -> dict[str, Any]:
        monitor.activate(store, app, page, body.version, ACTOR, body.expected)
        return {"active": body.version}

    @r.put("/{app}/{page}/schedule")
    def schedule(app: Name, page: Name, body: ScheduleIn) -> dict[str, Any]:
        if not service.registry().index(app, page)["versions"]:
            raise HTTPException(400, "write rules for this page first")
        import time

        old = store.site(app, page)
        every = body.every_minutes
        same = every == old["every_minutes"] and not old["paused"]
        site = store.set_site(
            app,
            page,
            every_minutes=every,
            max_pages=body.max_pages,
            canary_runs=body.canary_runs,
            next_at=old["next_at"] if same else (time.time() + every * 60 if every else None),
            paused=None,
            failures=0,
        )
        if not same:
            store.note(app, page, ACTOR, f"Set the schedule to {_every(every)}")
        return site

    return r


def _every(minutes: int | None) -> str:
    if not minutes:
        return "off"
    if minutes % 1440 == 0:
        return f"every {minutes // 1440} days" if minutes > 1440 else "every day"
    if minutes % 60 == 0:
        return f"every {minutes // 60} hours" if minutes > 60 else "every hour"
    return f"every {minutes} minutes"


def _summary(
    store: Store, app: str, page: str, url: str, description: str | None, idx: dict[str, Any] | None
) -> dict[str, Any]:
    last = next(iter(store.runs(app, page, 1)), None)
    site = store.site(app, page)
    rel = store.open_release(app, page)
    return {
        "app": app,
        "page": page,
        "url": url,
        "description": description,
        "active": idx["active"] if idx else None,
        "status": last["status"] if last else None,
        "accepted": bool(last and last["accepted"]),
        "last_at": last["at"] if last else None,
        "records": last["records"] if last else None,
        "problem": next(
            (f"{f['field'] or f['entity']}: {f['text']}" for f in last["findings"] if f["level"] == "fail"),
            None,
        )
        if last
        else None,
        "every_minutes": site["every_minutes"],
        "next_at": site["next_at"],
        "paused": site["paused"],
        "release": {"version": rel["version"], "state": rel["state"]} if rel else None,
    }
