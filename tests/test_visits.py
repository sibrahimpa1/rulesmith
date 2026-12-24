# ruff: noqa: F811  (fixtures are imported by name)
"""What happens around a visit: the site is down, someone clicks at the same moment, the queue is full."""

import asyncio
import json
import sys
import types

import pytest
from playwright.async_api import async_playwright
from typer.testing import CliRunner

from rulesmith import monitor, service
from rulesmith.adapters import get_adapter
from rulesmith.browser import Browser, BrowserError
from rulesmith.cli import app as cli
from rulesmith.demo_server import serve_demo
from rulesmith.engine import run_ruleset
from rulesmith.rules.models import RuleSet
from rulesmith.store import QueueFull

from .conftest import ROOT
from .test_monitoring import NOW, REF, canary, edit, seeded, visit  # noqa: F401
from .test_wrong_values import shop


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(service, "Browser", lambda **k: Browser(min_delay=0, **k))


@pytest.mark.browser
def test_a_site_that_is_down_is_a_failed_visit_and_not_a_rules_problem(seeded, server, quiet):
    pages, base = server
    pages["/parts"] = (500, "<h1>Internal error</h1>")
    published = monitor.published(seeded, *REF)["id"]
    seeded.set_site(*REF, every_minutes=60, next_at=NOW)
    with pytest.raises(BrowserError, match="500"):
        monitor.run_site(seeded, *REF, "down", url=f"{base}/parts", now=NOW)
    run, site = seeded.run("down"), seeded.site(*REF)
    assert run["status"] == "error" and run["findings"] == []
    assert site["failures"] == 1 and site["next_at"] > NOW
    assert monitor.published(seeded, *REF)["id"] == published


@pytest.mark.browser
def test_a_canary_is_not_rejected_because_the_site_was_down(seeded, server, canary, quiet):
    pages, base = server
    pages["/parts"] = (500, "<h1>Internal error</h1>")
    canary(edit("name", css="h2 > a"))
    with pytest.raises(BrowserError):
        monitor.run_site(seeded, *REF, "down", url=f"{base}/parts", now=NOW)
    rel = seeded.open_release(*REF)
    assert rel and rel["state"] == "canary" and rel["checks"] == []


@pytest.mark.browser
def test_a_site_that_cannot_be_reached_is_recorded_and_backs_off(seeded, quiet, monkeypatch):
    monkeypatch.setenv("RULESMITH_ALLOW_HOSTS", "127.0.0.1:9899")
    seeded.set_site(*REF, every_minutes=60, next_at=NOW)
    with pytest.raises(BrowserError, match=r"127\.0\.0\.1:9899 could not be reached"):
        monitor.run_site(seeded, *REF, "gone", url="https://127.0.0.1:9899/parts", now=NOW)
    assert seeded.run("gone")["status"] == "error" and seeded.site(*REF)["failures"] == 1


@pytest.mark.browser
def test_an_app_that_answers_404_and_still_shows_its_records_is_read(server):
    pages, base = server
    pages["/list"] = (404, "<body><ul><li><b>a</b><i>5</i></li></ul></body>")
    with Browser(min_delay=0) as b:
        run = run_ruleset(shop("id"), b, url=f"{base}/list", screenshot=False)
    assert run.refused is None and len(run.entities["items"].records) == 1


# ------------------------------------------------------------------------------- two people at once


def test_stopping_a_canary_during_its_last_visit_stops_it(seeded, visit, canary, monkeypatch):
    canary(edit("name", css="h2 > a"), needed=1)
    judge = monitor.judge

    def slow(*a, **k):
        res = judge(*a, **k)
        monitor.stop_release(seeded, *REF, "editor")  # clicked while the visit was running
        return res

    monkeypatch.setattr(monitor, "judge", slow)
    assert visit("fathom-12")["version"] == 3
    assert service.registry().index(*REF)["active"] == 3
    assert seeded.releases(*REF)[0]["state"] == "cancelled"


def test_a_run_of_another_version_does_not_settle_a_release(seeded, visit, canary):
    canary(edit("name", css="h2 > a"), needed=1)
    visit("fathom-12")
    assert seeded.open_release(*REF)["state"] == "watch"
    service.registry().promote(*REF, 3)
    visit("fathom-12")
    rel = seeded.releases(*REF)[0]
    assert rel["state"] == "cancelled" and "v3" in rel["reason"]


