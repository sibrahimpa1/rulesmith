// The live demo has no server. This file takes the place of web/transport.js and answers the same requests in the
// browser: state in localStorage, stored captures loaded when they are needed, the engine from the other files here.
import { exporters, csv } from "./export.js";
import { Doc } from "./dom.js";
import { entityOf } from "./engine.js";
import * as history from "./history.js";
import * as monitor from "./monitor.js";
import * as bench from "./workbench.js";

const { Problem } = bench, KEY = "rs.demo", here = new URL("./", document.baseURI).href;
let db, seed;

// ---- state ---------------------------------------------------------------------------------------

async function start() {
  const text = (await (await fetch("data/seed.json")).text()).replaceAll("{demo}", `${here}demo`);
  seed = JSON.parse(text);
  read();
}

function fresh() {
  const { runs, releases, sites, activity, index, rules } = JSON.parse(JSON.stringify(seed)), shift = monitor.now() - seed.end; // the last run was just now
  const move = (o, ...keys) => { for (const k of keys) if (o[k]) o[k] += shift; };
  for (const r of runs) { move(r, "at"); if (r.canary) move(r.canary, "at"); }
  for (const r of releases) { move(r, "started", "ended"); for (const c of r.checks) move(c, "at"); }
  for (const s of sites) move(s, "next_at");
  for (const a of activity) move(a, "at");
  for (const i of Object.values(index)) for (const v of i.versions) v.created = new Date(Date.parse(v.created) + shift * 1000).toISOString();
  return { id: seed.id, rev: null, role: "editor", visits: {}, jobs: [], runs, releases, sites, activity, index, rules };
}

const stored = (key) => { try { return localStorage.getItem(key); } catch { return null; } }; // storage off: this visit only

/** Pick up what another tab stored. State from an older build of the demo is dropped. */
function read() {
  const rev = stored(`${KEY}.rev`);
  if (db && rev === db.rev) return;
  let old = null;
  try { old = JSON.parse(stored(KEY)); } catch { /* damaged: start again */ }
  db = old?.id === seed.id ? old : fresh();
  db.rev = rev;
}

function write() {
  db.rev = Math.random().toString(36).slice(2);
  try { localStorage.setItem(KEY, JSON.stringify(db)); localStorage.setItem(`${KEY}.rev`, db.rev); } catch { db.rev = stored(`${KEY}.rev`); }
}

/** All or nothing, like a transaction. */
function change(fn) {
  const before = JSON.stringify(db);
  try { const out = fn(); write(); return out; } catch (e) { db = JSON.parse(before); throw e; }
}

// ---- captures ------------------------------------------------------------------------------------

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const files = new Map(), queue = [];
let busy = 0;

/** At most three at a time, and once more when the connection breaks. */
async function load(url) {
  if (busy >= 3) await new Promise((go) => queue.push(go)); else busy += 1;
  try { return await fetch(url).catch(() => wait(400).then(() => fetch(url))); } finally { if (queue.length) queue.shift()(); else busy -= 1; }
}

async function unpack(name) {
  const r = await load(`data/${name}.json.gz`);
  if (!r.ok) throw new Problem("this capture could not be loaded", 503);
  const bytes = await r.arrayBuffer(), head = new Uint8Array(bytes, 0, 2);
  const packed = head[0] === 0x1f && head[1] === 0x8b; // some hosts unpack it themselves
  const text = await new Response(packed ? new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip")) : bytes).text();
  const { pages } = JSON.parse(text.replaceAll("{demo}", `${here}demo`)), each = (fn) => Object.fromEntries(Object.entries(pages).map(([k, l]) => [k, l.map(fn)]));
  return { name, pages, next: each((p) => p.next), docs: each((p) => Doc.parse(p.html, p.url)) };
}
function file(name) {
  if (!files.has(name)) files.set(name, unpack(name).catch((e) => { files.delete(name); throw e; }));
  return files.get(name);
}

/** The pages one run stored: all of a recorded capture, or the part of it that a run in the demo reached. */
async function capture(run) {
  if (!run?.captured) throw new Problem("this capture is no longer stored", 404);
  const f = await file(run.file), pages = run.pages || Object.fromEntries(Object.entries(f.docs).map(([k, d]) => [k, d.map((_, i) => i)]));
  const each = (from) => Object.fromEntries(Object.entries(pages).map(([k, l]) => [k, l.map((i) => from[k][i])])), meta = each(f.pages);
  return { id: `${run.file} ${JSON.stringify(pages)}`, docs: each(f.docs), meta, boxes: (k, n) => meta[k]?.[n]?.boxes || {} };
}

// ---- requests ------------------------------------------------------------------------------------

const ACTOR = "editor";
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, "0")).join("");

