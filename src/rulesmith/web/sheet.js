// The screens: overview, rules, data, runs, releases and settings.
import { h, api, ago, cap, day, label, pct, plural, round, sel, short, show, title, when, words } from "./core.js";
import { gaps, historyTop, takeBack, timeline } from "./timeline.js";
import { link } from "./transport.js";
import { area, badge, btn, card, chip, empty, head, icon, iconBtn, kpi, ring, skeleton, spark, status } from "./ui.js";

export const VIEWS = { overview: "Overview", page: "Page", rules: "Rules", data: "Data", history: "History", runs: "Runs", releases: "Releases", settings: "Settings" };
export const NAV = [["overview", "layout-dashboard"], ["rules", "square-mouse-pointer"], ["data", "table-2"], ["runs", "history"], ["releases", "rocket"], ["settings", "settings"]];
const NAMES = { container: "Records", next: "Next page" };
const TYPES = { string: "type", number: "hash", integer: "hash", boolean: "toggle-left", date: "calendar", url: "link", email: "mail" };

export function sheet(app) {
  const { s } = app;
  if (s.error) return empty("triangle-alert", cap(s.error.message), h("a", { class: "btn", href: "#/" }, "Go to the first page"));
  if (!s.pages?.length) return s.pages ? empty("globe", "No pages configured") : skeleton(6);
  if (s.view === "overview") return overview(app);
  if (!s.detail) return skeleton(6);
  if (!s.detail.versions.length && s.view !== "settings") {
    return empty("wand-sparkles", "No rules yet", app.canEdit ? btn("primary", "wand-sparkles", s.job ? "Writing rules" : "Write rules", { disabled: !!s.job, onclick: () => app.job("generate") }) : null);
  }
  return ({ rules, data, history: timeline, runs, releases, settings }[s.view] || rules)(app);
}

/** The coloured card above a screen: what is going on and the next step. */
export function banner(app) {
  const { s } = app;
  if (s.error || !s.detail?.versions.length || s.view === "overview" || s.view === "settings") return null;
  if (s.view === "releases") return release(app);
  if (s.view === "data") return s.run ? dataTop(app) : null;
  if (s.view === "history") return historyTop(app);
  if (s.view === "runs") return null;
  return result(app);
}

const lower = (t) => t[0].toLowerCase() + t.slice(1);
const worst = (list) => list.slice().sort((a, b) => (a.level === "fail" ? 0 : 1) - (b.level === "fail" ? 0 : 1));
const held = (r) => ["fail", "error"].includes(r?.status) && !r.accepted;
const say = (f) => `${cap(words(f.field || f.entity))}: ${lower(f.text)}`;
const slug = (s) => [s.app, s.page].map(encodeURIComponent).join("/");

/** What went wrong with a run: a headline and the cause. */
function problem(r) {
  const bad = r.findings.filter((f) => f.level === "fail"), site = bad.length && bad.every((f) => f.cause === "site");
  return { bad, site, text: bad.length ? say(bad[0]) : r.notes?.[0] || "The visit failed", more: bad.length - 1, cause: bad.length ? (site ? "The page layout is unchanged" : "The page layout changed") : null };
}

function entities(app) {
  const { s } = app, es = s.values?.entities || [];
  if (es.length < 2) return null;
  return h("div", { class: "seg", role: "group", "aria-label": "Record type" }, es.map((e, i) => h("button", { type: "button", "aria-pressed": i === s.ent ? "true" : "false", "data-key": `ent-${i}`, onclick: () => app.set({ ent: i }) }, cap(words(e.entity)))));
}

// --------------------------------------------------------------------------------- overview

