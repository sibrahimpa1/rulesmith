// Port of analyze/selectors.py, analyze/heuristic.py, analyze/mapping.py and the build_* half of analyze/generator.py:
// what is on a page, which selectors could find it, and which of them really do.
import { IGNORED, RSID, classes, get, ownText, read, rsid, tag, textOf, walk } from "./dom.js";
import { applyTransforms, classify, coerce, family, fold, median, mostCommon, norm, round, strip, transformsFor, typeFit } from "./values.js";

export const TEST = ["data-testid", "data-test", "data-qa", "data-cy", "data-test-id"];
export const SEMANTIC = ["itemprop", "data-field", "name", "data-component", "data-role"];
const HASH_CLASS = /^(css|sc|jsx|emotion|styled|tw|svelte)-[\w-]+$|^[A-Za-z]+_[A-Za-z]+__[A-Za-z0-9_-]{5}$|^_(?=[\w-]*\d)[\w-]{4,}$|^[a-z]{1,3}[0-9][a-z0-9]{3,}$|^(?=[a-zA-Z0-9]*\d)(?=[a-zA-Z0-9]*[a-zA-Z])[a-zA-Z0-9]{8,}$/;
const GENERATED_ID = /^(?:[a-z]+[-_])?\d{3,}$|^:r\w+:$|^[a-f0-9-]{12,}$|^(ember|react|vue|ng)\d+/;
const STATE_CLASS = /(^|-|_)(active|selected|open|disabled|hidden|visible|is-|has-|out|on|off)($|-|_)|--/;

const stable = (e) => classes(e).filter((c) => !HASH_CLASS.test(c) && !STATE_CLASS.test(c) && c.length < 40);
const css = (v) => `"${v.replaceAll("\\", "\\\\").replaceAll('"', '\\"')}"`;
const quote = (v) => (!v.includes('"') ? `"${v}"` : !v.includes("'") ? `'${v}'` : `concat(${v.split('"').map((p) => `"${p}"`).join(", '\"', ")})`);
const data = (v) => /\d/.test(v) || v.length > 40; // attribute values that carry data make bad locators
const xp = (path, node) => { const r = node.ownerDocument.evaluate(path, node, null, 7, null); return Array.from({ length: r.snapshotLength }, (_, i) => r.snapshotItem(i)); };
const uniq = (list) => { const seen = new Set(); return list.filter((c) => !seen.has(c.key) && seen.add(c.key)); };
export function* ancestors(e) { for (let p = e.parentElement; p; p = p.parentElement) yield p; }

// ---- selector candidates -------------------------------------------------------------------------

export const locate = (s) => (s.css ? `css=${s.css}` : `xpath=${s.xpath}`) + (s.attr === "text" ? "" : ` @${s.attr}`);
function cand(where, attr, weight, strategy) {
  return { sel: { ...where, attr, stability: round(weight, 2), strategy }, weight, score: 0, key: `${where.css || where.xpath}|${attr}` };
}

