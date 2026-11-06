"""Playwright exploration layer: open pages, run actions, wait for JS-rendered content,
paginate, discover tabs and capture annotated snapshots (HTML + boxes + screenshot + ARIA)."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import time
import urllib.robotparser
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from playwright.sync_api import Browser as PWBrowser
from playwright.sync_api import Error as PWError
from playwright.sync_api import Locator, Page, Playwright, sync_playwright
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from rulesmith.rules.models import Action, Pagination, Selector, WaitCondition

log = logging.getLogger(__name__)
USER_AGENT = "rulesmith/0.1 (+https://github.com/sibrahimpa1/rulesmith)"

ANNOTATE_JS = """
() => {
  window.__rsCounter = window.__rsCounter || 0;
  const boxes = {};
  const sx = window.scrollX, sy = window.scrollY;
  for (const el of document.body.querySelectorAll('*')) {
    if (!el.hasAttribute('data-rs-id')) el.setAttribute('data-rs-id', String(++window.__rsCounter));
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {
      boxes[el.getAttribute('data-rs-id')] = [r.left + sx, r.top + sy, r.width, r.height];
    }
  }
  return {boxes, width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight};
}
"""

DOM_STABLE_JS = """
(quietMs) => new Promise((resolve) => {
  let timer = setTimeout(done, quietMs);
  const obs = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(done, quietMs); });
  obs.observe(document.documentElement, {subtree: true, childList: true, attributes: true, characterData: true});
  function done() { obs.disconnect(); resolve(true); }
})
"""


class RobotsDisallowed(RuntimeError):
    pass


class BrowserError(RuntimeError):
    pass


@dataclass
class Capture:
    url: str
    html: str
    title: str
    boxes: dict[str, list[float]] = field(default_factory=dict)
    size: tuple[int, int] = (0, 0)
    screenshot: bytes | None = None
    aria: str | None = None
    state: str = "initial"


@lru_cache(maxsize=64)
def _robots_for(origin: str) -> urllib.robotparser.RobotFileParser | None:
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(origin + "/robots.txt")
    try:
        rp.read()
    except Exception:  # unreachable robots.txt -> treat as allowed, like most crawlers
        return None
    return rp


def check_robots(url: str) -> None:
    if os.environ.get("RULESMITH_IGNORE_ROBOTS") == "1":
        return
    p = urlparse(url)
    if p.scheme not in {"http", "https"}:
        return
    origin = f"{p.scheme}://{p.netloc}"
    rp = _robots_for(origin)
    # Demo apps are mounted under a path prefix; also honour a robots.txt next to them.
    candidates = [rp]
    if "/demo/" in p.path:
        prefix = p.path.split("/demo/")[0] + "/demo"
        candidates.append(_robots_for(origin + prefix))
    for r in candidates:
        if r is not None and not r.can_fetch(USER_AGENT, url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")


def expand_env(value: str | None) -> str | None:
    if value is None:
        return None

    def sub(m: re.Match[str]) -> str:
        name, _, default = m.group(1).partition(":-")
        return os.environ.get(name, default)

    return re.sub(r"\$\{([^}]+)\}", sub, value)


def locator(page: Page, sel: Selector) -> Locator:
    return page.locator(sel.css if sel.css else f"xpath={sel.xpath}")


class Browser:
    """Thin, retrying wrapper around a headless Chromium."""

    def __init__(self, headless: bool = True, timeout_ms: int = 15_000, respect_robots: bool = True) -> None:
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.respect_robots = respect_robots
        self.errors: list[str] = []
        self._pw: Playwright | None = None
        self._browser: PWBrowser | None = None

    def __enter__(self) -> Browser:
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()

    def new_page(self) -> Page:
        assert self._browser, "use Browser as a context manager"
        ctx = self._browser.new_context(user_agent=USER_AGENT, viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(self.timeout_ms)
        return page

    # -- navigation ----------------------------------------------------------------------------
    @retry(
        retry=retry_if_exception_type(PWError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, max=4),
        reraise=True,
    )
    def goto(self, page: Page, url: str) -> None:
        if self.respect_robots:
            check_robots(url)
        page.goto(url, wait_until="domcontentloaded")
        self.settle(page)

    def settle(self, page: Page, quiet_ms: int = 350) -> None:
        with contextlib.suppress(PWError):
            page.wait_for_load_state("networkidle", timeout=self.timeout_ms)
        try:
            page.evaluate(DOM_STABLE_JS, quiet_ms)
        except PWError:
            time.sleep(quiet_ms / 1000)

    def open(
        self,
        url: str,
        actions: list[Action] | None = None,
        waits: list[WaitCondition] | None = None,
        page: Page | None = None,
        soft: bool = False,
    ) -> Page:
        """Open `url`, run actions, wait. With soft=True failed waits are recorded in
        `self.errors` instead of raised (validation must still see a broken page)."""
        page = page or self.new_page()
        self.goto(page, url)
        for a in actions or []:
            self.run_action(page, a)
        self.wait(page, waits or [], soft=soft)
        return page

    def run_action(self, page: Page, a: Action) -> None:
        try:
            value = expand_env(a.value)
            if a.type == "goto":
                self.goto(page, value or "")
                return
            if a.type == "wait":
                if a.selector:
                    locator(page, a.selector).first.wait_for(timeout=a.timeout_ms)
                else:
                    time.sleep((int(value or 500)) / 1000)
                return
            if a.type == "scroll":
                page.mouse.wheel(0, int(value or 2000))
            else:
                assert a.selector, f"action {a.type} needs a selector"
                loc = locator(page, a.selector).first
                loc.wait_for(timeout=a.timeout_ms)
                if a.type == "click":
                    loc.click()
                elif a.type == "fill":
                    loc.fill(value or "")
                elif a.type == "press":
                    loc.press(value or "Enter")
                elif a.type == "select":
                    loc.select_option(value or "")
            self.settle(page)
        except (PWError, AssertionError) as exc:
            if a.optional:
                log.info("optional action %s failed: %s", a.type, exc)
                return
            raise BrowserError(f"action {a.type} ({a.description or ''}) failed: {exc}") from exc

    def wait(self, page: Page, waits: list[WaitCondition], soft: bool = False) -> None:
        for w in waits:
            try:
                if w.type == "selector" and w.selector:
                    loc = locator(page, w.selector)
                    loc.first.wait_for(state="attached", timeout=w.timeout_ms)
                    deadline = time.time() + w.timeout_ms / 1000
                    while loc.count() < w.min_count and time.time() < deadline:
                        time.sleep(0.1)
                elif w.type == "network_idle":
                    page.wait_for_load_state("networkidle", timeout=w.timeout_ms)
                elif w.type == "timeout":
                    time.sleep(w.timeout_ms / 1000)
                elif w.type == "dom_stable":
                    page.evaluate(DOM_STABLE_JS, 400)
            except PWError as exc:
                msg = f"wait condition {w.type} not met: {str(exc).splitlines()[0]}"
                if not soft:
                    raise BrowserError(msg) from exc
                self.errors.append(msg)
                log.warning(msg)
        self.settle(page)

    # -- capture -------------------------------------------------------------------------------
    def capture(
        self, page: Page, screenshot: bool = False, aria: bool = False, state: str = "initial"
    ) -> Capture:
        info = page.evaluate(ANNOTATE_JS)
        shot = page.screenshot(full_page=True, type="png") if screenshot else None
        aria_text = None
        if aria:
            try:
                aria_text = page.locator("body").aria_snapshot()
            except PWError:
                aria_text = None
        return Capture(
            url=page.url,
            html=page.content(),
            title=page.title(),
            boxes=info["boxes"],
            size=(info["width"], info["height"]),
            screenshot=shot,
            aria=aria_text,
            state=state,
        )

    def paginate(
        self,
        page: Page,
        pagination: Pagination | None,
        waits: list[WaitCondition],
        screenshot_first: bool = False,
    ) -> Iterator[Capture]:
        """Yield a capture per page of results (first page included)."""
        yield self.capture(page, screenshot=screenshot_first, aria=screenshot_first)
        if pagination is None:
            return
        if pagination.type == "infinite_scroll":
            last_h = 0
            for _ in range(pagination.max_pages - 1):
                h = page.evaluate("document.documentElement.scrollHeight")
                if h == last_h:
                    break
                last_h = h
                page.mouse.wheel(0, h)
                self.settle(page, 500)
            yield self.capture(page, state="scrolled")
            return
        if pagination.type == "url_param":
            assert pagination.param
            for n in range(pagination.start + 1, pagination.start + pagination.max_pages):
                url = _with_param(page.url, pagination.param, str(n))
                self.goto(page, url)
                self.wait(page, waits, soft=True)
                cap = self.capture(page, state=f"page-{n}")
                yield cap
            return
        seen = {_signature(page)}
        for n in range(2, pagination.max_pages + 1):
            nxt = self._find_next(page, pagination.next or [])
            if nxt is None:
                return
            nxt.click()
            self.settle(page)
            self.wait(page, waits, soft=True)
            sig = _signature(page)
            if sig in seen:
                return
            seen.add(sig)
            yield self.capture(page, state=f"page-{n}")

    def _find_next(self, page: Page, selectors: list[Selector]) -> Locator | None:
        for s in selectors:
            loc = locator(page, s)
            try:
                if loc.count() == 0:
                    continue
                first = loc.first
                if (
                    not first.is_visible()
                    or first.is_disabled()
                    or first.get_attribute("aria-disabled") == "true"
                ):
                    return None
                return first
            except PWError:
                continue
        return None

    def discover_tabs(self, page: Page) -> list[tuple[Action, Capture]]:
        """Click every not-yet-selected ARIA tab and capture what appears (lazy panels)."""
        out: list[tuple[Action, Capture]] = []
        tabs = page.locator("[role=tab]")
        for i in range(tabs.count()):
            tab = tabs.nth(i)
            if tab.get_attribute("aria-selected") == "true":
                continue
            label = (tab.inner_text() or "").strip()
            if not label:
                continue
            before = page.evaluate("document.body.innerText.length")
            tab.click()
            self.settle(page, 500)
            after = page.evaluate("document.body.innerText.length")
            action = Action(
                type="click",
                selector=Selector(xpath=f'//*[@role="tab"][normalize-space(.)="{label}"]', strategy="aria"),
                description=f"open the '{label}' tab",
            )
            log.info("tab %r: text %d -> %d chars", label, before, after)
            out.append((action, self.capture(page, state=f"tab:{label}")))
        return out


def _signature(page: Page) -> int:
    try:
        return hash(page.evaluate("document.body.innerText"))
    except PWError:
        return 0


def _with_param(url: str, param: str, value: str) -> str:
    p = urlparse(url)
    q = dict(parse_qsl(p.query))
    q[param] = value
    return urlunparse(p._replace(query=urlencode(q)))
