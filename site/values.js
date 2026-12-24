// Port of rules/transforms.py: value transforms, type coercion and value shapes, with Python's rounding and text forms.
import { findDate } from "./dates.js";

export const strip = (s) => s.replace(/^\s+|\s+$/g, "");
export const norm = (v) => strip(String(v).replace(/\u00a0/g, " ").replace(/\s+/g, " "));
export const fold = (v) => norm(v).toLowerCase();

/** round() as Python does it: to the nearest, and exact halves to the even digit. */
export function round(x, n = 0) {
  if (!Number.isFinite(x)) return x;
  const neg = x < 0, a = Math.abs(x);
  if (a >= 1e21) return x;
  const [int, frac = ""] = a.toFixed(Math.min(100, n + 60)).split(".");
  const rest = frac.slice(n);
  let digits = BigInt(int + frac.slice(0, n));
  if (rest[0] > "5" || (rest[0] === "5" && /[1-9]/.test(rest.slice(1))) || (rest[0] === "5" && digits % 2n === 1n)) digits += 1n;
  const s = digits.toString().padStart(n + 1, "0");
  const out = Number(n ? `${s.slice(0, -n)}.${s.slice(-n)}` : s);
  return neg ? -out : out;
}

export function median(list) {
  const s = [...list].sort((a, b) => a - b), m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

/** str() of an extracted value: numbers of type "number" are floats, so 12 is "12.0". */
export function str(v, type) {
  if (v === null || v === undefined) return "None";
  if (typeof v === "boolean") return v ? "True" : "False";
  if (typeof v === "number" && type === "number" && Number.isInteger(v)) return `${v}.0`;
  return String(v);
}

export class TransformError extends Error {}
const repr = (v) => (typeof v !== "string" ? String(v) : v.includes("'") && !v.includes('"') ? `"${v}"` : `'${v.replaceAll("'", "\\'")}'`);

const NUM = /((?<![0-9A-Za-z.,)%])-(?:[A-Z]{0,3}[$€£¥]\s?)?)?(\d{1,3}(?:[ \u00a0\u202f\u2009'’]\d{3})+(?!\d)(?:[.,]\d+)?|\d[\d.,]*\d|\d|(?<![0-9A-Za-z.,])\.\d+)/;
const CREDIT = /^(?:\(\s*(?:[$€£¥]\s*[\d., ]+|[\d., ]+[$€£¥])\s*\)|[$€£¥]\s*\([\d., ]+\))$/;

/** The first number in a text. `whole` reads "1.299" as thousands, for counts. */
export function parseNumber(text, decimal = "auto", whole = false) {
  text = text.replace(/\u2212/g, "-");
  const m = NUM.exec(text);
  if (!m) throw new TransformError(`no number in ${repr(text)}`);
  let raw = m[2].replace(/[\s'’]/g, "");
  const count = (c) => raw.split(c).length - 1;
  if (decimal === "auto") {
    const dot = raw.lastIndexOf("."), comma = raw.lastIndexOf(",");
    if (dot >= 0 && comma >= 0) decimal = dot > comma ? "." : ",";
    else if (comma >= 0) decimal = count(",") > 1 || (raw.length - comma - 1 === 3 && raw[0] !== "0") ? "." : ",";
    else decimal = count(".") > 1 || (whole && /^[1-9]\d{0,2}\.\d{3}$/.test(raw)) ? "," : ".";
  }
  raw = decimal === "." ? raw.replaceAll(",", "") : raw.replaceAll(".", "").replaceAll(",", ".");
  const v = Number(raw);
  if (raw === "" || Number.isNaN(v)) throw new TransformError(`bad number ${repr(text)}`);
  return v && (m[1] || CREDIT.test(norm(text))) ? -v : v;
}

/** A text without a month is not a date. */
export function parseDate(text, dayfirst = false) {
  const d = findDate(text, dayfirst && !/(?<!\d)\d{4}-\d{1,2}-\d{1,2}(?!\d)/.test(text));
  if (!d) throw new TransformError(`bad date ${repr(text)}`);
  return d;
}

/** "1.299 €" alone could be either. Next to "48,50 €" it is a thousand and something. */
function commaDecimals(values) {
  const some = (re) => values.some((v) => re.test(v));
  return some(/\d,\d{1,2}(?![\d.,])/) && !some(/\d\.\d{1,2}(?![\d.,])/) && values.some((v) => !v.includes(",") && /\d\.\d{3}(?!\d)/.test(v));
}

/** One 13/02/2026 settles how the whole column is written. Dots mean day first unless a value says otherwise. */
function dayFirst(values) {
  if (values.some((v) => /^\d{1,2}\s+[A-Za-z]/.test(norm(v)))) return true;
  const found = values.map((v) => /(?<!\d)(\d{1,2})([./-])(\d{1,2})\2\d{2,4}(?!\d)/.exec(v)).filter(Boolean);
  if (found.some((m) => Number(m[1]) > 12)) return true;
  return found.some((m) => m[2] === ".") && !found.some((m) => Number(m[3]) > 12);
}

/** urljoin(): unlike URL(), it keeps spaces and does not add an empty fragment. */
export function join(base, value) {
  if (/^[a-z][a-z0-9+.-]*:/i.test(value) || !base) return value;
  if (!value) return base;
  if (/\s/.test(value)) return base.replace(/[^/]*$/, "") + value;
  try { return new URL(value, base).href.replace(/#$/, ""); } catch { return value; }
}

export function applyTransforms(value, steps, base) {
  for (const t of steps) {
    if ((value === null || value === undefined) && t.op !== "default") return null;
    switch (t.op) {
      case "strip": value = norm(value); break;
      case "regex": { const m = new RegExp(t.pattern).exec(String(value)); value = m ? (m.length > 1 ? m[t.group ?? 1] ?? null : m[0]) : null; break; }
      case "replace": value = String(value).replaceAll(t.old, t.new ?? ""); break;
      case "parse_number": value = parseNumber(String(value), t.decimal || "auto"); break;
      case "parse_int": value = round(parseNumber(String(value), "auto", true)); break;
      case "parse_bool": {
        const v = fold(value), yes = (t.true_values || TRUE).map((x) => x.toLowerCase());
        value = t.match === "contains" ? yes.some((x) => v.includes(x)) : yes.includes(v);
        break;
      }
      case "parse_date": value = parseDate(String(value), t.dayfirst); break;
      case "absolute_url": value = join(base, String(value)); break;
      case "strip_prefix": { const s = strip(String(value)); value = s.toLowerCase().startsWith(t.prefix.toLowerCase()) ? strip(s.slice(t.prefix.length)) : s; break; }
      case "lowercase": value = String(value).toLowerCase(); break;
      case "default": value = value === null || value === undefined || value === "" ? t.value : value; break;
    }
  }
  return value;
}

export const TRUE = ["yes", "true", "in stock", "available", "active"];
const EMAIL = /^[\w.+-]+@[\w-]+(\.[\w-]+)+$/;

export function coerce(v, type) {
  if (v === null || v === undefined) return null;
  if (type === "string") return norm(v);
  if (type === "integer" || type === "number") {
    if (typeof v === "boolean") throw new TransformError(`bool is not ${type === "integer" ? "an integer" : "a number"}`);
    const f = typeof v === "number" ? v : parseNumber(String(v));
    if (type === "number") return f;
    if (Math.abs(f - round(f)) > 1e-9) throw new TransformError(`${repr(v)} is not an integer`);
    return round(f);
  }
  if (type === "boolean") {
    if (typeof v === "boolean") return v;
    const s = strip(String(v)).toLowerCase();
    if (["true", "yes", "1"].includes(s)) return true;
    if (["false", "no", "0"].includes(s)) return false;
    throw new TransformError(`${repr(v)} is not a boolean`);
  }
  if (type === "date") return /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : parseDate(String(v));
  if (type === "url") {
    const s = strip(String(v));
    if (!s || s.includes(" ")) throw new TransformError(`${repr(v)} is not a url`);
    return s;
  }
  if (type === "email") {
    let s = norm(v);
    if (s.toLowerCase().startsWith("mailto:")) s = s.slice(7);
    if (!EMAIL.test(s)) throw new TransformError(`${repr(v)} is not an email`);
    return s;
  }
  return v;
}

const HINT = /(\d{4}-\d{2}-\d{2})|(\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\b)|(\d{1,2}[./]\d{1,2}[./]\d{2,4})/i;

export function classify(value) {
  const v = norm(value);
  if (!v) return "empty";
  if (EMAIL.test(v.replace(/^mailto:/, ""))) return "email";
  if (/^(https?:\/\/|\/|\.\.?\/|[\w-]+\.html)/.test(v) || v.includes("?id=")) return "url";
  if (/^-?[\d.,]+\s*%$/.test(v)) return "percent";
  if (/^(?:-?[$€£¥]\s*-?[\d.,]+|-?[\d.,]+\s*(?:[$€£¥]|EUR|USD|GBP|KM))$/.test(v)) return "currency";
  if (/^(?:[-+]?\d{1,3}(,\d{3})+|[-+]?\d+)$/.test(v)) return "integer";
  if (/^[-+]?\d+[.,]\d+$/.test(v)) return "decimal";
  if (HINT.test(v) && v.length <= 24) { try { parseDate(v); return "date"; } catch { /* only looks like one */ } }
  return /\d/.test(v) && v.length <= 40 ? "text_with_number" : "text";
}

const FAMILY = { text_with_number: "text", integer: "number", decimal: "number", currency: "number", percent: "number" };
export const family = (shape) => FAMILY[shape] || shape || "";

/** The most common item; the first one seen wins a tie. */
export function mostCommon(list) {
  const n = new Map();
  for (const x of list) n.set(x, (n.get(x) || 0) + 1);
  let best;
  for (const [k, c] of n) if (best === undefined || c > n.get(best)) best = k;
  return best;
}

export function transformsFor(type, values) {
  const some = values.filter((v) => norm(v));
  if (type === "number") return [{ op: "parse_number", decimal: commaDecimals(values) ? "," : "auto" }];
  if (type === "integer") return [{ op: "parse_int" }];
  if (type === "date") return [{ op: "parse_date", dayfirst: dayFirst(values) }];
  if (type === "url") return [{ op: "strip" }, { op: "absolute_url" }];
  if (type === "email") return [{ op: "strip" }, { op: "strip_prefix", prefix: "mailto:" }];
  if (type === "boolean") {
    const all = [...new Set(some.map(fold))].sort();
    let yes = all.filter((d) => TRUE.includes(d));
    if (!yes.length && all.length === 2) yes = all.slice(0, 1);
    return [{ op: "parse_bool", true_values: yes.length ? yes : TRUE, match: "exact" }];
  }
  return [{ op: "strip" }];
}

export function typeFit(type, values) {
  const vals = values.filter((v) => norm(v));
  if (!vals.length) return 0;
  if (type === "boolean") {
    const d = new Set(vals.map(fold));
    return d.size <= 2 && vals.length > 1 && [...d].every((x) => x.length < 24) ? 0.9 : 0.1;
  }
  let ok = 0;
  for (const v of vals) {
    const s = classify(v);
    if (type === "string") ok += ["text", "text_with_number", "email", "date"].includes(s) ? 1 : 0.4;
    else if (type === "number" || type === "integer") {
      if (["currency", "percent", "decimal", "integer"].includes(s)) ok += type === "integer" && (s === "currency" || s === "decimal") ? 0.6 : 1;
      else if (s === "text_with_number") ok += 0.7;
    } else ok += s === type ? 1 : 0;
  }
  return ok / vals.length;
}
