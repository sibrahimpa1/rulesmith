// Port of workbench.py and the label-free half of repair.py: edit rules against stored captures.
// A snapshot is {id, docs: {page id: [Doc]}, boxes(page id, n)}. A store is the state in store.js.
import { analyze, ancestors, buildContainer, buildField, buildPagination, elementCandidates, fieldTargets, locate, matchScore, present, relpath, repeated, slotScore, verifyField } from "./analyze.js";
import { read, rsid, tag, valid, walk } from "./dom.js";
import { buildProfiles, byKey, changed, entities, entityOf, extractEntity, extractField, quality, replay, scoreField, scoreRun } from "./engine.js";
import { bestChain, containerStrength, fieldStrength, report, variants } from "./strength.js";
import { round, str, transformsFor, typeFit } from "./values.js";

export class Problem extends Error { constructor(message, status = 400) { super(message); this.status = status; } }

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const copy = (x) => JSON.parse(JSON.stringify(x));
/** Field order and number form decide equality, so every selector and step is built the same way. */
export const cleanSelector = (s) => ({ ...(s.css ? { css: s.css } : { xpath: s.xpath }), attr: s.attr ?? "text", ...(s.stability ?? null) !== null ? { stability: s.stability } : {}, ...(s.strategy ? { strategy: s.strategy } : {}) });
const STEPS = { strip: [], regex: [["pattern"], ["group", 1]], replace: [["old"], ["new", ""]], parse_number: [["decimal", "auto"]], parse_int: [], parse_bool: [["true_values", ["yes", "true", "in stock", "available", "active"]], ["match", "exact"]], parse_date: [["dayfirst", false]], absolute_url: [], strip_prefix: [["prefix"]], lowercase: [], default: [["value"]] };
export const cleanStep = (t) => ({ op: t.op, ...Object.fromEntries((STEPS[t.op] || []).map(([k, d]) => [k, t[k] ?? d ?? null])) });

function toSelector(s) {
  if (Boolean(s.css) === Boolean(s.xpath)) throw new Problem("give a CSS selector or an XPath, not both");
  if (s.xpath?.includes("re:")) throw new Problem("regular expressions are not supported in XPath here");
  if (!valid(s)) throw new Problem(`not a valid selector: ${s.css || s.xpath}`);
  if (!/^[A-Za-z_][\w:.-]*$/.test(s.attr ?? "text")) throw new Problem("not a valid attribute", 422);
  return cleanSelector({ ...s, strategy: s.strategy || "manual" });
}

const locator = (s) => [s.css ?? null, s.xpath ?? null];

export function applyEdits(base, edits, schema) {
  const rs = copy(base);
  for (const ed of edits) {
    const e = entityOf(rs, ed.entity);
    if (!e) throw new Problem(`no entity called ${ed.entity}`);
    const sels = ed.selectors.map(toSelector);
    if (ed.target === "container") {
      if (e.kind !== "list") throw new Problem(`${e.name} is a single record`);
      e.container = { selectors: sels };
      const was = entityOf(base, e.name).container;
      for (const w of rs.pages.find((p) => p.entities.includes(e)).wait_for) {
        if (w.selector && was?.selectors.some((s) => same(locator(s), locator(w.selector)))) w.selector = cleanSelector({ css: sels[0].css, xpath: sels[0].xpath });
      }
    } else if (ed.target === "next") {
      if (e.pagination?.type !== "next_button") throw new Problem(`${e.name} has no next button`);
      e.pagination = { ...e.pagination, next: sels };
    } else {
      let f = e.fields.find((x) => x.name === ed.field);
      if (!f) {
        const sf = schema?.find((x) => x.name === e.name)?.fields.find((x) => x.name === ed.field);
        if (!sf) throw new Problem(`${e.name} has no field called ${ed.field}`);
        f = { name: sf.name, type: sf.type, ...(sf.description ? { description: sf.description } : {}), selectors: sels, transforms: [], required: sf.required, multiple: false };
        e.fields.push(f);
      }
      f.selectors = sels;
      if (ed.transforms) {
        const known = entities(base).flatMap(([, x]) => x.fields.flatMap((y) => y.transforms));
        const steps = ed.transforms.map(cleanStep);
        if (steps.some((t) => t.op === "regex" && !known.some((k) => same(k, t)))) throw new Problem("regex steps can only be added in the rules file");
        f.transforms = steps;
      }
    }
  }
  return rs;
}

