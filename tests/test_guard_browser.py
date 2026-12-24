"""The network guard, seen from inside a real Chromium."""

import http.server
import threading

import pytest

from rulesmith.browser import Browser
from rulesmith.guard import BlockedAddress

pytestmark = pytest.mark.browser


def test_page_cannot_reach_internal_addresses(monkeypatch):
    """A crawled page that redirects, embeds or fetches an internal address gets nothing."""
    hits = []

    class Inner(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b"internal")

        def log_message(self, *a):
            pass

    inner = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Inner)

    class Outer(Inner):
        def do_GET(self):
            if self.path == "/jump":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{inner.server_port}/jumped")
                self.end_headers()
                return
            self.send_response(200 if self.path == "/" else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            if self.path == "/":
                u = f"http://127.0.0.1:{inner.server_port}"
                self.wfile.write(
                    f"<body><img src='{u}/img'><iframe src='{u}/frame'></iframe><p id=r></p><script>"
                    f"fetch('{u}/fetch').then(r=>r.text()).then(t=>document.getElementById('r').textContent=t)"
                    f"</script></body>".encode()
                )

    outer = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Outer)
    for srv in (inner, outer):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("RULESMITH_ALLOW_HOSTS", f"127.0.0.1:{outer.server_port}")
    with Browser(min_delay=0) as b:
        page = b.open(f"http://127.0.0.1:{outer.server_port}/")
        assert page.locator("#r").text_content() == ""
        with pytest.raises(BlockedAddress):
            b.open(f"http://127.0.0.1:{outer.server_port}/jump")
        with pytest.raises(BlockedAddress):
            b.open(f"http://127.0.0.1:{inner.server_port}/")
    assert hits == []
    inner.shutdown()
    outer.shutdown()
