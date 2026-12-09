// Windows ("widgets"): the tiles of the Instruments page and of the chart's sidebar, and a
// board that lays them out and lets the skipper change them: add, remove, reorder (drag,
// or the arrows on a touch screen), resize, and pick any data channel (Signal K battery
// voltage, engine revolutions, …) as a window of its own.
//
// Each display keeps its own layout in the browser (localStorage): the tablet at the helm
// and the laptop at the chart table can show different things.
import { api, fmt, fmtAge, fmtDeg, fmtDuration, fmtEta, fmtLatLon, h, onLive, serverNow, store, toast } from "/static/common.js";
import { combo } from "/static/combo.js";
import { createSonarView } from "/static/sonar.js";
import { drawSpark } from "/static/spark.js";

const SPARK_SECONDS = 600;
const wind = (c) => c.nav?.boat?.wind || {};
const boat = (c) => c.nav?.boat || {};
const navi = (c) => c.nav?.navigation || null;
/** Apparent/true wind angle as "32° S" (starboard) / "48° P" (port). */
const side = (a) => (a == null ? "—" : `${Math.abs(Math.round(a))}° ${a >= 0 ? "S" : "P"}`);
/** A distance for a tile: the number, its unit separately (m under 0.1 nm). */
const nmVal = (nm) => (nm == null ? null : nm < 0.1 ? `${Math.round(nm * 1852)}` : nm.toFixed(nm < 10 ? 2 : 1));
const nmUnit = (nm) => (nm != null && nm < 0.1 ? "m" : "nm");
const time = (d, utc) => d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: utc ? "UTC" : undefined });

/**
 * The catalog. Each: id, group, label, unit (string or fn(ctx)), title, and
 *   value(ctx) → number|null   the number (sparkline, "missing" when null)
 *   text(v, ctx) → string       how it is shown (default: 1 decimal)
 *   sub(ctx) → string           a smaller second line
 *   alarm(ctx) → bool
 *   angle / invert              sparkline: unwrapped at 0/360 / deeper is lower
 * or a `kind` with its own rendering: "text" (show(ctx) → [main, sub]), "navbox", "channel".
 */
