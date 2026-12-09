// Sonar: the echogram of an Open Echo sonar (parsers/openecho.py), as a window on the chart
// and the Instruments page (widgets.js) and as the Sonar page. One connection to
// /ws/sonar per page, shared by every view: the recent lines on connect, then each new one.
//
// The echogram scrolls from right (now) to left; down is deeper. Colours from weak (dark
// blue) to strong (red): the bottom is the strong band, fish small arcs above it, the second
// band at twice the depth the bottom's double echo. The white line is the bottom the sonar
// found, the depth on the left is its latest value.
import { h, store } from "/static/common.js";

const KEEP = 1500; // lines per sonar
const lines = new Map(); // source → [{t, vals: Uint8Array, binM, depth, freq, lost}]
const views = new Set();
let ws = null;
let dirty = false;

function decode(l) {
  const bin = atob(l.data);
  const vals = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) vals[i] = bin.charCodeAt(i);
  return { t: Date.parse(l.t), vals, binM: l.bin_m, depth: l.depth, freq: l.frequency, lost: l.lost };
}

function add(list) {
  for (const l of list) {
    if (!l.data) continue;
    let a = lines.get(l.source);
    if (!a) lines.set(l.source, (a = []));
    a.push(decode(l));
    if (a.length > KEEP * 1.2) a.splice(0, a.length - KEEP);
  }
  dirty = true;
}

