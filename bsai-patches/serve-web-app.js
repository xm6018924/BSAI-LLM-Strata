// serve/web/app.js - the Strata web app: Chat, Monitor, About. No framework, no network beyond this server.
// The Monitor tab rebuilds PR #22's dashboard idea (code-martin) on the server's own /metrics.
"use strict";

const $ = (id) => document.getElementById(id);
const SPRITE = "web/sprite.svg";
const icon = (name, cls = "st-icon") => `<svg class="${cls}" aria-hidden="true"><use href="${SPRITE}#i-${name}"/></svg>`;
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = (n, d = 0) => (n == null || Number.isNaN(n) ? "–" : Number(n).toLocaleString(undefined, {maximumFractionDigits: d, minimumFractionDigits: d}));
const kfmt = (n) => (n == null ? "–" : n >= 1000 ? `${fmt(n / 1000, n >= 10000 ? 0 : 1)}k` : fmt(n));
// a context size: 32768 -> "32K" (powers of two), else like kfmt
const ctxfmt = (n) => (n && n % 1024 === 0 ? `${fmt(n / 1024)}K` : kfmt(n));
const gb = (b, d = 1) => (b == null ? "–" : fmt(b / 1073741824, d));   // memory: binary GB, as Windows shows it

const store = {
  get(k, d) { try { const v = localStorage.getItem("strata." + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem("strata." + k, JSON.stringify(v)); } catch (e) { /* private mode: in memory only */ } },
};

// ------------------------------------------------------------------ toasts
function toast(kind, title, text = "", ms = 3500, action = null) {
  const names = {info: "info", success: "check", warn: "warning", error: "error"};
  const el = document.createElement("div");
  el.className = `st-toast st-toast--${kind}`;
  el.innerHTML = `${icon(names[kind] || "info")}<div><div class="st-toast__title"></div><div class="t-text"></div></div>`;
  el.querySelector(".st-toast__title").textContent = title;
  el.querySelector(".t-text").textContent = text;
  if (action) {
    const b = document.createElement("button");
    b.className = "st-btn st-btn--secondary";
    b.style.height = "32px";
    b.style.marginLeft = "auto";
    b.textContent = action.label;
    b.onclick = () => { action.run(); el.remove(); };
    el.appendChild(b);
  }
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), ms);
}

async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {                                   // http on another host: no async clipboard
    const ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
  }
  if (btn) {
    const use = btn.querySelector("use");
    use.setAttribute("href", `${SPRITE}#i-check`);
    setTimeout(() => use.setAttribute("href", `${SPRITE}#i-copy`), 1500);
  }
  toast("success", "Copied to clipboard", "", 1800);
}

// ------------------------------------------------------------------ theme and tabs
// the system's theme until the user picks one (only a click is saved)
function setTheme(t, save) {
  document.documentElement.dataset.theme = t;
  if (save) try { localStorage.setItem("strata.theme", t); } catch (e) { /* ignore */ }
  $("theme-icon").setAttribute("href", `${SPRITE}#i-${t === "dark" ? "sun" : "moon"}`);
  $("dark-toggle").setAttribute("aria-checked", String(t === "dark"));
}
const flipTheme = () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark", true);
$("theme-btn").onclick = flipTheme;
$("dark-toggle").onclick = flipTheme;
setTheme(document.documentElement.dataset.theme || "light", false);
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => {
  let saved = null;
  try { saved = localStorage.getItem("strata.theme"); } catch (err) { /* ignore */ }
  if (!saved) setTheme(e.matches ? "dark" : "light", false);
});

let tab = "chat";
function showTab(name) {
  tab = ["chat", "images", "monitor", "about"].includes(name) ? name : "chat";
  for (const b of document.querySelectorAll(".st-tab")) b.setAttribute("aria-selected", String(b.dataset.tab === tab));
  for (const v of ["chat", "images", "monitor", "about"]) $(`view-${v}`).hidden = v !== tab;
  if (tab === "images") $("img-prompt").focus();
  if (location.hash.slice(1) !== tab) history.replaceState(null, "", tab === "chat" ? location.pathname : `#${tab}`);
  if (tab === "chat") $("input").focus();
  if (tab === "monitor") loadMcp();
  if (tab === "about") loadConfig();
  if (lastMetrics) render(lastMetrics);
}
for (const b of document.querySelectorAll(".st-tab")) b.onclick = () => showTab(b.dataset.tab);
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

// ------------------------------------------------------------------ server access
function headers(json = false) {
  const h = {};
  const key = store.get("apikey", "");
  if (key) h.Authorization = "Bearer " + key;
  if (json) h["Content-Type"] = "application/json";
  return h;
}
$("api-key").value = store.get("apikey", "");
$("api-key").onchange = () => { store.set("apikey", $("api-key").value.trim()); toast("success", "API key saved", "Kept in this browser only."); };

let health = {model: "strata", images: false, max_context: 0};
// 引擎的真实能力：/health 的 images 随"模型 + 视觉开关"变化，/v1/models 的
// architecture.input_modalities 才说明这一档到底吃不吃 image / video。
// 只在页面加载时取一次、切模型后不刷新，正是 Basalt 明明是视觉模型却被当纯文本的根源。
let caps = {images: false, video: false, model: "", ctx: 0, at: 0};
async function refreshCaps(force = false) {
  if (!force && Date.now() - caps.at < 8000) return caps;
  let ok = false;
  try {
    const h = await (await fetch("health", {cache: "no-store"})).json();
    // 整份替换，不做合并：切换模型后旧引擎的 images=true 不能残留到纯文本档
    if (h && typeof h === "object") { health = h; ok = true; }
  } catch (e) { /* engine still loading */ }
  // llama-server（8084）的 /health 只回 {"status":"ok"}：读启动时写下的能力文件
  if (typeof health.images !== "boolean") {
    try {
      const cap = await (await fetch("bsai-capabilities.json", {cache: "no-store"})).json();
      if (typeof cap.images === "boolean") {
        health.images = cap.images;
        if (!health.model && cap.model) health.model = cap.model;
      }
    } catch (e) { /* no capability file: leave it unknown */ }
  }
  try {
    const m = await (await fetch("v1/models", {cache: "no-store"})).json();
    const first = (m.data || m.models || [])[0] || {};
    const mods = first.input_modalities ||
      (first.architecture && first.architecture.input_modalities) || [];
    caps.model = first.id || health.model || caps.model;
    caps.images = health.images === true || mods.includes("image");
    caps.video = mods.includes("video");
    // 上下文长度：决定视频帧预算和 max_tokens 上限（引擎从不截断，超出就整单拒绝）
    caps.ctx = +(first.context_length || (first.architecture && first.architecture.context_length) ||
                 health.max_context || caps.ctx) || 0;
    ok = true;
  } catch (e) {
    caps.images = health.images === true;
    caps.video = false;
    if (!caps.ctx) caps.ctx = +health.max_context || 0;
  }
  if (ok) { caps.at = Date.now(); paintCaps(); }
  return caps;
}
// 视频帧预算：帧数越多 token 越多；引擎一侧还有 video-max-tokens 兜底，
// 这里先按上下文的四分之一留出余量（约 1 帧 ≈ 140 tokens）。
function videoFrameBudget(ctx) {
  const budget = (ctx > 0 ? ctx * 0.25 : 2048) / 140;   // 粗略：帧 → token
  return Math.max(4, Math.min(64, Math.floor(budget)));
}
function paintCaps() {
  const name = caps.model || health.model;
  const sub = $("chat-empty-sub");
  if (sub) sub.textContent = `${name} runs on this PC. Nothing leaves it.`;
  const ab = $("attach-btn");
  if (ab) ab.title = `Attach text, ${caps.images ? "pictures, " : ""}${caps.video ? "videos (native), " : ""}audio (local ASR) - or drop it here`;
}
async function loadHealth() {
  const c = await refreshCaps(true);
  if (!c.at) { setTimeout(loadHealth, 2000); return; }   // engine still coming up
  $("tab-btn-images").hidden = !health.image_generation;
  if (location.hash === "#images" && health.image_generation) showTab("images");
}

// ------------------------------------------------------------------ Monitor
const METRICS = [
  {key: "speed", label: "Speed", icon: "gauge", unit: "t/s", series: "tok_s"},
  {key: "gpu", label: "GPU load", icon: "gpu", unit: "%", series: "gpu_util", max: 100},
  {key: "vram", label: "VRAM", icon: "layers", unit: "GB", series: "gpu_mem_used"},
  {key: "temp", label: "GPU temp", icon: "thermometer", unit: "°C", series: "gpu_temp", tone: "warn"},
  {key: "power", label: "Power", icon: "bolt", unit: "W", series: "gpu_power"},
  {key: "pcie", label: "PCIe", icon: "link", unit: "", series: "gpu_pcie_rx_mb", tone: "info"},
  {key: "cpu", label: "CPU", icon: "cpu", unit: "%", series: "cpu", max: 100},
  {key: "disk", label: "Disk read", icon: "disk", unit: "MB/s", series: "disk_read_mb", tone: "info"},
];
$("metrics").innerHTML = METRICS.map((m) => `
  <div class="st-card metric-card"><div class="st-metric">
    <span class="st-metric__label">${icon(m.icon, "st-icon st-icon--sm")}${esc(m.label)}</span>
    ${m.key === "speed" ? `<div class="speed-values">
      <div><span class="st-metric__value" id="mv-speed">-</span><span class="st-metric__sub" id="ms-speed">Decode</span></div>
      <div class="speed-prefill"><span class="st-metric__value" id="mv-prefill">-</span><span class="st-metric__sub" id="ms-prefill">Prefill</span></div>
    </div>` : `<span class="st-metric__value" id="mv-${m.key}">–</span>
    <span class="st-metric__sub" id="ms-${m.key}"></span>`}
    <svg class="st-metric__spark" id="sp-${m.key}" viewBox="0 0 100 32" preserveAspectRatio="none"${m.tone ? ` data-tone="${m.tone}"` : ""}>
      <path class="area" fill="currentColor" opacity=".12"/><path class="line" fill="none" stroke="currentColor"
      stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
      ${m.key === "speed" ? `<g id="sp-prefill" class="speed-prefill"><path class="area" fill="currentColor" opacity=".12"/>
        <path class="line" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"
        stroke-linecap="round" vector-effect="non-scaling-stroke"/></g>` : ""}</svg>
  </div></div>`).join("");