function overview(app) {
  const { s } = app, d = s.detail, pages = s.pages, stuck = pages.filter(held), total = pages.reduce((n, p) => n + (p.records || 0), 0);
  const first = stuck[0], recent = (d?.runs || []).slice(0, 14), clean = recent.filter((r) => !held(r)).length;
  const open = (p, view = "rules") => ({ href: `#/${encodeURIComponent(p.app)}/${encodeURIComponent(p.page)}/${view}` });
  const releasing = pages.filter((p) => p.release), todo = [
    ...stuck.slice(1).map((p) => [p, "Run held", p.problem, "Repair", "rules"]),
    ...releasing.filter((p) => p !== first).map((p) => [p, p.release.state === "canary" ? `v${p.release.version} in canary` : `v${p.release.version} being watched`, title(p.app), "Open", "releases"]),
    ...pages.filter((p) => !p.active).map((p) => [p, "No rules yet", title(p.app), "Write rules", "rules"]),
    ...pages.filter((p) => p.paused).map((p) => [p, "Schedule paused", p.paused, "Open", "settings"]),
  ];
  return [
    h("div", { class: "grid g4" },
      kpi("var(--a2)", "Pages", pages.length, badge(stuck.length ? "bad" : "good", stuck.length ? `${stuck.length} held` : "All working")),
      kpi("var(--good)", "Records read", total.toLocaleString("en-GB"), badge("", `${pages.filter((p) => p.records).length} pages`)),
      kpi("var(--chart)", "Clean runs", recent.length ? pct(clean / recent.length) : "–", badge("", `last ${recent.length}`)),
      kpi("var(--warn)", "Releases", releasing.length, badge(releasing.length ? "accent" : "", releasing.length ? "In progress" : "None open"))),
    h("div", { class: "grid g-side" },
      card("", h("div", { class: "card-head" }, h("div", null, h("div", { class: "muted" }, `Records per visit, ${title(s.app)}`), h("div", { class: "big" }, d?.runs[0] ? plural(d.runs[0].records, "record") : "–")), h("div", { class: "end" }, h("a", { class: "btn sm", ...open(s, "runs") }, "All runs", icon("arrow-right")))),
        d ? history(app, d.runs.slice(0, 14)) : h("div", { class: "chart-wait" })),
      first ? h("section", { class: "card hero" }, h("div", { class: "row" }, badge("glass stop", h("i", { class: "dot" }), "Run held"), h("span", { class: "muted small" }, ago(first.last_at))),
        h("h2", null, title(first.app)), h("p", null, cap(first.problem || "The visit failed")), h("div", { class: "fill" }), h("p", { class: "huge" }, h("b", null, first.records ?? 0), `${first.records === 1 ? "record" : "records"} with v${first.active}${first.release ? `, v${first.release.version} ${first.release.state === "canary" ? "in canary" : "watched"}` : ""}`),
        h("a", { class: "btn", "data-key": "first", ...open(first, first.release ? "releases" : "rules") }, first.release ? `Open v${first.release.version}` : "Repair the rules", icon("arrow-right")))
        : h("section", { class: "card hero" }, badge("glass", icon("circle-check"), "All working"), h("h2", null, "Nothing is held"), h("div", { class: "fill" }), h("p", { class: "huge" }, h("b", null, total), "records"), h("a", { class: "btn", ...open(pages[0], "data") }, "Open the data", icon("arrow-right")))),
    h("div", { class: "grid g-side" },
      card("flush", head("globe", "Pages"), h("div", { class: "scroll" }, h("table", { class: "pages" },
        h("thead", null, h("tr", null, ["Page", "Status", "Records", "Rules", "Next visit"].map((c, i) => h("th", { scope: "col", class: i === 2 ? "r" : null }, c)))),
        h("tbody", null, pages.map((p) => h("tr", { class: "pick", onclick: () => { location.hash = open(p).href; } },
          h("td", null, h("a", { class: "cell", ...open(p) }, title(p.app)), h("span", { class: "sub" }, cap(words(p.page)))),
          h("td", null, p.status ? status(p, label(p)) : badge("", "Not run")),
          h("td", { class: "r" }, p.records ?? "–"), h("td", null, p.active ? `v${p.active}` : "–", p.release ? h("span", { class: "sub" }, `v${p.release.version} ${p.release.state === "canary" ? "in canary" : "watched"}`) : null),
          h("td", null, p.paused ? "Paused" : p.next_at && p.every_minutes ? when(p.next_at) : "By hand"))))))),
      h("div", { class: "stack" },
        todo.length ? card("flush", head("list-checks", "Needs you", h("span", { class: "muted small" }, todo.length)), h("div", { class: "list" }, todo.map(([p, a, b, c, v]) => h("div", null, h("div", { class: "grow" }, h("b", null, a), h("div", { class: "small muted" }, b)), h("a", { class: "btn sm", ...open(p, v) }, c))))) : null,
        d ? activity(d.activity.slice(0, 5)) : skeleton(3)))];
}

function history(app, list) {
  const { s } = app;
  if (!list.length) return h("p", { class: "muted" }, "No runs yet");
  return area(list.slice().reverse().map((r) => ({
    key: `pt-${r.id}`, label: day(r.at), value: r.records, tone: r.accepted ? "warn" : held(r) ? "bad" : "", on: s.view === "runs" && r.id === s.run?.id,
    tip: `${label(r).toLowerCase()}, ${day(r.at)}`, onclick: () => { if (s.view === "runs") app.selectRun(r.id); else { app.selectRun(r.id); app.go("runs"); } },
  })), { name: "Records per visit" });
}

const activity = (list) => card("flush", head("activity", "Activity"), list.length ? h("ol", { class: "feed" }, list.map((a) => h("li", null, h("div", null, a.text), h("span", { class: "small muted" }, `${a.actor}, ${when(a.at)}`)))) : h("p", { class: "pad muted" }, "Nothing yet"));

// --------------------------------------------------------------------------------- rules

