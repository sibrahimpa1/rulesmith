// Right side: rules, data, runs, releases and settings of the page on the left.
import { h, api, ago, cap, day, label, pct, plural, sel, short, show, when, words } from "./core.js";
import { link } from "./transport.js";

export const VIEWS = { page: "Page", rules: "Rules", data: "Data", runs: "Runs", releases: "Releases", settings: "Settings" };
const NAMES = { container: "Records", next: "Next page" };

export function sheet(app) {
  const { s } = app;
  if (s.error) return empty(cap(s.error.message), h("a", { class: "btn", href: "#/" }, "Go to the first page"));
  if (!s.pages?.length) return s.pages ? empty("No pages configured") : empty("Loading");
  if (!s.detail) return empty("Loading");
  if (!s.detail.versions.length && s.view !== "settings") {
    return empty("No rules yet", app.canEdit ? h("button", { class: "btn main", disabled: !!s.job, onclick: () => app.job("generate") }, s.job ? "Writing rules" : "Write rules") : null);
  }
  return ({ rules, data, runs, releases, settings }[s.view] || rules)(app);
}

const lower = (t) => t[0].toLowerCase() + t.slice(1);
const worst = (list) => list.slice().sort((a, b) => (a.level === "fail" ? 0 : 1) - (b.level === "fail" ? 0 : 1));
const empty = (text, ...kids) => h("div", { class: "pad" }, h("h2", null, text), h("div", { class: "row" }, ...kids));
const head = (title, ...kids) => h("div", { class: "row" }, h("h2", null, title), ...kids);

function tabs(app) {
  const { s } = app, es = s.values?.entities || [];
  if (es.length < 2) return null;
  return h("select", { "aria-label": "Record type", "data-key": "entity", value: s.ent, onchange: (e) => app.set({ ent: Number(e.target.value) }) }, es.map((e, i) => h("option", { value: i }, cap(words(e.entity)))));
}

const title = (app, name) => { const t = tabs(app); return [h("h2", { class: t ? "sr" : null }, cap(words(name))), t]; };

// --------------------------------------------------------------------------------- rules

function rules(app) {
  const { s } = app, ent = app.entity(), rule = app.rule();
  if (!rule) {
    return h("div", { class: "pad" }, head("Rules"), s.run && !s.run.captured ? h("p", null, s.run.status === "error" ? `The visit failed. ${s.run.notes?.[0] || ""}` : "This capture is no longer stored. Pick a newer run.") : s.run ? "Loading" : h("div", { class: "row" }, "Run the page once to see its rules at work."));
  }
  const n = ent.total, active = s.detail.active;
  const step = (d) => app.set({ rec: (s.rec + d + ent.records.length) % ent.records.length });
  const cells = Math.min(14, s.impact?.length || 14);
  const box = h("div", { class: "pad" },
    h("div", { class: "row" }, title(app, rule.entity),
      h("select", { "aria-label": "Rule version", "data-key": "version", value: s.version, onchange: (e) => { Object.assign(s, { version: Number(e.target.value), edits: [], undo: [], redo: [], choices: null }); app.evaluate(); } },
        s.detail.versions.slice().reverse().map((v) => h("option", { value: v.version }, `v${v.version}${v.version === active ? ", active" : ""}`))),
      rule.kind === "list" && ent.records.length ? h("div", { class: "end" },
        h("button", { class: "btn sq", "aria-label": "Previous record", "data-key": "rec-", onclick: () => step(-1) }, "‹"),
        h("span", null, `${s.rec + 1} of ${n}`),
        h("button", { class: "btn sq", "aria-label": "Next record", "data-key": "rec+", onclick: () => step(1) }, "›")) : null),
    draftBar(app), !s.edits.length && trouble(app, true),
    h("div", null,
      h("div", { class: "rhead", style: { "--cells": `${cells * 8}px` } }, h("span", null, "Field"), h("span", null, "Value"), h("span", { class: "num", title: "Share of simulated page changes the rule survives" }, "Strength"), h("span", { class: "cells-h" }, "Past runs")),
      h("ul", { class: "rules", style: { "--cells": `${cells * 8}px` } },
        rule.container && line(app, "container", null, rule.container, plural(n, "record")),
        rule.fields.map((f) => line(app, "field", f, f.selectors, ent.records[s.rec]?.values[f.name])),
        rule.next && line(app, "next", null, rule.next, sel(rule.next[0] || {})))));
  return box;
}

