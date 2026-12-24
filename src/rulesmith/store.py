"""SQLite state next to the registry: durable jobs, monitored runs, releases, site settings, activity."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, op TEXT NOT NULL, app TEXT NOT NULL, page TEXT NOT NULL, request TEXT NOT NULL,
  status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, worker TEXT, lease_until REAL,
  log TEXT NOT NULL DEFAULT '[]', result TEXT, error TEXT, idem_key TEXT UNIQUE,
  created REAL NOT NULL, finished REAL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, app TEXT NOT NULL, page TEXT NOT NULL, version INTEGER NOT NULL, at REAL NOT NULL,
  status TEXT NOT NULL, accepted TEXT, records INTEGER NOT NULL, seconds REAL NOT NULL, url TEXT,
  findings TEXT NOT NULL, metrics TEXT NOT NULL, data TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '[]',
  captured INTEGER NOT NULL DEFAULT 1, canary TEXT, filled TEXT
);
CREATE INDEX IF NOT EXISTS runs_page ON runs(app, page, at);
CREATE TABLE IF NOT EXISTS releases (
  id INTEGER PRIMARY KEY AUTOINCREMENT, app TEXT NOT NULL, page TEXT NOT NULL, version INTEGER NOT NULL,
  baseline INTEGER NOT NULL, state TEXT NOT NULL, needed INTEGER NOT NULL, passed INTEGER NOT NULL DEFAULT 0,
  watch_left INTEGER NOT NULL DEFAULT 0, started REAL NOT NULL, ended REAL, reason TEXT,
  checks TEXT NOT NULL DEFAULT '[]'
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_release ON releases(app, page) WHERE state IN ('canary', 'watch');
CREATE TABLE IF NOT EXISTS sites (
  app TEXT NOT NULL, page TEXT NOT NULL, every_minutes INTEGER, next_at REAL, max_pages INTEGER NOT NULL DEFAULT 30,
  canary_runs INTEGER NOT NULL DEFAULT 3, failures INTEGER NOT NULL DEFAULT 0, paused TEXT,
  PRIMARY KEY (app, page)
);
CREATE TABLE IF NOT EXISTS activity (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, app TEXT NOT NULL, page TEXT NOT NULL,
  actor TEXT NOT NULL, text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS activity_page ON activity(app, page, at);
"""


