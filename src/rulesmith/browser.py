"""Playwright exploration layer: open pages, run actions, wait for JS-rendered content,
paginate, discover tabs and capture annotated snapshots (HTML + boxes + screenshot + ARIA)."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from playwright.sync_api import Browser as PWBrowser
from playwright.sync_api import Error as PWError
from playwright.sync_api import Locator, Page, Playwright, sync_playwright
from playwright.sync_api import TimeoutError as PWTimeout
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from rulesmith.guard import (
    BLOCK_HEADER,
    POLITENESS,
    BlockedAddress,
    Budget,
    BudgetExceeded,
    GuardProxy,
    NetPolicy,
)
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


MAX_SHOT_HEIGHT = 12_000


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


class Throttled(BrowserError):
    """The site asked us to slow down (429/503)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


ROBOTS_TTL = 3600.0
ROBOTS_MAX = 512 * 1024
_robots_cache: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = {}


def _robots_for(
    origin: str, opener: urllib.request.OpenerDirector | None = None
) -> urllib.robotparser.RobotFileParser | None:
    """Parsed robots.txt, cached for an hour. RFC 9309: 4xx means no restrictions, 5xx means keep out."""
    hit = _robots_cache.get(origin)
    if hit and time.monotonic() - hit[0] < ROBOTS_TTL:
        return hit[1]
    rp: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
    assert rp is not None
    req = urllib.request.Request(origin + "/robots.txt", headers={"User-Agent": USER_AGENT})
    try:
        with (opener.open if opener else urllib.request.urlopen)(req, timeout=10) as r:
            rp.parse(r.read(ROBOTS_MAX).decode("utf-8", "replace").splitlines())
    except urllib.error.HTTPError as exc:
        if exc.code >= 500:
            rp.parse(["User-agent: *", "Disallow: /"])
        else:
            rp = None
    except Exception:  # unreachable: the page load itself will report it
        return None
    if len(_robots_cache) > 256:
        _robots_cache.clear()
    _robots_cache[origin] = (time.monotonic(), rp)
    return rp


def _robots_parsers(
    url: str, opener: urllib.request.OpenerDirector | None = None
) -> list[urllib.robotparser.RobotFileParser]:
    p = urlparse(url)
    if p.scheme not in {"http", "https"}:
        return []
    origin = f"{p.scheme}://{p.netloc}"
    found = [_robots_for(origin, opener)]
    # Demo apps are mounted under a path prefix; also honour a robots.txt next to them.
    if "/demo/" in p.path:
        found.append(_robots_for(origin + p.path.split("/demo/")[0] + "/demo", opener))
    return [r for r in found if r is not None]


