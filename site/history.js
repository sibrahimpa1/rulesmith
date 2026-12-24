// Port of history.py: every record over time, and gaps filled from stored pages.
import { check, dataOf, entities, measure, pageOf, paged, replay, verdict } from "./engine.js";
import { get } from "./dom.js";
import * as monitor from "./monitor.js";
import { Problem } from "./workbench.js";

const VISITS = 30, MAX_VERSIONS = 6, MAX_ROWS = 500, NAMES = ["name", "title", "full_name", "subject"];

// ---- filling -------------------------------------------------------------------------------------

function trusted(db, app, page) {
  const idx = monitor.index(db, app, page), rel = monitor.openRelease(db, app, page), older = idx.versions.filter((v) => v.status === "retired").map((v) => v.version).reverse();
  return [...new Set([idx.active, rel?.version, ...older].filter(Boolean))].slice(0, MAX_VERSIONS);
}

/** The stored pages end where another one was still to come: the rules of that day could not turn the page. */
function cutShort(rs, docs) {
  const start = pageOf(rs, rs.start_page), many = paged(start), pages = docs[start.id] || [];
  if (!pages.length || !many || pages.length >= many.pagination.max_pages) return false;
  const el = (many.pagination.next || []).map((s) => pages.at(-1).select(s)[0]).find(Boolean);
  return Boolean(el) && !el.hasAttribute("disabled") && get(el, "aria-disabled") !== "true";
}

function reason(r) {
  const bad = (r.findings || []).find((f) => f.level === "fail");
  return bad ? `${bad.field || bad.entity}: ${bad.text}` : r.notes?.[0] || "";
}

const open = (r) => r.status === "fail" && !r.accepted && !r.filled;
export const held = (db, app, page) => monitor.runs(db, app, page, { limit: VISITS }).reverse().filter(open);

function readAgain(db, r, docs, rules) {
  const past = monitor.history(db, r.app, r.page, r.at);
  for (const rs of rules) {
    if (rs.version === r.version) continue; // what it read is what was held
    const run = replay(rs, docs), partial = cutShort(rs, docs), metrics = measure(run, rs), data = dataOf(run);
    let found = check(metrics, data, rs, past, true);
    if (partial) found = found.filter((f) => !["records", "keys"].includes(f.check) || !run.entities[f.entity].records.length);
    if (verdict(found) === "fail") continue;
    return { version: rs.version, status: verdict(found), records: Object.values(metrics).reduce((n, m) => n + m.records, 0), partial, metrics, data, findings: found };
  }
  return null;
}

const READ = ["version", "status", "records", "metrics", "data", "findings"];

/** Read every held visit again, oldest first. `docs` holds the stored pages by run. */
export function fillGaps(db, app, page, actor, docs) {
  const rules = trusted(db, app, page).map((v) => monitor.rules(db, app, page, v)), filled = [], left = [], at = monitor.now();
  for (const r of held(db, app, page)) {
    const why = reason(r), got = docs.has(r.id) ? readAgain(db, r, docs.get(r.id), rules) : null;
    if (!got) { left.push({ run: r.id, reason: why }); continue; }
    r.filled = { ...got, at, by: actor, reason: why };
    if (!got.partial) { // what was held stays stored; part of the pages never stands in for all of them
      r.filled.was = Object.fromEntries(READ.map((k) => [k, r[k]]));
      for (const k of READ) r[k] = got[k];
    }
    filled.push({ run: r.id, version: got.version, records: got.records, partial: got.partial });
  }
  if (filled.length) {
    const used = [...new Set(filled.map((f) => f.version))].sort((a, b) => a - b).map((v) => `v${v}`).join(", ");
    monitor.note(db, app, page, actor, `Filled ${filled.length} ${filled.length === 1 ? "visit" : "visits"} from stored pages with ${used}`, at);
  }
  return { filled, left };
}

export function unfill(db, app, page, r, actor) {
  if (!r.filled) throw new Problem("this visit was not filled", 409);
  Object.assign(r, r.filled.was || {}, { filled: null });
  monitor.note(db, app, page, actor, "Took back a filled visit");
  return r;
}

// ---- reading -------------------------------------------------------------------------------------

function state(r) {
  if (r.filled) return r.filled.partial ? "partial" : "filled";
  return r.accepted ? "accepted" : { ok: "published", warn: "published", fail: "held" }[r.status] || "failed";
}

function recordsOf(r, entity) {
  const s = state(r);
  return s === "held" || s === "failed" ? [] : (s === "partial" ? r.filled : r).data?.[entity] || [];
}

const identity = (e, r) => (r._url ? r._url : e.kind === "single" ? "" : e.key && (r[e.key] ?? null) !== null ? String(r[e.key]) : null);

function entity(db, app, page, name) {
  const all = entities(monitor.rules(db, app, page)).map(([, e]) => e), found = all.find((e) => !name || e.name === name);
  if (!found) throw new Problem(`no records called ${name}`, 404);
  return [found, all.map((e) => e.name)];
}

function pickField(e, name) {
  const other = e.fields.filter((f) => f.name !== e.key), found = name ? e.fields.find((f) => f.name === name) : other.find((f) => f.type === "number") || other.find((f) => f.type === "integer") || other[0] || e.fields[0];
  if (!found) throw new Problem(`no field ${name}`, 404);
  return found;
}

/** One field of every record on every stored visit, oldest visit first. Gaps are null. */
export function timeline(db, app, page, name, field) {
  const [e, names] = entity(db, app, page, name), f = pickField(e, field), label = e.fields.find((x) => NAMES.includes(x.name))?.name;
  const runs = monitor.runs(db, app, page, { limit: VISITS }).reverse(), rows = new Map();
  for (let n = runs.length - 1; n >= 0; n--) for (const r of recordsOf(runs[n], e.name)) { // the order of the newest visit
    const key = identity(e, r);
    if (key === null) continue;
    if (!rows.has(key)) rows.set(key, { key, label: null, values: runs.map(() => null) });
    const row = rows.get(key);
    row.label ||= label ? r[label] ?? null : null;
    row.values[n] ??= r[f.name] ?? null;
  }
  return {
    entity: e.name, entities: names, field: f.name, fields: e.fields.filter((x) => x.name !== e.key).map((x) => ({ name: x.name, type: x.type })),
    visits: runs.map((r) => ({ run: r.id, at: r.at, state: state(r), version: (r.filled || r).version, records: recordsOf(r, e.name).length, reason: r.filled ? r.filled.reason : reason(r) })),
    total: rows.size, records: [...rows.values()].slice(0, MAX_ROWS),
  };
}

/** Every record of every visit, for the download. */
export function lines(db, app, page, name) {
  const [e] = entity(db, app, page, name);
  return monitor.runs(db, app, page, { limit: VISITS }).reverse().flatMap((r) => recordsOf(r, e.name).map((x) => ({ visited: new Date(Math.floor(r.at) * 1000).toISOString().replace(".000", ""), run: r.id, source: state(r), ...x })));
}