export const WIDGETS = [
  // the boat
  { id: "sog", group: "Boat", label: "SOG", unit: "kn", title: "Speed over ground", value: (c) => boat(c).sog },
  { id: "cog", group: "Boat", label: "COG", unit: "°T", title: "Course over ground", value: (c) => boat(c).cog, text: fmtDeg, angle: true },
  { id: "heading", group: "Boat", label: "HDG", unit: "°T", title: "Heading", value: (c) => boat(c).heading, text: fmtDeg, angle: true },
  { id: "stw", group: "Boat", label: "STW", unit: "kn", title: "Speed through water (log)", value: (c) => boat(c).stw },
  { id: "depth", group: "Boat", label: "Depth", unit: "m", title: "Depth under the keel (and the water depth)", value: (c) => boat(c).depth_under_keel,
    sub: (c) => (boat(c).water_depth != null ? `water ${fmt(boat(c).water_depth, 1)} m` : ""), invert: true,
    alarm: (c) => !!c.nav?.alarms?.some((a) => a.id === "shallow"), lines: (c) => [{ value: c.settings?.shallow_alarm_m ?? 1, color: "#f85149" }] },
  { id: "water_depth", group: "Boat", label: "Water depth", unit: "m", title: "Depth below the waterline", value: (c) => boat(c).water_depth, invert: true },
  { id: "sonar", group: "Boat", kind: "sonar", label: "Sonar", title: "Echogram of an Open Echo sonar: the bottom and fish below the boat (the Sonar page shows it large)" },
  { id: "position", group: "Boat", kind: "text", label: "Position", title: "Position (GPS)", small: true,
    show: (c) => [boat(c).lat != null ? fmtLatLon(boat(c).lat, boat(c).lon) : "no position", c.nav?.fix ? `fix ${fmtAge(c.nav.fix)} ago` : "no fix"],
    missing: (c) => boat(c).lat == null },
  // wind & weather
  { id: "aws", group: "Wind", label: "AWS", unit: "kn", title: "Apparent wind speed", value: (c) => wind(c).apparent_speed, sub: (c) => `AWA ${side(wind(c).apparent_angle)}` },
  { id: "awa", group: "Wind", label: "AWA", unit: "", title: "Apparent wind angle (S starboard, P port)", value: (c) => wind(c).apparent_angle, text: side, angle: true },
  { id: "tws", group: "Wind", label: "TWS", unit: "kn", title: "True wind speed", value: (c) => wind(c).true_speed, sub: (c) => `TWA ${side(wind(c).true_angle)}` },
  { id: "twa", group: "Wind", label: "TWA", unit: "", title: "True wind angle (S starboard, P port)", value: (c) => wind(c).true_angle, text: side, angle: true },
  { id: "twd", group: "Wind", label: "TWD", unit: "°T", title: "True wind direction (where it blows from)", value: (c) => wind(c).true_direction, text: fmtDeg, angle: true },
  { id: "temp", group: "Wind", label: "Water", unit: "°C", title: "Water temperature", value: (c) => boat(c).water_temp },
  // navigation to the waypoint
  { id: "navbox", group: "Navigation", kind: "navbox", label: "Navigation", title: "Route / go-to: all values, next and previous waypoint, stop" },
  { id: "to", group: "Navigation", kind: "text", label: "To", title: "The waypoint steered for", small: true,
    show: (c) => (navi(c) ? [navi(c).to, c.nav.active?.kind === "route" ? `leg ${navi(c).leg}/${navi(c).legs} · ${c.nav.active.name ?? ""}` : "go-to"] : ["—", "not navigating"]),
    missing: (c) => !navi(c) },
  { id: "dtw", group: "Navigation", label: "DTW", unit: (c) => nmUnit(navi(c)?.dtw), title: "Distance to the waypoint", value: (c) => navi(c)?.dtw, text: (v) => nmVal(v), sub: (c) => (navi(c) ? `to ${navi(c).to}` : "") },
  { id: "btw", group: "Navigation", label: "BTW", unit: "°T", title: "Bearing to the waypoint", value: (c) => navi(c)?.btw, text: fmtDeg, angle: true },
  { id: "xte", group: "Navigation", label: "XTE", unit: (c) => nmUnit(Math.abs(navi(c)?.xte ?? 1)), title: "Cross-track error: off the planned leg, to starboard (S) or port (P)",
    value: (c) => navi(c)?.xte, text: (v) => `${nmVal(Math.abs(v))} ${v > 0 ? "S" : v < 0 ? "P" : ""}`, sub: (c) => (navi(c)?.xte ? `steer ${navi(c).xte > 0 ? "to port" : "to starboard"}` : "") },
  { id: "steer", group: "Navigation", label: "Steer", unit: "", title: "Turn this much (from COG) to head for the waypoint", value: (c) => navi(c)?.steer,
    text: (v) => `${Math.abs(Math.round(v))}° ${v >= 0 ? "▶" : "◀"}`, sub: (c) => (navi(c)?.steer == null ? "" : navi(c).steer >= 0 ? "to starboard" : "to port") },
  { id: "vmg", group: "Navigation", label: "VMG", unit: "kn", title: "Velocity made good towards the waypoint", value: (c) => navi(c)?.vmg },
  { id: "ttg", group: "Navigation", kind: "text", label: "TTG", title: "Time to go at the current VMG", show: (c) => [fmtDuration(navi(c)?.ttg_s), navi(c) ? `ETA ${fmtEta(navi(c).eta)}` : ""], missing: (c) => navi(c)?.ttg_s == null },
  { id: "eta", group: "Navigation", kind: "text", label: "ETA", title: "Arrival at the waypoint", show: (c) => [fmtEta(navi(c)?.eta), navi(c) ? `at ${navi(c).to}` : ""], missing: (c) => !navi(c)?.eta },
  { id: "remaining", group: "Navigation", label: "Route left", unit: (c) => nmUnit(navi(c)?.remaining), title: "Distance to the end of the route", value: (c) => navi(c)?.remaining, text: (v) => nmVal(v),
    sub: (c) => (navi(c)?.eta_final ? `ETA ${fmtEta(navi(c).eta_final)}` : "") },
  // traffic
  { id: "ais", group: "Traffic", kind: "text", label: "AIS nearest", title: "The nearest AIS target: range, and its closest point of approach", small: true,
    show: (c) => {
      const t = (c.ais || []).find((x) => x.range != null && !x.lost && x.class !== "AtoN");
      if (!t) return ["—", `${(c.ais || []).length} targets`];
      const cpa = t.cpa != null && t.tcpa != null && t.tcpa >= 0 ? ` · CPA ${t.cpa.toFixed(2)} nm in ${Math.round(t.tcpa)} min` : "";
      return [`${t.range.toFixed(2)} nm ${fmtDeg(t.bearing)}`, `${t.name || t.mmsi}${cpa}`];
    },
    alarm: (c) => (c.ais || []).some((t) => t.danger), missing: (c) => !(c.ais || []).length },
  // time
  { id: "clock", group: "Time", kind: "text", label: "Time", title: "Local time", show: () => [time(serverNow()).slice(0, 5), serverNow().toLocaleDateString()] },
  { id: "utc", group: "Time", kind: "text", label: "UTC", title: "Coordinated universal time", show: () => [time(serverNow(), true), "UTC"] },
  // any channel
  { id: "channel", group: "Data", kind: "channel", label: "Data channel…", title: "Any value a data source sends (Signal K, NMEA, gpsd, …)" },
];
const BY_ID = Object.fromEntries(WIDGETS.map((w) => [w.id, w]));

