"""File-based rules registry: versioned rule sets per app/page, with reports and proposals.

Layout:
  <home>/registry/<app>/<name>/v0001.json          the rule set (rulesmith/v1)
  <home>/registry/<app>/<name>/v0001.report.json   validation / repair report
  <home>/registry/<app>/<name>/v0001.png           screenshot used for highlighting
  <home>/registry/<app>/<name>/index.json          versions, status (active|proposed|retired), metrics
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rulesmith.rules.models import RuleSet

SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")


def _safe(s: str) -> str:
    # no leading dots: "..", ".git" and friends must never name a folder
    return SAFE.sub("-", s).strip("-.")[:100] or "default"


def write_atomic(path: Path, data: str | bytes) -> None:
    """Readers see the old file or the new one, never half of it."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data.encode() if isinstance(data, str) else data)
    os.replace(tmp, path)


class VersionConflict(RuntimeError):
    """Someone else changed the active version in the meantime."""


_thread_lock = threading.RLock()


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Serialise index updates between threads and between processes (the CLI next to the server)."""
    with _thread_lock, open(path, "a+") as f:
        try:
            import fcntl
        except ImportError:  # Windows: threads only
            yield
            return
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


class Registry:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _dir(self, app: str, name: str) -> Path:
        return self.root / _safe(app) / _safe(name)

    def _lock(self) -> contextlib.AbstractContextManager[None]:
        return file_lock(self.root / ".lock")

    def _index(self, app: str, name: str) -> dict[str, Any]:
        f = self._dir(app, name) / "index.json"
        if f.exists():
            return json.loads(f.read_text())
        return {"app": app, "name": name, "active": None, "versions": []}

    def _write_index(self, app: str, name: str, idx: dict[str, Any]) -> None:
        write_atomic(self._dir(app, name) / "index.json", json.dumps(idx, indent=2))

    def save(
        self,
        ruleset: RuleSet,
        report: dict[str, Any] | None = None,
        screenshot: bytes | None = None,
        status: str = "active",
        note: str | None = None,
        parent: int | None = None,
        op_id: str | None = None,
    ) -> RuleSet:
        """Store a new version. With `op_id`, repeating the same operation returns the version it already
        made, so a job that is run again after a crash does not create duplicates."""
        with self._lock():
            idx = self._index(ruleset.app, ruleset.name)
            done = next((v["version"] for v in idx["versions"] if op_id and v.get("op_id") == op_id), None)
            if done:
                return self.load(ruleset.app, ruleset.name, done)
            version = max([v["version"] for v in idx["versions"]] or [0]) + 1
            ruleset = ruleset.model_copy(update={"version": version})
            d = self._dir(ruleset.app, ruleset.name)
            d.mkdir(parents=True, exist_ok=True)
            stem = f"v{version:04d}"
            write_atomic(d / f"{stem}.json", ruleset.model_dump_json(indent=2, exclude_none=True))
            if report is not None:
                write_atomic(d / f"{stem}.report.json", json.dumps(report, indent=2, default=str))
            if screenshot:
                write_atomic(d / f"{stem}.png", screenshot)
            entry = {
                "version": version,
                "status": status,
                "created": datetime.now(UTC).isoformat(timespec="seconds"),
                "engine": ruleset.generator.engine,
                "repaired": ruleset.generator.repaired,
                "accuracy": (report or {}).get("validation", {}).get("accuracy"),
                "mode": (report or {}).get("validation", {}).get("mode"),
                "note": note,
                "parent": parent,
                "op_id": op_id,
            }
            if status == "active":
                for v in idx["versions"]:
                    if v["status"] == "active":
                        v["status"] = "retired"
                idx["active"] = version
            idx["versions"].append(entry)
            self._write_index(ruleset.app, ruleset.name, idx)
            return ruleset

    def promote(self, app: str, name: str, version: int, expected: int | None = None) -> None:
        """Make `version` active. `expected` is the active version the caller decided on."""
        with self._lock():
            idx = self._index(app, name)
            if version not in {v["version"] for v in idx["versions"]}:
                raise FileNotFoundError(f"{app}/{name} has no version {version}")
            if expected is not None and idx.get("active") != expected:
                raise VersionConflict(f"v{idx.get('active')} is active now, not v{expected}")
            for v in idx["versions"]:
                if v["version"] == version:
                    v["status"] = "active"
                elif v["status"] == "active":
                    v["status"] = "retired"
            idx["active"] = version
            self._write_index(app, name, idx)

    def set_status(self, app: str, name: str, version: int, status: str) -> None:
        with self._lock():
            idx = self._index(app, name)
            for v in idx["versions"]:
                if v["version"] == version and v["status"] != "active":
                    v["status"] = status
            self._write_index(app, name, idx)

    def load(self, app: str, name: str, version: int | None = None) -> RuleSet:
        idx = self._index(app, name)
        v = version or idx.get("active") or max([x["version"] for x in idx["versions"]] or [0])
        if not v:
            raise FileNotFoundError(f"no rules registered for {app}/{name}")
        f = self._dir(app, name) / f"v{v:04d}.json"
        if not f.exists():
            raise FileNotFoundError(f"{app}/{name} has no version {v}")
        return RuleSet.model_validate_json(f.read_text())

    def report(self, app: str, name: str, version: int) -> dict[str, Any] | None:
        f = self._dir(app, name) / f"v{version:04d}.report.json"
        return json.loads(f.read_text()) if f.exists() else None

    def screenshot_path(self, app: str, name: str, version: int) -> Path | None:
        f = self._dir(app, name) / f"v{version:04d}.png"
        return f if f.exists() else None

    def entries(self) -> list[dict[str, Any]]:
        out = []
        for f in sorted(self.root.glob("*/*/index.json")):
            idx = json.loads(f.read_text())
            if idx["versions"]:
                out.append(idx)
        return out

    def index(self, app: str, name: str) -> dict[str, Any]:
        return self._index(app, name)
