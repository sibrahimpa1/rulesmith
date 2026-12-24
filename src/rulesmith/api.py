"""FastAPI service: background jobs (generate / validate / repair / drift), registry access, exports,
the web UI at `/` and the bundled demo apps at `/demo`."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path as FsPath
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, HTTPException, Path, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from rulesmith import __version__, auth, monitor, service
from rulesmith.adapters import available, get_adapter
from rulesmith.config import load_apps, settings
from rulesmith.demo_server import demo_static
from rulesmith.guard import BlockedAddress, NetPolicy
from rulesmith.jobs import JobRunner, public
from rulesmith.maintain import ruleset_diff, semantic_changes
from rulesmith.pages_api import pages_router
from rulesmith.registry import VersionConflict
from rulesmith.store import QueueFull, Store

log = logging.getLogger(__name__)
WEB_DIR = FsPath(__file__).parent / "web"
Name = Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")]
Version = Annotated[int, Path(ge=1, le=99999)]


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["generate", "validate", "repair", "drift", "run"]
    app: str = Field(max_length=100)
    page: str = Field(max_length=100)
    url: str | None = Field(None, max_length=2000)
    engine: Literal["claude", "heuristic", "replay"] | None = None
    labels: bool = True
    truth: Literal["auto", "labelled", "llm", "none"] = "auto"

    @field_validator("url")
    @classmethod
    def _http(cls, v: str | None) -> str | None:
        if v and not v.lower().startswith(("http://", "https://")):
            raise ValueError("only http and https URLs can be opened")
        return v or None


class SessionRequest(BaseModel):
    token: str = Field(min_length=1, max_length=500)


def create_app() -> FastAPI:
    store = Store(settings().home / "rulesmith.db")
    runner = JobRunner(store)
    limiter = auth.LoginLimiter()

    def submit_run(app_name: str, page: str) -> dict[str, Any]:
        return runner.submit("run", app_name, page, {"op": "run", "app": app_name, "page": page})

    scheduler = monitor.Scheduler(store, submit_run)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        runner.start()
        scheduler.start()
        yield
        scheduler.stop()
        runner.stop()

    app = FastAPI(
        title="rulesmith",
        version=__version__,
        description="Generate, validate, self-repair and maintain web scraping rules.",
        lifespan=lifespan,
    )
    app.state.runner = runner
    app.state.store = store
    app.add_middleware(auth.Shield)

    @app.exception_handler(FileNotFoundError)
    async def _missing(_: Request, exc: FileNotFoundError) -> JSONResponse:
        known = exc.errno is None  # raised by us, not by the file system
        return JSONResponse({"detail": str(exc) if known else "not found"}, 404)

    @app.exception_handler(VersionConflict)
    async def _conflict(_: Request, exc: VersionConflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(service.UserError)
    async def _user_error(_: Request, exc: service.UserError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(Exception)
    async def _crash(_: Request, exc: Exception) -> JSONResponse:
        ref = uuid.uuid4().hex[:8]
        log.error("request failed (%s)", ref, exc_info=exc)
        return JSONResponse({"detail": f"Something went wrong (reference {ref})."}, 500)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> dict[str, str]:
        store.conn().execute("SELECT 1 FROM jobs LIMIT 1")
        service.registry().entries()
        return {"status": "ready"}

    @app.get("/api/session")
    def session(request: Request) -> dict[str, Any]:
        return {"required": bool(auth.tokens()), "role": auth.role_of(request)}

    @app.post("/api/session")
    def sign_in(req: SessionRequest, request: Request, response: Response) -> dict[str, Any]:
        if limiter.blocked():
            raise HTTPException(429, "too many attempts, wait a minute")
        role = auth.match_token(req.token.strip())
        if role is None:
            limiter.fail()
            raise HTTPException(401, "that token is not valid")
        response.set_cookie(
            auth.COOKIE,
            auth.make_session(req.token.strip()),
            max_age=auth.SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return {"required": True, "role": role}

    @app.delete("/api/session")
    def sign_out(response: Response) -> dict[str, Any]:
        response.delete_cookie(auth.COOKIE)
        return {"role": None}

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
            "allow_hosts": sorted(f"{h}:{p}" if p else h for h, p in NetPolicy.from_env().allow),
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
    def registry_get(app_name: Name, name: Name, version: int | None = None) -> dict[str, Any]:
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
    def screenshot(app_name: Name, name: Name, version: Version) -> FileResponse:
        p = service.registry().screenshot_path(app_name, name, version)
        if not p:
            raise HTTPException(404)
        return FileResponse(p, media_type="image/png")

    @app.get("/api/registry/{app_name}/{name}/v/{version}/export")
    def export(app_name: Name, name: Name, version: Version, adapter: str = "native") -> PlainTextResponse:
        try:
            ad = get_adapter(adapter)
        except KeyError as exc:
            raise HTTPException(400, str(exc)) from exc
        rs = service.registry().load(app_name, name, version)
        return PlainTextResponse(ad.export(rs), media_type=ad.media_type)

    @app.post("/api/registry/{app_name}/{name}/promote")
    def promote(app_name: Name, name: Name, version: int, expected: int | None = None) -> dict[str, Any]:
        monitor.activate(store, app_name, name, version, "editor", expected)
        return {"active": version}

    app.include_router(pages_router(store))

    @app.get("/api/adapters")
    def adapters() -> list[dict[str, str]]:
        return [{"name": n, "description": getattr(c, "description", "")} for n, c in available().items()]

    @app.post("/api/jobs")
    def submit(
        req: JobRequest, idempotency_key: Annotated[str | None, Header(max_length=100)] = None
    ) -> dict[str, Any]:
        if req.url:
            try:
                NetPolicy.from_env().check_url(req.url)
            except BlockedAddress as exc:
                raise HTTPException(400, str(exc)) from exc
        try:
            job = runner.submit(req.op, req.app, req.page, req.model_dump(), idempotency_key)
        except QueueFull as exc:
            raise HTTPException(429, str(exc)) from exc
        return public(job)

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str) -> dict[str, Any]:
        found = store.job(job_id)
        if not found:
            raise HTTPException(404, "no such job")
        return public(found)

    @app.get("/api/jobs")
    def jobs() -> list[dict[str, Any]]:
        return [public(j) for j in store.jobs()]

    @app.get("/demo", include_in_schema=False)
    def demo_root() -> RedirectResponse:
        return RedirectResponse("/demo/")

    app.mount("/demo", demo_static(), name="demo")
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
