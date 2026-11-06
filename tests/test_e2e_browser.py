"""Full loop against the demo apps in a real headless Chromium."""

import os

import pytest

from rulesmith.browser import Browser, RobotsDisallowed, check_robots
from rulesmith.config import load_app
from rulesmith.demo_server import serve_demo
from rulesmith.pipeline import generate, validate
from rulesmith.repair import repair
from rulesmith.schema import load_schema
from rulesmith.scoring import score_run

from .conftest import ROOT

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def demo():
    with serve_demo() as base:
        os.environ["RULESMITH_DEMO_URL"] = base
        yield base


@pytest.fixture(scope="module")
def browser():
    with Browser() as b:
        yield b


def _target(app_file, page):
    app = load_app(ROOT / "apps" / app_file)
    t = app.page(page)
    return app, t


@pytest.mark.parametrize(
    ("app_file", "page"), [("pipeline-crm.yaml", "contact"), ("northwind-ops.yaml", "dashboard")]
)
def test_generate_and_validate(demo, browser, app_file, page):
    app, t = _target(app_file, page)
    g = generate(
        app.name,
        t.id,
        app.url_for(t),
        browser,
        load_schema(app.resolve(t.schema_path)),
        t.steps,
        engine="heuristic",
    )
    v = validate(g.ruleset, browser, app.ground_truth(t))
    assert v.report.accuracy == 1.0, [(f.field, f.diagnosis) for f in v.report.failing]
    assert v.highlights()


def test_catalog_pagination_detail_and_drift_repair(demo, browser):
    app, t = _target("northwind-shop.yaml", "catalog")
    gt = app.ground_truth(t)
    g = generate(
        app.name,
        t.id,
        app.url_for(t),
        browser,
        load_schema(app.resolve(t.schema_path)),
        t.steps,
        engine="heuristic",
    )
    assert [p.id for p in g.ruleset.pages] == ["catalog", "product"]
    v = validate(g.ruleset, browser, gt, update_profiles=True)
    assert v.report.accuracy == 1.0
    assert len(v.run.entities["products"].records) == 24  # 3 client-side pages
    assert v.run.entities["product"].records  # detail pages followed

    v2 = f"{demo}/shop-v2/index.html"
    broken = validate(g.ruleset, browser, gt, url=v2)
    assert broken.report.accuracy == 0.0 and broken.run.errors
    fixed = repair(g.ruleset, browser, None, url=v2)  # label-free
    assert score_run(fixed.validation.run, fixed.ruleset, gt).accuracy == 1.0


def test_robots_txt_is_respected(monkeypatch):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"User-agent: *\nDisallow: /private\n")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    check_robots(f"{base}/public/page")
    with pytest.raises(RobotsDisallowed):
        check_robots(f"{base}/private/page")
    srv.shutdown()
