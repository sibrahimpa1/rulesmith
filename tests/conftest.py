from __future__ import annotations

import json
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
