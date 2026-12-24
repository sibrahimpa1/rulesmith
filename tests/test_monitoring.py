"""Quality checks, canary releases, strength, the workbench and the schedule.

Pages come from the recorded demo history, so nothing here needs a browser: a "visit" replays a capture.
"""

import json
import re

import pytest
from fastapi.testclient import TestClient

from rulesmith import demo_seed, monitor, service, workbench
from rulesmith.api import create_app
from rulesmith.browser import BrowserError, Capture
from rulesmith.dom import Doc
from rulesmith.engine import replay_ruleset
from rulesmith.guard import BudgetExceeded
from rulesmith.maintain import semantic_changes
from rulesmith.pages_api import csv_cell, to_csv
from rulesmith.quality import check, measure, verdict
from rulesmith.rules.models import FieldRule, Selector
from rulesmith.store import Store
from rulesmith.strength import best_chain, field_strength, variants
from rulesmith.workbench import Edit, UserError

APP, PAGE = "fathom-chandlery", "parts"
REF = (APP, PAGE)
NOW = 1_800_000_000.0


@pytest.fixture
def seeded(isolated_home):
    assert demo_seed.install(now=NOW)
    return Store(isolated_home / "rulesmith.db")


def snap(run):
    return monitor.snapshots().load(*REF, run)


def rules(version=None):
    return service.registry().load(*REF, version)


def edit(field, css=None, xpath=None, attr="text", target="field"):
    return Edit(
        target=target, entity="parts", field=field, selectors=[{"css": css, "xpath": xpath, "attr": attr}]
    )


@pytest.fixture
def visit(seeded, monkeypatch):
    """Run the page as if the site looked like one of the recorded days."""

    class FakeBrowser:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

    monkeypatch.setattr(service, "Browser", FakeBrowser)
    n = 0

    def go(day, rid=None, change=None):
        nonlocal n
        n += 1

        def fake_run(rs, b, url=None, max_detail=3, screenshot=True):
            docs = snap(day).docs()
            if change:
                docs = {k: [Doc(change(d.html), d.url) for d in v] for k, v in docs.items()}
            out = replay_ruleset(rs, docs)
            out.shots = {k: [Capture(url=d.url, html=d.html, title="") for d in v] for k, v in docs.items()}
            return out

        monkeypatch.setattr(monitor, "run_ruleset", fake_run)
        return monitor.run_site(seeded, *REF, rid or f"t{n}", now=NOW + n * 86400)

    return go


# ------------------------------------------------------------------------------- recorded history


def test_demo_history_tells_the_story_the_code_produced(seeded):
    runs = {r["id"]: r for r in seeded.runs(*REF)}
    assert len(runs) == 14
    assert runs["fathom-09"]["status"] == "fail"  # wrong prices in the feed
    jump = next(f for f in runs["fathom-09"]["findings"] if f["check"] == "jump")
    assert jump["field"] == "price" and jump["cause"] == "site" and jump["rows"][0]["before"]
    assert runs["fathom-13"]["findings"][0]["cause"] == "rules"  # the redesign
    v3, v2 = seeded.releases(*REF)
    assert v2["state"] == "rolled_back" and "stock" in v2["reason"]
    assert v3["state"] == "done" and [c["result"] for c in v3["checks"]] == ["pass", "hold", "pass", "pass"]
    assert monitor.published(seeded, *REF)["id"] == "fathom-12"
    assert max(r["at"] for r in runs.values()) < NOW
    assert not demo_seed.install(now=NOW)  # never on top of existing data


def test_replaying_a_capture_gives_the_recorded_records(seeded):
    for rid in ("fathom-03", "fathom-08", "fathom-12"):
        r = seeded.run(rid)
        got = replay_ruleset(rules(r["version"]), snap(rid).docs()).entities["parts"].records
        assert got == r["data"]["parts"]


# ------------------------------------------------------------------------------- quality checks


def history(seeded, until):
    return monitor.history(seeded, *REF, before=seeded.run(until)["at"])