export function elementCandidates(el, scope, attr = "text", label = null, header = null) {
  if (el === scope) return [cand({ xpath: "." }, attr, 1, "self")];
  const t = tag(el), out = [], add = (where, w, how) => out.push(cand(where, attr, w, how));
  for (const a of TEST) { const v = get(el, a); if (v && !data(v)) add({ css: `[${a}=${css(v)}]` }, 1, "testid"); }
  for (const a of SEMANTIC) { const v = get(el, a); if (v && !data(v)) add({ css: `${t}[${a}=${css(v)}]` }, 0.95, a); }
  if (header) {
    const [cell, row, head] = header;
    add({ xpath: `./${cell}[count(${row}/${head}[normalize-space(.)=${quote(label || "")}]/preceding-sibling::${head}) + 1]` }, 0.9, "header");
  } else if (label) {
    const lab = quote(label), any = scope ? ".//" : "//";
    if (t === "dd") add({ xpath: `${any}dt[normalize-space(.)=${lab}]/following-sibling::dd[1]` }, 0.9, "label");
    else if (t === "td") add({ xpath: `${any}tr[th[normalize-space(.)=${lab}]]/td[1]` }, 0.9, "label");
    else if (get(el, "id")) add({ xpath: `${any}*[@id=//label[normalize-space(.)=${lab}]/@for]` }, 0.9, "label");
    add({ xpath: `${any}*[normalize-space(text())=${lab}]/following-sibling::*[1]` }, 0.85, "label");
    add({ xpath: `${any}*[starts-with(normalize-space(text()), ${lab})]/*[1]` }, 0.8, "label");
  }
  const aria = get(el, "aria-label"), role = get(el, "role"), id = get(el, "id");
  if (aria && !data(aria)) add({ css: `${t}[aria-label=${css(aria)}]` }, 0.85, "aria");
  if (role && role !== "presentation" && role !== "none") add({ css: `[role=${css(role)}]` }, 0.6, "role");
  if (id && !GENERATED_ID.test(id)) add({ css: /^[A-Za-z][\w-]*$/.test(id) ? `#${id}` : `[id=${css(id)}]` }, 0.85, "id");
  if (!["text", "html", "own_text"].includes(attr) && get(el, attr) !== null && !attr.startsWith("data-rs")) add({ css: `${t}[${attr}]` }, 0.6, "attr-presence");
  for (const { name: a, value: v } of el.attributes) {
    if (a.startsWith("data-") && a !== RSID && !TEST.includes(a) && !SEMANTIC.includes(a) && !/\d/.test(a)) add({ css: `[${a}]` }, v ? 0.7 : 0.88, "data-attr");
  }
  const cls = stable(el), parent = el.parentElement;
  for (const c of cls.slice(0, 3)) { add({ css: `${t}.${c}` }, 0.75, "class"); add({ css: `.${c}` }, 0.72, "class"); }
  if (parent && parent !== scope && !cls.length) for (const c of stable(parent).slice(0, 2)) add({ css: `.${c} > ${t}` }, 0.7, "class-chain");
  if (["h1", "h2", "h3", "h4", "a", "img", "time", "input", "del", "s", "small", "dd", "td", "p"].includes(t)) add({ css: t }, 0.55, "tag");
  add({ xpath: structural(el, scope) }, 0.4, "structural");
  return uniq(out);
}

function structural(el, scope) {
  const steps = [];
  for (let cur = el; cur && cur !== scope && tag(cur) !== "html"; cur = cur.parentElement) {
    const parent = cur.parentElement;
    if (!parent) { steps.push(tag(cur)); break; }
    const same = [...parent.children].filter((c) => tag(c) === tag(cur));
    steps.push(same.length > 1 ? `${tag(cur)}[${same.indexOf(cur) + 1}]` : tag(cur));
  }
  const path = steps.reverse().join("/");
  return scope ? `./${path}` : path.startsWith("html") ? `/${path}` : `/html/${path}`;
}

const ranked = (list) => list.sort((a, b) => b.score - a.score || a.key.length - b.key.length);

/** Keep the candidates that select exactly the wanted element; targets are [record, element] pairs. */
export function verifyField(doc, cands, targets) {
  const present = targets.filter((t) => t[1]), out = [];
  if (!present.length) return [];
  for (const c of cands) {
    let hits = 0, wrong = 0;
    for (const [scope, target] of present) {
      const els = doc.select(c.sel, scope);
      if (els.length && rsid(els[0]) === rsid(target)) hits += els.length === 1 || c.sel.xpath ? 1 : 0.85;
    }
    for (const [scope, target] of targets) if (!target && scope && doc.select(c.sel, scope).length) wrong++;
    const recall = hits / present.length;
    if (recall < 0.8 || (c.weight <= 0.55 && recall < 1)) continue;
    c.score = round(recall * c.weight * (1 - wrong / Math.max(1, targets.length)), 4);
    if (c.score > 0) out.push(c);
  }
  return ranked(out);
}

