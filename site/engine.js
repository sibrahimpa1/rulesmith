// Port of engine.py, scoring.py (without labels) and quality.py: records out of captured pages, and checks on them.
import { classes, get, read, rsid, tag, walk } from "./dom.js";
import { applyTransforms, classify, coerce, family, fold, median, mostCommon, round, str } from "./values.js";

export const entities = (rs) => rs.pages.flatMap((p) => p.entities.map((e) => [p, e]));
export const entityOf = (rs, name) => entities(rs).find(([, e]) => e.name === name)?.[1];
export const pageOf = (rs, id) => rs.pages.find((p) => p.id === id);
export const paged = (page) => page.entities.find((e) => e.pagination);

const hit = (value, raw, by, id, error) => ({ value, raw, by, rsid: id, error });

export function extractField(doc, f, scope) {
  for (let i = 0; i < f.selectors.length; i++) {
    const sel = f.selectors[i], els = doc.select(sel, scope);
    if (!els.length) continue;
    if (f.multiple) {
      const raws = els.map((e) => read(e, sel.attr)).filter(Boolean);
      if (!raws.length) continue;
      try { return hit(raws.map((r) => coerce(applyTransforms(r, f.transforms, doc.url), f.type)), raws[0], i, rsid(els[0]), null); } catch (e) { return hit(null, raws[0], i, rsid(els[0]), e.message); }
    }
    const raw = read(els[0], sel.attr);
    if (raw === null || raw === "") continue;
    let value;
    try { value = coerce(applyTransforms(raw, f.transforms, doc.url), f.type); } catch (e) {
      if (i + 1 < f.selectors.length) continue; // a fallback may still give a valid value
      return hit(null, raw, i, rsid(els[0]), e.message);
    }
    if (value !== null) return hit(value, raw, i, rsid(els[0]), null);
  }
  return hit(null, null, null, null, "no selector matched");
}

const result = (name, kind) => ({ name, kind, records: [], hits: [], items: [], docs: [], container: null, pages: 1, page_id: "" });
const values = (hits) => Object.fromEntries(Object.entries(hits).map(([k, h]) => [k, h.value]));

export function extractEntity(docs, e) {
  const res = { ...result(e.name, e.kind), pages: docs.length };
  const all = (doc, scope) => Object.fromEntries(e.fields.map((f) => [f.name, extractField(doc, f, scope)]));
  if (e.kind === "single") {
    let hits;
    if (e.container) {
      const [i, found] = docs[0].selectAny(e.container.selectors);
      res.container = i;
      if (!found.length) hits = Object.fromEntries(e.fields.map((f) => [f.name, hit(null, null, null, null, "container not found")]));
      else hits = all(docs[0], found[0]);
    } else hits = all(docs[0], null);
    res.hits.push(hits); res.records.push(values(hits)); res.docs.push(0);
    return res;
  }
  const seen = new Set(), same = new Set(), scrolled = e.pagination?.type === "infinite_scroll"; // the later capture shows the first records again
  docs.forEach((doc, n) => {
    const [i, found] = doc.selectAny(e.container.selectors);
    res.container ??= i;
    for (const item of found) {
      const hits = all(doc, item), rec = values(hits);
      if (Object.values(rec).every((v) => v === null)) continue;
      if (scrolled && rsid(item)) { const id = `${rsid(item)} ${JSON.stringify(rec)}`; if (same.has(id)) continue; same.add(id); }
      if (e.key && (rec[e.key] ?? null) !== null) { if (seen.has(rec[e.key])) continue; seen.add(rec[e.key]); }
      res.records.push(rec); res.hits.push(hits); res.items.push(rsid(item)); res.docs.push(n);
    }
  });
  return res;
}

