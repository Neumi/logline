// Shared by all pages: header/nav, server clock, live connection, API helper, formatting.
// Plain ES module, no build step, no external resources.

export const $ = (id) => document.getElementById(id);

/** Create an element: h("div", {class: "x", onclick: fn}, "text", child, …) */
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : String(c));
  }
  return el;
}

/** localStorage that never throws (private mode, full storage). */
export const store = {
  get: (k, fallback = "") => { try { return localStorage.getItem(k) ?? fallback; } catch { return fallback; } },
  set: (k, v) => { try { if (v === "" || v == null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch {} },
};

// ---------- server time ----------
let offsetMs = 0;
export const serverNow = () => new Date(Date.now() + offsetMs);
export const syncClock = (iso) => { if (iso) offsetMs = Date.parse(iso) - Date.now(); };

// ---------- API ----------
export async function api(path, { method = "GET", body } = {}) {
  const headers = {};
  const raw = body instanceof Blob; // a file, sent as it is (e.g. a GeoTIFF upload)
  if (body !== undefined) headers["Content-Type"] = raw ? body.type || "application/octet-stream" : "application/json";
  const r = await fetch(path, { method, headers, body: body === undefined || raw ? body : JSON.stringify(body) });
  if (r.status === 204) return null;
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new Error(errorText(data) || `${r.status} ${r.statusText}`);
  return data;
}
function errorText(data) {
  if (!data) return "";
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("\n");
  }
  return JSON.stringify(data);
}

// ---------- live connection (one per page, auto-reconnect) ----------
const handlers = {};
export function onLive(topic, fn) { (handlers[topic] ||= []).push(fn); }
function dispatch(topic, data) { for (const fn of handlers[topic] || []) fn(data); }

function connect(retryMs = 500) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/live`);
  ws.onopen = () => { setConn(true); retryMs = 500; };
  ws.onclose = () => {
    setConn(false);
    setTimeout(() => connect(Math.min(retryMs * 2, 10000)), retryMs);
  };
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    syncClock(msg.server_time);
    if (msg.type === "hello") dispatch("hello", msg);
    else if (msg.type === "batch") for (const { topic, data } of msg.items) dispatch(topic, data);
  };
}
function setConn(ok) {
  dispatch("connection", ok);
  const el = $("conn");
  if (!el) return;
  el.textContent = ok ? "connected" : "offline";
  el.className = "badge " + (ok ? "ok" : "bad");
  el.title = ok ? "Connected to the Logline server" : "No connection to the server: reconnecting…";
}

// ---------- header ----------
const PAGES = [
  ["/", "Chart"],
  ["/instruments", "Instruments"],
  ["/sonar", "Sonar"],
  ["/routes", "Routes"],
  ["/data", "History"],
  ["/settings/sources", "Settings"],
];
const SETTINGS_TABS = [
  ["/settings/sources", "Data sources"],
  ["/settings/boat", "Boat"],
  ["/settings/map", "Map & charts"],
];
const inSettings = (path) => path.startsWith("/settings");
const isActive = (href) => location.pathname === href || (inSettings(href) && inSettings(location.pathname));

// ---------- source colours (from the server, so every page agrees) ----------
const colors = {};
const colorListeners = [];
export const sourceColor = (name) => colors[name] || "#8b949e";
export function onSourceColors(fn) { colorListeners.push(fn); }
function updateColors(health) {
  let changed = false;
  for (const s of health.sources) {
    if (colors[s.name] !== s.color) { colors[s.name] = s.color; changed = true; }
  }
  if (changed) for (const fn of colorListeners) fn();
}

// ---------- the boat in use (/api/info) ----------
let info = null;
const infoListeners = [];
export const currentInfo = () => info;
/** Called with /api/info ({boat, user, mode, …}) now (if loaded) and on every change. */
export function onInfo(fn) { infoListeners.push(fn); if (info) fn(info); }
async function loadInfo() {
  info = await api("/api/info");
  syncClock(info.server_time);
  const b = $("boat-name");
  if (b) b.textContent = info.boat ? info.boat.name : "no boat";
  for (const fn of infoListeners) fn(info);
}

export function initPage() {
  const header = h("header", {},
    h("a", { class: "brand", href: "/", title: "Logline — chart plotter" }, logo(), "Logline"),
    h("nav", {}, PAGES.map(([href, label]) =>
      h("a", { href, class: isActive(href) ? "active" : null }, label))),
    h("a", { id: "boat-name", class: "muted", href: "/settings/boat", title: "The boat in use (Settings → Boat)" }),
    h("span", { id: "mode", class: "badge warn", hidden: true }, "REPLAY"),
    h("span", { class: "spacer" }),
    h("a", { id: "sources-summary", class: "muted", href: "/settings/sources" }),
    h("span", { id: "clock", title: "Time (UTC)" }, "--:--:--"),
    h("span", { id: "conn", class: "badge bad" }, "offline"),
  );
  document.body.prepend(header);
  favicon();
  if (inSettings(location.pathname)) {
    header.after(h("div", { class: "subnav" }, SETTINGS_TABS.map(([href, label]) =>
      h("a", { href, class: location.pathname === href ? "active" : null }, label))));
  }
  setInterval(() => { $("clock").textContent = `${serverNow().toISOString().slice(11, 19)} UTC`; }, 250);
  onLive("hello", (msg) => summarize(msg.health));
  onLive("health", summarize);
  onLive("settings", ({ doc }) => { if (["nav", "boats"].includes(doc)) loadInfo().catch(console.error); });
  loadInfo().catch(console.error);
  connect();
}

// the logo: a log line trailing through the water (as on the project page, site/index.html)
const LOGO_PATH = "M3 17c3-6 6 2 9-4s5-5 9-6";
const LOGO_COLOR = "#58a6ff";

function logo() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "20");
  svg.setAttribute("height", "20");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = `<path d="${LOGO_PATH}" fill="none" stroke="${LOGO_COLOR}" stroke-width="2.5" stroke-linecap="round"/>`;
  return svg;
}

function favicon() {
  if (document.querySelector('link[rel="icon"]')) return;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="${LOGO_PATH}" fill="none" stroke="${LOGO_COLOR}" stroke-width="2.5" stroke-linecap="round"/></svg>`;
  document.head.append(h("link", { rel: "icon", type: "image/svg+xml", href: `data:image/svg+xml,${encodeURIComponent(svg)}` }));
}

