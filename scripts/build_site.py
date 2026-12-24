"""Build dist/: the live demo as static files, with no server behind it.

It is the app's own UI (src/rulesmith/web) with web/transport.js replaced by site/, which runs the engine in the
browser on demo_data/. Everything the demo starts from is written here by the Python code, nothing by hand.

  uv run python scripts/build_site.py
  python -m http.server -d dist
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

HOME = Path(tempfile.mkdtemp())
os.environ.update(RULESMITH_HOME=str(HOME), RULESMITH_LLM="heuristic")

from fastapi.testclient import TestClient  # noqa: E402

from rulesmith import auth, demo_seed, service  # noqa: E402
from rulesmith.adapters.scrapy import TEMPLATE  # noqa: E402
from rulesmith.analyze.heuristic import find_next_controls  # noqa: E402
from rulesmith.api import WEB_DIR, create_app  # noqa: E402
from rulesmith.config import PROJECT_ROOT, settings  # noqa: E402
from rulesmith.demo_server import DEMO_DIR  # noqa: E402
from rulesmith.dom import RSID  # noqa: E402
from rulesmith.snapshots import Snapshot, Snapshots  # noqa: E402
from rulesmith.store import Store  # noqa: E402

DIST = PROJECT_ROOT / "dist"
SITE = PROJECT_ROOT / "site"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'"
)


def next_control(snap: Snapshot, page_id: str, n: int) -> str | None:
    """The button that turned a captured page: its enabled "next" control, if another page came after it."""
    docs = snap.docs()[page_id]
    if n + 1 >= len(docs) or docs[n].url.split("#")[0] != docs[n + 1].url.split("#")[0]:
        return None
    return next((e.get(RSID) for e in find_next_controls(docs[n]) if e.get("disabled") is None), None)


def write_capture(snap: Snapshot, name: str) -> dict[str, list[str]]:
    target = DIST / "data" / name
    target.mkdir(parents=True, exist_ok=True)
    pages, shots = {}, {}
    for pid, entries in snap.pages.items():
        pages[pid] = [
            {
                "url": e["url"],
                "size": e["size"],
                "shot": bool(e["shot"]),
                "next": next_control(snap, pid, n),
                "html": gzip.decompress((snap.path / e["html"]).read_bytes()).decode(),
                "boxes": snap.boxes(pid, n),
            }
            for n, e in enumerate(entries)
        ]
        shots[pid] = [e["shot"] for e in entries]
        for e in entries:
            if e["shot"]:
                shutil.copy(snap.path / e["shot"], target / e["shot"])
    body = portable(json.dumps({"pages": pages}, separators=(",", ":"), ensure_ascii=False))
    target.with_name(f"{target.name}.json.gz").write_bytes(gzip.compress(body.encode(), 9, mtime=0))
    return shots


def portable(text: str) -> str:
    """The demo fills in its own address when it loads."""
    out = text.replace(settings().demo_url, "{demo}").replace(demo_seed.RECORDED_URL, "{demo}")
    if "127.0.0.1" in out or str(Path.home()) in out:
        raise SystemExit("a local address would end up in the demo")
    return out


def seed() -> dict[str, Any]:
    end = json.loads((demo_seed.SOURCE / "history.json").read_text())["end"]
    demo_seed.install(HOME, now=end)
    store, reg = Store(HOME / "rulesmith.db"), service.registry()
    client = TestClient(create_app(), base_url="http://127.0.0.1", headers=headers())
    pages = client.get("/api/pages").json()
    out: dict[str, Any] = {
        "end": end,
        "status": client.get("/api/status").json() | {"allow_hosts": []},
        "adapters": client.get("/api/adapters").json(),
        "scrapy": TEMPLATE,
        "pages": [], "runs": [], "releases": [], "sites": [], "index": {}, "rules": {}, "visits": {}, "shots": {},
        "activity": store.activity(),
    }  # fmt: skip
    recorded, visits = Snapshots(HOME / "snapshots"), Snapshots(demo_seed.SOURCE / "visits")
    for p in pages:
        app, page = p["app"], p["page"]
        key = f"{app}/{page}"
        cfg = service.config_for(app, page)
        schema = (
            [
                {"name": e.name, "fields": [f.model_dump(include={"name", "type", "description", "required"}) for f in e.fields]}
                for e in cfg.schema.entities
            ]
            if cfg and cfg.schema
            else []
        )  # fmt: skip
        out["pages"].append({k: p[k] for k in ("app", "page", "url", "description")} | {"schema": schema})
        idx = reg.index(app, page)
        out["index"][key] = idx
        for v in idx["versions"]:
            rs = reg.load(app, page, v["version"])
            out["rules"][f"{key}/{v['version']}"] = rs.model_dump(mode="json", exclude_none=True)
        out["sites"].append(store.site(app, page))
        out["releases"] += store.releases(app, page)
        runs = store.runs(app, page)
        for r in runs:
            r["file"] = f"captures/{r['id']}"
            out["shots"][r["file"]] = write_capture(recorded.load(app, page, r["id"]), r["file"])
        out["runs"] += runs
        later = sorted((visits.root / app / page).glob("*")) if (visits.root / app / page).is_dir() else []
        for d in later:
            name = f"captures/{app}-{d.name}"
            out["shots"][name] = write_capture(visits.load(app, page, d.name), name)
        # "Run now" reads the later days one by one; a page without any is read again as it was last time
        out["visits"][key] = [f"captures/{app}-{d.name}" for d in later] or [runs[0]["file"]]
    return out


def headers() -> dict[str, str]:
    return {"authorization": f"Bearer {next(iter(auth.tokens()))}"} if auth.tokens() else {}


def slim(js: str) -> str:
    """Leave out indentation and comment lines. No template literal may span lines, so no string can change."""
    if any("\n" in m for m in re.findall(r"`[^`]*`", js)):
        raise SystemExit("a template literal spans lines")
    return re.sub(r"^(?:[ \t]*(?://.*|/\*\*.*\*/)\n|[ \t]+)", "", js, flags=re.M)


def main() -> None:
    shutil.rmtree(DIST, ignore_errors=True)
    shutil.copytree(WEB_DIR, DIST)
    for f in SITE.glob("*.js"):
        shutil.copy(f, DIST / f.name)
    for f in DIST.glob("*.js"):
        if f.name != "icons.js":  # keeps its licence note
            f.write_text(slim(f.read_text()))
    shutil.copytree(DEMO_DIR, DIST / "demo", ignore=shutil.ignore_patterns("ground_truth", "robots.txt"))
    data = seed()
    text = portable(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    data = {"id": hashlib.sha256(text.encode()).hexdigest()[:12]} | json.loads(text)
    (DIST / "data" / "seed.json").write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    page = (DIST / "index.html").read_text().replace("/static/", "")
    page = re.sub(
        r'(<meta charset="utf-8">)',
        rf'\1\n  <meta http-equiv="Content-Security-Policy" content="{CSP}">',
        page,
    )
    (DIST / "index.html").write_text(page)
    (DIST / ".nojekyll").touch()
    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"dist/ is ready ({size / 1e6:.1f} MB; captures load when they are opened)")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
