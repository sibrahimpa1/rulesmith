// DOM builder, HTTP and formatting. Data only ever reaches the page as text nodes and attributes.
import { request } from "./transport.js";

export function h(tag, props, ...kids) {
  const svg = tag === "svg" || tag === "path";
  const el = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") Object.assign(el.style, v);
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(3).filter((x) => x !== null && x !== undefined && x !== false).map((x) => (x instanceof Node ? x : String(x))));
  if (tag === "select" && props?.value !== undefined) el.value = props.value;
  return el;
}

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

export async function api(path, { method = "GET", body, key } = {}) {
  let r;
  try {
    r = await request(path, {
      method,
      headers: { ...(body ? { "content-type": "application/json" } : {}), ...(key ? { "idempotency-key": key } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "The server is not answering");
  }
  const data = (r.headers.get("content-type") || "").includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const d = data?.detail;
    throw new ApiError(r.status, typeof d === "string" ? d : Array.isArray(d) ? d[0]?.msg || "That was not accepted" : `Request failed (${r.status})`);
  }
  return data;
}

const DAY = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const TIME = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
export const day = (t) => DAY.format(new Date(t * 1000));
export const time = (t) => TIME.format(new Date(t * 1000));
export const when = (t) => `${day(t)}, ${time(t)}`;
export const dom = (t) => new Date(t * 1000).getDate();
export function ago(t) {
  const m = Math.round((Date.now() / 1000 - t) / 60);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  return m < 1440 ? `${Math.round(m / 60)} h ago` : when(t);
}
export const show = (v) => (v === null || v === undefined ? "–" : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));
export const short = (v) => show(v).replace(/^https?:\/\/[^/]+/, "");
export const pct = (x) => `${Math.round(x * 100)}%`;
export const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
export const words = (s) => String(s).replace(/_/g, " ");
export const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : "");
export const sel = (s) => s.css || s.xpath || "";
export const STATUS = { ok: "Published", warn: "Published", fail: "Held", error: "Visit failed" };
export const label = (r) => (r.status === "fail" && r.accepted ? "Published by hand" : STATUS[r.status]);