function summarize(health) {
  updateColors(health);
  $("mode").hidden = health.mode !== "replay";
  const active = health.sources.filter((s) => s.state !== "disabled");
  const bad = active.filter((s) => s.state !== "ok");
  const el = $("sources-summary");
  el.textContent = `sources ${active.length - bad.length}/${active.length} ok`;
  el.className = bad.length ? "warn-text" : "muted";
  el.title = bad.map((s) => `${s.name}: ${s.state}`).join("\n") || "All data sources are receiving";
}

// ---------- formatting ----------
export function fmt(v, digits) {
  if (v === null || v === undefined) return "—";
  if (typeof v !== "number") return String(v);
  if (digits !== undefined) return v.toFixed(digits);
  if (Number.isInteger(v)) return String(v);
  const a = Math.abs(v);
  if (a !== 0 && a < 0.01) return v.toPrecision(3);
  return v.toFixed(a >= 1000 ? 1 : a >= 100 ? 2 : 3);
}

/** Degrees and decimal minutes, as on a chart: 54°25.123′N 010°13.456′E */
export function fmtLatLon(lat, lon) {
  if (lat == null || lon == null) return "—";
  return `${fmtLat(lat)} ${fmtLon(lon)}`;
}
const dm = (v, width, p, n) => {
  const a = Math.abs(v), d = Math.floor(a);
  return `${String(d).padStart(width, "0")}°${((a - d) * 60).toFixed(3).padStart(6, "0")}′${v >= 0 ? p : n}`;
};
export const fmtLat = (v) => (v == null ? "—" : dm(v, 2, "N", "S"));
export const fmtLon = (v) => (v == null ? "—" : dm(v, 3, "E", "W"));

/** A bearing or course: "045°". */
export const fmtDeg = (v) => (v == null ? "—" : `${String(Math.round(((v % 360) + 360) % 360) % 360).padStart(3, "0")}°`);
/** A distance in nautical miles: 0.42 nm, 12.3 nm; under 0.1 nm in metres. */
export function fmtNm(nm) {
  if (nm == null) return "—";
  if (nm < 0.1) return `${Math.round(nm * 1852)} m`;
  return `${nm.toFixed(nm < 10 ? 2 : 1)} nm`;
}

/** A duration for people: "45 s", "12 min", "1 h 05 min", "2 d 3 h". */
export function fmtDuration(seconds) {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  const s = Math.round(seconds);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`;
}

/** An ETA as local clock time ("14:35", with the date when not today). */
export function fmtEta(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? time : `${d.toLocaleDateString([], { day: "numeric", month: "short" })} ${time}`;
}

/** How long ago `iso` was, against `now` (default: the server clock): "8 s", "12 min". */
export function fmtAge(iso, now = serverNow()) {
  if (!iso) return "—";
  const s = Math.max(0, (now - Date.parse(iso)) / 1000);
  return s < 120 ? `${s.toFixed(0)} s` : s < 7200 ? `${(s / 60).toFixed(0)} min` : `${(s / 3600).toFixed(1)} h`;
}

export function toast(text, kind = "ok") {
  const el = h("div", { class: `toast ${kind}` }, text);
  document.body.append(el);
  setTimeout(() => el.remove(), kind === "bad" ? 8000 : 3000);
}
