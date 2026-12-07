// Loaded first on every page of the browser demo (demo/build.py puts it in <head>).
// Runs the demo backend in this page and connects Logline's unchanged frontend to it:
//   • fetch("…/api/…") is answered by server.js instead of the network,
//   • new WebSocket("…/ws/live") gets the runtime's live data,
//   • download links (GPX, TOML, GeoJSON) are made in the browser,
//   • depth grids and seamarks come from the repository (demo/data, mapdata.js), the
//     background is the built-in world map like on the server; OpenStreetMap tiles
//     (online, with their attribution) can be chosen under Settings → Map & charts,
//   • a banner says what this is, and offers "Choose serial port" and "Reset demo".
import { MapData } from "./mapdata.js";
import { Runtime } from "./runtime.js";
import { Server } from "./server.js";
import { Store } from "./store.js";
import { choosePort, supported as serialSupported } from "./webserial.js";

const BASE = new URL("..", import.meta.url).pathname.replace(/\/$/, ""); // "" or "/<repo>"
const OSM_SENTINEL = `${BASE}/tiles/osm/{z}/{x}/{y}.png`; // the "tile set" the demo offers
const OSM_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const OSM_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors';

const GMRT_ATTRIBUTION = 'depth <a href="https://www.gmrt.org" target="_blank" rel="noopener">GMRT</a> (CC BY 4.0)';

const realFetch = window.fetch.bind(window);
const RealWebSocket = window.WebSocket;
const store = new Store();
let rt = null, server = null, charts = { charts: [] };

const ready = (async () => {
  const get = async (path, fallback) => {
    try { const r = await realFetch(BASE + path); return r.ok ? await r.json() : fallback; } catch { return fallback; }
  };
  const fx = await get("/demo/fixtures.json", null);
  if (!fx) throw new Error("demo/fixtures.json is missing: build the demo with demo/build.py");
  charts = await get("/demo/data/charts.json", { charts: [] });
  rt = new Runtime(fx, store);
  rt.start();
  const load = async (path) => {
    const r = await realFetch(`${BASE}/demo/data/${path}`);
    return r.ok ? r.arrayBuffer() : null;
  };
  const mapdata = new MapData(load, fx.seamark_line_area_types || []);
  server = new Server(rt, { charts, osmTileUrl: OSM_SENTINEL, mapdata });
  window.loglineDemo = { rt, server, store }; // for poking around in the console
})();
ready.catch((e) => { console.error(e); banner(`The demo could not start: ${e.message}`); });

// --- fetch ---
function apiPath(url) {
  const u = new URL(url, location.href);
  if (u.origin !== location.origin || !u.pathname.startsWith(`${BASE}/api/`)) return null;
  return u;
}

async function callApi(u, method = "GET", rawBody = undefined) {
  await ready;
  let body = rawBody;
  if (body instanceof Blob) body = await body.text();
  if (typeof body === "string") { try { body = JSON.parse(body); } catch { /* text (GPX, TOML) */ } }
  return server.handle({ method: method.toUpperCase(), path: u.pathname.slice(BASE.length), query: u.searchParams, body });
}

function toResponse(res) {
  if (res.status === 204) return new Response(null, { status: 204 });
  const text = res.text ?? JSON.stringify(res.body);
  return new Response(text, { status: res.status, headers: res.headers || { "Content-Type": "application/json" } });
}

window.fetch = async (input, init = {}) => {
  const url = input instanceof Request ? input.url : String(input);
  const u = apiPath(url);
  if (!u) return realFetch(input, init);
  const method = init.method || (input instanceof Request ? input.method : "GET");
  const body = init.body ?? (input instanceof Request && method !== "GET" ? await input.text() : undefined);
  return toResponse(await callApi(u, method, body));
};

// --- WebSocket ---
class DemoSocket extends EventTarget {
  static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
  constructor(url) {
    super();
    this.url = url;
    this.readyState = 0;
    this.onopen = this.onmessage = this.onclose = this.onerror = null;
    this.queue = [];
    this.unsubscribe = null;
    ready.then(() => this.open(), () => this.fire("close", new CloseEvent("close", { code: 1011 })));
  }
  fire(type, ev) {
    if (type === "close") this.readyState = 3;
    this.dispatchEvent(ev);
    this[`on${type}`]?.(ev);
  }
  sendJson(obj) { if (this.readyState === 1) this.fire("message", new MessageEvent("message", { data: JSON.stringify(obj) })); }
  open() {
    if (this.readyState !== 0) return;
    this.readyState = 1;
    this.fire("open", new Event("open"));
    const now = new Date().toISOString();
    if (this.url.endsWith("/ws/sonar")) { this.sendJson({ type: "hello", server_time: now, lines: [] }); return; }
    this.sendJson({ type: "hello", server_time: now, latest: rt.latest.toDict(), health: rt.healthReport(), nav: rt.nav.state, ais: rt.aisState });
    this.unsubscribe = rt.subscribe((topic, data) => { if (topic !== "sonar") this.queue.push({ topic, data }); });
    this.timer = setInterval(() => {
      if (!this.queue.length) return;
      this.sendJson({ type: "batch", server_time: new Date().toISOString(), items: this.queue.splice(0, 500) });
    }, 100);
  }
  send() { /* the live socket is one-way */ }
  close() {
    if (this.readyState >= 2) return;
    this.unsubscribe?.();
    clearInterval(this.timer);
    this.fire("close", new CloseEvent("close", { code: 1000 }));
  }
}
window.WebSocket = function WebSocket(url, protocols) {
  const path = new URL(url, location.href).pathname;
  if (path.endsWith("/ws/live") || path.endsWith("/ws/sonar")) return new DemoSocket(String(url));
  return new RealWebSocket(url, protocols);
};
Object.assign(window.WebSocket, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3, prototype: RealWebSocket.prototype });