function draftBar(app) {
  const { s } = app, n = s.edits.length;
  if (!n && !s.undo.length && !s.redo.length) return null;
  return h("div", { class: "row" },
    h("button", { class: "btn", "data-key": "undo", disabled: !s.undo.length || s.busy, onclick: () => app.undo() }, "Undo"),
    h("button", { class: "btn", "data-key": "redo", disabled: !s.redo.length || s.busy, onclick: () => app.redo() }, "Redo"),
    n ? h("button", { class: "btn", "data-key": "discard", onclick: () => app.discard() }, "Discard") : null,
    n ? h("div", { class: "end" }, h("span", { class: "muted" }, plural(n, "edit")),
      h("button", { class: "btn", "data-key": "save", disabled: s.busy, onclick: () => app.save(false) }, "Save"),
      h("button", { class: "btn main", "data-key": "release", disabled: s.busy || !!s.detail.release, title: s.detail.release ? "Another version is being released" : null, onclick: () => app.save(true) }, "Start canary")) : null);
}

function trouble(app, fix) {
  const { s } = app, r = s.run;
  if (!r || !["fail", "error"].includes(r.status)) return null;
  const bad = r.findings.filter((f) => f.level === "fail");
  const text = bad.length ? bad.map((f) => `${cap(words(f.field || f.entity))}: ${lower(f.text)}`).join(". ") + "." : r.notes?.[0] || "The visit failed";
  const site = bad.length && bad.every((f) => f.cause === "site");
  return h("div", { class: `note ${r.accepted ? "" : "fail"}` },
    h("p", null, h("span", { class: "b" }, `${r.accepted ? "Published by hand" : r.status === "error" ? "Visit failed" : "Held"} ${day(r.at)}. `), text, bad.length ? ` ${site ? "The page layout is unchanged." : "The page layout changed."}` : ""),
    app.canEdit && !r.accepted && h("div", { class: "end" },
      fix && r.captured && !site ? h("button", { class: "btn main", "data-key": "repair", disabled: s.busy, onclick: () => app.repair() }, s.busy ? "Repairing" : "Repair") : null,
      r.status === "fail" && r.records ? h("button", { class: "btn", "data-key": "accept", onclick: () => app.call(`runs/${r.id}/accept`, { method: "POST" }, "Published") }, "Publish anyway") : null));
}