function containerCandidates(items) {
  const first = items[0], t = tag(first), out = [], add = (where, w, how) => out.push(cand(where, "text", w, how));
  const shared = (a) => { const v = get(first, a); return v && items.every((i) => get(i, a) === v) ? v : null; };
  for (const a of TEST) { const v = shared(a); if (v) add({ css: `[${a}=${css(v)}]` }, 1, "testid"); }
  for (const a of [...SEMANTIC, "itemtype"]) { const v = shared(a); if (v) add({ css: `${t}[${a}=${css(v)}]` }, 0.95, a); }
  const role = get(first, "role"), rest = items.slice(1).map((i) => new Set(stable(i)));
  for (const c of [...new Set(stable(first))].filter((x) => rest.every((s) => s.has(x))).sort()) {
    add({ css: `${t}.${c}` }, 0.8, "class");
    if (role) add({ css: `[role=${css(role)}].${c}` }, 0.82, "role+class");
  }
  const parent = first.parentElement;
  if (parent) {
    const anchors = [], p = tag(parent), id = get(parent, "id");
    for (const a of TEST) if (get(parent, a)) anchors.push([`[${a}=${css(get(parent, a))}]`, 0.92]);
    if (get(parent, "aria-label")) anchors.push([`${p}[aria-label=${css(get(parent, "aria-label"))}]`, 0.85]);
    if (id && !GENERATED_ID.test(id)) anchors.push([`#${id}`, 0.82]);
    for (const c of stable(parent).slice(0, 2)) anchors.push([`${p}.${c}`, 0.75]);
    if (get(parent, "role")) anchors.push([`[role=${css(get(parent, "role"))}]`, 0.7]);
    for (const [a, w] of anchors) {
      add({ css: `${a} > ${t}` }, w, "parent-anchor");
      if (role) add({ css: `${a} > ${t}[role=${css(role)}]` }, w, "parent-anchor");
    }
    if (role) add({ css: `[role=${css(role)}]` }, 0.55, "role");
    const chain = [t];
    for (let anc = parent, depth = 0; depth < 3 && anc && tag(anc) !== "html" && tag(anc) !== "body"; depth++, anc = anc.parentElement) {
      const a = anchor(anc);
      if (a && anc !== parent) add({ css: `${a[0]} > ${chain.join(" > ")}` }, a[1] - 0.05, "ancestor-anchor");
      chain.unshift(tag(anc));
    }
  }
  const at = structural(parent, null), cls = classes(first);
  add({ xpath: cls.length ? `${at}/${t}[contains(concat(' ', normalize-space(@class), ' '), ' ${cls[0]} ')]` : `${at}/${t}` }, 0.4, "structural");
  return uniq(out);
}

function anchor(el) {
  for (const a of TEST) if (get(el, a)) return [`[${a}=${css(get(el, a))}]`, 0.92];
  const id = get(el, "id"), aria = get(el, "aria-label"), cls = stable(el);
  if (id && !GENERATED_ID.test(id) && /^[A-Za-z][\w-]*$/.test(id)) return [`#${id}`, 0.85];
  if (aria && !data(aria)) return [`${tag(el)}[aria-label=${css(aria)}]`, 0.85];
  return cls.length ? [`${tag(el)}.${cls[0]}`, 0.8] : null;
}

/** The best candidate first, then fallbacks that find the element another way. */
function diverse(cands, n = 3) {
  if (!cands.length) return [];
  const out = [cands[0]], strong = cands.slice(1).filter((c) => c.score >= 0.6 * cands[0].score), rest = cands.slice(1).filter((c) => !strong.includes(c));
  for (const c of strong) if (out.length < n && !out.some((o) => o.sel.strategy === c.sel.strategy)) out.push(c);
  for (const c of [...strong, ...rest]) if (out.length < n && !out.includes(c)) out.push(c);
  return out.map((c) => c.sel);
}

export const fieldTargets = (region, slot, kind) => (kind === "list" ? region.items.map((x, i) => [x, slot.elements[i]]).slice(0, slot.elements.length) : [[null, slot.elements[0]]]);

export function buildField(doc, region, slot, f, kind) {
  const targets = fieldTargets(region, slot, kind);
  const cands = uniq(targets.filter((t) => t[1]).slice(0, 3).flatMap(([scope, el]) => elementCandidates(el, scope, slot.source, slot.label, slot.header)));
  const scored = verifyField(doc, cands, targets);
  if (!scored.length) return null;
  return { name: f.name, type: f.type, description: f.description, selectors: diverse(scored), transforms: transformsFor(f.type, present(slot)), required: f.required, multiple: false };
}

