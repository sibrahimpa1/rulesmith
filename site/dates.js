// The date reader. The server reads dates with python-dateutil's fuzzy parser (Apache-2.0 / BSD-3-Clause, Gustavo
// Niemeyer and contributors), so this follows that parser step by step instead of inventing its own rules.

const table = (lines) => new Map(lines.flatMap((l, i) => l.split(" ").map((w) => [w, i])));
const JUMP = new Set([" ", ".", ",", ";", "-", "/", "'", "at", "on", "and", "ad", "m", "t", "of", "st", "nd", "rd", "th"]);
const WEEKDAY = table(["mon monday", "tue tuesday", "wed wednesday", "thu thursday", "fri friday", "sat saturday", "sun sunday"]);
const MONTH = table(["jan january", "feb february", "mar march", "apr april", "may", "jun june", "jul july", "aug august", "sep sept september", "oct october", "nov november", "dec december"]);
const HMS = table(["h hour hours", "m minute minutes", "s second seconds"]);
const AMPM = table(["am a", "pm p"]);

class Unreadable extends Error {}
const fail = () => { throw new Unreadable(); };
const some = (word) => (word === undefined ? fail() : word); // reading past the end makes the text unreadable
const get = (map, word) => map.get(some(word).toLowerCase());
const int = (s) => (/^\d+$/.test(some(s)) ? Number(s) : fail());
const digits = (s) => /^\d+$/.test(some(s));
const decimal = (s) => (/^(\d+\.?\d*|\.\d+)$/.test(some(s)) ? Number(s) : fail());
const daysIn = (y, m) => (m >= 1 && m <= 12 ? new Date(Date.UTC(2000 + (y % 400), m, 0)).getUTCDate() : fail());
const jumps = (t) => JUMP.has(t.toLowerCase());

/** Words, numbers and single other characters. */
export function tokens(text) {
  const out = [], chars = [...text.replaceAll("\0", "")];
  const word = (c) => /\p{L}/u.test(c), num = (c) => /\p{Nd}/u.test(c);
  let i = 0;
  while (i < chars.length) {
    let token = chars[i], state = word(token) ? "a" : num(token) ? "0" : "", letters = false;
    i += 1;
    if (!state) { out.push(/\s/.test(token) ? " " : token); continue; }
    for (; i < chars.length; i++) {
      const c = chars[i];
      if (state[0] === "a") letters = true;
      if (state === "a") { if (c === ".") state = "a."; else if (!word(c)) break; }
      else if (state === "0") { if (c === "." || (c === "," && token.length >= 2)) state = "0."; else if (!num(c)) break; }
      else if (state === "a.") { if (num(c) && token.endsWith(".")) state = "0."; else if (c !== "." && !word(c)) break; }
      else if (word(c) && token.endsWith(".")) state = "a.";
      else if (c !== "." && !num(c)) break;
      token += c;
    }
    const dots = token.split(".").length - 1;
    if (state.length === 2 && (letters || dots > 1 || /[.,]$/.test(token))) {
      const [first, ...rest] = token.split(/([.,])/);
      token = first;
      if (state === "0." && !token.includes(".")) token = token.replaceAll(",", ".");
      out.push(token, ...rest.filter(Boolean));
    } else out.push(state === "0." && !dots ? token.replaceAll(",", ".") : token);
  }
  return out;
}

