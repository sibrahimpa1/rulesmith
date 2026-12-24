// Port of monitor.py, registry.py and the parts of store.py and maintain.py it needs. `db` is the demo's whole state;
// `visit` is a stored capture standing in for the web site: {docs, next: {page id: [id of the working next control]}}.
import { locate } from "./analyze.js";
import { rsid } from "./dom.js";
import { byKey, changed, check, dataOf, entities, entityOf, measure, pageOf, paged, replay, verdict } from "./engine.js";
import { Problem, diffEdits, isGood } from "./workbench.js";

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
export const now = () => Date.now() / 1000;
const HISTORY = 10, KEEP_CAPTURES = 30, WATCH_RUNS = 3;

// ---- stored state --------------------------------------------------------------------------------

const at = (app, page) => (x) => x.app === app && x.page === page;
export const site = (db, app, page) => db.sites.find(at(app, page)) || { app, page, every_minutes: null, next_at: null, max_pages: 30, canary_runs: 3, failures: 0, paused: null };
export function setSite(db, app, page, changes) {
  const s = { ...site(db, app, page), ...changes };
  db.sites = [...db.sites.filter((x) => !at(app, page)(x)), s];
  return s;
}
export function runs(db, app, page, { limit = 60, before = null, good = false } = {}) {
  return db.runs.filter((r) => at(app, page)(r) && (before === null || r.at < before) && (!good || isGood(r))).sort((a, b) => b.at - a.at).slice(0, limit);
}
export const history = (db, app, page, before = null) => runs(db, app, page, { limit: HISTORY, before, good: true }).reverse();
export const published = (db, app, page) => runs(db, app, page, { limit: 1, good: true })[0] || null;
export const openRelease = (db, app, page) => db.releases.find((r) => at(app, page)(r) && ["canary", "watch"].includes(r.state)) || null;
export const releases = (db, app, page) => db.releases.filter(at(app, page)).sort((a, b) => b.id - a.id).slice(0, 30);
export const activity = (db, app, page) => db.activity.filter(at(app, page)).sort((a, b) => b.at - a.at || b.id - a.id).slice(0, 40);
const nextId = (list) => Math.max(0, ...list.map((x) => x.id)) + 1;
export function note(db, app, page, actor, text, t = now()) { db.activity.push({ id: nextId(db.activity), at: t, app, page, actor, text: text.slice(0, 500) }); }

// ---- versions ------------------------------------------------------------------------------------

export const index = (db, app, page) => db.index[`${app}/${page}`] || { app, name: page, active: null, versions: [] };
export function rules(db, app, page, version) {
  const v = version || index(db, app, page).active, rs = db.rules[`${app}/${page}/${v}`];
  if (!rs) throw new Problem(v ? `${app}/${page} has no version ${v}` : `no rules registered for ${app}/${page}`, 404);
  return rs;
}
function promote(db, app, page, version, expected = null) {
  const idx = index(db, app, page);
  if (!idx.versions.some((v) => v.version === version)) throw new Problem(`${app}/${page} has no version ${version}`, 404);
  if (expected !== null && idx.active !== expected) throw new Problem(`v${idx.active} is active now, not v${expected}`, 409);
  for (const v of idx.versions) v.status = v.version === version ? "active" : v.status === "active" ? "retired" : v.status;
  idx.active = version;
}
function setStatus(db, app, page, version, status) { for (const v of index(db, app, page).versions) if (v.version === version && v.status !== "active") v.status = status; }

/** Save a draft as a new version. If the active version moved on, edits to untouched fields carry over. */
export function prepareSave(db, app, page, base, edits, apply) {
  if (!edits.length) throw new Problem("nothing to save");
  const { active } = index(db, app, page), from = rules(db, app, page, base);
  let target = from, merged = false;
  if (active && active > base) {
    const cur = rules(db, app, page, active), key = (d) => JSON.stringify([d.target, d.entity, d.field ?? null]), moved = new Set(diffEdits(from, cur).map(key));
    const clash = [...new Set(edits.filter((e) => moved.has(key(e))).map((e) => e.field || e.target))].sort();
    if (clash.length) throw new Problem(`v${active} changed ${clash.join(", ")} while you were editing`, 409);
    target = cur; merged = true;
  }
  const rs = apply(target);
  rs.generator.repaired = true;
  return { rs, merged, parent: target.version };
}
export function saveVersion(db, rs, { accuracy, note: text, parent, op }) {
  const idx = (db.index[`${rs.app}/${rs.name}`] ??= index(db, rs.app, rs.name)), done = op && idx.versions.find((v) => v.op_id === op);
  if (done) return done.version;
  const version = Math.max(0, ...idx.versions.map((v) => v.version)) + 1;
  db.rules[`${rs.app}/${rs.name}/${version}`] = { ...rs, version };
  idx.versions.push({ version, status: "proposed", created: new Date().toISOString().replace(/\.\d+Z$/, "+00:00"), engine: rs.generator.engine, repaired: true, accuracy, mode: accuracy === null ? null : "consistency", note: text, parent, op_id: op || null });
  return version;
}

