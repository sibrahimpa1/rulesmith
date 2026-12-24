"""Monitored runs, held data and canary releases.

Every run extracts, checks the data against earlier good runs, and either publishes it or holds it.

A new rule version goes live in three steps:
  canary  runs next to the active version on the same visits; its data is compared but not published
  watch   it is active, and the previous version comes back if its first runs fail and the old one would not
  done    settled
A failed check in the canary step ends the release on the spot.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any

from playwright.sync_api import Error as PWError

from rulesmith import service
from rulesmith.browser import Browser, BrowserError, RobotsDisallowed, Throttled, origin_of
from rulesmith.config import env_scope
from rulesmith.engine import RunResult, replay_ruleset, run_ruleset
from rulesmith.guard import BlockedAddress, Budget, BudgetExceeded
from rulesmith.maintain import chain
from rulesmith.quality import Finding, Past, changed, check, index_records, measure, verdict
from rulesmith.registry import VersionConflict
from rulesmith.rules.models import RuleSet
from rulesmith.snapshots import Snapshots
from rulesmith.store import Store

log = logging.getLogger(__name__)
HISTORY = 10
KEEP_CAPTURES = 30
WATCH_RUNS = 3
PAUSE_AFTER = 5
MAX_STORED_RECORDS = 5000


def snapshots() -> Snapshots:
    return Snapshots(service.settings().home / "snapshots")


def history(store: Store, app: str, page: str, before: float | None = None) -> list[Past]:
    runs = store.runs(app, page, HISTORY, before=before, good=True)
    return [Past(r["metrics"], r["data"]) for r in reversed(runs)]


def published(store: Store, app: str, page: str) -> dict[str, Any] | None:
    """The newest run whose data passed its checks, or was accepted by a person."""
    return next(iter(store.runs(app, page, 1, good=True)), None)


def stored(run: RunResult) -> dict[str, list[dict[str, Any]]]:
    return {name: er.records[:MAX_STORED_RECORDS] for name, er in run.entities.items()}


def _drive(rs: RuleSet) -> list[Any]:
    """The part of the rules that steers the browser. Versions that agree on it can share one visit."""
    start = rs.page(rs.start_page)
    return [
        [a.model_dump() for a in start.actions],
        [e.pagination.model_dump() if e.pagination else None for e in start.entities],
        [e.detail.model_dump() if e.detail else None for e in start.entities],
    ]


def _visit(rs: RuleSet, b: Browser, url: str) -> RunResult:
    run = run_ruleset(rs, b, url=url, max_detail=3, screenshot="jpeg")
    if run.refused:  # an error page says nothing about the rules
        raise BrowserError(run.refused)
    return run


def run_site(
    store: Store,
    app: str,
    page: str,
    run_id: str,
    progress: Callable[[str], None] = lambda _: None,
    now: float | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """Visit the page once, extract, check, publish or hold, and move an open release forward."""
    seen = store.run(run_id)
    if seen and seen["status"] != "error":  # the job died after its work was stored
        return {k: seen[k] for k in ("status", "records", "version")} | {"run": run_id}
    reg = service.registry()
    rs = reg.load(app, page)
    site = store.site(app, page)
    at = now or time.time()
    rel = store.open_release(app, page)
    cfg = service.config_for(app, page)
    start_url = url or (cfg.url if cfg else None) or rs.page(rs.start_page).url or ""
    cand = reg.load(app, page, rel["version"]) if rel and rel["state"] == "canary" else None
    scope = env_scope(app)
    try:
        with (
            service.ensure_demo(start_url),
            service.Browser(budget=Budget(max_pages=site["max_pages"]), env_scope=scope) as b,
        ):
            progress(f"opening {origin_of(start_url)}")
            run = _visit(rs, b, start_url)
            shots = run.shots
            crun: RunResult | None = None
            if cand is not None:
                if _drive(cand) == _drive(rs):
                    crun = replay_ruleset(cand, run.docs)
                else:
                    progress(f"visiting again with v{cand.version}")
                    crun = _visit(cand, b, start_url)
                    if sum(map(len, crun.shots.values())) > sum(map(len, shots.values())):
                        shots = crun.shots
    except (BrowserError, BlockedAddress, RobotsDisallowed, BudgetExceeded) as exc:
        _record_failure(store, site, rs, run_id, at, start_url, exc)
        raise
    except PWError as exc:  # the page crashed or never settled
        failed = BrowserError(f"the browser could not read the page: {str(exc).splitlines()[0][:200]}")
        _record_failure(store, site, rs, run_id, at, start_url, failed)
        raise failed from exc
    snapshots().save(app, page, run_id, shots)
    past = history(store, app, page, before=at)
    row = _row(rs, run, past)
    if rel and rel["state"] == "canary" and cand is not None and crun is not None:
        canary, promoted = _judge(store, rel, rs, cand, run, crun, row["found"], past, run_id, at)
        if promoted:  # the version that just earned its place also supplies this run's data
            row = _row(cand, crun, past)
        row["canary"] = canary
    elif rel and rel["state"] == "watch" and rel["version"] != rs.version:
        store.update_release(rel["id"], "watch", to="cancelled", ended=at, reason=f"v{rs.version} is active")
    elif rel and rel["state"] == "watch":
        _watch(store, rel, row["found"], run.docs, past, at)
    found = row.pop("found")
    result = {
        **row,
        "id": run_id,
        "app": app,
        "page": page,
        "at": at,
        "url": start_url,
        "findings": [f.to_json() for f in found],
        "captured": 1,
        "accepted": None,
    }
    store.add_run(result)
    if site["failures"]:
        store.set_site(app, page, failures=0)
    for old in store.forget_captures(app, page, KEEP_CAPTURES):
        snapshots().delete(app, page, old)
    held = result["status"] == "fail"
    progress(f"{result['records']} records, {'held' if held else 'published'}")
    return {
        "run": run_id,
        "status": result["status"],
        "records": result["records"],
        "version": result["version"],
    }


def _row(rs: RuleSet, run: RunResult, past: list[Past]) -> dict[str, Any]:
    metrics, data = measure(run, rs), stored(run)
    found = check(metrics, data, rs, past)
    return {
        "version": rs.version,
        "status": verdict(found),
        "records": sum(m["records"] for m in metrics.values()),
        "seconds": run.seconds,
        "metrics": metrics,
        "data": data,
        "notes": [str(e)[:300] for e in run.errors[:10]],
        "canary": None,
        "found": found,
    }


def _record_failure(
    store: Store, site: dict[str, Any], rs: RuleSet, run_id: str, at: float, url: str, exc: Exception
) -> None:
    app, page = site["app"], site["page"]
    store.add_run(
        {"id": run_id, "app": app, "page": page, "version": rs.version, "at": at, "status": "error", "records": 0,
         "seconds": 0, "url": url, "findings": [], "metrics": {}, "data": {}, "notes": [str(exc)[:300]],
         "captured": 0, "canary": None, "accepted": None}
    )  # fmt: skip
    failures = site["failures"] + 1
    changes: dict[str, Any] = {"failures": failures}
    if isinstance(exc, RobotsDisallowed):
        changes["paused"] = "robots.txt does not allow this page"
    elif failures >= PAUSE_AFTER:
        changes["paused"] = f"{failures} visits in a row failed"
    if site["every_minutes"]:
        wait = min(3600.0 * 24, 300.0 * 2 ** (failures - 1))
        if isinstance(exc, Throttled) and exc.retry_after:
            wait = max(wait, exc.retry_after)
        changes["next_at"] = max(site["next_at"] or 0, at + wait)
    store.set_site(app, page, **changes)
    if changes.get("paused"):
        store.note(app, page, "schedule", f"Paused: {changes['paused']}", at)


# --------------------------------------------------------------------------------------- releases


def edited_fields(old: RuleSet, new: RuleSet) -> set[tuple[str, str | None]]:
    """Fields a new version reads differently, fallbacks included. New records mean every field."""
    out: set[tuple[str, str | None]] = set()
    for _, b in new.entities():
        a = next((e for _, e in old.entities() if e.name == b.name), None)
        for f in b.fields:
            g = next((x for x in a.fields if x.name == f.name), None) if a else None
            if (
                a is None
                or g is None
                or a.container != b.container
                or (chain(g), g.transforms) != (chain(f), f.transforms)
            ):
                out.add((b.name, f.name))
    return out


def compare(old: RuleSet, new: RuleSet, a: RunResult, b: RunResult) -> list[dict[str, Any]]:
    """Per field: on how many shared records two versions disagree on the same page."""
    out = []
    edited = edited_fields(old, new)
    for _, e in new.entities():
        ra, rb = a.entities.get(e.name), b.entities.get(e.name)
        if not ra or not rb:
            continue
        x, y = index_records(e, ra.records), index_records(e, rb.records)
        both = [k for k in x if k in y]
        for f in e.fields:
            diff = [
                k
                for k in both
                if x[k].get(f.name) is not None and changed(f, x[k].get(f.name), y[k].get(f.name))
            ]
            if diff:
                out.append(
                    {"entity": e.name, "field": f.name, "records": len(diff), "of": len(both),
                     "edited": (e.name, f.name) in edited,
                     "rows": [{"key": k, "before": x[k].get(f.name), "after": y[k].get(f.name)} for k in diff[:5]]}
                )  # fmt: skip
    return out


def judge(
    old: RuleSet,
    new: RuleSet,
    a: RunResult,
    b: RunResult,
    active_found: list[Finding],
    past: list[Past],
    partial: bool = False,
) -> dict[str, Any]:
    """pass, hold (the site's own data looks wrong, no verdict on the rules) or fail, with the reasons."""
    found = check(measure(b, new), stored(b), new, past, strict=True)
    diffs = compare(old, new, a, b)
    site_trouble = {f.key for f in active_found if f.level == "fail" and f.cause == "site"}
    # both versions read the same new values, so it is the page that changed
    differ = {(d["entity"], d["field"]) for d in diffs}
    works = {e.name for e in a.entities.values() if e.records}
    found = [
        f for f in found if f.check != "values" or (f.entity, f.field) in differ or f.entity not in works
    ]
    fails = [f for f in found if f.level == "fail"]
    own = [f for f in fails if f.key not in site_trouble]
    if partial:  # the capture stops where the active version could not turn the page
        own = [f for f in own if not (f.check in {"records", "keys"} and b.entities[f.entity].records)]
    reasons = [f"{f.field or f.entity}: {f.text[0].lower()}{f.text[1:]}" for f in own]
    if verdict(active_found) != "fail":
        reasons += [
            f"{d['field']}: differs from the active version on {d['records']} of {d['of']} records"
            for d in diffs
            if not d["edited"]
        ]
    result = "fail" if reasons else "hold" if fails else "pass"
    return {
        "result": result,
        "reasons": reasons or [f"{f.field or f.entity}: {f.text}" for f in fails],
        "records": sum(len(e.records) for e in b.entities.values()),
        "differs": diffs,
        "findings": [f.to_json() for f in found],
    }


def _judge(
    store: Store, rel: dict[str, Any], rs: RuleSet, cand: RuleSet, run: RunResult, crun: RunResult,
    active_found: list[Finding], past: list[Past], run_id: str, at: float,
) -> tuple[dict[str, Any], bool]:  # fmt: skip
    reg = service.registry()
    app, page = rel["app"], rel["page"]
    res = {**judge(rs, cand, run, crun, active_found, past), "version": cand.version, "run": run_id, "at": at}
    if any(c["run"] == run_id for c in rel["checks"]):  # already counted before a crash
        return res, False
    checks = [*rel["checks"], {k: res[k] for k in ("run", "at", "result", "reasons", "records")}][-20:]
    if res["result"] == "fail":
        if store.update_release(
            rel["id"],
            "canary",
            to="rolled_back",
            ended=at,
            reason="; ".join(res["reasons"][:3]),
            checks=checks,
        ):
            reg.set_status(app, page, cand.version, "rejected")
            store.note(app, page, "canary", f"Stopped v{cand.version}. {res['reasons'][0]}", at)
        return res, False
    passed = rel["passed"] + (res["result"] == "pass")
    if passed < rel["needed"]:
        store.update_release(rel["id"], "canary", passed=passed, checks=checks)
        return res, False
    with store.tx():  # nobody can stop the canary between this look and the switch
        now = store.open_release(app, page)
        if not now or (now["id"], now["state"]) != (rel["id"], "canary"):
            return res, False
        try:
            reg.promote(app, page, cand.version, expected=rel["baseline"])
        except VersionConflict as exc:
            store.update_release(
                rel["id"], "canary", to="cancelled", ended=at, reason=str(exc), checks=checks
            )
            return res, False
        store.update_release(
            rel["id"], "canary", to="watch", passed=passed, watch_left=WATCH_RUNS, checks=checks
        )
    store.note(app, page, "canary", f"Made v{cand.version} active after {passed} clean runs", at)
    return res, True


def _watch(
    store: Store,
    rel: dict[str, Any],
    found: list[Finding],
    docs: dict[str, list[Any]],
    past: list[Past],
    at: float,
) -> None:
    app, page = rel["app"], rel["page"]
    reg = service.registry()
    ours = [f for f in found if f.level == "fail" and f.cause == "rules"]
    if not ours:
        left = rel["watch_left"] - 1
        if left <= 0:
            store.update_release(rel["id"], "watch", to="done", watch_left=0, ended=at)
        else:
            store.update_release(rel["id"], "watch", watch_left=left)
        return
    old = reg.load(app, page, rel["baseline"])
    replay = replay_ruleset(old, docs)
    reason = f"{ours[0].field or ours[0].entity}: {ours[0].text}"
    if verdict(check(measure(replay, old), stored(replay), old, past)) == "fail":
        store.update_release(
            rel["id"], "watch", to="done", ended=at, reason=f"{reason}. v{old.version} fails too"
        )
        return
    try:
        reg.promote(app, page, old.version, expected=rel["version"])
    except VersionConflict:
        return
    reg.set_status(app, page, rel["version"], "rejected")
    store.update_release(rel["id"], "watch", to="rolled_back", ended=at, reason=reason)
    store.note(app, page, "canary", f"Went back to v{old.version}. {reason}", at)


def start_release(
    store: Store,
    app: str,
    page: str,
    version: int,
    actor: str,
    needed: int | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    reg = service.registry()
    idx = reg.index(app, page)
    active = idx.get("active")
    entry = next((v for v in idx["versions"] if v["version"] == version), None)
    if entry is None:
        raise FileNotFoundError(f"{app}/{page} has no version {version}")
    if version == active:
        raise service.UserError(f"v{version} is already active")
    if store.open_release(app, page):
        raise VersionConflict("another version is being released; stop it first")
    old, new = reg.load(app, page, active), reg.load(app, page, version)
    last = next((r for r in store.runs(app, page, 20) if r["captured"]), None)
    if last:
        docs = snapshots().load(app, page, last["id"]).docs()
        past = history(store, app, page, before=last["at"])
        a = replay_ruleset(old, docs)
        res = judge(
            old,
            new,
            a,
            replay_ruleset(new, docs),
            check(measure(a, old), stored(a), old, past),
            past,
            partial=_drive(old) != _drive(new),
        )
        if res["result"] == "fail":
            raise service.UserError(f"v{version} fails on the latest capture. {res['reasons'][0]}")
    at = now or time.time()
    needed = needed or store.site(app, page)["canary_runs"]
    try:
        store.add_release(app, page, version, int(active or 0), needed, at)
    except sqlite3.IntegrityError as exc:  # someone else was a moment faster
        raise VersionConflict("another version is being released; stop it first") from exc
    if entry["status"] == "rejected":
        reg.set_status(app, page, version, "proposed")
    store.note(app, page, actor, f"Started canary for v{version}", at)
    return store.open_release(app, page) or {}


def stop_release(store: Store, app: str, page: str, actor: str) -> None:
    rel = store.open_release(app, page)
    if not rel or rel["state"] != "canary":
        raise service.UserError("no canary is running")
    if store.update_release(
        rel["id"], "canary", to="cancelled", ended=time.time(), reason=f"Stopped by {actor}"
    ):
        store.note(app, page, actor, f"Stopped canary for v{rel['version']}")


def activate(
    store: Store, app: str, page: str, version: int, actor: str, expected: int | None = None
) -> None:
    """Switch versions by hand: going back to an older one, or skipping the canary."""
    with store.tx():
        rel = store.open_release(app, page)
        if rel and rel["state"] == "canary":
            raise VersionConflict("a canary is running; stop it first")
        service.registry().promote(app, page, version, expected)
        if rel:
            store.update_release(
                rel["id"], "watch", to="cancelled", ended=time.time(), reason=f"Replaced by {actor}"
            )
    store.note(app, page, actor, f"Made v{version} active")


# --------------------------------------------------------------------------------------- schedule


class Scheduler:
    """Queues a run when a page is due. One missed week still means one run, and a page never overlaps itself."""

    def __init__(self, store: Store, submit: Callable[[str, str], Any], tick: float = 5) -> None:
        self.store, self.submit, self.tick = store, submit, tick
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="rulesmith-schedule", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            try:
                self.step(time.time())
            except Exception:
                log.exception("schedule check failed")

    def step(self, now: float) -> int:
        n = 0
        for s in self.store.due(now):
            every = s["every_minutes"] * 60
            self.store.set_site(s["app"], s["page"], next_at=now + every * random.uniform(0.97, 1.03))
            try:
                self.submit(s["app"], s["page"])
            except Exception as exc:  # a full queue: the other pages still get their turn
                log.warning("could not queue %s/%s: %s", s["app"], s["page"], exc)
                self.store.set_site(s["app"], s["page"], next_at=now + min(every, 300))
                continue
            n += 1
        return n
