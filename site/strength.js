// Port of strength.py: change a captured page the way front-end releases change pages, and see which selectors still
// read the right value.
import { SEMANTIC, TEST, ancestors } from "./analyze.js";
import { Doc, IGNORED, RSID, classes, get, rsid, runs, tag } from "./dom.js";
import { extractField } from "./engine.js";
import { round, strip } from "./values.js";

const rot = (x, n) => (x << n) | (x >>> (32 - n));
const hashes = new Map();

/** First 32 bits of SHA-1, the same draw the Python side uses to decide what gets renamed. */
export function draw(text, seed) {
  const key = `${seed}:${text}`;
  if (hashes.has(key)) return hashes.get(key);
  const b = new TextEncoder().encode(key), size = ((b.length + 72) >> 6) << 4, w = new Int32Array(size);
  b.forEach((v, i) => { w[i >> 2] |= v << (24 - (i % 4) * 8); });
  w[b.length >> 2] |= 0x80 << (24 - (b.length % 4) * 8);
  w[size - 1] = b.length * 8;
  let h = [0x67452301, 0xefcdab89 | 0, 0x98badcfe | 0, 0x10325476, 0xc3d2e1f0 | 0];
  for (let o = 0; o < size; o += 16) {
    const x = Array.from(w.subarray(o, o + 16));
    for (let i = 16; i < 80; i++) x[i] = rot(x[i - 3] ^ x[i - 8] ^ x[i - 14] ^ x[i - 16], 1);
    let [a, c, d, e, f] = h;
    for (let i = 0; i < 80; i++) {
      const [g, k] = i < 20 ? [(c & d) | (~c & e), 0x5a827999] : i < 40 ? [c ^ d ^ e, 0x6ed9eba1] : i < 60 ? [(c & d) | (c & e) | (d & e), 0x8f1bbcdc] : [c ^ d ^ e, 0xca62c1d6];
      const t = (rot(a, 5) + g + f + k + x[i]) | 0;
      f = e; e = d; d = rot(c, 30); c = a; a = t;
    }
    h = [h[0] + a, h[1] + c, h[2] + d, h[3] + e, h[4] + f].map((v) => v | 0);
  }
  hashes.set(key, h[0] >>> 0);
  return h[0] >>> 0;
}

const elements = (doc) => { const top = doc.body || doc.root; return [top, ...top.querySelectorAll("*")]; };
const content = (doc) => elements(doc).filter((e) => !IGNORED.has(tag(e)) && tag(e) !== "body");
const half = (v, seed) => seed === 0 || draw(v, seed) % 2 === 1;

