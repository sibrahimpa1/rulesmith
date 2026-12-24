"""Record demo_data/: two simulated weeks on the bundled fictional sites, made by the real pipeline.

Nothing here is written by hand except the story: when the store changes, which edits a person makes and
when they start a canary. Runs, findings, held data, the rollback and the promotion are what the code did.

  uv run python scripts/build_demo.py [port]
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

os.environ["RULESMITH_LLM"] = "heuristic"
HOME = Path(tempfile.mkdtemp())
os.environ["RULESMITH_HOME"] = str(HOME)

from rulesmith import monitor, service, workbench  # noqa: E402
from rulesmith.config import PROJECT_ROOT, load_apps  # noqa: E402
from rulesmith.demo_seed import RECORDED_URL, SOURCE, TABLES  # noqa: E402
from rulesmith.demo_server import serve_demo  # noqa: E402
from rulesmith.store import Store  # noqa: E402

DAY = 86400
END = datetime(2026, 12, 1, 6, 0, tzinfo=UTC).timestamp()
LAST = 13


def stamp(app: str, page: str, at: float) -> None:
    """Versions saved just now were saved on the simulated day."""
    f = service.registry().root / app / page / "index.json"
    idx = json.loads(f.read_text())
    seen = json.loads((HOME / "stamped.json").read_text()) if (HOME / "stamped.json").exists() else {}
    for v in idx["versions"]:
        key = f"{app}/{page}/{v['version']}"
        seen.setdefault(key, datetime.fromtimestamp(at, UTC).isoformat(timespec="seconds"))
        v["created"] = seen[key]
    f.write_text(json.dumps(idx, indent=2))
    (HOME / "stamped.json").write_text(json.dumps(seen))


def generate(app: str, page: str, at: float, url: str | None = None) -> None:
    t = service.target_from_config(app, page)
    if url:
        t.url, t.ground_truth = url, None
    service.do_generate(t, progress=lambda _: None)
    stamp(app, page, at)


def fathom(store: Store, base: str) -> None:
    app, page = "fathom-chandlery", "parts"
    url = f"{base}/chandlery/index.html"

    def at(day: float) -> float:
        return END - (LAST - day) * DAY

    def edit(version: int, edits: list, when: float) -> int:
        v = workbench.save_draft(store, app, page, version, edits, "editor", None, None)["version"]
        stamp(app, page, when)
        return v

    generate(app, page, at(0) - 1800, f"{url}?day=0")
    store.set_site(app, page, every_minutes=1440, next_at=END + DAY)
    for day in range(LAST + 1):
        res = monitor.run_site(store, app, page, f"fathom-{day:02d}", now=at(day), url=f"{url}?day={day}")
        rel = store.open_release(app, page)
        print(day, res, rel and (rel["version"], rel["state"], rel["passed"]))
        if day == 4:  # a tidy-looking edit that leans on a single test id
            v = edit(1, [workbench.Edit(target="field", entity="parts", field="stock",
                                        selectors=[{"css": '[data-testid="stock"]'}])], at(4) + 7200)  # fmt: skip
            monitor.start_release(store, app, page, v, "editor", now=at(4) + 7260)
        if day == 7:  # price has been on its fallback since the store renamed things on day 6
            snap = monitor.snapshots().load(app, page, "fathom-07")
            rs = service.registry().load(app, page)
            best = {
                n: workbench.harden(rs, snap, "parts", n)["choices"][0] for n in ("price", "brand", "stock")
            }
            v = edit(1, [workbench.Edit(target="field", entity="parts", field=n, selectors=c["selectors"])
                         for n, c in best.items()], at(7) + 10800)  # fmt: skip
            monitor.start_release(store, app, page, v, "editor", now=at(7) + 10860)
    # notes written "now" by the calls above belong to the simulated day
    with store.tx() as c:
        for text, day in (("Saved v2%", 4.08), ("Saved v3%", 7.12)):
            c.execute("UPDATE activity SET at=? WHERE app=? AND text LIKE ?", (at(day), app, text))


def others(store: Store) -> None:
    for name, app in load_apps().items():
        if name == "fathom-chandlery" or not app.listed:
            continue
        for p in app.pages:
            generate(name, p.id, END - 3 * DAY - 3600)
            store.set_site(name, p.id, every_minutes=1440, next_at=END + DAY + 600)
            for k in range(2):
                r = monitor.run_site(store, name, p.id, f"{name}-{p.id}-{k}", now=END - (1 - k) * DAY + 600)
                print(name, p.id, r)


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8640
    with serve_demo(port) as base:
        os.environ["RULESMITH_DEMO_URL"] = base
        store = Store(HOME / "rulesmith.db")
        fathom(store, base)
        others(store)
        for part in ("registry", "snapshots"):  # visits/ is recorded by record_visits.py
            shutil.rmtree(SOURCE / part, ignore_errors=True)
        history: dict = {"end": END + 1800}
        for t in TABLES:
            history[t] = [dict(r) for r in store.conn().execute(f"SELECT * FROM {t} ORDER BY rowid")]
        for part in ("registry", "snapshots"):
            for f in (HOME / part).rglob("*"):
                if f.is_file() and not f.name.startswith(".") and f.suffix != ".png":
                    to = SOURCE / f.relative_to(HOME)
                    to.parent.mkdir(parents=True, exist_ok=True)
                    data = f.read_bytes()
                    if f.suffix == ".json":
                        data = data.replace(base.encode(), RECORDED_URL.encode())
                    to.write_bytes(data)
        text = json.dumps(history, indent=1).replace(base, RECORDED_URL)
        (SOURCE / "history.json").write_text(text + "\n")
    shutil.rmtree(HOME)
    size = sum(f.stat().st_size for f in SOURCE.rglob("*") if f.is_file())
    print(f"{SOURCE.relative_to(PROJECT_ROOT)}: {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
