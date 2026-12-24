import { h, api, ago, cap, label } from "./core.js";
import { Stage } from "./stage.js";
import { VIEWS, sheet } from "./sheet.js";

const REPO = "https://github.com/sibrahimpa1/rulesmith";
const $ = (q) => document.querySelector(q);
const enc = encodeURIComponent;
const same = (a, b) => a.target === b.target && a.entity === b.entity && (a.field || null) === (b.field || null);

class App {
  constructor() {
    this.s = { view: "rules", pages: null, session: null, detail: null, run: null, version: null, edits: [], undo: [], redo: [], ent: 0, rec: 0, field: null, shot: 0, armed: null };
    this.cache = new Map();
    this.seq = 0;
  }

  base(p = this.s) { return `/api/pages/${enc(p.app)}/${enc(p.page)}`; }
  entity() { return this.s.values?.entities?.[this.s.ent]; }
  rule() { return this.s.values?.rules?.[this.s.ent]; }
  get pageId() { return this.entity()?.page_id; }
  get canEdit() { return this.s.session?.role !== "viewer"; }

  // ---- start -------------------------------------------------------------------------------
  async start() {
    const old = new URLSearchParams(location.search); // links from the first version of this UI
    if (old.get("app") && old.get("page")) {
      history.replaceState(null, "", `${location.pathname}#/${enc(old.get("app"))}/${enc(old.get("page"))}/rules${old.get("v") ? `?v=${enc(old.get("v"))}` : ""}`);
    }
    addEventListener("hashchange", () => this.route());
    addEventListener("keydown", (e) => this.keys(e));
    addEventListener("resize", () => this.stage?.follow());
    this.split(Number(localStorage.getItem("rs.split")) || 50);
    try {
      this.s.session = await api("/api/session");
    } catch (e) { return this.fatal(e); }
    if (this.s.session.required && !this.s.session.role) return this.signIn();
    this.shell();
    this.s.status = await api("/api/status").catch(() => ({}));
    await this.reload();
    this.route();
    setInterval(() => { if (!document.hidden && !this.s.job) this.reload(true); }, 30000);
  }

  fatal(e) {
    $("#app").replaceChildren(h("div", { class: "signin" }, h("form", { onsubmit: (x) => { x.preventDefault(); location.reload(); } }, h("h2", null, e.message), h("button", { class: "btn main" }, "Try again"))));
  }

  signIn(error) {
    const submit = async (e) => {
      e.preventDefault();
      try { await api("/api/session", { method: "POST", body: { token: new FormData(e.target).get("token") } }); location.reload(); } catch (x) { this.signIn(x.message); }
    };
    $("#app").replaceChildren(h("main", { class: "signin" }, h("form", { onsubmit: submit },
      h("h2", null, "Rulesmith"), h("label", { for: "token" }, "Access token"),
      h("input", { id: "token", name: "token", type: "password", autocomplete: "current-password", required: true, "aria-describedby": error ? "terr" : null }),
      error && h("p", { id: "terr", class: "bad", role: "alert" }, cap(error)), h("button", { class: "btn main" }, "Sign in"))));
    $("#token").focus();
  }

  shell() {
    this.stage = new Stage(this);
    this.top = h("header", { class: "top on-metal" });
    this.main = h("main", { class: "sheet" });
    this.rail = h("nav", { class: "rail", "aria-label": "Views" });
    this.main.addEventListener("scroll", () => this.stage.follow());
    const bar = h("div", { class: "bar", role: "separator", tabindex: "0", "aria-label": "Page width", "aria-orientation": "vertical", "aria-valuemin": 25, "aria-valuemax": 70, "aria-valuenow": Math.round(this.width) });
    bar.addEventListener("pointerdown", (e) => {
      bar.setPointerCapture(e.pointerId);
      const move = (x) => this.split((x.clientX / innerWidth) * 100);
      bar.addEventListener("pointermove", move);
      bar.addEventListener("pointerup", () => bar.removeEventListener("pointermove", move), { once: true });
    });
    bar.addEventListener("keydown", (e) => { const d = { ArrowLeft: -2, ArrowRight: 2 }[e.key]; if (d) { this.split(this.width + d); bar.setAttribute("aria-valuenow", Math.round(this.width)); } });
    $("#app").replaceChildren(this.top, this.stage.root, bar, this.main, this.rail, this.stage.lead);
  }

