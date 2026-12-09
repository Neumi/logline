// Data page: channel catalogue grouped by source + configurable history charts.
//
// The view (charts, their channels, time range) is saved per browser and can be
// shared as a link (#v=…). /data#add=nmea.sog or #add=nmea.* adds channels to
// a new chart, e.g. from the dashboard. "*.sog" (any source, as in the boat setup) is
// the source currently sending it (chanref.js).
import { $, api, fmt, h, initPage, onLive, onSourceColors, serverNow, sourceColor, toast } from "/static/common.js";
import { HistoryChart } from "/static/charts.js";
import { resolveChannel, resolveChannels } from "/static/chanref.js";

const store = {
  get: (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } },
  set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

const st = {
  catalog: new Map(), // channel → {channel, source, field, unit, value, received, color}
  view: { charts: [], range: { minutes: 60 } }, // range: {minutes} (live) or {start, end} (s)
  active: 0,
  charts: [], // HistoryChart per view chart
  catalogDirty: false,
  sourceOrder: [], // configured source names, for "*.field" channels (chanref.js)
};

const isLive = () => "minutes" in st.view.range;

// ---------- view state ----------
function saveView() {
  store.set("data.view", st.view);
}

async function defaultView() {
  try {
    const info = await api("/api/info");
    const c = info.boat?.channels || {};
    const pick = (...refs) => resolveChannels(refs, st.catalog.values(), st.sourceOrder);
    const charts = [pick(c.sog, c.stw), pick(c.depth), pick(c.wind_speed)].filter((x) => x.length);
    return {
      charts: charts.length ? charts : [[]], // nothing heard yet: one empty chart
      range: { minutes: 60 },
    };
  } catch { return { charts: [[]], range: { minutes: 60 } }; }
}

function expand(pattern) {
  if (pattern.startsWith("*.")) {
    const channel = resolveChannel(pattern, st.catalog.values(), st.sourceOrder);
    return channel ? [channel] : [];
  }
  if (pattern.endsWith(".*")) {
    const prefix = pattern.slice(0, -1);
    return [...st.catalog.keys()].filter((c) => c.startsWith(prefix) && isNumeric(st.catalog.get(c)));
  }
  return [pattern];
}

const isNumeric = (c) => c.value === undefined || c.value === null || typeof c.value === "number";

// ---------- catalogue ----------
async function loadCatalog() {
  const list = await api("/api/channels");
  st.catalog = new Map(list.filter(isNumeric).map((c) => [c.channel, c]));
  renderCatalog();
}

function renderCatalog() {
  const filter = $("filter").value.trim().toLowerCase();
  const bySource = new Map();
  for (const c of st.catalog.values()) {
    if (filter && !c.channel.toLowerCase().includes(filter)) continue;
    if (!bySource.has(c.source)) bySource.set(c.source, []);
    bySource.get(c.source).push(c);
  }
  const selected = new Set(st.view.charts[st.active] || []);
  $("catalog").replaceChildren(...[...bySource].map(([source, chans]) =>
    h("div", { class: "source-group", style: { "--src": sourceColor(source) } },
      h("div", { class: "sg-head" }, h("span", { class: "name" }, source),
        h("span", { class: "spacer" }),
        h("a", { href: "#", onclick: (e) => { e.preventDefault(); addToActive(chans.map((c) => c.channel)); }, title: "Add all to the highlighted chart" }, "all")),
      h("div", { class: "sg-body" }, chans.map((c) =>
        h("div", {
          class: "ch-row" + (selected.has(c.channel) ? " on" : "") + (c.received ? "" : " recorded"),
          "data-ch": c.channel,
          title: c.received ? c.channel : `${c.channel} — recorded only, no live data`,
          onclick: () => toggleChannel(c.channel),
        },
        h("span", { class: "f" }, c.field),
        h("span", { class: "v" }, fmt(c.value)),
        h("span", { class: "u" }, c.unit || "")))))));
}

