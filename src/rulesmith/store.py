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


def _job(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for k in ("request", "log", "result"):
        d[k] = json.loads(d[k]) if d[k] else None
    return d