/** The edits that turn `old` into `now`. */
export function diffEdits(old, now) {
  const out = [];
  for (const [, b] of entities(now)) {
    const a = entityOf(old, b.name);
    if (a.container && b.container && !same(a.container, b.container)) out.push({ target: "container", entity: b.name, selectors: copy(b.container.selectors) });
    if (a.pagination && b.pagination?.next && !same(a.pagination.next, b.pagination.next)) out.push({ target: "next", entity: b.name, selectors: copy(b.pagination.next) });
    for (const f of b.fields) {
      const g = a.fields.find((x) => x.name === f.name);
      if (!g || !same(g.selectors, f.selectors) || !same(g.transforms, f.transforms)) out.push({ target: "field", entity: b.name, field: f.name, selectors: copy(f.selectors), transforms: copy(f.transforms) });
    }
  }
  return out;
}

class Cache {
  constructor(size) { this.size = size; this.d = new Map(); }
  get(key, make) {
    const had = this.d.has(key), v = had ? this.d.get(key) : make();
    this.d.delete(key);
    this.d.set(key, v);
    if (this.d.size > this.size) this.d.delete(this.d.keys().next().value);
    return v;
  }
}
const runsSeen = new Cache(200), variantsSeen = new Cache(8);
const slim = (rs) => JSON.stringify([rs.start_page, rs.pages], (k, v) => (k === "profile" || k === "confidence" ? undefined : v));

export const extract = (rs, snap) => runsSeen.get(`${snap.id} ${slim(rs)}`, () => replay(rs, snap.docs));
const variantsFor = (snap, pageId, doc, ids) => variantsSeen.get(`${snap.id} ${pageId} ${ids.join("|")}`, () => variants(doc, ids));

/** Records with, for every value, where it is on the page and which selector found it. */
export function evaluate(rs, snap) {
  const run = extract(rs, snap);
  return {
    entities: entities(rs).map(([p, e]) => {
      const er = run.entities[e.name];
      const rows = (er?.records.slice(0, 300) || []).map((rec, i) => {
        const n = er.docs[i] ?? 0, boxes = snap.boxes(p.id, n), hits = er.hits[i];
        return {
          page: n, box: boxes[er.items[i]] || null,
          values: Object.fromEntries(e.fields.map((f) => { const h = hits[f.name]; return [f.name, { v: rec[f.name] ?? null, raw: h ? (h.raw || "").slice(0, 200) : null, by: h ? h.by : null, box: (h && boxes[h.rsid]) || null, ...(h?.error ? { error: h.error } : {}) }]; })),
        };
      });
      return { entity: e.name, page_id: p.id, total: er?.records.length || 0, records: rows };
    }),
  };
}

export function describe(rs, schema) {
  return entities(rs).map(([p, e]) => {
    const extra = (schema?.find((x) => x.name === e.name)?.fields || []).filter((f) => !e.fields.some((x) => x.name === f.name));
    const row = (f) => ({ name: f.name, type: f.type, required: f.required, selectors: f.selectors || [], transforms: f.transforms || [] });
    return { entity: e.name, kind: e.kind, key: e.key ?? null, page_id: p.id, container: e.container?.selectors || null, next: e.pagination?.next || null, fields: [...e.fields.map(row), ...extra.map((f) => row({ ...f, selectors: [], transforms: [] }))] };
  });
}

const has = (v) => v !== null && v !== undefined;
export const isGood = (r) => r.status === "ok" || r.status === "warn" || Boolean(r.accepted);