  split(p) {
    this.width = Math.min(70, Math.max(25, p));
    localStorage.setItem("rs.split", this.width);
    document.documentElement.style.setProperty("--split", `${this.width}%`);
    this.stage?.follow();
  }

  // ---- routing -----------------------------------------------------------------------------
  go(view, extra = {}) {
    const p = { ...this.s, view, ...extra };
    location.hash = `#/${enc(p.app)}/${enc(p.page)}/${p.view}`;
  }

  route() {
    const [path, q] = location.hash.slice(2).split("?");
    let [app, page, view] = path.split("/").map(decodeURIComponent);
    const pages = this.s.pages || [];
    if (!pages.some((p) => p.app === app && p.page === page) && !(app && page)) {
      const first = pages.find((p) => p.status === "fail") || pages[0];
      if (!first) return this.render();
      ({ app, page } = first);
    }
    if (!(view in VIEWS)) view = "rules";
    const v = Number(new URLSearchParams(q).get("v")) || null;
    const moved = app !== this.s.app || page !== this.s.page;
    Object.assign(this.s, { app, page, view, armed: null });
    document.body.classList.toggle("m-page", view === "page");
    document.title = `${page}, ${app} · Rulesmith`;
    if (moved) this.open(v); else this.render();
  }

  async reload(quiet) {
    try {
      this.s.pages = await api("/api/pages");
      if (this.s.app && this.s.detail) {
        const newest = this.s.detail.runs[0]?.id;
        const following = this.s.run?.id === newest;
        const d = await api(this.base());
        const active = this.s.detail.active;
        this.s.detail = d;
        if (this.s.version === active && !this.s.edits.length) this.s.version = d.active;
        if (following && d.runs[0] && d.runs[0].id !== newest && !this.s.edits.length) return this.selectRun(d.runs[0].id);
        this.s.run = d.runs.find((r) => r.id === this.s.run?.id) || this.s.run;
      }
      this.render();
    } catch (e) { if (e.status === 401) return location.reload(); if (!quiet) this.toast(e.message); }
  }

  async open(version) {
    const { app, page } = this.s;
    Object.assign(this.s, { detail: null, run: null, capture: null, values: null, impact: null, strength: null, ent: 0, rec: 0, field: null, shot: 0, edits: [], undo: [], redo: [], choices: null, error: null, records: null, extra: null });
    this.render();
    try {
      const d = await api(this.base());
      if (app !== this.s.app || page !== this.s.page) return;
      this.s.detail = d;
      this.s.version = d.versions.some((v) => v.version === version) ? version : d.active || d.versions.at(-1)?.version || null;
      const draft = JSON.parse(localStorage.getItem(this.draftKey()) || "null");
      if (draft && !version && this.canEdit && d.versions.some((v) => v.version === draft.version)) Object.assign(this.s, { version: draft.version, edits: draft.edits });
      const run = d.runs.find((r) => r.captured) || d.runs[0];
      if (run) await this.selectRun(run.id); else this.render();
    } catch (e) { this.s.error = e; this.render(); }
  }

  async selectRun(id) {
    const s = this.s;
    s.run = s.detail.runs.find((r) => r.id === id);
    Object.assign(s, { shot: 0, rec: 0, choices: null, armed: null, records: null, capture: null, busyCapture: true });
    this.render();
    try { s.capture = s.run.captured ? await api(`${this.base()}/captures/${id}`) : null; } catch { s.capture = null; }
    if (s.run?.id !== id) return;
    s.busyCapture = false;
    await this.evaluate();
  }

