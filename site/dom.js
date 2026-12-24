// Port of dom.py. Captured pages are parsed into inert documents: no scripts run, nothing is fetched, nothing is shown.
// CSS becomes the same XPath cssselect writes, so a selector means the same thing here and in the Python engine.
import { norm, strip } from "./values.js";

export const RSID = "data-rs-id";
export const IGNORED = new Set(["script", "style", "noscript", "template", "svg", "path", "head", "meta", "link"]);
export const tag = (e) => e.localName;
export const get = (e, a) => e.getAttribute(a);
export const rsid = (e) => e.getAttribute(RSID);
export const classes = (e) => (get(e, "class") || "").split(/\s+/).filter(Boolean);

export class Doc {
  constructor(document, url = "") { this.document = document; this.url = url; this.root = document.documentElement; }
  static parse(html, url) {
    const d = new DOMParser().parseFromString(html, "text/html");
    for (const icon of [...d.querySelectorAll("svg")]) icon.replaceWith(plain(d, icon)); // one namespace, as in lxml
    return new Doc(d, url);
  }
  get body() { return this.root.querySelector("body"); }

  xpath(path, scope) {
    if (unbound(path) !== path) return [];
    try {
      const r = this.document.evaluate(cased(path), scope || this.root, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
      const out = [];
      for (let i = 0; i < r.snapshotLength; i++) if (r.snapshotItem(i).nodeType === 1) out.push(r.snapshotItem(i));
      return out;
    } catch { return []; } // not a set of elements, or a function that does not exist
  }

  select(sel, scope) {
    if (sel.css) { const x = cssPath(sel.css); return x ? this.xpath(x, scope) : []; }
    const p = sel.xpath || "";
    return this.xpath(scope && p.startsWith("/") ? `.${p}` : p, scope);
  }

  selectAny(sels, scope) {
    for (let i = 0; i < sels.length; i++) { const found = this.select(sels[i], scope); if (found.length) return [i, found]; }
    return [null, []];
  }
}

/** What lxml would find. $variables have no value here, and Chromium crashes when it evaluates one, so none may
 * reach it. Names in a parsed page are lower case, and unlike lxml the browser would match "DIV" to them. */
const literal = /("[^"]*"|'[^']*')/;
const unbound = (path) => path.split(literal).map((s, i) => (i % 2 ? s : s.replace(/\$\s*[\w.:-]+/g, "1"))).join("");
const cased = (path) => path.split(literal).map((s, i) => (i % 2 ? s : s.replace(/[\w.-]*[A-Z][\w.-]*/g, "no-such-name"))).join("");

function plain(d, node) {
  const e = d.createElement(node.localName);
  for (const a of node.attributes) try { e.setAttribute(a.name, a.value); } catch { /* a name the DOM cannot set */ }
  for (const c of node.childNodes) e.append(c.nodeType === 1 ? plain(d, c) : c.cloneNode());
  return e;
}

/** Elements under `node`, itself included, in document order; `seen` leaves out scripts, icons and the like. */
export const walk = (node, seen = false) => { const all = [node, ...node.querySelectorAll("*")]; return seen ? all.filter((e) => !IGNORED.has(e.localName)) : all; };

/** Direct text of a node, one entry per stretch between child nodes. */
export function runs(node) {
  const out = [""];
  for (const c of node.childNodes) { if (c.nodeType === 3) out[out.length - 1] += c.data; else out.push(""); }
  return out;
}

const joined = (parts) => parts.map(strip).filter(Boolean).join(" ");
export const ownText = (node) => joined(runs(node));

export function textOf(node) {
  const parts = [];
  (function go(n) {
    let cur = "";
    for (const c of n.childNodes) {
      if (c.nodeType === 3) { cur += c.data; continue; }
      parts.push(cur); cur = "";
      if (c.nodeType === 1 && !IGNORED.has(c.localName)) go(c);
    }
    parts.push(cur);
  })(node);
  return joined(parts);
}

export function read(el, attr = "text") {
  if (attr === "text") return norm(textOf(el));
  if (attr === "html") return el.outerHTML;
  if (attr === "own_text") return norm(ownText(el));
  const v = get(el, attr);
  return v === null ? null : norm(v);
}

// ---- CSS to XPath ------------------------------------------------------------------------------

const ESC = String.raw`\\[0-9a-f]{1,6}(?:\r\n|[ \n\r\t\f])?|\\[^\n\r\f0-9a-f]`, NON = String.raw`[^\0-\x7f]`;
const CH = `(?:[_a-z0-9-]|${ESC}|${NON})`;
const LEX = [
  ["S", /[ \t\r\n\f]+/iy], ["IDENT", new RegExp(`-?(?:[_a-z]|${ESC}|${NON})${CH}*`, "iy")], ["HASH", new RegExp(`#${CH}+`, "iy")],
  ["STRING", /"(?:[^\n\r\f\\"]|\\(?:\r\n|[\s\S]))*"|'(?:[^\n\r\f\\']|\\(?:\r\n|[\s\S]))*'/iy], ["NUMBER", /[+-]?(?:[0-9]*\.[0-9]+|[0-9]+)/iy],
];
const unesc = (s) => s.replace(/\\([0-9a-f]{1,6})(?:\r\n|[ \n\r\t\f])?/gi, (_, h) => { const c = parseInt(h, 16); return c && c <= 0x10ffff && (c < 0xd800 || c > 0xdfff) ? String.fromCodePoint(c) : "\ufffd"; }).replace(/\\(.)/g, "$1");