/** For every stored capture, how the draft's values compare with what was published that day. */
export function impact(runs, snaps, rs) {
  const out = [];
  let known = {};
  for (const r of [...runs].reverse()) {
    const snap = snaps.get(r.id);
    if (!r.captured || !snap) continue;
    const run = extract(rs, snap), good = isGood(r), cells = {};
    if (good) known = r.data;
    for (const [, e] of entities(rs)) {
      const er = run.entities[e.name], got = er ? byKey(e, er.records) : new Map(), ref = byKey(e, known[e.name] || []);
      for (const f of e.fields) {
        const vals = new Map([...got].map(([k, v]) => [k, v[f.name] ?? null])), cell = { n: got.size, have: [...vals.values()].filter(has).length };
        if (ref.size) {
          const old = [...ref].map(([k, v]) => [k, v[f.name]]).filter(([, v]) => has(v)), count = (fn) => old.filter(fn).length;
          Object.assign(cell, {
            same: count(([k, v]) => has(vals.get(k)) && !changed(f.type, v, vals.get(k))), lost: count(([k]) => vals.has(k) && vals.get(k) === null),
            absent: count(([k]) => !vals.has(k)), changed: count(([k, v]) => has(vals.get(k)) && changed(f.type, v, vals.get(k))), of: old.length,
          });
        }
        cells[`${e.name}.${f.name}`] = cell;
      }
    }
    out.push({ run: r.id, compared: good, cells });
  }
  return out;
}

export function strengths(rs, snap) {
  const out = {};
  for (const [p, e] of entities(rs)) {
    const doc = (snap.docs[p.id] || [])[0], er = extract(rs, snap).entities[e.name];
    if (!doc || !er) continue;
    let ids = [], recs = er.records.slice(0, 1);
    if (e.kind === "list" && e.container) { const rows = er.records.map((_, i) => i).filter((i) => er.docs[i] === 0); ids = rows.map((i) => er.items[i] ?? null); recs = rows.map((i) => er.records[i]); }
    if (!recs.length) continue;
    const vs = variantsFor(snap, p.id, doc, ids);
    if (e.container && ids.length) out[e.name] = report(containerStrength(e.container, ids, vs));
    for (const f of e.fields) {
      const truth = recs.map((r) => r[f.name] ?? null).slice(0, 12);
      if (truth.some(has)) out[`${e.name}.${f.name}`] = report(fieldStrength(f, truth, vs));
    }
  }
  return out;
}

// ---- point and click -----------------------------------------------------------------------------

const inside = (el, items) => { const pool = new Set(items); for (let c = el; c; c = c.parentElement) if (pool.has(c)) return c; return null; };

/** Every way to read the clicked element in all records: its text and each attribute that carries data. */
function slotsFor(el, region, item) {
  for (let cur = el; cur; cur = cur.parentElement) {
    const hits = region.slots.filter((s) => s.elements.includes(cur));
    if (hits.length) return hits;
    if (cur === item || !item) break;
  }
  const inner = region.slots.filter((s) => s.elements.some((x) => x && x !== el && el.contains(x)));
  if (new Set(inner.map((s) => s.elements[0])).size === 1) return inner;
  const own = (elements, vals) => [{ id: "pick", source: "text", elements, values: vals, tag: tag(el), label: null, header: null }];
  if (!item) return own([el], [read(el)]);
  const path = relpath(item, el);
  const all = region.items.map((it) => { const memo = new Map(); return walk(it).find((x) => relpath(it, x, memo) === path) || null; });
  return own(all, all.map((x) => (x ? read(x) : null)));
}

