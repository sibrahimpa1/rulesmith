"""Captured pages kept after every monitored run: HTML, element boxes and a picture of each page.

Everything the workbench does (previews, impact, strength) runs on these, so nothing is fetched twice.
Pages are stored as data. The UI only ever shows the picture, never the captured HTML.
"""

from __future__ import annotations

import gzip
import json
import re
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from rulesmith.browser import Capture
from rulesmith.dom import Doc
from rulesmith.registry import _safe, write_atomic

ID = re.compile(r"^[A-Za-z0-9-]{1,40}$")
MAX_HTML = 12 * 1024 * 1024


@dataclass
class Snapshot:
    id: str
    path: Path
    meta: dict[str, Any]

    @property
    def pages(self) -> dict[str, list[dict[str, Any]]]:
        return self.meta["pages"]

    def docs(self) -> dict[str, list[Doc]]:
        return _docs(str(self.path))

    def boxes(self, page_id: str, n: int) -> dict[str, list[int]]:
        return _boxes(str(self.path), page_id, n)

    def shot(self, page_id: str, n: int) -> Path | None:
        entry = self.meta["pages"].get(page_id, [])
        if not 0 <= n < len(entry) or not entry[n]["shot"]:
            return None
        f = self.path / entry[n]["shot"]
        return f if f.exists() else None


@lru_cache(maxsize=48)
def _docs(path: str) -> dict[str, list[Doc]]:
    root = Path(path)
    meta = json.loads((root / "meta.json").read_text())
    return {
        pid: [Doc(gzip.decompress((root / e["html"]).read_bytes()).decode(), e["url"]) for e in entries]
        for pid, entries in meta["pages"].items()
    }


@lru_cache(maxsize=128)
def _boxes(path: str, page_id: str, n: int) -> dict[str, list[int]]:
    root = Path(path)
    entry = json.loads((root / "meta.json").read_text())["pages"][page_id][n]
    return json.loads(gzip.decompress((root / entry["boxes"]).read_bytes()))


class Snapshots:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _dir(self, app: str, page: str, sid: str) -> Path:
        if not ID.match(sid):
            raise FileNotFoundError("no such snapshot")
        return self.root / _safe(app) / _safe(page) / sid

    def save(self, app: str, page: str, sid: str, shots: dict[str, list[Capture]]) -> Snapshot:
        final = self._dir(app, page, sid)
        tmp = final.with_name(f".{sid}.tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        pages: dict[str, list[dict[str, Any]]] = {}
        for k, (pid, caps) in enumerate(shots.items()):
            for n, c in enumerate(caps):
                stem = f"p{k}-{n}"
                html = c.html.encode()[:MAX_HTML]
                (tmp / f"{stem}.html.gz").write_bytes(gzip.compress(html, mtime=0))
                boxes = {i: [round(v) for v in b] for i, b in c.boxes.items()}
                (tmp / f"{stem}.boxes.gz").write_bytes(
                    gzip.compress(json.dumps(boxes, separators=(",", ":")).encode(), mtime=0)
                )
                if c.screenshot:
                    (tmp / f"{stem}.jpg").write_bytes(c.screenshot)
                pages.setdefault(pid, []).append(
                    {
                        "url": c.url,
                        "title": c.title[:200],
                        "size": list(c.size),
                        "html": f"{stem}.html.gz",
                        "boxes": f"{stem}.boxes.gz",
                        "shot": f"{stem}.jpg" if c.screenshot else None,
                    }
                )
        meta = {"id": sid, "app": app, "page": page, "pages": pages}
        write_atomic(tmp / "meta.json", json.dumps(meta))
        shutil.rmtree(final, ignore_errors=True)
        tmp.rename(final)
        return Snapshot(sid, final, meta)

    def load(self, app: str, page: str, sid: str) -> Snapshot:
        d = self._dir(app, page, sid)
        f = d / "meta.json"
        if not f.exists():
            raise FileNotFoundError("this capture is no longer stored")
        return Snapshot(sid, d, json.loads(f.read_text()))

    def delete(self, app: str, page: str, sid: str) -> None:
        shutil.rmtree(self._dir(app, page, sid), ignore_errors=True)
