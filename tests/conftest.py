from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

from rulesmith.analyze.generator import GenerationNotes, PageState
from rulesmith.analyze.heuristic import analyze
from rulesmith.browser import Capture
from rulesmith.dom import Doc
from rulesmith.pipeline import Exploration
from rulesmith.schema import load_schema

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"


def fixture_doc(name: str, url: str = "http://demo.test/demo/page.html") -> Doc:
    return Doc((FIX / name).read_text(), url)


def exploration(*docs: Doc) -> Exploration:
    states = [PageState([], d, analyze(d), f"s{i}") for i, d in enumerate(docs)]
    cap = Capture(url=docs[0].url, html=docs[0].html, title="fixture")
    return Exploration(url=docs[0].url, states=states, capture=cap, analyses=[s.analysis for s in states])


def schema(name: str):
    return load_schema(ROOT / "schemas" / name)


def truth(name: str) -> dict:
    return json.loads((ROOT / "demo_apps" / "ground_truth" / name).read_text())


@pytest.fixture
def notes() -> GenerationNotes:
    return GenerationNotes()


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("RULESMITH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RULESMITH_LLM", "heuristic")
    monkeypatch.setenv("RULESMITH_HOSTS", "testserver")
    for name in ("ANTHROPIC_API_KEY", "RULESMITH_TOKEN", "RULESMITH_VIEW_TOKEN", "RULESMITH_ALLOW_HOSTS"):
        monkeypatch.delenv(name, raising=False)
    yield tmp_path / "home"


@pytest.fixture
def server(monkeypatch):
    """Answers with whatever the test puts in `pages`: path to (status, html)."""
    pages = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = pages.get(self.path.split("?")[0], (404, ""))
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("RULESMITH_ALLOW_HOSTS", f"127.0.0.1:{srv.server_port}")
    yield pages, f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