export class SelectorError extends Error {} // cannot be read at all
class Unsupported extends Error {} // reads fine, but selects nothing here

function tokenize(s) {
  const out = [];
  let pos = 0;
  next: while (pos < s.length) {
    for (const [type, re] of LEX) {
      re.lastIndex = pos;
      const m = re.exec(s);
      if (!m) continue;
      pos = re.lastIndex;
      out.push({ type, value: type === "S" ? " " : type === "HASH" ? unesc(m[0].slice(1)) : type === "STRING" ? unesc(m[0].slice(1, -1).replace(/\\(?:\r\n|[\n\r\f])/g, "")) : type === "IDENT" ? unesc(m[0]) : m[0] });
      continue next;
    }
    if (s[pos] === '"' || s[pos] === "'") throw new SelectorError("unclosed string");
    if (s.startsWith("/*", pos)) { const end = s.indexOf("*/", pos + 2); pos = end < 0 ? s.length : end + 2; continue; }
    out.push({ type: "DELIM", value: s[pos++] });
  }
  out.push({ type: "EOF", value: null });
  return out;
}

const lit = (s) => {
  if (!s.includes("'")) return `'${s}'`;
  if (!s.includes('"')) return `"${s}"`;
  return `concat(${s.split(/('+)/).filter(Boolean).map((p) => (p.includes("'") ? `"${p}"` : `'${p}'`)).join(",")})`;
};
const safe = (n) => /^[a-zA-Z_][a-zA-Z0-9_.-]*$/.test(n);

class Path {
  constructor(element = "*") { this.path = ""; this.element = element; this.cond = ""; }
  toString() { return `${this.path}${this.element}${this.cond ? `[${this.cond}]` : ""}`; }
  and(c) { this.cond = this.cond ? `(${this.cond}) and (${c})` : c; return this; }
  nameTest() { if (this.element !== "*") { this.and(`self::${this.element}`); this.element = "*"; } }
  join(by, o) { this.path = `${this}${by}${o.path}`; this.element = o.element; this.cond = o.cond; return this; }
}

const COMBINE = {
  " ": (l, r) => (r.element === "*" && !r.cond && !r.path ? l.join("/descendant-or-self::*/", r) : l.join("/descendant::", r)),
  ">": (l, r) => l.join("/", r),
  "+": (l, r) => { const x = l.join("/following-sibling::", r); x.nameTest(); return x.and("position() = 1"); },
  "~": (l, r) => l.join("/following-sibling::", r),
};
const BACK = { " ": "ancestor::*", ">": "parent::*", "+": "preceding-sibling::*[1]", "~": "preceding-sibling::*" };

class Parser {
  constructor(css) { this.t = tokenize(css); this.i = 0; }
  peek() { return this.t[this.i]; }
  next() { const t = this.t[this.i]; if (t.type !== "EOF") this.i++; return t; }
  is(...v) { const t = this.peek(); return t.type === "DELIM" && v.includes(t.value); }
  ws() { while (this.peek().type === "S") this.i++; }
  want(v) { if (!this.is(v)) throw new SelectorError(`expected ${v}`); this.next(); }
  ident() { const t = this.next(); if (t.type !== "IDENT") throw new SelectorError("expected a name"); return t.value; }