export function pick(rs, snap, entity, name, page, element, schema) {
  const [p, e] = entities(rs).find(([, x]) => x.name === entity) || [];
  if (!e) throw new Problem(`no entity called ${entity}`);
  const doc = (snap.docs[p.id] || [])[page];
  if (!doc) throw new Problem("that page is not in this capture");
  if (!/^\d+$/.test(element)) throw new Problem("unknown element");
  const el = walk(doc.root).find((x) => rsid(x) === element);
  if (!el) throw new Problem("that element is not in this capture");
  const old = e.fields.find((f) => f.name === name), sf = schema?.find((x) => x.name === entity)?.fields.find((f) => f.name === name);
  if (!old && !sf) throw new Problem(`${entity} has no field called ${name}`);
  const field = { name, type: (old || sf).type, required: old ? old.required : true }, edits = [];
  let region, item = null;
  if (e.kind === "list") {
    const items = doc.selectAny(e.container.selectors)[1];
    item = inside(el, items);
    if (!item || items.length < 2) {
      const found = analyze(doc).regions.filter((r) => ["repeated", "table"].includes(r.kind) && inside(el, r.items));
      if (!found.length) throw new Problem("that element is not inside a repeated record");
      const depth = (r) => [...ancestors(inside(el, r.items))].length; // the outermost group is the record
      region = found.reduce((a, b) => (depth(b) < depth(a) ? b : a));
      const box = buildContainer(doc, region.items);
      if (!box) throw new Problem("no stable way to find these records");
      edits.push({ target: "container", entity, selectors: box.selectors });
      item = inside(el, region.items);
      if (e.pagination?.next && !e.pagination.next.some((x) => doc.select(x).length)) {
        const fresh = buildPagination(doc, analyze(doc), e.pagination.max_pages);
        if (fresh) edits.push({ target: "next", entity, selectors: fresh.next });
      }
    } else region = repeated(items, 0);
  } else region = { id: "page", kind: "page", items: [doc.root], slots: analyze(doc).regions.filter((r) => ["pairs", "page"].includes(r.kind)).flatMap((r) => r.slots) };

  const vs = variantsFor(snap, p.id, doc, e.kind === "list" ? region.items.map(rsid) : []), choices = [], seen = new Set();
  for (const slot of slotsFor(el, region, item)) {
    if (seen.has(slot.source)) continue;
    seen.add(slot.source);
    const c = choose(doc, region, slot, field, e.kind, old, vs);
    if (c) choices.push(c);
  }
  choices.sort((a, b) => round(b.fit, 1) - round(a.fit, 1) || b.filled - a.filled || (a.source !== "text") - (b.source !== "text"));
  if (!choices.length) throw new Problem("no selector finds that element in every record");
  return { edits, choices: choices.slice(0, 5) };
}

/** What an element says in every record, read directly rather than through a selector. */
const readSlot = (doc, slot, probe) => slot.elements.map((x) => (x ? extractField(doc, { ...probe, selectors: [{ xpath: ".", attr: slot.source }] }, x).value : null));

function choose(doc, region, slot, f, kind, old, vs) {
  const targets = fieldTargets(region, slot, kind), pool = new Map();
  for (const [scope, el] of targets.filter((t) => t[1]).slice(0, 3)) for (const c of verifyField(doc, elementCandidates(el, scope, slot.source, slot.label, slot.header), targets)) if (!pool.has(c.key)) pool.set(c.key, c.sel);
  if (!pool.size) return null;
  const steps = old?.type === "boolean" ? old.transforms : transformsFor(f.type, present(slot));
  const probe = { name: f.name, type: f.type, transforms: steps }, scopes = kind === "list" ? region.items : [null], truth = readSlot(doc, slot, probe);
  // keep selectors that never read something else on the page as it is
  const sels = [...pool.values()].filter((s) => scopes.slice(0, truth.length).every((sc, i) => { const got = extractField(doc, { ...probe, selectors: [s] }, sc).value; return got === null || got === truth[i]; })).slice(0, 10);
  if (!sels.length || !truth.some(has)) return null;
  const { chain, strength, single } = bestChain(probe, sels, truth.slice(0, 12), vs);
  return {
    source: slot.source, selectors: chain, transforms: steps, strength: report(strength), filled: truth.filter(has).length, of: truth.length,
    fit: typeFit(f.type, present(slot)), sample: truth.filter(has).slice(0, 4),
    others: sels.map((s, i) => [s, single[i]]).sort((a, b) => b[1].strength - a[1].strength).map(([s, st]) => ({ ...s, score: round(st.strength, 3), wrong: round(st.wrong, 3) })),
  };
}

/** Keep what the field reads today and look for the chain that would survive the most page changes. */
export function harden(rs, snap, entity, name, schema) {
  const f = entityOf(rs, entity)?.fields.find((x) => x.name === name), er = extract(rs, snap).entities[entity];
  if (!f || !er) throw new Problem("nothing to strengthen here");
  for (let i = 0; i < er.hits.length; i++) {
    const h = er.hits[i][name];
    if (!h?.rsid || h.value === null || er.docs[i] !== 0) continue;
    const res = pick(rs, snap, entity, name, 0, h.rsid, schema), attr = f.selectors[h.by || 0].attr;
    return { edits: res.edits, choices: [res.choices.find((c) => c.source === attr) || res.choices[0]] };
  }
  throw new Problem("this field reads nothing on this capture");
}

// ---- automatic repair ----------------------------------------------------------------------------