export function buildContainer(doc, items) {
  const want = new Set(items.map(rsid)), out = [];
  for (const c of containerCandidates(items)) {
    const got = new Set(doc.select(c.sel).map(rsid));
    if (!got.size) continue;
    const both = [...want].filter((i) => got.has(i)).length, precision = both / got.size, recall = both / want.size;
    if (precision < 0.98 || recall < 0.9) continue;
    c.score = round(((2 * precision * recall) / (precision + recall)) * c.weight, 4);
    out.push(c);
  }
  return out.length ? { selectors: diverse(ranked(out)) } : null;
}

export function buildPagination(doc, page, maxPages) {
  const el = page.next[0];
  if (!el) return null;
  const cands = elementCandidates(el, null);
  const texts = [];
  (function go(n) { for (const c of n.childNodes) { if (c.nodeType === 3) texts.push(c.data); else if (c.nodeType === 1) go(c); } })(el);
  const text = strip(texts.join(" "));
  if (text) cands.push(cand({ xpath: `//${tag(el)}[normalize-space(.)=${quote(text)}]` }, "text", 0.8, "text"));
  if (get(el, "rel") === "next") cands.unshift(cand({ css: `${tag(el)}[rel=next]` }, "text", 0.95, "rel"));
  const scored = verifyField(doc, cands, [[null, el]]);
  return scored.length ? { type: "next_button", next: diverse(scored), start: 1, max_pages: maxPages } : null;
}

// ---- regions and slots ---------------------------------------------------------------------------

const STOP = new Set("the of a an at in on for and to by per is with vs last period".split(" "));
const NOISE = new Set("card item tile wrapper container inner box block section row col cell grid list component wrap content body main text data js el ui product".split(" "));
const VALUE_ATTRS = ["href", "src", "value", "datetime", "content", "title", "alt", "aria-label"];
const HEADING = ["title", "name", "heading"];
const TAG_HINTS = { h1: HEADING, h2: HEADING, h3: HEADING, h4: ["title", "name"], time: ["date", "time"], address: ["address"], del: ["old"], s: ["old"], img: ["image", "photo"] };
const ATTR_HINTS = { href: ["url", "link"], src: ["image", "src"], datetime: ["date"], alt: ["name"] };
const SYNONYMS = {
  name: ["title", "product name", "full name", "heading"], full_name: ["name", "contact name", "profile name"], price: ["cost", "amount", "current price", "sale price"],
  url: ["link", "href", "details"], rating: ["stars", "rated", "score"], review_count: ["reviews", "review count", "ratings count", "count"],
  in_stock: ["stock", "availability", "available", "inventory"], sku: ["product id", "item number", "code", "article number"], category: ["department", "type", "collection"],
  email: ["mail", "e-mail"], phone: ["tel", "telephone", "mobile"], company: ["organization", "account", "employer"], job_title: ["title", "position", "role", "profile title"],
  owner: ["assigned to", "rep", "account owner"], stage: ["status", "pipeline stage", "deal stage"], deal_value: ["value", "amount", "deal amount", "deal size"],
  created_at: ["created", "created on", "date added"], lead_score: ["score", "lead score"], order_id: ["order", "order number", "id"], customer: ["client", "buyer"],
  total: ["amount", "sum", "order total"], items: ["qty", "quantity", "item count"], status: ["state"], date: ["created", "placed"], revenue: ["sales", "gmv", "income"],
  orders: ["order count", "number of orders"], conversion_rate: ["conversion", "cr"], avg_order_value: ["aov", "average order value", "avg order value"],
  description: ["desc", "details", "summary", "about"], brand: ["manufacturer", "make", "vendor"], weight_kg: ["weight"], warranty_years: ["warranty", "guarantee"],
  subject: ["title", "summary"], outcome: ["result", "status"], type: ["kind", "channel"],
};

