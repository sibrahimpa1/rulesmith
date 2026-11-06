from fastapi.testclient import TestClient

from rulesmith.api import create_app
from rulesmith.registry import Registry
from rulesmith.rules.models import RuleSet

from .conftest import ROOT


def test_api_endpoints(isolated_home):
    client = TestClient(create_app())
    st = client.get("/api/status").json()
    assert st["engine"] == "heuristic" and st["api_key"] is False
    apps = client.get("/api/apps").json()
    assert {(a["app"], a["page"]) for a in apps} >= {
        ("northwind-shop", "catalog"),
        ("pipeline-crm", "contact"),
    }
    assert client.get("/api/registry/northwind-shop/catalog").status_code == 404

    rs = RuleSet.model_validate_json((ROOT / "examples/rules/northwind-shop.catalog.json").read_text())
    Registry(isolated_home / "registry").save(rs, {"validation": {"accuracy": 1.0}})
    got = client.get("/api/registry/northwind-shop/catalog").json()
    assert got["version"] == 1 and got["ruleset"]["format"] == "rulesmith/v1"
    exp = client.get("/api/registry/northwind-shop/catalog/v/1/export", params={"adapter": "crawl4ai"})
    assert exp.status_code == 200 and "baseSelector" in exp.text
    assert (
        client.get("/api/registry/northwind-shop/catalog/v/1/export", params={"adapter": "nope"}).status_code
        == 400
    )
    assert client.get("/").status_code == 200
    assert "Northwind" in client.get("/demo/shop/index.html").text
