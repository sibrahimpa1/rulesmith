"""Serve the bundled demo target apps (used by the CLI, tests and the eval)."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

from rulesmith.config import PROJECT_ROOT

DEMO_DIR = PROJECT_ROOT / "demo_apps"


def demo_static() -> StaticFiles:
    return StaticFiles(directory=DEMO_DIR, html=True)


def demo_app() -> Starlette:
    return Starlette(routes=[Mount("/demo", app=demo_static())])


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


@contextmanager
def serve_demo(port: int | None = None) -> Iterator[str]:
    """Run the demo apps on a background thread; yields the base URL (…/demo)."""
    port = port or free_port()
    server = uvicorn.Server(uvicorn.Config(demo_app(), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.time() + 10
    while not port_open(port) and time.time() < deadline:
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}/demo"
    finally:
        server.should_exit = True
        t.join(timeout=5)
