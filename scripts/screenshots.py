"""Capture README screenshots of the running UI (`rulesmith serve`) with Playwright."""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8640"
OUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)

        def open_(q: str, tab: str | None = None) -> None:
            page.goto(f"{BASE}/?{q}")
            page.wait_for_selector("#kpis .kpi")
            page.wait_for_timeout(800)
            if tab:
                page.click(f"#tabs button[data-tab={tab}]")
                page.wait_for_timeout(600)

        open_("app=northwind-shop&page=catalog&v=1")
        page.screenshot(path=OUT / "ui-detected-elements.png")
        open_("app=northwind-shop&page=catalog&v=1", "rules")
        page.screenshot(path=OUT / "ui-rules-json.png")
        open_("app=pipeline-crm&page=contact&v=1", "accuracy")
        page.screenshot(path=OUT / "ui-accuracy.png")
        open_("app=northwind-shop&page=catalog&v=2", "changes")
        page.screenshot(path=OUT / "ui-drift-repair.png", full_page=False)
        open_("app=northwind-ops&page=dashboard&v=1")
        page.screenshot(path=OUT / "ui-dashboard.png")
        b.close()
    print("screenshots in", OUT)


if __name__ == "__main__":
    main()