def judge_data(seeded, change):
    """Findings for day 12 after `change` was applied to its records."""
    r = seeded.run("fathom-12")
    rs = rules(3)
    run = replay_ruleset(rs, snap("fathom-12").docs())
    change(run.entities["parts"])
    data = {"parts": run.entities["parts"].records}
    assert r
    return check(measure(run, rs), data, rs, history(seeded, "fathom-12"))


def test_clean_day_has_no_failures(seeded):
    assert verdict(judge_data(seeded, lambda e: None)) != "fail"


def test_half_the_records_missing_is_held(seeded):
    def cut(e):
        del e.records[10:], e.hits[10:]

    found = judge_data(seeded, cut)
    assert ("records", "fail") in {(f.check, f.level) for f in found}


def test_same_value_everywhere_is_held(seeded):
    def flat(e):
        for r in e.records:
            r["brand"] = "Menu"

    found = judge_data(seeded, flat)
    assert any(f.check == "constant" and f.field == "brand" and f.level == "fail" for f in found)


def test_two_moved_prices_are_not_a_jump(seeded):
    def move(e):
        for r in e.records[:2]:
            r["price"] = r["price"] * 10

    assert not [f for f in judge_data(seeded, move) if f.check == "jump"]


def test_a_field_that_goes_missing_on_most_records_is_held(seeded):
    def lose(e):
        for r in e.records[:16]:
            r["price"] = None

    found = [f for f in judge_data(seeded, lose) if f.field == "price"]
    assert found and found[0].level == "fail" and "16 of 24" in found[0].text


def test_first_run_has_no_history_to_fail_against(seeded):
    rs = rules(1)
    run = replay_ruleset(rs, snap("fathom-00").docs())
    found = check(measure(run, rs), {"parts": run.entities["parts"].records}, rs, [])
    assert verdict(found) == "ok"


# ------------------------------------------------------------------------------- strength


def test_strength_separates_a_test_id_from_a_class_chain():
    html = "<body><ul>" + "".join(
        f'<li class="it" data-testid="it" data-rs-id="{i}"><b class="n">N{i}</b><span class="p" data-testid="p">{i}</span></li>'
        for i in range(6)
    )
    doc = Doc(html + "</ul></body>", "http://demo.test/")
    ids = [x.root.get("data-rs-id") for x in doc.root.css("li")]
    vs = variants(doc, ids)
    truth = list(range(6))

    def f(*sels):
        return FieldRule(name="p", type="integer", selectors=[Selector(**s) for s in sels],
                         transforms=[{"op": "parse_int"}])  # fmt: skip

    only_class = field_strength(f({"css": ".p"}), truth, vs)
    both = field_strength(f({"css": '[data-testid="p"]'}, {"css": ".p"}), truth, vs)
    assert only_class.survived["classes"] < 1 and only_class.survived["test_ids"] == 1
    assert both.strength > only_class.strength and both.survived["classes"] == 1
    # a position that drifts onto the neighbour reads something else, which costs more than nothing
    pool = [Selector(xpath="./span[1]"), Selector(css='[data-testid="p"]'), Selector(css=".p")]
    _, st, single = best_chain(f({"css": ".p"}), pool, truth, vs)
    assert len(single) == 3 and st.strength >= max(s.strength for s in single)
    assert st.strength - 2 * st.wrong >= both.strength - 2 * both.wrong


def test_strength_leaves_the_capture_untouched(seeded):
    s = snap("fathom-12")
    before = [d.html for d in s.docs()["parts"]], len(list(s.docs()["parts"][0].root.root.iter()))
    workbench.strengths(rules(3), s)
    assert before == ([d.html for d in s.docs()["parts"]], len(list(s.docs()["parts"][0].root.root.iter())))


# ------------------------------------------------------------------------------- workbench


def test_click_on_a_redesigned_page_finds_records_and_field(seeded):
    s = snap("fathom-13")
    el = s.docs()["parts"][0].root.css("[data-price]")[1].root.get("data-rs-id")
    res = workbench.pick(rules(3), s, "parts", "price", 0, el)
    assert [e["target"] for e in res["edits"]] == ["container", "next"]
    best = res["choices"][0]
    assert best["filled"] == best["of"] == 12 and best["sample"][1] == 44.2
    edits = [Edit.model_validate(e) for e in res["edits"]]
    edits.append(Edit(target="field", entity="parts", field="price", selectors=best["selectors"],
                      transforms=best["transforms"]))  # fmt: skip
    out = workbench.evaluate(workbench.apply_edits(rules(3), edits), s)["entities"][0]
    assert out["total"] == 12 and out["records"][1]["values"]["price"]["v"] == 44.2
    assert out["records"][1]["values"]["price"]["box"]