function light(r) {
  const numbers = {};
  for (const [e, m] of Object.entries(r.metrics || {})) for (const [f, x] of Object.entries(m.fields)) if ("median" in x) numbers[`${e}.${f}`] = x.median;
  const { id, version, at, status, accepted, records, seconds, notes, captured, findings, canary, filled: f } = r;
  return { id, version, at, status, accepted, records, seconds, notes, captured, findings, numbers, canary: canary ? { version: canary.version, result: canary.result, reasons: canary.reasons } : null, filled: f ? { version: f.version, at: f.at, records: f.records, partial: f.partial, reason: f.reason } : null };
}

/** Nothing visits a page while the demo is closed, so a missed visit moves on to the next one. */
function siteOf(app, page) {
  const s = { ...monitor.site(db, app, page) }, step = (s.every_minutes || 0) * 60, late = monitor.now() - s.next_at;
  if (s.next_at && step && late > 0) s.next_at += Math.ceil(late / step) * step;
  return s;
}

function summary({ app, page, url, description }) {
  const last = monitor.runs(db, app, page, { limit: 1 })[0], s = siteOf(app, page), rel = monitor.openRelease(db, app, page), bad = last?.findings.find((f) => f.level === "fail");
  return {
    app, page, url, description, active: monitor.index(db, app, page).active, status: last?.status ?? null, accepted: Boolean(last?.accepted), last_at: last?.at ?? null, records: last?.records ?? null,
    problem: bad ? `${bad.field || bad.entity}: ${bad.text}` : null, every_minutes: s.every_minutes, next_at: s.next_at, paused: s.paused, release: rel ? { version: rel.version, state: rel.state } : null,
  };
}

function every(m) {
  if (!m) return "off";
  const say = (n, one) => (n === 1 ? `every ${one}` : `every ${n} ${one}s`);
  return m % 1440 === 0 ? say(m / 1440, "day") : m % 60 === 0 ? say(m / 60, "hour") : `every ${m} minutes`;
}

function whole(v, low, high, name) {
  if (!Number.isInteger(v) || v < low || v > high) throw new Problem(`${name} must be between ${low} and ${high}`, 422);
  return v;
}

const live = new Map();
function job(op, app, page) {
  if (op !== "run") throw new Problem("the demo only runs saved rules");
  const j = { id: newId(), op, app, page, status: "running", result: null, error: null, created: monitor.now(), finished: null, log: ["reading the stored page"] };
  live.set(j.id, j);
  (async () => {
    try {
      const key = `${app}/${page}`, list = seed.visits[key], name = list[Math.min(db.visits[key] || 0, list.length - 1)];
      const [visit] = await Promise.all([file(name), wait(600)]);
      read();
      j.result = change(() => {
        db.visits[key] = (db.visits[key] || 0) + 1;
        const out = monitor.runSite(db, app, page, j.id, visit, (t) => j.log.push(t));
        db.runs.at(-1).file = name;
        return out;
      });
      j.status = "done";
    } catch (e) { j.status = "error"; j.error = e.message; }
    j.finished = monitor.now();
    db.jobs = [...db.jobs, { ...j }].slice(-20);
    write();
  })();
  return { ...j };
}

