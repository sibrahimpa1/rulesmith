"""The live demo computes everything in the browser. These tests hold it to what the Python engine says, over every
stored capture, so the two cannot drift apart. tests/twin.py sends each request to both."""

import gzip
import random
import warnings

import pytest
from playwright.sync_api import sync_playwright

from rulesmith.adapters import get_adapter
from rulesmith.demo_seed import SOURCE
from rulesmith.dom import RSID, Doc, normalize_ws, own_text, text_of
from rulesmith.rules.models import RuleSet, Selector
from rulesmith.rules.transforms import (
    apply_transforms,
    classify_value,
    coerce,
    parse_date,
    parse_number,
    transforms_for_type,
)
from rulesmith.service import UserError
from rulesmith.workbench import SelectorIn, to_selector

from .test_wrong_values import PRICES, findings, items_page, shop
from .twin import PARTS, StaticSite, Twin, difference, plain

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture(scope="module")
def site():
    s = StaticSite()
    yield s
    s.close()


@pytest.fixture
def page(browser, site):
    pg = browser.new_page()
    pg.goto(f"{site.url}demo/ops/index.html")
    yield pg
    pg.close()


@pytest.fixture
def twin(browser, site, monkeypatch):
    ctx = browser.new_context()
    yield Twin(ctx.new_page(), site, monkeypatch)
    ctx.close()


@pytest.fixture(scope="module")
def captures():
    """Every different page in the recorded captures."""
    htmls = [
        gzip.decompress(f.read_bytes()).decode()
        for top in ("snapshots", "visits")
        for f in sorted((SOURCE / top).glob("*/*/*/*.html.gz"))
    ]
    assert len(htmls) > 40
    return list(dict.fromkeys(htmls))


