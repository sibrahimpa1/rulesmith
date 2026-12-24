// Port of adapters/ and of the CSV writer in pages_api.py.
import { str } from "./values.js";

const FLOATS = new Set(["stability", "confidence", "coverage", "primary_rate", "true_ratio"]);
const dump = (x, indent) => JSON.stringify(x, (k, v) => (v === null ? undefined : FLOATS.has(k) && Number.isInteger(v) ? `\u0001${v}` : v), indent).replace(/"\\u0001(-?\d+)"/g, "$1.0"); // 1.0, not 1

const native = (rs) => dump(rs, 2);

function crawl4ai(rs) {
  const pick = (list, kind) => list.find((s) => s[kind]);
  const entity = (e) => {
    const n = (k) => e.fields.filter((f) => pick(f.selectors, k)).length, kinds = ["css", "xpath"].filter((k) => !e.container || pick(e.container.selectors, k)), kind = kinds.length > 1 && n("xpath") > n("css") ? "xpath" : kinds[0];
    const box = e.container && pick(e.container.selectors, kind), skipped = e.fields.filter((f) => !pick(f.selectors, kind)).map((f) => f.name);
    return {
      name: e.name, baseSelector: box ? box.css || box.xpath : "body",
      fields: e.fields.filter((f) => pick(f.selectors, kind)).map((f) => {
        const s = pick(f.selectors, kind), plain = s.attr === "text" || s.attr === "html";
        return { name: f.name, selector: s[kind], type: plain ? s.attr : "attribute", ...(plain ? {} : { attribute: s.attr }), ...(f.transforms.length ? { "x-rulesmith-transforms": f.transforms, "x-rulesmith-type": f.type } : {}) };
      }),
      "x-rulesmith-strategy": kind === "css" ? "JsonCssExtractionStrategy" : "JsonXPathExtractionStrategy", ...(skipped.length ? { "x-rulesmith-skipped": skipped } : {}),
    };
  };
  const pages = rs.pages.map((p) => ({ page: p.id, url: p.url ?? null, wait_for: p.wait_for.filter((w) => w.selector).map((w) => w.selector.css || w.selector.xpath), schemas: p.entities.map(entity) }));
  return JSON.stringify({ source: `${rs.app}/${rs.name} v${rs.version}`, pages }, null, 2).replace(/[\u007f-\uffff]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);
}

const literal = (s) => { const q = s.includes("'") && !s.includes('"') ? '"' : "'"; return q + s.replaceAll("\\", "\\\\").replaceAll(q, `\\${q}`).replaceAll("\n", "\\n").replaceAll("\u00a0", "\\xa0") + q; };

function scrapy(rs, template) {
  const base = `${rs.app}_${rs.name}`.replace(/[^0-9a-zA-Z]+/g, "_").replace(/^_+|_+$/g, "").toLowerCase().replace(/^(?=\d)|^$/, "site_");
  const parts = { source: literal(`${rs.app}/${rs.name} v${rs.version}`), rules: literal(dump(rs)), cls: `${base.split("_").map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join("")}Spider`, spider: base };
  return template.replace(/\{\{|\}\}|\{(\w+)\}/g, (m, k) => (k ? parts[k] : m[0]));
}

export const exporters = { native, crawl4ai, scrapy };

/** Spreadsheets run text that starts like a formula, so such text gets a leading apostrophe. */
const cell = (v) => (typeof v === "string" && (/^\s*[=+\-@]/.test(v) || /^[\t\r]/.test(v)) ? `'${v}` : v);
const quoted = (s) => (/[",\r\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s);

export function csv(records, types) {
  const cols = [...new Set(records.flatMap((r) => Object.keys(r)))];
  const line = (list) => `${list.map(quoted).join(",")}\r\n`;
  return line(cols.map(cell)) + records.map((r) => line(cols.map((c) => ((r[c] ?? null) === null ? "" : typeof r[c] === "string" ? cell(r[c]) : str(r[c], types[c]))))).join("");
}
