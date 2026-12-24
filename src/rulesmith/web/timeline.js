// The history screen: one value of every record on every visit, and the visits that have none.
import { h, api, cap, day, plural, round, show, when, words } from "./core.js";
import { link } from "./transport.js";
import { badge, btn, card, chip, head, skeleton, spark, trend } from "./ui.js";

const SAY = { published: "Published", accepted: "Published by hand", filled: "Filled", partial: "Partly filled", held: "Held", failed: "Visit failed" };
const TONE = { accepted: "warn", filled: "accent", partial: "warn", held: "bad", failed: "bad" };
const has = (v) => v !== null && v !== undefined;
const missing = (v) => v.state === "held" || v.state === "failed";
export const gaps = (d) => d.runs.filter((r) => r.status === "fail" && !r.accepted && !r.filled && r.captured).length;

/** The history of the chosen records and field, loaded again only when a run changed. */
function load(app) {
  const { s } = app, want = { page: app.base(), entity: s.hEnt, field: s.hField, runs: s.detail.runs.map((r) => [r.id, r.status, r.accepted, r.filled?.at]), v: s.detail.active };
  const k = JSON.stringify(want), now = s.hist?.page === want.page ? s.hist : null;
  if (now?.k !== k) {
    s.hist = { ...now, page: want.page, k };
    const q = new URLSearchParams(Object.entries({ entity: s.hEnt, field: s.hField }).filter(([, v]) => v));
    api(`${app.base()}/history?${q}`).then((data) => { if (s.hist.k === k) { s.hist.data = data; app.render(); } }, (e) => { if (s.hist.k === k) { s.hist.error = e.message; app.render(); } });
  }
  return s.hist;
}

function moves(t, r) {
  const out = [];
  let last;
  r.values.forEach((v, i) => { if (!has(v)) return; if (last !== undefined && v !== last) out.push({ at: t.visits[i].at, was: last, now: v }); last = v; });
  return out;
}

const value = (v) => (typeof v === "number" ? round(v) : show(v));

export function historyTop(app) {
  const { s } = app, t = load(app).data;
  if (!t?.visits.length) return null;
  const none = t.visits.filter(missing), can = gaps(s.detail), n = t.visits.length;
  return h("section", { class: "card hero live" },
    h("div", { class: "grow" }, badge("glass", h("i", { class: "dot" }), plural(t.total, "record")),
      h("h2", null, none.length ? `${none.length} of ${n} visits ${none.length === 1 ? "has" : "have"} no data` : `${plural(n, "visit")} without a gap`),
      h("p", null, `${day(t.visits[0].at)} to ${day(t.visits.at(-1).at)}`)),
    h("div", { class: "days", role: "group", "aria-label": "Visits" }, t.visits.map((v) => { const text = `${when(v.at)}: ${SAY[v.state].toLowerCase()}, ${plural(v.records, "record")}`; return h("button", { type: "button", class: v.state, "aria-label": text, title: text, "data-key": `day-${v.run}`, onclick: () => { app.selectRun(v.run); app.go("runs"); } }); })),
    can && app.canEdit ? h("div", { class: "actions" }, btn("solid", "wand-sparkles", s.busy ? "Reading" : can === 1 ? "Fill the gap" : `Fill ${can} gaps`, { "data-key": "fill", disabled: s.busy, onclick: () => fill(app) })) : null);
}

async function fill(app) {
  const out = await app.call("fill", { method: "POST" });
  if (!out) return;
  if (out.filled.length) app.toast(`${plural(out.filled.length, "visit")} filled${out.left.length ? `, ${out.left.length} still held` : ""}`);
  else if (out.left.length) {
    const { run, reason } = out.left.at(-1), empty = !app.s.detail.runs.find((r) => r.id === run)?.records;
    app.toast(`Still held. ${cap(words(reason))}`, [empty ? "Repair the rules" : "Open the visit", () => { app.selectRun(run); app.go(empty ? "rules" : "runs"); }]);
  }
}

export const takeBack = (app, run) => app.call(`runs/${run}/fill`, { method: "DELETE" }, "Held again");