function renameClasses(doc, seed) {
  for (const e of elements(doc)) if (get(e, "class")) e.setAttribute("class", classes(e).map((c) => (half(c, seed) ? `x${draw(c, seed).toString(16).padStart(8, "0")}` : c)).join(" "));
}
function renameTestIds(doc, seed) {
  for (const e of elements(doc)) for (const a of TEST) { const v = get(e, a); if (v && half(v, seed)) e.setAttribute(a, `t-${draw(v, 7) % 9973}`); }
}
function renameIds(doc, seed) {
  for (const e of elements(doc)) { const v = get(e, "id"); if (v) e.setAttribute("id", `i-${draw(v, seed) % 99991}`); }
}
function renameData(doc, seed) {
  for (const e of elements(doc)) {
    for (const a of SEMANTIC) { const v = get(e, a); if (v && half(v, seed)) e.setAttribute(a, `${v}-${draw(v, 5) % 97}`); }
    for (const { name: a } of [...e.attributes]) if (a.startsWith("data-") && a !== RSID && !TEST.includes(a) && !SEMANTIC.includes(a) && !get(e, a)) { e.removeAttribute(a); e.setAttribute(`${a}-${draw(a, 5) % 97}`, ""); }
  }
}
function dropAria(doc) {
  for (const e of elements(doc)) { const v = get(e, "aria-label"); if (v && !/\d/.test(v)) e.setAttribute("aria-label", `All ${v.toLowerCase()}`); }
}
function addWrappers(doc, seed) {
  for (const e of content(doc)) {
    if (!e.parentElement || ["tr", "td", "th", "tbody", "thead", "li", "dt", "dd", "option"].includes(tag(e))) continue;
    if ([...e.childNodes].some((c) => c.nodeType !== 3) || draw(get(e, RSID) || "", seed) % 2 === 0) continue;
    const box = doc.document.createElement("div");
    e.replaceWith(box);
    box.append(e);
  }
}
function addSiblings(doc, seed, items) {
  items.forEach((item, i) => {
    if ((i + seed) % 2) return;
    const badge = doc.document.createElement("span");
    badge.setAttribute("class", "promo");
    badge.textContent = "New";
    item.insertBefore(badge, [...item.childNodes].find((c) => c.nodeType !== 3) || null); // after the leading text
  });
}
const SWAP = { span: "div", h2: "h3", h3: "h4", p: "div", strong: "b", article: "div", section: "div" };
function swapTags(doc) {
  for (const e of content(doc)) {
    if (!SWAP[tag(e)]) continue;
    const other = doc.document.createElement(SWAP[tag(e)]);
    for (const a of e.attributes) other.setAttribute(a.name, a.value);
    other.append(...e.childNodes);
    e.replaceWith(other);
  }
}
function reorder(doc, _seed, items) {
  const rows = new Set(items);
  for (const i of items) {
    for (const t of ancestors(i)) if (tag(t) === "table") for (const r of t.querySelectorAll("tr")) rows.add(r);
    if (get(i, "role") === "row" && i.parentElement) for (const r of i.parentElement.children) if (get(r, "role") === "row") rows.add(r);
  }
  for (const r of rows) {
    const kids = [...r.childNodes].filter((c) => c.nodeType !== 3);
    if (kids.length < 2) continue;
    const move = [kids[0]]; // a node travels with the text that follows it
    while (move.at(-1).nextSibling?.nodeType === 3) move.push(move.at(-1).nextSibling);
    r.append(...move);
  }
}
function rewordLabels(doc) {
  for (const e of content(doc)) {
    if (!["dt", "th", "label"].includes(tag(e)) && get(e, "role") !== "columnheader") continue;
    for (const t of [e, ...e.querySelectorAll("*")]) {
      const text = strip(runs(t)[0]);
      if (!text) continue;
      while (t.firstChild?.nodeType === 3) t.firstChild.remove();
      t.prepend(`${text} info`);
      break;
    }
  }
}

const CHANGES = [
  ["classes", "Classes renamed", 3, renameClasses, [0, 1, 2]], ["test_ids", "Test ids renamed", 2, renameTestIds, [0, 1]],
  ["wrappers", "Wrappers added", 2, addWrappers, [0, 1]], ["siblings", "Badge added", 2, addSiblings, [0, 1], true],
  ["order", "Order changed", 1.5, reorder, [0], true], ["tags", "Tags swapped", 1.5, swapTags, [0]],
  ["data", "Data attributes renamed", 1.5, renameData, [0, 1]], ["aria", "Aria labels reworded", 1, dropAria, [0]],
  ["ids", "Ids renamed", 1, renameIds, [0]], ["labels", "Labels reworded", 1, rewordLabels, [0]],
].map(([id, label, weight, apply, seeds, scoped]) => ({ id, label, weight, apply, seeds, scoped }));

const MAX_ITEMS = 12;

export function variants(doc, itemIds) {
  const out = [], ids = itemIds.slice(0, MAX_ITEMS);
  for (const change of CHANGES) {
    for (const seed of change.seeds) {
      const d = new Doc(doc.document.cloneNode(true), doc.url);
      const find = () => { const all = new Map([d.root, ...d.root.querySelectorAll("*")].map((e) => [rsid(e), e])); return ids.filter((i) => i && all.has(i)).map((i) => all.get(i)); };
      change.apply(d, seed, change.scoped ? find() : undefined);
      out.push({ change, weight: change.weight / change.seeds.length, doc: d, scopes: itemIds.length ? find() : [null] });
    }
  }
  return out;
}

