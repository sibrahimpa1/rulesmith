"""Capture the README screenshots from a freshly started demo (`rulesmith serve` with an empty home).

uv run python scripts/screenshots.py [base-url]
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8640"
OUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
PAGE = f"{BASE}/#/fathom-chandlery/parts"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1400, "height": 900})

        def shot(name: str) -> None:
            page.mouse.move(0, 0)
            page.wait_for_timeout(900)
            page.screenshot(path=OUT / f"{name}.png")

        page.goto(f"{BASE}/#/overview")
        page.wait_for_selector("table.pages")
        shot("overview")
        page.goto(f"{PAGE}/runs")
        page.click('[data-key="go-fathom-09"]')
        shot("held-run")
        page.goto(f"{PAGE}/releases")
        page.click('[data-key="ver-2"]')
        shot("releases")
        page.goto(f"{PAGE}/rules")
        page.click('[data-key="run-fathom-13"]')
        page.click('[data-key="repair"]')
        page.wait_for_selector('[data-key="release"]:not([disabled])')
        page.click('[data-key="rec+"]')
        page.click('[data-key="rule-price"]')
        shot("workbench")
        page.click('[data-key="release"]')
        page.wait_for_selector("text=0 of 3 clean runs")
        page.goto(f"{PAGE}/history")
        page.click('[data-key="fill"]')
        page.wait_for_selector("text=1 visit filled")
        page.wait_for_selector(".toast", state="detached", timeout=30_000)
        page.click('[data-key="h-FC-2043"]')
        page.evaluate("scrollTo(0, 0)")
        shot("history")
        b.close()
    print("screenshots in", OUT)


if __name__ == "__main__":
    main()