// --- downloads: <a href="…/api/…" download> ---
document.addEventListener("click", async (ev) => {
  const a = ev.target.closest?.("a[href]");
  if (!a || ev.defaultPrevented) return;
  const u = apiPath(a.href);
  if (!u) return;
  ev.preventDefault();
  const res = await callApi(u);
  if (res.status >= 400) { alert(res.body?.detail || `error ${res.status}`); return; }
  const name = /filename="([^"]+)"/.exec(res.headers?.["Content-Disposition"] || "")?.[1] || a.getAttribute("download") || "download";
  const blob = new Blob([res.text ?? JSON.stringify(res.body, null, 2)], { type: res.headers?.["Content-Type"] || "application/json" });
  const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}, true);

// --- map tiles: OpenStreetMap (online, if chosen), charts from the repository ---
if (window.L) {
  const tileLayer = L.tileLayer;
  L.tileLayer = (url, options = {}) => {
    if (url === OSM_SENTINEL) {
      return tileLayer(OSM_URL, { ...options, maxZoom: 20, maxNativeZoom: 19, attribution: OSM_ATTRIBUTION, crossOrigin: true });
    }
    const chart = /\/api\/charts\/([^/]+)\/tiles\//.exec(url);
    if (chart) {
      const id = decodeURIComponent(chart[1]);
      const c = charts.charts.find((x) => x.id === id) || {};
      return tileLayer(`${BASE}/demo/data/charts/${chart[1]}/{z}/{x}/{y}.${c.tile_format || "png"}`, { ...options, attribution: c.attribution || "" });
    }
    return tileLayer(url, options);
  };
  // the depth grid from the repository (demo/data/depth) needs its credit on the map
  L.Map.addInitHook(function creditDepth() {
    this.attributionControl?.addAttribution(GMRT_ATTRIBUTION);
  });
}

// --- the banner ---
function banner(error) {
  const el = document.createElement("div");
  el.className = "demo-banner";
  el.innerHTML = `<style>
    .demo-banner{position:fixed;left:8px;bottom:8px;z-index:10000;max-width:min(560px,calc(100vw - 16px));display:flex;gap:6px;align-items:center;flex-wrap:wrap;
      padding:6px 10px;border-radius:8px;background:rgba(20,24,30,.92);color:#e6edf3;font:12px/1.4 system-ui,sans-serif;box-shadow:0 2px 8px rgba(0,0,0,.4)}
    .demo-banner b{color:#f2a541}.demo-banner button{font:inherit;padding:2px 8px;border-radius:5px;border:1px solid #555;background:#2d333b;color:inherit;cursor:pointer}
    .demo-banner .msg{flex-basis:100%;color:#9fb3c8}.demo-banner .err{color:#ff7b72}.demo-banner a{color:#58a6ff}
    .demo-banner.min>:not(.toggle){display:none}</style>
    <b>Logline demo</b><span>Simulated boat off Kiel. <b>Not for navigation.</b> Your changes stay in this browser.</span>
    <button class="serial" title="Connect a device on a serial port (Chrome, Edge)">Choose serial port</button>
    <button class="reset" title="Forget all changes made in this demo">Reset demo</button>
    <a href="https://github.com/" class="about" target="_blank" rel="noopener" hidden>About</a>
    <button class="toggle" title="Hide or show this box">–</button>
    <span class="msg"></span>`;
  const msg = el.querySelector(".msg");
  const say = (text, bad = false) => { msg.textContent = text; msg.classList.toggle("err", bad); };
  if (error) say(error, true);
  el.querySelector(".reset").onclick = () => {
    if (!confirm("Reset the demo? Your sources, routes, waypoints, drawings and settings in this browser are deleted.")) return;
    store.clear();
    location.reload();
  };
  const serial = el.querySelector(".serial");
  if (!serialSupported()) serial.title = "Web Serial needs Chrome or Edge on a desktop computer";
  serial.onclick = async () => {
    try {
      const id = await choosePort();
      await ready;
      const existing = rt.configs().filter((c) => c.kind === "webserial");
      if (existing.length) {
        for (const c of existing) rt.restartSource(c.name);
        say(`Port ${id} allowed: the Web Serial source restarts. Baud rate and port: Settings → Sources.`);
      } else {
        rt.addSource({ name: "serial", kind: "webserial", parser: "nmea", options: { port: id === "serial" ? "" : id, baudrate: 4800 } });
        say(`Port ${id} allowed: added the source "serial" (NMEA 0183, 4800 baud). Change it in Settings → Sources.`);
      }
    } catch (e) {
      if (e.name !== "NotFoundError") say(e.message, true); // NotFoundError: the user cancelled
    }
  };
  el.querySelector(".toggle").onclick = () => el.classList.toggle("min");
  const add = () => document.body.append(el);
  if (document.body) add(); else document.addEventListener("DOMContentLoaded", add);
  const repo = document.querySelector('meta[name="logline-repo"]')?.content;
  if (repo) Object.assign(el.querySelector(".about"), { href: repo, hidden: false });
}
banner();