const singular = (t) => (t.length > 3 && t.endsWith("ies") ? `${t.slice(0, -3)}y` : t.length > 3 && t.endsWith("s") && !t.endsWith("ss") ? t.slice(0, -1) : t);
const tokens = (text) => new Set((text || "").replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase().split(/[^0-9a-zA-Z]+/).filter((p) => p.length > 1 && !STOP.has(p) && !/^\d+$/.test(p)).map(singular));
const minus = (a, b) => new Set([...a].filter((x) => !b.has(x)));
const classTokens = (e) => minus(new Set(stable(e).flatMap((c) => [...tokens(c)])), NOISE);
const alnum = (s) => /[0-9A-Za-zÀ-ž]/.test(s);
export const present = (slot) => slot.values.filter(Boolean);
const slotOf = (id, source, elements, values, t, more = {}) => ({ id, source, elements, values, tag: t, labels: new Map(), label: null, header: null, composite: false, ...more });
const label = (slot, toks, w) => { for (const t of toks) slot.labels.set(t, Math.max(slot.labels.get(t) || 0, w)); };

function sig(e) {
  const c = stable(e);
  return JSON.stringify([tag(e), c[0] || "", get(e, "role") || "", get(e, "data-component") || "", TEST.map((a) => get(e, a)).find(Boolean) || ""]);
}

function inChrome(e) {
  for (let c = e; c; c = c.parentElement) if (["nav", "header", "footer"].includes(tag(c)) || ["navigation", "banner", "contentinfo"].includes(get(c, "role"))) return true;
  return false;
}

/** Where an element sits inside its record: tag, class and position at every level. */
export function relpath(root, el, memo = new Map()) {
  if (el === root || !el.parentElement) return "";
  if (memo.has(el)) return memo.get(el);
  const s = sig(el), at = [...el.parentElement.children].filter((c) => sig(c) === s).indexOf(el);
  const path = `${relpath(root, el.parentElement, memo)}/${JSON.stringify([...JSON.parse(s).slice(0, 2), at])}`;
  memo.set(el, path);
  return path;
}

const valueAttrs = (e) => [...VALUE_ATTRS.filter((a) => get(e, a) !== null), ...[...e.attributes].map((a) => a.name).filter((a) => a.startsWith("data-") && a !== RSID && !TEST.includes(a) && a !== "data-component")];

function commonWords(values) {
  const all = values.filter(Boolean).map((v) => tokens(v.replace(/[\d.,$€£%()]+/g, " ")));
  if (all.length < 2) return [];
  const n = new Map();
  for (const s of all) for (const t of s) n.set(t, (n.get(t) || 0) + 1);
  return [...n].filter(([, c]) => c >= 0.8 * all.length).map(([t]) => t);
}

function findRepeated(doc) {
  const out = [];
  for (const parent of walk(doc.body || doc.root, true)) {
    const kids = [...parent.children].filter((c) => !IGNORED.has(tag(c)));
    if (kids.length < 3 || inChrome(parent)) continue;
    const groups = new Map();
    for (const k of kids) { const s = sig(k); if (!groups.has(s)) groups.set(s, []); groups.get(s).push(k); }
    for (const items of groups.values()) {
      if (items.length < 3 || median(items.map((i) => [...walk(i, true)].filter((e) => alnum(ownText(e))).length)) < 2) continue;
      out.push(repeated(items, out.length));
    }
  }
  return out.filter((r) => r.slots.length);
}

function headerInfo(first) {
  if (tag(first) === "tr") {
    const table = first.parentElement?.closest("table");
    if (!table) return null;
    const ths = xp(".//tr[th and not(td)][1]/th", table);
    if (ths.length >= 2 && [...first.children].some((c) => tag(c) === "td")) return [ths.map((t) => norm(textOf(t))), ["td", "ancestor::table[1]//tr[th and not(td)][1]", "th"]];
  }
  if (get(first, "role") === "row") {
    const grid = [...ancestors(first)].find((a) => ["grid", "table", "treegrid"].includes(get(a, "role")));
    if (!grid) return null;
    const hs = xp(".//*[@role='row'][*[@role='columnheader']][1]/*[@role='columnheader']", grid);
    if (hs.length) {
      const cell = [...first.children].some((c) => get(c, "role") === "gridcell") ? "gridcell" : "cell";
      return [hs.map((h) => norm(textOf(h))), [`*[@role="${cell}"]`, `ancestor::*[@role="${get(grid, "role")}"][1]//*[@role="row"][*[@role="columnheader"]][1]`, '*[@role="columnheader"]']];
    }
  }
  return null;
}

