"""Heuristic understanding + rule generation on captured demo pages (no browser)."""

import pytest

from rulesmith.analyze.heuristic import analyze
from rulesmith.analyze.mapping import infer_schema
from rulesmith.engine import extract_entity
from rulesmith.pipeline import heuristic_page
from rulesmith.scoring import _field_score, truth_for

from .conftest import ROOT, exploration, fixture_doc, schema, truth


@pytest.mark.parametrize(
    ("fixture", "expected_type"),
    [("shop-v1.html", "list"), ("product.html", "detail"), ("crm.html", "detail"), ("ops.html", "dashboard")],
)
def test_page_classification(fixture, expected_type):
    assert analyze(fixture_doc(fixture)).page_type == expected_type


def _accuracy(page, gt, n_items=None):
    out = {}
    for e in page.entities:
        er = extract_entity([fixture_doc_for(page)], e)
        t = truth_for(gt, e)
        if n_items:
            t = t[:n_items]
        for f in e.fields:
            out[f"{e.name}.{f.name}"] = _field_score(e, f, er, t).accuracy
    return out


_DOCS = {}


def fixture_doc_for(page):
    return _DOCS[page.id]


@pytest.mark.parametrize(
    ("fixture", "schema_file", "truth_file", "entities", "n_items"),
    [
        ("shop-v1.html", "northwind_catalog.yaml", "shop-catalog.json", ["products"], 8),
        ("product.html", "northwind_product.yaml", "shop-product.json", ["product"], None),
        ("crm.html", "crm_contact.yaml", "crm-contact.json", ["contact", "activities"], None),
        ("ops.html", "ops_dashboard.yaml", "ops-dashboard.json", ["kpis", "orders"], None),
    ],
)
def test_generated_rules_extract_labelled_values(fixture, schema_file, truth_file, entities, n_items, notes):
    doc = fixture_doc(fixture, "http://demo.test/demo/x/index.html")
    exp = exploration(doc)
    page, _matches = heuristic_page("p", doc.url, exp, schema(schema_file), entities, [], notes)
    assert page is not None, notes.warnings
    _DOCS[page.id] = doc
    acc = _accuracy(page, truth(truth_file), n_items)
    assert acc and all(v == 1.0 for v in acc.values()), acc
    # every list entity gets a verified container + a wait condition
    for e in page.entities:
        if e.kind == "list":
            assert e.container and e.container.selectors[0].stability >= 0.8
    assert page.wait_for


def test_catalog_rules_prefer_stable_selectors(notes):
    doc = fixture_doc("shop-v1.html")
    page, _ = heuristic_page(
        "catalog", doc.url, exploration(doc), schema("northwind_catalog.yaml"), ["products"], [], notes
    )
    products = page.entities[0]
    assert products.container.selectors[0].css == '[data-testid="product-card"]'
    assert products.pagination and products.pagination.next
    assert products.field("rating").selectors[0].attr == "aria-label"
    assert products.field("sku").selectors[0].attr == "data-sku"
    for f in products.fields:
        assert 1 <= len(f.selectors) <= 3
        assert f.confidence and f.confidence > 0.5


def test_schema_inference_proposes_entities():
    s = infer_schema(analyze(fixture_doc("ops.html")), "ops")
    assert s.inferred and not s.approved
    names = {f.name for e in s.entities for f in e.fields}
    assert {"order", "customer", "total"} <= names


def test_a_labelled_field_without_a_rule_lowers_accuracy():
    from rulesmith.engine import replay_ruleset
    from rulesmith.rules.models import RuleSet
    from rulesmith.scoring import score_run

    rs = RuleSet.model_validate_json((ROOT / "examples/rules/northwind-ops.dashboard.json").read_text())
    _, e = next(iter(rs.entities()))
    run = replay_ruleset(rs, {})
    truth = {e.name: [{f.name: None for f in e.fields} | {"extra": 1}]}
    report = score_run(run, rs, truth)
    assert report.missing == [f"{e.name}.extra"] and not report.passed