function spark(id, values, max) {
  const svg = $(id);
  const v = (values || []).map((x) => (x == null ? 0 : x));
  if (v.length < 2) { svg.querySelector(".line").setAttribute("d", ""); svg.querySelector(".area").setAttribute("d", ""); return; }
  const top = Math.max(max || 0, ...v, 1);
  const pts = v.map((x, i) => [(i / (v.length - 1)) * 100, 30 - (x / top) * 26]);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(2)},${p[1].toFixed(2)}`).join("");
  svg.querySelector(".line").setAttribute("d", line);
  svg.querySelector(".area").setAttribute("d", `${line}L100,32L0,32Z`);
}
function setMetric(key, value, unit, sub) {
  $(`mv-${key}`).innerHTML = value == null ? "–" : `${esc(value)}${unit ? `<small>${esc(unit)}</small>` : ""}`;
  $(`ms-${key}`).textContent = sub || "";
}

let lastMetrics = null, metricsFailures = 0, keyWarned = false, mcpTick = 0;
let reqShowAll = false;   // the Monitor's request table: the last 12, or every one the server keeps (issue #35)
async function poll() {
  try {
    const r = await fetch(reqShowAll ? "metrics?requests=all" : "metrics", {headers: headers()});
    if (r.status === 401) {
      setPill("error", "API key needed");
      if (!keyWarned) { keyWarned = true; toast("warn", "API key needed", "This server needs a key: add it under About > Settings.", 6000); }
    } else if (r.ok) {
      lastMetrics = await r.json();
      metricsFailures = 0;
      render(lastMetrics);
    } else {
      throw new Error(`HTTP ${r.status}`);
    }
  } catch (e) {
    if (++metricsFailures === 3) setPill("error", "Server not reachable");
  }
  if (tab === "monitor" && ++mcpTick % 10 === 0) loadMcp();       // server states change rarely: every 10 s
  setTimeout(poll, 1000);
}

function setPill(state, text) {
  $("pill").dataset.state = state === "error" ? "queued" : state;
  $("pill-text").textContent = text;
}

function render(m) {
  const live = m.live || {}, hw = m.hardware || {}, st = m.hardware_static || {}, eng = m.engine || {}, h = m.history || {};
  const last = (m.requests || [])[0];
  // the header pill
  if (live.state === "reading") {
    const pct = live.prompt_total ? Math.round((100 * live.prompt_read) / live.prompt_total) : null;
    setPill("reading", pct != null ? `Reading prompt · ${pct}%` : "Reading prompt");
  } else if (live.state === "generating") {
    setPill("generating", `Generating · ${fmt(live.tok_s, 1)} tok/s`);
  } else {
    setPill("idle", "Idle");
  }
  if (live.queued > 0) setPill("queued", `${live.queued} queued`);
  if (tab === "monitor") renderMonitor(live, hw, st, eng, h, last, m.requests || [], m.totals, m.requests_kept);
  if (tab === "monitor") renderConvCache(m.conversation_cache);
  if (tab === "about") renderAbout(eng, hw, st);
}

// #596: the conversation cache - the prompt's state the engine keeps between requests (always), and the whole
// conversations it parks in RAM when "--conversation-cache-mib N" is in the run config's args (opt-in)
function since(t) {
  if (!t) return "";
  const s = Math.max(0, Date.now() / 1000 - t);
  return s < 60 ? "just now" : s < 3600 ? `${fmt(s / 60)} min ago` : `${fmt(s / 3600, 1)} h ago`;
}
function renderConvCache(c) {
  $("cc-card").hidden = !c;
  if (!c) return;                                  // an older server
  const pct = (a, b) => (b ? `${Math.min(100, (100 * a) / b)}%` : "0%");
  $("cc-bars").hidden = !c.enabled;
  if (c.enabled) {
    $("cc-slots-text").textContent = `${fmt(c.parked)} / ${fmt(c.slots)}`;
    $("cc-slots-bar").style.width = pct(c.parked, c.slots);
    const budget = c.budget_mib * 1048576;
    $("cc-mem-text").textContent = `${gb(c.bytes)} / ${gb(budget)} GB`;
    $("cc-mem-bar").style.width = pct(c.bytes, budget);
  }
  $("cc-sum").textContent = c.requests ? `${fmt(c.requests_reused)} of ${fmt(c.requests)} requests reused part of their prompt` : "";
  const share = c.prompt_tokens ? ` (${fmt((100 * c.reused_tokens) / c.prompt_tokens)}% of all prompt tokens)` : "";
  const event = c.last_event ? `${c.last_event === "parked" ? "Parked" : "Restored"} ${fmt(c.last_tokens)} tokens, ${since(c.last_at)}` : null;
  facts($("cc-facts"), [
    ["Last request", c.last_prompt != null ? `${fmt(c.last_reused || 0)} of ${fmt(c.last_prompt)} prompt tokens reused` : null],
    ["Reused since start", c.requests ? `${fmt(c.reused_tokens)} tokens${share}` : null],
    ["Parked / restored", c.enabled ? `${fmt(c.parks)} / ${fmt(c.restores)}${c.evictions ? ` · ${fmt(c.evictions)} evicted` : ""}` : null],
    ["Last switch", c.enabled ? event : null],
  ]);
  $("cc-note").textContent = c.enabled
    ? "A request that continues a parked conversation gets its state back instead of reading it again; the oldest goes when the slots or the memory are full."
    : "The engine keeps the last conversation's state, so a follow-up reads only what is new. To keep several conversations (agents taking turns), add \"--conversation-cache-mib\", \"8192\" to the run config's args (docs/DETAILS.md).";
}

function renderTotals(t) {
  if (!t || !t.requests) return "";
  const since = new Date(t.since * 1000).toLocaleString([], {weekday: "short", hour: "2-digit", minute: "2-digit"});
  const read = t.prompt_tokens - t.reused;
  const pSpeed = t.prompt_ms > 0 && read > 0 ? ` at ${fmt(read / (t.prompt_ms / 1000))} tok/s` : "";
  const oSpeed = t.decode_ms > 0 && t.output_tokens > 0 ? ` at ${fmt(t.output_tokens / (t.decode_ms / 1000), 1)} tok/s` : "";
  return `Since ${since}: ${fmt(t.requests)} requests · ${fmt(read)} prompt tokens read${pSpeed} (${fmt(t.reused)} reused) · ` +
         `${fmt(t.output_tokens)} written${oSpeed}`;
}
function renderMonitor(live, hw, st, eng, h, last, requests, totals, kept) {
  // model state
  const on = live.queued > 0 ? "queued" : live.state;
  for (const b of document.querySelectorAll("#state-badges .st-badge")) b.classList.toggle("on", b.dataset.s === on || b.dataset.s === live.state);
  const prog = $("state-progress");
  let label = "Waiting for a request", detail = "", pct = 0;
  if (live.state === "reading") {
    label = "Reading prompt";
    prog.dataset.tone = "info";
    if (live.prompt_total) {
      pct = (100 * live.prompt_read) / live.prompt_total;
      detail = `${fmt(live.prompt_read)} / ${fmt(live.prompt_total)} tokens · ${fmt(pct)}%`;
    } else {
      detail = `${fmt(live.prompt_tokens)} tokens`;
    }
  } else if (live.state === "generating") {
    label = live.phase ? live.phase[0].toUpperCase() + live.phase.slice(1) : "Generating";
    delete prog.dataset.tone;
    pct = live.max_tokens ? Math.min(100, (100 * live.generated) / live.max_tokens) : 0;
    detail = `${fmt(live.generated)} tokens · ${fmt(live.tok_s, 1)} tok/s`;
  } else if (last) {
    delete prog.dataset.tone;
    detail = `last: ${fmt(last.output_tokens)} tokens${last.decode_tok_s ? ` at ${fmt(last.decode_tok_s, 1)} tok/s` : ""}`;
  }
  $("state-label").textContent = label;
  $("state-detail").textContent = detail;
  $("state-bar").style.width = `${pct}%`;

  // the eight cards
  const speed = live.state === "generating" ? live.tok_s : last ? last.decode_tok_s : null;
  setMetric("speed", speed == null ? null : fmt(speed, 1), "t/s",
            live.state === "generating" ? "Decode now" : last ? "Decode last request" : "Decode");
  const prefill = live.state !== "idle" ? live.prefill_tok_s_mean
                : last && last.prompt_ms > 0 ? Math.max(0, last.prompt_tokens - (last.reused || 0)) / (last.prompt_ms / 1000) : null;
  setMetric("prefill", prefill == null ? null : fmt(prefill), "t/s",
            live.state === "reading" ? "Prefill now" : live.state === "generating" ? "Prefill this request" : last ? "Prefill last request" : "Prefill");
  spark("sp-speed", h.tok_s);
  spark("sp-prefill", h.prefill_tok_s_mean);
  // a model split across several cards (issue #112): the cards show their total / mean / hottest, and each card's own
  const per = (f) => (hw.gpus || []).map((g) => `GPU ${g.index} ${f(g)}`).join(" · ");
  const multi = (hw.gpus || []).length > 1;
  setMetric("gpu", hw.gpu_util == null ? null : fmt(hw.gpu_util), "%",
            multi ? per((g) => (g.util == null ? "–" : `${fmt(g.util)}%`)) : st.gpu_name || (st.gpu_note ? "not available" : ""));
  spark("sp-gpu", h.gpu_util, 100);
  setMetric("vram", hw.gpu_mem_used == null ? null : gb(hw.gpu_mem_used), hw.gpu_mem_total ? `/ ${gb(hw.gpu_mem_total, 0)} GB` : "GB",
            multi ? per((g) => (g.mem_used == null ? "–" : `${gb(g.mem_used)} GB`))
                  : eng.expert_slots ? `${fmt(eng.expert_slots)} experts cached` : (st.gpu_note ? "not available on Windows AMD yet" : ""));
  spark("sp-vram", h.gpu_mem_used, hw.gpu_mem_total);
  setMetric("temp", hw.gpu_temp == null ? null : fmt(hw.gpu_temp), "°C",
            multi ? per((g) => (g.temp == null ? "–" : `${fmt(g.temp)}°`)) : "");
  spark("sp-temp", h.gpu_temp, 90);
  setMetric("power", hw.gpu_power == null ? null : fmt(hw.gpu_power), "W", hw.gpu_power_limit ? `of ${fmt(hw.gpu_power_limit)} W limit` : "");
  spark("sp-power", h.gpu_power, hw.gpu_power_limit);
  const gen = hw.gpu_pcie_gen_max || hw.gpu_pcie_gen;
  setMetric("pcie", gen ? `Gen${gen}` : null, hw.gpu_pcie_width ? `x${hw.gpu_pcie_width}` : "",
            hw.gpu_pcie_rx_mb == null ? "" : `to GPU ${fmt(hw.gpu_pcie_rx_mb, hw.gpu_pcie_rx_mb < 10 ? 1 : 0)} MB/s` +
            (hw.gpu_pcie_gen && gen && hw.gpu_pcie_gen < gen ? ` · idle Gen${hw.gpu_pcie_gen}` : ""));
  spark("sp-pcie", h.gpu_pcie_rx_mb);
  setMetric("cpu", hw.cpu == null ? null : fmt(hw.cpu), "%", st.threads ? `${st.cores ? `${st.cores} cores · ` : ""}${st.threads} threads` : "");
  spark("sp-cpu", h.cpu, 100);
  if (hw.disk_read_mb == null) {
    setMetric("disk", null, "", st.psutil ? "" : "needs psutil (setup installs it)");
  } else {
    const big = hw.disk_read_mb >= 1000;
    setMetric("disk", big ? fmt(hw.disk_read_mb / 1024, 2) : fmt(hw.disk_read_mb, hw.disk_read_mb < 10 ? 1 : 0), big ? "GB/s" : "MB/s",
              hw.disk_write_mb == null ? "" : `write ${fmt(hw.disk_write_mb, 1)} MB/s`);
  }
  spark("sp-disk", h.disk_read_mb);

  // context fill: the running request, else the last one
  const ctx = eng.max_context || 0;
  let used = 0;
  if (live.state !== "idle") used = (live.prompt_tokens || 0) + (live.generated || 0);
  else if (last) used = (last.prompt_tokens || 0) + (last.output_tokens || 0);
  const frac = ctx ? Math.min(1, used / ctx) : 0;
  $("ctx-fill").setAttribute("stroke-dasharray", `${(235.6 * frac).toFixed(1)} 314.2`);
  $("ctx-fill").style.opacity = 235.6 * frac >= 3 ? "1" : "0";         // a near-zero arc would draw just its round cap
  $("ctx-pct").textContent = `${Math.round(frac * 100)}%`;
  $("ctx-sub").textContent = ctx ? `${kfmt(used)} / ${ctxfmt(ctx)}` : "–";
  const cacheBytes = (eng.expert_cache_mib || 0) * 1048576;
  $("slots-text").textContent = eng.expert_slots ? `${fmt(eng.expert_slots)} · ${gb(cacheBytes)} GB` : "–";
  $("slots-bar").style.width = hw.gpu_mem_total ? `${Math.min(100, (100 * cacheBytes) / hw.gpu_mem_total)}%` : "0%";
  $("ram-text").textContent = hw.ram_total ? `${gb(hw.ram_used)} / ${gb(hw.ram_total, 0)} GB` : "–";
  const ramPct = hw.ram_total ? (100 * hw.ram_used) / hw.ram_total : 0;
  $("ram-bar").style.width = `${ramPct}%`;
  if (ramPct > 92) $("ram-progress").dataset.tone = "danger"; else delete $("ram-progress").dataset.tone;
  $("temp-text").textContent = hw.gpu_temp == null ? "–" : `${fmt(hw.gpu_temp)} °C`;
  $("temp-bar").style.width = hw.gpu_temp == null ? "0%" : `${Math.min(100, hw.gpu_temp)}%`;

  // recent requests
  const body = $("req-body");
  if (!requests.length) {
    body.innerHTML = `<tr><td colspan="9" class="muted">No requests yet</td></tr>`;
  } else {
    const badge = {stop: ["", "Done"], length: ["", "Max tokens"], cancel: ["st-badge--queued", "Stopped"],
                   disconnect: ["st-badge--queued", "Closed"], error: ["st-badge--error", "Error"]};
    body.innerHTML = requests.slice(0, reqShowAll ? requests.length : 12).map((r) => {
      const [cls, text] = badge[r.finish] || ["", r.finish || "–"];
      const t = new Date(r.time * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
      const proj = r.projection == null ? "" : ` <span class="st-badge${r.projection ? " st-badge--reading" : ""}" title="experimental speed projection ${r.projection ? "on" : "off"}">${r.projection ? "ESP" : "stock"}</span>`;
      // #588: the VRAM share; the PCIe share (--pcie-frac) beside it when there is one
      const hit = r.hit_rate == null ? "–" : `${(r.hit_rate * 100).toFixed(1)}%` +
        (r.pcie_share ? ` <span class="muted" title="routed experts the GPU read over PCIe (--pcie-frac) or another GPU computed">+${(r.pcie_share * 100).toFixed(1)}% PCIe</span>` : "");
      // Reused tokens are not prefetched again. Match the Monitor's existing Prefill metric.
      const fresh = r.prompt_tokens == null ? null : Math.max(0, r.prompt_tokens - (r.reused || 0));
      const prefillRate = fresh > 0 && r.prompt_ms > 0 ? fresh / (r.prompt_ms / 1000) : null;
      return `<tr><td>${esc(t)}</td><td><span class="st-badge ${cls}">${esc(text)}</span>${proj}</td><td class="num">${fmt(r.prompt_tokens)}</td>
        <td class="num">${fmt(r.reused)}</td><td class="num">${fmt(r.output_tokens)}</td><td class="num">${fmt(prefillRate)}</td><td class="num">${fmt(r.decode_tok_s, 1)}</td>
        <td class="num">${hit}</td><td class="num">${fmt(r.duration_s, 1)} s</td></tr>`;
    }).join("");
  }
  const all = $("req-all");
  kept = kept == null ? requests.length : kept;
  all.hidden = kept <= 12;
  all.textContent = reqShowAll ? "Show fewer" : `Show all (${kept})`;
  $("req-wrap").classList.toggle("all", reqShowAll);
  $("req-totals").textContent = renderTotals(totals);
}

function facts(el, rows) {
  el.innerHTML = rows.filter((r) => r[1] != null && r[1] !== "").map(([k, v, copy]) =>
    `<dt>${esc(k)}</dt><dd>${copy ? `<code>${esc(v)}</code><button class="st-btn st-btn--icon" data-copy="${esc(v)}" aria-label="Copy">${icon("copy")}</button>` : esc(v)}</dd>`).join("");
}
// INFO cvec=project:4-44[:singleL] | add:A-B | 0
function projectionText(c) {
  if (!c || c === "0" || c === 0) return null;
  const [mode, range, single] = String(c).split(":");
  const [a, b] = (range || "").split("-");
  return `${mode === "project" ? "Projection" : "Additive"} control vector on layers ${a}–${b}` +
         `${single ? ` (layer ${single.replace("single", "")}'s direction)` : ""}. Per chat in Sampling. Its package ` +
         "describes the vector as a refusal-direction projection; measure the speed yourself";
}
function renderAbout(eng, hw, st) {
  const kv = {int8: "8-bit", q4_0: "4-bit (Hadamard-rotated)", fp16: "16-bit"}[eng.kv] || eng.kv;
  facts($("facts-engine"), [
    ["Model", eng.model],
    ["Engine", eng.version ? `v${eng.version}` : "built from source"],
    ["Context", eng.max_context ? `${fmt(eng.max_context)} tokens` : null],
    ["KV cache", kv ? `${kv}${eng.kv_resident ? `, streamed: ${fmt(eng.kv_resident)} positions per layer in VRAM, the rest in RAM` : ", all in VRAM"}` : null],
    ["Experts in VRAM", eng.expert_slots ? `${fmt(eng.expert_slots)} (${gb((eng.expert_cache_mib || 0) * 1048576)} GB)` : null],
    ["Speculation", eng.spec ? `MTP drafts up to ${Math.max(0, (eng.mtp_max || eng.spec) - 1)} tokens${eng.lookup ? ", prompt lookup on" : ""}` : null],
    ["Images", eng.images ? "on" : "off"],
    ["Experimental speed projection", projectionText(eng.cvec)],
  ]);
  facts($("facts-hw"), [
    ["GPU", st.gpu_name ? `${st.gpu_name}${hw.gpu_mem_total ? `, ${gb(hw.gpu_mem_total, 0)} GB` : ""}` : (st.gpu_note || "not readable (NVML)")],
    ["CPU", st.cpu_name ? `${st.cpu_name}${st.threads ? `, ${st.threads} threads` : ""}` : null],
    ["RAM", hw.ram_total ? `${gb(hw.ram_total, 0)} GB` : null],
  ]);
  const base = location.origin;
  facts($("facts-api"), [
    ["OpenAI base URL", `${base}/v1`, true],
    ["Anthropic base URL", base, true],
    ["Model name", eng.model, true],
  ]);
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-copy]");
  if (b) copyText(b.dataset.copy, b);
});
$("req-all").addEventListener("click", () => { reqShowAll = !reqShowAll; if (lastMetrics) render(lastMetrics); });

// ------------------------------------------------------------------ MCP servers (GET /mcp)
// Tools from the MCP servers in the run config: the chat offers them to the model (opt-in per request,
// "strata_mcp": true, which only this page sends); the Monitor lists the servers and what they offer.
let mcpInfo = {servers: [], tools: 0}, mcpRetry = null;
async function loadMcp() {
  try {
    const r = await fetch("mcp", {headers: headers()});
    if (!r.ok) return;
    mcpInfo = await r.json();
  } catch (e) { return; /* an older server: no MCP */ }
  renderMcp();
  clearTimeout(mcpRetry);                          // right after the start, servers may still be starting (npx downloads)
  if ((mcpInfo.servers || []).some((s) => s.status === "starting")) mcpRetry = setTimeout(loadMcp, 3000);
}
const MCP_STATE = {ready: ["st-badge--generating", "Connected"], starting: ["st-badge--reading", "Starting"],
                   failed: ["st-badge--error", "Failed"], stopped: ["st-badge--queued", "Stopped"], idle: ["", "Waiting"]};
function renderMcp() {
  const servers = mcpInfo.servers || [];
  $("mcp-card").hidden = !servers.length;
  $("mcp-row").hidden = !servers.length;
  const ready = servers.filter((s) => s.status === "ready" || s.status === "stopped");
  $("mcp-sum").textContent = servers.length ? `${fmt(mcpInfo.tools)} tools · ${ready.length} of ${servers.length} servers connected` : "";
  $("mcp-row-sub").textContent = mcpInfo.tools ? `${fmt(mcpInfo.tools)} tools from ${ready.map((s) => s.name).join(", ")}; the model calls them when it decides to`
                                               : "no server is connected yet (see the Monitor)";
  $("mcp-list").innerHTML = servers.map((s) => {
    const [cls, text] = MCP_STATE[s.status] || ["", s.status];
    const info = s.info && s.info.name ? ` · ${s.info.name}${s.info.version ? ` ${s.info.version}` : ""}` : "";
    return `<div class="mcp-server"><div class="mcp-server__head"><span class="st-badge ${cls}">${esc(text)}</span>` +
      `<strong>${esc(s.name)}</strong><span class="muted small">${esc(s.transport)} · ${fmt(s.tools.length)} tools${esc(info)}</span></div>` +
      (s.error ? `<div class="msg-error">${esc(s.error)}</div>` : "") +
      (s.tools.length ? `<div class="mcp-server__tools">${s.tools.map((t) => `<span class="chip" title="${esc(t.description || "")}">${esc(t.tool)}</span>`).join("")}</div>` : "") +
      `</div>`;
  }).join("");
}

// ------------------------------------------------------------------ Model settings (GET / POST /config, #564)
// A few documented keys of the run config (strata-<model>.json), for every client, from the next start on.  The
// server lists them, checks every value and keeps every other key of the file as it is.
let cfgKeys = [];
async function loadConfig() {
  let r;
  try { r = await fetch("config", {headers: headers()}); } catch (e) { return; }
  if (!r.ok) { $("cfg-card").hidden = true; return; }       // no run config, an older server, or no key yet
  const c = await r.json();
  cfgKeys = c.keys || [];
  $("cfg-file").textContent = c.file || "";
  $("cfg-form").innerHTML = cfgKeys.map((k, i) => {
    const id = `cfg-${i}`, v = k.value;
    let input;
    if (k.kind === "bool" || k.kind === "enum") {
      const opts = k.kind === "bool" ? [["true", "on"], ["false", "off"]] : k.choices.map((x) => [x, x]);
      const cur = v == null ? "" : String(v);
      input = `<select class="st-input" id="${id}"><option value=""${cur === "" ? " selected" : ""}>default</option>` +
        opts.map(([val, text]) => `<option value="${esc(val)}"${cur === val ? " selected" : ""}>${esc(text)}</option>`).join("") + `</select>`;
    } else {
      const text = v == null ? "" : Array.isArray(v) ? v.join(", ") : String(v);
      input = `<input class="st-input" id="${id}" ${k.kind === "number" ? 'type="number" step="any" min="0"' : 'type="text"'} ` +
        `value="${esc(text)}" placeholder="default" autocomplete="off">`;
    }
    return `<label for="${id}" title="${esc(k.help)}">${esc(k.help)}<code>${esc(k.key)}</code></label>${input}`;
  }).join("");
  $("cfg-card").hidden = false;
}
function configValue(k, el) {
  const s = el.value.trim();
  if (s === "") return null;
  if (k.kind === "bool") return s === "true";
  if (k.kind === "number") return Number(s);
  return s;                                         // enum, or names (the server splits them at commas)
}
$("cfg-save").addEventListener("click", async () => {
  const set = {};
  cfgKeys.forEach((k, i) => {
    const v = configValue(k, $(`cfg-${i}`));
    const old = Array.isArray(k.value) ? k.value.join(", ") : k.value;
    if (JSON.stringify(v) !== JSON.stringify(old ?? null)) set[k.key] = v;
  });
  if (!Object.keys(set).length) { $("cfg-msg").textContent = "Nothing changed."; return; }
  try {
    const r = await fetch("config", {method: "POST", headers: headers(true), body: JSON.stringify({set})});
    const b = await r.json();
    if (!r.ok) throw new Error((b.error || {}).message || `HTTP ${r.status}`);
    $("cfg-msg").textContent = b.changed.length
      ? `Saved (${b.changed.join(", ")}); the earlier file is ${b.file}.bak. Start the model again to use it.` : "Nothing changed.";
    loadConfig();
  } catch (e) {
    $("cfg-msg").textContent = "";
    toast("error", "Not saved", String(e.message || e), 6000);
  }
});

// ------------------------------------------------------------------ Markdown (escaped first, then formatted)
function inline(s) {
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  s = esc(s)
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*([^*\n]+)\*(?![*\w])/g, "$1<em>$2</em>")
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code class="inline">${esc(codes[+i])}</code>`);
}
function codeBlock(lang, code) {
  return `<div class="st-code"><div class="st-code__head"><span>${esc(lang || "code")}</span>` +
    `<button class="st-btn st-btn--icon" data-code-copy aria-label="Copy code">${icon("copy")}</button></div>` +
    `<pre><code>${esc(code)}</code></pre></div>`;
}
function blocks(text) {
  const out = [], lines = text.split("\n");
  let para = [], list = null;
  const flushPara = () => { if (para.length) out.push(`<p>${para.map(inline).join("<br>")}</p>`); para = []; };
  const flushList = () => { if (list) out.push(`<${list.tag}>${list.items.map((i) => `<li>${inline(i)}</li>`).join("")}</${list.tag}>`); list = null; };
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    let m;
    if (!l.trim()) { flushPara(); flushList(); continue; }
    if ((m = l.match(/^(#{1,6})\s+(.*)$/))) { flushPara(); flushList(); out.push(`<${m[1].length <= 2 ? "h3" : "h4"}>${inline(m[2])}</${m[1].length <= 2 ? "h3" : "h4"}>`); continue; }
    if (/^\s*([-*_])\s*\1\s*\1[\s\1]*$/.test(l)) { flushPara(); flushList(); out.push("<hr>"); continue; }
    if ((m = l.match(/^>\s?(.*)$/))) { flushPara(); flushList(); out.push(`<blockquote>${inline(m[1])}</blockquote>`); continue; }
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      flushPara(); flushList();
      const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      let html = `<table><thead><tr>${cells(l).map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>`;
      i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) html += `<tr>${cells(lines[i++]).map((c) => `<td>${c}</td>`).join("")}</tr>`;
      i--;
      out.push(html + "</tbody></table>");
      continue;
    }
    if ((m = l.match(/^\s*(?:[-*+]|(\d+)[.)])\s+(.*)$/))) {
      flushPara();
      const tag = m[1] ? "ol" : "ul";
      if (!list || list.tag !== tag) { flushList(); list = {tag, items: []}; }
      list.items.push(m[2]);
      continue;
    }
    if (list && /^\s{2,}\S/.test(l)) { list.items[list.items.length - 1] += " " + l.trim(); continue; }
    flushList();
    para.push(l);
  }
  flushPara(); flushList();
  return out.join("");
}
function markdown(text) {
  let html = "", rest = text;
  for (;;) {
    const m = rest.match(/(^|\n)```([^\n`]*)\n/);
    if (!m) { html += blocks(rest); break; }
    html += blocks(rest.slice(0, m.index));
    rest = rest.slice(m.index + m[0].length);
    const end = rest.match(/(^|\n)```[ \t]*(\n|$)/);
    if (!end) { html += codeBlock(m[2].trim(), rest); break; }         // still streaming
    html += codeBlock(m[2].trim(), rest.slice(0, end.index));
    rest = rest.slice(end.index + end[0].length);
  }
  return html;
}

// ------------------------------------------------------------------ Chat
const DEFAULTS = {thinking: "high", temperature: 0.6, top_p: 0.95, top_k: 20, max: "", seed: "", show: true, esp: true, mcp: true};
let settings = {...DEFAULTS, ...store.get("sampling", {})};
let messages = store.get("chat", []);
let attachments = [];                 // {name, url}
let busy = null;                      // {controller, msg}

function saveChat() {
  store.set("chat", messages.map((m) => ({...m, images: (m.images || []).map((i) => ({name: i.name})),
                                           videos: (m.videos || []).map((v) => ({name: v.name})),
                                           files: (m.files || []).map((f) => ({name: f.name}))})));
}
function timeStr(t) { return new Date(t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}); }

function msgEl(m, i) {
  const el = document.createElement("div");
  el.className = `st-msg st-msg--${m.role}`;
  el.dataset.i = i;
  if (m.role === "user") {
    if (m.files && m.files.length) {
      const wrap = document.createElement("div");
      wrap.className = "msg-images";
      for (const f of m.files) {
        const c = document.createElement("span");
        c.className = "chip";
        c.innerHTML = icon("attach", "st-icon st-icon--sm");
        c.append(f.name);
        wrap.appendChild(c);
      }
      el.appendChild(wrap);
    }
    if (m.videos && m.videos.length) {
      const wrap = document.createElement("div");
      wrap.className = "msg-images";
      for (const v of m.videos) {
        const c = document.createElement("span");
        c.className = "chip";
        c.innerHTML = icon("attach", "st-icon st-icon--sm");
        c.append(v.name || "video");
        if (v.url) { c.style.cursor = "zoom-in"; c.title = "Click to play"; c.onclick = () => openMedia(v.url, v.name, "video"); }
        wrap.appendChild(c);
      }
      el.appendChild(wrap);
    }
    if (m.images && m.images.length) {
      const wrap = document.createElement("div");
      wrap.className = "msg-images";
      for (const im of m.images) {
        if (im.url) {
          const img = document.createElement("img");
          img.src = im.url; img.alt = im.name || "image";
          img.style.cursor = "zoom-in"; img.title = "Click to open";
          img.onclick = () => openMedia(im.url, im.name, "image");
          wrap.appendChild(img);
        } else { const c = document.createElement("span"); c.className = "chip"; c.innerHTML = icon("image", "st-icon st-icon--sm"); c.append(im.name || "image"); wrap.appendChild(c); }
      }
      el.appendChild(wrap);
    }
    if (m.notice) {
      const nt = document.createElement("div");
      nt.textContent = m.notice;
      nt.style.cssText = "margin:6px 0;padding:8px 12px;border-radius:8px;font-size:13px;line-height:1.5;"
        + "background:rgba(255,196,0,.12);border:1px solid rgba(255,196,0,.4);color:#f0c674;max-width:520px;margin-left:auto";
      el.appendChild(nt);
    }
    const b = document.createElement("div");
    b.className = "st-bubble";
    b.textContent = m.text;
    el.appendChild(b);
    const meta = document.createElement("div");
    meta.className = "st-msg__meta";
    meta.textContent = `You · ${timeStr(m.time)}`;
    el.appendChild(meta);
  } else {
    el.innerHTML = `<details class="st-collapse think" hidden><summary>${icon("thinking", "st-icon st-icon--sm")}<span class="think-title"></span>` +
      `${icon("chevron", "st-icon st-icon--sm st-chev")}</summary><div class="st-collapse__body thinking"></div></details>` +
      `<div class="st-bubble"></div><div class="st-msg__meta"><span class="meta-text"></span>` +
      `<button class="st-btn st-btn--icon" data-msg-copy aria-label="Copy the answer" title="Copy">${icon("copy")}</button></div>`;
    updateAssistant(el, m, false);
  }
  return el;
}
// One MCP tool call in the answer: a compact block (name, state, a one-line preview) that opens to the arguments and
// the result as the model read it.  Its body is built only while open: a result can be 20,000 characters.
const TOOL_STATE = {writing: ["st-badge--reading", "Writing"], running: ["st-badge--generating", "Running"], done: ["", "Done"],
                    error: ["st-badge--error", "Error"], skipped: ["st-badge--queued", "Not run"]};
function toolHtml(t, k) {
  const [cls, label] = TOOL_STATE[t.state] || ["", t.state];
  const args = t.arguments == null ? "" : JSON.stringify(t.arguments, null, 2);
  const preview = t.result != null ? t.result : args.replace(/\s+/g, " ");
  let body = "";
  if (t.open) {
    body = `<div class="tool-call__label">Arguments</div><pre class="tool-call__pre">${esc(args || "(being written)")}</pre>`;
    if (t.result != null) {
      body += `<div class="tool-call__label">${t.ok ? "Result" : "Error"}${t.chars ? ` · ${fmt(t.chars)} characters` : ""}` +
              `${t.truncated ? ", cut for the model" : ""}</div><pre class="tool-call__pre">${esc(t.result)}</pre>`;
    }
  }
  return `<details class="st-collapse tool-call" data-tool="${k}" data-state="${esc(t.state)}"${t.open ? " open" : ""}>` +
    `<summary>${icon("tool", "st-icon st-icon--sm")}<span class="tool-call__name" title="${esc(t.name || "")}">${esc(t.tool || t.name || "tool")}</span>` +
    (t.server ? `<span class="muted small">${esc(t.server)}</span>` : "") +
    `<span class="tool-call__preview muted">${esc(preview.slice(0, 200))}</span>` +
    `<span class="st-badge ${cls}">${esc(label)}</span>${t.ms != null && t.state !== "skipped" ? `<span class="muted small">${fmt(t.ms / 1000, 1)} s</span>` : ""}` +
    `${icon("chevron", "st-icon st-icon--sm st-chev")}</summary><div class="st-collapse__body">${body}</div></details>`;
}
// the answer's text with the tool blocks where the model called them
function answerHtml(m) {
  if (!m.tools || !m.tools.length) return markdown(m.text || "");
  let html = "", pos = 0;
  m.tools.forEach((t, k) => {
    const at = Math.min(Math.max(t.at || 0, pos), m.text.length);
    if (at > pos) html += markdown(m.text.slice(pos, at));
    pos = at;
    html += toolHtml(t, k);
  });
  return html + markdown(m.text.slice(pos));
}
// a tool event from the stream (the `strata_mcp` field of a chunk)
function onTool(m, x) {
  if (x.event === "limit") { m.limit = x.max_rounds; return; }
  m.tools = m.tools || [];
  let t = m.tools.find((y) => y.id === x.id);
  if (!t) { t = {id: x.id, name: x.name, at: m.text.length, rat: m.reasoning.length, state: "writing"}; m.tools.push(t); }
  if (x.event === "call") {
    Object.assign(t, {name: x.name, server: x.server, tool: x.tool, arguments: x.arguments, round: x.round, state: "running"});
  } else if (x.event === "result") {
    Object.assign(t, {result: x.text, ok: x.ok, chars: x.chars, truncated: x.truncated, ms: x.ms,
                      state: x.skipped ? "skipped" : x.ok ? "done" : "error"});
  }
}
function updateAssistant(el, m, streaming) {
  const det = el.querySelector("details.think");
  if (m.reasoning) {
    det.hidden = false;
    const thinkingNow = streaming && !m.text;
    el.querySelector(".think-title").textContent = thinkingNow ? "Thinking…" :
      m.thinkSecs != null ? `Thought for ${fmt(m.thinkSecs, 1)} s` : "Thoughts";
    const body = el.querySelector(".thinking");
    if (det.open || thinkingNow) body.textContent = m.reasoning;
    else body.dataset.pending = "1";
    // open while it streams (if wanted), closed once the answer starts - unless the user toggled it themselves
    if (thinkingNow && settings.show && !det.dataset.touched && !det.open) { det._auto = true; det.open = true; }
    if (!thinkingNow && det.open && !det.dataset.touched) { det._auto = true; det.open = false; }
  }
  const bubble = el.querySelector(".st-bubble");
  if (m.error) {
    bubble.innerHTML = `<div class="msg-error"></div>`;
    bubble.firstChild.textContent = m.error;
  } else if (!m.text && streaming && !(m.tools && m.tools.length)) {
    bubble.innerHTML = m.reasoning ? `<span class="muted cursor">Writing</span>` : `<span class="cursor"></span>`;
  } else {
    bubble.innerHTML = answerHtml(m);
    if (streaming) bubble.classList.add("cursor"); else bubble.classList.remove("cursor");
  }
  el.querySelector(".meta-text").textContent = m.meta || (streaming ? "" : m.stopped ? "Stopped" : "");
  el.querySelector("[data-msg-copy]").hidden = streaming || !m.text;
}
function renderChat() {
  const chat = $("chat");
  chat.querySelectorAll(".st-msg").forEach((e) => e.remove());
  $("chat-empty").hidden = messages.length > 0;
  messages.forEach((m, i) => chat.appendChild(msgEl(m, i)));
  scrollDown(true);
}
function nearBottom() { const s = $("chat-scroll"); return s.scrollHeight - s.scrollTop - s.clientHeight < 120; }
function scrollDown(force) {
  const s = $("chat-scroll");
  if (force || nearBottom()) {
    // Wait for DOM render to finish, then force scroll to bottom
    requestAnimationFrame(() => {
      s.scrollTop = s.scrollHeight;
      // Double check after fonts/images load
      setTimeout(() => s.scrollTop = s.scrollHeight, 50);
    });
  }
}

$("chat").addEventListener("click", (e) => {
  const cc = e.target.closest("[data-code-copy]");
  if (cc) { copyText(cc.closest(".st-code").querySelector("pre").textContent, cc); return; }
  const mc = e.target.closest("[data-msg-copy]");
  if (mc) { const i = +mc.closest(".st-msg").dataset.i; copyText(messages[i].text, mc); return; }
  // a tool block: its open state lives in the message (the answer is rebuilt while it streams), so the click sets it
  const sum = e.target.closest(".tool-call > summary");
  if (sum) {
    e.preventDefault();
    const el = sum.closest(".st-msg"), m = messages[+el.dataset.i], t = m && m.tools && m.tools[+sum.parentElement.dataset.tool];
    if (!t) return;
    t.open = !t.open;
    updateAssistant(el, m, !!busy && busy.msg === m);
  }
});
$("chat").addEventListener("toggle", (e) => {
  const d = e.target;
  if (d.tagName !== "DETAILS" || !d.classList.contains("think")) return;
  if (d._auto) { d._auto = false; return; }          // our own open/close, not the user's
  d.dataset.touched = "1";
  const body = d.querySelector(".thinking");
  if (d.open && body.dataset.pending) { body.textContent = messages[+d.closest(".st-msg").dataset.i].reasoning; delete body.dataset.pending; }
}, true);

function apiMessages() {
  const out = [];
  // Inject current date + web search capability
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")} (${["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"][now.getDay()]})`;
  out.push({role: "system", content: `Today is ${today}. You are the BSAI assistant running locally on this PC. Reply in the user's language (English by default). When an answer involves time, use this real date and never invent one.
If the user needs the latest news, the newest technology, or anything from the past week, you may emit a single line: SEARCH: keywords (short keywords), and the system will run a Bing search and hand you the results to base your answer on. Never invent last-week information - when unsure, use SEARCH.`});
  for (const m of messages) {
    if (m.role === "user") {
      const imgs = caps.images ? (m.images || []).filter((i) => i.url) : [];
      const vids = caps.video ? (m.videos || []).filter((v) => v.dataUrl) : [];
      let text = userText(m);
      // 纯文本引擎上挂过图：告诉模型"图没送到你这里"，免得它张口就说用户没上传
      if (!caps.images && (m.images || []).length) {
        text += `\n\n[System note: the user attached ${m.images.length} image(s), but this engine is text only, so the images were NOT delivered to you. `
          + `Do not claim the user sent no image; say plainly that you cannot see them unless a vision model is loaded.]`;
      }
      const parts = [{type: "text", text}];
      // Basalt 原生视频：引擎自己用 FFmpeg 采样（默认 2 fps，4–768 帧），比浏览器抓 3 帧强得多。
      // max_frames 由时长和上下文预算算出来：8192 上下文的引擎一帧视频就会把回复空间吃光。
      for (const v of vids) {
        const part = {type: "video_url", video_url: {url: v.dataUrl}};
        if (v.maxFrames) part.max_frames = v.maxFrames;
        parts.push(part);
      }
      for (const i of imgs) parts.push({type: "image_url", image_url: {url: i.url}});
      out.push({role: "user", content: parts.length > 1 ? parts : text});
    } else if (!(busy && busy.msg === m)) {            // the answer being asked for now is not history yet
      out.push(...assistantMessages(m));
    }
  }
  return out;
}
// An answer that used MCP tools goes back as the model wrote it: per round the text before the calls, the calls and
// their results (as the model read them), then the rest - so the next question can build on what the tools found.
function assistantMessages(m) {
  const ran = (m.tools || []).filter((t) => t.round != null && t.result != null && t.state !== "skipped");
  // #1392: a turn with no answer text (only reasoning, a stop before the first content token, or an error) still goes
  // back as an assistant turn, so the history keeps alternating and a reasoning model sees that it already answered.
  // The server leaves such a turn out of the prompt itself (serve/frontend.py, #843); reasoning_content rides along.
  if (!ran.length) {
    const msg = {role: "assistant", content: m.text || ""};
    if (!m.text && m.reasoning) msg.reasoning_content = m.reasoning;
    return [msg];
  }
  const out = [];
  let pos = 0;
  for (const r of [...new Set(ran.map((t) => t.round))]) {
    const calls = ran.filter((t) => t.round === r);
    const at = Math.min(Math.max(pos, calls[0].at || 0), m.text.length);
    out.push({role: "assistant", content: m.text.slice(pos, at).trim(),
              tool_calls: calls.map((t) => ({id: t.id, type: "function", function: {name: t.name, arguments: JSON.stringify(t.arguments || {})}}))});
    for (const t of calls) out.push({role: "tool", tool_call_id: t.id, content: t.result});
    pos = at;
  }
  const rest = m.text.slice(pos).trim();
  if (rest) out.push({role: "assistant", content: rest});
  return out;
}

