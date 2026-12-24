"""The server's own page in a real browser, where the connection can break at the wrong moment."""

import threading
import time

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from rulesmith import demo_seed, service
from rulesmith.api import create_app
from rulesmith.store import Store

pytestmark = pytest.mark.browser
PARTS = "/#/fathom-chandlery/parts"


@pytest.fixture
def address(isolated_home):
    assert demo_seed.install()
    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=0, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    t.join(15)


@pytest.fixture
def page():
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        yield pg
        assert errors == []
        b.close()


def saved(version):
    rs = service.registry().load("fathom-chandlery", "parts", version)
    return {f.name: f.selectors[0].css for _, e in rs.entities() for f in e.fields}


def rewrite(page, field, css):
    if page.get_attribute(f'[data-key="rule-{field}"]', "aria-expanded") == "false":
        page.click(f'[data-key="rule-{field}"]')
    box = page.locator(f'[data-key="sel-{field}-0"]')
    box.fill(css)
    box.press("Enter")
    page.wait_for_function("(v) => rulesmith.s.edits.some((e) => e.selectors[0].css === v)", arg=css)


def test_edits_made_after_a_lost_answer_are_saved_too(address, page):
    page.goto(address + PARTS + "/rules")
    page.wait_for_selector('[data-key="rule-price"]')
    rewrite(page, "price", "b.first")
    lost = []

    def cut(route):  # the server saves, the answer never arrives
        if not lost:
            lost.append(route.fetch().json())
            return route.abort()
        return route.continue_()

    page.route("**/bench/save", cut)
    page.click('[data-key="save"]:not([disabled])')
    page.wait_for_selector("text=The server is not answering")
    page.click('[data-key="save"]:not([disabled])')  # the same draft again: no second version
    page.wait_for_selector("text=Saved v4")
    assert len(service.registry().index("fathom-chandlery", "parts")["versions"]) == 4

    lost.clear()
    rewrite(page, "price", "b.second")
    page.click('[data-key="save"]:not([disabled])')
    page.wait_for_function("() => !rulesmith.s.busy && rulesmith.s.edits.length === 1")
    rewrite(page, "brand", "i.third")
    page.click('[data-key="save"]:not([disabled])')
    page.wait_for_function("() => !rulesmith.s.edits.length")
    newest = service.registry().index("fathom-chandlery", "parts")["versions"][-1]["version"]
    assert saved(newest)["price"] == "b.second" and saved(newest)["brand"] == "i.third"


def test_a_damaged_link_opens_the_first_page(address, page):
    page.goto(address + "/#/%zz/parts/rules")
    page.wait_for_selector('[data-key="rule-price"]')


def test_history_of_a_page_nobody_visited_yet(address, page):
    with Store(service.settings().home / "rulesmith.db").tx() as c:
        c.execute("DELETE FROM runs WHERE app='northwind-shop'")
    page.goto(address + "/#/northwind-shop/catalog/history")
    page.wait_for_selector("text=No records yet")