def test_two_canaries_started_at_once_give_one_and_a_clear_answer(seeded, canary, monkeypatch):
    v = canary(edit("name", css="h2 > a"))
    monitor.stop_release(seeded, *REF, "editor")
    judge = monitor.judge

    def slow(*a, **k):
        monkeypatch.setattr(monitor, "judge", judge)
        monitor.start_release(seeded, *REF, v, "someone else")
        return judge(*a, **k)

    monkeypatch.setattr(monitor, "judge", slow)
    with pytest.raises(monitor.VersionConflict, match="another version is being released"):
        monitor.start_release(seeded, *REF, v, "editor")


def test_the_command_line_does_not_switch_versions_under_a_canary(seeded, canary):
    canary(edit("name", css="h2 > a"))
    out = CliRunner().invoke(cli, ["registry", "promote", *REF, "1"])
    assert out.exit_code == 1 and "canary is running" in out.output
    assert service.registry().index(*REF)["active"] == 3


def test_a_full_queue_delays_a_page_but_does_not_skip_it(seeded):
    queued = []

    def submit(app, page):
        if not queued:
            queued.append(None)
            raise QueueFull("50 jobs are already waiting")
        queued.append((app, page))

    with seeded.tx() as c:
        c.execute("UPDATE sites SET every_minutes=NULL")
    for ref in (REF, ("northwind-shop", "catalog")):
        seeded.set_site(*ref, every_minutes=1440, next_at=NOW)
    monitor.Scheduler(seeded, submit).step(NOW)
    assert len(queued) == 2  # the other page was still queued
    assert len(seeded.due(NOW + 600)) == 1  # and this one is tried again soon


# ------------------------------------------------------------------------------- exports


def spider(rs, monkeypatch):
    """The exported file, loaded with a stand-in for Scrapy itself."""
    fake = types.ModuleType("scrapy")
    fake.Spider = object
    fake.Request = lambda url, **k: types.SimpleNamespace(url=url, **k)
    monkeypatch.setitem(sys.modules, "scrapy", fake)
    scope = {}
    exec(compile(get_adapter("scrapy").export(rs), "spider.py", "exec"), scope)
    return next(v for k, v in scope.items() if k.endswith("Spider") and k != "Spider")()


def crawl(sp, follow=True):
    async def go():
        out = []
        async with async_playwright() as p:
            b = await p.chromium.launch()
            ctx = await b.new_context()
            todo = list(sp.start_requests())
            while todo:
                req = todo.pop(0)
                page = await ctx.new_page()
                await page.goto(req.url)
                res = types.SimpleNamespace(url=page.url, meta={**req.meta, "playwright_page": page})
                async for x in sp.parse(res):
                    if isinstance(x, dict):
                        out.append(x)
                    elif follow:
                        todo.append(x)
                assert page.is_closed()
            await b.close()
        return out

    return asyncio.run(go())


@pytest.mark.browser
def test_exported_spider_turns_every_page_and_signs_in(monkeypatch):
    with serve_demo() as base:
        text = (ROOT / "examples/rules/northwind-shop.catalog.json").read_text()
        rs = RuleSet.model_validate_json(text)
        rs.pages[0].url = f"{base}/shop/index.html"
        got = crawl(spider(rs, monkeypatch), follow=False)
        assert len([r for r in got if r["_entity"] == "products"]) == 24

        rs = RuleSet.model_validate_json((ROOT / "examples/rules/pipeline-crm.contact.json").read_text())
        rs.pages[0].url = rs.pages[0].url.replace("http://127.0.0.1:8640/demo", base)
        assert any("${" in (a.value or "") for a in rs.pages[0].actions)
        got = crawl(spider(rs, monkeypatch))
        contact = next(r for r in got if r["_entity"] == "contact")
        assert contact["email"]


def test_crawl4ai_export_never_mixes_css_and_xpath():
    raw = shop("id").model_dump()
    raw["pages"][0]["entities"][0]["container"]["selectors"] = [{"xpath": "//li"}]
    for f in raw["pages"][0]["entities"][0]["fields"]:
        f["selectors"].append({"xpath": "./b"})
    out = json.loads(get_adapter("crawl4ai").export(RuleSet.model_validate(raw)))["pages"][0]["schemas"][0]
    assert out["x-rulesmith-strategy"] == "JsonXPathExtractionStrategy" and out["baseSelector"] == "//li"