// 引擎报 "prompt (N tokens) leaves no room to answer in the context (M)" 时，
// 先砍视频帧（每帧上百 token），帧到底了再压回答长度；返回 false 表示没得救了。
// 引擎从不截断请求，所以超上下文只能由这里主动瘦身，不然用户就只看到一行红字。
function fitToContext(body, m, errText) {
  const hit = /context window[^(]*\((\d+)\s*tokens\)[^(]*\((\d+)\)/i.exec(errText || "");
  const promptTok = hit ? +hit[1] : 0, ctxTok = hit ? +hit[2] : 0;
  if (ctxTok > 0) { caps.ctx = ctxTok; health.max_context = ctxTok; }
  let videos = 0, frames = 0;
  for (const msg of body.messages) {
    if (msg.role !== "user" || !Array.isArray(msg.content)) continue;
    for (const p of msg.content) {
      if (p.type !== "video_url") continue;
      p.max_frames = Math.max(4, Math.floor((p.max_frames || 64) / 2));
      frames = p.max_frames;
      videos++;
    }
  }
  m.text = ""; m.reasoning = ""; m.thinkSecs = null;
  if (videos && frames > 4) {
    body.max_tokens = Math.max(512, Math.min(body.max_tokens, Math.floor((caps.ctx || 8192) * 0.45)));
    m.meta = `${frames} video frames`;
    return true;
  }
  const room = ctxTok && promptTok ? ctxTok - promptTok - 128 : 0;
  if (room >= 512) { body.max_tokens = room; m.meta = `answer capped at ${room} tokens`; return true; }
  return false;
}

function setBusy(on) {
  $("stop-btn").hidden = !on;
  $("send-btn").disabled = on;
  $("composer-hint").textContent = on ? "" : "Shift+Enter: new line";
}

async function send(autoText, searchDepth = 0) {
  // autoText: a follow-up the page writes itself (the web-search results). send() used to read the composer only,
  // so that follow-up hit the "nothing typed" guard and returned - the answer stalled right after "searching the web".
  const auto = autoText != null;
  const text = (auto ? String(autoText) : $("input").value).trim();
  if ((!text && !attachments.length) || busy) return;
  // 附件一来就强制重探一次能力：切模型后 health 可能还是上一个引擎的旧值
  if (attachments.length) await refreshCaps(true);
  const imgsAttached = attachments.some((a) => a.kind === "image");
  messages.push({role: "user", text,
                 images: attachments.filter((a) => a.kind === "image"),
                 videos: attachments.filter((a) => a.kind === "video"),
                 files: attachments.filter((a) => a.kind === "file"),
                 notice: (!caps.images && imgsAttached)
                   ? `⚠️ 当前模型（${caps.model || health.model || "this model"}）这一档没有开视觉通道（health.images=false），图片没有发送给模型。`
                     + `模型看不到图不是它说谎，是它真的没收到；打开 BSAI_BASALT_VISION 或换视觉档再试。`
                   : "",
                 time: Date.now()});
  if (!caps.images && imgsAttached) {
    toast("warn", "Picture not sent", "This model has no vision channel: only the text of your message went to the model.");
  }
  attachments = [];
  if (!auto) {
    renderAttachments();
    $("input").value = "";
    autosize();
  }
  const m = {role: "assistant", text: "", reasoning: "", time: Date.now(), searchDepth};
  messages.push(m);
  renderChat();
  const el = $("chat").lastElementChild;
  const controller = new AbortController();
  busy = {controller, msg: m};
  setBusy(true);

  const body = {model: health.model, messages: apiMessages(), stream: true,
                reasoning_effort: settings.thinking};
  if (settings.temperature > 0) {
    Object.assign(body, {temperature: +settings.temperature, top_p: +settings.top_p, top_k: +settings.top_k});
  } else {
    body.temperature = 0;
  }
  if (settings.seed) body.seed = +settings.seed;
  body.max_tokens = +settings.max || 16384;  // Max output length for all models
  // 引擎从不截断：prompt + max_tokens 超过上下文就整单拒绝。这里先按上下文留足余量。
  if (caps.ctx) body.max_tokens = Math.max(256, Math.min(body.max_tokens, caps.ctx - Math.min(4096, Math.round(caps.ctx * 0.25))));
  // 慢引擎（DeepSeek 2bpw：路由专家在内存里跑，实测 0.8–2 tok/s，一张图 1-3 分钟，三帧 5-10 分钟）。
  // 以前这里把回答硬砍到 640 tokens，写歌/长文一律被截断；而且 server 侧 max_tokens 连 thinking 一起算，
  // 640 里先花掉一半思考、剩下的写两句就停（19:16 那首《归期》停在「** 【」就是这个）。
  // 现在只报时间预期，不再替用户砍答案：未显式设上限时给 4096，要更长改 Settings > Max output tokens。
  const slowEngine = /deepseek/i.test(String(caps.model || health.model || ""));
  if (slowEngine) {
    if (!settings.max && body.max_tokens > 4096) body.max_tokens = 4096;
    let pics = 0;
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "user") { pics = (messages[i].images || []).length; break; }
    }
    const mins = Math.max(1, Math.round(body.max_tokens / 60));   // 按 1 tok/s 粗估，思考也算在额度里
    if (pics > 1) {
      toast("info", "Slow engine",
            `${pics} frames on this engine take roughly ${pics * 2}-${pics * 3} minutes (the experts run from RAM). `
            + `Answer budget ${fmt(body.max_tokens)} tokens (~${mins} min at 1 tok/s). Keep the page open.`, 9000);
    } else if (body.max_tokens >= 1200) {
      toast("info", "Long answer on a slow engine",
            `Up to ${fmt(body.max_tokens)} tokens this turn (~${mins} min at ~1 tok/s, thinking counts too). `
            + "Press Stop any time — what is already written stays.", 9000);
    }
  }
  if (projectionLoaded()) body.experimental_speed_projection = !!settings.esp;
  if (settings.mcp !== false && mcpInfo.tools > 0) body.strata_mcp = true;   // this server may run MCP tools for it

  let firstAt = null, thinkStart = null, usage = null, frame = 0;
  const paint = () => { frame = 0; updateAssistant(el, m, true); scrollDown(true); };
  for (let attempt = 0; ; attempt++) {
  try {
    const r = await fetch("v1/chat/completions", {method: "POST", headers: headers(true), body: JSON.stringify(body),
                                                   signal: controller.signal});
    if (!r.ok) {
      let msg = `HTTP ${r.status}`;
      try { msg = (await r.json()).error.message || msg; } catch (e) { /* not json */ }
      if (r.status === 401) msg = "This server needs an API key: add it under About > Settings.";
      throw new Error(msg);
    }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line.startsWith("data:")) continue;              // ": keep-alive" comments while a long prompt is read
        const data = line.slice(5).trim();
        if (data === "[DONE]") continue;
        let j;
        try { j = JSON.parse(data); } catch (e) { continue; }
        if (j.error) throw new Error(j.error.message || "the engine reported an error");
        if (j.usage) usage = j.usage;
        if (j.strata_mcp) onTool(m, j.strata_mcp);
        const d = (j.choices && j.choices[0] && j.choices[0].delta) || {};
        const lastTool = m.tools && m.tools.length ? m.tools[m.tools.length - 1] : null;   // a new round after a tool
        if (d.reasoning_content) {
          if (!firstAt) firstAt = performance.now();
          if (!thinkStart) thinkStart = performance.now();
          if (lastTool && m.reasoning && lastTool.rat === m.reasoning.length) m.reasoning += "\n\n";
          m.reasoning += d.reasoning_content;
        }
        if (d.content) {
          if (!firstAt) firstAt = performance.now();
          if (thinkStart && m.thinkSecs == null) m.thinkSecs = (performance.now() - thinkStart) / 1000;
          if (lastTool && m.text && lastTool.at === m.text.length) m.text += "\n\n";
          m.text += d.content;
        }
        if (!frame) frame = requestAnimationFrame(paint);
      }
    }
    break;                       // the turn streamed to its end
  } catch (e) {
    if (e.name === "AbortError") { m.stopped = true; break; }
    // 上下文放不下：先砍视频帧，再压回答长度，最多重试两轮（引擎不截断，只能我们自己瘦身）
    if (attempt < 2 && /context window/i.test(e.message || "") && fitToContext(body, m, e.message)) {
      toast("info", "Refitting the request", `${m.meta || ""}Retrying with fewer video frames / shorter answer.`);
      continue;
    }
    m.error = e.message || String(e);
    toast("error", "The request failed", m.error, 6000);
    break;
  }
  }
  if (thinkStart && m.thinkSecs == null) m.thinkSecs = (performance.now() - thinkStart) / 1000;
  const n = usage ? usage.completion_tokens : null;
  if (n && firstAt) {
    const secs = (performance.now() - firstAt) / 1000;
    m.meta = `${fmt(n)} tokens${secs > 0.25 ? ` · ${fmt(n / secs, 1)} tok/s` : ""}${m.stopped ? " · stopped" : ""}` +
             (projectionLoaded() ? (settings.esp ? " · projection on" : " · projection off") : "");
    // 撞到 max_tokens 就明说：server 侧这个额度连 thinking 一起算，不说清楚用户只会以为模型自己写不下去
    if (!m.stopped && n >= body.max_tokens * 0.98) {
      m.cut = true;
      m.meta += ` · hit the ${fmt(body.max_tokens)}-token limit (cut)`;
      toast("warn", "Answer cut at the token limit",
            `This turn stopped at max_tokens = ${fmt(body.max_tokens)} (thinking counts toward it too). `
            + "Raise Settings > Max output tokens for longer answers, or press Stop and say \"continue\".", 9000);
    }
  } else if (m.stopped) {
    m.meta = "Stopped";
  }
  for (const t of m.tools || []) if (t.state === "writing" || t.state === "running") { t.state = "skipped"; t.ms = null; }
  const ran = (m.tools || []).filter((t) => t.state === "done" || t.state === "error").length;
  if (ran) m.meta = `${m.meta ? `${m.meta} · ` : ""}${ran} tool call${ran > 1 ? "s" : ""}`;
  if (m.limit) m.meta = `${m.meta || ""} · stopped at the limit of ${m.limit} tool rounds (mcp.max_rounds)`;
  busy = null;
  setBusy(false);
  if (frame) cancelAnimationFrame(frame);
  updateAssistant(el, m, false);
  saveChat();
  scrollDown();

  // Auto-detect SEARCH: command and run web search (max 2 rounds, 8s timeout)
  const searchMatch = !m.error && m.text.match(/^SEARCH:\s*(.+)$/m);
  if (searchMatch && !m.searchDone && m.searchDepth < 2) {
    const query = searchMatch[1].trim();
    m.text = m.text.replace(searchMatch[0], "🔍 Searching the web: " + query + " ...");
    m.searchDone = true;
    updateAssistant(el, m, false);
    scrollDown();
    let searchResult = "";
    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 8000);
      const resp = await fetch(`${MANAGER_URL}/api/websearch?q=${encodeURIComponent(query)}`, {signal: controller.signal});
      const data = await resp.json();
      clearTimeout(timeoutId);
      if (resp.ok && Array.isArray(data.results) && data.results.length) {
        searchResult = "[Web search results]\n";
        data.results.forEach((r, i) => {
          searchResult += `${i + 1}. ${r.title}\n${r.snippet || ""}\n${r.url || ""}\n\n`;
        });
      }
    } catch (e) { /* manager down / offline: keep going without results instead of dead-ending here */ }
    // Always continue the turn: with the hits, or telling the model it has no fresh results
    const next = searchResult
      ? `${searchResult}\nBased on the real search results above, give me the final answer directly. Do not emit SEARCH again.`
      : "(Web search unavailable or returned nothing. Answer the question from your own knowledge and state plainly that no live results were available. Do not emit SEARCH again.)";
    send(next, m.searchDepth + 1);
    return;
  }
}