def test_click_outside_a_record_is_explained(seeded):
    s = snap("fathom-13")
    h1 = s.docs()["parts"][0].root.css("h1")[0].root.get("data-rs-id")
    with pytest.raises(UserError, match="not inside"):
        workbench.pick(rules(3), s, "parts", "price", 0, h1)


def test_repair_uses_known_values_to_tell_two_numbers_apart(seeded):
    """On the redesigned page the rating label also parses as a whole number; the stock line is right."""
    s = snap("fathom-13")
    res = workbench.auto_repair(seeded, rules(3), s)
    fixed = workbench.apply_edits(rules(3), [Edit.model_validate(e) for e in res["edits"]])
    recs = replay_ruleset(fixed, s.docs()).entities["parts"].records
    truth = json.loads((demo_seed.PROJECT_ROOT / "demo_apps/ground_truth/chandlery-parts.json").read_text())
    want = {r["sku"]: r for r in truth["parts"]}
    assert len(recs) == 12
    for r in recs:
        for name in ("name", "brand", "price", "stock", "rating"):
            assert r[name] == want[r["sku"]][name], name


def test_impact_shows_where_a_draft_would_have_failed(seeded):
    draft = workbench.apply_edits(rules(1), [edit("stock", css='[data-testid="stock"]')])
    cells = {c["run"]: c["cells"]["parts.stock"] for c in workbench.impact(seeded, draft)}
    assert cells["fathom-05"]["same"] == 24
    assert cells["fathom-06"]["lost"] == 24
    wrong = workbench.apply_edits(rules(1), [edit("brand", css="h2")])
    cells = {c["run"]: c["cells"]["parts.brand"] for c in workbench.impact(seeded, wrong)}
    assert cells["fathom-05"]["changed"] == 24


def test_saving_on_a_moved_base_merges_or_reports_the_clash(seeded):
    ok = workbench.save_draft(seeded, *REF, 1, [edit("name", css="h2 > a")], "editor", None, None)
    assert ok["merged"] and ok["parent"] == 3
    new, active = rules(ok["version"]), rules(3)
    assert new.entity("parts").field("price").selectors == active.entity("parts").field("price").selectors
    assert new.entity("parts").field("name").selectors[0].css == "h2 > a"
    with pytest.raises(monitor.VersionConflict, match="price"):
        workbench.save_draft(seeded, *REF, 1, [edit("price", css=".x")], "editor", None, None)


def test_saving_twice_with_one_key_makes_one_version(seeded):
    a = workbench.save_draft(seeded, *REF, 3, [edit("name", css="h2 > a")], "editor", None, "k1")
    b = workbench.save_draft(seeded, *REF, 3, [edit("name", css="h2 > a")], "editor", None, "k1")
    assert a["version"] == b["version"]


@pytest.mark.parametrize(
    "bad",
    [
        {"css": "a[["},
        {"xpath": "//a["},
        {"xpath": "//a[re:test(., '(a+)+$')]"},
        {"css": "a", "xpath": "//a"},
        {},
    ],
)
def test_bad_selectors_are_refused(seeded, bad):
    with pytest.raises(UserError):
        workbench.apply_edits(rules(1), [Edit(target="field", entity="parts", field="name", selectors=[bad])])


def test_new_regex_steps_are_refused(seeded):
    e = edit("name", css="h2").model_copy(update={"transforms": None})
    data = e.model_dump() | {"transforms": [{"op": "regex", "pattern": "(a+)+$"}]}
    with pytest.raises(UserError, match="regex"):
        workbench.apply_edits(rules(1), [Edit.model_validate(data)])


# ------------------------------------------------------------------------------- runs and releases


def test_held_run_keeps_the_last_good_data(seeded, visit):
    before = monitor.published(seeded, *REF)["id"]
    assert visit("fathom-09")["status"] == "fail"
    assert monitor.published(seeded, *REF)["id"] == before