function result(app) {
  const { s } = app, r = s.run, ent = app.entity(), rule = app.rule(), n = s.edits.length, active = s.detail.active;
  if (!r) return null;
  if (!ent || !rule) return h("section", { class: "card hero slim" }, h("div", { class: "grow" }, badge("glass", h("i", { class: "dot" }), label(r)), h("h2", null, r.captured ? "Reading the page" : r.status === "error" ? "The visit failed" : "This capture is no longer stored"), r.notes?.[0] ? h("p", null, r.notes[0]) : null));
  const cells = ent.records.flatMap((x) => rule.fields.map((f) => x.values[f.name]?.v ?? null)), filled = cells.length ? cells.filter((v) => v !== null).length / cells.length : 0;
  const str = rule.fields.map((f) => s.strength?.[`${rule.entity}.${f.name}`]?.strength).filter((x) => x !== undefined), avg = str.length ? str.reduce((a, b) => a + b, 0) / str.length : null;
  const past = (s.impact || []).slice(-14).filter((x) => x.compared && rule.fields.some((f) => x.cells[`${rule.entity}.${f.name}`]?.n)), same = past.filter((x) => rule.fields.every((f) => state(x, `${rule.entity}.${f.name}`) === "ok")).length;
  const p = problem(r), draft = n || s.undo.length || s.redo.length;
  const works = ent.total && filled > 0.9;
  const text = n ? [badge("glass", h("i", { class: "dot" }), plural(n, "unsaved edit")), h("h2", null, works ? "The draft reads this page" : "The draft misses values"), h("p", null, `Based on v${s.version}`)]
    : held(r) || r.accepted && r.status === "fail" ? [badge(`glass ${held(r) ? "stop" : ""}`, h("i", { class: "dot" }), `${label(r)} ${day(r.at)}`), h("h2", null, p.text), h("p", null, [p.more > 0 ? `${p.more} more findings` : null, p.cause].filter(Boolean).join(". "))]
      : [badge("glass", h("i", { class: "dot" }), `${label(r)} ${day(r.at)}`), h("h2", null, works ? `v${s.version} reads this page` : `v${s.version} misses values here`), h("p", null, s.version === active ? "Active rules" : `v${active} is active`)];
  const dial = (name, v, sub) => h("div", { class: "dial" }, v === null ? h("span", { class: "ring wait" }) : ring(v, 46, name), h("div", null, h("b", null, sub), h("span", null, name)));
  return h("section", { class: "card hero live", "aria-label": "Test result" },
    h("div", { class: "grow" }, text),
    h("div", { class: "dials" }, h("div", { class: "dial" }, h("strong", null, ent.total), h("div", null, h("b", null, words(ent.total === 1 && rule.entity.endsWith("s") ? rule.entity.slice(0, -1) : rule.entity)), h("span", null, "found"))),
      dial("Values", filled, `${cells.filter((v) => v !== null).length} of ${cells.length}`), dial("Strength", avg, avg === null ? (s.strength ? "None" : "Testing") : avg < 0.6 ? "Fragile" : avg < 0.8 ? "Fair" : "Strong"), dial("Past runs", s.impact && past.length ? same / past.length : null, s.impact ? (past.length ? `${same} of ${past.length}` : "New layout") : "Testing")),
    app.canEdit ? h("div", { class: "actions" },
      draft ? h("div", { class: "group" }, iconBtn("undo-2", "Undo", { "data-key": "undo", disabled: !s.undo.length || s.busy, onclick: () => app.undo() }), iconBtn("redo-2", "Redo", { "data-key": "redo", disabled: !s.redo.length || s.busy, onclick: () => app.redo() }), n ? iconBtn("trash-2", "Discard", { "data-key": "discard", onclick: () => app.discard() }) : null) : null,
      n ? [btn("ghost", "save", "Save", { "data-key": "save", disabled: s.busy, onclick: () => app.save(false) }),
        btn("solid", "rocket", "Start canary", { "data-key": "release", disabled: s.busy || !!s.detail.release, title: s.detail.release ? "Another version is being released" : null, onclick: () => app.save(true) })]
        : held(r) ? [r.captured && !p.site ? btn("solid", "wand-sparkles", s.busy ? "Repairing" : "Repair all", { "data-key": "repair", disabled: s.busy, onclick: () => app.repair() }) : null, accept(app, r, "ghost")] : null) : null);
}

const accept = (app, r, cls = "") => (r.status === "fail" && !r.accepted && !r.filled && r.records && app.canEdit ? btn(cls, "circle-check", "Publish anyway", { "data-key": "accept", onclick: (e) => { e.stopPropagation(); app.call(`runs/${r.id}/accept`, { method: "POST" }, app.s.detail.published?.at > r.at ? "Added to the history" : "Published"); } }) : null);

function rules(app) {
  const { s } = app, ent = app.entity(), rule = app.rule();
  if (!rule) return s.run && !s.run.captured ? empty("image", s.run.status === "error" ? "The visit failed" : "This capture is no longer stored") : s.run ? skeleton(8) : empty("play", "No runs yet");
  const active = s.detail.active, step = (d) => app.set({ rec: (s.rec + d + ent.records.length) % ent.records.length });
  return card("flush builder",
    h("div", { class: "card-head" }, chip("square-mouse-pointer", "Rules"),
      h("select", { class: "field auto", "aria-label": "Rule version", "data-key": "version", value: s.version, onchange: (e) => { Object.assign(s, { version: Number(e.target.value), edits: [], undo: [], redo: [], choices: null }); app.evaluate(); } },
        s.detail.versions.slice().reverse().map((v) => h("option", { value: v.version }, `v${v.version}${v.version === active ? ", active" : ""}`))),
      rule.kind === "list" && ent.records.length ? h("div", { class: "end stepper" },
        iconBtn("chevron-left", "Previous record", { "data-key": "rec-", onclick: () => step(-1) }),
        h("span", null, `${s.rec + 1} of ${ent.total}`),
        iconBtn("chevron-right", "Next record", { "data-key": "rec+", onclick: () => step(1) })) : null),
    h("div", { class: "tabs" }, entities(app)),
    h("ul", { class: "rules" },
      rule.container && line(app, "container", null, rule.container, plural(ent.total, "record")),
      rule.fields.map((f) => line(app, "field", f, f.selectors, ent.records[s.rec]?.values[f.name])),
      rule.next && line(app, "next", null, rule.next, sel(rule.next[0] || {}))));
}

function line(app, target, f, chain, value) {
  const { s } = app, rule = app.rule(), name = f ? f.name : target;
  const on = s.field === name && target === "field" || s.row === name && target !== "field";
  const k = target === "field" ? `${rule.entity}.${name}` : rule.entity;
  const st = target === "next" ? null : s.strength?.[k];
  const edited = s.edits.some((e) => e.target === target && e.entity === rule.entity && (target !== "field" || e.field === name));
  const none = target === "container" && !app.entity().total, missing = none || target === "field" && (!value || value.v === null);
  const text = target === "field" ? (value ? short(value.v) : "–") : value;
  const used = chain[value?.by ?? 0];
  const toggle = () => { const open = !on; s.choices = s.choices?.field === name ? s.choices : null; s.row = open && target !== "field" ? name : null; app.set({ field: open && target === "field" ? name : null }); };
  return h("li", { class: `rule ${on ? "on" : ""}`, "data-linked": on && target === "field" ? true : null, onmouseenter: (e) => target === "field" && !s.field && app.peek(name, e.currentTarget), onmouseleave: () => app.peek(null) },
    h("button", { type: "button", "aria-expanded": on ? "true" : "false", "data-key": `rule-${name}`, onclick: toggle },
      h("span", { class: "tile" }, icon(target === "container" ? "layers" : target === "next" ? "chevrons-right" : TYPES[f.type] || "type")),
      h("span", { class: "n" }, h("b", null, target === "field" ? cap(words(name)) : NAMES[name], edited ? h("i", { class: "dot", title: "Edited" }, h("span", { class: "sr" }, "edited")) : null), h("code", { title: used ? sel(used) : null }, used ? sel(used) : "No rule")),
      target === "next" ? h("span") : h("span", { class: `v ${missing ? "miss" : ""}`, title: target === "field" ? show(value?.v) : text }, missing ? (chain.length ? "Not found" : "No rule") : text),
      target === "field" ? cellsOf(app, k) : h("span", { class: "cells" }),
      st ? ring(st.strength) : h("span", { class: "ring none" }), h("span", { class: "chev" }, icon("chevron-down"))),
    on && open(app, target, f, chain, st, k));
}