function connect(retryMs = 500) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/sonar`);
  ws.onopen = () => { retryMs = 500; };
  ws.onclose = () => setTimeout(() => connect(Math.min(retryMs * 2, 10000)), retryMs);
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.type === "hello") lines.clear();
    add(msg.lines || []);
  };
}

/** The sonars that sent something, by name. */
export const sonars = () => [...lines.keys()].sort();

// ---------- colours ----------
// weak → strong: black, dark blue, blue, cyan, green, yellow, orange, red
const STOPS = [[0, [0, 0, 0]], [0.12, [8, 18, 70]], [0.3, [20, 70, 190]], [0.45, [0, 170, 210]],
  [0.6, [40, 200, 80]], [0.75, [240, 230, 40]], [0.88, [250, 140, 20]], [1, [220, 30, 20]]];
function lut(gain) {
  const out = new Uint32Array(256);
  for (let v = 0; v < 256; v++) {
    // gain 1 = as received; more lifts the weak echoes
    const x = Math.min(1, Math.max(0, (v / 255 - 0.08) * gain / 0.92));
    let i = 1;
    while (i < STOPS.length - 1 && STOPS[i][0] < x) i++;
    const [x0, c0] = STOPS[i - 1], [x1, c1] = STOPS[i];
    const f = (x - x0) / (x1 - x0 || 1);
    const c = c0.map((a, k) => Math.round(a + (c1[k] - a) * f));
    out[v] = (255 << 24) | (c[2] << 16) | (c[1] << 8) | c[0]; // ABGR in little endian
  }
  return out;
}

const NICE = [2, 3, 5, 8, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200];
const niceRange = (m) => NICE.find((n) => n >= m) || Math.ceil(m / 50) * 50;
function tickStep(range, px) {
  const want = range / Math.max(2, px / 40);
  return [0.5, 1, 2, 5, 10, 20, 50, 100].find((s) => s >= want) || 100;
}

/**
 * createSonarView(el, { compact, ascan, prefs }) → { destroy(), setOptions(o) }
 *   compact: a window (no A-scan, smaller labels); ascan: the current ping at the right;
 *   prefs: localStorage key for range, gain, source.
 */
export function createSonarView(el, { compact = false, ascan = !compact, prefs = "sonar.view" } = {}) {
  if (!ws) connect();
  const saved = JSON.parse(store.get(prefs, "{}") || "{}");
  const o = { range: saved.range ?? "auto", gain: saved.gain ?? 1.3, source: saved.source ?? "", line: saved.line ?? true };
  const canvas = h("canvas", { class: "sonar-canvas" });
  const scan = ascan ? h("canvas", { class: "sonar-ascan" }) : null;
  const depthEl = h("div", { class: "sonar-depth" }, "—");
  const infoEl = h("div", { class: "sonar-info muted" });
  const empty = h("div", { class: "sonar-empty muted" },
    compact ? "No sonar" : "No sonar is sending. Add an Open Echo sonar under Settings → Data sources (kind openecho or sim-openecho, parser openecho).");
  const wrap = h("div", { class: `sonar${compact ? " compact" : ""}` }, h("div", { class: "sonar-main" }, canvas, depthEl, infoEl, empty), scan);
  el.append(wrap);
  let table = lut(o.gain);
  let autoRange = 10;
  const view = {
    el: wrap,
    mounted: false,
    destroy() { views.delete(view); wrap.remove(); },
    setOptions(next) {
      Object.assign(o, next);
      if ("gain" in next) table = lut(o.gain);
      store.set(prefs, JSON.stringify(o));
      draw();
    },
    get options() { return { ...o }; },
    draw,
  };

  function pick() {
    const names = sonars();
    return lines.get(names.includes(o.source) ? o.source : names[0]) || [];
  }

  function draw() {
    const data = pick();
    empty.hidden = data.length > 0;
    const dpr = window.devicePixelRatio || 1;
    const r = canvas.getBoundingClientRect();
    const W = Math.max(1, Math.round(r.width * dpr)), H = Math.max(1, Math.round(r.height * dpr));
    if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
    const ctx = canvas.getContext("2d");
    if (!data.length) { ctx.clearRect(0, 0, W, H); depthEl.textContent = "—"; infoEl.textContent = ""; return; }
    const colW = Math.max(1, Math.round(2 * dpr));
    const n = Math.min(data.length, Math.ceil(W / colW));
    const shown = data.slice(-n);
    const last = shown[shown.length - 1];
    const full = last.vals.length * last.binM;
    // range: auto follows the bottom (with some room below it), kept until it no longer fits
    let range;
    if (o.range === "full") range = full;
    else if (o.range !== "auto") range = Number(o.range);
    else {
      const deepest = Math.max(0, ...shown.slice(-200).map((l) => l.depth || 0));
      const want = deepest ? deepest * 1.5 : full;
      if (want > autoRange * 0.95 || want < autoRange * 0.45) autoRange = Math.min(niceRange(want), niceRange(full));
      range = autoRange;
    }
    const img = ctx.createImageData(W, H);
    const px = new Uint32Array(img.data.buffer);
    const x0 = W - shown.length * colW;
    for (let j = 0; j < shown.length; j++) {
      const l = shown[j], vals = l.vals, k = range / H / l.binM;
      const xa = x0 + j * colW;
      for (let y = 0; y < H; y++) {
        const i = Math.floor(y * k);
        const c = i < vals.length ? table[vals[i]] : 0xff000000;
        const row = y * W;
        for (let x = Math.max(0, xa); x < xa + colW && x < W; x++) px[row + x] = c;
      }
    }
    ctx.putImageData(img, 0, 0);
    // the bottom the sonar found
    if (o.line) {
      ctx.strokeStyle = "rgba(255,255,255,.8)";
      ctx.lineWidth = Math.max(1, dpr);
      ctx.beginPath();
      let on = false;
      for (let j = 0; j < shown.length; j++) {
        const d = shown[j].depth;
        if (d == null || d > range) { on = false; continue; }
        const x = x0 + j * colW + colW / 2, y = (d / range) * H;
        if (on) ctx.lineTo(x, y); else ctx.moveTo(x, y);
        on = true;
      }
      ctx.stroke();
    }
    // depth scale at the right
    const step = tickStep(range, H / dpr);
    ctx.font = `${(compact ? 10 : 12) * dpr}px system-ui, sans-serif`;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let d = step; d < range; d += step) {
      const y = (d / range) * H;
      ctx.fillStyle = "rgba(255,255,255,.25)";
      ctx.fillRect(W - 8 * dpr, y, 8 * dpr, Math.max(1, dpr));
      ctx.fillStyle = "rgba(255,255,255,.85)";
      ctx.fillText(`${+d.toFixed(1)}`, W - 10 * dpr, y);
    }
    ctx.textBaseline = "bottom";
    ctx.fillText(`${+range.toFixed(1)} m`, W - 4 * dpr, H - 2 * dpr);
    const recent = data.slice(-5).map((l) => l.depth).filter((d) => d != null);
    depthEl.textContent = recent.length ? `${recent[recent.length - 1].toFixed(1)} m` : "no bottom";
    const age = (Date.now() - last.t) / 1000;
    infoEl.textContent = [
      last.freq ? `${+(last.freq / 1000).toFixed(1)} kHz` : null,
      age > 5 ? `no echo for ${Math.round(age)} s` : null,
      !compact && last.lost ? `${last.lost} pings lost` : null,
    ].filter(Boolean).join(" · ");
    wrap.classList.toggle("stale", age > 5);
    if (scan) drawScan(scan, last, range, dpr);
  }

  /** The latest ping: echo strength (to the left) against depth. */
  function drawScan(c, l, range, dpr) {
    const r = c.getBoundingClientRect();
    const W = Math.max(1, Math.round(r.width * dpr)), H = Math.max(1, Math.round(r.height * dpr));
    if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
    const ctx = c.getContext("2d");
    ctx.fillStyle = "#05070b";
    ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = "#58a6ff";
    ctx.lineWidth = dpr;
    ctx.beginPath();
    for (let y = 0; y < H; y++) {
      const i = Math.floor(((y / H) * range) / l.binM);
      if (i >= l.vals.length) break;
      const x = (l.vals[i] / 255) * (W - 4 * dpr);
      if (y) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    }
    ctx.stroke();
    if (l.depth != null && l.depth < range) {
      ctx.fillStyle = "rgba(255,255,255,.8)";
      ctx.fillRect(0, (l.depth / range) * H, W, Math.max(1, dpr));
    }
  }

  views.add(view);
  requestAnimationFrame(() => { view.mounted = true; draw(); });
  return view;
}

// redraw while new lines come in (and now and then, for "no echo for … s")
let lastDraw = 0;
function frame(now) {
  if (dirty || now - lastDraw > 1000) {
    dirty = false;
    lastDraw = now;
    for (const v of views) {
      if (v.mounted && !v.el.isConnected) { views.delete(v); continue; } // its window was removed
      if (v.el.isConnected && v.el.offsetParent !== null) v.draw();
    }
  }
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);