def test_running_the_same_job_again_changes_nothing(seeded, visit):
    v = workbench.save_draft(seeded, *REF, 3, [edit("name", css="h2 > a")], "editor", None, None)["version"]
    seeded.set_site(*REF)
    # the newest capture is the redesign, where every old rule fails, so take it out of the way
    with seeded.tx() as c:
        c.execute("DELETE FROM runs WHERE id='fathom-13'")
    monitor.start_release(seeded, *REF, v, "editor", needed=3)
    visit("fathom-12", rid="same")
    visit("fathom-12", rid="same")
    assert seeded.open_release(*REF)["passed"] == 1
    with seeded.tx() as c:  # crash between judging the canary and storing the run
        c.execute("DELETE FROM runs WHERE id='same'")
    visit("fathom-12", rid="same")
    assert seeded.open_release(*REF)["passed"] == 1


@pytest.fixture
def canary(seeded, visit):
    with seeded.tx() as c:
        c.execute("DELETE FROM runs WHERE id='fathom-13'")

    def start(e, needed=2):
        v = workbench.save_draft(seeded, *REF, 3, [e], "editor", None, None)["version"]
        monitor.start_release(seeded, *REF, v, "editor", needed=needed)
        return v

    return start


def test_canary_promotes_after_clean_runs(seeded, visit, canary):
    v = canary(edit("name", css="h2 > a"))
    visit("fathom-12")
    assert service.registry().index(*REF)["active"] == 3
    assert visit("fathom-12")["version"] == v  # this visit already publishes with the new rules
    assert service.registry().index(*REF)["active"] == v
    assert seeded.open_release(*REF)["state"] == "watch"
    for _ in range(monitor.WATCH_RUNS):
        visit("fathom-12")
    assert seeded.releases(*REF)[0]["state"] == "done"


def test_canary_is_not_blamed_for_values_both_versions_read(seeded, visit, canary):
    canary(edit("name", css="h2 > a"))
    bump = lambda h: re.sub(r"(\d+) in stock", lambda m: f"{int(m[1]) + 2} in stock", h)  # noqa: E731
    visit("fathom-12", change=bump)
    assert seeded.open_release(*REF)["passed"] == 1


def test_a_fallback_only_edit_counts_as_an_edit(seeded):
    old, new, same = rules(3), rules(3), rules(3)
    f = next(f for _, e in new.entities() for f in e.fields if f.name == "name")
    f.selectors = f.selectors[:1]
    assert monitor.edited_fields(old, new) == {("parts", "name")}
    (c,) = semantic_changes(old, new)
    assert (c["kind"], c["field"], c["new"]) == ("fallbacks", "name", None) and c["old"]
    for _, e in same.entities():
        for f in e.fields:
            f.selectors[0].strategy = "manual"  # how it was found is not what it reads
    assert monitor.edited_fields(old, same) == set() and semantic_changes(old, same) == []


def test_canary_stops_when_a_field_breaks(seeded, visit, canary):
    v = canary(edit("name", css="h2 > a"))
    visit("fathom-12", change=lambda h: h.replace("<h2", "<h4").replace("</h2>", "</h4>"))
    rel = seeded.releases(*REF)[0]
    assert rel["state"] == "rolled_back" and "name" in rel["reason"]
    idx = service.registry().index(*REF)
    assert idx["active"] == 3 and idx["versions"][v - 1]["status"] == "rejected"


def test_canary_holds_when_the_site_itself_is_wrong(seeded, visit, canary):
    canary(edit("name", css="h2 > a"))
    visit("fathom-09")
    rel = seeded.open_release(*REF)
    assert rel["passed"] == 0 and rel["checks"][-1]["result"] == "hold"


def test_watch_goes_back_when_only_the_new_version_fails(seeded, visit, canary):
    canary(edit("name", css="h2 > a"), needed=1)
    visit("fathom-12")
    # the page loses the link inside the heading; the old rule reads the name another way
    old = rules(3).entity("parts").field("name").selectors
    broken = lambda h: h.replace("<h2", "<h4").replace("</h2>", "</h4>")  # noqa: E731
    survives = replay_ruleset(
        rules(3), {"parts": [Doc(broken(d.html), d.url) for d in snap("fathom-12").docs()["parts"]]}
    )
    assert old and all(r["name"] for r in survives.entities["parts"].records)
    visit("fathom-12", change=broken)
    assert service.registry().index(*REF)["active"] == 3
    assert seeded.releases(*REF)[0]["state"] == "rolled_back"