/** The up to three numbers that could be year, month and day, and which of them are known for certain. */
class Parts {
  list = [];
  known = {};
  add(value, label) {
    if (typeof value === "string") { if (digits(value) && value.length > 2) label = label && label !== "y" ? fail() : "y"; value = int(value); }
    else if (value > 100) label = label && label !== "y" ? fail() : "y";
    if ("y" === label) this.century = true;
    this.list.push(Math.trunc(value));
    if (label) { if (label in this.known) fail(); this.known[label] = this.list.length - 1; }
  }
  couldBeDay(v) {
    const { y, m, d } = this.known;
    if (d !== undefined) return false;
    return v >= 1 && v <= (m === undefined ? 31 : daysIn(y === undefined ? 2000 : this.list[y], this.list[m]));
  }
  /** [year, month, day] */
  resolve(dayfirst) {
    const l = this.list, n = l.length, known = { ...this.known }, sure = Object.keys(known).length, at = known.m;
    if ((n === sure && n > 0) || (n === 3 && sure === 2)) {
      if (sure === 2 && n === 3) known[["y", "m", "d"].find((k) => !(k in known))] = [0, 1, 2].find((i) => !Object.values(known).includes(i));
      return ["y", "m", "d"].map((k) => l[known[k]]);
    }
    const [a, b, c] = l;
    if (n > 3) fail();
    if (n === 1 || (at !== undefined && n === 2)) {
      const other = at === undefined ? a : l.at(at - 1), month = at === undefined ? undefined : l[at];
      if (n === 1 && at !== undefined) return [undefined, month, undefined];
      return other > 31 ? [other, month, undefined] : [undefined, month, other];
    }
    if (n === 2) return a > 31 ? [a, b] : b > 31 ? [b, a] : dayfirst && b <= 12 ? [undefined, b, a] : [undefined, a, b];
    if (n < 3) return [];
    if (at === 0) return b > 31 ? [b, a, c] : [c, a, b];
    if (at === 1) return a > 31 ? [a, b, c] : [c, b, a];
    if (at === 2) return b > 31 ? [b, c, a] : [a, c, b];
    if (a > 31 || known.y === 0) return dayfirst && c <= 12 ? [a, c, b] : [a, b, c];
    return a > 12 || (dayfirst && b <= 12) ? [c, b, a] : [c, a, b];
  }
}

const shift = (hour, half) => (hour < 12 && half === 1 ? hour + 12 : hour === 12 && half === 0 ? 0 : hour);

function number(t, i, parts, out) {
  const s = t[i], v = decimal(s), size = s.length, next = t[i + 1], after = t[i + 2], end = t.length;
  const split = (x) => { out.minute = Math.trunc(x); out.second = x % 1 ? Math.trunc(60 * (x % 1)) : undefined; };
  const seconds = (x) => { const [whole, part] = x.split("."); if (part) int(part.slice(0, 6)); out.second = int(whole); };
  const unit = (x) => x !== undefined && HMS.has(x.toLowerCase());

  if (parts.list.length === 3 && (size === 2 || size === 4) && out.hour === undefined && (i + 1 >= end || (next !== ":" && !unit(next)))) {
    out.hour = int(s.slice(0, 2));
    if (size === 4) out.minute = int(s.slice(2));
  } else if (size === 6 || (size > 6 && s.indexOf(".") === 6)) {
    if (!parts.list.length && !s.includes(".")) for (const k of [0, 2, 4]) parts.add(s.slice(k, k + 2));
    else { out.hour = int(s.slice(0, 2)); out.minute = int(s.slice(2, 4)); seconds(s.slice(4)); }
  } else if (size === 8 || size === 12 || size === 14) {
    parts.add(s.slice(0, 4), "y"); parts.add(s.slice(4, 6)); parts.add(s.slice(6, 8));
    if (size > 8) { out.hour = int(s.slice(8, 10)); out.minute = int(s.slice(10, 12)); if (size > 12) out.second = int(s.slice(12)); }
  } else {
    const at = unit(next) ? i + 1 : next === " " && unit(after) ? i + 2 : i > 0 && unit(t[i - 1]) ? i - 1 : i > 1 && i === end - 1 && t[i - 1] === " " && unit(t[i - 2]) ? i - 2 : null;
    if (at !== null) {
      const kind = get(HMS, t[at]) + (at < i ? 1 : 0);
      if (kind === 0) { out.hour = Math.trunc(v); if (v % 1) out.minute = Math.trunc(60 * (v % 1)); } else if (kind === 1) split(v); else if (kind === 2) seconds(s);
      return Math.max(at, i);
    }
    if (i + 2 < end && next === ":") {
      out.hour = Math.trunc(v);
      split(decimal(after));
      if (i + 4 < end && t[i + 3] === ":") { seconds(t[i + 4]); return i + 4; }
      return i + 2;
    }
    if (next === "-" || next === "/" || next === ".") {
      parts.add(s);
      if (i + 2 >= end || jumps(after)) return i + 1;
      const add = (x) => { const m = get(MONTH, x); if (m === undefined) parts.add(x); else parts.add(m + 1, "m"); };
      add(after);
      if (t[i + 3] !== next) return i + 2;
      add(t[i + 4]);
      return i + 4;
    }
    if (i + 1 >= end || jumps(next)) {
      if (i + 2 < end && AMPM.has(after.toLowerCase())) { out.hour = shift(Math.trunc(v), get(AMPM, after)); return i + 2; }
      parts.add(v);
      return i + 1;
    }
    if (AMPM.has(next.toLowerCase()) && v < 24) { out.hour = shift(Math.trunc(v), get(AMPM, next)); return i + 1; }
    if (parts.couldBeDay(v)) parts.add(v);
  }
  return i;
}