  // ---- draft -------------------------------------------------------------------------------
  draftKey() { return `rs.draft.${this.s.app}/${this.s.page}`; }
  body(extra) { return { version: this.s.version, run: this.s.run.id, edits: this.s.edits, ...extra }; }

  async evaluate() {
    const s = this.s, n = ++this.seq, fresh = () => n === this.seq;
    s.pageId = this.pageId;
    if (!s.version || !s.run) return this.render();
    try {
      // without a stored picture the rules still show; use the newest capture for values
      if (!s.run.captured) { s.values = null; return this.render(); }
      const v = await api(`${this.base()}/bench/evaluate`, { method: "POST", body: this.body() });
      if (!fresh()) return;
      s.values = v;
      s.pageId = this.pageId;
      const rows = this.entity()?.records || [];
      if (!rows[s.rec]) s.rec = rows.length ? 0 : null;
      if (s.rec !== null && rows[s.rec] && s.capture?.pages?.[s.pageId]?.[rows[s.rec].page]) s.shot = rows[s.rec].page;
      this.render();
      this.stage.reveal();
      const [impact, strength] = await Promise.all(["impact", "strength"].map((x) => api(`${this.base()}/bench/${x}`, { method: "POST", body: this.body() })));
      if (!fresh()) return;
      Object.assign(s, { impact, strength });
      this.render();
    } catch (e) {
      if (!fresh()) return;
      this.toast(cap(e.message));
      if (e.status === 400 && s.undo.length) { // a selector that cannot be read never stays in the draft
        s.edits = s.undo.pop();
        if (s.edits.length) localStorage.setItem(this.draftKey(), JSON.stringify({ version: s.version, edits: s.edits })); else localStorage.removeItem(this.draftKey());
        this.render();
      }
    }
  }

  setEdits(edits, keep) {
    const s = this.s;
    if (!keep) { s.undo.push(s.edits); s.redo = []; }
    s.edits = edits;
    if (edits.length) localStorage.setItem(this.draftKey(), JSON.stringify({ version: s.version, edits })); else localStorage.removeItem(this.draftKey());
    this.evaluate();
  }

  change(...edits) {
    if (!this.canEdit) return;
    this.setEdits([...this.s.edits.filter((x) => !edits.some((e) => same(x, e))), ...edits]);
  }

  undo() { const s = this.s; if (s.undo.length) { s.redo.push(s.edits); s.choices = null; this.setEdits(s.undo.pop(), true); } }
  redo() { const s = this.s; if (s.redo.length) { s.undo.push(s.edits); s.choices = null; this.setEdits(s.redo.pop(), true); } }
  discard() { this.s.choices = null; this.setEdits([]); this.toast("Draft discarded", ["Undo", () => this.undo()]); }

  async pick(element) {
    const s = this.s, field = s.armed;
    s.armed = null;
    await this.busy(async () => {
      const res = await api(`${this.base()}/bench/pick`, { method: "POST", body: this.body({ entity: this.rule().entity, field, page: s.shot, element }) });
      this.useChoice(field, res, 0);
    });
    if (s.view === "page") this.go("rules");
  }

  async harden(field) {
    await this.busy(async () => {
      const res = await api(`${this.base()}/bench/harden`, { method: "POST", body: this.body({ entity: this.rule().entity, field }) });
      const now = this.rule().fields.find((f) => f.name === field);
      if (JSON.stringify(res.choices[0].selectors.map(x => [x.css, x.xpath])) === JSON.stringify(now.selectors.map(x => [x.css, x.xpath]))) return this.toast("Nothing stronger found");
      this.useChoice(field, res, 0);
    });
  }

