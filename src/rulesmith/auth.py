"""Access control for the HTTP API.

RULESMITH_TOKEN       full access
RULESMITH_VIEW_TOKEN  read only
No token: only served on loopback, open to this computer. Host and Origin checks keep web pages out.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
import time
from collections import deque
from typing import Literal
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COOKIE = "rulesmith_session"
SESSION_SECONDS = 12 * 3600
MAX_BODY = 1024 * 1024
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
Role = Literal["editor", "viewer"]

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "cross-origin-opener-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
}


def tokens() -> dict[str, Role]:
    out: dict[str, Role] = {}
    if v := os.environ.get("RULESMITH_VIEW_TOKEN", "").strip():
        out[v] = "viewer"
    if t := os.environ.get("RULESMITH_TOKEN", "").strip():
        out[t] = "editor"
    return out


def match_token(given: str) -> Role | None:
    """Compares against every token in constant time."""
    found: Role | None = None
    for tok, role in tokens().items():
        if hmac.compare_digest(tok.encode(), given.encode()):
            found = role
    return found


def _sign(token: str, payload: str) -> str:
    return hmac.new(token.encode(), f"rulesmith-session:{payload}".encode(), hashlib.sha256).hexdigest()


def make_session(token: str, now: float | None = None) -> str:
    exp = str(int((now or time.time()) + SESSION_SECONDS))
    return f"{exp}.{_sign(token, exp)}"


def read_session(cookie: str, now: float | None = None) -> Role | None:
    exp, _, sig = cookie.partition(".")
    if not re.fullmatch(r"[0-9]{1,12}", exp) or int(exp) < (now or time.time()):
        return None
    found: Role | None = None
    for tok, role in tokens().items():
        if hmac.compare_digest(_sign(tok, exp).encode(), sig.encode()):
            found = role
    return found


class LoginLimiter:
    def __init__(self, tries: int = 10, window: float = 60) -> None:
        self.tries, self.window = tries, window
        self._at: deque[float] = deque()
        self._lock = threading.Lock()

    def blocked(self) -> bool:
        with self._lock:
            now = time.monotonic()
            while self._at and now - self._at[0] > self.window:
                self._at.popleft()
            return len(self._at) >= self.tries

    def fail(self) -> None:
        with self._lock:
            self._at.append(time.monotonic())


def role_of(request: Request) -> Role | None:
    if not tokens():
        return "editor"
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return match_token(header[7:].strip())
    return read_session(request.cookies.get(COOKIE, ""))


def _host_ok(host: str) -> bool:
    name = (urlsplit("//" + host).hostname or "").lower()
    extra = {h.strip().lower() for h in os.environ.get("RULESMITH_HOSTS", "").split(",") if h.strip()}
    return name in {"127.0.0.1", "localhost", "::1"} | extra


def _origin_ok(request: Request) -> bool:
    if request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}:
        return False
    origin = request.headers.get("origin")
    return origin is None or urlsplit(origin).netloc.lower() == request.headers.get("host", "").lower()


OPEN_API = {"/api/session"}
# previews that change nothing; they are POST because a draft does not fit in a URL
READ_POST = re.compile(r"/api/pages/[^/]+/[^/]+/bench/(evaluate|impact|strength)")


class BodyTooLarge(Exception):
    pass


class Shield:
    """Host, origin, size and role checks before any route runs, and security headers on every answer."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        path = scope["path"]
        demo = path == "/demo" or path.startswith("/demo/")

        async def send_safe(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message["headers"]]
                have = {k.lower() for k, _ in headers}
                extra = dict(HEADERS)
                if not demo and path not in {"/docs", "/redoc"}:
                    extra["content-security-policy"] = CSP
                if path.startswith("/api/"):
                    extra["cache-control"] = "no-store"
                headers += [(k.encode(), v.encode()) for k, v in extra.items() if k.encode() not in have]
                message = {**message, "headers": headers}
            await send(message)

        async def refuse(code: int, detail: str) -> None:
            await JSONResponse({"detail": detail}, code)(scope, receive, send_safe)

        if not tokens() and not _host_ok(request.headers.get("host", "")):
            return await refuse(421, "unknown host name")
        if request.method not in SAFE_METHODS and not _origin_ok(request):
            return await refuse(403, "cross-site request refused")
        guarded = path.startswith("/api/") or path in {"/docs", "/redoc", "/openapi.json"}
        if guarded and path not in OPEN_API:
            role = role_of(request)
            if role is None:
                return await refuse(401, "sign in first")
            if role == "viewer" and request.method not in SAFE_METHODS and not READ_POST.fullmatch(path):
                return await refuse(403, "this sign-in can only read")
        length = request.headers.get("content-length", "0")
        if not re.fullmatch(r"[0-9]{1,12}", length) or int(length) > MAX_BODY:
            return await refuse(413, "request too large")

        seen = 0
        started = False

        async def receive_capped() -> Message:
            nonlocal seen
            m = await receive()
            seen += len(m.get("body", b""))
            if seen > MAX_BODY:
                raise BodyTooLarge
            return m

        async def send_tracked(message: Message) -> None:
            nonlocal started
            started = True
            await send_safe(message)

        try:
            await self.app(scope, receive_capped, send_tracked)
        except BodyTooLarge:
            if not started:
                await refuse(413, "request too large")