def test_a_version_that_fails_on_the_latest_page_cannot_start(seeded):
    v = workbench.save_draft(seeded, *REF, 3, [edit("name", css="h2 > a")], "editor", None, None)["version"]
    with pytest.raises(UserError, match="fails on the latest capture"):
        monitor.start_release(seeded, *REF, v, "editor")


def test_a_repair_that_can_turn_the_page_again_may_start(seeded):
    res = workbench.auto_repair(seeded, rules(3), snap("fathom-13"))
    edits = [Edit.model_validate(e) for e in res["edits"]]
    v = workbench.save_draft(seeded, *REF, 3, edits, "editor", None, None)["version"]
    assert monitor.start_release(seeded, *REF, v, "editor")["version"] == v
    with pytest.raises(monitor.VersionConflict):  # one release per page
        monitor.start_release(seeded, *REF, 1, "editor")


def test_manual_switch_during_a_canary_is_refused(seeded, canary):
    canary(edit("name", css="h2 > a"))
    with pytest.raises(monitor.VersionConflict):
        monitor.activate(seeded, *REF, 1, "editor")
    monitor.stop_release(seeded, *REF, "editor")
    monitor.activate(seeded, *REF, 1, "editor", expected=3)
    assert service.registry().index(*REF)["active"] == 1


# ------------------------------------------------------------------------------- schedule


def test_schedule_queues_each_due_page_once(seeded):
    queued = []
    s = monitor.Scheduler(seeded, lambda a, p: queued.append((a, p)))
    with seeded.tx() as c:
        c.execute("UPDATE sites SET every_minutes=NULL")
    seeded.set_site(*REF, every_minutes=60, next_at=NOW - 7 * 86400)  # a week of downtime
    assert s.step(NOW) == 1 and s.step(NOW + 1) == 0
    assert queued == [REF]
    assert seeded.site(*REF)["next_at"] > NOW + 3000


def test_failed_visits_back_off_and_then_pause(seeded, visit, monkeypatch):
    def down(*a, **k):
        raise BrowserError("the site did not answer")

    seeded.set_site(*REF, every_minutes=15, next_at=NOW)
    monkeypatch.setattr(monitor, "run_ruleset", down)
    waits = []
    for n in range(monitor.PAUSE_AFTER):
        with pytest.raises(BrowserError):
            monitor.run_site(seeded, *REF, f"down{n}", now=NOW + n)
        waits.append(seeded.site(*REF)["next_at"] - NOW - n)
    assert waits[1] > waits[0] and seeded.site(*REF)["paused"]
    assert APP not in {s["app"] for s in seeded.due(NOW + 10**7)}
    assert monitor.published(seeded, *REF)["id"] == "fathom-12"


def test_running_out_of_pages_on_the_first_request_is_recorded(seeded, visit, monkeypatch):
    def spent(*a, **k):
        raise BudgetExceeded("page limit of 1 reached")

    monkeypatch.setattr(monitor, "run_ruleset", spent)
    with pytest.raises(BudgetExceeded):
        monitor.run_site(seeded, *REF, "spent", now=NOW)
    assert seeded.run("spent")["status"] == "error"


def test_old_captures_are_removed_and_runs_kept(seeded, visit, monkeypatch):
    monkeypatch.setattr(monitor, "KEEP_CAPTURES", 5)
    visit("fathom-12")
    kept = [r["id"] for r in seeded.runs(*REF) if r["captured"]]
    assert len(kept) == 5 and len(seeded.runs(*REF)) == 15
    with pytest.raises(FileNotFoundError):
        snap("fathom-00")


# ------------------------------------------------------------------------------- HTTP


@pytest.fixture
def client(seeded):
    return TestClient(create_app())


BASE = f"/api/pages/{APP}/{PAGE}"