async function pages(method, app, page, rest, body, key, args) {
  const meta = seed.pages.find((p) => p.app === app && p.page === page);
  if (!meta) throw new Problem("no such page", 404);
  const [what, a, b] = rest, { schema } = meta;
  const runOf = (id) => { const r = db.runs.find((x) => x.id === id && x.app === app && x.page === page); if (!r) throw new Problem("no such run", 404); return r; };
  const newest = () => monitor.runs(db, app, page, { limit: 20 }).find((r) => r.captured);
  if (!what) {
    const good = monitor.published(db, app, page), idx = monitor.index(db, app, page);
    return {
      app, page, url: meta.url, active: idx.active, versions: idx.versions.map(({ op_id: _, ...v }) => v), site: siteOf(app, page), release: monitor.openRelease(db, app, page), releases: monitor.releases(db, app, page),
      runs: monitor.runs(db, app, page, { limit: 30 }).map(light), published: good ? { run: good.id, at: good.at, records: good.records } : null, activity: monitor.activity(db, app, page),
    };
  }
  if (what === "history") return history.timeline(db, app, page, args.get("entity"), args.get("field"));
  if (what === "fill") {
    const docs = new Map();
    await Promise.all(history.held(db, app, page).filter((r) => r.captured).map(async (r) => docs.set(r.id, (await capture(r)).docs)));
    return change(() => history.fillGaps(db, app, page, ACTOR, docs));
  }
  if (what === "runs" && b === "fill") return change(() => light(history.unfill(db, app, page, runOf(a), ACTOR)));
  if (what === "runs" && b === "accept") {
    return change(() => {
      const r = runOf(a);
      if (!r.records) throw new Problem("this run has no records to publish");
      if (r.status !== "fail" || r.accepted || r.filled) throw new Problem("this run is not held", 409);
      r.accepted = ACTOR;
      monitor.note(db, app, page, ACTOR, `Published held data (${r.records} records)`);
      return light(r);
    });
  }
  if (what === "runs") { const r = runOf(a); return { ...light(r), data: r.data, canary: r.canary, url: r.url }; }
  if (what === "captures") {
    const cap = await capture(db.runs.find((r) => r.id === a && r.app === app && r.page === page));
    if (b) return cap.boxes(decodeURIComponent(b), Number(rest[3]));
    return { pages: Object.fromEntries(Object.entries(cap.meta).map(([k, l]) => [k, l.map((p) => ({ url: p.url, size: p.size, shot: Boolean(p.shot) }))])) };
  }
  if (what === "compare") return { changes: monitor.semanticChanges(monitor.rules(db, app, page, Number(a)), monitor.rules(db, app, page, Number(b))) };
  if (what === "release" && method === "DELETE") return change(() => { monitor.stopRelease(db, app, page, ACTOR); return { release: null }; });
  if (what === "release") {
    const last = newest(), docs = last && (await capture(last)).docs;
    if (body.needed) whole(body.needed, 1, 20, "clean runs");
    return change(() => monitor.startRelease(db, app, page, body.version, ACTOR, body.needed, last ? { run: last, docs } : null));
  }
  if (what === "activate") return change(() => { monitor.activate(db, app, page, body.version, ACTOR, body.expected ?? null); return { active: body.version }; });
  if (what === "schedule") {
    if (body.every_minutes !== null) whole(body.every_minutes, 15, 43200, "the interval");
    whole(body.max_pages, 1, 500, "the page limit");
    whole(body.canary_runs, 1, 20, "clean runs");
    return change(() => {
      const old = siteOf(app, page), m = body.every_minutes, kept = m === old.every_minutes && !old.paused;
      const s = monitor.setSite(db, app, page, { every_minutes: m, max_pages: body.max_pages, canary_runs: body.canary_runs, next_at: kept ? old.next_at : m ? monitor.now() + m * 60 : null, paused: null, failures: 0 });
      if (!kept) monitor.note(db, app, page, ACTOR, `Set the schedule to ${every(m)}`);
      return s;
    });
  }
  if (what !== "bench") throw new Problem("not found", 404);

  for (const e of body.edits) {
    if (!e.selectors.length) throw new Problem("give at least one selector", 422);
    for (const s of e.selectors) if ((s.css || s.xpath || "").length > 500) throw new Problem("a selector can have at most 500 characters", 422);
  }
  const draft = (base) => bench.applyEdits(base, body.edits, schema);
  if (a === "save") {
    const last = newest(), snap = last && (await capture(last));
    return change(() => {
      const { rs, merged, parent } = monitor.prepareSave(db, app, page, body.version, body.edits, draft), accuracy = bench.finishDraft(rs, snap);
      const names = [...new Set(body.edits.map((e) => e.field || (e.target === "container" ? "records" : "next page")))].join(", ");
      const version = monitor.saveVersion(db, rs, { accuracy, note: (body.note || `Edited ${names}`).slice(0, 200), parent, op: key });
      monitor.note(db, app, page, ACTOR, `Saved v${version}: ${names}`);
      return { version, merged, parent };
    });
  }
  const rs = draft(monitor.rules(db, app, page, body.version));
  if (a === "impact") {
    const all = monitor.runs(db, app, page, { limit: 20 }), snaps = new Map();
    await Promise.all(all.filter((r) => r.captured).map(async (r) => snaps.set(r.id, await capture(r))));
    return bench.impact(all, snaps, rs);
  }
  const snap = await capture(db.runs.find((r) => r.id === body.run && r.app === app && r.page === page));
  if (a === "evaluate") return { rules: bench.describe(rs, schema), ...bench.evaluate(rs, snap) };
  if (a === "strength") return bench.strengths(rs, snap);
  if (a === "pick") return bench.pick(rs, snap, body.entity, body.field, body.page || 0, body.element, schema);
  if (a === "harden") return bench.harden(rs, snap, body.entity, body.field, schema);
  if (a === "repair") return bench.autoRepair(monitor.history(db, app, page), rs, snap, schema);
  throw new Problem("not found", 404);
}

