"""Values that used to be read wrong without anyone noticing, and changes the checks used to let through."""

import http.server
import threading

import pytest

from rulesmith.browser import Browser, _with_param
from rulesmith.dom import Doc
from rulesmith.engine import extract_entity, replay_ruleset, run_ruleset
from rulesmith.quality import Past, check, measure, verdict
from rulesmith.rules.models import EntityRule, RuleSet
from rulesmith.rules.transforms import (
    TransformError,
    apply_transforms,
    classify_value,
    parse_date,
    parse_number,
    transforms_for_type,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("-$45.00", -45.0),
        ("−£12.50", -12.5),
        ("- 12", 12.0),  # a dash between words is not a sign
        ("($1,234.50)", -1234.5),  # a credit, as accounts write it
        ("(1006)", 1006.0),  # a number of reviews
        ("Save ($5.00)", 5.0),
        ("$.99", 0.99),
        (".5 kg", 0.5),
        ("No.5", 5.0),
        ("0,125 kg", 0.125),
        ("Qty 5 12.00", 5.0),
        ("12 34", 12.0),
        ("SKU-1234", 1234.0),
        ("1 299,00 €", 1299.0),
        ("12 345 678", 12345678.0),
        ("1’299.00 CHF", 1299.0),
    ],
)
def test_numbers(text, expected):
    assert parse_number(text) == pytest.approx(expected)


def read_column(ftype, column):
    steps = transforms_for_type(ftype, column)
    return [apply_transforms(v, steps) for v in column]


def test_one_price_with_cents_shows_how_the_column_is_written():
    assert read_column("number", ["1.299 €", "48,50 €", "2.450 €"]) == [1299, 48.5, 2450]
    assert read_column("number", ["1.299 kg", "48.50 kg"]) == [1.299, 48.5]
    assert read_column("integer", ["1.299 Stück", "12 Stück"]) == [1299, 12]


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        (["13/02/2026", "03/04/2026"], ["2026-02-13", "2026-04-03"]),
        (["02/13/2026", "03/04/2026"], ["2026-02-13", "2026-03-04"]),
        (["03.04.2026", "05.04.2026"], ["2026-04-03", "2026-04-05"]),
        (["14 Mar 2026", "2026-03-04"], ["2026-03-14", "2026-03-04"]),
    ],
)
def test_day_and_month_are_read_from_the_whole_column(column, expected):
    assert read_column("date", column) == expected


@pytest.mark.parametrize("text", ["3 days ago", "Updated 5 min ago", "Fri", "5", "10:30"])
def test_a_text_without_a_month_is_not_a_date(text):
    with pytest.raises(TransformError):
        parse_date(text)


def test_a_month_without_a_day_does_not_move_with_today():
    assert parse_date("March 2026") == "2026-03-01"
    assert classify_value("-$45.00") == "currency"


# ------------------------------------------------------------------------------- checks


def shop(key):
    fields = [
        {"name": "id", "type": "string", "selectors": [{"css": "b"}]},
        {"name": "price", "type": "number", "selectors": [{"css": "i"}], "transforms": [{"op": "parse_number"}]},
    ]  # fmt: skip
    entity = {"name": "items", "kind": "list", "key": key, "container": {"selectors": [{"css": "li"}]}, "fields": fields}  # fmt: skip
    return RuleSet.model_validate(
        {"app": "a", "name": "p", "version": 1, "generator": {"engine": "manual"}, "start_page": "p", "pages": [{"id": "p", "entities": [entity]}]}
    )  # fmt: skip


def items_page(prices, first_id=1001):
    rows = "".join(f"<li><b>{first_id + i}</b><i>{p}</i></li>" for i, p in enumerate(prices))
    return f"<body><ul>{rows}</ul></body>"


def visit(rs, prices, first_id=1001):
    run = replay_ruleset(rs, {"p": [Doc(items_page(prices, first_id), "http://x.test/")]})
    return measure(run, rs), {"items": run.entities["items"].records}


def findings(key, before, after, **kw):
    rs = shop(key)
    return check(*visit(rs, after, **kw), rs, [Past(*visit(rs, before))])


PRICES = [20 + i for i in range(10)]


def test_records_with_numeric_ids_are_compared_one_by_one():
    found = findings("id", PRICES, [p * 100 for p in PRICES])
    assert [(f.check, f.level) for f in found] == [("jump", "fail")]
    assert found[0].rows[0]["key"] == "1001"
    assert "keys" in {f.check for f in findings("id", PRICES, PRICES, first_id=9001)}


def test_records_without_a_key_are_never_compared_by_position():
    assert findings(None, PRICES, [p * 100 for p in PRICES]) == []


def test_prices_that_all_fall_to_zero_are_held():
    found = findings("id", PRICES, [0] * 4 + PRICES[4:])
    assert verdict(found) == "fail" and "zero" in found[0].text.lower() and "4 of 10" in found[0].text
    assert findings("id", PRICES, [0, 0, *PRICES[2:]]) == []  # two free items are a sale
    assert findings("id", [0, *PRICES[1:]], [0] * 4 + PRICES[4:]) == []  # zero is a normal value here


# ------------------------------------------------------------------------------- pages of results


def test_turning_the_page_keeps_the_rest_of_the_address():
    url = _with_param("https://x.test/list?tag=a&tag=b&q=&page=1#top", "page", "2")
    assert url == "https://x.test/list?tag=a&tag=b&q=&page=2#top"
    assert _with_param("https://x.test/list", "page", "2") == "https://x.test/list?page=2"


def test_scrolling_does_not_count_the_first_records_twice():
    e = shop(None).pages[0].entities[0].model_dump()
    rule = EntityRule.model_validate(e | {"pagination": {"type": "infinite_scroll"}})

    def doc(n):
        return Doc(
            "<body><ul>" + "".join(f'<li data-rs-id="{i}"><b>x</b><i>5</i></li>' for i in range(n)), "http://x.test/"
        )  # fmt: skip

    assert len(extract_entity([doc(3), doc(8)], rule).records) == 8


@pytest.fixture
def server(monkeypatch):
    pages = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = pages.get(self.path.split("?")[0], (404, ""))
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("RULESMITH_ALLOW_HOSTS", f"127.0.0.1:{srv.server_port}")
    yield pages, f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.mark.browser
def test_a_site_that_ignores_the_page_number_is_read_once(server):
    pages, base = server
    pages["/list"] = (200, "<body><ul><li><b>a</b><i>5</i></li><li><b>b</b><i>6</i></li></ul></body>")
    rs = shop(None)
    raw = rs.model_dump()
    raw["pages"][0]["entities"][0]["pagination"] = {"type": "url_param", "param": "page", "max_pages": 4}
    with Browser(min_delay=0) as b:
        run = run_ruleset(RuleSet.model_validate(raw), b, url=f"{base}/list", screenshot=False)
    assert len(run.entities["items"].records) == 2