  useChoice(field, res, i, swap) {
    const c = res.choices[i], entity = this.rule().entity;
    this.s.choices = { field, res, i };
    const e = { target: "field", entity, field, selectors: c.selectors, transforms: c.transforms };
    if (swap) this.setEdits([...this.s.edits.filter((x) => !same(x, e)), e]); else this.change(...res.edits, e);
  }

  async repair() {
    await this.busy(async () => {
      const res = await api(`${this.base()}/bench/repair`, { method: "POST", body: this.body() });
      if (!res.edits.length) return this.toast("No repair found. Point at the fields on the page instead.");
      this.setEdits([...this.s.edits.filter((x) => !res.edits.some((e) => same(x, e))), ...res.edits]);
    });
  }

  async save(release) {
    const s = this.s;
    await this.busy(async () => {
      const r = await api(`${this.base()}/bench/save`, { method: "POST", body: { version: s.version, edits: s.edits }, key: (s.saveKey ||= crypto.randomUUID?.() || String(Math.random())) });
      s.saveKey = null;
      localStorage.removeItem(this.draftKey());
      Object.assign(s, { edits: [], undo: [], redo: [], choices: null, version: r.version });
      if (release) {
        try { await api(`${this.base()}/release`, { method: "POST", body: { version: r.version } }); } catch (e) { this.toast(`Saved v${r.version}. ${cap(e.message)}`); await this.reload(); return this.go("releases"); }
      }
      this.toast(release ? `v${r.version} is in canary` : `Saved v${r.version}`);
      await this.reload();
      if (release) this.go("releases"); else this.evaluate();
    });
  }

  // ---- actions -----------------------------------------------------------------------------
  async call(path, opts, done) {
    return this.busy(async () => { const r = await api(`${this.base()}/${path}`, opts); if (done) this.toast(done); await this.reload(); return r; });
  }

  async busy(fn) {
    this.s.busy = true; this.render();
    try { return await fn(); } catch (e) { this.toast(cap(e.message)); } finally { this.s.busy = false; this.render(); }
  }

  async job(op) {
    const s = this.s, { app, page } = s;
    s.job = "Starting";
    this.render();
    try {
      let j = await api("/api/jobs", { method: "POST", body: { op, app, page } });
      while (["queued", "running"].includes(j.status)) {
        s.job = j.status === "queued" ? "Waiting for the browser" : cap(j.log.at(-1) || "Opening the page");
        this.drawTop();
        await new Promise((r) => setTimeout(r, 700));
        j = await api(`/api/jobs/${j.id}`);
      }
      s.job = null;
      if (j.status === "error") this.toast(cap(j.error)); else if (op === "run") this.toast(j.result.status === "fail" ? "Run held" : `Published ${j.result.records} records`);
      if (s.app !== app || s.page !== page) return this.reload();
      if (op === "generate") { await this.reload(); s.app = null; this.route(); return this.job("run"); }
      const was = s.run?.id;
      await this.reload();
      if (s.run?.id === was && s.detail.runs[0]) await this.selectRun(s.detail.runs[0].id);
    } catch (e) { s.job = null; this.toast(e.message); this.render(); }
  }

  async elements(base) {
    if (!this.cache.has(base)) this.cache.set(base, api(`${base}/elements`).catch(() => ({})));
    return this.cache.get(base);
  }

  toast(text, action) {
    $(".toast")?.remove();
    clearTimeout(this.timer);
    const t = h("div", { class: "toast on-metal" }, text, action && h("button", { class: "btn", onclick: () => { t.remove(); action[1](); } }, action[0]));
    document.body.append(t);
    $("#live").textContent = text;
    this.timer = setTimeout(() => t.remove(), action ? 8000 : 5000);
  }

  keys(e) {
    if (e.key === "Escape" && this.s.armed) return this.set({ armed: null });
    if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "z" || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
    e.preventDefault();
    if (e.shiftKey) this.redo(); else this.undo();
  }

