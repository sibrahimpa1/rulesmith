"""FastAPI service: background jobs (generate / validate / repair / drift), registry access, exports,
the web UI at `/` and the bundled demo apps at `/demo`."""

from __future__ import annotations

import logging
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from rulesmith import __version__, service
from rulesmith.adapters import available, get_adapter
from rulesmith.config import load_apps, settings
from rulesmith.demo_server import demo_static
from rulesmith.maintain import ruleset_diff, semantic_changes

log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).parent / "web"


class JobRequest(BaseModel):
    op: Literal["generate", "validate", "repair", "drift"]
    app: str
    page: str
    url: str | None = None
    engine: str | None = None
    labels: bool = True
    truth: str = "auto"


@dataclass
class Job:
    id: str
    request: JobRequest
    status: str = "queued"  # queued | running | done | error
    log: list[str] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    created: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "op": self.request.op,
            "app": self.request.app,
            "page": self.request.page,
            "status": self.status,
            "log": self.log[-200:],
            "result": self.result,
            "error": self.error,
            "created": self.created,
        }


class JobRunner:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rulesmith-job")
        self.lock = threading.Lock()

    def submit(self, req: JobRequest) -> Job:
        job = Job(id=uuid.uuid4().hex[:10], request=req)
        with self.lock:
            self.jobs[job.id] = job
        self.pool.submit(self._run, job)
        return job

    def _run(self, job: Job) -> None:
        job.status = "running"
        r = job.request

        def progress(msg: str) -> None:
            job.log.append(msg)

        try:
            if r.op == "generate":
                target = service.target_from_config(r.app, r.page)
                if r.url:
                    target.url = r.url
                res = service.do_generate(target, r.engine, progress=progress)
                job.result = {"version": res["version"], "accuracy": res["report"].accuracy}
            elif r.op == "validate":
                res = service.do_validate(r.app, r.page, url=r.url, truth=r.truth, progress=progress)
                job.result = {
                    "report": res["report"].to_json(),
                    "highlights": res["validation"].highlights(),
                    "data": res["data"],
                    "version": res["ruleset"].version,
                }
            elif r.op == "repair":
                res = service.do_repair(r.app, r.page, r.url, r.labels, progress=progress)
                job.result = {
                    "before": res["before"].accuracy,
                    "after": res["after"].accuracy,
                    "saved": res["saved"],
                    "version": res["ruleset"].version,
                    "diff": res["diff"],
                    "changes": res["changes"],
                }
            elif r.op == "drift":
                res = service.do_drift(r.app, r.page, r.url, True, r.labels, progress=progress)
                job.result = {
                    "drift": res["drift"].to_json(),
                    "proposal": res["proposal"].version if res.get("proposal") else None,
                    "before": res["repair"].before.accuracy if res.get("repair") else None,
                    "after": res["repair"].after.accuracy if res.get("repair") else None,
                    "changes": res.get("changes", []),
                    "diff": res.get("diff", ""),
                }
            job.status = "done"
            progress("done")
        except Exception as exc:
            log.exception("job %s failed", job.id)
            job.status = "error"
            job.error = f"{type(exc).__name__}: {exc}"
            job.log.append(traceback.format_exc(limit=3))


def create_app() -> FastAPI:
    app = FastAPI(
        title="rulesmith",
        version=__version__,
        description="Generate, validate, self-repair and maintain web scraping rules.",
    )
    runner = JobRunner()
    app.state.runner = runner

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        s = settings()
        return {
            "version": __version__,
            "engine": s.engine,
            "llm_setting": s.llm,
            "model": s.model,
            "api_key": s.has_api_key,
            "demo_url": s.demo_url,
        }

    @app.get("/api/apps")
    def apps() -> list[dict[str, Any]]:
        out = []
        for a in load_apps().values():
            for p in a.pages:
                out.append(
                    {
                        "app": a.name,
                        "page": p.id,
                        "url": a.url_for(p),
                        "description": a.description,
                        "labelled": bool(p.ground_truth),
                    }
                )
        return out

    @app.get("/api/registry")
    def registry_list() -> list[dict[str, Any]]:
        return service.registry().entries()

    @app.get("/api/registry/{app_name}/{name}")
    def registry_get(app_name: str, name: str, version: int | None = None) -> dict[str, Any]:
        reg = service.registry()
        idx = reg.index(app_name, name)
        if not idx["versions"]:
            raise HTTPException(404, "no rules yet; run generate")
        v = version or idx.get("active") or idx["versions"][-1]["version"]
        rs = reg.load(app_name, name, v)
        out: dict[str, Any] = {
            "index": idx,
            "version": v,
            "ruleset": rs.model_dump(mode="json", exclude_none=True),
            "report": reg.report(app_name, name, v),
            "screenshot": bool(reg.screenshot_path(app_name, name, v)),
        }
        parent = next((x.get("parent") for x in idx["versions"] if x["version"] == v), None)
        if parent:
            old = reg.load(app_name, name, parent)
            out["diff"] = ruleset_diff(old, rs)
            out["changes"] = semantic_changes(old, rs)
            out["parent"] = parent
        return out

    @app.get("/api/registry/{app_name}/{name}/v/{version}/screenshot.png", include_in_schema=False)
    def screenshot(app_name: str, name: str, version: int) -> FileResponse:
        p = service.registry().screenshot_path(app_name, name, version)
        if not p:
            raise HTTPException(404)
        return FileResponse(p, media_type="image/png")

    @app.get("/api/registry/{app_name}/{name}/v/{version}/export")
    def export(app_name: str, name: str, version: int, adapter: str = "native") -> PlainTextResponse:
        try:
            ad = get_adapter(adapter)
        except KeyError as exc:
            raise HTTPException(400, str(exc)) from exc
        rs = service.registry().load(app_name, name, version)
        return PlainTextResponse(ad.export(rs), media_type=ad.media_type)

    @app.post("/api/registry/{app_name}/{name}/promote")
    def promote(app_name: str, name: str, version: int) -> dict[str, Any]:
        service.registry().promote(app_name, name, version)
        return {"active": version}

    @app.get("/api/adapters")
    def adapters() -> list[dict[str, str]]:
        return [{"name": n, "description": getattr(c, "description", "")} for n, c in available().items()]

    @app.post("/api/jobs")
    def submit(req: JobRequest) -> dict[str, Any]:
        return runner.submit(req).public()

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str) -> dict[str, Any]:
        if job_id not in runner.jobs:
            raise HTTPException(404)
        return runner.jobs[job_id].public()

    @app.get("/api/jobs")
    def jobs() -> list[dict[str, Any]]:
        return [j.public() for j in list(runner.jobs.values())[-20:]]

    @app.get("/demo", include_in_schema=False)
    def demo_root() -> RedirectResponse:
        return RedirectResponse("/demo/")

    app.mount("/demo", demo_static(), name="demo")
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
