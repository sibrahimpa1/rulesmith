from rulesmith.analyze.selectors import element_candidates, is_stable_class, verify_field_candidates
from rulesmith.dom import Doc


def test_hash_class_detection():
    for c in ["css-1v3k9q", "sc-bdVaJa", "Card_title__3xYz9", "_a1b2c3", "x9f8a7b6c5"]:
        assert not is_stable_class(c), c
    for c in ["product-card__price", "price", "kpi__value", "grid-row", "product_title"]:
        assert is_stable_class(c), c


def test_candidates_prefer_testid_and_verify_against_dom():
    html = """<html><body><ul>
      <li class="item"><span data-testid="name" class="css-1a2b3c">A</span><b class="price">$1</b></li>
      <li class="item"><span data-testid="name" class="css-9z8y7x">B</span><b class="price">$2</b></li>
    </ul></body></html>"""
    doc = Doc(html)
    items = [i.root for i in doc.root.css("li.item")]
    spans = [i.find("span") for i in items]
    cands = element_candidates(spans[0], items[0], "text")
    assert cands[0].selector.css == '[data-testid="name"]'
    assert not any("css-1a2b3c" in (c.selector.css or "") for c in cands)
    # verification needs rs ids; annotate like the browser does
    for n, el in enumerate(doc.root.root.iter()):
        el.set("data-rs-id", str(n))
    doc = Doc(doc.root.get())
    items = [i.root for i in doc.root.css("li.item")]
    spans = [i.find("span") for i in items]
    scored = verify_field_candidates(
        doc, element_candidates(spans[0], items[0], "text"), list(zip(items, spans, strict=False))
    )
    assert scored[0].selector.strategy == "testid"
    assert all(c.score > 0 for c in scored)
