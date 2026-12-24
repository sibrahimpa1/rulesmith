"""Everything the crawler sends goes through here.

`GuardProxy` is a small forward proxy on loopback. Chromium and the robots.txt fetcher use it for every
request, so redirects, subresources, fetch() calls and WebSockets are all covered. It resolves the name
itself, refuses non-public addresses, and connects to the address it checked, which leaves no gap for
DNS rebinding.

`Politeness` spaces out page loads per host, and `Budget` caps how much one run may load.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import os
import select
import socket
import socketserver
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

NAT64 = ipaddress.ip_network("64:ff9b::/96")
DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_HEAD = 64 * 1024
BLOCK_HEADER = "X-Rulesmith-Blocked"


class BlockedAddress(RuntimeError):
    """The URL points somewhere the crawler must not go."""


class BudgetExceeded(RuntimeError):
    """The run used up its page allowance."""


def is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address):
        inner = addr.ipv4_mapped or addr.sixtofour or (addr.teredo[1] if addr.teredo else None)
        if inner is None and addr in NAT64:
            inner = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if inner is not None:
            return is_public(str(inner))
    return addr.is_global and not addr.is_multicast


def _split_hosts(raw: str) -> set[tuple[str, int | None]]:
    out: set[tuple[str, int | None]] = set()
    for part in raw.split(","):
        part = part.strip().lower()
        if not part:
            continue
        u = urlsplit("//" + part)
        if u.hostname:
            out.add((u.hostname, u.port))
    return out


@dataclass(frozen=True)
class NetPolicy:
    """`allow` names private hosts the operator opted into. `demo` is this server's own origin: only
    the demo pages under it may be crawled, never its API."""

    allow: frozenset[tuple[str, int | None]] = frozenset()
    demo: tuple[str, int] | None = None

    @classmethod
    def from_env(cls) -> NetPolicy:
        from rulesmith.config import settings

        u = urlsplit(settings().demo_url)
        demo = (u.hostname, u.port or 80) if u.hostname in {"127.0.0.1", "localhost", "::1"} else None
        return cls(frozenset(_split_hosts(os.environ.get("RULESMITH_ALLOW_HOSTS", ""))), demo)

    def is_demo(self, host: str, port: int) -> bool:
        return self.demo is not None and (host.lower(), port) == self.demo

    def resolve(self, host: str, port: int) -> list[str]:
        """Addresses to connect to, or BlockedAddress. One private answer blocks the whole name."""
        host = host.strip("[]").lower().rstrip(".")
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise BlockedAddress(f"cannot resolve {host}") from exc
        ips = list(dict.fromkeys(str(i[4][0]) for i in infos))
        if self.is_demo(host, port) or (host, port) in self.allow or (host, None) in self.allow:
            return ips
        if not ips or not all(is_public(ip) for ip in ips):
            raise BlockedAddress(f"{host} is not a public address")
        return ips

    def check_url(self, url: str) -> None:
        u = urlsplit(url)
        if u.scheme not in DEFAULT_PORTS or not u.hostname:
            raise BlockedAddress("only http and https URLs can be opened")
        if u.username or u.password:
            raise BlockedAddress("URLs with embedded credentials are not allowed")
        try:
            port = u.port or DEFAULT_PORTS[u.scheme]
        except ValueError as exc:
            raise BlockedAddress("invalid port") from exc
        self.resolve(u.hostname, port)
        if self.is_demo(u.hostname, port) and not _demo_path(u.path):
            raise BlockedAddress("only the demo pages of this server can be crawled")


def _demo_path(path: str) -> bool:
    if "%" in path or ".." in path or "\\" in path:
        return False
    return path in {"/demo", "/robots.txt", "/favicon.ico"} or path.startswith("/demo/")


class _Handler(socketserver.BaseRequestHandler):
    server: _Server

    def handle(self) -> None:
        guard = self.server.guard
        client: socket.socket = self.request
        client.settimeout(guard.idle)
        with contextlib.suppress(OSError):
            head, rest = _read_head(client)
            if head is None:
                return
            try:
                upstream, first = self._open(head)
            except BlockedAddress as exc:
                guard.blocked.append(str(exc))
                body = f"{exc}\n".encode()
                client.sendall(
                    f"HTTP/1.1 403 Blocked\r\n{BLOCK_HEADER}: 1\r\nContent-Type: text/plain\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                    + body
                )
                return
            except (OSError, ValueError):
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            with upstream:
                if first is None:
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                else:
                    upstream.sendall(first)
                if rest:
                    upstream.sendall(rest)
                self._pump(client, upstream)

    def _open(self, head: bytes) -> tuple[socket.socket, bytes | None]:
        guard = self.server.guard
        if guard.max_bytes and guard.bytes > guard.max_bytes:
            raise BlockedAddress("download limit for this run reached")
        lines = head.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ", 2)
        if method == "CONNECT":
            u = urlsplit("//" + target)
            host, port = u.hostname or "", u.port or 443
            if guard.policy.is_demo(host, port):
                raise BlockedAddress("only the demo pages of this server can be crawled")
            return self._connect(host, port), None
        u = urlsplit(target)
        if u.scheme != "http" or not u.hostname:
            raise BlockedAddress("only http and https URLs can be opened")
        host, port = u.hostname, u.port or 80
        if guard.policy.is_demo(host, port) and not _demo_path(u.path):
            raise BlockedAddress("only the demo pages of this server can be crawled")
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        keep = [
            h for h in lines[1:] if h and h.split(":", 1)[0].lower() not in {"proxy-connection", "connection"}
        ]
        first = "\r\n".join([f"{method} {path} HTTP/1.1", *keep, "Connection: close", "", ""])
        return self._connect(host, port), first.encode("latin-1")

    def _connect(self, host: str, port: int) -> socket.socket:
        err: OSError | None = None
        for ip in self.server.guard.policy.resolve(host, port)[:3]:
            try:
                return socket.create_connection((ip, port), timeout=10)
            except OSError as exc:
                err = exc
        raise err or OSError("no address")

    def _pump(self, a: socket.socket, b: socket.socket) -> None:
        guard = self.server.guard
        while not guard.closing:
            ready, _, _ = select.select([a, b], [], [], guard.idle)
            if not ready:
                return
            for s in ready:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
                if s is b:
                    guard.count(len(data))
                    if guard.max_bytes and guard.bytes > guard.max_bytes:
                        return


def _read_head(sock: socket.socket) -> tuple[bytes | None, bytes]:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(8192)
        if not chunk or len(buf) > MAX_HEAD:
            return None, b""
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    return head, rest


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128
    guard: GuardProxy


@dataclass
class GuardProxy:
    policy: NetPolicy = field(default_factory=NetPolicy.from_env)
    max_bytes: int = 0  # 0 = unlimited
    idle: float = 30.0
    bytes: int = 0
    blocked: list[str] = field(default_factory=list)
    closing: bool = False
    _server: _Server | None = None
    _lock: Any = field(default_factory=threading.Lock)

    def count(self, n: int) -> None:
        with self._lock:
            self.bytes += n

    @property
    def url(self) -> str:
        assert self._server
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def opener(self) -> urllib.request.OpenerDirector:
        return urllib.request.build_opener(_AlwaysProxy({"http": self.url, "https": self.url}))

    def __enter__(self) -> GuardProxy:
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.guard = self
        threading.Thread(target=self._server.serve_forever, name="guard-proxy", daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.closing = True
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class _AlwaysProxy(urllib.request.ProxyHandler):
    """urllib skips the proxy for hosts in NO_PROXY and in the macOS exception list, which includes
    169.254.0.0/16. Here nothing is skipped."""

    def proxy_open(self, req: Any, proxy: str, type: str) -> None:
        req.set_proxy(urlsplit(proxy).netloc, "http")
        return None


class Politeness:
    """One page load per host at a time spacing, shared by every run in the process."""

    def __init__(self) -> None:
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str, delay: float, sleep: Any = time.sleep, now: Any = time.monotonic) -> float:
        if delay <= 0:
            return 0.0
        with self._lock:
            t = now()
            at = max(t, self._next.get(host, 0.0))
            self._next[host] = at + delay
        pause = at - t
        if pause > 0:
            sleep(pause)
        return pause


POLITENESS = Politeness()


@dataclass
class Budget:
    max_pages: int = 200
    max_seconds: float = 900.0
    pages: int = 0
    started: float = field(default_factory=time.monotonic)

    def spend(self) -> None:
        if self.pages >= self.max_pages:
            raise BudgetExceeded(f"page limit reached ({self.max_pages} pages)")
        if time.monotonic() - self.started > self.max_seconds:
            raise BudgetExceeded(f"time limit reached ({self.max_seconds:.0f} s)")
        self.pages += 1