class QueueFull(RuntimeError):
    pass


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        with self.tx() as c:
            c.executescript(SCHEMA)
        if "filled" not in {r["name"] for r in self.conn().execute("PRAGMA table_info(runs)")}:
            with contextlib.suppress(sqlite3.OperationalError):  # another process was a moment faster
                self.conn().execute("ALTER TABLE runs ADD COLUMN filled TEXT")

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.c = c
        return c

    @contextlib.contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A write transaction. IMMEDIATE takes the lock up front, so read-then-write is safe."""
        c = self.conn()
        if c.in_transaction:
            yield c
            return
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        if c.in_transaction:
            c.execute("COMMIT")

    # -- jobs ----------------------------------------------------------------------------------
    def add_job(
        self,
        op: str,
        app: str,
        page: str,
        request: dict[str, Any],
        idem_key: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        with self.tx() as c:
            if idem_key:
                row = c.execute("SELECT id FROM jobs WHERE idem_key=?", (idem_key,)).fetchone()
                if row:
                    return self.job(row["id"])  # type: ignore[return-value]
            waiting = c.execute("SELECT count(*) n FROM jobs WHERE status IN ('queued','running')").fetchone()
            if waiting["n"] >= limit:
                raise QueueFull(f"{limit} jobs are already waiting")
            jid = uuid.uuid4().hex[:12]
            c.execute(
                "INSERT INTO jobs(id,op,app,page,request,status,idem_key,created) VALUES(?,?,?,?,?,'queued',?,?)",
                (jid, op, app, page, json.dumps(request), idem_key, time.time()),
            )
            c.execute(
                "DELETE FROM jobs WHERE status IN ('done','error') AND id NOT IN "
                "(SELECT id FROM jobs ORDER BY created DESC LIMIT 200)"
            )
        return self.job(jid)  # type: ignore[return-value]

    def claim(self, worker: str, lease: float = 60, max_attempts: int = 2) -> dict[str, Any] | None:
        """Take the oldest waiting job. A running job whose lease ran out lost its worker: it is taken
        over once, then given up."""
        now = time.time()
        with self.tx() as c:
            c.execute(
                "UPDATE jobs SET status='error', error='stopped twice before finishing', finished=? "
                "WHERE status='running' AND lease_until<? AND attempts>=?",
                (now, now, max_attempts),
            )
            row = c.execute(
                "SELECT id FROM jobs WHERE status='queued' OR (status='running' AND lease_until<?) "
                "ORDER BY created LIMIT 1",
                (now,),
            ).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE jobs SET status='running', worker=?, lease_until=?, attempts=attempts+1, log='[]' WHERE id=?",
                (worker, now + lease, row["id"]),
            )
        return self.job(row["id"])

    def renew(self, jid: str, worker: str, log: list[str], lease: float = 60) -> bool:
        with self.tx() as c:
            cur = c.execute(
                "UPDATE jobs SET lease_until=?, log=? WHERE id=? AND worker=? AND status='running'",
                (time.time() + lease, json.dumps(log[-200:]), jid, worker),
            )
            return cur.rowcount == 1

    def finish(
        self, jid: str, worker: str, log: list[str], result: Any = None, error: str | None = None
    ) -> bool:
        """Only the worker that holds the job may close it."""
        with self.tx() as c:
            cur = c.execute(
                "UPDATE jobs SET status=?, log=?, result=?, error=?, finished=?, lease_until=NULL "
                "WHERE id=? AND worker=? AND status='running'",
                (
                    "error" if error else "done",
                    json.dumps(log[-200:]),
                    json.dumps(result, default=str),
                    error,
                    time.time(),
                    jid,
                    worker,
                ),
            )
            return cur.rowcount == 1

    def release(self, jid: str, worker: str) -> None:
        """Hand an unfinished job back at shutdown."""
        with self.tx() as c:
            c.execute(
                "UPDATE jobs SET status='queued', worker=NULL, lease_until=NULL, attempts=attempts-1 "
                "WHERE id=? AND worker=? AND status='running'",
                (jid, worker),
            )

    def job(self, jid: str) -> dict[str, Any] | None:
        row = self.conn().execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return _job(row) if row else None

    def jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.conn().execute("SELECT * FROM jobs ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [_job(r) for r in rows][::-1]

    # -- monitored pages -----------------------------------------------------------------------
    def site(self, app: str, page: str) -> dict[str, Any]:
        row = self.conn().execute("SELECT * FROM sites WHERE app=? AND page=?", (app, page)).fetchone()
        if row:
            return dict(row)
        return {"app": app, "page": page, "every_minutes": None, "next_at": None, "max_pages": 30,
                "canary_runs": 3, "failures": 0, "paused": None}  # fmt: skip

    def set_site(self, app: str, page: str, **changes: Any) -> dict[str, Any]:
        with self.tx() as c:
            s = {**self.site(app, page), **changes}
            c.execute(
                "INSERT OR REPLACE INTO sites(app,page,every_minutes,next_at,max_pages,canary_runs,failures,paused) "
                "VALUES(:app,:page,:every_minutes,:next_at,:max_pages,:canary_runs,:failures,:paused)",
                s,
            )
        return s

    def due(self, now: float) -> list[dict[str, Any]]:
        """Pages whose time has come and that are not already queued or running."""
        rows = self.conn().execute(
            "SELECT * FROM sites s WHERE every_minutes IS NOT NULL AND paused IS NULL AND next_at<=? AND NOT EXISTS "
            "(SELECT 1 FROM jobs j WHERE j.op='run' AND j.app=s.app AND j.page=s.page AND j.status IN ('queued','running'))",
            (now,),
        )
        return [dict(r) for r in rows.fetchall()]

    # -- runs ----------------------------------------------------------------------------------
    def add_run(self, run: dict[str, Any]) -> None:
        cols = ("id", "app", "page", "version", "at", "status", "records", "seconds", "url", "findings", "metrics",
                "data", "notes", "captured", "canary", "accepted")  # fmt: skip
        vals = [json.dumps(run.get(c), default=str) if c in RUN_JSON else run.get(c) for c in cols]
        with self.tx() as c:
            c.execute(
                f"INSERT OR REPLACE INTO runs({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals
            )

    def run(self, rid: str) -> dict[str, Any] | None:
        row = self.conn().execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        return _run(row) if row else None

    def runs(
        self, app: str, page: str, limit: int = 60, before: float | None = None, good: bool = False
    ) -> list[dict[str, Any]]:
        """Newest first. `good` keeps runs whose data was published."""
        q = "SELECT * FROM runs WHERE app=? AND page=?"
        args: list[Any] = [app, page]
        if before is not None:
            q += " AND at<?"
            args.append(before)
        if good:
            q += (
                " AND (status IN ('ok','warn') OR accepted IS NOT NULL OR json_extract(filled,'$.partial')=0)"
            )
        rows = self.conn().execute(q + " ORDER BY at DESC LIMIT ?", (*args, limit)).fetchall()
        return [_run(r) for r in rows]

    def accept_run(self, rid: str, actor: str) -> bool:
        with self.tx() as c:
            cur = c.execute(f"UPDATE runs SET accepted=? WHERE id=? AND {HELD}", (actor, rid))
            return cur.rowcount == 1

    def fill_run(self, rid: str, filled: dict[str, Any] | None) -> bool:
        """Put data read later in the place of held data, or take it away again. What was held stays stored."""
        with self.tx() as c:
            if filled is None:
                cur = c.execute("UPDATE runs SET filled=NULL WHERE id=? AND filled IS NOT NULL", (rid,))
            else:
                cur = c.execute(
                    f"UPDATE runs SET filled=? WHERE id=? AND {HELD}", (json.dumps(filled, default=str), rid)
                )
            return cur.rowcount == 1

    def forget_captures(self, app: str, page: str, keep: int) -> list[str]:
        """Mark captures beyond the newest `keep` as gone and return their ids. The run itself stays."""
        with self.tx() as c:
            rows = c.execute(
                "SELECT id FROM runs WHERE app=? AND page=? AND captured=1 ORDER BY at DESC LIMIT -1 OFFSET ?",
                (app, page, keep),
            ).fetchall()
            ids = [r["id"] for r in rows]
            c.executemany("UPDATE runs SET captured=0 WHERE id=?", [(i,) for i in ids])
        return ids

    # -- releases ------------------------------------------------------------------------------
    def open_release(self, app: str, page: str) -> dict[str, Any] | None:
        row = (
            self.conn()
            .execute(
                "SELECT * FROM releases WHERE app=? AND page=? AND state IN ('canary','watch')", (app, page)
            )
            .fetchone()
        )
        return _release(row) if row else None

    def releases(self, app: str, page: str, limit: int = 30) -> list[dict[str, Any]]:
        rows = (
            self.conn()
            .execute(
                "SELECT * FROM releases WHERE app=? AND page=? ORDER BY id DESC LIMIT ?", (app, page, limit)
            )
            .fetchall()
        )
        return [_release(r) for r in rows]

    def add_release(self, app: str, page: str, version: int, baseline: int, needed: int, at: float) -> int:
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO releases(app,page,version,baseline,state,needed,started) VALUES(?,?,?,?,'canary',?,?)",
                (app, page, version, baseline, needed, at),
            )
            return int(cur.lastrowid or 0)

    def update_release(self, rid: int, state: str, **changes: Any) -> bool:
        """`state` is the state the caller saw. Nothing happens if it has moved on since."""
        if "checks" in changes:
            changes["checks"] = json.dumps(changes["checks"], default=str)
        if "to" in changes:
            changes["state"] = changes.pop("to")
        sets = ",".join(f"{k}=?" for k in changes)
        with self.tx() as c:
            cur = c.execute(
                f"UPDATE releases SET {sets} WHERE id=? AND state=?", (*changes.values(), rid, state)
            )
            return cur.rowcount == 1

    # -- activity ------------------------------------------------------------------------------
    def note(self, app: str, page: str, actor: str, text: str, at: float | None = None) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO activity(at,app,page,actor,text) VALUES(?,?,?,?,?)",
                (at or time.time(), app, page, actor, text[:500]),
            )

    def activity(
        self, app: str | None = None, page: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM activity", []
        if app and page:
            q += " WHERE app=? AND page=?"
            args = [app, page]
        rows = self.conn().execute(q + " ORDER BY at DESC, id DESC LIMIT ?", (*args, limit)).fetchall()
        return [dict(r) for r in rows]


RUN_JSON = {"findings", "metrics", "data", "notes", "canary", "filled"}
HELD = "status='fail' AND accepted IS NULL AND filled IS NULL"
READ = ("version", "status", "records", "metrics", "data", "findings")


def _run(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for k in RUN_JSON:
        d[k] = json.loads(d[k]) if d[k] else None
    d["captured"] = bool(d["captured"])
    if d["filled"] and not d["filled"]["partial"]:  # part of the pages never stands in for all of them
        d.update({k: d["filled"][k] for k in READ})
    return d


def _release(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["checks"] = json.loads(d["checks"])
    return d


def _job(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for k in ("request", "log", "result"):
        d[k] = json.loads(d[k]) if d[k] else None
    return d
