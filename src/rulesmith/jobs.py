"""Background worker for browser jobs. Jobs live in SQLite, so a restart loses nothing: a queued job runs
later, and a job whose worker died is picked up again when its lease runs out."""

from __future__ import annotations

import contextlib
import logging
import threading
import uuid
from collections.abc import Callable
from typing import Any

from rulesmith import monitor, service
from rulesmith.browser import BrowserError, RobotsDisallowed
from rulesmith.guard import BlockedAddress, BudgetExceeded
from rulesmith.registry import VersionConflict
from rulesmith.store import Store

log = logging.getLogger(__name__)
# messages written for people; anything else is logged and reported by reference only
EXPECTED = (
    BrowserError,
    RobotsDisallowed,
    BlockedAddress,
    BudgetExceeded,
    VersionConflict,
    FileNotFoundError,
    service.UserError,
)

Handler = Callable[[dict[str, Any], str, service.Progress], dict[str, Any]]


def _generate(r: dict[str, Any], job_id: str, progress: service.Progress) -> dict[str, Any]:
    target = service.target_from_config(r["app"], r["page"])
    if r.get("url"):
        target.url = r["url"]
    res = service.do_generate(target, r.get("engine"), progress=progress, op_id=job_id)
    return {"version": res["version"], "accuracy": res["report"].accuracy}


def _validate(r: dict[str, Any], job_id: str, progress: service.Progress) -> dict[str, Any]:
    res = service.do_validate(r["app"], r["page"], url=r.get("url"), truth=r["truth"], progress=progress)
    return {
        "report": res["report"].to_json(),
        "highlights": res["validation"].highlights(),
        "data": res["data"],
        "version": res["ruleset"].version,
    }


def _repair(r: dict[str, Any], job_id: str, progress: service.Progress) -> dict[str, Any]:
    res = service.do_repair(r["app"], r["page"], r.get("url"), r["labels"], progress=progress, op_id=job_id)
    return {
        "before": res["before"].accuracy,
        "after": res["after"].accuracy,
        "saved": res["saved"],
        "version": res["ruleset"].version,
        "diff": res["diff"],
        "changes": res["changes"],
    }


def _drift(r: dict[str, Any], job_id: str, progress: service.Progress) -> dict[str, Any]:
    res = service.do_drift(
        r["app"], r["page"], r.get("url"), True, r["labels"], progress=progress, op_id=job_id
    )
    rep = res.get("repair")
    return {
        "drift": res["drift"].to_json(),
        "proposal": res["proposal"].version if res.get("proposal") else None,
        "before": rep.before.accuracy if rep else None,
        "after": rep.after.accuracy if rep else None,
        "changes": res.get("changes", []),
        "diff": res.get("diff", ""),
    }


def _run(r: dict[str, Any], job_id: str, progress: service.Progress) -> dict[str, Any]:
    store = Store(service.settings().home / "rulesmith.db")
    return monitor.run_site(store, r["app"], r["page"], job_id, progress)


HANDLERS: dict[str, Handler] = {
    "generate": _generate,
    "validate": _validate,
    "repair": _repair,
    "drift": _drift,
    "run": _run,
}


class JobRunner:
    def __init__(self, store: Store, lease: float = 60) -> None:
        self.store = store
        self.lease = lease
        self.worker = uuid.uuid4().hex[:8]
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._current: str | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is None and not self._stop.is_set():
                self._thread = threading.Thread(target=self._loop, name="rulesmith-jobs", daemon=True)
                self._thread.start()

    def stop(self, timeout: float = 20) -> None:
        """Finish the current job if it is quick, otherwise hand it back to the queue."""
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive() and self._current:
                self.store.release(self._current, self.worker)

    def submit(
        self, op: str, app: str, page: str, request: dict[str, Any], idem_key: str | None = None
    ) -> dict[str, Any]:
        job = self.store.add_job(op, app, page, request, idem_key)
        self.start()
        self._wake.set()
        return job

    def _loop(self) -> None:
        while not self._stop.is_set():
            job = None
            try:
                job = self.store.claim(self.worker, self.lease)
            except Exception:
                log.exception("could not read the job queue")
            if job is None:
                self._wake.wait(5)
                self._wake.clear()
                continue
            self.run_one(job)

    def run_one(self, job: dict[str, Any]) -> None:
        jid = job["id"]
        self._current = jid
        lines: list[str] = []
        done = threading.Event()

        def beat() -> None:
            while not done.wait(min(2.0, self.lease / 4)):
                with contextlib.suppress(Exception):
                    self.store.renew(jid, self.worker, lines, self.lease)

        threading.Thread(target=beat, name="rulesmith-lease", daemon=True).start()
        try:
            result = HANDLERS[job["op"]](job["request"], jid, lines.append)
            self.store.finish(jid, self.worker, lines, result)
        except EXPECTED as exc:
            self.store.finish(jid, self.worker, lines, error=str(exc))
        except Exception:
            log.exception("job %s failed", jid)
            self.store.finish(
                jid,
                self.worker,
                lines,
                error=f"Something went wrong. Details are in the server log under {jid}.",
            )
        finally:
            done.set()
            self._current = None


def public(job: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "op", "app", "page", "status", "result", "error", "created", "finished")
    return {**{k: job[k] for k in keys}, "log": job["log"] or []}
