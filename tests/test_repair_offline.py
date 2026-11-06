"""Breaking-change repair on captured pages: v1 rules applied to the v2 redesign (no browser)."""

import copy

import pytest

from rulesmith.engine import RunResult, extract_entity
from rulesmith.pipeline import heuristic_page
from rulesmith.repair import repair_entity
from rulesmith.rules.models import Generator, RuleSet
from rulesmith.scoring import _field_score, build_profiles, score_run

from .conftest import exploration, fixture_doc, schema, truth


@pytest.fixture
def v1_rules(notes):
    doc = fixture_doc("shop-v1.html", "http://demo.test/demo/shop/index.html")
    page, _ = heuristic_page(
        "catalog", doc.url, exploration(doc), schema("northwind_catalog.yaml"), ["products"], [], notes
    )
    rs = RuleSet(
        app="shop",
        name="catalog",
        generator=Generator(engine="heuristic"),
        start_page="catalog",
        pages=[page],
    )
    run = RunResult(
        ruleset="shop/catalog",
        entities={"products": extract_entity([doc], page.entities[0])},
        docs={"catalog": [doc]},
    )
    build_profiles(run, rs)
    return rs


def _v2_scores(rs):
    doc = fixture_doc("shop-v2.html", "http://demo.test/demo/shop-v2/index.html")
    e = rs.entity("products")
    er = extract_entity([doc], e)
    t = truth("shop-catalog.json")["products"][:9]
    return doc, {f.name: _field_score(e, f, er, t) for f in e.fields}


def test_v1_rules_break_on_v2(v1_rules):
    _, scores = _v2_scores(v1_rules)
    assert all(s.accuracy == 0 for s in scores.values())


@pytest.mark.parametrize("labelled", [True, False])
def test_repair_recovers_v2(v1_rules, labelled):
    rs = copy.deepcopy(v1_rules)
    doc, _ = _v2_scores(rs)
    gt = {"products": truth("shop-catalog.json")["products"][:9]} if labelled else None
    run = RunResult(
        ruleset="x",
        entities={"products": extract_entity([doc], rs.entity("products"))},
        docs={"catalog": [doc]},
    )
    steps = []
    for it in (1, 2):
        report = score_run(run, rs, gt)
        es = report.entities[0]
        repair_entity(rs, "catalog", rs.entity("products"), es, [doc], gt, it, steps)
        run = RunResult(
            ruleset="x",
            entities={"products": extract_entity([doc], rs.entity("products"))},
            docs={"catalog": [doc]},
        )
    _, scores = _v2_scores(rs)
    assert {k: v.accuracy for k, v in scores.items()} == {k: 1.0 for k in scores}
    kinds = {s.strategy for s in steps if s.accepted}
    assert "container" in kinds and "pagination" in kinds
    assert ("value_anchor" if labelled else "semantic") in kinds
    assert rs.entity("products").container.selectors[0].css == 'div[data-component="ProductTile"]'