export function autoRepair(past, rs, snap, schema) {
  const work = copy(rs), score = () => new Map(scoreRun(replay(work, snap.docs), work).fields.map((x) => [`${x.entity}.${x.field}`, x]));
  if (past.length) refreshProfiles(work, past.at(-1).data);
  const before = score();
  for (let i = 0; i < 3; i++) {
    const sc = scoreRun(replay(work, snap.docs), work);
    let moved = false;
    for (const es of sc.entities) {
      const docs = snap.docs[es.page.id] || [];
      if (docs.length && es.fields.some((x) => x.quality < 0.95 || x.diagnosis === "fallback_used")) moved = repairEntity(work.pages.find((p) => p.id === es.page.id), es.entity.name, es.records, docs) || moved;
    }
    if (!moved) break;
  }
  const agrees = past.length ? matchKnown(work, snap, past.at(-1).data) : new Map();
  for (const ed of diffEdits(rs, work)) {
    if (ed.target !== "field") continue;
    try { entityOf(work, ed.entity).fields.find((f) => f.name === ed.field).selectors = copy(harden(work, snap, ed.entity, ed.field, schema).choices[0].selectors); } catch (e) { if (!(e instanceof Problem)) throw e; }
  }
  return { edits: diffEdits(rs, work), fields: [...score()].map(([k, v]) => ({ entity: v.entity, field: v.field, before: before.has(k) ? round(before.get(k).coverage, 3) : 0, after: round(v.coverage, 3), agrees: agrees.get(k) ?? null })) };
}

const REPEATS = ["repeated", "table"];

function repairEntity(page, name, records, docs) {
  const doc = docs[0], seen = analyze(doc), at = page.entities.findIndex((e) => e.name === name);
  let e = page.entities[at], moved = false;
  const items = () => (e.container ? doc.selectAny(e.container.selectors)[1] : []);
  if (e.kind === "list" && (records === 0 || items().length < 2)) {
    const profiles = Object.fromEntries(e.fields.map((f) => [f.name, f.profile]));
    let best = null;
    for (const r of seen.regions) {
      if (!REPEATS.includes(r.kind) || r.items.length < 2) continue;
      const s = matchScore(e.fields, r.slots, profiles) / Math.max(1, e.fields.length);
      if (!best || s > best[0]) best = [s, r];
    }
    const box = best && best[0] > 0.2 ? buildContainer(doc, best[1].items) : null;
    if (!box) return false;
    page.entities[at] = e = { ...copy(e), container: box };
    page.wait_for = page.entities.map((x) => { const s = (x.container || x.fields[0]).selectors[0]; return { type: "selector", selector: cleanSelector({ css: s.css, xpath: s.xpath }), timeout_ms: 10000, min_count: 1 }; });
    moved = true;
  }
  if (e.pagination?.next && !e.pagination.next.some((s) => doc.select(s).length)) {
    const p = buildPagination(doc, seen, e.pagination.max_pages);
    if (p) { e.pagination = p; moved = true; }
  }
  const er = extractEntity(docs, e), fields = [...e.fields], scores = fields.map((f) => scoreField(e, f, er));
  fields.forEach((f, n) => {
    const now = quality(scores[n], f, er), fallback = scores[n].diagnosis === "fallback_used";
    if (now >= 0.95 && !fallback) return;
    const cands = f.selectors.slice(1).map((s) => ["promote", { ...copy(f), selectors: [s, ...f.selectors.filter((x) => x !== s)] }]);
    cands.push(...slotRules(doc, e, f, seen).map((r) => ["semantic", r]));
    let q = now, best = null;
    for (const [how, c] of cands) {
      const cand = { ...c, name: f.name, profile: f.profile, description: f.description }, trial = { ...e, fields: e.fields.map((x, i) => (i === n ? cand : x)) };
      const ter = extractEntity(docs, trial), tq = quality(scoreField(trial, cand, ter), cand, ter), stab = (x) => x.selectors[0].stability || 0;
      if (tq > q + 1e-9 || (best && Math.abs(tq - q) <= 1e-9 && stab(cand) > stab(best)) || (tq >= q && fallback && !best && how === "promote")) { q = tq; best = cand; }
    }
    if (!best || q < 0.6) return; // without labels, only convincing candidates
    const was = f.selectors[0], sels = [...best.selectors];
    if (sels.every((s) => locate(s) !== locate(was)) && sels.length < 3 && now > 0.5) sels.push(was);
    const { description, ...rest } = best;
    e.fields[n] = { ...rest, ...(has(description) ? { description } : {}), selectors: sels.slice(0, 3) };
    moved = true;
  });
  return moved;
}