$("composer").onsubmit = (e) => { e.preventDefault(); send(); };
$("stop-btn").onclick = () => { if (busy) busy.controller.abort(); };
$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
});
function autosize() { const t = $("input"); t.style.height = "auto"; t.style.height = `${Math.min(t.scrollHeight, innerHeight * 0.4)}px`; }
$("input").addEventListener("input", autosize);

$("new-btn").onclick = () => {
  if (busy) { toast("warn", "Still writing", "Stop the answer first."); return; }
  if (!messages.length) return;
  const backup = messages;
  messages = [];
  saveChat();
  renderChat();
  toast("info", "New chat", "The last one was cleared.", 6000, {label: "Undo", run: () => { messages = backup; saveChat(); renderChat(); }});
};
$("export-btn").onclick = () => {
  if (!messages.length) { toast("info", "Nothing to save yet"); return; }
  const tools = (m) => (m.tools || []).filter((t) => t.result != null).map((t) =>
    `<details><summary>Tool ${t.server ? `${t.server} / ` : ""}${t.tool || t.name}${t.ok ? "" : " (error)"}</summary>\n\n` +
    `\`\`\`json\n${JSON.stringify(t.arguments || {}, null, 2)}\n\`\`\`\n\n\`\`\`\n${t.result}\n\`\`\`\n\n</details>\n\n`).join("");
  const md = messages.map((m) => m.role === "user" ? `## You\n\n${m.text}\n` :
    `## ${health.model}\n\n${m.reasoning ? `<details><summary>Thinking</summary>\n\n${m.reasoning}\n\n</details>\n\n` : ""}${tools(m)}${m.text || m.error || ""}\n`).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([md], {type: "text/markdown"}));
  a.download = `strata-chat-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};

// pictures and text files: the attach button, dropping them on the chat, or pasting a picture (issue #30)
const TEXT_EXT = /\.(txt|md|markdown|rst|tex|py|pyi|ipynb|js|mjs|cjs|ts|tsx|jsx|vue|svelte|json|jsonl|csv|tsv|log|ya?ml|toml|ini|cfg|conf|env|xml|html?|css|scss|less|c|cc|cpp|cxx|h|hh|hpp|cu|cuh|rs|go|java|kt|kts|swift|rb|php|pl|lua|r|jl|scala|sql|sh|bash|zsh|fish|ps1|psm1|bat|cmd|diff|patch|gradle|cmake|mk|dockerfile|gitignore|proto|graphql)$/i;
const MAX_TEXT_FILE = 512 * 1024;
const VIDEO_REVERSE_PROMPT = `Analyse this video and reverse-engineer a detailed prompt for generating it.

Use the real frames the engine sampled (2 fps) - not a guess. Output:
1. **Subject**: who or what, appearance, clothing, distinguishing features
2. **Action and motion**: what happens, in temporal order, plus the motion path
3. **Scene**: background, indoors/outdoors, key objects
4. **Art style**: realistic, anime, oil painting, cyberpunk...
5. **Camera movement**: static, push/pull/pan/tilt, close-up or wide
6. **Light and colour**: bright/dim, warm/cool, palette
7. **Full prompt**: one complete prompt usable with video models such as AnimateDiff or SVD`;
const AUDIO_REVERSE_PROMPT = `Analyse this audio: use the local transcript for what is said, and the waveform for dynamics and timbre.