  /** Everything is read to the end first, so a syntax error wins over something merely unsupported. */
  group() {
    const out = [];
    this.ws();
    for (;;) { out.push(this.selector()); if (!this.is(",")) break; this.next(); this.ws(); }
    if (this.peek().type !== "EOF") throw new SelectorError("unexpected text");
    return out;
  }

  selector(stop = [","]) {
    let left = this.simple();
    for (;;) {
      this.ws();
      if (this.peek().type === "EOF" || this.is(...stop)) return left;
      if (left.pseudo) throw new SelectorError("a pseudo-element must come last");
      let by = " ";
      if (this.is("+", ">", "~")) { by = this.next().value; this.ws(); }
      const right = this.simple();
      left = { by, left, right, pseudo: right.pseudo };
    }
  }

  simple() {
    this.ws();
    const from = this.i, s = { element: null, parts: [], pseudo: null };
    if (this.peek().type === "IDENT") s.element = this.next().value; else if (this.is("*")) this.next();
    if (this.is("|")) { this.next(); if (s.element !== null) s.parts.push({ no: "namespaces" }); if (this.is("*")) this.next(); else s.element = this.ident(); }
    for (;;) {
      const t = this.peek();
      if (t.type === "S" || t.type === "EOF" || this.is(",", "+", ">", "~", ")")) break;
      if (s.pseudo) throw new SelectorError("a pseudo-element must come last");
      if (t.type === "HASH") s.parts.push({ id: this.next().value });
      else if (this.is(".")) { this.next(); s.parts.push({ cls: this.ident() }); }
      else if (this.is("[")) { this.next(); s.parts.push(this.attrib()); }
      else if (this.is(":")) { this.next(); this.pseudo(s); }
      else throw new SelectorError("expected a selector");
    }
    if (this.i === from) throw new SelectorError("expected a selector");
    return s;
  }

  attrib() {
    this.ws();
    const name = this.ident();
    this.ws();
    if (this.is("]")) { this.next(); return { attr: name, op: "" }; }
    let op = "=";
    if (this.is("^", "$", "*", "~", "|", "!")) op = `${this.next().value}=`;
    this.want("=");
    this.ws();
    const v = this.next();
    if (v.type !== "IDENT" && v.type !== "STRING") throw new SelectorError("expected a value");
    this.ws();
    let flag = "";
    if (this.peek().type === "IDENT") { flag = this.next().value.toLowerCase(); if (flag !== "i" && flag !== "s") throw new SelectorError("expected ]"); this.ws(); }
    this.want("]");
    return { attr: name, op, value: v.value, flag };
  }

  pseudo(s) {
    if (this.is(":")) { this.next(); s.pseudo = this.ident(); if (this.is("(")) { this.next(); this.args(); } return; }
    const name = this.ident(), low = name.toLowerCase();
    if (["first-line", "first-letter", "before", "after"].includes(low)) { s.pseudo = name; return; }
    if (!this.is("(")) { s.parts.push({ is: name }); return; }
    this.next();
    this.ws();
    if (low === "not") { const arg = this.selector([")", ","]); this.want(")"); if (arg.pseudo) throw new SelectorError("no pseudo-elements in :not()"); s.parts.push({ not: arg }); return; }
    if (low === "has") {
      const list = [];
      do {
        this.ws();
        let by = " ";
        if (this.is("+", ">", "~")) { by = this.next().value; this.ws(); }
        const sel = this.selector([",", ")"]);
        if (sel.pseudo) throw new SelectorError("no pseudo-elements in :has()");
        list.push({ by, sel });
      } while (this.is(",") && this.next());
      this.want(")");
      s.parts.push({ has: list });
      return;
    }
    if (["is", "where", "matches"].includes(low)) {
      const list = [];
      do { this.ws(); const x = this.simple(); if (x.pseudo) throw new SelectorError("no pseudo-elements here"); list.push(x); this.ws(); } while (this.is(",") && this.next());
      this.want(")");
      s.parts.push({ any: list });
      return;
    }
    s.parts.push({ fn: name, args: this.args() });
  }