// ---- comparing versions --------------------------------------------------------------------------

const chain = (f) => f.selectors.map(locate);
const locators = (list) => (list || []).map((s) => [locate(s), s.stability ?? null, s.strategy ?? null]);

function editedFields(old, rs) {
  const out = new Set();
  for (const [, b] of entities(rs)) {
    const a = entityOf(old, b.name);
    for (const f of b.fields) {
      const g = a?.fields.find((x) => x.name === f.name);
      if (!g || !same(locators(a.container?.selectors), locators(b.container?.selectors)) || !same(chain(g), chain(f)) || !same(g.transforms, f.transforms)) out.add(`${b.name}.${f.name}`);
    }
  }
  return out;
}

/** Per field: on how many shared records two versions disagree on the same page. */
function compare(old, rs, a, b) {
  const out = [], edited = editedFields(old, rs);
  for (const [, e] of entities(rs)) {
    const ra = a.entities[e.name], rb = b.entities[e.name];
    if (!ra || !rb) continue;
    const x = byKey(e, ra.records), y = byKey(e, rb.records), both = [...x.keys()].filter((k) => y.has(k)), val = (m, k, f) => m.get(k)[f.name] ?? null;
    for (const f of e.fields) {
      const diff = both.filter((k) => val(x, k, f) !== null && changed(f.type, val(x, k, f), val(y, k, f)));
      if (diff.length) out.push({ entity: e.name, field: f.name, records: diff.length, of: both.length, edited: edited.has(`${e.name}.${f.name}`), rows: diff.slice(0, 5).map((k) => ({ key: k, before: val(x, k, f), after: val(y, k, f) })) });
    }
  }
  return out;
}

const keyOf = (f) => JSON.stringify([f.entity, f.field, f.check]);

/** pass, hold (the site's own data looks wrong, no verdict on the rules) or fail, with the reasons. */
export function judge(old, rs, a, b, activeFound, past, partial = false) {
  const diffs = compare(old, rs, a, b), differ = new Set(diffs.map((d) => `${d.entity}.${d.field}`));
  const trouble = new Set(activeFound.filter((f) => f.level === "fail" && f.cause === "site").map(keyOf)), works = new Set(Object.values(a.entities).filter((e) => e.records.length).map((e) => e.name));
  // both versions read the same new values, so it is the page that changed
  const found = check(measure(b, rs), dataOf(b), rs, past, true).filter((f) => f.check !== "values" || differ.has(`${f.entity}.${f.field}`) || !works.has(f.entity));
  const fails = found.filter((f) => f.level === "fail");
  let own = fails.filter((f) => !trouble.has(keyOf(f)));
  if (partial) own = own.filter((f) => !(["records", "keys"].includes(f.check) && b.entities[f.entity].records.length)); // the capture stops where the active version could not turn the page
  const reasons = own.map((f) => `${f.field || f.entity}: ${f.text[0].toLowerCase()}${f.text.slice(1)}`);
  if (verdict(activeFound) !== "fail") for (const d of diffs) if (!d.edited) reasons.push(`${d.field}: differs from the active version on ${d.records} of ${d.of} records`);
  return {
    result: reasons.length ? "fail" : fails.length ? "hold" : "pass", reasons: reasons.length ? reasons : fails.map((f) => `${f.field || f.entity}: ${f.text}`),
    records: Object.values(b.entities).reduce((n, e) => n + e.records.length, 0), differs: diffs, findings: found,
  };
}