function state(x, k, last) {
  const c = x.cells[k];
  if (!c?.n) return last ? "lost" : "gone"; // these rules were written for another layout
  if (!c.have) return "lost";
  if (!x.compared) return "part";
  if (c.of === undefined) return "part";
  if (c.lost) return "lost";
  if (c.changed) return "moved";
  return c.absent ? "part" : "ok";
}
const SAY = { ok: "same values", moved: "different values", lost: "missing values", gone: "no records", part: "not published, nothing to compare with" };

function cellsOf(app, k) {
  const list = (app.s.impact || []).slice(-14), runs = Object.fromEntries(app.s.detail.runs.map((r) => [r.id, r]));
  if (!list.length) return h("span", { class: "cells" });
  const good = list.filter((x) => state(x, k) === "ok").length;
  return h("span", { class: "cells", role: "img", "aria-label": `Same values on ${good} of ${plural(list.length, "past run")}` },
    list.map((x, i) => { const st = state(x, k, i === list.length - 1); return h("i", { class: st, title: `${runs[x.run] ? day(runs[x.run].at) : ""}: ${SAY[st]}` }); }));
}

function open(app, target, f, chain, st, k) {
  const { s } = app, rule = app.rule(), name = f?.name, ro = !app.canEdit;
  const commit = (selectors) => { s.choices = null; app.change({ target, entity: rule.entity, field: name, selectors: selectors.map(({ css, xpath, attr, stability, strategy }) => ({ css, xpath, attr, stability, strategy })), ...(f ? { transforms: f.transforms } : {}) }); };
  const read = (v) => (/^(\/|\.\/|\.\.|\(|\.$)/.test(v) ? { xpath: v } : { css: v });
  const move = (i, d) => { const c = chain.slice(); [c[i], c[i + d]] = [c[i + d], c[i]]; commit(c); };
  const rec = app.entity().records[s.rec], hit = name && rec?.values[name];
  const ch = s.choices?.field === name && name ? s.choices : null;
  const input = (x, i) => h("input", { class: "field code", value: sel(x), "aria-label": `Selector ${i + 1}`, "data-key": `sel-${name || target}-${i}`, spellcheck: "false", readonly: ro, onchange: (e) => { const v = e.target.value.trim(); if (v) commit(chain.map((y, j) => (j === i ? { ...read(v), attr: x.attr } : y))); } });
  const weak = (st?.changes || []).filter((c) => c.right < 0.995);
  const past = (s.impact || []).filter((x) => name && ["lost", "moved"].includes(state(x, k)));
  return h("div", { class: "open" },
    !ro && (name || chain.length < 5) ? h("div", { class: "row" },
      name && btn("primary sm", "mouse-pointer-click", "Point at it", { "data-key": `pick-${name}`, disabled: s.busy, onclick: () => app.set({ armed: name }) }),
      name && chain.length ? btn("sm", "shield-check", "Strengthen", { "data-key": `hard-${name}`, disabled: s.busy, onclick: () => app.harden(name) }) : null) : null,
    ch && ch.res.choices.length > 1 && h("fieldset", { class: "ways" }, h("legend", null, "Read from"),
      ch.res.choices.map((c, i) => h("label", { class: i === ch.i ? "on" : null }, h("input", { type: "radio", name: "way", checked: i === ch.i, onchange: () => app.useChoice(name, ch.res, i, true) }), h("b", null, c.source), h("span", { class: "muted" }, c.sample.map(show).join(", ")), h("span", null, pct(c.strength.strength))))),
    h("ol", { class: "chain", "aria-label": "Selectors, tried in order" }, chain.map((x, i) => h("li", { class: hit?.by === i ? "used" : null },
      h("span", { class: "no", title: hit?.by === i ? "Used for this record" : null }, i + 1),
      input(x, i),
      target === "field" ? h("input", { class: "field code", value: x.attr, "aria-label": `Read from, selector ${i + 1}`, "data-key": `attr-${name}-${i}`, readonly: ro, onchange: (e) => commit(chain.map((y, j) => (j === i ? { ...x, attr: e.target.value.trim() || "text" } : y))) }) : h("span"),
      !ro && h("span", { class: "btns" },
        iconBtn("arrow-up", `Move selector ${i + 1} up`, { "data-key": `up-${name}-${i}`, disabled: i === 0, onclick: () => move(i, -1) }),
        iconBtn("x", `Remove selector ${i + 1}`, { "data-key": `rm-${name}-${i}`, disabled: chain.length === 1, onclick: () => commit(chain.filter((_, j) => j !== i)) })))),
      !ro && chain.length < 5 ? h("li", null, h("span", { class: "no" }, icon("plus")), h("form", { onsubmit: (e) => { e.preventDefault(); const v = e.target.elements.add.value.trim(); if (v) commit([...chain, { ...read(v), attr: chain[0]?.attr || "text" }]); } },
        h("input", { name: "add", placeholder: "CSS or XPath", "aria-label": "New selector", class: "field code", spellcheck: "false" }), h("button", { class: "btn sm" }, "Add"))) : null),
    weak.length || past.length ? h("div", { class: "facts2" },
      weak.length ? h("section", { class: "well" }, h("h3", null, "Breaks when"), h("ul", null, weak.map((c) => h("li", null, h("span", null, c.label), badge(c.wrong ? "bad" : "warn", c.wrong ? `${pct(c.wrong)} wrong` : `${pct(1 - c.right)} missing`))))) : null,
      past.length ? h("section", { class: "well" }, h("h3", null, "On past runs"), h("ul", null, past.slice(-6).map((x) => { const c = x.cells[k], r = s.detail.runs.find((y) => y.id === x.run); return h("li", null, h("button", { type: "button", class: "link", onclick: () => app.selectRun(x.run) }, r ? day(r.at) : x.run), badge(c.changed && !c.lost ? "warn" : "bad", c.changed && !c.lost ? `${c.changed} different` : `${c.lost || c.n} missing`)); }))) : null) : null);
}

// --------------------------------------------------------------------------------- data

function loadRecords(app) {
  const { s } = app, r = s.run, i = s.detail.runs.indexOf(r);
  if (s.records?.id === r.id) return s.records;
  if (s.records?.loading !== r.id) {
    s.records = { loading: r.id };
    const prev = s.detail.runs.slice(i + 1).find((x) => x.status === "ok" || x.status === "warn" || x.accepted);
    Promise.all([api(`${app.base()}/runs/${r.id}`), prev ? api(`${app.base()}/runs/${prev.id}`) : null]).then(([a, b]) => {
      if (s.run?.id === r.id) { s.records = { id: r.id, now: a, was: b }; app.render(); }
    }, (e) => app.toast(e.message));
  }
  return null;
}

function readData(app) {
  const { s } = app;
  const got = loadRecords(app);
  const names = got ? Object.keys(got.now.data || {}) : [];
  const ent = app.rule()?.entity && names.includes(app.rule().entity) ? app.rule().entity : names[0];
  const rows = got?.now.data?.[ent] || [];
  const desc = s.values?.rules?.find((r) => r.entity === ent);
  const key = desc?.key;
  const old = new Map((got?.was?.data?.[ent] || []).map((r, i) => [String(key ? r[key] : i), r]));
  const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))].filter((c) => !c.startsWith("_"));
  const num = Object.fromEntries(cols.map((c) => [c, rows.some((r) => typeof r[c] === "number")]));
  const moved = (r, c) => { const o = old.get(String(key ? r[key] : rows.indexOf(r))); return o && typeof r[c] !== "string" && o[c] !== r[c] && o[c] !== undefined ? o[c] : undefined; };
  const differs = rows.map((r, i) => [r, i]).filter(([r]) => cols.some((c) => moved(r, c) !== undefined));
  return { got, ent, rows, cols, num, moved, differs };
}

