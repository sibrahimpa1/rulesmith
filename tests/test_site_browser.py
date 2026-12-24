"""The built live demo as GitHub Pages serves it: plain files under /rulesmith/, everything clicked in a browser."""

import json
import re

import pytest
from playwright.sync_api import sync_playwright

from rulesmith.config import PROJECT_ROOT

from .twin import StaticSite

pytestmark = pytest.mark.browser
DIST = PROJECT_ROOT / "dist"


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    s = StaticSite(tmp_path_factory.mktemp("www"))
    yield s
    s.close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser, site):
    ctx = browser.new_context(viewport={"width": 1400, "height": 900}, accept_downloads=True)
    pg = ctx.new_page()
    problems: list[str] = []
    pg.on("pageerror", lambda e: problems.append(str(e)))
    pg.on("console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None)
    pg.on("requestfailed", lambda r: problems.append(f"failed {r.url}"))
    pg.on("response", lambda r: problems.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    pg.on(
        "request",
        lambda r: None if r.url.startswith((site.url, "data:", "blob:")) else problems.append(r.url),
    )
    yield pg
    assert problems == []
    ctx.close()


def test_repair_release_reload_and_reset(site, page):
    page.goto(site.url)
    page.wait_for_selector('[data-key="repair"]')  # opens on the held run
    assert page.url.endswith("/rulesmith/#/fathom-chandlery/parts/rules") or page.url == site.url
    page.click('[data-key="repair"]')
    page.wait_for_selector('[data-key="release"]:not([disabled])')
    assert "Bow shackle" in page.locator('[data-key="rule-name"]').inner_text()
    page.reload()  # the draft survives
    page.click('[data-key="release"]')
    page.wait_for_selector("text=0 of 3 clean runs")
    for n in (1, 2):
        page.click('[data-key="crun"]:not([disabled])')
        page.wait_for_selector(f"text={n} of 3 clean runs")
    page.reload()
    page.wait_for_selector("text=2 of 3 clean runs")
    page.click('[data-key="crun"]:not([disabled])')
    page.wait_for_selector("text=v4 being watched")
    page.goto(f"{site.url}#/fathom-chandlery/parts/settings")
    page.click('[data-key="reset"]')
    page.goto(f"{site.url}#/fathom-chandlery/parts/rules")
    page.wait_for_selector('[data-key="repair"]')


def test_publish_a_held_run(site, page):
    page.goto(f"{site.url}#/fathom-chandlery/parts/runs")
    page.click('[data-key="go-fathom-09"]')
    page.click("text=Publish anyway")
    page.wait_for_selector("text=Published by hand")


def test_a_held_day_is_filled_after_the_repair(site, page):
    here = f"{site.url}#/fathom-chandlery/parts"
    page.goto(f"{here}/history")
    page.click('[data-key="fill"]')
    page.click("text=Repair the rules")  # nothing can read the new design yet
    page.click('[data-key="repair"]')
    page.click('[data-key="release"]:not([disabled])')
    page.wait_for_selector("text=0 of 3 clean runs")
    page.goto(f"{here}/history")
    page.wait_for_selector("text=2 of 14 visits have no data")
    page.click('[data-key="fill"]')
    page.wait_for_selector("text=1 of 14 visits has no data")
    page.click('[data-key="h-FC-2043"]')
    assert page.get_attribute('[data-key="tp-fathom-13"]', "aria-label").endswith(": 12.6")
    assert page.get_attribute('[data-key="tp-fathom-09"]', "aria-label").endswith("no value")
    with page.expect_download() as d:
        page.click('[data-key="hcsv"]')
    lines = d.value.path().read_text().splitlines()
    assert d.value.suggested_filename == "fathom-chandlery-parts-history.csv"
    assert lines[0].startswith("visited,run,source,name,sku") and len(lines) == 1 + 12 * 24 + 12
    page.reload()  # kept in this browser
    page.click('[data-key="unfill-fathom-13"]')
    page.wait_for_selector("text=2 of 14 visits have no data")


def test_a_wrong_price_on_the_site_stays_held(site, page):
    here = f"{site.url}#/fathom-chandlery/parts"
    page.goto(f"{here}/runs")
    page.click('[data-key="go-fathom-09"]')
    page.wait_for_selector("text=Publish anyway")
    page.goto(f"{here}/history")
    page.select_option('[data-key="hfield"]', "brand")
    page.wait_for_selector("text=Brand, ")
    page.click('[data-key="moved-true"]')
    page.wait_for_selector("text=Nothing changed")


def test_downloads(site, page):
    page.goto(f"{site.url}#/fathom-chandlery/parts/data")
    with page.expect_download() as d:
        page.click('[download$=".csv"]')
    assert d.value.suggested_filename == "fathom-chandlery-parts.csv"
    assert d.value.path().read_text().startswith("name,sku,brand,price")
    with page.expect_download() as d:
        page.click('[download$=".json"]')
    assert json.loads(d.value.path().read_text())["run"] == "fathom-12"


@pytest.mark.parametrize("width", [390, 1024, 1400])
def test_every_view_opens_by_link_and_fits(site, page, width):
    page.set_viewport_size({"width": width, "height": 844})
    for where in ("fathom-chandlery/parts", "northwind-shop/catalog"):
        for view in ("overview", "page", "rules", "data", "history", "runs", "releases", "settings"):
            page.goto(f"{site.url}#/{where}/{view}")
            page.reload()
            page.wait_for_timeout(500)
            assert page.evaluate("document.documentElement.scrollWidth") <= width, view


def test_nothing_private_or_remote_in_the_files():
    text = {
        f: f.read_text()
        for f in DIST.rglob("*")
        if f.suffix in {".js", ".css", ".html", ".json"} and f.is_file()
    }
    everything = "\n".join(text.values())
    assert not re.search(r"127\.0\.0\.1|/Users/|/home/|sourceMappingURL|sk-ant|[\w.]+@gmail", everything)
    assert "default-src 'none'" in text[DIST / "index.html"]
    assert sum(f.stat().st_size for f in DIST.glob("*.*")) < 300_000
