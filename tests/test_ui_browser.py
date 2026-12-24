"""The workbench in a real browser: repair on the picture, undo, release. The server runs as its own process."""

import os
import subprocess
import sys
import time
import urllib.request

import pytest
from playwright.sync_api import sync_playwright

from rulesmith.demo_server import free_port

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def ui(tmp_path_factory):
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RULESMITH_", "ANTHROPIC_"))}
    env |= {"RULESMITH_HOME": str(tmp_path_factory.mktemp("ui")), "RULESMITH_LLM": "heuristic"}
    server = subprocess.Popen(
        [sys.executable, "-m", "rulesmith.cli", "serve", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(f"{base}/readyz", timeout=1)
            break
        except OSError:
            time.sleep(0.2)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield base, browser
        browser.close()
    server.terminate()
    server.wait(20)


@pytest.fixture
def page(ui):
    _, browser = ui
    pg = browser.new_page(viewport={"width": 1400, "height": 900})
    pg.problems = []
    pg.on("pageerror", lambda e: pg.problems.append(str(e)))
    pg.on("console", lambda m: pg.problems.append(m.text) if m.type == "error" else None)
    yield pg
    pg.close()


def click_paper(page, x, y):
    b = page.locator(".paper img").bounding_box()
    k = b["width"] / 1280
    page.mouse.click(b["x"] + x * k, b["y"] + y * k)


def test_point_at_a_price_then_undo(ui, page):
    page.goto(f"{ui[0]}/#/fathom-chandlery/parts/rules")
    page.click('[data-key="rule-price"]')
    page.click('[data-key="pick-price"]')
    click_paper(page, 385, 405)  # the second card's price on the redesigned page
    page.wait_for_selector(".mark-box.sel")
    assert "12.6" in page.locator('[data-key="rule-price"]').inner_text()
    click_paper(page, 385, 405)
    page.wait_for_selector('[data-key="rec-"]')
    assert "44.2" in page.locator('[data-key="rule-price"]').inner_text()
    page.click('[data-key="undo"]')
    page.wait_for_selector('[data-key="repair"]')
    assert page.problems == []


def test_repair_and_release_from_the_page(ui, page):
    page.goto(f"{ui[0]}/#/fathom-chandlery/parts/rules")
    page.click('[data-key="repair"]')
    page.wait_for_selector('[data-key="release"]:not([disabled])')
    assert "Bow shackle" in page.locator('[data-key="rule-name"]').inner_text()
    page.reload()  # the draft survives
    page.click('[data-key="release"]')
    page.wait_for_selector("text=0 of 3 clean runs")
    page.click('[data-key="crun"]')
    page.wait_for_selector("text=1 of 3 clean runs", timeout=60_000)
    assert page.problems == []


def test_old_links_open_the_same_page_and_version(ui, page):
    page.goto(f"{ui[0]}/?app=fathom-chandlery&page=parts&v=1")
    page.wait_for_selector('[data-key="version"]')
    assert "/#/fathom-chandlery/parts/rules" in page.url
    assert page.locator('[data-key="version"]').input_value() == "1"


@pytest.mark.parametrize("width", [390, 1024, 1400])
def test_no_view_scrolls_sideways(ui, page, width):
    page.set_viewport_size({"width": width, "height": 844})
    for view in ("overview", "page", "rules", "data", "history", "runs", "releases", "settings"):
        page.goto(f"{ui[0]}/#/fathom-chandlery/parts/{view}")
        page.wait_for_timeout(400)
        assert page.evaluate("document.documentElement.scrollWidth") <= width, view
    assert page.problems == []