/** Per variant and record: 1 right, 0 nothing, -1 wrong. */
function outcomes(f, sel, truth, vs) {
  const probe = { ...f, selectors: [sel] };
  return vs.map((v) => v.scopes.slice(0, truth.length).map((scope, i) => { const got = extractField(v.doc, probe, scope).value; return got === null ? 0 : equal(got, truth[i]) ? 1 : -1; }));
}
const equal = (a, b) => a === (b ?? null) || (Array.isArray(a) && JSON.stringify(a) === JSON.stringify(b));

function tally(vs, each) {
  let right = 0, wrong = 0, total = 0;
  const ok = {}, bad = {};
  vs.forEach((v, n) => {
    const [share, miss] = each(v, n);
    right += v.weight * share; wrong += v.weight * miss; total += v.weight;
    ok[v.change.id] = (ok[v.change.id] || 0) + share / v.change.seeds.length;
    bad[v.change.id] = (bad[v.change.id] || 0) + miss / v.change.seeds.length;
  });
  return { strength: right / Math.max(total, 1e-9), wrong: wrong / Math.max(total, 1e-9), ok, bad };
}

/** The extractor takes the first selector that yields a value, so a wrong early hit hides a right later one. */
function chainStrength(chain, truth, vs) {
  const want = truth.filter((t) => (t ?? null) !== null).length;
  return tally(vs, (_, n) => {
    let r = 0, w = 0;
    for (let i = 0; i < truth.length; i++) {
      let hit = 0;
      for (const o of chain) if (o[n][i]) { hit = o[n][i]; break; }
      if (hit === 1 && (truth[i] ?? null) !== null) r++; else if (hit === -1) w++;
    }
    return [r / Math.max(1, want), w / Math.max(1, truth.length)];
  });
}

function* orders(list, k, taken = []) {
  if (taken.length === k) { yield taken; return; }
  for (const x of list) if (!taken.includes(x)) yield* orders(list, k, [...taken, x]);
}

/** The strongest ordered chain of up to three selectors, and the strength of each one alone. */
export function bestChain(f, pool, truth, vs) {
  const results = pool.map((s) => outcomes(f, s, truth, vs)), single = results.map((r) => chainStrength([r], truth, vs));
  const cost = (i) => 2 * single[i].wrong - single[i].strength;
  const top = pool.map((_, i) => i).sort((a, b) => cost(a) - cost(b)).slice(0, 9);
  let best = null;
  for (let k = 1; k <= Math.min(3, top.length); k++) {
    for (const combo of orders(top, k)) {
      const st = chainStrength(combo.map((i) => results[i]), truth, vs);
      const key = [round(st.strength - 2 * st.wrong, 4), round(combo.reduce((n, i) => n + (pool[i].stability || 0.4), 0) / k, 3), -k];
      const by = best ? key.findIndex((v, i) => v !== best.key[i]) : 0;
      if (!best || (by >= 0 && key[by] > best.key[by])) best = { key, combo, st };
    }
  }
  return best ? { chain: best.combo.map((i) => pool[i]), strength: best.st, single } : { chain: [], strength: { strength: 0, wrong: 0, ok: {}, bad: {} }, single: [] };
}

export const fieldStrength = (f, truth, vs) => chainStrength(f.selectors.map((s) => outcomes(f, s, truth, vs)), truth, vs);

export function containerStrength(c, itemIds, vs) {
  const want = new Set(itemIds.slice(0, MAX_ITEMS).filter(Boolean)), all = new Set(itemIds.filter(Boolean));
  return tally(vs, (v) => {
    const got = new Set(v.doc.selectAny(c.selectors)[1].map(rsid));
    return [[...want].filter((i) => got.has(i)).length / Math.max(1, want.size), [...got].filter((i) => !all.has(i)).length / Math.max(1, got.size)];
  });
}

export const report = (s) => ({ strength: round(s.strength, 3), wrong: round(s.wrong, 3), changes: CHANGES.map((c) => ({ id: c.id, label: c.label, right: round(s.ok[c.id] || 0, 3), wrong: round(s.bad[c.id] || 0, 3) })) });
