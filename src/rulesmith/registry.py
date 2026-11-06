"""File-based rules registry: versioned rule sets per app/page, with reports and proposals.

Layout:
  <home>/registry/<app>/<name>/v0001.json          the rule set (rulesmith/v1)
  <home>/registry/<app>/<name>/v0001.report.json   validation / repair report
  <home>/registry/<app>/<name>/v0001.png           screenshot used for highlighting
  <home>/registry/<app>/<name>/index.json          versions, status (active|proposed|retired), metrics
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rulesmith.rules.models import RuleSet

SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")


def _safe(s: str) -> str:
    return SAFE.sub("-", s).strip("-") or "default"


class Registry:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _dir(self, app: str, name: str) -> Path:
        d = self.root / _safe(app) / _safe(name)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _index(self, app: str, name: str) -> dict[str, Any]:
        f = self._dir(app, name) / "index.json"
        if f.exists():
            return json.loads(f.read_text())
        return {"app": app, "name": name, "active": None, "versions": []}

    def _write_index(self, app: str, name: str, idx: dict[str, Any]) -> None:
        (self._dir(app, name) / "index.json").write_text(json.dumps(idx, indent=2))

    def save(
        self,
        ruleset: RuleSet,
        report: dict[str, Any] | None = None,
        screenshot: bytes | None = None,
        status: str = "active",
        note: str | None = None,
        parent: int | None = None,
    ) -> RuleSet:
        idx = self._index(ruleset.app, ruleset.name)
        version = max([v["version"] for v in idx["versions"]] or [0]) + 1
        ruleset = ruleset.model_copy(update={"version": version})
        d = self._dir(ruleset.app, ruleset.name)
        stem = f"v{version:04d}"
        (d / f"{stem}.json").write_text(ruleset.model_dump_json(indent=2, exclude_none=True))
        if report is not None:
            (d / f"{stem}.report.json").write_text(json.dumps(report, indent=2, default=str))
        if screenshot:
            (d / f"{stem}.png").write_bytes(screenshot)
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
        }
        if status == "active":
            for v in idx["versions"]:
                if v["status"] == "active":
                    v["status"] = "retired"
            idx["active"] = version
        idx["versions"].append(entry)
        self._write_index(ruleset.app, ruleset.name, idx)
        return ruleset

    def promote(self, app: str, name: str, version: int) -> None:
        idx = self._index(app, name)
        for v in idx["versions"]:
            if v["version"] == version:
                v["status"] = "active"
            elif v["status"] == "active":
                v["status"] = "retired"
        idx["active"] = version
        self._write_index(app, name, idx)

    def load(self, app: str, name: str, version: int | None = None) -> RuleSet:
        idx = self._index(app, name)
        v = version or idx.get("active") or max([x["version"] for x in idx["versions"]] or [0])
        if not v:
            raise FileNotFoundError(f"no rules registered for {app}/{name}")
        return RuleSet.model_validate_json((self._dir(app, name) / f"v{v:04d}.json").read_text())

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