// ---------- channels: every value the sources send, for "channel" windows ----------
const channels = new Map(); // "source.field" → {value, unit, t (ms)}
let channelsOn = false;
/** Start following the latest value of every channel (needed by "channel" windows). */
export function trackChannels() {
  if (channelsOn) return channels;
  channelsOn = true;
  onLive("hello", (msg) => {
    for (const [k, v] of Object.entries(msg.latest || {})) channels.set(k, { value: v.value, unit: v.unit, t: Date.parse(v.received) });
  });
  onLive("sample", (s) => {
    const t = Date.parse(s.received);
    for (const [k, v] of Object.entries(s.fields)) channels.set(`${s.source}.${k}`, { value: v, unit: s.units?.[k], t });
  });
  return channels;
}

// ---------- tiles ----------
function unwrap(pts, v) {
  if (!pts.length) return v;
  const prev = pts[pts.length - 1][1];
  return prev + ((((v - prev) % 360) + 540) % 360) - 180;
}

function evalTile(w, item, c) {
  if (w.kind === "text") {
    const [main, sub] = w.show(c);
    return { main, sub, num: null, missing: w.missing ? w.missing(c) : false, alarm: w.alarm?.(c) };
  }
  if (w.kind === "channel") {
    const ch = channels.get(item.ch);
    const fresh = ch && Date.now() - ch.t < 60e3;
    let v = ch?.value;
    if (typeof v === "number") v = v * (item.scale ?? 1) + (item.offset ?? 0);
    const digits = item.digits ?? 1;
    const main = v == null ? "—" : typeof v === "number" ? v.toFixed(digits) : String(v);
    const lo = item.min ?? null, hi = item.max ?? null;
    const alarm = typeof v === "number" && ((lo != null && v < lo) || (hi != null && v > hi));
    return { main, sub: ch ? (fresh ? item.ch : `${item.ch} · ${fmtAge(new Date(ch.t).toISOString())} old`) : `${item.ch || "no channel"} · no data`,
      num: typeof v === "number" ? v : null, missing: v == null || !fresh, alarm, unit: item.unit ?? ch?.unit ?? "" };
  }
  const v = w.value(c);
  return { main: v == null ? "—" : w.text ? w.text(v, c) : fmt(v, 1), sub: w.sub ? w.sub(c) : "", num: v, missing: v == null, alarm: w.alarm?.(c) };
}