  args() {
    const out = [];
    for (;;) {
      this.ws();
      const t = this.next();
      if (["IDENT", "STRING", "NUMBER"].includes(t.type) || (t.type === "DELIM" && "+-".includes(t.value))) out.push(t);
      else if (t.type === "DELIM" && t.value === ")") return out;
      else throw new SelectorError("expected an argument");
    }
  }
}

function series(args) {
  if (args.some((a) => a.type === "STRING")) throw new Unsupported();
  const s = args.map((a) => a.value).join("").trim().toLowerCase();
  if (s === "odd") return [2, 1];
  if (s === "even") return [2, 0];
  const m = /^(?:([+-]?\d*)n([+-]?\d+)?|([+-]?\d+))$/.exec(s);
  if (!m) throw new Unsupported();
  if (m[3] !== undefined) return [0, Number(m[3])];
  return [m[1] === "" || m[1] === "+" ? 1 : m[1] === "-" ? -1 : Number(m[1]), Number(m[2] || 0)];
}

function nth(x, [a, b], last, ofType) {
  const k = b - 1, count = `count(${last ? "following" : "preceding"}-sibling::${ofType ? x.element : "*"})`;
  if (a === 1 && k <= 0) return x;
  if (a < 0 && k < 0) return x.and("0");
  if (a === 0) return x.and(`${count} = ${k}`);
  const out = [];
  if (a > 0) { if (k > 0) out.push(`${count} >= ${k}`); } else out.push(`${count} <= ${k}`);
  if (Math.abs(a) !== 1) {
    const n = Math.abs(a), off = ((-k % n) + n) % n;
    out.push(`${off ? `(${count} +${off})` : count} mod ${a} = 0`);
  }
  return out.length ? x.and(out.map((o) => (out.length > 1 ? `(${o})` : o)).join(" and ")) : x;
}

const before = (e) => `count(preceding-sibling::${e}) = 0`, after = (e) => `count(following-sibling::${e}) = 0`;
const typed = (x) => { if (x.element === "*") throw new Unsupported(); return x.element; };
const CONTROL = "self::input or self::button or self::select or self::textarea";
const OFF = "(ancestor::fieldset[@disabled] and not(count(ancestor::legend | ancestor::fieldset[@disabled]/legend[1]) < count(ancestor::legend) + count(ancestor::fieldset[@disabled]/legend[1])))";
const PSEUDO = {
  root: () => "not(parent::*)", scope: (x) => { x.nameTest(); return "position() = 1"; },
  "first-child": () => before("*"), "last-child": () => after("*"), "only-child": () => `${before("*")} and ${after("*")}`,
  "first-of-type": (x) => before(typed(x)), "last-of-type": (x) => after(typed(x)), "only-of-type": (x) => `${before(typed(x))} and ${after(typed(x))}`,
  empty: () => "not(*) and not(string-length())",
  link: () => "@href and (name(.) = 'a' or name(.) = 'link' or name(.) = 'area')",
  checked: () => "(@selected and name(.) = 'option') or (@checked and (name(.) = 'input' or name(.) = 'command')and (@type = 'checkbox' or @type = 'radio'))",
  disabled: () => `(@disabled and (self::fieldset or self::optgroup or self::option or ${CONTROL})) or ((${CONTROL}) and ${OFF}) or (self::option and ancestor::optgroup[@disabled])`,
  enabled: () => `((self::fieldset or self::optgroup) and not(@disabled)) or ((${CONTROL}) and not(@disabled) and not(${OFF})) or (self::option and not(@disabled or ancestor::optgroup[@disabled]))`,
  visited: () => "0", hover: () => "0", active: () => "0", focus: () => "0", target: () => "0",
};

