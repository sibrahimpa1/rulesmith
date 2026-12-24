"""Install the bundled demo history: two weeks of runs on the fictional sites, recorded by scripts/build_demo.py.

Used by `rulesmith serve` when nothing has been stored yet. Dates are moved so the last run is recent.
RULESMITH_SEED=0 turns it off.
"""

from __future__ import annotations

import gzip
import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from rulesmith.config import PROJECT_ROOT, settings
from rulesmith.registry import Registry
from rulesmith.store import Store

SOURCE = PROJECT_ROOT / "demo_data"
RECORDED_URL = "http://127.0.0.1:8640/demo"
TABLES = ("runs", "releases", "sites", "activity")
TIMES = {"at", "started", "ended", "next_at"}


def install(home: Path | None = None, now: float | None = None) -> bool:
    home = home or settings().home
    if os.environ.get("RULESMITH_SEED") == "0" or not (SOURCE / "history.json").exists():
        return False
    if Registry(home / "registry").entries():
        return False
    url = settings().demo_url
    history = json.loads((SOURCE / "history.json").read_text().replace(RECORDED_URL, url))
    shift = (now or time.time()) - history["end"]
    for f in sorted(SOURCE.rglob("*")):
        if not f.is_file() or f.name == "history.json" or "visits" in f.relative_to(SOURCE).parts[:1]:
            continue
        data = f.read_bytes()
        if f.suffix == ".json":
            text = data.decode().replace(RECORDED_URL, url)
            data = (_shift_index(text, shift) if f.name == "index.json" else text).encode()
        elif f.name.endswith(".html.gz") and url != RECORDED_URL:
            data = gzip.compress(gzip.decompress(data).replace(RECORDED_URL.encode(), url.encode()), mtime=0)
        target = home / f.relative_to(SOURCE)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    store = Store(home / "rulesmith.db")
    with store.tx() as c:
        for table in TABLES:
            for row in history[table]:
                row = {
                    k: v + shift if k in TIMES and v else _shift_checks(k, v, shift) for k, v in row.items()
                }
                cols = ",".join(row)
                c.execute(
                    f"INSERT OR REPLACE INTO {table}({cols}) VALUES({','.join('?' * len(row))})",
                    list(row.values()),
                )
    return True


def _shift_checks(key: str, value: object, shift: float) -> object:
    if key not in {"checks", "canary"} or not isinstance(value, str):
        return value
    data = json.loads(value)
    for item in data if isinstance(data, list) else [data] if data else []:
        item["at"] += shift
    return json.dumps(data)


def _shift_index(text: str, shift: float) -> str:
    idx = json.loads(text)
    for v in idx["versions"]:
        v["created"] = (
            (datetime.fromisoformat(v["created"]) + timedelta(seconds=shift))
            .astimezone(UTC)
            .isoformat(timespec="seconds")
        )
    return json.dumps(idx, indent=2)