Output:
1. **Audio type**: music, song, narration, sound effect, ambience, podcast?
2. **Content**: summarise the speech/lyrics (or say it is non-verbal)
3. **Length and tempo**: duration, fast/slow, strong beat?
4. **Timbre**: bright/low, warm/cold, full/thin
5. **Instruments/sources**: dominant instruments, vocals or instrumental
6. **Mood**: cheerful, sad, tense, calm, excited
7. **Genre**: pop, classical, rock, electronic, folk...
8. **Full description**: a detailed audio prompt usable with audio models`;
// 音频上传给管理器做本地转写（Basalt 各档没有 audio 输入模态）
async function transcribeAudio(file) {
  try {
    const r = await fetch(`${MANAGER_URL}/api/transcribe?name=${encodeURIComponent(file.name || "audio")}`,
                          {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file});
    if (!r.ok) return {ok: false, error: `HTTP ${r.status}`};
    return await r.json();
  } catch (e) {
    return {ok: false, error: String((e && e.message) || e)};
  }
}
function isTextFile(f) {
  return f.type.startsWith("text/") || /json|xml|javascript|yaml|toml|x-sh|x-python/.test(f.type) ||
         TEXT_EXT.test(f.name) || /(^|[\\/])(makefile|dockerfile|readme|license)$/i.test(f.name);
}
function addFiles(files) {
  refreshCaps();                       // 附件类型决定要不要视觉/视频通道，先把能力刷新起来
  for (const f of files) {
    if (f.type.startsWith("image/")) {
      // 没有视觉通道也允许挂图（能预览、能点开放大），只是发请求时不带 image_url
      if (!caps.images) toast("info", "Preview only", "This model has no vision channel: the picture is attached for viewing and will not be sent.");
      if (f.size > 20e6) { toast("warn", "Picture too large", `${f.name} is over 20 MB.`); continue; }
      const r = new FileReader();
      r.onload = () => { attachments.push({kind: "image", name: f.name || "pasted image", url: r.result}); renderAttachments(); };
      r.readAsDataURL(f);
      continue;
    }
    // Video files: Basalt 档原生吃视频（引擎 FFmpeg 2 fps 采样，最多 768 帧）；
    // 老引擎没有 video 模态时才退回浏览器抓 3 帧
    if (f.type.startsWith("video/")) {
      if (f.size > 500e6) { toast("warn", "Video too large", `${f.name} is over 500 MB.`); continue; }
      const vatt = {kind: "video", name: f.name, url: URL.createObjectURL(f)};
      attachments.push(vatt);
      renderAttachments();
      if (caps.video && f.size <= 160e6) {
        toast("info", "Loading video", `${f.name}: native video input (engine samples the frames itself)...`);
        // 时长决定帧数；上下文小的时候必须限量，否则 8K 上下文一发视频就"没地方回答"
        const probe = document.createElement("video");
        probe.preload = "metadata";
        probe.onloadedmetadata = () => {
          const cap = videoFrameBudget(caps.ctx);
          const want = Math.ceil((probe.duration || 0) * 2);       // 引擎默认 2 fps
          vatt.maxFrames = Math.max(4, Math.min(64, cap, want || cap));
          renderAttachments();
        };
        probe.onerror = () => { vatt.maxFrames = videoFrameBudget(caps.ctx); };
        probe.src = vatt.url;
        const rd = new FileReader();
        rd.onload = () => {
          vatt.dataUrl = rd.result;
          vatt.native = true;
          renderAttachments();
          $("input").value = VIDEO_REVERSE_PROMPT;
          autosize();
          $("input").focus();
          toast("ok", "Video ready", `${f.name} goes to the model as native video (${vatt.maxFrames || "auto"} frames).`);
        };
        rd.onerror = () => {
          toast("warn", "Video read failed", `Could not read ${f.name}`);
          attachments.push({kind: "file", name: f.name, text: `[Video file: ${f.name}, size: ${(f.size / 1024 / 1024).toFixed(1)} MB]`});
          renderAttachments();
        };
        rd.readAsDataURL(f);
        continue;
      }
      toast("info", "Processing video", `Extracting keyframes from ${f.name}...`);
      extractVideoFrames(f).then(result => {
        if (result.frames && result.frames.length) {
          // Add video info text
          attachments.push({kind: "file", name: f.name, text: `[Video: ${f.name}, duration: ${result.duration?.toFixed(1) || "?"}s, extracted ${result.frames.length} keyframes]`});
          // Add extracted frames as images
          result.frames.forEach((frame, i) => {
            attachments.push({kind: "image", name: `${f.name} @ ${frame.timestamp}s`, url: frame.data});
          });
          renderAttachments();
          $("input").value = VIDEO_REVERSE_PROMPT;
          autosize();
          $("input").focus();
          toast("ok", "Video ready", `Extracted ${result.frames.length} keyframes. Reverse prompt template filled in the input box.`);
        } else {
          attachments.push({kind: "file", name: f.name, text: `[Video file: ${f.name}, size: ${(f.size / 1024 / 1024).toFixed(1)} MB]`});
          renderAttachments();
        }
      }).catch(err => {
        console.error("Video frame extraction failed:", err);
        attachments.push({kind: "file", name: f.name, text: `[Video file: ${f.name}, size: ${(f.size / 1024 / 1024).toFixed(1)} MB]`});
        renderAttachments();
        toast("warn", "Video processing failed", `Could not extract keyframes from ${f.name}`);
      });
      continue;
    }
    // Audio files: 波形给视觉看轮廓，本地 ASR 把"说了什么"变成文字给模型读
    if (f.type.startsWith("audio/") || /\.(mp3|wav|flac|m4a|ogg|aac|wma|opus|webm)$/i.test(f.name)) {
      if (f.size > 100e6) { toast("warn", "Audio too large", `${f.name} is over 100 MB.`); continue; }
      toast("info", "Processing audio", `Transcribing ${f.name} on this PC...`);
      const aatt = {kind: "file", name: f.name,
                    text: `[Audio: ${f.name}, size: ${(f.size / 1024 / 1024).toFixed(1)} MB; local speech-to-text running...]`};
      attachments.push(aatt);
      renderAttachments();
      extractAudioVisualization(f).then(result => {
        aatt.text = `[Audio: ${f.name}, duration: ${result.duration?.toFixed(1) || "?"}s, sampleRate: ${result.sampleRate || "?"}Hz, channels: ${result.channels || "?"}]`;
        // Add waveform image
        if (result.waveformData) {
          attachments.push({kind: "image", name: `${f.name} waveform`, url: result.waveformData});
        }
        renderAttachments();
        // Auto-fill audio reverse prompt template
        $("input").value = AUDIO_REVERSE_PROMPT;
        autosize();
        $("input").focus();
        toast("ok", "Audio ready", `Processed ${f.name}. Reverse prompt template filled in the input box.`);
      }).catch(err => {
        console.error("Audio processing failed:", err);
        toast("warn", "Waveform failed", `Could not draw the waveform of ${f.name}`);
      });
      // 语音转写走管理器 8081：Basalt 没有 audio 输入模态，这是音频"被听懂"的唯一通道
      transcribeAudio(f).then(j => {
        if (j && j.ok && j.text) {
          aatt.text = `[Audio: ${f.name}; 本地语音转写（${j.engine}）]\n${j.text}`;
          toast("ok", "Transcript ready", `${j.text.slice(0, 60)}${j.text.length > 60 ? "..." : ""}`, 6000);
        } else if (j && j.ok) {
          // VAD 框不到人声 = 纯音乐/纯音效，波形图仍然交给视觉模型看结构
          aatt.text = `[Audio: ${f.name}; 本地 ASR 未检出人声（纯音乐/音效），`
                    + `请依据附带的波形图分析音色、节奏、动态与曲式]`;
          toast("info", "Instrumental audio", "No speech found - analysing the waveform instead.", 6000);
        } else {
          aatt.text += `\n[本地语音转写失败: ${(j && j.error) || "unknown error"}]`;
          toast("warn", "Transcript failed", (j && j.error) || "The local ASR did not return text.", 6000);
        }
        renderAttachments();
      });
      continue;
    }
    if (!isTextFile(f)) { toast("warn", "Not a text file", `${f.name}: attach text files (code, notes, logs, data)${caps.images ? ", pictures" : ""}, videos or audio.`); continue; }
    if (f.size > MAX_TEXT_FILE) { toast("warn", "File too large", `${f.name} is over 512 KB.`); continue; }
    const r = new FileReader();
    r.onload = () => {
      const text = String(r.result);
      if (text.includes("\u0000")) { toast("warn", "Not a text file", `${f.name} looks like a binary file.`); return; }
      attachments.push({kind: "file", name: f.name, text});
      renderAttachments();
    };
    r.readAsText(f);
  }
}

// Extract keyframes from video in browser using Canvas API
function extractVideoFrames(file) {
  return new Promise((resolve, reject) => {
    const video = document.createElement('video');
    video.preload = 'metadata';
    video.muted = true;
    video.playsInline = true;
    
    const url = URL.createObjectURL(file);
    video.src = url;
    
    video.onloadedmetadata = () => {
      const duration = video.duration;
      // Extract 3 frames at 25%, 50%, 75%
      const timestamps = [duration * 0.25, duration * 0.5, duration * 0.75];
      const frames = [];
      
      let frameIndex = 0;
      
      const captureNextFrame = () => {
        if (frameIndex >= timestamps.length) {
          URL.revokeObjectURL(url);
          resolve({ frames, duration });
          return;
        }
        
        const ts = timestamps[frameIndex];
        video.currentTime = ts;
        
        video.onseeked = () => {
          // Create canvas and draw video frame
          const canvas = document.createElement('canvas');
          const maxWidth = 1024;
          const scale = Math.min(1, maxWidth / video.videoWidth);
          canvas.width = video.videoWidth * scale;
          canvas.height = video.videoHeight * scale;
          
          const ctx = canvas.getContext('2d');
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          
          const dataUrl = canvas.toDataURL('image/jpeg', 0.8);
          frames.push({ timestamp: ts, data: dataUrl });
          
          frameIndex++;
          captureNextFrame();
        };
      };
      
      captureNextFrame();
    };
    
    video.onerror = (e) => {
      URL.revokeObjectURL(url);
      reject(new Error('Failed to load video'));
    };
  });
}

// Extract audio waveform visualization in browser using Web Audio API
function extractAudioVisualization(file) {
  return new Promise((resolve, reject) => {
    const audioContext = new (window.AudioContext || window.webkitAudioContext)();
    
    file.arrayBuffer().then(arrayBuffer => {
      audioContext.decodeAudioData(arrayBuffer).then(audioBuffer => {
        const duration = audioBuffer.duration;
        const sampleRate = audioBuffer.sampleRate;
        const channels = audioBuffer.numberOfChannels;
        
        // Get channel data
        const channelData = audioBuffer.getChannelData(0);
        
        // Create canvas for waveform
        const canvas = document.createElement('canvas');
        const maxWidth = 1024;
        const height = 300;
        canvas.width = maxWidth;
        canvas.height = height;
        
        const ctx = canvas.getContext('2d');
        
        // Draw background
        ctx.fillStyle = '#1a1a2e';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        
        // Draw waveform
        ctx.beginPath();
        ctx.strokeStyle = '#00d4ff';
        ctx.lineWidth = 2;
        
        const sliceWidth = canvas.width / channelData.length;
        let x = 0;
        
        for (let i = 0; i < channelData.length; i++) {
          const v = channelData[i];
          const y = (v * 0.5 + 0.5) * height;
          
          if (i === 0) {
            ctx.moveTo(x, y);
          } else {
            ctx.lineTo(x, y);
          }
          
          x += sliceWidth;
        }
        
        ctx.stroke();
        
        // Add text info
        ctx.fillStyle = '#ffffff';
        ctx.font = '16px Arial';
        ctx.fillText(`Duration: ${duration.toFixed(1)}s | Sample Rate: ${sampleRate}Hz | Channels: ${channels}`, 10, 30);
        
        const dataUrl = canvas.toDataURL('image/png', 0.9);
        
        resolve({
          waveformData: dataUrl,
          duration: duration,
          sampleRate: sampleRate,
          channels: channels
        });
      }).catch(err => {
        reject(new Error('Failed to decode audio: ' + err.message));
      });
    }).catch(err => {
      reject(new Error('Failed to read file: ' + err.message));
    });
  });
}

// a file's text in the message, fenced with more backticks than it contains itself
function fileBlock(f) {
  const longest = Math.max(2, ...(f.text.match(/`+/g) || []).map((s) => s.length));
  const fence = "`".repeat(longest + 1);
  return `File: ${f.name}\n${fence}\n${f.text}\n${fence}`;
}
function userText(m) {
  const files = (m.files || []).filter((f) => f.text != null);
  return [m.text, ...files.map(fileBlock)].filter((s) => s).join("\n\n");
}
// ---------- media lightbox: 点缩略图/图片全屏查看（图片和视频都能放大播放）----------
function closeMedia() {
  const box = document.getElementById("bsai-media-lb");
  if (box) { box.style.display = "none"; box.innerHTML = ""; }
}
function openMedia(url, name, kind) {
  if (!url) return;
  let box = document.getElementById("bsai-media-lb");
  if (!box) {
    box = document.createElement("div");
    box.id = "bsai-media-lb";
    box.style.cssText = "position:fixed;inset:0;z-index:99999;background:rgba(0,0,0,.88);"
      + "display:flex;align-items:center;justify-content:center;padding:24px;cursor:zoom-out";
    box.addEventListener("click", (e) => { if (e.target === box) closeMedia(); });
    document.body.appendChild(box);
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMedia(); });
  }
  const isVideo = kind === "video" || /^data:video\//.test(url) || /^blob:/.test(url)
    || /\.(mp4|webm|mov|mkv|avi|m4v)$/i.test(String(name || ""));
  box.innerHTML = "";
  const el = document.createElement(isVideo ? "video" : "img");
  el.src = url;
  el.style.cssText = "max-width:92vw;max-height:86vh;border-radius:10px;box-shadow:0 12px 48px rgba(0,0,0,.65)";
  if (isVideo) { el.controls = true; el.autoplay = true; el.style.cursor = "default"; }
  box.appendChild(el);
  const bar = document.createElement("div");
  bar.style.cssText = "position:absolute;bottom:16px;left:0;right:0;text-align:center;color:#9aa;font-size:13px";
  bar.textContent = (name || "") + (isVideo ? "  (click the backdrop or press Esc to close)" : "  (click the backdrop or press Esc to close)");
  box.appendChild(bar);
  box.style.display = "flex";
}

function renderAttachments() {
  const box = $("attachments");
  box.hidden = !attachments.length;
  box.innerHTML = "";
  attachments.forEach((a, i) => {
    const c = document.createElement("span");
    c.className = "chip";
    const isMedia = (a.kind === "image" || a.kind === "video") && a.url;
    if (isMedia) {
      const th = document.createElement(a.kind === "video" ? "video" : "img");
      th.src = a.url;
      th.className = "chip-thumb";
      th.style.cssText = "width:34px;height:34px;object-fit:cover;border-radius:6px;margin-right:6px;vertical-align:middle;display:inline-block";
      if (a.kind === "video") { th.muted = true; th.preload = "metadata"; th.style.background = "#000"; }
      c.appendChild(th);
      c.style.cursor = "zoom-in";
      c.title = "Click to open";
    } else {
      const ic = document.createElement("span");
      ic.innerHTML = icon("attach", "st-icon st-icon--sm");
      c.appendChild(ic);
    }
    c.append(" " + a.name);
    const x = document.createElement("button");
    x.type = "button"; x.className = "st-btn st-btn--icon"; x.setAttribute("aria-label", "Remove");
    x.innerHTML = icon("trash");
    x.onclick = (e) => { e.stopPropagation(); attachments.splice(i, 1); renderAttachments(); };
    c.appendChild(x);
    if (isMedia) c.onclick = (e) => { if (e.target.closest("button")) return; openMedia(a.url, a.name, a.kind); };
    box.appendChild(c);
  });
}
$("attach-btn").onclick = () => $("file").click();
// drop files on the chat or the message box
for (const id of ["chat", "composer"]) {
  const el = $(id);
  el.addEventListener("dragover", (e) => {
    if (![...(e.dataTransfer || {}).types || []].includes("Files")) return;
    e.preventDefault();
    $("composer").classList.add("dragging");
  });
  el.addEventListener("dragleave", () => $("composer").classList.remove("dragging"));
  el.addEventListener("drop", (e) => {
    $("composer").classList.remove("dragging");
    if (!e.dataTransfer || !e.dataTransfer.files.length) return;
    e.preventDefault();
    addFiles(e.dataTransfer.files);
    $("input").focus();
  });
}
$("file").onchange = () => { addFiles($("file").files); $("file").value = ""; };
$("input").addEventListener("paste", (e) => {
  if (!caps.images && !caps.video) return;
  const files = [...(e.clipboardData || {}).files || []].filter((f) => f.type.startsWith("image/"));
  if (files.length) { e.preventDefault(); addFiles(files); }
});

// ------------------------------------------------------------------ the sampling drawer
function openDrawer(open) {
  $("drawer").dataset.open = String(open);
  $("drawer").setAttribute("aria-hidden", String(!open));
  $("scrim").hidden = !open;
  if (open) { loadDrawer(); loadShared(); loadMcp(); }
}
function loadDrawer(s = settings) {
  for (const b of $("s-thinking").children) b.setAttribute("aria-checked", String(b.dataset.v === s.thinking));
  $("s-temp").value = s.temperature; $("s-topp").value = s.top_p; $("s-topk").value = s.top_k;
  $("s-max").value = s.max; $("s-seed").value = s.seed;
  $("s-show").setAttribute("aria-checked", String(!!s.show));
  $("s-esp").setAttribute("aria-checked", String(s.esp !== false));
  $("esp-row").hidden = !projectionLoaded();
  $("s-mcp").setAttribute("aria-checked", String(s.mcp !== false));
  $("s-share").setAttribute("aria-checked", String(sharedOn));
  outputs();
}
// "Use for other apps too": the server keeps these settings as every client's defaults (GET/POST /settings)
let sharedOn = false;
async function loadShared() {
  try {
    const r = await fetch("settings", {headers: headers()});
    if (r.ok) sharedOn = !!(await r.json()).shared;
  } catch (e) { /* an older server: the switch just stays off */ }
  $("s-share").setAttribute("aria-checked", String(sharedOn));
}
function sharedDefaults(s) {
  const d = {reasoning_effort: s.thinking, temperature: +s.temperature};
  if (+s.temperature > 0) Object.assign(d, {top_p: +s.top_p, top_k: +s.top_k});
  if (s.seed) d.seed = +s.seed;
  if (s.max) d.max_tokens = +s.max;
  if (projectionLoaded()) d.experimental_speed_projection = s.esp !== false;
  return d;
}
async function saveShared(on, s) {
  const r = await fetch("settings", {method: "POST", headers: headers(true),
                                      body: JSON.stringify({defaults: on ? sharedDefaults(s) : null})});
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try { msg = (await r.json()).error.message || msg; } catch (e) { /* not json */ }
    throw new Error(msg);
  }
  sharedOn = !!(await r.json()).shared;
}
// the engine was started with the experimental-speed-projection control vector (INFO cvec=...)
function projectionLoaded() {
  const c = lastMetrics && lastMetrics.engine ? lastMetrics.engine.cvec : 0;
  return !!c && c !== "0";
}
function outputs() {
  const t = +$("s-temp").value;
  $("o-temp").textContent = t === 0 ? "0 · greedy" : t.toFixed(2);
  $("o-topp").textContent = (+$("s-topp").value).toFixed(2);
  $("o-topk").textContent = $("s-topk").value;
  const sel = [...$("s-thinking").children].find((b) => b.getAttribute("aria-checked") === "true");
  $("o-thinking").textContent = sel ? {none: "answers right away", low: "short", medium: "medium", high: "thorough (default)"}[sel.dataset.v] : "";
  for (const id of ["s-topp", "s-topk"]) $(id).disabled = t === 0;
}
for (const b of $("s-thinking").children) b.onclick = () => { for (const x of $("s-thinking").children) x.setAttribute("aria-checked", String(x === b)); outputs(); };
for (const id of ["s-temp", "s-topp", "s-topk"]) $(id).oninput = outputs;
$("s-show").onclick = () => $("s-show").setAttribute("aria-checked", String($("s-show").getAttribute("aria-checked") !== "true"));
$("s-esp").onclick = () => $("s-esp").setAttribute("aria-checked", String($("s-esp").getAttribute("aria-checked") !== "true"));
$("s-mcp").onclick = () => $("s-mcp").setAttribute("aria-checked", String($("s-mcp").getAttribute("aria-checked") !== "true"));
$("s-share").onclick = () => $("s-share").setAttribute("aria-checked", String($("s-share").getAttribute("aria-checked") !== "true"));
$("s-reset").onclick = () => loadDrawer(DEFAULTS);
$("s-apply").onclick = async () => {
  const sel = [...$("s-thinking").children].find((b) => b.getAttribute("aria-checked") === "true");
  settings = {thinking: sel ? sel.dataset.v : "high", temperature: +$("s-temp").value, top_p: +$("s-topp").value,
              top_k: +$("s-topk").value, max: $("s-max").value.trim(), seed: $("s-seed").value.trim(),
              show: $("s-show").getAttribute("aria-checked") === "true",
              esp: $("s-esp").getAttribute("aria-checked") === "true",
              mcp: $("s-mcp").getAttribute("aria-checked") === "true"};
  store.set("sampling", settings);
  const share = $("s-share").getAttribute("aria-checked") === "true";
  openDrawer(false);
  if (share || sharedOn) {
    try {
      await saveShared(share, settings);
      toast("success", "Sampling saved", share ? "Other apps (omp, API clients) use these settings from their next request."
                                               : "Other apps use their own settings again.");
    } catch (e) {
      toast("error", "Saved here, but not for other apps", e.message, 6000);
    }
    return;
  }
  toast("success", "Sampling saved", settings.temperature === 0 ? "Greedy: the same question gives the same answer." : "");
};
$("sampling-btn").onclick = () => openDrawer(true);
$("drawer-close").onclick = () => openDrawer(false);
$("scrim").onclick = () => openDrawer(false);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("drawer").dataset.open === "true") openDrawer(false); });