/** Extract everything the rules describe from pages that were captured earlier: {page id: [Doc]}. */
export function replay(rs, docs) {
  const start = pageOf(rs, rs.start_page), pages = docs[start.id] || [], many = paged(start), run = { entities: {}, docs };
  for (const e of start.entities) {
    run.entities[e.name] = pages.length ? extractEntity(e === many ? pages : pages.slice(0, 1), e) : result(e.name, e.kind);
    run.entities[e.name].page_id = start.id;
  }
  for (const e of start.entities) {
    if (!e.detail) continue;
    const detail = pageOf(rs, e.detail.page);
    for (const doc of docs[detail.id] || []) for (const x of detail.entities) {
      const er = extractEntity([doc], x), agg = (run.entities[x.name] ??= { ...result(x.name, "list"), pages: 0, page_id: detail.id });
      er.records.forEach((r, i) => { agg.records.push({ ...r, _url: doc.url }); agg.hits.push(er.hits[i]); agg.docs.push(agg.pages); });
      agg.pages++;
    }
  }
  return run;
}

export const dataOf = (run) => Object.fromEntries(Object.entries(run.entities).map(([k, e]) => [k, e.records]));

// ---- scoring without labels ----------------------------------------------------------------------

const QUIET = ["no selector matched", "container not found"];
const has = (v) => v !== null && v !== undefined;

export function scoreField(e, f, er) {
  const hits = er.hits.map((h) => h[f.name]).filter(Boolean), n = er.records.length;
  const extracted = er.records.filter((r) => has(r[f.name])).length;
  const errors = hits.filter((h) => h.error && !QUIET.includes(h.error)).length;
  const primary = hits.filter((h) => h.by === 0 && h.value !== null).length, fallback = hits.filter((h) => h.by && h.value !== null).length;
  const coverage = n ? Math.min(1, extracted / Math.max(1, n)) : 0, validity = 1 - errors / Math.max(1, n);
  const stab = f.selectors[0].stability || 0.6, rate = primary / Math.max(1, extracted);
  let diagnosis = null;
  if (n === 0) diagnosis = e.kind === "list" ? "container_missing" : "no_match";
  else if (extracted === 0) diagnosis = errors ? "type_error" : "no_match";
  else if (errors) diagnosis = "type_error";
  else if (coverage < 0.999 && f.required) diagnosis = "partial";
  else if (fallback) diagnosis = "fallback_used";
  const c = round(coverage, 4), v = round(validity, 4);
  return { entity: e.name, field: f.name, coverage: c, type_validity: v, quality: c * v, diagnosis, confidence: round(Math.max(0, Math.min(1, coverage * validity * (0.7 + 0.3 * rate) * (0.8 + 0.2 * stab))), 3) };
}

export function scoreRun(run, rs) {
  const list = entities(rs).map(([p, e]) => { const er = run.entities[e.name] || result(e.name, e.kind); return { page: p, entity: e, records: er.records.length, fields: e.fields.map((f) => scoreField(e, f, er)) }; });
  const fields = list.flatMap((x) => x.fields);
  return { entities: list, fields, accuracy: fields.length ? round(fields.reduce((a, f) => a + f.quality, 0) / fields.length, 4) : 0 };
}

const unique = (l) => [...new Set(l)];

/** What each field reads today, kept with the rules as the baseline for later repairs. */
export function buildProfiles(run, rs) {
  for (const [, e] of entities(rs)) {
    const er = run.entities[e.name];
    if (!er) continue;
    for (const f of e.fields) {
      const hits = er.hits.map((h) => h[f.name]).filter(Boolean), raws = hits.map((h) => h.raw).filter(Boolean);
      const vals = er.records.map((r) => r[f.name]).filter(has), texts = unique(vals.map((v) => str(v, f.type)));
      f.profile = {
        records: er.records.length, coverage: round(vals.length / Math.max(1, er.records.length), 4),
        primary_rate: round(hits.filter((h) => h.by === 0 && h.value !== null).length / Math.max(1, vals.length), 4),
        shape: mostCommon(raws.map(classify)) || "empty", distinct: texts.length, samples: texts.slice(0, 12), raw_samples: unique(raws).slice(0, 6),
      };
      if (f.type === "boolean" && vals.length) f.profile.true_ratio = round(vals.filter((v) => v === true).length / vals.length, 4);
    }
  }
}

