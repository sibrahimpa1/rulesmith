// Rulesmith UI — plain JS, talks to the FastAPI service.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const PALETTE = ["#e8590c", "#1c7ed6", "#2f9e44", "#ae3ec9", "#f08c00", "#0c8599", "#e03131", "#5f3dc4",
                 "#66a80f", "#c2255c", "#1971c2", "#d9480f"];
const state = { apps: [], sel: null, data: null, version: null, polling: null };
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const pct = (x) => (x === null || x === undefined ? "—" : `${(x * 100).toFixed(1)}%`);

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "content-type": "application/json" }, ...opts });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r.text();
}

async function loadStatus() {
  const s = await api("/api/status");
  $("#status").innerHTML = `<span>engine <b>${esc(s.engine)}</b></span><span>model <b>${esc(s.model)}</b></span>` +
    `<span>API key <b>${s.api_key ? "set" : "not set (offline heuristics)"}</b></span><span>v${esc(s.version)}</span>`;
}

async function loadApps() {
  const [apps, reg] = await Promise.all([api("/api/apps"), api("/api/registry")]);
  state.apps = apps;
  const byKey = Object.fromEntries(reg.map((r) => [`${r.app}/${r.name}`, r]));
  // rules that exist only in the registry (e.g. generated from a raw URL)
  for (const r of reg) if (!apps.find((a) => a.app === r.app && a.page === r.name)) apps.push({ app: r.app, page: r.name, url: "", labelled: false });
  $("#apps").innerHTML = apps.map((a) => {
    const r = byKey[`${a.app}/${a.page}`];
    const v = r ? r.versions[r.versions.length - 1] : null;
    const badge = v ? `v${v.version} · ${v.accuracy == null ? "—" : pct(v.accuracy)}` : "no rules";
    const on = state.sel && state.sel.app === a.app && state.sel.page === a.page ? "on" : "";
    return `<li class="${on}" data-app="${esc(a.app)}" data-page="${esc(a.page)}"><div class="a">${esc(a.app)}</div>` +
      `<div class="p"><span>${esc(a.page)}</span><span>${badge}</span></div></li>`;
  }).join("");
  $$("#apps li").forEach((li) => li.addEventListener("click", () => select(li.dataset.app, li.dataset.page)));
}

async function loadJobs() {
  const jobs = await api("/api/jobs");
  $("#jobs").innerHTML = jobs.slice().reverse().slice(0, 8).map((j) =>
    `<li><b>${esc(j.op)}</b> ${esc(j.app)}/${esc(j.page)} — ${esc(j.status)}</li>`).join("") || "<li>none yet</li>";
}

async function select(app, page, version) {
  state.sel = { app, page };
  $("#empty").hidden = true;
  $("#detail").hidden = false;
  $("#title").textContent = `${app} / ${page}`;
  const cfg = state.apps.find((a) => a.app === app && a.page === page);
  $("#subtitle").textContent = cfg?.url || "";
  if (app === "northwind-shop" && page === "catalog" && !$("#url").value) $("#url").placeholder = "e.g. " + (cfg?.url || "").replace("/shop/", "/shop-v2/");
  await loadApps();
  try {
    state.data = await api(`/api/registry/${encodeURIComponent(app)}/${encodeURIComponent(page)}` + (version ? `?version=${version}` : ""));
  } catch (e) {
    state.data = null;
  }
  render();
}

