"""Capture rendered, annotated HTML of the demo apps into tests/fixtures (offline unit tests).

Run with `uv run python scripts/capture_fixtures.py`.
"""

from __future__ import annotations

from pathlib import Path

from rulesmith.browser import Browser
from rulesmith.demo_server import serve_demo
from rulesmith.rules.models import Action, Selector

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures"

LOGIN = [
    Action(type="fill", selector=Selector(css="#username"), value="demo"),
    Action(type="fill", selector=Selector(css="#password"), value="demo"),
    Action(type="click", selector=Selector(css="button[type=submit]")),
    Action(type="wait", selector=Selector(css=".profile-name")),
]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with serve_demo() as base, Browser() as b:
        pages = {
            "shop-v1.html": (f"{base}/shop/index.html", [], "[data-testid=product-card]"),
            "shop-v2.html": (f"{base}/shop-v2/index.html", [], "[data-component=ProductTile]"),
            "product.html": (f"{base}/shop/product.html?id=1", [], "[itemprop=sku]"),
            "ops.html": (f"{base}/ops/index.html", [], ".grid-row"),
        }
        for name, (url, actions, wait) in pages.items():
            page = b.open(url, actions)
            page.locator(wait).first.wait_for()
            b.settle(page)
            cap = b.capture(page)
            (OUT / name).write_text(cap.html.replace(base, "http://demo.test/demo"))
            page.context.close()
        page = b.open(f"{base}/crm/contact.html?id=1", LOGIN)
        page.get_by_role("tab", name="Activity").click()
        page.locator("table.activity").wait_for()
        b.settle(page)
        (OUT / "crm.html").write_text(b.capture(page).html.replace(base, "http://demo.test/demo"))
    print("fixtures written to", OUT)


if __name__ == "__main__":
    main()