function dataTop(app) {
  const { s } = app, { got, ent = app.rule()?.entity, rows, differs } = readData(app);
  const pub = s.detail.published, back = s.detail.runs.slice(0, 14).reverse(), good = back.filter((r) => !held(r));
  const p = held(s.run) ? problem(s.run) : null, medians = [...new Set(good.flatMap((r) => Object.keys(r.numbers)))].filter((k) => k.startsWith(`${ent || app.rule()?.entity}.`)).map((k) => k.slice(k.indexOf(".") + 1)).slice(0, 2);
  const last = (c) => good.findLast((r) => r.numbers[`${ent}.${c}`] !== undefined)?.numbers[`${ent}.${c}`];
  return [
    h("div", { class: "grid g4" },
      kpi("var(--chart)", `Records, ${day(s.run.at)}`, s.run.records, status(s.run, label(s.run)), spark(back.map((r) => r.records))),
      medians.map((c) => kpi("var(--a2)", `Median ${words(c)}`, round(last(c)), null, spark(good.map((r) => r.numbers[`${ent}.${c}`])))),
      kpi("var(--warn)", got?.was ? `Changed since ${day(got.was.at)}` : "Changed", got ? differs.length : "–", rows.length ? badge("", `of ${rows.length}`) : null, h("div", { class: "meter" }, h("i", { style: { width: pct(rows.length ? differs.length / rows.length : 0) } })))),
    p ? h("div", { class: "alert" }, h("span", { class: "tile bad" }, icon("triangle-alert")), h("div", { class: "grow" }, h("b", null, p.text), h("div", { class: "small muted" }, [p.more > 0 ? `${p.more} more findings` : null, pub && pub.run !== s.run.id ? `Downloads use the run of ${day(pub.at)}` : null].filter(Boolean).join(". "))),
      pub && pub.run !== s.run.id ? btn("sm", null, `Show ${day(pub.at)}`, { onclick: () => app.selectRun(pub.run) }) : null, accept(app, s.run, "sm")) : null];
}