def check_robots(url: str, opener: urllib.request.OpenerDirector | None = None) -> float:
    """Raise RobotsDisallowed, or return the crawl delay the site asks for (0 if none)."""
    if os.environ.get("RULESMITH_IGNORE_ROBOTS") == "1":
        return 0.0
    delay = 0.0
    for r in _robots_parsers(url, opener):
        if not r.can_fetch(USER_AGENT, url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        with contextlib.suppress(TypeError, ValueError):
            delay = max(delay, float(r.crawl_delay(USER_AGENT) or 0))
    return min(delay, 60.0)


ENV_REF = re.compile(r"\$\{([^}]+)\}")


def expand_env(
    value: str | None, scope: Mapping[str, set[str]] | None = None, origin: str = ""
) -> str | None:
    """Expand ${NAME} / ${NAME:-default}. `scope` maps each usable name to the origins it may be typed
    into, so a rule cannot read other variables and a login cannot be sent to another site."""
    if value is None:
        return None

    def sub(m: re.Match[str]) -> str:
        name, _, default = m.group(1).partition(":-")
        if scope is not None:
            if name not in scope:
                raise BrowserError(f"${{{name}}} is not declared in this app's login steps")
            if origin not in scope[name]:
                raise BrowserError(f"${{{name}}} belongs to another site and is not sent to {origin}")
        return os.environ.get(name, default)

    return ENV_REF.sub(sub, value)


def origin_of(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


def locator(page: Page, sel: Selector) -> Locator:
    return page.locator(sel.css if sel.css else f"xpath={sel.xpath}")


class Browser:
    """Thin, retrying wrapper around a headless Chromium."""

    def __init__(
        self,
        headless: bool = True,
        timeout_ms: int = 15_000,
        respect_robots: bool = True,
        budget: Budget | None = None,
        policy: NetPolicy | None = None,
        env_scope: Mapping[str, set[str]] | None = None,
        min_delay: float | None = None,
    ) -> None:
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.respect_robots = respect_robots
        self.errors: list[str] = []
        self.refused: str | None = None  # the first page that answered with an error status
        self.budget = budget or Budget(max_pages=5000, max_seconds=7200)
        self.guard = GuardProxy(
            policy or NetPolicy.from_env(), max_bytes=int(os.environ.get("RULESMITH_MAX_MB", "300")) * 2**20
        )
        self.env_scope = env_scope
        self.min_delay = float(os.environ.get("RULESMITH_DELAY", "1")) if min_delay is None else min_delay
        self._opener: urllib.request.OpenerDirector | None = None
        self._pw: Playwright | None = None
        self._browser: PWBrowser | None = None

    def __enter__(self) -> Browser:
        self.guard.__enter__()
        try:
            proxy = self.guard.url
            self._opener = self.guard.opener()
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(
                headless=self.headless,
                proxy={"server": proxy, "bypass": "<-loopback>"},
                args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic"],
            )
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            if self._browser:
                self._browser.close()
        finally:
            if self._pw:
                self._pw.stop()
            self.guard.__exit__()

    def new_page(self) -> Page:
        assert self._browser, "use Browser as a context manager"
        ctx = self._browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 900},
            accept_downloads=False,
            service_workers="block",
        )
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
    def _goto(self, page: Page, url: str) -> None:
        self.guard.policy.check_url(url)
        self.pace(url)
        res = page.goto(url, wait_until="domcontentloaded")
        if res is not None:
            if res.headers.get(BLOCK_HEADER.lower()):
                raise BlockedAddress((self.guard.blocked or ["address blocked"])[-1])
            if res.status in {429, 503}:
                raw = res.headers.get("retry-after", "")
                raise Throttled(
                    f"{urlparse(url).netloc} answered {res.status} and asked us to slow down",
                    float(raw) if raw.isdigit() else None,
                )
            if res.status >= 400:
                self.errors.append(f"HTTP {res.status} at {url}")
                self.refused = self.refused or f"{urlparse(url).netloc} answered {res.status}"
        if self.respect_robots and page.url != url and page.url.startswith("http"):
            check_robots(page.url, self._opener)  # a redirect may land on a disallowed path
        self.settle(page)

    def goto(self, page: Page, url: str) -> None:
        """Load a page. A site that does not answer is a BrowserError like any other failed visit."""
        try:
            self._goto(page, url)
        except PWTimeout as exc:
            raise BrowserError(f"{urlparse(url).netloc} did not answer in time") from exc
        except PWError as exc:
            code = re.search(r"net::(ERR_\w+)", str(exc))
            raise BrowserError(
                f"{urlparse(url).netloc} could not be reached{f' ({code[1]})' if code else ''}"
            ) from exc

    def pace(self, url: str) -> None:
        """Robots, budget and per-host spacing before every page load, clicks on "next" included."""
        delay = check_robots(url, self._opener) if self.respect_robots else 0.0
        self.budget.spend()
        u = urlparse(url)
        if not self.guard.policy.is_demo(u.hostname or "", u.port or 80):
            POLITENESS.wait(u.netloc, max(delay, self.min_delay))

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

    def _env(self) -> Mapping[str, set[str]]:
        if self.env_scope is None:
            from rulesmith.config import env_scope

            self.env_scope = env_scope()
        return self.env_scope

    def run_action(self, page: Page, a: Action) -> None:
        try:
            value = expand_env(a.value, self._env(), origin_of(page.url))
            if a.type == "goto":
                self._goto(page, value or "")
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
        self,
        page: Page,
        screenshot: bool | str = False,
        aria: bool = False,
        state: str = "initial",
    ) -> Capture:
        """`screenshot="jpeg"` takes a smaller picture, for the run history."""
        info = page.evaluate(ANNOTATE_JS)
        shot = None
        if screenshot == "jpeg":
            size = page.viewport_size or {"width": 1280, "height": 900}
            info["height"] = min(info["height"], MAX_SHOT_HEIGHT)
            info["width"] = size["width"]
            clip: Any = {"x": 0, "y": 0, "width": size["width"], "height": max(info["height"], 1)}
            shot = page.screenshot(full_page=True, type="jpeg", quality=60, clip=clip)
        elif screenshot:
            shot = page.screenshot(full_page=True, type="png")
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
        screenshot_first: bool | str = False,
        screenshot_rest: bool | str = False,
    ) -> Iterator[Capture]:
        """Yield a capture per page of results (first page included)."""
        yield self.capture(page, screenshot=screenshot_first, aria=screenshot_first is True)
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
            yield self.capture(page, screenshot_rest, state="scrolled")
            return
        if pagination.type == "url_param":
            assert pagination.param
            seen = {_signature(page)}
            for n in range(pagination.start + 1, pagination.start + pagination.max_pages):
                url = with_param(page.url, pagination.param, str(n))
                try:
                    self.goto(page, url)
                except BudgetExceeded as exc:
                    self.errors.append(str(exc))
                    return
                self.wait(page, waits, soft=True)
                sig = _signature(page)
                if sig in seen:  # past the last page, or the site ignores the number
                    return
                seen.add(sig)
                yield self.capture(page, screenshot_rest, state=f"page-{n}")
            return
        seen = {_signature(page)}
        for n in range(2, pagination.max_pages + 1):
            nxt = self._find_next(page, pagination.next or [])
            if nxt is None:
                return
            try:
                self.pace(page.url)
            except BudgetExceeded as exc:
                self.errors.append(str(exc))
                return
            nxt.click()
            self.settle(page)
            self.wait(page, waits, soft=True)
            sig = _signature(page)
            if sig in seen:
                return
            seen.add(sig)
            yield self.capture(page, screenshot_rest, state=f"page-{n}")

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


def with_param(url: str, param: str, value: str) -> str:
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k != param]
    return urlunparse(p._replace(query=urlencode([*q, (param, value)])))
