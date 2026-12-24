// The pieces every screen is made of: icons, badges, dials and charts.
import { ICONS } from "./icons.js";
import { h, pct } from "./core.js";

export const icon = (name) => h("svg", { class: "i", viewBox: "0 0 24 24", "aria-hidden": "true" }, ICONS[name].map(([t, a]) => h(t, a)));
export const chip = (name, text) => h("h2", { class: "chip" }, h("span", { class: "ico" }, icon(name)), text);
export const badge = (tone, ...text) => h("span", { class: `badge ${tone || ""}` }, ...text);

/** Status is always a pill with a dot, in words. */
const TONE = { ok: "good", warn: "good", fail: "bad", error: "bad" };
export const status = (r, text) => badge(r.accepted ? "warn" : TONE[r.status] || "", h("i", { class: "dot" }), text);

export const btn = (cls, name, text, props) => h("button", { type: "button", class: `btn ${cls}`, ...props }, name && icon(name), text);
export const iconBtn = (name, text, props) => h("button", { type: "button", class: "btn square", "aria-label": text, title: text, ...props }, icon(name));

export const head = (name, text, ...end) => h("div", { class: "card-head" }, chip(name, text), end.length ? h("div", { class: "end" }, ...end) : null);
export const card = (cls, ...kids) => h("section", { class: `card ${cls || ""}` }, ...kids);
export const empty = (name, text, ...kids) => h("div", { class: "card empty" }, h("span", { class: "tile" }, icon(name)), h("h2", null, text), kids.length ? h("div", { class: "row" }, ...kids) : null);
export const skeleton = (n = 3) => h("div", { class: "card skeleton", "aria-label": "Loading", role: "status" }, Array.from({ length: n }, () => h("i")));

export const kpi = (color, name, value, end, below) => h("div", { class: "card kpi" }, h("div", { class: "label" }, h("i", { class: "dot", style: { "--c": color } }), name), h("div", { class: "line" }, h("div", { class: "value" }, value), end), below);

/** A small dial with its number inside. */
export function ring(p, size = 38, name) {
  const r = size / 2 - 3, c = 2 * Math.PI * r, tone = p < 0.6 ? "low" : p < 0.8 ? "mid" : "";
  return h("span", { class: `ring ${tone}`, role: "img", "aria-label": `${name || "Strength"} ${pct(p)}`, style: { width: `${size}px`, height: `${size}px` } },
    h("svg", { viewBox: `0 0 ${size} ${size}` }, h("circle", { class: "back", cx: size / 2, cy: size / 2, r }), p > 0 && h("circle", { class: "fill", cx: size / 2, cy: size / 2, r, "stroke-dasharray": `${c * p} ${c}`, transform: `rotate(-90 ${size / 2} ${size / 2})` })),
    h("b", null, Math.round(p * 100)));
}

const curve = (pts) => pts.map(([x, y], i) => { if (!i) return `M${x} ${y}`; const [px, py] = pts[i - 1], m = (px + x) / 2; return `C${m} ${py} ${m} ${y} ${x} ${y}`; }).join("");
let ids = 0;

export function spark(values, w = 120, ht = 36) {
  const list = values.filter((v) => v !== null && v !== undefined);
  if (list.length < 2) return null;
  const lo = Math.min(...list), hi = Math.max(...list), id = `g${++ids}`;
  const pts = list.map((v, i) => [2 + (i * (w - 4)) / (list.length - 1), hi === lo ? ht / 2 : ht - 5 - ((v - lo) / (hi - lo)) * (ht - 10)].map((x) => Math.round(x * 10) / 10));
  return h("svg", { class: "spark", viewBox: `0 0 ${w} ${ht}`, preserveAspectRatio: "none", "aria-hidden": "true" }, fade(id), h("path", { d: `${curve(pts)}V${ht}H2Z`, fill: `url(#${id})` }), h("path", { class: "ln", d: curve(pts) }));
}
const fade = (id) => h("defs", null, h("linearGradient", { id, x1: 0, x2: 0, y1: 0, y2: 1 }, h("stop", { "stop-color": "var(--chart)", "stop-opacity": 0.32 }), h("stop", { offset: 1, "stop-color": "var(--chart)", "stop-opacity": 0 })));

/** Area chart. points: {label, value, tone, tip, on, onclick}; held visits get their own dot. */
export function area(points, { height = 220, name }) {
  const w = 720, left = 34, bottom = 24, top = 14, id = `g${++ids}`, ceil = nice(Math.max(1, ...points.map((p) => p.value)));
  const x = (i) => (points.length === 1 ? (w + left) / 2 : left + 14 + (i * (w - left - 28)) / (points.length - 1)), y = (v) => top + (1 - v / ceil) * (height - top - bottom);
  const pts = points.map((p, i) => [Math.round(x(i) * 10) / 10, Math.round(y(p.value) * 10) / 10]), base = height - bottom;
  const tip = h("div", { class: "tip", hidden: true }), every = Math.ceil(points.length / 8);
  const show = (i) => { const p = points[i]; tip.hidden = false; tip.replaceChildren(h("b", null, p.value), ` ${p.tip}`); tip.style.left = `${Math.min(88, Math.max(12, (pts[i][0] / w) * 100))}%`; tip.style.top = `${(pts[i][1] / height) * 100}%`; };
  const box = h("div", { class: "chart", role: "group", "aria-label": name },
    h("svg", { viewBox: `0 0 ${w} ${height}`, "aria-hidden": "true" }, fade(id),
      [0, 0.5, 1].map((k) => h("line", { class: "gridline", x1: left, x2: w, y1: y(ceil * k), y2: y(ceil * k) })),
      points.length > 1 && [h("path", { d: `${curve(pts)}V${base}H${pts[0][0]}Z`, fill: `url(#${id})` }), h("path", { class: "ln", d: curve(pts) })]),
    [0, 0.5, 1].map((k) => h("span", { class: "tick-y", style: { top: `${(y(ceil * k) / height) * 100}%` } }, ceil * k)),
    points.map((p, i) => (i % every === (points.length - 1) % every ? h("span", { class: "tick-x", style: { left: `${(pts[i][0] / w) * 100}%` } }, p.label) : null)),
    points.map((p, i) => h("button", { type: "button", class: `point ${p.tone || ""} ${p.on ? "on" : ""}`, "data-key": p.key, "aria-label": `${p.label}: ${p.value} ${p.tip}`, style: { left: `${(pts[i][0] / w) * 100}%`, top: `${(pts[i][1] / height) * 100}%` }, onclick: p.onclick, onmouseenter: () => show(i), onfocus: () => show(i), onmouseleave: () => { tip.hidden = true; }, onblur: () => { tip.hidden = true; } })),
    tip);
  return box;
}
const nice = (n) => { const p = 10 ** Math.floor(Math.log10(n)); return Math.max(2, [1, 2, 3, 4, 5, 6, 8, 10].map((k) => k * p).find((v) => v >= n)); };