export function timeline(app) {
  const { s } = app, { data: t, error } = load(app);
  if (!t) return error ? card("empty", h("h2", null, cap(error))) : skeleton(7);
  const rows = t.records.map((r) => ({ ...r, moves: moves(t, r), seen: r.values.filter(has) }));
  const r = rows.find((x) => x.key === s.hKey) || rows.reduce((a, b) => (b.moves.length > (a?.moves.length ?? -1) ? b : a), null);
  const many = t.entities.length > 1 ? h("div", { class: "seg", role: "group", "aria-label": "Record type" }, t.entities.map((e) => h("button", { type: "button", "aria-pressed": e === t.entity ? "true" : "false", "data-key": `hent-${e}`, onclick: () => app.set({ hEnt: e, hField: null, hKey: null }) }, cap(words(e))))) : null;
  if (!r) return [many, card("empty", h("h2", null, t.visits.some((v) => v.records) ? "These records have no key to follow them by" : "No records yet"))];
  const num = t.fields.find((f) => f.name === t.field)?.type, number = num === "number" || num === "integer";
  const pick = (x) => { app.set({ hKey: x.key }); if (innerWidth <= 860) document.querySelector(".sheet .chart, .sheet .card")?.scrollIntoView({ block: "center" }); };
  const shown = s.hMoved ? rows.filter((x) => x.moves.length) : rows, name = (x) => x.label || x.key || cap(words(t.entity));
  const off = t.visits.map((v, i) => [v, i]).filter(([v]) => v.state !== "published" && v.state !== "accepted").reverse();
  return [
    h("div", { class: "grid g-side" },
      card("", h("div", { class: "card-head" }, h("div", { class: "grow" }, h("div", { class: "muted" }, `${cap(words(t.field))}, ${name(r)}`), h("div", { class: "big" }, value(r.seen.at(-1)), number && r.seen.length > 1 && r.seen[0] > 0 ? change(r.seen[0], r.seen.at(-1)) : null)),
        h("div", { class: "end" }, h("select", { class: "field auto", "aria-label": "Value", "data-key": "hfield", value: t.field, onchange: (e) => app.set({ hField: e.target.value }) }, t.fields.map((f) => h("option", { value: f.name }, cap(words(f.name))))))),
        number ? trend(t.visits.map((v, i) => ({ label: day(v.at), value: r.values[i], tone: v.state, tip: `${day(v.at)}, ${SAY[v.state].toLowerCase()}`, key: `tp-${v.run}` })), { name: `${words(t.field)} of ${name(r)}` }) : steps(r),
        number ? h("div", { class: "row key wide" }, [["published", "Published"], ["filled", "Read again"], ["held", "No data"]].map(([c, x]) => h("span", { class: "key" }, h("i", { class: `mark-${c}` }), x))) : null),
      h("div", { class: "stack" },
        number ? card("flush", head("activity", "Changes", h("span", { class: "muted small" }, r.moves.length)), r.moves.length ? changes(r.moves) : h("p", { class: "pad muted" }, "Same value on every visit")) : null,
        off.length ? card("flush", head("history", "Not as published", h("span", { class: "muted small" }, off.length)), h("div", { class: "list" }, off.slice(0, 6).map(([v]) => h("div", null,
          h("div", { class: "grow" }, h("b", null, day(v.at)), h("div", { class: "small muted" }, v.state === "filled" || v.state === "partial" ? `${plural(v.records, "record")} read again with v${v.version}` : cap(words(v.reason)))),
          badge(TONE[v.state], SAY[v.state]), app.canEdit && ["filled", "partial"].includes(v.state) ? btn("sm", "undo-2", "Undo", { "data-key": `unfill-${v.run}`, disabled: s.busy, onclick: () => takeBack(app, v.run) }) : null)))) : null)),
    card("flush", h("div", { class: "card-head" }, chip("table-2", t.total > rows.length ? `First ${rows.length} of ${t.total} records` : cap(words(t.entity))), many,
        h("div", { class: "end" },
          h("div", { class: "seg", role: "group", "aria-label": "Records shown" }, [["All", false], ["Changed", true]].map(([x, v]) => h("button", { type: "button", "aria-pressed": !!s.hMoved === v ? "true" : "false", "data-key": `moved-${v}`, onclick: () => app.set({ hMoved: v }) }, x))),
          h("a", { class: "btn sm primary", "data-key": "hcsv", href: link(`${app.base()}/history?entity=${encodeURIComponent(t.entity)}&format=csv`), download: `${s.app}-${s.page}-history.csv` }, "All visits, CSV"))),
      shown.length ? h("div", { class: "scroll tall", tabindex: "0", role: "region", "aria-label": "Records over time" }, h("table", null,
        h("thead", null, h("tr", null, ["Record", number && "Trend", "Latest", "First", number && "Low", number && "High", "Changes"].filter(Boolean).map((c) => h("th", { scope: "col", class: number && !["Record", "Trend"].includes(c) || c === "Changes" ? "r" : null }, c)))),
        h("tbody", null, shown.map((x) => { const cls = number ? "r" : "cut", cell = (v) => h("td", { class: cls }, has(v) ? value(v) : "–"); return h("tr", { class: `pick ${x === r ? "on" : ""}`, onclick: () => pick(x) },
          h("td", { class: "cut" }, h("button", { type: "button", class: "cell", "data-key": `h-${x.key}` }, name(x)), x.label && x.key ? h("span", { class: "sub" }, x.key) : null),
          number ? h("td", { class: "mini" }, spark(x.values)) : null, cell(x.seen.at(-1)), cell(x.seen[0]), number ? [cell(x.seen.length ? Math.min(...x.seen) : null), cell(x.seen.length ? Math.max(...x.seen) : null)] : null, h("td", { class: "r" }, x.moves.length)); })))) : h("p", { class: "pad muted" }, "Nothing changed"))];
}

function change(a, b) {
  const p = Math.round(((b - a) / a) * 1000) / 10;
  return badge(p ? "accent" : "", p ? `${p > 0 ? "+" : "−"}${Math.abs(p)}%` : "No change");
}
const changes = (list) => h("div", { class: "list moves" }, list.slice(-6).reverse().map((m) => h("div", null, h("span", { class: "muted small grow" }, day(m.at)), h("span", { class: "was" }, value(m.was)), h("b", null, value(m.now)))));
const steps = (r) => (r.moves.length ? changes(r.moves) : h("p", { class: "well muted" }, "Same value on every visit"));