  // ---- drawing -----------------------------------------------------------------------------
  set(changes) {
    const s = this.s;
    Object.assign(s, changes, { peek: null });
    if ("ent" in changes) { s.pageId = this.pageId; s.rec = 0; s.field = null; s.shot = 0; }
    if (changes.rec !== undefined && changes.rec !== null) { const r = this.entity()?.records[s.rec]; if (r) s.shot = r.page; }
    if (changes.rec === null && s.shot !== undefined) { const i = (this.entity()?.records || []).findIndex((r) => r.page === s.shot); s.rec = i < 0 ? null : i; }
    if ("armed" in changes && s.armed) {
      document.body.classList.add("m-page");
      if (innerWidth <= 860) { s.view = "page"; history.replaceState(null, "", `#/${enc(s.app)}/${enc(s.page)}/page`); }
    }
    this.render();
    if (("rec" in changes || "field" in changes) && !changes.showRow) this.stage.reveal();
    if (changes.showRow) { $("[data-linked]")?.scrollIntoView({ block: "nearest" }); s.showRow = false; if (innerWidth <= 860 && s.view === "page") this.go("rules"); }
  }

  peek(name, row) { // pointing at a rule shows its element without selecting it
    if (this.s.peek === name) return;
    this.s.peek = name;
    this.main.querySelector(".peek")?.classList.remove("peek");
    if (name) row.classList.add("peek");
    this.stage.drawMarks();
    this.stage.follow();
  }

  drawTop() {
    const s = this.s, groups = {};
    for (const p of s.pages || []) (groups[p.app] ||= []).push(p);
    const cur = (s.pages || []).find((p) => p.app === s.app && p.page === s.page);
    const state = s.job || (cur?.paused ? `Paused: ${cur.paused}` : cur?.last_at ? `${label(cur)} ${ago(cur.last_at)}` : "");
    this.top.replaceChildren(...[
      h("h1", null, h("a", { href: "#/" }, "Rulesmith")),
      h("select", { "aria-label": "Page", "data-key": "page", value: `${s.app}/${s.page}`, onchange: (e) => { const [a, p] = e.target.value.split("/"); this.go("rules", { app: a, page: p }); } },
        Object.entries(groups).map(([a, ps]) => h("optgroup", { label: a }, ps.map((p) => h("option", { value: `${a}/${p.page}` }, `${a} / ${p.page}${p.status === "fail" && !p.accepted ? " (held)" : p.status === "error" ? " (failed)" : ""}`))))),
      cur?.url && h("a", { class: "url small", href: cur.url, target: "_blank", rel: "noopener noreferrer", title: cur.url }, "Open page"),
      h("span", { class: "state", role: "status" }, state),
      this.canEdit && s.detail?.versions.length ? h("button", { class: "btn run", "data-key": "runnow", disabled: !!s.job, onclick: () => this.job("run") }, "Run now") : null,
      cur?.url && s.status.demo_url && cur.url.startsWith(s.status.demo_url) && h("a", { class: "demo", href: REPO, target: "_blank", rel: "noopener noreferrer" }, "Demo data"),
    ].filter(Boolean));
  }

  render() {
    if (!this.top) return;
    const key = document.activeElement?.dataset?.key, s = this.s;
    this.drawTop();
    this.rail.replaceChildren(...Object.entries(VIEWS).map(([id, name]) =>
      h("a", { href: `#/${enc(s.app || "")}/${enc(s.page || "")}/${id}`, "data-key": `v-${id}`, class: id === "page" ? "only-m" : null, "aria-current": (s.view === "page" && innerWidth > 860 ? "rules" : s.view) === id ? "page" : null }, name)));
    const y = this.main.scrollTop, on = this.drawn;
    this.main.replaceChildren(sheet(this));
    this.drawn = `${s.app}/${s.page}/${s.view}`;
    this.main.scrollTop = on === this.drawn ? y : 0;
    this.stage.render();
    if (key) document.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
  }
}

const app = new App();
window.rulesmith = app;
app.start();