async function answer(path, { method = "GET", body, headers = {} } = {}) {
  await ready;
  read();
  const [, , area, ...rest] = path.split("?")[0].split("/"), data = body ? JSON.parse(body) : null;
  if (area === "session") {
    if (method === "POST") change(() => { db.role = data.role === "viewer" ? "viewer" : "editor"; });
    return { required: false, role: db.role, demo: true };
  }
  if (area === "demo" && method === "DELETE") {
    for (const k of Object.keys(localStorage)) if (k === KEY || k === `${KEY}.rev` || k.startsWith("rs.draft.")) localStorage.removeItem(k);
    db = fresh();
    return {};
  }
  if (method !== "GET" && db.role !== "editor" && !(area === "pages" && rest[2] === "bench" && rest[3] !== "save")) throw new Problem("this sign-in can only read", 403);
  if (area === "status") return { ...seed.status, demo_url: `${here}demo` };
  if (area === "adapters") return seed.adapters;
  if (area === "jobs") {
    if (method === "POST") return job(data.op, data.app, data.page);
    if (!rest[0]) return db.jobs;
    const j = live.get(rest[0]) || db.jobs.find((x) => x.id === rest[0]);
    if (!j) throw new Problem("no such job", 404);
    return { ...j };
  }
  if (area === "pages") return rest.length ? pages(method, ...rest.slice(0, 2).map(decodeURIComponent), rest.slice(2), data, headers["idempotency-key"], new URLSearchParams(path.split("?")[1])) : seed.pages.map(summary);
  throw new Problem("not found", 404);
}

const ready = start();
const json = (x, status = 200) => new Response(JSON.stringify(x), { status, headers: { "content-type": "application/json" } });

export async function request(path, options) {
  try { return json(await answer(path, options)); } catch (e) {
    if (e instanceof Problem) return json({ detail: e.message }, e.status);
    console.error(e);
    return json({ detail: "Something went wrong" }, 500);
  }
}

// ---- links: pictures, downloads and exports ------------------------------------------------------

const made = new Map();
function blob(slot, key, name, type, text) {
  const old = made.get(slot);
  if (old?.key === key) return old.url;
  if (old) URL.revokeObjectURL(old.url);
  const url = URL.createObjectURL(new File([text()], name, { type }));
  made.set(slot, { key, url });
  return url;
}

export function link(path) {
  const [p, q] = path.split("?"), [, , area, a, b, what, id, pageId, n] = p.split("/").map(decodeURIComponent), args = new URLSearchParams(q);
  if (area === "registry") {
    const how = args.get("adapter"), rs = monitor.rules(db, a, b, Number(id));
    return blob("export", `${path} ${db.rev}`, `${a}-${b}-v${id}.${how === "scrapy" ? "py" : "json"}`, "text/plain;charset=utf-8", () => exporters[how](rs, seed.scrapy));
  }
  if (what === "captures") {
    const r = db.runs.find((x) => x.id === id), i = parseInt(n, 10);
    return `data/${r.file}/${seed.shots[r.file][pageId][r.pages ? r.pages[pageId][i] : i]}`;
  }
  if (what === "history") {
    const name = args.get("entity"), types = Object.fromEntries((entityOf(monitor.rules(db, a, b), name)?.fields || []).map((f) => [f.name, f.type]));
    return blob(`${a}/${b}/history`, `${db.rev} ${name}`, `${a}-${b}-history.csv`, "text/csv;charset=utf-8", () => csv(history.lines(db, a, b, name), types));
  }
  const good = monitor.published(db, a, b), entity = args.get("entity"), records = good.data[entity] || [], as = args.get("format");
  return blob(`${a}/${b}/${as}`, `${good.id} ${entity}`, `${a}-${b}.${as}`, as === "csv" ? "text/csv;charset=utf-8" : "application/json", () => {
    if (as === "json") return JSON.stringify({ run: good.id, at: good.at, version: good.version, records });
    return csv(records, Object.fromEntries((entityOf(monitor.rules(db, a, b, good.version), entity)?.fields || []).map((f) => [f.name, f.type])));
  });
}