/** One slot per position that carries a value in at least half of the records. */
export function repeated(items, n) {
  const hdr = headerInfo(items[0]), columns = [], perItem = [], counts = new Map();
  for (const item of items) {
    const m = new Map(), memo = new Map();
    const cells = hdr ? [...item.children].filter((c) => ["td", "th"].includes(tag(c)) || ["gridcell", "cell"].includes(get(c, "role"))) : [];
    for (const el of walk(item, true)) {
      const path = relpath(item, el, memo);
      if (alnum(ownText(el)) && !["button", "option", "label"].includes(tag(el)) && !cells.some((c) => el.contains(c))) m.set(`text ${path}`, el);
      for (const a of valueAttrs(el)) m.set(`${a} ${path}`, el);
    }
    cells.forEach((c, i) => (columns[i] ??= []).push(c));
    perItem.push(m);
    for (const k of m.keys()) counts.set(k, (counts.get(k) || 0) + 1);
  }
  for (const col of columns) while (col.length < items.length) col.push(null);
  const min = Math.max(2, Math.trunc(0.5 * items.length + 0.5)), slots = [], own = classTokens(items[0]);
  for (const [key, count] of counts) {
    if (count < min) continue;
    const source = key.slice(0, key.indexOf(" ")), els = perItem.map((m) => m.get(key) || null);
    const vals = els.map((e) => (e ? read(e, source) : null)), some = vals.filter(Boolean), kinds = new Set(some).size;
    if (kinds <= 1 && (!["text", "href", "src", "value"].includes(source) || (source === "text" && some.length > 2))) continue; // a label, not a value
    const el0 = els.find(Boolean), s = slotOf(`r${n}.s${slots.length}`, source, els, vals, tag(el0));
    labelSlot(s, el0, items[0], own);
    s.composite = source === "text" && [...el0.querySelectorAll("*")].some((c) => alnum(ownText(c)));
    slots.push(s);
  }
  if (hdr) {
    const [names, triple] = hdr;
    columns.forEach((col, i) => {
      if (!names[i]) return;
      const s = slotOf(`r${n}.c${i}`, "text", col, col.map((c) => (c ? read(c) : null)), col[0] ? tag(col[0]) : "td", { label: names[i], header: triple });
      label(s, tokens(names[i]), 1);
      slots.push(s);
    });
  }
  return { id: `r${n}`, kind: hdr ? "table" : "repeated", items, slots };
}

function labelSlot(s, el, item, own) {
  if (el !== item) label(s, minus(classTokens(el), own), 1);
  for (const a of [...TEST, "itemprop", "name", "data-field", "id"]) { const v = get(el, a); if (v && !data(v)) label(s, minus(tokens(v), NOISE), 1); }
  for (const a of ["aria-label", "title"]) { const v = get(el, a); if (v && !data(v) && s.source !== a) label(s, tokens(v), 1); }
  if (s.source.startsWith("data-")) { const w = tokens(s.source.slice(5)), good = minus(w, NOISE); label(s, good.size ? good : w, 1); }
  label(s, ATTR_HINTS[s.source] || [], 1);
  if (["text", "aria-label", "title"].includes(s.source)) {
    label(s, TAG_HINTS[tag(el)] || [], 0.5);
    for (const { name: a, value: v } of el.attributes) if (a.startsWith("data-") && !v && a !== RSID) label(s, minus(tokens(a.slice(5)), NOISE), 0.9);
  }
  let cur = el.parentElement;
  if (s.source === "text" && cur && cur !== item && !norm(ownText(cur))) label(s, TAG_HINTS[tag(cur)] || [], 0.5);
  for (; cur && cur !== item && el !== item; cur = cur.parentElement) {
    label(s, minus(classTokens(cur), own), 0.6);
    for (const a of ["itemprop", ...TEST]) if (get(cur, a)) label(s, minus(tokens(get(cur, a)), NOISE), 0.6);
    const aria = get(cur, "aria-label");
    if (aria && !data(aria)) label(s, tokens(aria), 0.6);
  }
  const some = present(s), kinds = new Set(some.map((v) => v.toLowerCase()));
  if (kinds.size > 1 && kinds.size <= 5 && some.length >= 3) for (const v of kinds) label(s, tokens(v), 0.5);
  if (s.source !== "href") label(s, commonWords(some), 0.8);
}