// ------------------------------------------------------------------ start
setBusy(false);
renderChat();
const startQuestion = new URLSearchParams(location.search).get("q");   // /?q=... starts a chat (a shortcut)
if (startQuestion) history.replaceState(null, "", location.pathname + location.hash);
loadHealth().then(loadMcp).then(() => { if (startQuestion) { $("input").value = startQuestion; send(); } });
showTab(location.hash.slice(1) || "chat");
poll();

// ------------------------------------------------------------------ images (POST /v1/images/generations)
$("img-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const prompt = $("img-prompt").value.trim();
  if (!prompt) return;
  const body = {prompt, size: $("img-size").value, response_format: "b64_json"};
  if ($("img-seed").value !== "") body.seed = Number($("img-seed").value);
  $("img-go").disabled = true;
  const t0 = performance.now();
  $("img-hint").textContent = "Generating\u2026 (a minute or more on a small GPU)";
  try {
    const r = await fetch("v1/images/generations", {method: "POST", headers: headers(true), body: JSON.stringify(body)});
    const j = await r.json();
    if (!r.ok) throw new Error((j.error && j.error.message) || r.statusText);
    for (const d of j.data) {
      const fig = document.createElement("figure");
      const img = document.createElement("img");
      img.src = "data:image/png;base64," + d.b64_json;
      img.alt = prompt;
      const cap = document.createElement("figcaption");
      cap.textContent = `${j.size}, seed ${d.seed}, ${((performance.now() - t0) / 1000).toFixed(0)} s: ${prompt}`;
      fig.append(img, cap);
      $("img-results").prepend(fig);
    }
    $("img-hint").textContent = "Done. Right-click an image to save it.";
  } catch (e) {
    $("img-hint").textContent = "";
    toast("error", "No image", String(e.message || e), 8000);
  } finally {
    $("img-go").disabled = false;
  }
};

// ------------------------------------------------------------------ BSAI Model Switcher
const MANAGER_URL = "http://127.0.0.1:8081";

// 当前档状态：页面不再只在打开时取一次 /api/current。
// 旧做法是「打开页面快照一次」，而管理器要等引擎真正就绪才把 current 改成新档，
// 浏览器却可能先一步落到新端口 —— 于是界面一直显示上一档（例如明明已切到 1214 普通档，
// 标题还写着 dspark），看着就像「切不过去」。现在改为轮询 + 严格按档位比对。
const MODEL_STATE = {current: null, at: 0, busy: false};
const MODEL_PORTS = {flint: 8082, deepseek: 8083, qwen4: 8084, qwen4s: 8086, basalt: 8088, glimmer: 8089, "glimmer-nsfw": 8089, hy4: 8090, nemochonk: 8091, ninfer: 8092, seppia: 8093};
const MODEL_LAND = {basalt: 8087, seppia: 8093};   // basalt 引擎在 8088，8087 是就绪后才挂上的代理页；seppia 对外统一走 8093 工作台代理（引擎 8094 在内网）

function modelPortOf(model) {
  const key = String(model || "").split(":")[0];
  // NInfer 2.0 的端口是引擎自己挑的（8081 被管理器占着），静态表只能是兜底：
  // /api/models 里带回来的 port 才是这一档真正在听的那个。
  try {
    const live = (LIVE_MODELS && LIVE_MODELS[key]) || {};
    if (live.port) return live.port;
  } catch (e) { /* 首次渲染早于 LIVE_MODELS 初始化，走静态表 */ }
  return MODEL_PORTS[key] || 8080;
}

// 只点亮「和当前档完全相等」的那一行。早先为了兜底，任何 deepseek 变体都会
// 顺手点亮主档「1214」按钮，结果两行同时像选中，更容易误会成切换没生效。
function paintModelState(model, force) {
  const m = model || null;
  const text = m ? labelOf(m) : "管理服务未运行";
  // 当前停在哪个页面：非对话页（如 BSAI Super Canvas）时模型档位不再用蓝底高亮，
  // 否则左栏导航和底下模型列表两处都在「亮」，看起来像选中的是模型而不是页面。
  const quiet = !!(BSAI_PAGE.current && BSAI_PAGE.current !== "chat");
  // 3 秒一次轮询，状态没变就别重写 DOM（否则会把下拉项上的 hover 高亮抹掉）
  if (!force && m === MODEL_STATE.current && text === paintModelState._lastText
      && quiet === paintModelState._lastQuiet) return;
  paintModelState._lastText = text;
  paintModelState._lastQuiet = quiet;
  MODEL_STATE.current = m;
  MODEL_STATE.at = Date.now();
  const bottom = document.getElementById("bsai-current-model");
  const side = document.getElementById("bsai-sidebar-model");
  const status = document.getElementById("model-status");
  const info = (LIVE_MODELS || {})[m] || {};
  if (bottom) { bottom.textContent = text; if (info.hint) bottom.title = info.hint; }
  if (side) { side.textContent = text; if (info.hint) side.title = info.hint; }
  if (status) status.textContent = `Current model: ${text}`;
  document.querySelectorAll(".bsai-quick-model").forEach(el => {
    const on = !!model && el.dataset.model === model;
    el.style.background = on && !quiet ? "rgba(0,212,255,0.15)" : "rgba(255,255,255,0.06)";
    el.style.borderColor = on && !quiet ? "rgba(0,212,255,0.3)" : "rgba(255,255,255,0.1)";
    el.style.color = on && !quiet ? "#00d4ff" : "#ccc";
  });
  document.querySelectorAll(".bsai-dd-item").forEach(el => {
    const on = !!model && el.dataset.model === model;
    el.style.background = on ? "rgba(0,212,255,0.15)" : "transparent";
    el.style.boxShadow = on ? "inset 3px 0 0 0 #00d4ff" : "none";
    el.style.fontWeight = on ? "600" : "400";
  });
}

// 当前页面（左栏导航口径）。写在这里是因为 paintModelState / 侧栏 / 画布都要读它。
const BSAI_PAGE = { current: "chat" };

// 把左栏某一项点亮，其余归零。以前只有 click 时才点，刷新/带参进来就一个都不亮。
function setMenuActive(page) {
  document.querySelectorAll(".bsai-menu-item").forEach(i => {
    const on = i.dataset.page === page;
    i.classList.toggle("active", on);
    i.style.background = on ? "rgba(0, 212, 255, 0.15)" : "transparent";
    i.style.color = on ? "#00d4ff" : "#ccc";
  });
  BSAI_PAGE.current = page || "chat";
  // 地址栏跟着当前页走：在画布页刷新后还在画布页，切回对话页就把 ?page= 去掉
  try {
    if (location.protocol === "http:" || location.protocol === "https:") {
      const want = (!page || page === "chat") ? location.pathname : location.pathname + "?page=" + encodeURIComponent(page);
      if (location.pathname + location.search !== want) history.replaceState(null, "", want);
    }
  } catch (e) {}
}


function highlightCurrentModel(model) { paintModelState(model); }

async function switchModel(model) {
  const shown = labelOf(model);
  const key = String(model).split(":")[0];
  const port = modelPortOf(model);
  const land = MODEL_LAND[key] || 0;
  // NInfer 2.0 的端口是引擎自己挑的，切换那一刻还不知道会落到哪个端口：
  // 传 port=0 让管理器现答（/api/ready 会用 NInferManager 的实时端口）。
  const probePort = key === "ninfer" ? 0 : port;
  // NInfer 只有 OpenAI 接口、没有自带网页：就绪后回管理器工作台，别跳到引擎端口看空白。
  const selfUI = key === "ninfer";
  const isDeepseek = String(model).indexOf("deepseek") === 0;
  const eta = isDeepseek
    ? "DeepSeek 整包重载约 2–4 分钟（实测约 3 分 20 秒）：要把十几 GB 热点专家重新读进内存，期间对话会中断"
    : "引擎重启约 1-2 分钟，期间不能对话";

  // 点到的就是正在用的这一档：先说清楚，再问要不要强制重启。
  // 以前这里照样重启一次，用户看不到任何变化，只会觉得「怎么切都切不过去」。
  if (model === MODEL_STATE.current && Date.now() - MODEL_STATE.at < 3600000) {
    if (!confirm(`当前已经在用「${shown}」。\n要强制重启这一档的引擎吗？（一般只在卡住/显存没释放时才需要）`)) {
      paintModelState(MODEL_STATE.current);
      return;
    }
  } else if (!confirm(`切换到「${shown}」？\n${eta}。\n\n切换会显示实时进度，就绪后自动跳转。`)) {
    paintModelState(MODEL_STATE.current);   // 取消后把高亮还原成真实当前档，别留下假选中
    return;
  }

  const overlay = document.createElement('div');
  overlay.style.cssText = `
    position: fixed; top: 0; left: 0; width: 100%; height: 100%;
    background: rgba(0,0,0,0.95); z-index: 9999;
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    color: white; font-size: 20px; gap: 16px; padding: 24px; text-align: center;
  `;
  overlay.innerHTML = `
    <div style="font-size: 44px;">🔄</div>
    <div>正在切换到 ${shown}</div>
    <div id="sw-phase" style="font-size: 15px; color: #9aa; max-width: 640px; line-height: 1.6;">正在停止旧引擎…</div>
    <div id="sw-sec" style="font-size: 13px; color: #667;">已等待 0 分 00 秒</div>
    <div id="sw-err" style="font-size: 14px; color: #ff6b6b; max-width: 640px; white-space: pre-wrap;"></div>
    <a href="http://127.0.0.1:8081/workbench" style="color:#6ee7b7;font-size:13px;">← 不等了，回 BSAI 工作台</a>
  `;
  document.body.appendChild(overlay);
  const phaseEl = overlay.querySelector("#sw-phase");
  const secEl = overlay.querySelector("#sw-sec");
  const errEl = overlay.querySelector("#sw-err");
  const t0 = Date.now();

  try {
    const r = await fetch(`${MANAGER_URL}/api/switch`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({model})
    });
    const j = await r.json();
    if (j.error) throw new Error(j.error);
  } catch (e) {
    const msg = String(e.message || e);
    errEl.textContent = /另一次切换/.test(msg)
      ? msg + "\n（这次没有发起重复切换，等上一步走完再点一次即可）"
      : "切换请求失败：" + msg + "\n（管理器 8081 是否还在？）";
    phaseEl.textContent = "未开始切换，当前档没有变化。";
    return;
  }

  // 自己盯进度：/api/current 确认「哪一档接管了」，/api/ready 确认「引擎真的应答了」。
  // 管理器只在引擎完全就绪后才把 current 改成新档，所以两个条件都满足才算切完。
  // 阶段文案按实测写：DeepSeek 整包 2–4 分钟（1017 实测 3 分 20 秒），这段时间 8083 打不开是正常的；
  // 开头几十秒里「端口还在应答」其实是上一档引擎在收尾，绝不能写成「管理器还是旧档」——那只会让人以为切不过去。
  const mmss = (s) => `${Math.floor(s / 60)} 分 ${String(s % 60).padStart(2, "0")} 秒`;
  const loadWindow = isDeepseek ? 240 : 150;          // 正常加载窗口，这段时间内不做「旧档未换」的判断
  const tick = async () => {
    const sec = Math.round((Date.now() - t0) / 1000);
    secEl.textContent = `已等待 ${mmss(sec)}`;
    let cur = null;
    let ready = false;
    let st = {};
    try {
      const rr = await fetch(`${MANAGER_URL}/api/current`, {cache: "no-store"});
      st = await rr.json();
      cur = st.current;
    } catch (e) {}
    try {
      const rq = await fetch(`${MANAGER_URL}/api/ready?port=${probePort}&land=${land}`, {cache: "no-store"});
      ready = !!(await rq.json()).ready;
    } catch (e) {}

    // 管理器那边切换已经失败（引擎没起来、显存/内存不够等）：直接把原因摊开，别让人等到 10 分钟
    if (st && st.switch_error && st.switch_error_model === model && !st.switching) {
      phaseEl.textContent = `切换「${shown}」失败，已中止（当前档仍是「${cur ? labelOf(cur) : "上一档"}」）。`;
      errEl.textContent = st.switch_error;
      return;
    }

    if (cur === model && ready) {
      phaseEl.textContent = selfUI ? "已就绪，正在回到工作台…" : "已就绪，正在打开工作台…";
      setTimeout(() => {
        window.location.href = selfUI
          ? `${MANAGER_URL}/workbench?_=${Date.now()}`
          : `http://127.0.0.1:${land || port}/?_=${Date.now()}`;
      }, 300);
      return;
    }
    if (cur === model) {
      phaseEl.textContent = `「${shown}」已接管，正在等引擎 HTTP 就绪…（已 ${mmss(sec)}）`;
    } else if (sec < loadWindow) {
      phaseEl.textContent = ready
        ? `上一档引擎还在收尾，新档马上接管（已 ${mmss(sec)}；整包实测约 3 分 20 秒）…`
        : `正在加载「${shown}」：读权重、把热点专家装回内存（已 ${mmss(sec)}，通常 ${isDeepseek ? "2–4 分钟" : "1–2 分钟"}；\n这期间 ${port} 端口打不开是正常的，不影响后台）…`;
    } else if (ready) {
      phaseEl.textContent = `引擎端口已在应答，但管理器登记的当前档仍是「${cur ? labelOf(cur) : "上一档"}」，继续等它换成「${shown}」…（已 ${mmss(sec)}）`;
    } else {
      phaseEl.textContent = `仍在加载「${shown}」（已 ${mmss(sec)}）…`;
    }
    if (sec > 600) {
      phaseEl.textContent = `超过 10 分钟仍未登记「${shown}」，不再自动等。`;
      errEl.textContent = "可能引擎已在后台跑起来（点上面工作台直接看），也可能启动失败——"
        + "查插件目录下 Strata\\strata-deepseek-*.log 最后几行。";
      return;
    }
    setTimeout(tick, 2000);
  };
  tick();
}

// Init model switcher
document.querySelectorAll(".model-item").forEach(el => {
  el.addEventListener("click", () => switchModel(el.dataset.model));
});
loadCurrentModel();

// ========== BSAI Bottom Model Switcher ==========
const BS_MODELS = {
  "Q2_0": "🚀 Q2_0 fastest",
  "IQ2_XS": "⚖️ IQ2_XS balanced",
  "IQ3_XXS": "🎯 IQ3_XXS better",
  "IQ3_S": "💎 IQ3_S best",
  "flint": "🔧 Flint 40B coding",
  "deepseek": "🧠 DeepSeek V4.1-1214",
  "qwen4": "🧠 Qwen4-35B-A3B GGUF",
  "qwen4s": "⚡ Qwen4-35B-A3B Strata",
  "basalt": "🪨 Basalt (.basalt)",
  "glimmer": "✨ Muse Glimmer 1.5 · 30B",
  "glimmer-nsfw": "🔓 Muse Glimmer30B NSFW",
  "ninfer": "⚡ Ninfer 2.0 - Muse 30B · 512K",
  "hy4": "🔥 腾讯 Hy4.1-Flash · 220B-A12B",
  "nemochonk": "🐋 Mistral 5 Nano · NemoChonk 95B-A7B",
  "seppia": "🐚 Seppia · Qwen4-35B-A3B GGUF",
};