export function semanticChanges(old, rs) {
  const out = [], one = (s) => locate(s);
  for (const p of rs.pages) {
    const was = pageOf(old, p.id);
    if (!was) { out.push({ kind: "page_added", page: p.id }); continue; }
    if (!same(was.wait_for, p.wait_for)) out.push({ kind: "wait_changed", page: p.id });
    for (const e of p.entities) {
      const a = was.entities.find((x) => x.name === e.name);
      if (!a) { out.push({ kind: "entity_added", entity: e.name }); continue; }
      const box = (x) => x.container?.selectors[0], next = (x) => x.pagination?.next?.[0], differ = (x, y) => x && y && !same(locators([x]), locators([y]));
      if (differ(box(a), box(e))) out.push({ kind: "container", entity: e.name, old: one(box(a)), new: one(box(e)) });
      if (differ(next(a), next(e))) out.push({ kind: "pagination", entity: e.name, old: one(next(a)), new: one(next(e)) });
      for (const f of e.fields) {
        const g = a.fields.find((x) => x.name === f.name);
        if (!g) { out.push({ kind: "field_added", entity: e.name, field: f.name }); continue; }
        const x = chain(g), y = chain(f);
        if (x[0] !== y[0]) out.push({ kind: "selector", entity: e.name, field: f.name, old: x[0], new: y[0] });
        else if (!same(x, y)) out.push({ kind: "fallbacks", entity: e.name, field: f.name, old: x.slice(1).join(", ") || null, new: y.slice(1).join(", ") || null });
        if (!same(g.transforms, f.transforms)) out.push({ kind: "transforms", entity: e.name, field: f.name, old: g.transforms.map((t) => t.op), new: f.transforms.map((t) => t.op) });
      }
    }
  }
  return out;
}

// ---- a run ---------------------------------------------------------------------------------------

/** Which stored pages these rules would have reached: the next page only if their selector hits the working control. */
export function drive(rs, visit, maxPages = 30) {
  const start = pageOf(rs, rs.start_page), all = visit.docs[start.id], many = paged(start), pages = [all[0]], notes = [];
  if (many?.pagination.next) {
    while (pages.length < Math.min(all.length, many.pagination.max_pages)) {
      const doc = pages.at(-1), first = many.pagination.next.map((s) => doc.select(s)[0]).find(Boolean);
      if (!first || rsid(first) !== visit.next[start.id]?.[pages.length - 1]) break;
      if (pages.length >= maxPages) { notes.push(`page limit reached (${maxPages} pages)`); break; }
      pages.push(all[pages.length]);
    }
  }
  const docs = { [start.id]: pages }, run = replay(rs, docs);
  let left = maxPages - pages.length;
  for (const e of start.entities) {
    if (!e.detail) continue;
    const links = run.entities[e.name].records.map((r) => r[e.detail.link_field]).filter(Boolean).slice(0, Math.min(e.detail.max_items, 3));
    for (const link of links) {
      const doc = (visit.docs[e.detail.page] || []).find((d) => d.url === link);
      if (!doc) { notes.push(`detail ${link}: no stored page`); continue; }
      if (left-- <= 0) { notes.push(`page limit reached (${maxPages} pages)`); break; }
      (docs[e.detail.page] ??= []).push(doc);
    }
  }
  return { ...replay(rs, docs), notes };
}

/** The part of the rules that steers the browser. Versions that agree on it can share one visit. */
const steering = (rs) => { const s = pageOf(rs, rs.start_page); return [s.actions, s.entities.map((e) => e.pagination ?? null), s.entities.map((e) => e.detail ?? null)]; };
const count = (docs) => Object.values(docs).reduce((n, d) => n + d.length, 0);

function row(rs, run, past) {
  const metrics = measure(run, rs), data = dataOf(run), found = check(metrics, data, rs, past);
  return { version: rs.version, status: verdict(found), records: Object.values(metrics).reduce((n, m) => n + m.records, 0), metrics, data, notes: run.notes || [], canary: null, findings: found };
}

/** Read the stored page once, extract, check, publish or hold, and move an open release forward. */
export function runSite(db, app, page, id, visit, progress = () => {}, t = now()) {
  const rs = rules(db, app, page), s = site(db, app, page), rel = openRelease(db, app, page), cand = rel?.state === "canary" ? rules(db, app, page, rel.version) : null;
  const began = performance.now(), run = drive(rs, visit, s.max_pages);
  let crun = null, docs = run.docs;
  if (cand) {
    if (same(steering(cand), steering(rs))) crun = replay(cand, run.docs);
    else { progress(`reading it again with v${cand.version}`); crun = drive(cand, visit, s.max_pages); if (count(crun.docs) > count(docs)) docs = crun.docs; }
  }
  const past = history(db, app, page, t);
  let r = row(rs, run, past);
  if (cand) {
    const [res, promoted] = advance(db, rel, rs, cand, run, crun, r.findings, past, id, t);
    if (promoted) r = row(cand, crun, past); // the version that just earned its place also supplies this run's data
    r.canary = res;
  } else if (rel?.state === "watch") watch(db, rel, r.findings, run.docs, past, t);
  const out = { id, app, page, at: t, url: visit.docs[rs.start_page][0].url, ...r, seconds: Math.round((performance.now() - began) / 10) / 100, captured: true, accepted: null, pages: Object.fromEntries(Object.entries(docs).map(([k, d]) => [k, d.map((x) => visit.docs[k].indexOf(x))])) };
  db.runs.push(out);
  for (const old of runs(db, app, page, { limit: Infinity }).filter((x) => x.captured).slice(KEEP_CAPTURES)) old.captured = false;
  progress(`${out.records} records, ${out.status === "fail" ? "held" : "published"}`);
  return { run: id, status: out.status, records: out.records, version: out.version };
}