function render() {
  const d = state.data;
  if (!d) {
    $("#version").innerHTML = "";
    $("#vstatus").textContent = "no rules yet";
    $("#kpis").innerHTML = `<div class="kpi"><div class="l">Status</div><div class="v">Click “Generate”</div></div>`;
    ["#rules", "#data"].forEach((s) => ($(s).textContent = ""));
    $("#acc").innerHTML = ""; $("#changes").innerHTML = ""; $("#boxes").innerHTML = ""; $("#shotimg").removeAttribute("src"); $("#legend").innerHTML = "";
    $("#proposal").hidden = true;
    return;
  }
  const idx = d.index;
  const start = d.ruleset.pages.find((p) => p.id === d.ruleset.start_page) || d.ruleset.pages[0];
  $("#subtitle").textContent = start.url || "";
  $("#version").innerHTML = idx.versions.slice().reverse().map((v) =>
    `<option value="${v.version}" ${v.version === d.version ? "selected" : ""}>v${v.version} · ${v.status}${v.note ? " · " + esc(v.note) : ""}</option>`).join("");
  const cur = idx.versions.find((v) => v.version === d.version);
  $("#vstatus").textContent = cur.status;
  $("#vstatus").className = `pill ${cur.status}`;
  const proposed = idx.versions.filter((v) => v.status === "proposed" && v.version > (idx.active || 0));
  const pb = $("#proposal");
  if (proposed.length) {
    const p = proposed[proposed.length - 1];
    pb.hidden = false;
    pb.innerHTML = `<span>Drift repair proposed as <b>v${p.version}</b> (${esc(p.note || "")}). Review the diff, then promote it.</span>` +
      `<span><button class="btn" id="viewp">View v${p.version}</button> <button class="btn primary" id="promote">Promote v${p.version}</button></span>`;
    $("#viewp").onclick = () => select(state.sel.app, state.sel.page, p.version);
    $("#promote").onclick = async () => { await api(`/api/registry/${state.sel.app}/${state.sel.page}/promote?version=${p.version}`, { method: "POST" }); select(state.sel.app, state.sel.page, p.version); };
  } else pb.hidden = true;

  const rep = d.report || {};
  const val = rep.validation || {};
  const fields = (val.entities || []).flatMap((e) => e.fields);
  const gen = rep.generation || {};
  const repair = rep.repair;
  const kp = [
    ["Accuracy", pct(val.accuracy), val.passed ? "ok" : "bad", val.mode === "labelled" ? "vs labelled fixture" : "consistency (no labels)"],
    ["Fields", fields.length, "", `${fields.filter((f) => f.quality >= (val.threshold || 0.95)).length} passing`],
    ["Records", (val.entities || []).map((e) => `${e.extracted_records}`).join(" + "), "", (val.entities || []).map((e) => e.name).join(", ")],
    ["Page type", gen.page_type || start.page_type || "—", "", `engine: ${d.ruleset.generator.engine}`],
  ];
  if (repair) kp.push(["Self-repair", `${pct(repair.before)} → ${pct(repair.after)}`, repair.after >= repair.before ? "ok" : "bad", `${repair.steps.filter((s) => s.accepted).length} changes, ${repair.iterations} iteration(s)`]);
  $("#kpis").innerHTML = kp.map(([l, v, c, s]) => `<div class="kpi"><div class="l">${esc(l)}</div><div class="v ${c}">${esc(v)}</div><div class="l">${esc(s)}</div></div>`).join("");

  renderShot(d, rep);
  renderRules();
  renderAccuracy(val, d.ruleset);
  renderChanges(d, rep);
  $("#data").textContent = JSON.stringify(rep.data || {}, null, 2);
}

function fieldColors(rs) {
  const names = [];
  for (const p of rs.pages) for (const e of p.entities) for (const f of e.fields) names.push(`${e.name}.${f.name}`);
  return Object.fromEntries(names.map((n, i) => [n, PALETTE[i % PALETTE.length]]));
}

function renderShot(d, rep) {
  const img = $("#shotimg");
  const boxes = $("#boxes");
  boxes.innerHTML = "";
  if (!d.screenshot) { img.removeAttribute("src"); return; }
  img.src = `/api/registry/${d.index.app}/${d.index.name}/v/${d.version}/screenshot.png?t=${Date.now()}`;
  const [W, H] = rep.screenshot_size || [1280, 900];
  const colors = fieldColors(d.ruleset);
  const hl = rep.highlights || [];
  const used = new Set();
  const itemBoxes = new Set(hl.filter((h) => !h.field).map((h) => h.box.join(",")));
  for (const h of hl) {
    const [x, y, w, hh] = h.box;
    const el = document.createElement("div");
    const key = `${h.entity}.${h.field}`;
    el.className = h.field ? `box ${h.ok ? "" : "fail"}` : "box item";
    el.style.left = `${(x / W) * 100}%`; el.style.top = `${(y / H) * 100}%`;
    el.style.width = `${(w / W) * 100}%`; el.style.height = `${(hh / H) * 100}%`;
    if (h.field) {
      used.add(key);
      el.style.borderColor = colors[key] || "#888";
      if (!itemBoxes.has(h.box.join(","))) el.style.background = `${colors[key] || "#888"}1f`;
      el.dataset.tip = `${key} = ${h.value === null ? "∅" : h.value}`;
      el.addEventListener("mousemove", (ev) => { const t = $("#tip"); t.hidden = false; t.textContent = el.dataset.tip; t.style.left = `${ev.clientX + 12}px`; t.style.top = `${ev.clientY + 12}px`; });
      el.addEventListener("mouseleave", () => ($("#tip").hidden = true));
    }
    boxes.appendChild(el);
  }
  const startIds = new Set((d.ruleset.pages.find((p) => p.id === d.ruleset.start_page) || d.ruleset.pages[0]).entities.map((e) => e.name));
  const hidden = Object.keys(colors).filter((k) => startIds.has(k.split(".")[0]) && !used.has(k));
  $("#legend").innerHTML = [...used].map((k) => `<span style="border-color:${colors[k]};color:${colors[k]}">${esc(k)}</span>`).join("") +
    (hl.length ? `<span style="border-style:dashed;color:var(--muted)">item container</span>` : "") +
    (hidden.length ? `<span style="border-color:transparent;color:var(--muted)">not visible in this screenshot (e.g. behind another tab): ${esc(hidden.join(", "))}</span>` : "");
}