function attribute(x, { attr, op, value, flag }) {
  const n = attr.toLowerCase();
  let name = safe(n) ? `@${n}` : `attribute::*[name() = ${lit(n)}]`;
  if (op === "") return x.and(name);
  if (flag === "i" && value) { name = `translate(${name}, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')`; value = value.toLowerCase(); }
  const v = lit(value);
  if (op === "=") return x.and(`${name} = ${v}`);
  if (op === "!=") return x.and(value ? `not(${name}) or ${name} != ${v}` : `${name} != ${v}`);
  if (op === "|=") return x.and(`${name} and (${name} = ${v} or starts-with(${name}, ${lit(`${value}-`)}))`);
  if (!value || (op === "~=" && /\s/.test(value))) return x.and("0");
  if (op === "~=") return x.and(`${name} and contains(concat(' ', normalize-space(${name}), ' '), ${lit(` ${value} `)})`);
  if (op === "^=") return x.and(`${name} and starts-with(${name}, ${v})`);
  if (op === "$=") return x.and(`${name} and substring(${name}, string-length(${name})-${value.length - 1}) = ${v}`);
  return x.and(`${name} and contains(${name}, ${v})`);
}

function build(s) {
  if (s.by) return COMBINE[s.by](build(s.left), build(s.right));
  const x = new Path(s.element ? s.element.toLowerCase() : "*");
  if (x.element !== "*" && !safe(x.element)) { x.and(`name() = ${lit(x.element)}`); x.element = "*"; }
  for (const p of s.parts) {
    if (p.no) throw new Unsupported();
    if ("id" in p) x.and(`@id = ${lit(p.id)}`);
    else if ("cls" in p) attribute(x, { attr: "class", op: "~=", value: p.cls });
    else if ("attr" in p) attribute(x, p);
    else if (p.not) { const c = holds(p.not); x.and(c === null ? "0" : `not(${c})`); }
    else if (p.has) x.and(p.has.map(({ by, sel }) => { const r = build(sel); return by === " " ? `descendant::${r}` : by === ">" ? `./${r}` : by === "~" ? `following-sibling::${r}` : adjacent(r); }).map((c, _, l) => (l.length > 1 ? `(${c})` : c)).join(" or "));
    else if (p.any) {
      const list = p.any.map((y) => { const c = build(y); c.nameTest(); return c.cond; });
      if (list.every(Boolean)) x.and(list.map((c) => (list.length > 1 ? `(${c})` : c)).join(" or "));
    } else if (p.is) { const f = PSEUDO[p.is]; if (!f) throw new Unsupported(); x.and(f(x)); }
    else if (p.fn === "contains") { if (p.args.length !== 1 || !["STRING", "IDENT"].includes(p.args[0].type)) throw new Unsupported(); x.and(`contains(., ${lit(p.args[0].value)})`); }
    else if (p.fn === "lang") { if (p.args.length !== 1 || !["STRING", "IDENT"].includes(p.args[0].type)) throw new Unsupported(); x.and(`ancestor-or-self::*[@lang][1][starts-with(concat(translate(@lang, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), '-'), ${lit(`${p.args[0].value.toLowerCase()}-`)})]`); }
    else if (/^nth-(last-)?(child|of-type)$/.test(p.fn)) { const ofType = p.fn.endsWith("of-type"); if (ofType) typed(x); nth(x, series(p.args), p.fn.includes("last"), ofType); }
    else throw new Unsupported();
  }
  return x;
}

function adjacent(r) {
  if (r.path) r.path = `self::${r.path}`; else r.element = `self::${r.element}`;
  return `following-sibling::*[1]/${r}`;
}

/** A condition that is true for the elements a selector matches, or null when that is every element. */
function holds(s) {
  if (s.by) {
    const l = holds(s.left), r = holds(s.right);
    const axis = l === null ? BACK[s.by] : `${BACK[s.by]}[${l}]`;
    return r === null ? axis : `${r} and ${axis}`;
  }
  const x = build(s);
  x.nameTest();
  return x.cond || null;
}

const cache = new Map();

/** The XPath for a CSS selector, "" when it can never select an element. Throws when it is not a selector. */
export function cssPath(css) {
  if (!cache.has(css)) {
    const list = new Parser(css).group();
    let path = "";
    try { path = list.map((s) => { const x = build(s); if (s.pseudo && !["text", "attr"].includes(s.pseudo)) throw new Unsupported(); return s.pseudo ? null : `descendant-or-self::${x}`; }).filter(Boolean).join(" | "); } catch (e) { if (!(e instanceof Unsupported)) throw e; }
    cache.set(css, path);
  }
  return cache.get(css);
}

/** Can this selector be read at all? */
export function valid({ css, xpath }) {
  try {
    if (css) { cssPath(css); return true; }
    document.createExpression(unbound(xpath), null);
    return true;
  } catch { return false; }
}