function slotRules(doc, e, f, seen) {
  let region, pool;
  if (e.kind === "list") {
    const items = doc.selectAny(e.container.selectors)[1];
    if (items.length < 2) return [];
    region = repeated(items, 90);
    pool = region.slots;
  } else {
    pool = seen.regions.filter((r) => ["pairs", "page"].includes(r.kind)).flatMap((r) => r.slots);
    region = seen.regions.find((r) => r.kind === "pairs") || seen.regions.at(-1);
  }
  const field = { name: f.name, type: f.type, description: f.description, required: f.required };
  return pool.map((s) => [slotScore(field, s, f.profile), s]).sort((a, b) => b[0] - a[0]).slice(0, 4)
    .map(([, s]) => { const r = buildField(doc, region, s, field, e.kind); return r && { ...r, transforms: transformsFor(f.type, present(s)), required: f.required }; }).filter(Boolean);
}

/** 1 for the same value, partial credit for numbers that moved a little, 0 otherwise. */
function closeness(type, a, b) {
  if (!has(b)) return 0;
  if (typeof a === "number" && typeof b === "number") return a === b ? 1 : a * b <= 0 ? 0 : 0.9 * (Math.min(Math.abs(a), Math.abs(b)) / Math.max(Math.abs(a), Math.abs(b))) ** 2;
  return changed(type, a, b) ? 0 : 1;
}
function agreement(type, want, got) {
  let n = 0, sum = 0;
  want.forEach((a, i) => { if (has(a)) { n++; sum += closeness(type, a, got[i]); } });
  return n ? sum / n : 0;
}

/** The same records were read last time, so the right element is the one that still says roughly what it said. */
function matchKnown(work, snap, data) {
  const out = new Map();
  for (const [p, e] of entities(work)) {
    const doc = (snap.docs[p.id] || [])[0];
    if (e.kind !== "list" || !e.container || !e.key || !doc) continue;
    const known = byKey(e, data[e.name] || []), er = extract(work, snap).entities[e.name];
    const keys = er.records.filter((_, i) => er.docs[i] === 0).map((r) => String(r[e.key])), both = keys.map((_, i) => i).filter((i) => known.has(keys[i]));
    if (both.length < 3) continue;
    const region = repeated(doc.selectAny(e.container.selectors)[1], 0);
    for (const f of e.fields) {
      const want = both.map((i) => known.get(keys[i])[f.name] ?? null), now = agreement(f.type, want, both.map((i) => er.records[i][f.name])), id = `${e.name}.${f.name}`;
      out.set(id, round(now, 3));
      if (f.name === e.key || now >= 0.8) continue;
      let best = [0, null];
      for (const s of region.slots) {
        const got = readSlot(doc, s, { ...f, transforms: f.type === "boolean" ? f.transforms : transformsFor(f.type, present(s)) }), a = agreement(f.type, want, both.map((i) => got[i]));
        if (!best[1] || a > best[0]) best = [a, s];
      }
      if (!best[1] || best[0] < now + 0.15) continue;
      const c = choose(doc, region, best[1], { name: f.name, type: f.type, required: true }, "list", f, variantsFor(snap, p.id, doc, region.items.map(rsid)));
      if (c) { f.selectors = copy(c.selectors); f.transforms = copy(c.transforms); out.set(id, round(best[0], 3)); }
    }
  }
  return out;
}

function refreshProfiles(rs, data) {
  for (const [, e] of entities(rs)) for (const f of e.fields) {
    const vals = [...new Set((data[e.name] || []).map((r) => r[f.name]).filter(has).map((v) => str(v, f.type)))];
    if (vals.length && f.profile) f.profile = { ...f.profile, samples: vals.slice(0, 60), distinct: vals.length };
  }
}

/** A saved draft: checked on the newest capture, with a fresh baseline for later repairs. */
export function finishDraft(rs, snap) {
  if (!snap) return null;
  const run = replay(rs, snap.docs), accuracy = scoreRun(run, rs).accuracy;
  buildProfiles(run, rs);
  return accuracy;
}