function line(app, target, f, chain, value) {
  const { s } = app, rule = app.rule(), name = f ? f.name : target;
  const on = s.field === name && target === "field" || s.row === name && target !== "field";
  const k = target === "field" ? `${rule.entity}.${name}` : rule.entity;
  const st = target === "next" ? null : s.strength?.[k];
  const edited = s.edits.some((e) => e.target === target && e.entity === rule.entity && (target !== "field" || e.field === name));
  const missing = target === "field" && (!value || value.v === null);
  const text = target === "field" ? (value ? short(value.v) : "–") : value;
  const toggle = () => { const open = !on; s.choices = s.choices?.field === name ? s.choices : null; s.row = open && target !== "field" ? name : null; app.set({ field: open && target === "field" ? name : null }); };
  return h("li", { class: `rule ${on ? "on" : ""}`, "data-linked": on && target === "field" ? true : null, onmouseenter: (e) => target === "field" && !s.field && app.peek(name, e.currentTarget), onmouseleave: () => app.peek(null) },
    h("button", { "aria-expanded": on ? "true" : "false", "data-key": `rule-${name}`, onclick: toggle },
      h("span", { class: `n ${edited ? "edited" : ""}` }, NAMES[name] && target !== "field" ? NAMES[name] : words(name)),
      h("span", { class: `v ${target === "next" ? "mono" : ""} ${missing ? "bad" : ""}`, title: target === "field" ? show(value?.v) : text }, missing ? (chain.length ? "Not found" : "No rule") : text),
      h("span", { class: `num ${st && st.strength < 0.6 ? "warnc b" : ""}` }, st ? pct(st.strength) : "–"),
      target === "field" ? cellsOf(app, k) : h("span", { class: "cells" })),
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
  const input = (x, i) => h("input", { value: sel(x), "aria-label": `Selector ${i + 1}`, "data-key": `sel-${name || target}-${i}`, spellcheck: "false", readonly: ro, onchange: (e) => { const v = e.target.value.trim(); if (v) commit(chain.map((y, j) => (j === i ? { ...read(v), attr: x.attr } : y))); } });
  const weak = (st?.changes || []).filter((c) => c.right < 0.995);
  const past = (s.impact || []).filter((x) => name && ["lost", "moved"].includes(state(x, k)));
  return h("div", { class: "open" },
    ch && ch.res.choices.length > 1 && h("fieldset", { class: "ways", style: { border: 0, margin: 0, padding: 0 } }, h("legend", { class: "b" }, "Read from"),
      ch.res.choices.map((c, i) => h("label", null, h("input", { type: "radio", name: "way", checked: i === ch.i, onchange: () => app.useChoice(name, ch.res, i, true) }), h("span", null, c.source), h("span", { class: "muted" }, c.sample.map(show).join(", ")), h("span", null, pct(c.strength.strength))))),
    h("ol", { class: "chain", "aria-label": "Selectors, tried in order" }, chain.map((x, i) => h("li", null,
      h("span", { class: hit?.by === i ? "b" : "muted", title: hit?.by === i ? "Used for this record" : null }, hit?.by === i ? "●" : i + 1),
      input(x, i),
      target === "field" ? h("input", { value: x.attr, "aria-label": `Read from, selector ${i + 1}`, "data-key": `attr-${name}-${i}`, readonly: ro, onchange: (e) => commit(chain.map((y, j) => (j === i ? { ...x, attr: e.target.value.trim() || "text" } : y))) }) : h("span"),
      !ro && h("span", { class: "btns" },
        h("button", { class: "btn sq", "aria-label": `Move selector ${i + 1} up`, "data-key": `up-${name}-${i}`, disabled: i === 0, onclick: () => move(i, -1) }, "↑"),
        h("button", { class: "btn sq", "aria-label": `Remove selector ${i + 1}`, "data-key": `rm-${name}-${i}`, disabled: chain.length === 1, onclick: () => commit(chain.filter((_, j) => j !== i)) }, "×"))))),
    !ro && h("div", { class: "row" },
      name && h("button", { class: "btn main", "data-key": `pick-${name}`, disabled: s.busy, onclick: () => app.set({ armed: name }) }, "Point at it"),
      name && chain.length ? h("button", { class: "btn", "data-key": `hard-${name}`, disabled: s.busy, onclick: () => app.harden(name) }, "Strengthen") : null,
      chain.length < 5 && h("form", { class: "row", style: { flex: "1 1 180px" }, onsubmit: (e) => { e.preventDefault(); const v = e.target.elements.add.value.trim(); if (v) commit([...chain, { ...read(v), attr: chain[0]?.attr || "text" }]); } },
        h("input", { name: "add", placeholder: "CSS or XPath", "aria-label": "New selector", class: "mono", style: { flex: "1 1 100px" }, spellcheck: "false" }), h("button", { class: "btn" }, "Add"))),
    weak.length ? h("section", { class: "block" }, h("h3", null, "Breaks when"), h("ul", { class: "surv" }, weak.map((c) => h("li", null, h("span", null, c.label), h("span", { class: c.wrong ? "bad" : "muted" }, c.wrong ? `${pct(c.wrong)} wrong` : `${pct(1 - c.right)} missing`))))) : null,
    past.length ? h("section", { class: "block" }, h("h3", null, "On past runs"), h("ul", { class: "surv" }, past.slice(-6).map((x) => { const c = x.cells[k], r = s.detail.runs.find((y) => y.id === x.run); return h("li", null, h("button", { class: "link", onclick: () => app.selectRun(x.run) }, r ? day(r.at) : x.run), h("span", null, c.changed && !c.lost ? `${c.changed} different` : `${c.lost || c.n} missing`)); }))) : null);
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

function data(app) {
  const { s } = app;
  if (!s.run) return empty("No data yet");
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
  const only = s.only && got?.was, list = rows.map((r, i) => [r, i]).filter(([r]) => !only || cols.some((c) => moved(r, c) !== undefined));
  const pub = s.detail.published;
  const file = (f) => ({ href: link(`${app.base()}/data?format=${f}${ent ? `&entity=${encodeURIComponent(ent)}` : ""}`), download: `${s.app}-${s.page}.${f}` });
  return h("div", { class: "pad" },
    h("div", { class: "row" }, h("h2", null, `${label(s.run)} ${day(s.run.at)}`), tabs(app),
      h("div", { class: "end" }, pub && h("a", { class: "btn", ...file("csv") }, "Download CSV"), pub && h("a", { class: "btn", ...file("json") }, "JSON"))),
    trouble(app),
    pub && pub.run !== s.run.id && s.run.status === "fail" && !s.run.accepted ? h("p", null, "Downloads use ", h("button", { class: "link", onclick: () => app.selectRun(pub.run) }, `the run of ${day(pub.at)}`), ".") : null,
    !got ? "Loading" : !rows.length ? h("p", null, "No records") : [
      got.was && h("label", { class: "row" }, h("input", { type: "checkbox", checked: !!s.only, "data-key": "only", onchange: (e) => app.set({ only: e.target.checked }) }), `Only records that changed since ${day(got.was.at)}`),
      h("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "Records" }, h("table", null,
        h("thead", null, h("tr", null, cols.map((c) => h("th", { class: num[c] ? "num" : null, scope: "col" }, words(c))))),
        h("tbody", null, list.map(([r, i]) => h("tr", { class: `pick ${i === s.rec && ent === app.rule()?.entity ? "on" : ""}`, onclick: () => app.set({ rec: i }) }, cols.map((c, j) => {
          const was = moved(r, c), v = short(r[c]);
          const cell = was !== undefined ? [h("span", { class: "was" }, show(was)), h("span", { class: "now" }, v)] : v;
          return h("td", { class: num[c] ? "num" : "cut", title: num[c] ? null : v }, j === 0 ? h("button", { class: "link", style: { textDecoration: "none", textAlign: "left" }, "data-key": `r-${i}` }, cell) : cell);
        })))))),
      !list.length && h("p", null, "Nothing changed")]);
}

// --------------------------------------------------------------------------------- runs

function runs(app) {
  const { s } = app, list = s.detail.runs, r = s.run;
  if (!list.length) return empty("No runs yet", app.canEdit && h("button", { class: "btn main", onclick: () => app.job("run") }, "Run now"));
  return h("div", { class: "pad" }, head("Runs"),
    h("div", { class: "scroll" }, h("table", null,
      h("thead", null, h("tr", null, ["Visit", "Result", "Records", "Rules", "Findings"].map((c) => h("th", { scope: "col", class: c === "Records" ? "num" : null }, c)))),
      h("tbody", null, list.map((x) => h("tr", { class: `pick ${x.id === r?.id ? "on" : ""} ${x.id === r?.id && x.findings.length > 1 ? "tall" : ""}`, onclick: () => x.id !== r?.id && app.selectRun(x.id) },
        h("td", null, h("button", { class: "link", style: { textDecoration: "none", whiteSpace: "nowrap" }, "data-key": `go-${x.id}` }, when(x.at))),
        h("td", { class: ["fail", "error"].includes(x.status) && !x.accepted ? "bad b" : null, style: { whiteSpace: "nowrap" } }, label(x)),
        h("td", { class: "num" }, x.records), h("td", null, `v${x.version}`),
        h("td", null, x.id === r?.id ? details(x, app) : brief(x))))))));
}

const brief = (x) => { const n = x.findings.length, f = worst(x.findings)[0]; return [n ? `${cap(words(f.field || f.entity))}: ${lower(f.text)}${n > 1 ? `, and ${n - 1} more` : ""}` : x.notes?.[0] || "", x.canary ? h("div", { class: "muted" }, canaryText(x.canary)) : null]; };
const canaryText = (c) => `Canary v${c.version}: ${{ pass: "clean", hold: "no verdict, the site itself looks wrong", fail: "failed" }[c.result]}`;

function details(x, app) {
  const f = worst(x.findings);
  return h("div", { style: { display: "grid", gap: "8px" } },
    f.length ? f.map((i) => h("div", null, h("span", { class: "b" }, cap(words(i.field || i.entity))), ` ${lower(i.text)}`,
      i.rows?.length ? h("ul", null, i.rows.slice(0, 4).map((w) => h("li", null, `${w.label || w.key}: `, h("span", { class: "was", style: { textDecoration: "line-through" } }, show(w.before)), " ", h("span", { class: "b" }, show(w.after))))) : null)) : x.notes?.length ? x.notes[0] : "Clean",
    x.canary ? h("div", null, canaryText(x.canary), x.canary.reasons?.length ? `. ${cap(x.canary.reasons[0])}` : "") : null,
    x.status === "fail" && !x.accepted && x.records && app.canEdit ? h("div", null, h("button", { class: "btn", onclick: (e) => { e.stopPropagation(); app.call(`runs/${x.id}/accept`, { method: "POST" }, "Published"); } }, "Publish anyway")) : null);
}

// --------------------------------------------------------------------------------- releases

const NOW = { canary: "In canary", watch: "Active, being watched", done: "Released", rolled_back: "Rolled back", cancelled: "Stopped" };

function releases(app) {
  const { s } = app, d = s.detail, rel = d.release;
  const history = Object.fromEntries(d.releases.slice().reverse().map((r) => [r.version, r]));
  const status = (v) => (rel?.version === v.version ? NOW[rel.state] : v.version === d.active ? "Active" : history[v.version] ? NOW[history[v.version].state] : v.status === "proposed" ? "Not released" : cap(v.status));
  const vs = d.versions.slice().reverse(), openV = s.openV ?? vs[0].version;
  return h("div", { class: "pad" }, head("Releases"),
    rel && h("div", { class: "note" },
      h("h3", null, `v${rel.version} ${rel.state === "canary" ? "in canary" : "being watched"}`),
      rel.state === "canary" ? h("span", { class: "steps", role: "img", "aria-label": `${rel.passed} of ${rel.needed} clean runs` }, Array.from({ length: rel.needed }, (_, i) => h("i", { class: i < rel.passed ? "yes" : null }))) : null,
      h("span", null, rel.state === "canary" ? `${rel.passed} of ${rel.needed} clean runs` : `${plural(rel.watch_left, "run")} left`),
      app.canEdit && h("div", { class: "end" }, h("button", { class: "btn main", "data-key": "crun", disabled: !!s.job, onclick: () => app.job("run") }, s.job ? "Running" : "Run now"),
        rel.state === "canary" && h("button", { class: "btn", "data-key": "cstop", onclick: () => app.call("release", { method: "DELETE" }, "Canary stopped") }, "Stop"))),
    h("ul", { class: "rules" }, vs.map((v) => {
      const on = openV === v.version;
      return h("li", { class: `rule ${on ? "on" : ""}` },
        h("button", { style: { gridTemplateColumns: "40px minmax(0,1fr) auto" }, "aria-expanded": on ? "true" : "false", "data-key": `ver-${v.version}`, onclick: () => { s.openV = on ? 0 : v.version; app.render(); } },
          h("span", { class: "n" }, `v${v.version}`), h("span", { class: "v" }, !v.note || v.note === "generated" ? (v.parent ? "Edited" : "First rules") : v.note), h("span", { class: history[v.version]?.state === "rolled_back" && v.version !== d.active ? "bad" : null }, status(v))),
        on && version(app, v, history[v.version]));
    })));
}

function version(app, v, r) {
  const { s } = app, d = s.detail, base = v.parent || (v.version !== d.active ? d.active : null), k = `${base}-${v.version}-${s.app}`;
  if (base && s.diff?.k !== k) {
    s.diff = { k };
    api(`${app.base()}/compare/${base}/${v.version}`).then((x) => { if (s.diff.k === k) { s.diff.changes = x.changes.filter((c) => c.kind !== "wait_changed"); app.render(); } }, (e) => app.toast(e.message));
  }
  return h("div", { class: "open" },
    h("p", { class: "muted" }, `Saved ${when(Date.parse(v.created) / 1000)}`, r?.reason ? `. ${cap(r.reason)}` : ""),
    r?.checks?.length ? h("ul", { class: "checks", "aria-label": "Canary runs" }, r.checks.map((c) => h("li", null, h("span", null, when(c.at)), h("span", { class: c.result === "fail" ? "bad b" : c.result === "hold" ? "warnc b" : "b" }, { pass: "Clean", hold: "Hold", fail: "Failed" }[c.result]), h("span", null, cap(c.reasons[0] || plural(c.records, "record")))))) : null,
    base && s.diff.changes ? h("section", { class: "block" }, h("h3", null, `Changed from v${base}`), s.diff.changes.length ? h("div", { class: "scroll" }, h("table", null, h("tbody", null, s.diff.changes.map((c) => h("tr", null, h("td", { class: "b" }, c.field ? [words(c.field), c.kind === "fallbacks" ? h("span", { class: "muted" }, " fallbacks") : c.kind === "transforms" ? h("span", { class: "muted" }, " steps") : null] : { container: "Records", pagination: "Next page" }[c.kind] || cap(words(c.kind))), h("td", { class: "mono" }, first(c.old)), h("td", { class: "mono" }, first(c.new))))))) : h("p", null, "No differences")) : null,
    h("div", { class: "row" },
      app.canEdit && v.version !== d.active && !d.release && h("button", { class: "btn main", "data-key": `can-${v.version}`, onclick: () => app.call("release", { method: "POST", body: { version: v.version } }, `v${v.version} is in canary`) }, "Start canary"),
      app.canEdit && v.version !== d.active && d.release?.state !== "canary" && h("button", { class: "btn", "data-key": `act-${v.version}`, onclick: () => { const was = d.active; app.call("activate", { method: "POST", body: { version: v.version, expected: was } }).then((ok) => ok && app.toast(`v${v.version} is active`, was ? ["Undo", () => app.call("activate", { method: "POST", body: { version: was, expected: v.version } }, `v${was} is active again`)] : undefined)); } }, "Make active"),
      h("a", { class: "btn", href: `#/${encodeURIComponent(s.app)}/${encodeURIComponent(s.page)}/rules?v=${v.version}`, onclick: () => { Object.assign(s, { version: v.version, edits: [], undo: [], redo: [], choices: null }); setTimeout(() => app.evaluate()); } }, "Open rules"),
      h("select", { "aria-label": "Export", value: "", onchange: (e) => { save(app, v.version, e.target.value); e.target.value = ""; } }, h("option", { value: "" }, "Export"), exporters(app).map((a) => h("option", { value: a.name }, a.name)))));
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
  const field = (id, text, ctl) => [h("label", { for: id }, text), ctl];
  return h("div", { class: "pad" }, head("Settings"),
    site.paused ? h("div", { class: "note warn" }, h("p", null, `Schedule paused. ${cap(site.paused)}.`)) : null,
    h("form", { class: "form", onsubmit: submit },
      field("every", "Visit", h("select", { id: "every", name: "every", value: site.every_minutes || "", disabled: ro }, every.map(([v, t]) => h("option", { value: v }, t)))),
      site.next_at && site.every_minutes && !site.paused ? [h("span", { class: "muted" }, "Next visit"), h("span", null, when(site.next_at))] : null,
      field("pages", "Page limit per visit", h("input", { id: "pages", name: "pages", type: "number", min: 1, max: 500, value: site.max_pages, readonly: ro, required: true })),
      field("canary", "Clean runs to release", h("input", { id: "canary", name: "canary", type: "number", min: 1, max: 20, value: site.canary_runs, readonly: ro, required: true })),
      ro ? null : h("button", { class: "btn main" }, site.paused ? "Save and resume" : "Save")),
    h("section", { class: "block" }, h("h3", null, "Activity"), s.detail.activity.length ? h("ul", { class: "checks" }, s.detail.activity.slice(0, 12).map((a) => h("li", null, h("span", null, when(a.at)), h("span", { class: "muted" }, a.actor), h("span", null, a.text)))) : h("p", null, "Nothing yet")),
    s.extra.jobs?.length ? h("section", { class: "block" }, h("h3", null, "Jobs"), h("ul", { class: "checks" }, s.extra.jobs.slice().sort((a, b) => b.created - a.created).slice(0, 8).map((j) => h("li", null, h("span", null, ago(j.created)), h("span", { class: j.status === "error" ? "bad" : "muted" }, j.status), h("span", null, `${cap(j.op)} ${j.app} / ${j.page}`, j.error ? `. ${j.error}` : ""))))) : null,
    h("section", { class: "block" }, h("h3", null, "Server"), h("dl", { class: "facts" },
      h("dt", null, "Rule writer"), h("dd", null, s.status.engine === "heuristic" ? "Built-in, no API key" : `${s.status.engine}, ${s.status.model}`),
      h("dt", null, "Access"), h("dd", null, s.session.demo ? demoAccess(app) : s.session.required ? [cap(s.session.role), " ", h("button", { class: "link", onclick: () => api("/api/session", { method: "DELETE" }).then(() => location.reload()) }, "Sign out")] : "Open on this computer"),
      h("dt", null, "Version"), h("dd", null, s.status.version))));
}

function demoAccess(app) {
  const role = (r) => api("/api/session", { method: "POST", body: { role: r } }).then(() => location.reload());
  return [
    h("select", { "aria-label": "Access", value: app.s.session.role, onchange: (e) => role(e.target.value) }, h("option", { value: "editor" }, "Editor"), h("option", { value: "viewer" }, "Viewer")), " ",
    h("button", { class: "btn", "data-key": "reset", onclick: () => api("/api/demo", { method: "DELETE" }).then(() => location.reload()) }, "Reset demo")];
}