function data(app) {
  const { s } = app;
  if (!s.run) return empty("table-2", "No data yet");
  const { got, ent, rows, cols, num, moved, differs } = readData(app), pub = s.detail.published;
  const only = s.only && got?.was, list = only ? differs : rows.map((r, i) => [r, i]);
  const file = (f) => ({ href: link(`${app.base()}/data?format=${f}${ent ? `&entity=${encodeURIComponent(ent)}` : ""}`), download: `${s.app}-${s.page}.${f}` });
  return card("flush", h("div", { class: "card-head" }, chip("table-2", s.values?.entities?.length > 1 ? "Records" : cap(words(ent || "records"))), entities(app),
      h("div", { class: "end" },
        got?.was && rows.length ? h("div", { class: "seg", role: "group", "aria-label": "Records shown" }, [["All", false], ["Changed", true]].map(([t, v]) => h("button", { type: "button", "aria-pressed": !!s.only === v ? "true" : "false", "data-key": `only-${v}`, onclick: () => app.set({ only: v }) }, t))) : null,
        pub && h("a", { class: "btn sm", ...file("json") }, icon("download"), "JSON"), pub && h("a", { class: "btn sm primary", ...file("csv") }, icon("download"), "CSV"))),
      !got ? h("div", { class: "pad" }, skeleton(5)) : !list.length ? h("p", { class: "pad muted" }, rows.length ? "Nothing changed" : "No records in this run")
        : h("div", { class: "scroll tall", tabindex: "0", role: "region", "aria-label": "Records" }, h("table", null,
          h("thead", null, h("tr", null, cols.map((c) => h("th", { class: num[c] ? "r" : null, scope: "col" }, words(c))))),
          h("tbody", null, list.map(([r, i]) => h("tr", { class: `pick ${i === s.rec && ent === app.rule()?.entity ? "on" : ""}`, onclick: () => app.set({ rec: i }) }, cols.map((c, j) => {
            const was = moved(r, c), v = typeof r[c] === "boolean" ? badge(r[c] ? "good" : "", show(r[c])) : short(r[c]);
            const cell = was !== undefined ? [h("span", { class: "was" }, show(was)), h("b", { class: "now" }, v)] : v;
            return h("td", { class: num[c] ? "r" : "cut", title: num[c] ? null : short(r[c]) }, j === 0 ? h("button", { type: "button", class: "cell", "data-key": `r-${i}` }, cell) : cell);
          })))))));
}

// --------------------------------------------------------------------------------- runs

const canaryText = (c) => `Canary v${c.version}: ${{ pass: "clean", hold: "no verdict, the site itself looks wrong", fail: "failed" }[c.result]}`;

function runs(app) {
  const { s } = app, all = s.detail.runs, r = s.run;
  if (!all.length) return empty("history", "No runs yet");
  const f = s.runFilter || "all", pickers = { all: () => true, held, clean: (x) => !held(x) }, list = all.filter(pickers[f]);
  return [
    card("", head("activity", "Records per visit", h("span", { class: "key" }, h("i", { class: "dot", style: { "--c": "var(--chart)" } }), "Published", h("i", { class: "dot", style: { "--c": "var(--bad)" } }), "Held")), history(app, all.slice(0, 20))),
    h("div", { class: "grid g-side" },
      card("flush", h("div", { class: "card-head" }, chip("history", "Runs"), h("div", { class: "end seg", role: "group", "aria-label": "Runs shown" }, [["all", "All"], ["clean", "Clean"], ["held", "Held"]].map(([v, t]) => h("button", { type: "button", "aria-pressed": v === f ? "true" : "false", onclick: () => { s.runFilter = v; app.render(); } }, t)))),
        list.length ? h("div", { class: "scroll" }, h("table", null,
          h("thead", null, h("tr", null, ["Visit", "Result", "Records", "Rules"].map((c) => h("th", { scope: "col", class: c === "Records" ? "r" : null }, c)))),
          h("tbody", null, list.map((x) => h("tr", { class: `pick ${x.id === r?.id ? "on" : ""}`, onclick: () => { if (x.id !== r?.id) app.selectRun(x.id); if (innerWidth <= 860) document.querySelector(".detail")?.scrollIntoView(); } },
            h("td", null, h("button", { type: "button", class: "cell", "data-key": `go-${x.id}` }, when(x.at)), h("span", { class: "sub clip" }, x.findings.length ? say(worst(x.findings)[0]) : x.canary ? canaryText(x.canary) : x.notes?.[0] || "Clean")),
            h("td", null, status(x, label(x))), h("td", { class: "r" }, x.records), h("td", null, `v${x.version}`)))))) : h("p", { class: "pad muted" }, "None")),
      r ? details(app, r) : null)];
}

function details(app, x) {
  const { s } = app;
  const f = worst(x.findings);
  return card("detail", h("div", { class: "card-head" }, h("div", null, h("h2", null, when(x.at)), h("p", { class: "muted small" }, `v${x.version}, ${plural(x.records, "record")}`)), h("div", { class: "end" }, status(x, label(x)))),
    f.length ? h("ul", { class: "findings" }, f.map((i) => h("li", { class: i.level }, h("b", null, cap(words(i.field || i.entity))), h("p", null, cap(i.text)),
      i.rows?.length ? h("ul", null, i.rows.slice(0, 4).map((w) => h("li", null, h("span", { class: "clip" }, w.label || w.key), h("span", null, h("span", { class: "was" }, show(w.before)), h("b", null, show(w.after)))))) : null)))
      : h("div", { class: "well row" }, h("span", { class: "tile good" }, icon("circle-check")), x.notes?.[0] || "Clean"),
    x.filled ? h("div", { class: "well row" }, h("div", { class: "grow" }, h("b", null, `${plural(x.filled.records, "record")} read again with v${x.filled.version}`), x.filled.partial ? null : h("p", { class: "small muted" }, `Was held. ${cap(words(x.filled.reason))}`)), app.canEdit ? btn("sm", "undo-2", "Undo", { disabled: s.busy, onclick: () => takeBack(app, x.id) }) : null) : null,
    x.canary ? h("div", { class: "well" }, h("b", null, canaryText(x.canary)), x.canary.reasons?.length ? h("p", { class: "small muted" }, cap(x.canary.reasons[0])) : null) : null,
    h("div", { class: "row" }, accept(app, x), x.captured ? h("a", { class: "btn", href: app.href("rules") }, icon("square-mouse-pointer"), "Open the page") : null));
}

// --------------------------------------------------------------------------------- releases

const NOW = { canary: "In canary", watch: "Being watched", done: "Released", rolled_back: "Rolled back", cancelled: "Stopped" };