def test_pages_api_round_trip(client):
    listed = client.get("/api/pages").json()
    assert "northwind-shop-v2" not in {p["app"] for p in listed}
    mine = next(p for p in listed if p["app"] == APP)
    assert mine["status"] == "fail" and "Nothing found" in mine["problem"]
    d = client.get(BASE).json()
    assert d["active"] == 3 and d["published"]["run"] == "fathom-12" and "data" not in d["runs"][0]

    draft = {"version": 3, "run": "fathom-13", "edits": []}
    fix = client.post(f"{BASE}/bench/repair", json=draft).json()
    draft["edits"] = fix["edits"]
    assert client.post(f"{BASE}/bench/evaluate", json=draft).json()["entities"][0]["total"] == 12
    assert client.post(f"{BASE}/bench/strength", json=draft).json()["parts.price"]["strength"] > 0.9
    saved = client.post(f"{BASE}/bench/save", json={"version": 3, "edits": fix["edits"]}).json()
    rel = client.post(f"{BASE}/release", json={"version": saved["version"]})
    assert rel.status_code == 200 and rel.json()["state"] == "canary"
    assert client.post(f"{BASE}/release", json={"version": saved["version"]}).status_code == 409
    assert client.delete(f"{BASE}/release").status_code == 200


def test_held_data_is_not_served_until_accepted(client, seeded):
    assert client.get(f"{BASE}/data").json()["run"] == "fathom-12"
    assert client.post(f"{BASE}/runs/fathom-13/accept").status_code == 400  # nothing in it
    assert client.post(f"{BASE}/runs/fathom-12/accept").status_code == 409  # already good
    with seeded.tx() as c:
        c.execute("DELETE FROM runs WHERE app=? AND id > 'fathom-09'", (APP,))
    assert client.get(f"{BASE}/data").json()["run"] == "fathom-08"
    assert client.post(f"{BASE}/runs/fathom-09/accept").status_code == 200
    assert client.get(f"{BASE}/data").json()["run"] == "fathom-09"


def test_run_of_another_page_is_not_reachable(client):
    assert client.get("/api/pages/northwind-shop/catalog/runs/fathom-12").status_code == 404
    assert client.post("/api/pages/northwind-shop/catalog/runs/fathom-09/accept").status_code == 404
    assert client.get("/api/pages/northwind-shop/catalog/captures/fathom-12").status_code == 404


@pytest.mark.parametrize("bad", ["..", "%2e%2e", "a%2F..%2Fb", "x" * 60])
def test_capture_paths_cannot_escape(client, bad):
    assert client.get(f"{BASE}/captures/{bad}/parts/0.jpg").status_code in {404, 422}


def test_csv_cells_cannot_run_as_formulas():
    out = to_csv([{"name": "=HYPERLINK(1)", "n": -3, "t": "\t=1", "ok": "a,b"}], ["name", "n", "t", "ok"])
    assert "'=HYPERLINK(1)" in out and ",-3," in out and "'\t=1" in out and '"a,b"' in out
    assert csv_cell(" @x") == "' @x"


def test_viewer_may_preview_but_not_change(isolated_home, monkeypatch, seeded):
    monkeypatch.setenv("RULESMITH_TOKEN", "editor-token-0123456789")
    monkeypatch.setenv("RULESMITH_VIEW_TOKEN", "viewer-token-0123456789")
    c = TestClient(create_app())
    head = {"authorization": "Bearer viewer-token-0123456789"}
    draft = {"version": 3, "run": "fathom-12", "edits": []}
    assert c.post(f"{BASE}/bench/evaluate", json=draft).status_code == 401
    assert c.post(f"{BASE}/bench/evaluate", json=draft, headers=head).status_code == 200
    for method, path, body in [
        ("POST", "bench/save", {"version": 3, "edits": [edit("name", css="h2").model_dump()]}),
        ("POST", "release", {"version": 1}),
        ("POST", "activate", {"version": 1}),
        ("PUT", "schedule", {"every_minutes": 60}),
        ("POST", "runs/fathom-09/accept", None),
        ("DELETE", "release", None),
    ]:
        assert c.request(method, f"{BASE}/{path}", json=body, headers=head).status_code == 403, path