function navbox(c, compact) {
  const n = c.nav?.navigation, a = c.nav?.active;
  if (!n || !a?.kind) {
    return [h("div", { class: "inst-label" }, "Navigation"),
      h("p", { class: "muted small", style: { margin: ".2rem 0" } }, compact
        ? "Not navigating. Right-click the chart to go somewhere, or click a waypoint or route."
        : "Not navigating. Pick a route or waypoint on the chart.")];
  }
  const route = a.kind === "route";
  const row = (label, value, title) => h("div", { class: "nav-row", title }, h("span", { class: "muted" }, label), h("b", {}, value));
  const xte = n.xte == null ? "—" : `${nmVal(Math.abs(n.xte))} ${nmUnit(Math.abs(n.xte))} ${n.xte > 0 ? "▶ S" : n.xte < 0 ? "◀ P" : ""}`;
  const steer = n.steer == null ? "—" : `${Math.abs(Math.round(n.steer))}° ${n.steer >= 0 ? "to stbd" : "to port"}`;
  const call = async (path, body, method = "POST") => {
    try { await api(path, { method, body }); } catch (e) { toast(e.message, "bad"); }
  };
  const dist = (nm) => (nm == null ? "—" : `${nmVal(nm)} ${nmUnit(nm)}`);
  return [
    h("div", { class: "inst-label" }, route ? `Route: ${a.name ?? ""}` : `Go to ${a.kind === "position" ? "position" : "waypoint"}`),
    h("div", { class: "nav-to" }, h("span", { class: "muted" }, "To "), h("b", {}, n.to), route ? h("span", { class: "muted" }, ` · leg ${n.leg}/${n.legs}`) : null),
    row("DTW", dist(n.dtw), "Distance to the waypoint"),
    row("BTW", fmtDeg(n.btw), "Bearing to the waypoint (true)"),
    row("XTE", xte, "Cross-track error: off the planned leg, to starboard (S) or port (P)"),
    row("Steer", steer, "Turn this much to head for the waypoint (from COG)"),
    row("VMG", n.vmg == null ? "—" : `${fmt(n.vmg, 1)} kn`, "Velocity made good towards the waypoint"),
    row("TTG", fmtDuration(n.ttg_s), "Time to go at the current VMG"),
    row("ETA", fmtEta(n.eta), "Arrival at the waypoint"),
    route ? row("Remaining", dist(n.remaining), "To the end of the route") : null,
    route ? row("ETA end", fmtEta(n.eta_final), "At the current speed over ground") : null,
    h("div", { class: "row", style: { margin: ".4rem 0 0" } },
      route ? h("button", { title: "Back to the previous waypoint", disabled: n.leg <= 1, onclick: () => call("/api/navigate/next?step=-1") }, "◀") : null,
      route ? h("button", { title: "Skip to the next waypoint", disabled: n.leg >= n.legs, onclick: () => call("/api/navigate/next?step=1") }, "Next ▶") : null,
      h("span", { class: "spacer" }),
      h("button", { class: "danger", onclick: () => call("/api/navigate", { kind: null }, "PUT") }, "Stop")),
  ];
}

// ---------- the board ----------
const SIZES = ["s", "m", "l"];
const SIZE_NAMES = { s: "small", m: "wide", l: "large" };

/**
 * createBoard(el, { items, onChange, spark, compact })
 *   items: [{id, size: "s"|"m"|"l", …settings of a channel window}]
 *   onChange(items): the layout was changed (store it)
 * → { update(ctx), setEditing(bool), editing, setItems(items) }
 *   ctx: { nav, ais, settings }
 */