function read(text, dayfirst) {
  const t = tokens(text), parts = new Parts(), out = {}, thisYear = new Date().getFullYear();
  const century = (y) => { if (y >= 100) return y; y += Math.floor(thisYear / 100) * 100; return y >= thisYear + 50 ? y - 100 : y < thisYear - 50 ? y + 100 : y; };
  for (let i = 0; i < t.length; i++) {
    const w = t[i], low = w.toLowerCase(), signed = t[i + 1] === "+" || t[i + 1] === "-";
    if (/^(nan|inf|infinity)$/.test(low)) fail();
    if (/^(\d+\.?\d*|\.\d+)$/.test(w)) i = number(t, i, parts, out);
    else if (WEEKDAY.has(low)) out.weekday = WEEKDAY.get(low);
    else if (MONTH.has(low)) {
      parts.add(MONTH.get(low) + 1, "m");
      const sep = t[i + 1];
      if (sep === "-" || sep === "/") {
        parts.add(some(t[i + 2]));
        if (t[i + 3] === sep) { parts.add(some(t[i + 4])); i += 2; }
        i += 2;
      } else if (i + 4 < t.length && sep === " " && t[i + 3] === " " && t[i + 2].toLowerCase() === "of") {
        if (digits(t[i + 4])) parts.add(String(century(int(t[i + 4]))), "y");
        i += 4;
      }
    } else if (AMPM.has(low)) {
      if (out.half === undefined && out.hour !== undefined && out.hour <= 12) { out.half = AMPM.get(low); out.hour = shift(out.hour, out.half); }
    } else if (out.hour !== undefined && out.zone === undefined && out.offset === undefined && w.length <= 5 && (/^[A-Z]*$/.test(w) || w === "z")) {
      const utc = /^(utc|gmt|z)$/i.test(w);
      out.zone = w;
      if (utc) out.offset = 0;
      if (signed) { t[i + 1] = t[i + 1] === "+" ? "-" : "+"; out.offset = undefined; if (utc) out.zone = undefined; }
    } else if (out.hour !== undefined && (w === "+" || w === "-")) {
      const hours = some(t[i + 1]);
      if (hours.length === 4) { int(hours.slice(0, 2)); int(hours.slice(2)); }
      else if (t[i + 2] === ":") { int(hours); int(t[i + 3]); i += 2; }
      else if (hours.length <= 2) int(hours);
      else fail();
      out.offset = 1;
      i += 1;
    }
  }
  let [year, month, day] = parts.resolve(dayfirst);
  if (year !== undefined && (year >= 100 || !parts.century)) year = century(year);
  if (![year, month, day, ...Object.values(out)].some((x) => x !== undefined)) fail();
  return { ...out, year, month, day };
}

/** The date in a text as YYYY-MM-DD, or null. What the text leaves out comes from today, as on the server. */
export function findDate(text, dayfirst = false) {
  let r;
  try { r = read(text, dayfirst); } catch (e) { if (e instanceof Unreadable) return null; throw e; }
  const now = new Date(), year = r.year ?? now.getFullYear(), month = r.month ?? now.getMonth() + 1;
  if (year < 1 || year > 9999 || month < 1 || month > 12 || r.hour > 23 || r.minute > 59 || r.second > 59) return null;
  const last = daysIn(year, month), day = r.day ?? Math.min(now.getDate(), last);
  if (day < 1 || day > last) return null;
  const date = new Date(Date.UTC(2000, month - 1, day));
  date.setUTCFullYear(year, month - 1, day);
  if (r.weekday !== undefined && !r.day) date.setUTCDate(day + ((r.weekday - ((date.getUTCDay() + 6) % 7) + 7) % 7));
  return `${String(date.getUTCFullYear()).padStart(4, "0")}-${date.toISOString().slice(-19, -14)}`;
}
