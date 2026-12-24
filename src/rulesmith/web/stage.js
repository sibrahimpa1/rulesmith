// Left side: the captured page as a picture, with the boxes the rules matched drawn on top.
import { h, day, dom, label, plural } from "./core.js";
import { link } from "./transport.js";

export class Stage {
  constructor(app) {
    this.app = app;
    this.boxes = {};
    this.root = h("section", { class: "stage", "aria-label": "Captured page" });
    this.tape = h("div", { class: "tape" });
    this.view = h("div", { class: "view", tabindex: "0", "aria-label": "Page picture" });
    this.rx = h("canvas", { class: "rx", "aria-hidden": "true" });
    this.ry = h("canvas", { class: "ry", "aria-hidden": "true" });
    this.frame = h("div", { class: "frame" }, h("span"), this.rx, this.ry, this.view);
    this.root.append(this.tape, this.frame);
    this.lead = h("svg", { class: "lead", "aria-hidden": "true" }, h("path", { class: "c" }), h("path", { class: "i" }));
    this.view.addEventListener("scroll", () => this.follow());
    this.view.addEventListener("mousemove", (e) => this.hover(e));
    this.view.addEventListener("mouseleave", () => this.ghost?.remove());
    this.view.addEventListener("click", (e) => this.click(e));
    new ResizeObserver(() => this.follow()).observe(this.view);
  }

  follow() {
    if (this.queued) return;
    this.queued = true;
    requestAnimationFrame(() => { this.queued = false; this.rulers(); this.link(); });
  }

  render() {
    const { s } = this.app;
    this.drawTape();
    const shots = s.capture?.pages?.[s.pageId] || [];
    const shot = shots[s.shot];
    this.view.classList.toggle("armed", !!s.armed);
    this.frame.querySelector(".hint")?.remove();
    if (s.armed) {
      this.frame.append(h("div", { class: "hint" }, `Click ${s.armed} on the page`, h("button", { class: "btn", onclick: () => this.app.set({ armed: null }) }, "Cancel")));
    }
    if (!shot?.shot) {
      this.key = null;
      const run = s.run;
      this.view.replaceChildren(h("div", { class: "none" }, !s.detail?.versions.length ? "No capture yet" : run && !run.captured ? "This capture is no longer stored" : s.busyCapture ? "Loading" : "No picture of this page"));
      return this.follow();
    }
    const base = `${this.app.base()}/captures/${s.run.id}/${encodeURIComponent(s.pageId)}/${s.shot}`;
    if (this.key !== base) {
      this.key = base;
      this.size = shot.size;
      this.marks = h("div");
      this.img = h("img", { src: link(`${base}.jpg`), alt: `Capture of ${shot.url}`, style: { aspectRatio: `${shot.size[0]} / ${shot.size[1]}` }, onload: () => this.follow() });
      this.paper = h("div", { class: "paper" }, this.img, this.marks);
      this.view.replaceChildren(this.paper);
      this.view.scrollTop = 0;
      this.boxes = {};
      this.app.elements(base).then((b) => { if (this.key === base) this.boxes = b; });
    }
    this.drawMarks();
    this.follow();
  }

  drawTape() {
    const { s } = this.app;
    const runs = (s.detail?.runs || []).slice().reverse();
    const shots = s.capture?.pages?.[s.pageId] || [];
    const at = this.tape.querySelector("ol")?.scrollLeft;
    const list = h("ol", { "aria-label": "Runs" }, runs.map((r) =>
      h("li", null, h("button", {
        "aria-current": r.id === s.run?.id ? "true" : null, "data-key": `run-${r.id}`,
        "aria-label": `${day(r.at)}, ${label(r).toLowerCase()}, ${plural(r.records, "record")}`, title: `${day(r.at)}: ${label(r).toLowerCase()}`,
        onclick: () => this.app.selectRun(r.id),
      }, h("i", { class: r.accepted ? "warn" : r.status }), dom(r.at)))));
    const step = (d) => this.app.set({ shot: s.shot + d, rec: null });
    this.tape.replaceChildren(list, shots.length > 1 && h("div", { class: "pager" },
      h("button", { class: "btn sq", "aria-label": "Previous captured page", "data-key": "shot-", disabled: s.shot === 0, onclick: () => step(-1) }, "‹"),
      `Page ${s.shot + 1} of ${shots.length}`,
      h("button", { class: "btn sq", "aria-label": "Next captured page", "data-key": "shot+", disabled: s.shot >= shots.length - 1, onclick: () => step(1) }, "›")) || "");
    list.scrollLeft = at ?? list.scrollWidth;
    const cur = list.querySelector("[aria-current]"), left = cur ? cur.getBoundingClientRect().left - list.getBoundingClientRect().left : 0;
    if (cur && list.clientWidth && (left < 0 || left + 34 > list.clientWidth)) list.scrollLeft += left - list.clientWidth / 2;
  }

  place(box, cls) {
    const [w, ht] = this.size;
    const [x, y, bw, bh] = box;
    return h("div", { class: `mark ${cls}`, style: { left: `${(x / w) * 100}%`, top: `${(y / ht) * 100}%`, width: `${(bw / w) * 100}%`, height: `${(bh / ht) * 100}%` } });
  }