function updateCatalogValues() {
  for (const row of $("catalog").querySelectorAll(".ch-row")) {
    const c = st.catalog.get(row.dataset.ch);
    if (c) row.querySelector(".v").textContent = fmt(c.value);
  }
}

// ---------- charts ----------
function chartChannels(list) {
  return list.map((ch) => {
    const c = st.catalog.get(ch);
    const [source, ...rest] = ch.split(".");
    return { channel: ch, source, field: rest.join("."), unit: c?.unit || null };
  });
}

function renderCharts() {
  for (const c of st.charts) c.destroy();
  st.charts = [];
  if (!st.view.charts.length) st.view.charts.push([]);
  st.active = Math.min(st.active, st.view.charts.length - 1);
  const height = st.view.charts.length === 1 ? 380 : 240;
  $("charts").replaceChildren(...st.view.charts.map((channels, i) => {
    const el = h("div", { class: "chart" + (i === st.active ? " active" : ""), onclick: () => setActive(i) },
      h("div", { class: "chart-head" },
        h("span", { class: "muted" }, `Chart ${i + 1}`),
        i === st.active ? h("span", { class: "hint" }, "← channels you click are added here") : null,
        h("span", { class: "spacer" }),
        h("button", { title: "Remove chart", onclick: (e) => { e.stopPropagation(); removeChart(i); } }, "✕")));
    const chart = new HistoryChart(el, {
      height,
      emptyText: "Click channels on the left to add them to this chart.",
      onRemove: (ch) => { st.view.charts[i] = st.view.charts[i].filter((c) => c !== ch); changed(i); },
      onZoom: (a, b) => setRange({ start: a, end: b }),
    });
    chart.setChannels(chartChannels(channels));
    st.charts.push(chart);
    return el;
  }));
  loadAll();
}

function setActive(i) {
  if (st.active === i) return;
  st.active = i;
  document.querySelectorAll(".chart").forEach((el, j) => el.classList.toggle("active", j === i));
  document.querySelectorAll(".chart-head .hint").forEach((el) => el.remove());
  document.querySelectorAll(".chart")[i]?.querySelector(".chart-head .muted")
    ?.after(h("span", { class: "hint" }, "← channels you click are added here"));
  renderCatalog();
}

function changed(i) {
  saveView();
  st.charts[i].setChannels(chartChannels(st.view.charts[i]));
  loadChart(i);
  renderCatalog();
}

function toggleChannel(ch) {
  const list = st.view.charts[st.active];
  st.view.charts[st.active] = list.includes(ch) ? list.filter((c) => c !== ch) : [...list, ch];
  changed(st.active);
}

function addToActive(chs) {
  const list = st.view.charts[st.active];
  st.view.charts[st.active] = [...list, ...chs.filter((c) => !list.includes(c))];
  changed(st.active);
}

function removeChart(i) {
  st.view.charts.splice(i, 1);
  st.active = Math.max(0, Math.min(st.active, st.view.charts.length - 1));
  saveView();
  renderCharts();
  renderCatalog();
}

// ---------- time range ----------
function setRange(range) {
  st.view.range = range;
  saveView();
  renderRangeControls();
  loadAll();
}

const toInput = (sec) => new Date(sec * 1000).toISOString().slice(0, 19);
const fromInput = (v) => Date.parse(v + "Z") / 1000;

function renderRangeControls() {
  const r = st.view.range;
  for (const b of $("presets").querySelectorAll("button")) b.classList.toggle("on", isLive() && Number(b.dataset.min) === r.minutes);
  const now = serverNow().getTime() / 1000;
  const [a, b] = isLive() ? [now - r.minutes * 60, now] : [r.start, r.end];
  $("start").value = toInput(a);
  $("end").value = toInput(b);
  const badge = $("live-state");
  badge.textContent = isLive() ? "● live" : "fixed range";
  badge.className = "badge " + (isLive() ? "ok" : "warn");
  badge.title = isLive() ? "Following live data" : "Click a preset to return to live data";
}