// 模型清单以 8081 的 /api/models 为准：多套 DeepSeek 构建（models/LLM/DeepSeek 下）
// 各自是一档 deepseek:<label>，由管理器扫目录自动注册。取不到就退回上面的静态表。
let LIVE_MODELS = null;

async function fetchLiveModels(force) {
  if (LIVE_MODELS && !force) return LIVE_MODELS;
  try {
    const r = await fetch(`${MANAGER_URL}/api/models`, {cache: "no-store"});
    const j = await r.json();
    LIVE_MODELS = (j && j.models) || null;
  } catch (e) {
    LIVE_MODELS = null;
  }
  return LIVE_MODELS;
}

function labelOf(key, models) {
  const info = (models || LIVE_MODELS || {})[key] || {};
  const tail = info.ready === false
    ? (["hy4", "nemochonk", "seppia"].includes(String(key).split(":")[0]) ? " · 未下载权重" : " · 未建包")
    : "";
  if (String(key).indexOf("deepseek:") === 0) {
    return `🧠 ${info.label || info.desc || String(key).slice(9)}${tail}`;
  }
  // DeepSeek 主档一律用管理器给的实时档位名（含 1214 / 1017 版本号），
  // 静态表只在 /api/models 取不到时兜底，否则会把版本号吞掉、几档看起来一样。
  // 再补一个「长输出」后缀：dspark 那档写着「短输出加速」，主档不写就会让人以为
  // 两档是同一个东西，切过去「看不出变化」。
  if (key === "deepseek" && (info.label || info.desc)) {
    return `🧠 ${info.label || info.desc} · 长输出${tail}`;
  }
  return (BS_MODELS[key] || info.label || info.desc || key) + tail;
}

// 档位用途提示（后端 /api/models 的 hint）：下拉里做成第二行小字 + 悬停 title，
// 让「1214」和「1214 · dspark」这种只差推理参数的两档一眼能分清该用哪个。
function fillModelItem(item, key, models) {
  const info = (models || LIVE_MODELS || {})[key] || {};
  const name = document.createElement("div");
  name.textContent = labelOf(key, models);
  item.appendChild(name);
  if (info.hint) {
    const sub = document.createElement("div");
    sub.textContent = info.hint;
    sub.style.cssText = "font-size:11px;color:#8b9aa3;margin-top:3px;line-height:1.4;max-width:420px;white-space:normal;";
    item.appendChild(sub);
  }
  const tip = [info.hint, info.model_dir ? `模型目录: ${info.model_dir}` : ""].filter(Boolean).join("\n");
  if (tip) item.title = tip;
  return item;
}

// 侧栏快捷按钮里，DeepSeek 后面按变体数量插入同级按钮（只插一次）
async function injectDeepseekQuickButtons() {
  const anchor = document.querySelector('.bsai-quick-model[data-model="deepseek"]');
  if (!anchor || anchor.dataset.variantsInjected) return;
  anchor.dataset.variantsInjected = "1";
  const models = await fetchLiveModels();
  if (!models) return;
  let prev = anchor;
  Object.keys(models).forEach((key) => {
    if (key.indexOf("deepseek:") !== 0) return;
    const info = models[key] || {};
    const btn = anchor.cloneNode(true);
    btn.dataset.model = key;
    delete btn.dataset.variantsInjected;
    btn.textContent = labelOf(key, models);
    btn.title = [info.hint, info.model_dir ? `模型目录: ${info.model_dir}` : ""]
      .filter(Boolean).join("\n") || key;
    btn.style.marginTop = "6px";
    if (info.ready === false) btn.style.opacity = "0.45";
    btn.addEventListener("click", () => {
      if (info.ready === false) {
        alert(`${info.label || key} 还没有 pack，先在插件目录跑 setup.py 建包再切。`);
        return;
      }
      switchModel(key);
    });
    prev.insertAdjacentElement("afterend", btn);
    prev = btn;
  });
}


// Global: 取一次当前档（供初始化与轮询复用），一律以 /api/current 为准
async function loadCurrentModel(silent) {
  if (MODEL_STATE.busy) return MODEL_STATE.current;
  MODEL_STATE.busy = true;
  try {
    const r = await fetch(`${MANAGER_URL}/api/current`, {cache: "no-store"});
    const j = await r.json();
    if (j && j.current) {
      paintModelState(j.current);
      return j.current;
    }
  } catch (e) {
    if (!silent) {
      const sidebarLabel = document.getElementById("bsai-sidebar-model");
      if (sidebarLabel) sidebarLabel.textContent = "管理服务未运行（8081）";
      const status = document.getElementById("model-status");
      if (status) status.textContent = "The model management service is not running; start it with the launch script.";
    }
  } finally {
    MODEL_STATE.busy = false;
  }
  return null;
}

async function initBottomModelSwitcher() {
  const btn = document.getElementById("bsai-model-btn");
  const dropdown = document.getElementById("bsai-model-dropdown");
  const list = document.getElementById("bsai-model-list");
  const label = document.getElementById("bsai-current-model");
  
  if (!btn || !dropdown || !list) return;
  
  // Start loading current model
  loadCurrentModel();
  
  // Populate model list（以 /api/models 为准：DeepSeek 有几个变体就列几行）
  const models = (await fetchLiveModels()) || BS_MODELS;
  list.innerHTML = "";
  Object.keys(models).forEach((key) => {
    const info = models[key] || {};
    const item = document.createElement("div");
    item.className = "bsai-dd-item";
    item.dataset.model = key;
    item.style.cssText = "padding: 8px 12px; cursor: pointer; font-size: 13px; hover: background: rgba(0,212,255,0.1);";
    fillModelItem(item, key, models);
    if (info.ready === false) item.style.opacity = "0.45";
    item.addEventListener("mouseenter", () => item.style.background = "rgba(0,212,255,0.1)");
    item.addEventListener("mouseleave", () => item.style.background = "transparent");
    item.addEventListener("click", () => {
      dropdown.style.display = "none";
      if (info.ready === false) {
        alert(`${info.label || key} 还没有 pack，先在插件目录跑 setup.py 建包再切。`);
        return;
      }
      switchModel(key);
    });
    list.appendChild(item);
  });
  
  // Toggle dropdown
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    dropdown.style.display = dropdown.style.display === "none" ? "block" : "none";
  });
  
  // Close when clicking outside
  document.addEventListener("click", (e) => {
    if (!dropdown.contains(e.target) && e.target !== btn) {
      dropdown.style.display = "none";
    }
  });

  // ===== Sidebar model switcher =====
  const sidebarBtn = document.getElementById("bsai-sidebar-model-btn");
  const sidebarDropdown = document.getElementById("bsai-sidebar-model-dropdown");
  const sidebarList = document.getElementById("bsai-sidebar-model-list");
  const sidebarLabel = document.getElementById("bsai-sidebar-model");
  
  if (sidebarBtn && sidebarDropdown && sidebarList) {
    // Populate model list
    sidebarList.innerHTML = "";
    Object.keys(models).forEach((key) => {
      const info = models[key] || {};
      const item = document.createElement("div");
      item.className = "bsai-dd-item";
      item.dataset.model = key;
      item.style.cssText = "padding: 8px 12px; cursor: pointer; font-size: 13px; color: #ccc;";
      fillModelItem(item, key, models);
      if (info.ready === false) item.style.opacity = "0.45";
      item.addEventListener("mouseenter", () => item.style.background = "rgba(0,212,255,0.1)");
      item.addEventListener("mouseleave", () => item.style.background = "transparent");
      item.addEventListener("click", () => {
        sidebarDropdown.style.display = "none";
        if (info.ready === false) {
          alert(`${info.label || key} 还没有 pack，先在插件目录跑 setup.py 建包再切。`);
          return;
        }
        switchModel(key);
      });
      sidebarList.appendChild(item);
    });
    
    // Toggle dropdown
    sidebarBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      sidebarDropdown.style.display = sidebarDropdown.style.display === "none" ? "block" : "none";
    });
    
    // Close when clicking outside
    document.addEventListener("click", (e) => {
      if (!sidebarDropdown.contains(e.target) && e.target !== sidebarBtn) {
        sidebarDropdown.style.display = "none";
      }
    });
  }

  // ===== Sidebar quick model buttons =====
  const quickBtns = document.querySelectorAll(".bsai-quick-model");
  
  quickBtns.forEach(btn => {
    btn.addEventListener("click", () => {
      // 不再「点一下就点亮」：以前即使 confirm 被取消，按钮也已经变成当前色，
      // 界面上就出现两档同时像选中。高亮统一由 paintModelState 按 /api/current 刷。
      switchModel(btn.dataset.model);
    });
  });

  // ===== DeepSeek 变体快捷按钮（每套构建一档）=====
  injectDeepseekQuickButtons();

  // ===== Work page: Start button =====
  const workStartBtn = document.getElementById("work-start-btn");
  const workInput = document.getElementById("work-input");
  const workChatEmpty = document.getElementById("work-chat-empty");
  const workChatMessages = document.getElementById("work-chat-messages");
  
  if (workStartBtn && workInput && workChatMessages) {
    // Work feature cards
    const featurePrompts = {
      code: "Write a Python program that: ",
      file: "Process these local files and: ",
      game: "Build a browser mini-game that: "
    };
    document.querySelectorAll(".work-feature-card").forEach(card => {
      card.addEventListener("click", () => {
        const feat = card.dataset.feature;
        const prompt = featurePrompts[feat];
        if (prompt) {
          workInput.value = prompt;
          workInput.focus();
        }
      });
      card.addEventListener("mouseenter", () => {
        card.style.borderColor = "rgba(0,212,255,0.3)";
      });
      card.addEventListener("mouseleave", () => {
        card.style.borderColor = "rgba(255,255,255,0.08)";
      });
    });
    
    // Pick folder button
    const pickBtn = document.getElementById("work-dir-pick-btn");
    const picker = document.getElementById("work-dir-picker");
    if (pickBtn && picker) {
      pickBtn.addEventListener("click", () => {
        picker.click();
      });
      picker.addEventListener("change", (e) => {
        if (e.target.files.length > 0) {
          const firstFile = e.target.files[0];
          const relPath = firstFile.webkitRelativePath;
          const folderName = relPath.split("/")[0];
          if (folderName) {
            // 2026-12-22：工作区根不再写死本机盘符；管理器可注入 window.BSAI_WORKSPACE_ROOT，
            // 没注入时只填文件夹名（输入框可手改）
            const _wsRoot = (window.BSAI_WORKSPACE_ROOT || "").replace(/[\\/]+$/, "");
            document.getElementById("work-dir").value = (_wsRoot ? _wsRoot + "\\" : "") + folderName;
          }
        }
      });
    }
    
    // Execute command button
    const execBtn = document.getElementById("work-exec-btn");
    const execInput = document.getElementById("work-exec-input");
    if (execBtn && execInput && workChatMessages) {
      execBtn.addEventListener("click", async () => {
        const cmd = execInput.value.trim();
        if (!cmd) {
          alert("Enter the command to run first.");
          return;
        }
        const cwd = document.getElementById("work-dir").value;
        
        // Add command to chat
        const cmdMsg = document.createElement("div");
        cmdMsg.style.cssText = "margin-bottom: 16px;";
        cmdMsg.innerHTML = `<div style="background: rgba(0,0,0,0.3); border-left: 3px solid #00d4ff; padding: 10px 14px; border-radius: 0 8px 8px 0; font-family: monospace; font-size: 13px; color: #00d4ff;">$ ${cmd}</div>`;
        workChatMessages.appendChild(cmdMsg);
        
        execBtn.disabled = true;
        execBtn.textContent = "⏳ Running...";
        
        try {
          const r = await fetch(`${MANAGER_URL}/api/exec`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({command: cmd, cwd: cwd})
          });
          const result = await r.json();
          
          // Show output
          let outputHtml = "";
          if (result.stdout) {
            outputHtml += `<div style="background: rgba(0,0,0,0.2); padding: 10px; border-radius: 6px; margin-bottom: 8px; font-family: monospace; font-size: 12px; color: #ccc; white-space: pre-wrap;">${result.stdout}</div>`;
          }
          if (result.stderr) {
            outputHtml += `<div style="background: rgba(255,107,107,0.1); padding: 10px; border-radius: 6px; margin-bottom: 8px; font-family: monospace; font-size: 12px; color: #ff6b6b; white-space: pre-wrap;">${result.stderr}</div>`;
          }
          if (!result.stdout && !result.stderr) {
            outputHtml = `<div style="font-size: 12px; color: #888;">(command finished with no output)</div>`;
          }
          
          const outMsg = document.createElement("div");
          outMsg.style.cssText = "margin-bottom: 16px; margin-left: 20px;";
          outMsg.innerHTML = outputHtml;
          workChatMessages.appendChild(outMsg);
          
          execInput.value = "";
        } catch (e) {
          const errMsg = document.createElement("div");
          errMsg.style.cssText = "margin-bottom: 16px; margin-left: 20px; color: #ff6b6b; font-size: 13px;";
          errMsg.textContent = "❌ Run failed: " + e.message;
          workChatMessages.appendChild(errMsg);
        }
        
        execBtn.disabled = false;
        execBtn.textContent = "▶️ Run";
        const workChat = document.getElementById("work-chat");
        workChat.scrollTop = workChat.scrollHeight;
      });
    }
    
    // Copy work directory path button
    const copyBtn = document.getElementById("work-dir-copy-btn");
    if (copyBtn) {
      copyBtn.addEventListener("click", () => {
        const dir = document.getElementById("work-dir").value;
        navigator.clipboard.writeText(dir).then(() => {
          copyBtn.textContent = "✅ Copied!";
          setTimeout(() => { copyBtn.textContent = "📋 Copy"; }, 2000);
        });
      });
    }
    
    workStartBtn.addEventListener("click", async () => {
      const task = workInput.value.trim();
      if (!task) {
        alert("Describe the task first.");
        return;
      }
      
      // Hide empty state
      if (workChatEmpty) workChatEmpty.style.display = "none";
      
      // Add user message
      const userMsg = document.createElement("div");
      userMsg.style.cssText = "margin-bottom: 16px; text-align: right;";
      userMsg.innerHTML = `<div style="display: inline-block; background: rgba(0,212,255,0.15); color: #00d4ff; padding: 12px 16px; border-radius: 12px; max-width: 80%; text-align: left; font-size: 14px;">${task}</div>`;
      workChatMessages.appendChild(userMsg);
      
      // Add loading message
      const loadingMsg = document.createElement("div");
      loadingMsg.style.cssText = "margin-bottom: 16px;";
      loadingMsg.innerHTML = `<div style="display: inline-block; background: rgba(255,255,255,0.05); color: #888; padding: 12px 16px; border-radius: 12px; font-size: 14px;">🤖 The AI is thinking...</div>`;
      workChatMessages.appendChild(loadingMsg);
      
      // Scroll to bottom
      const workChat = document.getElementById("work-chat");
      workChat.scrollTop = workChat.scrollHeight;
      
      try {
        // Send to Strata API
        const r = await fetch("/v1/chat/completions", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            model: "qwen3.8-flash-next-q2_0",
            messages: [
              {role: "system", content: `Today is ${new Date().getFullYear()}-${String(new Date().getMonth() + 1).padStart(2, "0")}-${String(new Date().getDate()).padStart(2, "0")}. You are a professional coding and work assistant: you write code, build apps, develop games and process files. Reply in the user's language (English by default) and wrap code in \`\`\`. When anything involves time, use the real current date and never invent one.`},
              {role: "user", content: task}
            ],
            temperature: 0.7,
            max_tokens: 16384,
            stream: false
          })
        });
        const j = await r.json();
        
        // Check for errors
        let reply;
        if (j.choices && j.choices[0] && j.choices[0].message) {
          reply = j.choices[0].message.content;
        } else if (j.error) {
          reply = "❌ API error: " + (j.error.message || j.error);
        } else {
          reply = "❌ Unexpected server response: " + JSON.stringify(j);
        }
        
        // Remove loading
        loadingMsg.remove();
        
        // Add AI reply
        const aiMsg = document.createElement("div");
        aiMsg.style.cssText = "margin-bottom: 16px;";
        aiMsg.innerHTML = `
          <div style="display: inline-block; background: rgba(255,255,255,0.08); color: white; padding: 12px 16px; border-radius: 12px; max-width: 90%; font-size: 14px; white-space: pre-wrap;">${reply}</div>
          <div style="margin-top: 8px;">
            <button class="copy-btn" style="
              background: rgba(255,255,255,0.1); border: none; border-radius: 6px;
              padding: 6px 12px; color: #ccc; font-size: 12px; cursor: pointer;
            ">📋 Copy</button>
          </div>
        `;
        workChatMessages.appendChild(aiMsg);
        
        // Copy button functionality
        const copyBtn = aiMsg.querySelector(".copy-btn");
        copyBtn.addEventListener("click", () => {
          navigator.clipboard.writeText(reply).then(() => {
            copyBtn.textContent = "✅ Copied!";
            setTimeout(() => { copyBtn.textContent = "📋 Copy"; }, 2000);
          });
        });
        
      } catch (e) {
        loadingMsg.remove();
        const errMsg = document.createElement("div");
        errMsg.style.cssText = "margin-bottom: 16px; color: #ff6b6b; font-size: 14px;";
        errMsg.textContent = "❌ Something went wrong: " + e.message;
        workChatMessages.appendChild(errMsg);
      }
      
      // Scroll to bottom
      workChat.scrollTop = workChat.scrollHeight;
    });
  }
}

