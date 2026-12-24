"""The live demo and the server side by side: the same request goes to both and the answers must be the same."""

from __future__ import annotations

import functools
import http.server
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from rulesmith import demo_seed, monitor
from rulesmith.api import create_app
from rulesmith.config import PROJECT_ROOT

CLOCK = {"at", "started", "ended", "next_at", "last_at", "created", "finished", "seconds"}
PARTS = "/api/pages/fathom-chandlery/parts"


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_: Any) -> None: ...


class StaticSite:
    """dist/ behind a server of plain files: under /rulesmith/ as on GitHub Pages, or at the root."""

    def __init__(self, folder: Path | None = None) -> None:
        subprocess.run([sys.executable, "scripts/build_site.py"], cwd=PROJECT_ROOT, check=True)
        if folder:
            (folder / "rulesmith").symlink_to(PROJECT_ROOT / "dist")
        http.server.ThreadingHTTPServer.request_queue_size = 64  # a browser opens many connections at once
        handler = functools.partial(_Quiet, directory=str(folder or PROJECT_ROOT / "dist"))
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.url = f"http://{self.host}/{'rulesmith/' if folder else ''}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def plain(x: Any, drop: frozenset[str] = frozenset()) -> Any:
    """Without clock readings; 12.0 and 12 are one number, as they are in JavaScript."""
    if isinstance(x, dict):
        return {k: plain(v, drop) for k, v in x.items() if k not in CLOCK and k not in drop}
    if isinstance(x, list):
        return [plain(v, drop) for v in x]
    if isinstance(x, float):
        return int(x) if x.is_integer() else round(x, 9)
    return x


def difference(a: Any, b: Any, at: str = "") -> str:
    """Where two answers part, for a readable failure."""
    if isinstance(a, dict) and isinstance(b, dict):
        for k in [*a, *[k for k in b if k not in a]]:
            if k not in a or k not in b:
                return f"{at}.{k}: only in {'server' if k in a else 'demo'}"
            if d := difference(a[k], b[k], f"{at}.{k}"):
                return d
        return ""
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return next((d for i in range(len(a)) if (d := difference(a[i], b[i], f"{at}[{i}]"))), "")
    return "" if a == b and isinstance(a, bool) == isinstance(b, bool) else f"{at}: server {a!r}, demo {b!r}"


class Twin:
    def __init__(self, page: Any, site: StaticSite, monkeypatch: Any) -> None:
        monkeypatch.setenv("RULESMITH_DEMO_URL", f"{site.url}demo")
        assert demo_seed.install()
        app = create_app()
        self.asked = 0
        self.page, self.store, self.client = page, app.state.store, TestClient(app)
        page.goto(f"{site.url}demo/robots.html")  # same origin, without the UI running
        page.set_content(f'<base href="{site.url}">')
        self.call = page.evaluate_handle(
            """async (base) => {
              const { request, link } = await import(base + "transport.js");
              return { link, ask: async (path, method, body, key) => {
                const r = await request(path, { method, body: body === null ? undefined : JSON.stringify(body), headers: key ? { "idempotency-key": key } : {} });
                return [r.status, await r.json()];
              } };
            }""",
            site.url,
        )

    def demo(self, path: str, body: Any = None, method: str | None = None, key: str | None = None) -> Any:
        method = method or ("GET" if body is None else "POST")
        return self.call.evaluate("(c, a) => c.ask(...a)", [path, method, body, key])

    def server(self, path: str, body: Any = None, method: str | None = None, key: str | None = None) -> Any:
        method = method or ("GET" if body is None else "POST")
        r = self.client.request(method, path, json=body, headers={"idempotency-key": key} if key else {})
        return [r.status_code, r.json()]

    def link(self, path: str) -> str:
        """The file behind a download link of the demo."""
        return self.call.evaluate("async (c, p) => (await fetch(c.link(p))).text()", path)

    def same(self, path: str, body: Any = None, method: str | None = None, key: str | None = None,
             drop: frozenset[str] = frozenset()) -> Any:  # fmt: skip
        a, b = self.server(path, body, method, key), self.demo(path, body, method, key)
        self.asked += 1
        if a[0] == b[0] == 422:
            return a[1]  # the server lists what is wrong with a request, the demo says it in one sentence
        where = difference(plain(a, drop), plain(b, drop))
        assert not where, f"{method or ''} {path} {json.dumps(body)[:200]}\n{where}"
        return a[1]

    def visit(self, app: str, page: str, path: str | None = None) -> Any:
        """A real browser visits the fictional site while the demo reads its stored capture of the same page."""
        [_, job] = self.demo("/api/jobs", {"op": "run", "app": app, "page": page})
        while job["status"] == "running":
            self.page.wait_for_timeout(50)
            [_, job] = self.demo(f"/api/jobs/{job['id']}")
        assert job["status"] == "done", job["error"]
        url = self.page.evaluate("document.baseURI") + path if path else None
        with ThreadPoolExecutor(1) as pool:  # Playwright runs one browser per thread
            out = pool.submit(monitor.run_site, self.store, app, page, job["id"], url=url).result()
        assert plain(out) == plain(job["result"])
        return out