  drawMarks() {
    const { s } = this.app;
    const ent = this.app.entity();
    this.sel = null;
    if (!ent || !this.marks) return;
    const out = [], name = s.peek || s.field;
    ent.records.forEach((r, i) => {
      if (r.page !== s.shot) return;
      if (r.box) out.push(this.place(r.box, "rec"));
      const v = name && r.values[name];
      if (v?.box && i !== s.rec) out.push(this.place(v.box, "val"));
    });
    const r = ent.records[s.rec];
    const box = r && r.page === s.shot && (name ? r.values[name]?.box : r.box);
    if (box) { this.sel = this.place(box, name ? "sel" : "sel whole"); out.push(this.sel); }
    this.marks.replaceChildren(...out);
  }

  reveal() {
    if (!this.sel) return;
    const a = this.sel.getBoundingClientRect(), v = this.view.getBoundingClientRect();
    if (a.top < v.top + 20 || a.bottom > v.bottom - 20) this.view.scrollTop += a.top - v.top - v.height / 3;
    this.follow();
  }

  at(e) {
    if (!this.paper) return null;
    const r = this.paper.getBoundingClientRect(), k = this.size[0] / r.width;
    const x = (e.clientX - r.left) * k, y = (e.clientY - r.top) * k;
    return ([bx, by, w, ht]) => x >= bx && y >= by && x <= bx + w && y <= by + ht;
  }

  target(e) {
    const inside = this.at(e);
    if (!inside) return null;
    let best = null;
    for (const [id, b] of Object.entries(this.boxes)) {
      if (b[2] * b[3] > 0 && inside(b) && (!best || b[2] * b[3] < best.b[2] * best.b[3])) best = { id, b };
    }
    return best;
  }

  hover(e) {
    this.ghost?.remove();
    if (!this.app.s.armed) return;
    const t = this.target(e);
    if (t) this.marks.append((this.ghost = this.place(t.b, "hover")));
  }

  click(e) {
    const { s } = this.app;
    if (s.armed) { const t = this.target(e); if (t) this.app.pick(t.id); return; }
    const inside = this.at(e), ent = this.app.entity();
    if (!inside || !ent) return;
    let best = null;
    ent.records.forEach((r, i) => {
      if (r.page !== s.shot) return;
      if (r.box && inside(r.box) && !best) best = { rec: i, field: s.field, a: Infinity };
      for (const [f, v] of Object.entries(r.values)) {
        if (v.box && inside(v.box) && (!best || v.box[2] * v.box[3] < best.a)) best = { rec: i, field: f, a: v.box[2] * v.box[3] };
      }
    });
    if (best) this.app.set({ rec: best.rec, field: best.field, showRow: true });
  }

  rulers() {
    if (!this.size || !this.paper) { for (const c of [this.rx, this.ry]) c.width = c.width; return; }
    const k = this.paper.clientWidth / this.size[0], dpr = devicePixelRatio || 1;
    const draw = (c, len, off, vertical) => {
      const w = vertical ? 20 : len, ht = vertical ? len : 20;
      c.width = w * dpr; c.height = ht * dpr;
      const g = c.getContext("2d");
      g.scale(dpr, dpr); g.strokeStyle = "#8b9aa4"; g.fillStyle = "#b9c6ce"; g.font = "10px Plex, sans-serif"; g.beginPath();
      for (let p = Math.floor(off / k / 20) * 20; p * k - off < len; p += 20) {
        const at = Math.round(p * k - off) + 0.5, big = p % 200 === 0, size = big ? 12 : p % 100 === 0 ? 8 : 4;
        if (vertical) { g.moveTo(20, at); g.lineTo(20 - size, at); } else { g.moveTo(at, 20); g.lineTo(at, 20 - size); }
      }
      g.stroke();
    };
    draw(this.rx, this.rx.clientWidth, 0, false);
    draw(this.ry, this.ry.clientHeight, this.view.scrollTop, true);
  }

  link() {
    const row = document.querySelector(this.app.s.peek ? ".peek > button" : "[data-linked] > button"), paths = this.lead.querySelectorAll("path");
    const off = () => paths.forEach((p) => p.setAttribute("d", ""));
    if (!row || !this.sel?.isConnected || innerWidth <= 860) return off();
    const a = this.sel.getBoundingClientRect(), v = this.view.getBoundingClientRect(), b = row.getBoundingClientRect();
    const sheet = row.closest(".sheet").getBoundingClientRect();
    const y2 = b.top + b.height / 2;
    // leave the record by its nearest edge, so the line runs between records and not through them
    const rec = this.app.entity()?.records[this.app.s.rec]?.box, k = this.paper.clientWidth / this.size[0], top = this.paper.getBoundingClientRect().top;
    const edges = rec ? [rec[1] * k + top - 4, (rec[1] + rec[3]) * k + top + 4] : [];
    const y0 = a.top + a.height / 2;
    const y1 = edges.length ? edges[Math.abs(edges[0] - y0) < Math.abs(edges[1] - y0) ? 0 : 1] : y0;
    if (y1 < v.top || y1 > v.bottom || y2 < sheet.top || y2 > sheet.bottom) return off();
    const xm = a.left + a.width / 2, side = y1 < a.top ? a.top - 5 : a.bottom + 5, x1 = Math.min(a.right + 5, v.right), x3 = b.left, x2 = Math.round((v.right + x3) / 2);
    paths.forEach((p) => p.setAttribute("d", rec ? `M${xm} ${side}V${y1}H${x2}V${y2}H${x3}` : `M${x1} ${y1}H${x2}V${y2}H${x3}`));
  }
}