async function renderRules() {
  const d = state.data;
  const ad = $("#adapter").value || "native";
  const text = await api(`/api/registry/${d.index.app}/${d.index.name}/v/${d.version}/export?adapter=${ad}`);
  $("#rules").textContent = typeof text === "string" ? text : JSON.stringify(text, null, 2);
  const ext = { native: "json", crawl4ai: "crawl4ai.json", scrapy: "spider.py" }[ad] || "txt";
  const blob = new Blob([$("#rules").textContent], { type: "text/plain" });
  const a = $("#download");
  a.href = URL.createObjectURL(blob);
  a.download = `${d.index.app}.${d.index.name}.v${d.version}.${ext}`;
}

function renderAccuracy(val, rs) {
  if (!val.entities) { $("#acc").innerHTML = "<p>No validation yet.</p>"; return; }
  const sel = {};
  for (const p of rs.pages) for (const e of p.entities) for (const f of e.fields) sel[`${e.name}.${f.name}`] = f.selectors;
  const th = val.threshold || 0.95;
  const rows = val.entities.flatMap((e) => e.fields.map((f) => {
    const s = sel[`${f.entity}.${f.field}`] || [];
    const q = f.quality;
    const failures = (f.failures || []).slice(0, 2).map((x) => `#${x.index}: expected <b>${esc(x.expected)}</b>, got <b>${esc(x.got)}</b>`).join("<br>");
    return `<tr><td>${esc(f.entity)}</td><td><b>${esc(f.field)}</b><div class="sel">${s.map((x, i) => `${i ? "↳ " : ""}${esc(x.css || x.xpath)}${x.attr !== "text" ? " @" + esc(x.attr) : ""}`).join("<br>")}</div></td>` +
      `<td class="num">${pct(f.accuracy)}<div class="bar ${q < th ? "bad" : ""}"><i style="width:${(q * 100).toFixed(0)}%"></i></div></td>` +
      `<td class="num">${pct(f.coverage)}</td><td class="num">${pct(f.type_validity)}</td><td class="num">${pct(f.fallback_rate)}</td>` +
      `<td class="num">${f.confidence.toFixed(2)}</td><td>${f.diagnosis ? `<span class="diag">${esc(f.diagnosis)}</span>` : ""}${failures ? `<div class="sel">${failures}</div>` : ""}</td></tr>`;
  })).join("");
  $("#acc").innerHTML = `<table class="t"><thead><tr><th>Entity</th><th>Field / selectors</th><th>Accuracy</th><th>Coverage</th><th>Type ok</th><th>Fallback</th><th>Confidence</th><th>Diagnosis</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function diffHtml(diff) {
  return diff.split("\n").map((l) => {
    const c = l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : l.startsWith("@@") ? "hunk" : "";
    return `<span class="${c}">${esc(l)}</span>`;
  }).join("\n");
}

function renderChanges(d, rep) {
  const parts = [];
  if (rep.drift) {
    const dr = rep.drift;
    parts.push(`<h3>Drift detected: ${esc(dr.severity)}</h3><ul class="changes">` +
      Object.entries(dr.entity_signals || {}).map(([k, v]) => `<li><b>${esc(k)}</b>: ${esc(v.join("; "))}</li>`).join("") +
      (dr.fields || []).slice(0, 12).map((f) => `<li>${esc(f.entity)}.${esc(f.field)} <span class="diag">${esc(f.severity)}</span> ${esc(f.signals.join("; "))}</li>`).join("") + "</ul>");
  }
  if (rep.repair) {
    const steps = rep.repair.steps || [];
    parts.push(`<h3>Repair log (${pct(rep.repair.before)} → ${pct(rep.repair.after)})</h3><table class="t"><thead><tr><th>Iter</th><th>Target</th><th>Diagnosis</th><th>Strategy</th><th>Score</th><th>Old → new primary selector</th></tr></thead><tbody>` +
      steps.map((s) => `<tr><td class="num">${s.iteration}</td><td>${esc(s.entity)}${s.field ? "." + esc(s.field) : " (container/pagination)"}</td><td>${esc(s.diagnosis || "")}</td><td>${s.accepted ? "✔ " : "✖ "}${esc(s.strategy)}</td><td class="num">${pct(s.before)} → ${pct(s.after)}</td><td class="sel">${esc(s.old || "")}<br>→ ${esc(s.new || "")}</td></tr>`).join("") + "</tbody></table>");
  }
  if (d.changes && d.changes.length) {
    parts.push(`<h3>Changes vs v${d.parent}</h3><ul class="changes">` + d.changes.map((c) =>
      `<li><b>${esc(c.kind)}</b> ${esc([c.entity, c.field].filter(Boolean).join("."))} ${c.old !== undefined ? `<code>${esc(JSON.stringify(c.old))}</code> → <code>${esc(JSON.stringify(c.new))}</code>` : ""}</li>`).join("") + "</ul>");
  }
  if (d.diff) parts.push(`<h3>Unified diff</h3><pre class="code diff">${diffHtml(d.diff)}</pre>`);
  const g = rep.generation;
  if (g && g.warnings && g.warnings.length) parts.push(`<h3>Generation notes</h3><ul>${g.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`);
  $("#changes").innerHTML = parts.join("") || "<p>No repairs or diffs for this version.</p>";
}

async function runJob(op) {
  if (!state.sel) return;
  const body = { op, app: state.sel.app, page: state.sel.page, url: $("#url").value || null, labels: $("#labels").checked };
  $$(".actions .btn").forEach((b) => (b.disabled = true));
  const log = $("#joblog");
  log.hidden = false;
  log.textContent = `${op} started…\n`;
  let job = await api("/api/jobs", { method: "POST", body: JSON.stringify(body) });
  while (job.status === "queued" || job.status === "running") {
    await new Promise((r) => setTimeout(r, 700));
    job = await api(`/api/jobs/${job.id}`);
    log.textContent = job.log.join("\n");
    log.scrollTop = log.scrollHeight;
    loadJobs();
  }
  $$(".actions .btn").forEach((b) => (b.disabled = false));
  if (job.status === "error") { log.textContent += `\n\nERROR: ${job.error}`; return; }
  if (op === "validate" && job.result) {
    // show the fresh validation without saving a version
    state.data.report = { ...(state.data.report || {}), validation: job.result.report, highlights: job.result.highlights, data: job.result.data };
    render();
    log.textContent += `\nvalidated v${job.result.version}: ${pct(job.result.report.accuracy)} (${job.result.report.mode})`;
    return;
  }
  const v = job.result?.proposal || job.result?.version;
  await select(state.sel.app, state.sel.page, v || undefined);
  if (op === "drift" && job.result) {
    log.textContent += `\ndrift: ${job.result.drift.severity}` + (job.result.proposal ? `; proposed v${job.result.proposal} (${pct(job.result.before)} → ${pct(job.result.after)})` : "");
    $$("#tabs button").find((b) => b.dataset.tab === "changes").click();
  }
}

function initTabs() {
  $$("#tabs button").forEach((b) => b.addEventListener("click", () => {
    $$("#tabs button").forEach((x) => x.classList.toggle("on", x === b));
    $$(".tab").forEach((p) => (p.hidden = p.dataset.pane !== b.dataset.tab));
  }));
}

async function init() {
  initTabs();
  $$(".actions .btn[data-op]").forEach((b) => b.addEventListener("click", () => runJob(b.dataset.op)));
  $("#version").addEventListener("change", (e) => select(state.sel.app, state.sel.page, Number(e.target.value)));
  const ads = await api("/api/adapters");
  $("#adapter").innerHTML = ads.map((a) => `<option value="${esc(a.name)}" title="${esc(a.description)}">${esc(a.name)}</option>`).join("");
  $("#adapter").addEventListener("change", renderRules);
  await Promise.all([loadStatus(), loadApps(), loadJobs()]);
  const q = new URLSearchParams(location.search);
  if (q.get("app") && q.get("page")) select(q.get("app"), q.get("page"), q.get("v") ? Number(q.get("v")) : undefined);
}
init();