function release(app) {
  const { s } = app, d = s.detail, rel = d.release, at = !rel ? 3 : rel.state === "canary" ? 1 : 2;
  const v = rel?.version ?? d.active, last = d.releases.find((r) => r.version === v);
  const steps = [["Saved", "save"], ["Canary", "activity"], ["Watched", "clock"], ["Released", "circle-check"]];
  return h("section", { class: "card hero live" },
    h("div", { class: "grow" }, badge("glass", h("i", { class: "dot" }), rel ? NOW[rel.state] : "Active"),
      h("h2", null, rel ? `v${rel.version} ${rel.state === "canary" ? "in canary" : "being watched"}` : v ? `v${v} is active` : "Nothing released yet"),
      h("p", null, rel ? (rel.state === "canary" ? `${rel.passed} of ${rel.needed} clean runs` : `${plural(rel.watch_left, "run")} left`) : last?.ended ? `Released ${when(last.ended)}` : plural(d.versions.length, "version"))),
    h("ol", { class: "track", "aria-label": "Release steps" }, steps.map(([t, pic], i) => h("li", { class: i < at ? "done" : i === at ? "now" : null, "aria-current": i === at ? "step" : null }, h("span", { class: "tile" }, icon(pic)), h("span", null, t), i === 1 && rel?.state === "canary" ? h("span", { class: "pips", "aria-hidden": "true" }, Array.from({ length: rel.needed }, (_, j) => h("i", { class: j < rel.passed ? "yes" : null }))) : null))),
    rel && app.canEdit ? h("div", { class: "actions" }, btn("solid", "play", s.job ? "Running" : "Run now", { "data-key": "crun", disabled: !!s.job, onclick: () => app.job("run") }),
      rel.state === "canary" ? btn("ghost", "x", "Stop", { "data-key": "cstop", onclick: () => app.call("release", { method: "DELETE" }, "Canary stopped") }) : null)
      : gaps(d) ? h("div", { class: "actions" }, h("a", { class: "btn ghost", "data-key": "togaps", href: app.href("history") }, icon("history"), `${plural(gaps(d), "gap")} in the history`)) : null);
}

function releases(app) {
  const { s } = app, d = s.detail, rel = d.release;
  const history = Object.fromEntries(d.releases.slice().reverse().map((r) => [r.version, r]));
  const state = (v) => (rel?.version === v.version ? [NOW[rel.state], "accent"] : v.version === d.active ? ["Active", "good"] : history[v.version] ? [NOW[history[v.version].state], history[v.version].state === "rolled_back" ? "bad" : ""] : v.status === "proposed" ? ["Not released", ""] : [cap(v.status), ""]);
  const vs = d.versions.slice().reverse(), openV = s.openV ?? vs[0].version, v = vs.find((x) => x.version === openV) || vs[0];
  return h("div", { class: "grid g-list" },
    card("flush", head("git-compare", "Versions"), h("div", { class: "list versions" }, vs.map((x) => h("button", { type: "button", "aria-pressed": x === v ? "true" : "false", "data-key": `ver-${x.version}`, onclick: () => { s.openV = x.version; app.render(); } },
      h("span", { class: "tile" }, `v${x.version}`), h("span", { class: "grow" }, h("b", null, !x.note || x.note === "generated" ? (x.parent ? "Edited" : "First rules") : x.note), h("span", { class: "small muted" }, when(Date.parse(x.created) / 1000))), badge(state(x)[1], state(x)[0]))))),
    version(app, v, history[v.version], state(v)));
}

function version(app, v, r, [text, tone]) {
  const { s } = app, d = s.detail, base = v.parent || (v.version !== d.active ? d.active : null), k = `${base}-${v.version}-${s.app}`;
  if (base && s.diff?.k !== k) {
    s.diff = { k };
    api(`${app.base()}/compare/${base}/${v.version}`).then((x) => { if (s.diff.k === k) { s.diff.changes = x.changes.filter((c) => c.kind !== "wait_changed"); app.render(); } }, (e) => app.toast(e.message));
  }
  const NAME = { container: "Records", pagination: "Next page" }, SUB = { fallbacks: "Fallbacks", transforms: "Steps" };
  return card("detail", h("div", { class: "card-head" }, h("div", null, h("h2", { class: "large" }, `v${v.version}`), h("p", { class: "muted small" }, r?.reason ? cap(r.reason) : `Saved ${when(Date.parse(v.created) / 1000)}`)), h("div", { class: "end" }, badge(tone, text))),
    h("div", { class: "row" },
      app.canEdit && v.version !== d.active && !d.release && btn("primary", "rocket", "Start canary", { "data-key": `can-${v.version}`, onclick: () => app.call("release", { method: "POST", body: { version: v.version } }, `v${v.version} is in canary`) }),
      app.canEdit && v.version !== d.active && d.release?.state !== "canary" && btn("", "circle-check", "Make active", { "data-key": `act-${v.version}`, onclick: () => { const was = d.active; app.call("activate", { method: "POST", body: { version: v.version, expected: was } }).then((ok) => ok && app.toast(`v${v.version} is active`, was ? ["Undo", () => app.call("activate", { method: "POST", body: { version: was, expected: v.version } }, `v${was} is active again`)] : undefined)); } }),
      h("a", { class: "btn", href: `#/${slug(s)}/rules?v=${v.version}`, onclick: () => { Object.assign(s, { version: v.version, edits: [], undo: [], redo: [], choices: null }); setTimeout(() => app.evaluate()); } }, icon("square-mouse-pointer"), "Open rules"),
      h("select", { class: "field auto", "aria-label": "Export", value: "", onchange: (e) => { save(app, v.version, e.target.value); e.target.value = ""; } }, h("option", { value: "" }, "Export"), exporters(app).map((a) => h("option", { value: a.name }, cap(a.name))))),
    r?.checks?.length ? h("section", null, h("h3", null, "Canary runs"), h("ul", { class: "checks" }, r.checks.map((c) => h("li", null, badge({ pass: "good", hold: "warn", fail: "bad" }[c.result], { pass: "Clean", hold: "Hold", fail: "Failed" }[c.result]), h("span", { class: "grow" }, cap(c.reasons[0] || plural(c.records, "record"))), h("span", { class: "small muted" }, when(c.at)))))) : null,
    base && s.diff.changes ? h("section", null, h("h3", null, `Changed from v${base}`), s.diff.changes.length ? h("ul", { class: "diff" }, s.diff.changes.map((c) => h("li", null, h("b", null, c.field ? cap(words(c.field)) : NAME[c.kind] || cap(words(c.kind)), SUB[c.kind] ? h("span", { class: "small muted" }, SUB[c.kind]) : null), h("code", { class: "old" }, first(c.old)), icon("arrow-right"), h("code", { class: "new" }, first(c.new))))) : h("p", { class: "muted" }, "No differences")) : null);
}