function queryRange() {
  const r = st.view.range;
  return isLive() ? `minutes=${r.minutes}` : `start=${new Date(r.start * 1000).toISOString()}&end=${new Date(r.end * 1000).toISOString()}`;
}

async function loadChart(i) {
  const channels = st.view.charts[i];
  const chart = st.charts[i];
  if (!chart || !channels.length) return;
  const width = Math.max(300, chart.plotEl.clientWidth || 800);
  const q = channels.map((c) => `channel=${encodeURIComponent(c)}`).join("&");
  try {
    const resp = await api(`/api/history?${q}&${queryRange()}&max_points=${Math.min(4000, width)}`);
    chart.setHistory(resp);
    if (isLive()) chart.follow(st.view.range.minutes * 60);
    else chart.showRange(st.view.range.start, st.view.range.end);
  } catch (e) { toast(e.message, "bad"); }
}

function loadAll() { st.view.charts.forEach((_, i) => loadChart(i)); }

// ---------- live ----------
onLive("sample", (s) => {
  const t = Date.parse(s.received) / 1000;
  for (const [name, value] of Object.entries(s.fields)) {
    const ch = `${s.source}.${name}`;
    const c = st.catalog.get(ch);
    if (c) { c.value = value; c.received = s.received; } else if (typeof value === "number") st.catalogDirty = true;
    if (isLive()) for (const chart of st.charts) chart.append(ch, t, value);
  }
});
onSourceColors(() => { renderCatalog(); for (const c of st.charts) c.recolor(); });
setInterval(updateCatalogValues, 1000);
setInterval(() => { if (st.catalogDirty) { st.catalogDirty = false; loadCatalog().catch(() => {}); } }, 5000);
setInterval(() => { if (isLive()) renderRangeControls(); }, 1000);

// ---------- controls ----------
$("presets").addEventListener("click", (e) => { if (e.target.dataset.min) setRange({ minutes: Number(e.target.dataset.min) }); });
$("apply").addEventListener("click", () => {
  const a = fromInput($("start").value), b = fromInput($("end").value);
  if (!(a < b)) { toast("Start must be before end.", "bad"); return; }
  setRange({ start: a, end: b });
});
$("add-chart").addEventListener("click", () => {
  st.view.charts.push([]);
  st.active = st.view.charts.length - 1;
  saveView();
  renderCharts();
  renderCatalog();
});
$("filter").addEventListener("input", renderCatalog);
$("copy-link").addEventListener("click", async () => {
  const url = `${location.origin}/data#v=${encodeURIComponent(JSON.stringify(st.view))}`;
  try { await navigator.clipboard.writeText(url); toast("Link copied."); }
  catch { prompt("Copy this link:", url); }
});

// ---------- start ----------
initPage();
(async () => {
  await loadCatalog();
  st.sourceOrder = await api("/api/sources").then((l) => l.map((s) => s.config.name)).catch(() => []);
  const hash = new URLSearchParams(location.hash.slice(1));
  if (hash.get("v")) {
    try { st.view = JSON.parse(hash.get("v")); } catch { toast("Invalid view link.", "bad"); }
  } else {
    st.view = store.get("data.view") || (await defaultView());
  }
  // views saved or shared with "*.field" channels (before chanref.js) → real channels
  st.view.charts = st.view.charts.map((c) => resolveChannels(c, st.catalog.values(), st.sourceOrder));
  if (hash.get("add")) {
    const add = hash.get("add").split(",").flatMap(expand);
    if (add.length) { st.view.charts.push(add); st.active = st.view.charts.length - 1; }
    st.view.range = { minutes: 60 };
  }
  if (hash.size) history.replaceState(null, "", location.pathname);
  saveView();
  renderRangeControls();
  renderCharts();
  renderCatalog();
})().catch((e) => toast(e.message, "bad"));