function advance(db, rel, rs, cand, run, crun, found, past, id, t) {
  const { app, page } = rel, res = { ...judge(rs, cand, run, crun, found, past), version: cand.version, run: id, at: t };
  rel.checks = [...rel.checks, { run: id, at: t, result: res.result, reasons: res.reasons, records: res.records }].slice(-20);
  if (res.result === "fail") {
    Object.assign(rel, { state: "rolled_back", ended: t, reason: res.reasons.slice(0, 3).join("; ") });
    setStatus(db, app, page, cand.version, "rejected");
    note(db, app, page, "canary", `Stopped v${cand.version}. ${res.reasons[0]}`, t);
    return [res, false];
  }
  if (res.result === "pass") rel.passed++;
  if (rel.passed < rel.needed) return [res, false];
  try { promote(db, app, page, cand.version, rel.baseline); } catch (e) { Object.assign(rel, { state: "cancelled", ended: t, reason: e.message }); return [res, false]; }
  Object.assign(rel, { state: "watch", watch_left: WATCH_RUNS });
  note(db, app, page, "canary", `Made v${cand.version} active after ${rel.passed} clean runs`, t);
  return [res, true];
}

function watch(db, rel, found, docs, past, t) {
  const { app, page } = rel, ours = found.filter((f) => f.level === "fail" && f.cause === "rules");
  if (!ours.length) {
    rel.watch_left--;
    if (rel.watch_left <= 0) Object.assign(rel, { state: "done", watch_left: 0, ended: t });
    return;
  }
  const old = rules(db, app, page, rel.baseline), back = replay(old, docs), reason = `${ours[0].field || ours[0].entity}: ${ours[0].text}`;
  if (verdict(check(measure(back, old), dataOf(back), old, past)) === "fail") { Object.assign(rel, { state: "done", ended: t, reason: `${reason}. v${old.version} fails too` }); return; }
  try { promote(db, app, page, old.version, rel.version); } catch { return; }
  setStatus(db, app, page, rel.version, "rejected");
  Object.assign(rel, { state: "rolled_back", ended: t, reason });
  note(db, app, page, "canary", `Went back to v${old.version}. ${reason}`, t);
}

// ---- releases ------------------------------------------------------------------------------------

/** `last` is the newest captured run and its pages, or null. */
export function startRelease(db, app, page, version, actor, needed, last) {
  const idx = index(db, app, page), entry = idx.versions.find((v) => v.version === version);
  if (!entry) throw new Problem(`${app}/${page} has no version ${version}`, 404);
  if (version === idx.active) throw new Problem(`v${version} is already active`);
  if (openRelease(db, app, page)) throw new Problem("another version is being released; stop it first", 409);
  const old = rules(db, app, page, idx.active), rs = rules(db, app, page, version);
  if (last) {
    const past = history(db, app, page, last.run.at), a = replay(old, last.docs);
    const res = judge(old, rs, a, replay(rs, last.docs), check(measure(a, old), dataOf(a), old, past), past, !same(steering(old), steering(rs)));
    if (res.result === "fail") throw new Problem(`v${version} fails on the latest capture. ${res.reasons[0]}`);
  }
  const t = now();
  db.releases.push({ id: nextId(db.releases), app, page, version, baseline: idx.active || 0, state: "canary", needed: needed || site(db, app, page).canary_runs, passed: 0, watch_left: 0, started: t, ended: null, reason: null, checks: [] });
  if (entry.status === "rejected") setStatus(db, app, page, version, "proposed");
  note(db, app, page, actor, `Started canary for v${version}`, t);
  return openRelease(db, app, page);
}

export function stopRelease(db, app, page, actor) {
  const rel = openRelease(db, app, page);
  if (rel?.state !== "canary") throw new Problem("no canary is running");
  Object.assign(rel, { state: "cancelled", ended: now(), reason: `Stopped by ${actor}` });
  note(db, app, page, actor, `Stopped canary for v${rel.version}`);
}

/** Switch versions by hand: going back to an older one, or skipping the canary. */
export function activate(db, app, page, version, actor, expected = null) {
  const rel = openRelease(db, app, page);
  if (rel?.state === "canary") throw new Problem("a canary is running; stop it first", 409);
  promote(db, app, page, version, expected);
  if (rel) Object.assign(rel, { state: "cancelled", ended: now(), reason: `Replaced by ${actor}` });
  note(db, app, page, actor, `Made v${version} active`);
}