export function createBoard(el, { items, onChange, spark = false, compact = false }) {
  let layout = items.map((x) => ({ ...x }));
  let tiles = [];
  let editing = false;
  let ctx = {};
  let dragFrom = null;
  if (layout.some((x) => x.id === "channel")) trackChannels();

  const save = () => { onChange?.(layout.map((x) => ({ ...x }))); build(); };

  function tileFor(item, i) {
    const w = BY_ID[item.id];
    if (!w) return null;
    const value = h("div", { class: "inst-value" }, "—");
    const sub = h("div", { class: "inst-sub muted" });
    const unit = h("span", { class: "inst-unit" });
    const label = h("span", {}, item.label || w.label);
    const canvas = spark && !["text", "navbox", "sonar"].includes(w.kind) ? h("canvas", { class: "spark" }) : null;
    const body = h("div", { class: "inst-body" });
    const el = h("div", { class: `inst inst-${item.id} size-${item.size || "s"}${w.small ? " inst-small" : ""}`, title: w.title, "data-i": i });
    if (w.kind === "navbox") el.append(body);
    else if (w.kind === "sonar") {
      el.append(h("div", { class: "inst-label" }, h("a", { href: "/sonar", title: "Open the Sonar page" }, label)), body);
      body.classList.add("sonar-tile");
      createSonarView(body, { compact: true, prefs: `sonar.window.${item.size || "s"}` });
    }
    else el.append(...[h("div", { class: "inst-label" }, label, unit), value, sub, canvas].filter(Boolean));
    const t = { item, w, el, value, sub, unit, label, canvas, body, hist: [] };
    if (editing) el.prepend(editBar(t, i));
    el.draggable = editing;
    el.addEventListener("dragstart", (e) => { dragFrom = i; el.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(i)); });
    el.addEventListener("dragend", () => { el.classList.remove("dragging"); dragFrom = null; });
    el.addEventListener("dragover", (e) => { if (dragFrom != null) { e.preventDefault(); el.classList.add("drop"); } });
    el.addEventListener("dragleave", () => el.classList.remove("drop"));
    el.addEventListener("drop", (e) => {
      e.preventDefault();
      el.classList.remove("drop");
      if (dragFrom == null || dragFrom === i) return;
      const [moved] = layout.splice(dragFrom, 1);
      layout.splice(i, 0, moved);
      save();
    });
    return t;
  }

  function editBar(t, i) {
    const move = (d) => { const j = i + d; if (j < 0 || j >= layout.length) return; [layout[i], layout[j]] = [layout[j], layout[i]]; save(); };
    const size = t.item.size || "s";
    return h("div", { class: "inst-edit" },
      h("span", { class: "grip", title: "Drag to move" }, "⠿"),
      h("button", { title: "Move back", onclick: () => move(-1), disabled: i === 0 }, "◀"),
      h("button", { title: "Move on", onclick: () => move(1), disabled: i === layout.length - 1 }, "▶"),
      h("button", { title: `Size: ${SIZE_NAMES[size]} (click for the next)`, onclick: () => { t.item.size = SIZES[(SIZES.indexOf(size) + 1) % SIZES.length]; save(); } }, size.toUpperCase()),
      t.w.kind !== "navbox"
        ? h("button", { title: "Settings", onclick: () => configure(t.item, () => save()) }, "⚙") : null,
      h("button", { class: "danger", title: "Remove", onclick: () => { layout.splice(i, 1); save(); } }, "✕"));
  }

  function build() {
    tiles = layout.map(tileFor).filter(Boolean);
    const extra = editing ? [h("button", { class: "inst inst-add size-s", onclick: () => pick() }, "+ Add window")] : [];
    el.replaceChildren(...tiles.map((t) => t.el), ...extra);
    el.classList.toggle("editing", editing);
    render(false);
  }

  function render(record = true) {
    const now = serverNow().getTime() / 1000;
    for (const t of tiles) {
      if (t.w.kind === "navbox") { t.body.replaceChildren(...navbox(ctx, compact).filter(Boolean)); continue; }
      if (t.w.kind === "sonar") continue; // draws itself as the echoes come (sonar.js)
      const r = evalTile(t.w, t.item, ctx);
      t.value.textContent = r.main;
      t.sub.textContent = r.sub || "";
      const unit = r.unit ?? (typeof t.w.unit === "function" ? t.w.unit(ctx) : t.w.unit) ?? "";
      t.unit.textContent = unit;
      t.el.classList.toggle("missing", !!r.missing);
      t.el.classList.toggle("alarm", !!r.alarm);
      if (!t.canvas) continue;
      if (record && r.num != null && Number.isFinite(r.num)) {
        t.hist.push([now, t.w.angle ? unwrap(t.hist, r.num) : r.num]);
        while (t.hist.length && t.hist[0][0] < now - SPARK_SECONDS) t.hist.shift();
      }
      drawSpark(t.canvas, t.hist, "#58a6ff", SPARK_SECONDS, { labels: !t.w.angle, digits: 1, invert: t.w.invert, lines: t.w.lines ? t.w.lines(ctx) : [] });
    }
  }

  /** The window picker: every window of the catalog, by group. */
  function pick() {
    const groups = {};
    for (const w of WIDGETS) (groups[w.group] ||= []).push(w);
    const used = new Set(layout.map((x) => x.id));
    const dlg = dialog("Add a window", Object.entries(groups).map(([g, ws]) => h("div", { class: "pick-group" },
      h("h3", {}, g),
      h("div", { class: "pick-list" }, ws.map((w) => h("button", {
        class: "pick-item" + (used.has(w.id) && w.kind !== "channel" ? " used" : ""), title: w.title,
        onclick: () => {
          dlg.close();
          const item = { id: w.id, size: w.kind === "navbox" || w.kind === "sonar" ? "m" : "s" };
          if (w.kind === "channel") { configure(item, () => { layout.push(item); save(); }); return; }
          layout.push(item);
          save();
        },
      }, h("b", {}, w.label), h("span", { class: "muted small" }, w.title)))))));
  }

  build();
  return {
    update(c) { ctx = c; render(true); },
    setEditing(on) { editing = on; build(); },
    get editing() { return editing; },
    setItems(next) { layout = next.map((x) => ({ ...x })); if (layout.some((x) => x.id === "channel")) trackChannels(); build(); },
  };
}