const first = (x) => { const y = Array.isArray(x) ? x.join(", ") || null : x; return y === undefined || y === null ? "–" : typeof y === "object" ? sel(y) || JSON.stringify(y) : String(y); };

function save(app, version, adapter) {
  const { s } = app, path = [s.app, s.page].map(encodeURIComponent).join("/");
  if (adapter) h("a", { href: link(`/api/registry/${path}/v/${version}/export?adapter=${adapter}`), download: `${s.app}-${s.page}-v${version}-${adapter}.${adapter === "scrapy" ? "py" : "json"}` }).click();
}

function exporters(app) {
  const { s } = app;
  if (!s.adapters) { s.adapters = []; api("/api/adapters").then((a) => { s.adapters = a; app.render(); }, () => {}); }
  return s.adapters;
}

// --------------------------------------------------------------------------------- settings

const EVERY = [["", "Off"], [60, "Every hour"], [360, "Every 6 hours"], [720, "Every 12 hours"], [1440, "Every day"], [10080, "Every week"]];

function settings(app) {
  const { s } = app, site = s.detail.site, ro = !app.canEdit;
  if (s.extra === undefined || s.extra === null) {
    s.extra = {};
    api("/api/jobs").then((jobs) => { s.extra = { jobs }; app.render(); }, () => {});
  }
  const every = EVERY.some(([v]) => v === (site.every_minutes || "")) ? EVERY : [...EVERY, [site.every_minutes, `Every ${site.every_minutes} min`]];
  const submit = (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    app.call("schedule", { method: "PUT", body: { every_minutes: Number(f.get("every")) || null, max_pages: Number(f.get("pages")), canary_runs: Number(f.get("canary")) } }, "Saved");
  };
  const field = (id, text, ctl) => h("div", null, h("label", { for: id }, text), ctl);
  const jobs = (s.extra.jobs || []).slice().sort((a, b) => b.created - a.created).slice(0, 6);
  return h("div", { class: "grid g-side" }, h("div", { class: "stack" },
    card("", head("clock", "Schedule", site.paused ? badge("warn", "Paused") : site.next_at && site.every_minutes ? badge("accent", `Next ${when(site.next_at)}`) : badge("", "Off")),
      site.paused ? h("p", { class: "alert" }, icon("triangle-alert"), `${cap(site.paused)}.`) : null,
      h("form", { class: "form", onsubmit: submit },
        field("every", "Visit", h("select", { id: "every", class: "field", name: "every", value: site.every_minutes || "", disabled: ro }, every.map(([v, t]) => h("option", { value: v }, t)))),
        field("pages", "Page limit per visit", h("input", { id: "pages", class: "field", name: "pages", type: "number", min: 1, max: 500, value: site.max_pages, readonly: ro, required: true })),
        field("canary", "Clean runs to release", h("input", { id: "canary", class: "field", name: "canary", type: "number", min: 1, max: 20, value: site.canary_runs, readonly: ro, required: true })),
        ro ? null : h("button", { class: "btn primary" }, icon("save"), site.paused ? "Save and resume" : "Save"))),
    card("", head("user-round", "Access"), access(app)),
    jobs.length ? card("flush", head("list-checks", "Jobs"), h("div", { class: "list" }, jobs.map((j) => h("div", null, h("div", { class: "grow" }, h("b", null, `${cap(j.op)} ${title(j.app)}`), h("div", { class: "small muted" }, j.error || ago(j.created))), badge({ done: "good", error: "bad" }[j.status] || "accent", cap(j.status)))))) : null),
  h("div", { class: "stack" }, activity(s.detail.activity.slice(0, 8)),
    card("", head("settings", "Server"), h("dl", { class: "facts" }, h("dt", null, "Rule writer"), h("dd", null, s.status.engine === "heuristic" ? "Built in" : `${cap(s.status.engine)}, ${s.status.model}`), h("dt", null, "Version"), h("dd", null, s.status.version)))));
}

function access(app) {
  const { s } = app, out = () => api("/api/session", { method: "DELETE" }).then(() => location.reload());
  if (!s.session.demo) return h("div", { class: "row" }, badge("accent", s.session.required ? cap(s.session.role) : "Open on this computer"), s.session.required ? btn("sm", "log-out", "Sign out", { onclick: out }) : null);
  const role = (r) => api("/api/session", { method: "POST", body: { role: r } }).then(() => location.reload());
  return h("div", { class: "row" },
    h("div", { class: "seg", role: "group", "aria-label": "Access" }, ["editor", "viewer"].map((r) => h("button", { type: "button", "aria-pressed": s.session.role === r ? "true" : "false", "data-key": `role-${r}`, onclick: () => role(r) }, cap(r)))),
    btn("", "rotate-ccw", "Reset demo", { "data-key": "reset", onclick: () => api("/api/demo", { method: "DELETE" }).then(() => { location.hash = "#/"; location.reload(); }) }));
}