const isLabel = (e) => ["dt", "th", "label"].includes(tag(e)) || stable(e).some((c) => [...tokens(c)].some((t) => ["label", "key", "caption", "term"].includes(t)));

function findPairs(doc, skip) {
  const slots = [], used = new Set(), root = doc.root, kids = (e, t) => [...e.children].filter((c) => tag(c) === t);
  const add = (text, el, source = "text") => {
    if (!el || used.has(el) || skip.has(el)) return;
    const name = strip(norm(text).replace(/:+$/, ""));
    if (!name || name.length > 40) return;
    const val = read(el, source);
    if (!val) return;
    used.add(el);
    const s = slotOf(`p${slots.length}`, source, [el], [val], tag(el), { label: name });
    label(s, tokens(name), 1);
    label(s, classTokens(el), 0.5);
    slots.push(s);
  };
  for (const dt of root.querySelectorAll("dt")) { let dd = dt.nextElementSibling; while (dd && tag(dd) !== "dd") dd = dd.nextElementSibling; add(textOf(dt), dd); }
  for (const tr of root.querySelectorAll("tr")) { const th = kids(tr, "th"), td = kids(tr, "td"); if (th.length === 1 && td.length === 1) add(textOf(th[0]), td[0]); }
  for (const lab of root.querySelectorAll("label")) {
    const id = get(lab, "for"), el = id ? [...root.querySelectorAll("[id]")].find((e) => get(e, "id") === id) : null;
    if (el) add(textOf(lab), el, ["input", "select", "textarea"].includes(tag(el)) ? "value" : "text");
  }
  for (const el of walk(root, true)) {
    if (inChrome(el)) continue;
    const text = ownText(el);
    if (text.endsWith(":") && el.children.length) { add(text, el.children[0]); continue; }
    if (["dt", "th", "label", "dd", "td"].includes(tag(el)) || !alnum(text) || el.children.length) continue;
    const next = el.nextElementSibling, parent = el.parentElement;
    if (!next || !parent || parent.children.length < 2 || parent.children.length > 4 || parent.children[0] !== el) continue;
    if (nextNode(el)?.nodeType === 8) continue; // lxml sees the comment as the next sibling
    if (text.length <= 30 && text.split(/\s+/).length <= 4 && (/\d/.test(norm(textOf(next))) || isLabel(el)) && !/\d{2,}/.test(text)) add(text, next);
  }
  return { id: "pairs", kind: "pairs", items: [root], slots };
}

function nextNode(el) { let n = el.nextSibling; while (n && n.nodeType === 3) n = n.nextSibling; return n; }

function findPageSlots(doc, skip) {
  const slots = [], none = new Set();
  const add = (source, el, value) => { const s = slotOf(`g${slots.length}`, source, [el], [value], tag(el)); labelSlot(s, el, doc.root, none); slots.push(s); };
  for (const el of walk(doc.body || doc.root, true)) {
    if (skip.has(el) || inChrome(el) || ["button", "option", "label", "script"].includes(tag(el))) continue;
    if (alnum(ownText(el)) && (get(el, "itemprop") || ["h1", "h2", "h3"].includes(tag(el)) || classTokens(el).size || get(el, "id"))) add("text", el, read(el));
    for (const a of ["content", "value", "datetime"]) if (get(el, a) && (get(el, "itemprop") || ["input", "meta", "time"].includes(tag(el)))) add(a, el, get(el, a));
  }
  return { id: "page", kind: "page", items: [doc.root], slots };
}