/** Settings of a window: its label; for a channel window the channel, unit, decimals, scale and alarm limits. */
function configure(item, done) {
  const w = BY_ID[item.id];
  const isChannel = w.kind === "channel";
  if (isChannel) trackChannels();
  const label = h("input", { type: "text", value: item.label || "", placeholder: isChannel ? "(the channel's name)" : w.label, maxlength: 30 });
  const ch = combo({ value: item.ch || "", options: () => [...channels.keys()].sort(), placeholder: "source.field" });
  const unit = h("input", { type: "text", value: item.unit ?? "", placeholder: "(as sent)", maxlength: 12 });
  const digits = h("input", { type: "number", min: 0, max: 6, step: 1, value: item.digits ?? 1 });
  const scale = h("input", { type: "number", step: "any", value: item.scale ?? 1 });
  const offset = h("input", { type: "number", step: "any", value: item.offset ?? 0 });
  const min = h("input", { type: "number", step: "any", value: item.min ?? "", placeholder: "none" });
  const max = h("input", { type: "number", step: "any", value: item.max ?? "", placeholder: "none" });
  const num = (el) => (el.value === "" ? null : Number(el.value));
  const dlg = dialog(isChannel ? "Data channel window" : `${w.label} window`, [
    h("div", { class: "form" },
      isChannel ? [h("label", {}, "Channel"), ch.el,
        h("div", { class: "help" }, "Any value a data source sends: type to search (e.g. battery, rpm, signalk.)")] : null,
      h("label", {}, "Label"), label,
      isChannel ? [
        h("label", {}, "Unit"), unit,
        h("label", {}, "Decimals"), digits,
        h("label", {}, "Scale × value + offset"), h("div", { class: "row tight" }, scale, h("span", {}, "+"), offset),
        h("div", { class: "help" }, "To convert, e.g. 1.94384 for m/s → kn."),
        h("label", {}, "Alarm below / above"), h("div", { class: "row tight" }, min, max),
      ] : null),
    h("div", { class: "row", style: { marginTop: ".8rem" } },
      h("button", { class: "primary", onclick: () => {
        if (isChannel && !ch.input.value.trim()) { toast("Pick a channel.", "bad"); return; }
        item.label = label.value.trim() || undefined;
        if (isChannel) {
          Object.assign(item, { ch: ch.input.value.trim(), unit: unit.value.trim() || undefined, digits: num(digits) ?? 1,
            scale: num(scale) ?? 1, offset: num(offset) ?? 0, min: num(min), max: num(max) });
          if (!item.label) item.label = item.ch.split(".").slice(-2).join(" ");
        }
        dlg.close();
        done();
      } }, "OK"),
      h("button", { onclick: () => dlg.close() }, "Cancel")),
  ]);
}

/** A modal dialog; closes on Esc or a click outside. */
export function dialog(title, content) {
  const dlg = h("dialog", { class: "dlg" }, h("div", { class: "dlg-head" }, h("b", {}, title), h("button", { class: "dlg-x", title: "Close", onclick: () => dlg.close() }, "×")),
    h("div", { class: "dlg-body" }, content));
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

// ---------- stored layouts ----------
export function loadLayout(key, fallback) {
  try {
    const v = JSON.parse(store.get(key, "null"));
    return v ?? structuredClone(fallback);
  } catch { return structuredClone(fallback); }
}
export function saveLayout(key, value) { store.set(key, JSON.stringify(value)); }
