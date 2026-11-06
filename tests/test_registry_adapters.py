import json

from rulesmith.adapters import available, get_adapter
from rulesmith.maintain import ruleset_diff, semantic_changes
from rulesmith.registry import Registry
from rulesmith.rules.models import RuleSet

from .conftest import ROOT


def _example(name="northwind-shop.catalog.json"):
    return RuleSet.model_validate_json((ROOT / "examples" / "rules" / name).read_text())


def test_registry_versions_and_promotion(tmp_path):
    reg = Registry(tmp_path)
    rs = _example()
    v1 = reg.save(rs, {"validation": {"accuracy": 1.0, "mode": "labelled"}})
    v2 = reg.save(rs, status="proposed", parent=v1.version)
    idx = reg.index(rs.app, rs.name)
    assert idx["active"] == 1 and [v["status"] for v in idx["versions"]] == ["active", "proposed"]
    reg.promote(rs.app, rs.name, v2.version)
    assert reg.index(rs.app, rs.name)["active"] == 2
    assert reg.load(rs.app, rs.name).version == 2


def test_diff_and_semantic_changes():
    old = _example()
    new = _example("northwind-shop.catalog.repaired-for-v2.json")
    changes = semantic_changes(old, new)
    kinds = {c["kind"] for c in changes}
    assert {"container", "pagination", "selector"} <= kinds
    diff = ruleset_diff(old, new)
    assert '-                "css": "[data-testid=\\"product-card\\"]",' in diff


def test_adapters_export():
    rs = _example()
    assert {"native", "crawl4ai", "scrapy"} <= set(available())
    native = json.loads(get_adapter("native").export(rs))
    assert native["format"] == "rulesmith/v1"
    c4 = json.loads(get_adapter("crawl4ai").export(rs))
    products = c4["pages"][0]["schemas"][0]
    assert products["baseSelector"] == '[data-testid="product-card"]'
    assert any(f["type"] == "attribute" and f["attribute"] == "href" for f in products["fields"])
    spider = get_adapter("scrapy").export(rs)
    compile(spider, "spider.py", "exec")
    assert "class NorthwindShopCatalogSpider" in spider
