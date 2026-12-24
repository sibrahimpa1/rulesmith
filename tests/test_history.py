# ruff: noqa: F811  (fixtures are imported by name)
"""Held visits read again from their stored pages, and every record over time."""

import csv
import io
import sqlite3

import pytest
from fastapi.testclient import TestClient

from rulesmith import history, monitor, workbench
from rulesmith.api import create_app
from rulesmith.registry import Registry
from rulesmith.store import SCHEMA, Store

from .test_monitoring import BASE, NOW, REF, rules, seeded, snap, visit  # noqa: F401


@pytest.fixture
def repaired(seeded):
    """v4 reads the new design and is active."""
    edits = [
        workbench.Edit.model_validate(e)
        for e in workbench.auto_repair(seeded, rules(3), snap("fathom-13"))["edits"]
    ]
    v = workbench.save_draft(seeded, *REF, 3, edits, "editor", None, None)["version"]
    monitor.activate(seeded, *REF, v, "editor")
    return v


def states(store):
    return {v["run"]: v["state"] for v in history.timeline(store, *REF)["visits"]}


def test_nothing_is_filled_while_no_rules_can_read_the_page(seeded):
    out = history.fill_gaps(seeded, *REF, "editor")
    assert out["filled"] == [] and [x["run"] for x in out["left"]] == ["fathom-09", "fathom-13"]


def test_a_new_version_nobody_released_is_not_used(seeded, repaired):
    monitor.activate(seeded, *REF, 3, "editor")
    Registry(monitor.service.settings().home / "registry").set_status(*REF, repaired, "proposed")
    assert history.fill_gaps(seeded, *REF, "editor")["filled"] == []


def test_a_held_visit_is_read_again_and_wrong_prices_stay_out(seeded, repaired):
    out = history.fill_gaps(seeded, *REF, "editor", now=NOW)
    assert out["filled"] == [{"run": "fathom-13", "version": repaired, "records": 12, "partial": True}]
    assert out["left"][0]["run"] == "fathom-09" and "3 times" in out["left"][0]["reason"]
    t = history.timeline(seeded, *REF)
    assert t["field"] == "price" and len(t["visits"]) == 14 and t["total"] == 24
    assert states(seeded)["fathom-13"] == "partial" and states(seeded)["fathom-09"] == "held"
    shackle = next(r for r in t["records"] if r["key"] == "FC-2043")
    assert shackle["values"][9] is None and shackle["values"][12] == 11.9 and shackle["values"][13]
    assert history.fill_gaps(seeded, *REF, "editor")["filled"] == []  # twice changes nothing


def test_half_a_page_list_never_replaces_the_last_good_data(seeded, repaired):
    history.fill_gaps(seeded, *REF, "editor")
    assert monitor.published(seeded, *REF)["id"] == "fathom-12"
    assert seeded.run("fathom-13")["status"] == "fail"
    assert "fathom-13" not in {r["id"] for r in seeded.runs(*REF, good=True)}


def test_a_whole_visit_becomes_the_published_data_and_can_be_taken_back(seeded, visit, repaired):
    """The site shows its usual design, but broken rules were active that day."""
    broken = workbench.Edit(target="container", entity="parts", selectors=[{"css": "p.nothing"}])
    bad = workbench.save_draft(seeded, *REF, repaired, [broken], "editor", None, None)["version"]
    monitor.activate(seeded, *REF, bad, "editor")
    assert visit("fathom-12", rid="held")["status"] == "fail"
    monitor.activate(seeded, *REF, 3, "editor")
    before = seeded.run("held")
    out = history.fill_gaps(seeded, *REF, "editor")
    assert {"run": "held", "version": 3, "records": 24, "partial": False} in out["filled"]
    assert monitor.published(seeded, *REF)["id"] == "held"
    now = seeded.run("held")
    assert now["status"] in {"ok", "warn"} and now["version"] == 3 and len(now["data"]["parts"]) == 24
    assert not seeded.accept_run("held", "editor")
    assert seeded.fill_run("held", None) and not seeded.fill_run("held", None)
    assert seeded.run("held") == before
    assert monitor.published(seeded, *REF)["id"] == "fathom-12"


def test_a_published_visit_is_never_overwritten(seeded, repaired):
    assert not seeded.fill_run("fathom-12", {"partial": False})
    assert seeded.accept_run("fathom-09", "editor")
    assert not seeded.fill_run("fathom-09", {"partial": False})


def test_history_over_http(seeded, repaired):
    c = TestClient(create_app())
    assert c.post(f"{BASE}/fill").json()["filled"][0]["run"] == "fathom-13"
    listed = c.get(BASE).json()["runs"][0]
    assert listed["filled"]["version"] == repaired and listed["filled"]["reason"].startswith("parts: Nothing")
    lines = list(csv.DictReader(io.StringIO(c.get(f"{BASE}/history?format=csv").text)))
    assert len(lines) == 12 * 24 + 12
    assert lines[0]["source"] == "published" and lines[-1]["source"] == "partial"
    assert lines[0]["visited"].endswith("Z") and lines[0]["sku"]
    stock = c.get(f"{BASE}/history?field=stock").json()
    assert stock["field"] == "stock" and stock["records"][0]["values"][0] is not None
    for bad in ("field=nope", "entity=nope"):
        assert c.get(f"{BASE}/history?{bad}").status_code == 404
    assert c.get("/api/pages/nope/nope/history").status_code == 404
    assert c.delete(f"{BASE}/runs/fathom-13/fill").status_code == 200
    assert c.delete(f"{BASE}/runs/fathom-13/fill").status_code == 409
    assert c.delete("/api/pages/northwind-shop/catalog/runs/fathom-13/fill").status_code == 404


def test_viewer_cannot_fill(seeded, monkeypatch):
    monkeypatch.setenv("RULESMITH_TOKEN", "editor-token-0123456789")
    monkeypatch.setenv("RULESMITH_VIEW_TOKEN", "viewer-token-0123456789")
    c = TestClient(create_app(), headers={"authorization": "Bearer viewer-token-0123456789"})
    assert c.get(f"{BASE}/history").status_code == 200
    assert c.post(f"{BASE}/fill").status_code == 403


def test_every_demo_page_has_a_history(seeded):
    for app, page, name in (
        ("northwind-shop", "catalog", "product"),
        ("northwind-ops", "dashboard", None),
        ("pipeline-crm", "contact", "contact"),
    ):
        t = history.timeline(seeded, app, page, name)
        assert t["records"] and all(len(r["values"]) == len(t["visits"]) for r in t["records"])


def test_a_database_from_before_opens(tmp_path):
    old = tmp_path / "old.db"
    with sqlite3.connect(old) as c:
        c.executescript(SCHEMA.replace(", filled TEXT", ""))
        c.execute(
            "INSERT INTO runs(id,app,page,version,at,status,records,seconds,findings,metrics,data) "
            "VALUES('a','x','y',1,1,'ok',0,0,'[]','{}','{}')"
        )
    for _ in range(2):
        assert Store(old).run("a")["filled"] is None