const NEXT = /^\s*(next|next page|go to next page|›|»|>|→|weiter|sljedeća)\s*$/i;
const nextControls = (doc) => [...doc.root.querySelectorAll("a, button")].filter((e) => NEXT.test(norm(textOf(e))) || NEXT.test(get(e, "aria-label") || get(e, "title") || "") || get(e, "rel") === "next" || /(^|[\s_-])next($|[\s_-])/.test(get(e, "class") || ""));

function pairRow(item) {
  if (item.querySelector("dt") || (item.querySelector("th") && item.querySelector("td"))) return true;
  return item.children.length === 2 && isLabel(item.children[0]);
}

const pages = new WeakMap();
export function analyze(doc) {
  if (pages.has(doc)) return pages.get(doc);
  const regions = findRepeated(doc), skip = new Set();
  for (const r of regions) if ((r.items.length >= 5 || r.kind === "table") && !r.items.every(pairRow)) for (const i of r.items) for (const e of walk(i)) skip.add(e);
  const pairs = findPairs(doc, skip), page = findPageSlots(doc, skip);
  const out = { regions: [...regions, ...(pairs.slots.length ? [pairs] : []), page], next: nextControls(doc) };
  pages.set(doc, out);
  return out;
}

// ---- which slot is which field -------------------------------------------------------------------

function nameScore(f, slot) {
  let best = 0;
  const strong = Math.max(1, [...slot.labels.values()].filter((w) => w >= 0.9).length), own = fold(slot.label || "");
  for (const p of [f.name, ...(f.synonyms || []), ...(SYNONYMS[f.name] || [])]) {
    const ft = tokens(p);
    if (!ft.size) continue;
    let overlap = 0;
    for (const t of ft) overlap += slot.labels.get(t) || 0;
    best = Math.max(best, 0.7 * (overlap / ft.size) + 0.3 * Math.min(1, overlap / strong));
    const lt = tokens(own);
    if (own && (own === p.toLowerCase().replaceAll("_", " ") || (lt.size === ft.size && [...lt].every((t) => ft.has(t))))) best = Math.max(best, 1.15);
  }
  return best;
}

function profileScore(slot, profile) {
  if (!profile) return 0;
  const old = new Set((profile.samples || []).filter((v) => v !== null).map(fold)), now = new Set(present(slot).map(fold));
  const overlap = old.size && now.size ? [...old].filter((v) => now.has(v)).length / Math.max(1, Math.min(old.size, now.size)) : 0;
  const top = mostCommon(present(slot).map(classify)) || "empty";
  return 0.7 * overlap + 0.3 * (family(top) === family(profile.shape) ? 1 : 0);
}

export function slotScore(f, slot, profile) {
  const ns = nameScore(f, slot), ts = typeFit(f.type, present(slot));
  let score = 0.65 * ns + 0.35 * ts;
  if (profile) score = Math.max(score, 0.5 * profileScore(slot, profile) + 0.3 * ts + 0.2 * ns);
  if (slot.composite) score *= 0.85;
  score *= 0.6 + 0.4 * (present(slot).length / Math.max(1, slot.values.length));
  if ((f.type === "number" || f.type === "integer") && ts < 0.3) score *= 0.3;
  if (f.type === "url" && slot.source !== "href" && ts < 0.5) score *= 0.3;
  return score;
}

/** Total score of the best one-to-one match between fields and slots. */
export function matchScore(fields, slots, profiles) {
  const scored = [];
  for (const f of fields) for (const s of slots) { const sc = slotScore(f, s, profiles[f.name]); if (sc >= 0.42) scored.push([sc, f.name, s.id]); }
  scored.sort((a, b) => b[0] - a[0]);
  const chosen = new Map(), used = new Set();
  for (const [sc, f, s] of scored) if (!chosen.has(f) && !used.has(s)) { chosen.set(f, sc); used.add(s); }
  return fields.reduce((n, f) => n + (chosen.get(f.name) || 0), 0);
}

export const converts = (raw, steps, type, url) => { try { return coerce(applyTransforms(raw, steps, url), type); } catch { return null; } };