const tailUrl = (v) => { const [, path, q] = /^(?:[a-z][a-z0-9+.-]*:)?(?:\/\/[^/?#]*)?([^?#]*)(?:\?([^#]*))?/i.exec(String(v)); return (path.slice(path.lastIndexOf("/") + 1) + (q ? `?${q}` : "")).toLowerCase(); };

/** Coverage and validity, lowered when the values no longer look like the ones the field used to give. */
export function quality(score, f, er) {
  let q = score.coverage * score.type_validity;
  const p = f.profile;
  if (!p) return q;
  const vals = er.records.map((r) => r[f.name]).filter(has), raws = er.hits.map((h) => h[f.name]?.raw).filter(Boolean);
  if (p.samples?.length) {
    const isUrl = vals.length && vals.slice(0, 5).every((v) => typeof v === "string" && (v.includes("/") || v.includes(".html")) && !v.includes(" "));
    const key = isUrl ? tailUrl : (v) => fold(typeof v === "string" ? v : str(v, f.type));
    const got = new Set(vals.map(key)), old = new Set(p.samples.map(key));
    q *= 0.5 + 0.5 * (got.size ? [...got].filter((v) => old.has(v)).length / Math.max(1, Math.min(got.size, old.size)) : 0);
  }
  if (raws.length && p.shape && family(mostCommon(raws.map(classify))) !== family(p.shape)) q *= 0.5;
  if (has(p.true_ratio) && vals.length && Math.abs(vals.filter((v) => v === true).length / vals.length - p.true_ratio) > 0.25) q *= 0.5;
  const was = p.distinct || 0;
  if (was > 0 && was <= 5) { const now = new Set(vals.map((v) => str(v, f.type))).size; if (now < was - 1 || now > was + 2 || (was > 1 && now === 1)) q *= 0.5; }
  return q;
}

// ---- checks against earlier runs -----------------------------------------------------------------

/** The markup paths inside the first few records, used to tell a redesign from a data change. */
function fingerprint(run, er) {
  const doc = (run.docs[er.page_id] || [])[0];
  if (!doc) return [];
  const wanted = new Set(er.items.slice(0, 5).filter(Boolean)), paths = new Set();
  let roots = wanted.size ? walk(doc.root).filter((e) => wanted.has(rsid(e))) : [];
  if (!roots.length) roots = [doc.body || doc.root];
  const go = (e, prefix) => {
    const cls = [...new Set(classes(e))].length ? [...classes(e)].sort().slice(0, 3).join(".") : "";
    const here = `${prefix}/${tag(e)}${cls ? `.${cls}` : ""}`;
    paths.add(here.slice(-160));
    if (paths.size < 400) for (const c of e.children) if (!["script", "style", "svg"].includes(tag(c))) go(c, here);
  };
  for (const r of roots) go(r, "");
  return [...paths].sort();
}

export function measure(run, rs) {
  const out = {};
  for (const [, e] of entities(rs)) {
    const er = run.entities[e.name];
    if (!er) continue;
    const n = er.records.length, share = (x) => (n ? round(x / n, 4) : 0), fields = {};
    for (const f of e.fields) {
      const vals = er.records.map((r) => r[f.name]).filter(has), hits = er.hits.map((h) => h[f.name]).filter(Boolean), nums = vals.filter((v) => typeof v === "number");
      fields[f.name] = {
        coverage: share(vals.length), bad_type: share(hits.filter((h) => h.error && h.value === null && h.raw).length),
        fallback: share(hits.filter((h) => h.value !== null && h.by).length), distinct: new Set(vals.map((v) => str(v, f.type))).size,
        ...(nums.length ? { median: round(median(nums), 4) } : {}),
      };
    }
    out[e.name] = { records: n, container: er.container, shape: n ? fingerprint(run, er) : [], fields };
  }
  return out;
}

function similar(a, b) {
  const x = new Set(a), y = new Set(b), both = [...x].filter((v) => y.has(v)).length, all = x.size + y.size - both;
  return all ? both / all : 1;
}

/** Every record can be told apart: it has a key and no two share one. */
export const keyed = (e, records) => Boolean(e.key) && new Set(records.map((r) => r[e.key]).filter(has).map(String)).size === records.length;

/** Records by key. Without a usable key, or with repeats, by position. */
export function byKey(e, records) {
  const good = keyed(e, records);
  return new Map(records.map((r, i) => [String(good ? r[e.key] : i), r]));
}

const pathOf = (u) => { const [, path, q] = /^(?:[a-z][a-z0-9+.-]*:)?(?:\/\/[^/?#]*)?([^?#]*)(?:\?([^#]*))?/i.exec(u); return `${path}?${q || ""}`; };
export function changed(type, a, b) {
  if (type === "url" && typeof a === "string" && typeof b === "string") return pathOf(a) !== pathOf(b);
  if (typeof a === "number" && typeof b === "number") return Math.abs(a - b) > 1e-9;
  return (a ?? null) !== (b ?? null);
}

/** `past` is oldest first. `strict` is for a candidate: a field that mostly changes fails. */
export function check(metrics, data, rs, past, strict = false) {
  const out = [];
  for (const [, e] of entities(rs)) {
    const m = metrics[e.name];
    if (!m) continue;
    const add = (field, name, level, cause, text, rows = []) => out.push({ entity: e.name, field, check: name, level, cause, text, rows });
    const olds = past.filter((h) => h.metrics[e.name]).map((h) => h.metrics[e.name]), counts = olds.map((p) => p.records).filter(Boolean), n = m.records;
    const moved = olds.length > 0 && similar(olds.at(-1).shape, m.shape) < 0.6;
    if (n === 0 || (e.kind === "single" && Object.values(m.fields).every((x) => x.coverage === 0))) {
      if (counts.length || e.kind === "single" || !olds.length) add(null, "records", "fail", "rules", `Nothing found${counts.length && e.kind === "list" ? `, ${round(median(counts))} expected` : ""}`);
      continue;
    }
    if (counts.length && e.kind === "list") {
      const med = median(counts), off = Math.abs(n - med), spread = 1.4826 * median(counts.map((v) => Math.abs(v - med)));
      if (off > Math.max(0.2 * med, 3 * spread, 1)) add(null, "records", off > 0.5 * med ? "fail" : "warn", moved || m.container ? "rules" : "site", `${n} records, ${round(med)} expected`);
    }
    const rows = data[e.name] || [], last = past.at(-1)?.data[e.name] || [], now = byKey(e, rows), before = byKey(e, last);
    const shared = [...now].filter(([k]) => before.has(k)).map(([k, r]) => [k, before.get(k), r]);
    const same = e.kind === "single" || (keyed(e, rows) && keyed(e, last));
    if (e.kind === "list" && same && before.size && shared.length < 0.5 * Math.min(before.size, now.size)) add(e.key ?? null, "keys", "warn", moved ? "rules" : "site", `Only ${shared.length} of ${now.size} records were there last time`);
    for (const f of e.fields) checkField(e, f, m, olds, past, same ? shared : [], moved, strict, (...a) => add(f.name, ...a));
  }
  return out;
}

function checkField(e, f, m, all, past, shared, moved, strict, add) {
  const now = m.fields[f.name], olds = all.map((p) => p.fields[f.name]).filter(Boolean), n = m.records;
  const usual = olds.length ? median(olds.map((o) => o.coverage)) : f.required ? 1 : 0, drop = usual - now.coverage;
  if (now.bad_type > 0) add("type", now.bad_type > 0.2 ? "fail" : "warn", "rules", `${round(now.bad_type * n)} of ${n} values are not a valid ${f.type}`);
  else if (now.coverage === 0 && usual > 0) add("missing", "fail", "rules", "No values");
  else if (drop > 0.05) add("missing", drop > 0.3 ? "fail" : "warn", moved || now.fallback ? "rules" : "site", `Missing on ${round((1 - now.coverage) * n)} of ${n} records`);
  if (now.coverage === 0) return;
  if (now.fallback > (olds.length ? median(olds.map((o) => o.fallback)) : 0) + 0.05) add("fallback", "warn", "rules", `First selector stopped matching on ${round(now.fallback * n)} of ${n} records`);
  const kinds = olds.map((o) => o.distinct).filter(Boolean);
  if (n >= 5 && now.distinct === 1 && kinds.length && median(kinds) >= 3) { add("constant", "fail", "rules", "Every record has the same value"); return; }
  if (f.name === e.key || !olds.length) return;
  const pairs = shared.filter(([, a, b]) => has(a[f.name]) && has(b[f.name]));
  if (!pairs.length) return;
  const diff = pairs.filter(([, a, b]) => changed(f.type, a[f.name], b[f.name])), share = diff.length / pairs.length;
  const cause = moved || Math.abs(now.fallback - olds.at(-1).fallback) > 0.05 ? "rules" : "site"; // another element is a rules problem even if its values look fine
  const label = e.fields.find((x) => ["name", "title", "full_name", "subject"].includes(x.name))?.name;
  const rows = (l) => l.slice(0, 8).map(([key, a, b]) => ({ key, label: label ? b[label] ?? null : null, before: a[f.name], after: b[f.name] }));
  if (f.type === "number" || f.type === "integer") {
    const jumps = diff.filter(([, x, y]) => { const a = x[f.name], b = y[f.name]; return a && b && a * b > 0 && Math.abs(Math.log(b / a)) > Math.log(3) && Math.abs(b - a) > 5; });
    if (jumps.length && (jumps.length >= 3 || jumps.length >= 0.1 * pairs.length)) { add("jump", jumps.length >= 0.2 * pairs.length ? "fail" : "warn", cause, `Changed more than 3 times over on ${jumps.length} of ${pairs.length} records`, rows(jumps)); return; }
    const gone = f.type === "number" ? diff.filter(([, a, b]) => a[f.name] > 0 && b[f.name] <= 0) : [], positive = () => past.every((h) => (h.data[e.name] || []).every((r) => typeof r[f.name] !== "number" || r[f.name] > 0));
    if (gone.length >= 3 && gone.length >= 0.2 * pairs.length && positive()) { add("jump", "fail", cause, `Fell to zero on ${gone.length} of ${pairs.length} records`, rows(gone)); return; }
  }
  if ((strict || past.length >= 3) && pairs.length >= 4 && share > 0.5 && share > usualChange(e, f, past) + 0.35) add("values", strict ? "fail" : "warn", cause, `Changed on ${diff.length} of ${pairs.length} records`, rows(diff));
}

function usualChange(e, f, past) {
  const last = past.slice(-8), shares = [];
  for (let i = 1; i < last.length; i++) {
    const a = last[i - 1].data[e.name] || [], b = last[i].data[e.name] || [];
    if (e.kind === "list" && !(keyed(e, a) && keyed(e, b))) continue;
    const x = byKey(e, a), y = byKey(e, b), both = [...x.keys()].filter((k) => y.has(k));
    if (both.length) shares.push(both.filter((k) => changed(f.type, x.get(k)[f.name], y.get(k)[f.name])).length / both.length);
  }
  return shares.length ? median(shares) : 0;
}

export const verdict = (found) => (found.some((f) => f.level === "fail") ? "fail" : found.some((f) => f.level === "warn") ? "warn" : "ok");