// 当前档要持续对账：切换是异步的（管理器等引擎完全就绪才改 current），
// 页面只在打开时取一次就会出现「机器已经切到 1214，标题还写着 dspark」。
function startModelStatePolling() {
  if (startModelStatePolling._started) return;
  startModelStatePolling._started = true;
  loadCurrentModel();
  setInterval(() => { if (!document.hidden) loadCurrentModel(true); }, 3000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) loadCurrentModel(true); });
  window.addEventListener("focus", () => loadCurrentModel(true));
}

// 入口参数：启动器/中转页跳过来时带 ?page=canvas，直接落到 BSAI Super Canvas 并点亮左栏那一项
function applyInitialPage() {
  let page = "chat";
  try {
    // index.html 顶部先存了一份快照（上游 showTab 会 replaceState 洗掉查询串）
    let p = (window.__BSAI_ENTRY_PAGE || "").trim();
    if (!p) p = (new URLSearchParams(location.search).get("page") || "").trim();
    if (!p) p = (new URLSearchParams(location.search).get("bsai_page") || "").trim();
    if (p) page = p;
  } catch (e) {}
  const item = document.querySelector('.bsai-menu-item[data-page="' + page + '"]');
  if (item) item.click();
  else setMenuActive("chat");
}

// Init when DOM ready
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => {
    initBottomModelSwitcher();
    initBsaiSidebar();
    startModelStatePolling();
    applyInitialPage();
  });
} else {
  initBottomModelSwitcher();
  initBsaiSidebar();
  startModelStatePolling();
  applyInitialPage();
}

// ===== BSAI Super Canvas超级画布（超级 ComfyUI 画布）=====
// 一个 Iframe 里跑 ComfyUI，带 ?bsai_canvas=1：该模式由插件 BSAI-ComfyUI-Canvas
// 接管，拖入 .json 工作流自动折叠成单个子图节点，左下角有「折叠 / 展开 / 自动折叠」控件。
//
// 默认地址跟启动器走**相对/本机口径**：画布指向本机 8181，端口没开时由工作台后端按
// 相对路径启动器（.\\BSAI-Python3.13.12+pytorch2.11+Cu130-8181.bat）现场拉起 ComfyUI。
// 启动器与地址的正本在 serve/bsai_canvas_launch.py（前端只跟 /api/bsai/canvas/config 拿，不写死路径）。
const CANVAS_DEFAULT_URL = "http://127.0.0.1:8181/";
const CANVAS_LEGACY_URLS = ["http://127.0.0.1:8188/"];   // 老默认值，命中就当作没设置过

function canvasUrlStored() {
  try {
    const v = (localStorage.getItem("strata.canvas.url") || "").trim();
    if (v && CANVAS_LEGACY_URLS.indexOf(v) < 0) return v;
  } catch (e) {}
  return CANVAS_DEFAULT_URL;
}

function canvasFlaggedUrl(u) {
  return u + (u.includes("?") ? "&" : "?") + "bsai_canvas=1";
}

function canvasStatus(text) {
  const el = document.getElementById("canvas-status");
  if (el) el.textContent = text || "";
}

let canvasCfgCache = null;

async function canvasConfig() {
  if (canvasCfgCache) return canvasCfgCache;
  try {
    const r = await fetch("/api/bsai/canvas/config", { cache: "no-store" });
    if (r.ok) canvasCfgCache = await r.json();
  } catch (e) {}
  return canvasCfgCache || { url: CANVAS_DEFAULT_URL, launcher: "", launcher_exists: true };
}

// ComfyUI 不带 CORS 头，用 no-cors：opaque 响应也算「连得通」，连不上就是 reject。
function canvasProbe(url, ms) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (ok) => { if (!done) { done = true; resolve(ok); } };
    let ctl = null;
    try { if ("AbortController" in window) ctl = new AbortController(); } catch (e) {}
    const timer = setTimeout(() => { try { if (ctl) ctl.abort(); } catch (e) {} finish(false); }, ms || 2500);
    fetch(url, { mode: "no-cors", cache: "no-store", signal: ctl ? ctl.signal : undefined })
      .then(() => { clearTimeout(timer); finish(true); })
      .catch(() => { clearTimeout(timer); finish(false); });
  });
}

// 打开画布的统一入口：先探端口，没开就让后端起启动器，再轮询到起来为止。
async function canvasEnsureFrame() {
  const frame = document.getElementById("canvas-frame");
  const input = document.getElementById("canvas-url");
  if (!frame) return;
  const cfg = await canvasConfig();
  const u = (((input && input.value) || canvasUrlStored()).trim()) || (cfg.url || CANVAS_DEFAULT_URL);
  canvasStatus("检测 " + u + " …");
  canvasShowBoot("ComfyUI（" + u + "）正在启动，画布就绪后自动进入…");
  if (await canvasProbe(u)) {
    canvasStatus("已连接 " + u);
    frame.src = canvasFlaggedUrl(u);
    return;
  }
  canvasStatus("ComfyUI 没在跑，按相对路径启动器拉起 " + (cfg.launcher || "…"));
  let r = null;
  try {
    const resp = await fetch("/api/bsai/canvas/launch", {
      method: "POST", cache: "no-store",
      headers: { "Content-Type": "application/json" }, body: "{}",
    });
    r = await resp.json().catch(() => null);
  } catch (e) {}
  if (r && r.state === "error") {
    canvasStatus("启动失败：" + (r.reason || "未知") + (r.log ? "（日志 " + r.log + "）" : ""));
    return;
  }
  const t0 = Date.now();
  const limit = ((r && r.ready_timeout) || 420) * 1000;
  const tick = async () => {
    if (await canvasProbe(u, 2000)) {
      canvasStatus("已连接 " + u);
      frame.src = canvasFlaggedUrl(u);
      return;
    }
    const secs = Math.round((Date.now() - t0) / 1000);
    if (Date.now() - t0 > limit) {
      canvasStatus("等了 " + secs + "s 还没起来，看日志：" + ((r && r.log) || ""));
      return;
    }
    canvasStatus("ComfyUI 正在启动（" + secs + "s，首次含 venv 自愈会久一点）…");
    setTimeout(tick, 2000);
  };
  setTimeout(tick, 2500);
}

function loadCanvasFrame() {
  const frame = document.getElementById("canvas-frame");
  const input = document.getElementById("canvas-url");
  if (!frame) return;
  const u = (((input && input.value) || canvasUrlStored()).trim()) || CANVAS_DEFAULT_URL;
  canvasStatus("载入 " + u);
  canvasShowBoot("ComfyUI（" + u + "）正在载入画布…");
  frame.src = canvasFlaggedUrl(u);
}

// ComfyUI 前端 mount 要 30~60 秒（要加载上百个自定义节点），这段时间 iframe 里只有 Comfy
// 水印，看着就像"起不来"。这里在画布页盖一层带 logo 的等待提示，画布插件用 postMessage
// 报 bsai-canvas-ready 后再揭开；揭开后每次重新载入 iframe 会再盖上。
function canvasBootEl() {
  const view = document.getElementById("view-canvas");
  if (!view) return null;
  let boot = document.getElementById("canvas-boot");
  if (!boot) {
    boot = document.createElement("div");
    boot.id = "canvas-boot";
    boot.style.cssText = "position:absolute;inset:0;z-index:9;display:flex;flex-direction:column;" +
      "align-items:center;justify-content:center;gap:14px;background:rgba(13,16,22,.94);" +
      "color:#e6edf3;font:14px/1.6 system-ui,'Microsoft YaHei',sans-serif;text-align:center;padding:24px";
    boot.innerHTML =
      '<img src="web/bsai-logo.png" alt="BSAI" style="width:84px;height:84px;border-radius:20px;' +
      "box-shadow:0 0 28px rgba(0,212,255,.3)\">" +
      '<div style="font-size:18px;font-weight:600;color:#00d4ff">BSAI Super Canvas 超级画布</div>' +
      '<div id="canvas-boot-msg" style="max-width:480px;color:#a8b3c1">ComfyUI（本机 8181）正在启动，画布就绪后自动进入…</div>' +
      '<div style="color:#6b7684;font-size:12px">首次启动要 30~60 秒：上百个自定义节点要逐个加载，进度只打在控制台</div>';
    view.appendChild(boot);
    if (getComputedStyle(view).position === "static") view.style.position = "relative";
  }
  return boot;
}

function canvasShowBoot(msg) {
  const boot = canvasBootEl();
  if (!boot) return;
  boot.style.display = "flex";
  boot.style.opacity = "1";
  const m = document.getElementById("canvas-boot-msg");
  if (m && msg) m.textContent = msg;
}

function canvasHideBoot() {
  const boot = document.getElementById("canvas-boot");
  if (!boot || boot.style.display === "none") return;
  boot.style.transition = "opacity .3s";
  boot.style.opacity = "0";
  setTimeout(() => { boot.style.display = "none"; }, 320);
}

function mountCanvasPage() {
  const frame = document.getElementById("canvas-frame");
  const input = document.getElementById("canvas-url");
  const btn = document.getElementById("canvas-reload");
  if (!frame || !input || !btn) return;
  // 画布页要刚好铺满窗口可视区：留 64px 的 calc 在有些外壳下会差一截（底下露白条），
  // 所以按实际可视高度算，窗口尺寸变化时再算一次。
  const fitCanvasView = () => {
    const view = document.getElementById("view-canvas");
    if (!view || view.style.display === "none") return;
    const top = view.getBoundingClientRect().top;
    view.style.height = Math.max(320, Math.round(window.innerHeight - top)) + "px";
  };
  // 刚切成 flex 时布局还没结算，直接量到的 top 会偏大（少算一截高度），所以等两帧再量。
  requestAnimationFrame(() => requestAnimationFrame(fitCanvasView));
  if (!mountCanvasPage.fitted) {
    mountCanvasPage.fitted = true;
    window.addEventListener("resize", fitCanvasView);
  }
  if (!mountCanvasPage.wired) {
    mountCanvasPage.wired = true;
    input.value = canvasUrlStored();
    btn.addEventListener("click", () => {
      const u = ((input.value || "").trim()) || CANVAS_DEFAULT_URL;
      try { localStorage.setItem("strata.canvas.url", u); } catch (e) {}
      canvasEnsureFrame();   // 打开/刷新 = 探端口 → 没起就拉启动器 → 起来再载入
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); btn.click(); }
    });
    frame.addEventListener("load", () => canvasStatus("已连接 " + (input.value || "")));
    frame.addEventListener("error", () => canvasStatus("载入失败：确认 ComfyUI 已启动"));
    // 画布插件就绪信号 → 揭掉等待遮罩；父页再回 ping 一次，防止信号早于监听到达
    window.addEventListener("message", (ev) => {
      const d = ev.data || {};
      if (!d || d.type !== "bsai-canvas-ready") return;
      canvasHideBoot();
      canvasStatus("画布已就绪 " + (d.href || ""));
    });
    mountCanvasPage.bootPoll = setInterval(() => {
      const boot = document.getElementById("canvas-boot");
      if (!boot || boot.style.display === "none") return;
      const f = document.getElementById("canvas-frame");
      try { if (f && f.contentWindow) f.contentWindow.postMessage({ type: "bsai-canvas-ping" }, "*"); } catch (e) {}
    }, 2000);
    const start = document.getElementById("canvas-start");
    if (start) start.addEventListener("click", () => { canvasStatus("手动启动 ComfyUI …"); canvasEnsureFrame(); });
    // 工作台页面的 CSP（PAGE_CSP）在旧版里是 frame-src 'none'，iframe 会被挡成「已阻止此内容」；
    // 放行版要重启工作台才生效，这个按钮让用户当下也能进画布（新窗口不受父页 CSP 约束）。
    const pop = document.getElementById("canvas-popout");
    if (pop) {
      pop.addEventListener("click", () => {
        const u = ((input.value || "").trim()) || CANVAS_DEFAULT_URL;
        try { localStorage.setItem("strata.canvas.url", u); } catch (e) {}
        window.open(canvasFlaggedUrl(u), "_blank", "noopener");
      });
    }
  }
  if (!frame.getAttribute("src")) canvasEnsureFrame();
}

// ===== BSAI Sidebar Logic =====
function initBsaiSidebar() {
  const menuItems = document.querySelectorAll(".bsai-menu-item");
  if (!menuItems.length) return;
  
  menuItems.forEach(item => {
    item.addEventListener("click", () => {
      // 点亮的只有左栏这一项（canvas 就是 BSAI Super Canvas，其它页同理）
      setMenuActive(item.dataset.page);
      // 换了页面，模型档位的高亮口径（对话页才用蓝底）要跟着重算
      paintModelState(MODEL_STATE.current, true);
      
      const page = item.dataset.page;
      console.log("Switch to page:", page);
      
      // Hide all views first
      const allViews = [
        "view-chat", "view-work", "view-plugins", "view-assistant",
        "view-automation", "view-templates", "view-outputs", "view-canvas"
      ];
      allViews.forEach(v => {
        const el = document.getElementById(v);
        if (el) el.style.display = "none";
      });
      
      // Show current view
      const viewMap = {
        chat: "view-chat",
        work: "view-work",
        plugins: "view-plugins",
        assistant: "view-assistant",
        automation: "view-automation",
        templates: "view-templates",
        outputs: "view-outputs",
        canvas: "view-canvas"
      };
      const targetView = document.getElementById(viewMap[page]);
      if (targetView) {
        targetView.style.display = "";
        // BSAI Super Canvas超级画布：整页做成上下两段（工具条 + iframe 撑满剩余高度）
        if (page === "canvas") targetView.style.display = "flex";
      }

      // BSAI Super Canvas超级画布：首次进入时装载 ComfyUI（带 ?bsai_canvas=1）
      if (page === "canvas") mountCanvasPage();
      
      // Hide top header on work page
      const header = document.querySelector(".st-header");
      if (page === "work" || page === "canvas") {
        header.style.display = "none";
      } else {
        header.style.display = "";
      }
      
      // If clicking new chat, clear the chat
      if (page === "chat") {
        const newBtn = document.getElementById("new-btn");
        if (newBtn) newBtn.click();
      }
    });
    
    // Hover effect
    item.addEventListener("mouseenter", () => {
      if (!item.classList.contains("active")) {
        item.style.background = "rgba(255,255,255,0.05)";
      }
    });
    item.addEventListener("mouseleave", () => {
      if (!item.classList.contains("active")) {
        item.style.background = "transparent";
      }
    });
  });

  // ===== Template cards: click to fill input =====
  const templates = {
    "code": "You are a professional coding expert. Write code, debug issues and optimise performance for me. Output clean code blocks and add a short explanation after the code.",
    "copy": "You are a professional copywriter. Write blog posts, product copy and short-video scripts for me. Keep the writing vivid and persuasive, in the language I use.",
    "image-reverse": "You are an AI-art prompt expert. I will upload an image; reverse-engineer a detailed prompt suitable for AI art, covering subject, style, lighting, composition and colour.",
    "game": "You are a game development expert. Build a simple browser mini-game (HTML+JS+CSS) that runs as-is, with game-over and score tracking.",
  };
  
  document.querySelectorAll(".template-card").forEach(card => {
    card.addEventListener("click", () => {
      const tpl = card.dataset.template;
      const text = templates[tpl];
      if (!text) return;
      
      // Fill chat input
      const chatInput = document.getElementById("input");
      if (chatInput) {
        chatInput.value = text;
        chatInput.focus();
      }
      
      // Switch back to chat page
      const chatItem = document.querySelector('.bsai-menu-item[data-page="chat"]');
      if (chatItem) chatItem.click();
    });
  });

  // ===== Assistant cards: click to set role =====
  const assistants = {
    "coder": "Act as a professional full-stack engineer. You know Python, JavaScript and HTML/CSS well and write code, debug issues, design architecture and optimise performance. Reply in the language I use and wrap code in ```.",
    "writer": "Act as a professional copywriter. You write blog posts, product copy, short-video scripts and marketing copy. Keep the writing vivid and persuasive, in the language I use.",
    "artist": "Act as an AI-art prompt expert. You reverse-engineer prompts from images and know many art styles (anime, photoreal, cinematic, product shots, etc.). Give detailed prompts that can be used directly for AI art.",
    "analyst": "Act as a data analysis expert. You are strong in data cleaning, statistical analysis, Excel formulas and chart design. Explain your analysis in clear steps.",
  };
  
  document.querySelectorAll(".assistant-card").forEach(card => {
    card.addEventListener("click", () => {
      const asst = card.dataset.assistant;
      const text = assistants[asst];
      if (!text) return;
      
      // Fill chat input
      const chatInput = document.getElementById("input");
      if (chatInput) {
        chatInput.value = text + "\n\nConfirm you understand this role, then wait for my question.";
        chatInput.focus();
      }
      
      // Switch back to chat page
      const chatItem = document.querySelector('.bsai-menu-item[data-page="chat"]');
      if (chatItem) chatItem.click();
    });
  });
}

// Multiple sync attempts to make sure it works even with network delay
window.addEventListener("load", () => {
  setTimeout(loadCurrentModel, 1000);
  setTimeout(loadCurrentModel, 3000);
  setTimeout(loadCurrentModel, 6000);
});