def attempt(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        return f"error: {exc}"


DATE_WORDS = (
    "3 14 31 2026 26 99 0 12 13 1.2.24 2025-03-04 Mar March sept May Mon friday of at , . - / : 10:30 10:30:15 9pm am PM "
    "UTC EST z + -05:00 T20:15 20260314 101112 5h h 3.5 1,234 12,5 $ # rd 3rd nan ' Sep. 7th a p 0400 ad"
)
NUMBERS = (
    "-$45.00 −£12.50 ($1,234.50) $(45.00) (€5) (1006) $.99 .5 No.5 0,125 0.125 1.299 48,50 SKU-1234 10-20 1’299.00 "
    "-US$4 12 345 678 99 €1.299,00 1,00,000 - ( ) $ € % 1.2.3,4 1,2.3,4 ,5 5, -.5 03.04.2026 13/02/2026 02/13/26 3-4-2026"
)
TYPES = ["integer", "number", "boolean", "date", "url", "email"]


def test_texts_read_the_same(page, site, captures):
    """Every text and attribute of every capture, and thousands of odd dates."""
    texts = set()
    for html in captures:
        for e in Doc(html).root.root.iter():
            if isinstance(e.tag, str):
                texts |= {normalize_ws(x)[:200] for x in (text_of(e), own_text(e), *e.attrib.values())}
    rnd, words = random.Random(5), DATE_WORDS.split()
    for _ in range(4000):
        parts = [rnd.choice(words) for _ in range(rnd.randint(1, 7))]
        texts.add(" ".join(rnd.choice([" ", ""]).join(parts).split()))
    words = NUMBERS.split()
    for _ in range(3000):
        texts.add(rnd.choice(["", " "]).join(rnd.choice(words) for _ in range(rnd.randint(1, 4))))
    order = sorted(texts)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # unknown time zones
        want = [
            [
                classify_value(x),
                attempt(parse_date, x),
                attempt(parse_date, x, True),
                attempt(parse_number, x),
                *[attempt(coerce, x, t) for t in TYPES],
            ]
            for x in order
        ]
    got = page.evaluate(
        """async ([base, texts, types]) => {
          const v = await import(base + "values.js");
          const attempt = (fn) => { try { return fn(); } catch (e) { return "error: " + e.message; } };
          return texts.map((x) => [v.classify(x), attempt(() => v.parseDate(x)), attempt(() => v.parseDate(x, true)),
            attempt(() => v.parseNumber(x)), ...types.map((t) => attempt(() => v.coerce(x, t)))]);
        }""",
        [site.url, order, TYPES],
    )
    as_js = [
        [float(x) if type(x) is int else x for x in row] for row in want
    ]  # JavaScript has one number type
    got = [[float(x) if type(x) is int else x for x in row] for row in got]
    assert [(t, a, b) for t, a, b in zip(order, as_js, got, strict=True) if a != b] == []


def test_columns_read_the_same(page, site):
    """How one value is written decides how the others are read."""
    rnd, words = random.Random(9), [*NUMBERS.split(), "14 Mar 2026", "2026-03-04", "2.450 €", "12 Stück"]
    columns = [[rnd.choice(words) for _ in range(rnd.randint(1, 5))] for _ in range(1500)]
    columns += [["1.299 €", "48,50 €"], ["13/02/2026", "03/04/2026"], ["03.04.2026"], ["1.299 Stück"]]
    kinds = ("number", "integer", "date")

    def read(kind, column):
        steps = transforms_for_type(kind, column)
        return [[s.model_dump() for s in steps], [attempt(apply_transforms, x, steps) for x in column]]

    got = page.evaluate(
        """async ([base, columns, kinds]) => {
          const v = await import(base + "values.js");
          const attempt = (fn) => { try { return fn(); } catch (e) { return "error: " + e.message; } };
          return columns.map((c) => kinds.map((k) => { const s = v.transformsFor(k, c); return [s, c.map((x) => attempt(() => v.applyTransforms(x, s)))]; }));
        }""",
        [site.url, columns, kinds],
    )
    want = [[read(k, c) for k in kinds] for c in columns]
    assert [
        (c, a, b) for c, a, b in zip(columns, want, got, strict=True) if difference(plain(a), plain(b))
    ] == []


CHECKED = [
    ("id", PRICES, [p * 100 for p in PRICES], 1001),
    ("id", PRICES, PRICES, 9001),
    (None, PRICES, [p * 100 for p in PRICES], 1001),
    ("id", PRICES, [0] * 4 + PRICES[4:], 1001),
    ("id", PRICES, [0, 0, *PRICES[2:]], 1001),
    ("id", [0, *PRICES[1:]], [0] * 4 + PRICES[4:], 1001),
]


@pytest.mark.parametrize("key, before, after, first_id", CHECKED)
def test_checks_find_the_same(page, site, key, before, after, first_id):
    rs, old, new = shop(key), items_page(before), items_page(after, first_id)
    got = page.evaluate(
        """async ([base, rs, old, now]) => {
          const { Doc } = await import(base + "dom.js"), e = await import(base + "engine.js");
          const read = (html) => { const run = e.replay(rs, { p: [Doc.parse(html, "http://x.test/")] }); return [e.measure(run, rs), e.dataOf(run)]; };
          const [metrics, data] = read(old), [m, d] = read(now);
          return e.check(m, d, rs, [{ metrics, data }]);
        }""",
        [site.url, rs.model_dump(mode="json", exclude_none=True), old, new],
    )
    want = [f.to_json() for f in findings(key, before, after, first_id=first_id)]
    assert not difference(plain(want), plain(got))


def test_scrolled_pages_give_the_same_records(page, site):
    rule = shop(None).model_dump(mode="json", exclude_none=True)["pages"][0]["entities"][0]
    rule["pagination"] = {"type": "infinite_scroll"}
    htmls = ["".join(f'<li data-rs-id="{i}"><b>x</b><i>5</i></li>' for i in range(n)) for n in (3, 8)]
    got = page.evaluate(
        """async ([base, rule, htmls]) => {
          const { Doc } = await import(base + "dom.js"), { extractEntity } = await import(base + "engine.js");
          return extractEntity(htmls.map((h) => Doc.parse(h, "http://x.test/")), rule).records.length;
        }""",
        [site.url, rule, htmls],
    )
    assert got == 8


def test_exports_without_css_records_are_the_same(page, site):
    raw = shop("id").model_dump()
    raw["pages"][0]["entities"][0]["container"]["selectors"] = [{"xpath": "//li"}]
    rs = RuleSet.model_validate(raw)
    got = page.evaluate(
        "async ([base, rs]) => (await import(base + 'export.js')).exporters.crawl4ai(rs)",
        [site.url, rs.model_dump(mode="json", exclude_none=True)],
    )
    assert got == get_adapter("crawl4ai").export(rs)


CSS = """*;div;a[href];[data-item];h1, h2;h1,h2 , h3;ul > li;ul>li:first-child;li:last-child;li:nth-child(2);
li:nth-child(2n+1);li:nth-child(odd);li:nth-child(even);li:nth-child(-n+3);li:nth-child( 3n - 1 );li:nth-last-child(2);
li:nth-of-type(2);td:nth-of-type(3);tr:nth-last-of-type(1) td;p:first-of-type;p:last-of-type;span:only-child;
span:only-of-type;div:empty;:root;:root > body;button:not([disabled]);button:disabled;button:enabled;input:checked;
[class*="ca"];[class^="q"];[class$="u"];[class~="btn"];[lang|="en"];[class*=""];[class~=""];a[href$=".html"];.price;
.price + *;.price ~ *;h2 + p;h2~p;div div span;main article;article:has(h2);article:has(> a);div:has(+ div);:is(h1,h2);
:where(h1, h2);:is(.a, li) a;:not(div):not(span);:not(.x, .y);a:contains("Next");a:link;:lang(en);p::text;a::attr(href);
div.;.;#;##a;div >;> div;a b,;[a;[a=;[a=b c];a:foo;a:nth-child(;a:nth-child(x);a::before;div#x.y;#app;
button[aria-label="Next page"];[aria-label='next page' i];DIV;Div.Card;h\\31;.\\31 a;a\\:b;*|a;svg|a;svg;svg path;
table tr td;tr > td;thead th;title;head > *;html;body *;dl dt + dd;a:hover;a:first-child:last-child;a /* c */ b;;  h1  ;
:scope > div;[data-item]:nth-child(n+2);[data-item]:not(:first-child);option:selected;div:not(:has(a));td:nth-child(0);
td:nth-child(+2);td:nth-child(n);td:nth-child(-1);td:nth-child(2 of .a);.a.b.c;[x!=y];[class!="btn"];p::text, a;
a[href]:not([href^="http"]);é;.é;div[data-x="é"]""".replace("\n", "").split(";")
XPATH = """//h1;//*[@data-item];.//span;//li[1];//li[last()];(//li)[2];//a/@href;//text();//p/text();//td[position()=2];
//a[contains(@href,'id=')];//a[starts-with(normalize-space(.),'N')];//dt[normalize-space(.)="Price"]/following-sibling::dd[1];
count(//a);string(//h1);boolean(//a);//foo;//;//a[;];//a[@href;.;..;/;/html;/html/body/*;//*[self::h1 or self::h2];
//svg;//*[local-name()='svg'];//a|//h1;//a | ;$x;//a[$y];//a[.='$y'];ancestor::div;//li/ancestor::*[1];
//li/preceding-sibling::li;//*[@*];//button[not(@disabled)];1+1;'a';//DIV;//tr/td[2];
//*[translate(@aria-label,'NEXT','next')='next page']""".replace("\n", "").split(";")


def test_selectors_find_the_same_elements(page, site, captures):
    selectors = [{"css": c} for c in CSS] + [{"xpath": x} for x in XPATH]
    docs = [Doc(h) for h in captures[::4]]

    def ask(sel):
        try:
            to_selector(SelectorIn(**sel))
        except UserError:
            return "invalid"
        return [[e.root.get(RSID) for e in d.select(Selector(**sel), d.root)] for d in docs]

    got = page.evaluate(
        """async ([base, htmls, selectors]) => {
          const { Doc, valid, rsid } = await import(base + "dom.js");
          const docs = htmls.map((h) => Doc.parse(h, ""));
          return selectors.map((s) => (valid(s) ? docs.map((d) => d.select(s, d.root).map(rsid)) : "invalid"));
        }""",
        [site.url, [d.html for d in docs], selectors],
    )
    assert [(s, a, b) for s, b in zip(selectors, got, strict=True) if (a := ask(s)) != b] == []


def test_every_capture_with_every_version(twin):
    """Records, matches, boxes, health, strength and past runs."""
    twin.same("/api/adapters")
    twin.same("/api/status", drop=frozenset({"allow_hosts"}))
    for p in twin.same("/api/pages"):
        base = f"/api/pages/{p['app']}/{p['page']}"
        detail = twin.same(base)
        for r in detail["runs"]:
            twin.same(f"{base}/runs/{r['id']}")
            for pid, entries in twin.same(f"{base}/captures/{r['id']}")["pages"].items():
                for n in range(len(entries)):
                    twin.same(f"{base}/captures/{r['id']}/{pid}/{n}/elements")
            for v in detail["versions"]:
                draft = {"version": v["version"], "run": r["id"], "edits": []}
                twin.same(f"{base}/bench/evaluate", draft)
                twin.same(f"{base}/bench/strength", draft)
                twin.same(f"{base}/bench/repair", draft)
        for v in detail["versions"]:
            twin.same(f"{base}/bench/impact", {"version": v["version"], "run": r["id"], "edits": []})
    assert twin.asked > 250


@pytest.mark.parametrize("app", ["fathom-chandlery/parts", "northwind-ops/dashboard", "northwind-shop/catalog",
                                 "northwind-shop/product", "pipeline-crm/contact"])  # fmt: skip
def test_clicks_give_the_same_rules(twin, app):
    """For every field: a click on some elements of the first and the last capture, and a stronger rule."""
    base, rnd = f"/api/pages/{app}", random.Random(3)
    detail = twin.server(base)[1]
    for run in {detail["runs"][0]["id"], detail["runs"][-1]["id"]}:
        draft = {"version": detail["versions"][0]["version"], "run": run, "edits": []}
        elements = list(twin.server(f"{base}/captures/{run}/{app.split('/')[1]}/0/elements")[1])
        for entity in twin.server(f"{base}/bench/evaluate", draft)[1]["rules"]:
            for f in entity["fields"]:
                field = draft | {"entity": entity["entity"], "field": f["name"]}
                twin.same(f"{base}/bench/harden", field)
                for el in rnd.sample(elements, min(6, len(elements))):
                    twin.same(f"{base}/bench/pick", field | {"page": 0, "element": el})


def field(name, *selectors, **more):
    return {"target": "field", "entity": "parts", "field": name, "selectors": list(selectors), **more}


BAD_EDITS = [
    [field("price", {"css": "div >"})],
    [field("price", {"xpath": "//a[re:test(.,'x')]"})],
    [field("price", {"css": "a", "xpath": "//a"})],
    [field("price", {"css": "span", "attr": "a b"})],
    [field("price")],
    [field("nope", {"css": "a"})],
    [field("price", {"css": "a"}) | {"entity": "nope"}],
    [{"target": "container", "entity": "parts", "selectors": []}],
]
ODD_EDITS = [
    [{"target": "container", "entity": "parts", "selectors": [{"css": "li"}]}],
    [field("price", {"css": "span"}, transforms=[{"op": "parse_int"}])],
    [field("price", {"css": "span"}, transforms=[])],
    [field("price", {"css": "a::text"})],
    [field("price", {"xpath": "//a[$y]"})],
]


def test_edits_and_refusals(twin):
    for edits in BAD_EDITS + ODD_EDITS:
        for ask in ("evaluate", "impact", "strength"):
            twin.same(f"{PARTS}/bench/{ask}", {"version": 3, "run": "fathom-13", "edits": edits})
    for path in ("/api/pages/x/y", f"{PARTS}/runs/none", f"{PARTS}/captures/none", "/api/jobs/none"):
        assert twin.same(path)["detail"]
    twin.same(f"{PARTS}/runs/fathom-12/accept", method="POST")  # not held
    twin.same(f"{PARTS}/release", {"version": 3})  # active already
    twin.same(f"{PARTS}/release", method="DELETE")  # none is running
    twin.same(f"{PARTS}/bench/evaluate", {"version": 99, "run": "fathom-13", "edits": []})


# the server's browser also notes that it waited for a selector that never came; the demo has nothing to wait for
NOTES = frozenset({"notes"})
DAY = "demo/chandlery/index.html?day={}"


def visit(twin, day):
    out = twin.visit("fathom-chandlery", "parts", DAY.format(day))
    twin.same(PARTS, drop=NOTES)
    twin.same(f"{PARTS}/runs/{out['run']}", drop=NOTES)
    twin.same(f"{PARTS}/captures/{out['run']}")
    twin.same("/api/pages")
    return out


def test_repair_canary_and_promotion(twin):
    """The demo's story, next to a real browser visiting the shop on the same days."""
    fixes = twin.same(f"{PARTS}/bench/repair", {"version": 3, "run": "fathom-13", "edits": []})["edits"]
    draft = {"version": 3, "edits": fixes}
    for _ in range(2):  # the second one is a retry, not a second version
        assert twin.same(f"{PARTS}/bench/save", draft, key="save-key-0001")["version"] == 4
    twin.same(f"{PARTS}/compare/3/4", drop=frozenset({"diff"}))
    twin.same(f"{PARTS}/release", {"version": 4, "needed": 2})
    twin.same(f"{PARTS}/activate", {"version": 2})  # a canary is running
    assert visit(twin, 14)["version"] == 3
    assert visit(twin, 15)["version"] == 4  # promoted
    assert visit(twin, 16)["status"] == "ok"
    twin.same(f"{PARTS}/activate", {"version": 3, "expected": 1})  # someone else was faster
    twin.same(f"{PARTS}/activate", {"version": 3, "expected": 4})
    for v in (1, 3, 4):
        for how in ("native", "crawl4ai", "scrapy"):
            path = f"/api/registry/fathom-chandlery/parts/v/{v}/export?adapter={how}"
            assert twin.link(path) == twin.client.get(path).text


def test_a_worse_version_is_turned_down(twin):
    fixes = twin.server(f"{PARTS}/bench/repair", {"version": 3, "run": "fathom-13", "edits": []})[1]["edits"]
    wrong = [e for e in fixes if e.get("field") != "price"] + [field("price", {"css": "a"})]
    twin.same(f"{PARTS}/bench/save", {"version": 3, "edits": wrong}, key="save-key-0002")
    twin.same(f"{PARTS}/release", {"version": 4, "needed": 1})
    visit(twin, 14)
    twin.same(f"{PARTS}/release", {"version": 4})
    twin.same(f"{PARTS}/release", method="DELETE")
    twin.same(f"{PARTS}/activate", {"version": 4})
    assert visit(twin, 15)["status"] != "ok"


def test_two_people_edit_the_same_version(twin):
    first, second = [field("price", {"css": "b"})], [field("name", {"css": "h3"})]
    twin.same(f"{PARTS}/bench/save", {"version": 3, "edits": first}, key="save-key-0003")
    twin.same(f"{PARTS}/activate", {"version": 4})
    assert twin.same(f"{PARTS}/bench/save", {"version": 3, "edits": second}, key="save-key-0004")["merged"]
    twin.same(f"{PARTS}/bench/save", {"version": 3, "edits": first}, key="save-key-0005")
    twin.same(PARTS)


def test_publishing_schedule_and_downloads(twin):
    twin.same(f"{PARTS}/runs/fathom-13/accept", method="POST")  # held without records, so nothing to publish
    assert twin.same(f"{PARTS}/runs/fathom-09/accept", method="POST")["accepted"]
    for every in (120, 120, None, 1440, 90, 1):
        twin.same(
            f"{PARTS}/schedule", {"every_minutes": every, "max_pages": 5, "canary_runs": 2}, method="PUT"
        )
    twin.same(PARTS)
    for p in twin.server("/api/pages")[1]:
        base = f"/api/pages/{p['app']}/{p['page']}"
        run = twin.server(base)[1]["published"]["run"]
        for entity in twin.server(f"{base}/runs/{run}")[1]["data"]:
            path = f"{base}/data?entity={entity}&format="
            assert twin.link(f"{path}csv") == twin.client.get(f"{path}csv").content.decode()
            assert twin.link(f"{path}json").startswith('{"run":')


def test_gaps_are_filled_the_same(twin):
    """Held days, a repair, and the stored pages read again. Also a day that broken rules missed completely."""
    for p in twin.server("/api/pages")[1]:
        base = f"/api/pages/{p['app']}/{p['page']}"
        for entity in twin.same(f"{base}/history")["entities"]:
            for f in twin.same(f"{base}/history?entity={entity}")["fields"]:
                twin.same(f"{base}/history?entity={entity}&field={f['name']}")
            path = f"{base}/history?entity={entity}&format=csv"
            assert twin.link(path) == twin.client.get(path).content.decode()
    twin.same(f"{PARTS}/history?field=nope")
    twin.same(f"{PARTS}/history?entity=nope")
    assert twin.same(f"{PARTS}/fill", method="POST")["filled"] == []
    fixes = twin.same(f"{PARTS}/bench/repair", {"version": 3, "run": "fathom-13", "edits": []})["edits"]
    twin.same(f"{PARTS}/bench/save", {"version": 3, "edits": fixes}, key="save-key-0010")
    twin.same(f"{PARTS}/activate", {"version": 4})
    nothing = [{"target": "container", "entity": "parts", "selectors": [{"css": "p.nothing"}]}]
    twin.same(f"{PARTS}/bench/save", {"version": 4, "edits": nothing}, key="save-key-0011")
    twin.same(f"{PARTS}/activate", {"version": 5})
    assert visit(twin, 14)["status"] == "fail"
    twin.same(f"{PARTS}/activate", {"version": 4})
    out = twin.same(f"{PARTS}/fill", method="POST")
    assert [f["run"] for f in out["filled"][:1]] == ["fathom-13"] and len(out["filled"]) == 2
    held = out["filled"][1]["run"]
    twin.same(PARTS, drop=NOTES)
    twin.same("/api/pages")
    twin.same(f"{PARTS}/history")
    path = f"{PARTS}/history?entity=parts&format=csv"
    assert twin.link(path) == twin.client.get(path).content.decode()
    twin.same(f"{PARTS}/fill", method="POST")
    twin.same(f"{PARTS}/runs/{held}/accept", method="POST")
    for _ in range(2):
        twin.same(f"{PARTS}/runs/{held}/fill", method="DELETE", drop=NOTES)
    twin.same(f"{PARTS}/runs/fathom-13/fill", method="DELETE")
    twin.same(PARTS, drop=NOTES)


@pytest.mark.parametrize("app", ["northwind-ops/dashboard", "northwind-shop/catalog", "northwind-shop/product",
                                 "pipeline-crm/contact"])  # fmt: skip
def test_other_sites_run_again(twin, app):
    twin.visit(*app.split("/"))
    twin.same(f"/api/pages/{app}", drop=NOTES)


def test_viewer_can_look_but_not_change(twin):
    assert twin.demo("/api/session", {"role": "viewer"})[1]["role"] == "viewer"
    draft = {"version": 3, "run": "fathom-13", "edits": []}
    assert twin.demo(f"{PARTS}/bench/evaluate", draft)[0] == 200
    for path, body in (("/runs/fathom-13/accept", {}), ("/bench/save", draft), ("/release", {"version": 2})):
        assert twin.demo(PARTS + path, body)[0] == 403
    assert twin.demo("/api/jobs", {"op": "run", "app": "fathom-chandlery", "page": "parts"})[0] == 403
