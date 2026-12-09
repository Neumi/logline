// Chart page: the plotter. A Leaflet map centred on the boat (follow mode) with its hull
// or symbol turned to the heading, heading and COG lines, the live track, range rings and
// the AIS targets around; chart layers, seamarks, overlays and depth grids; waypoints,
// routes and drawings. Right-click (long press) anywhere for the navigation tools: go to
// a position, waypoints, plan / extend / change routes, follow them from any point.
// The side panel holds the instruments (windows the skipper chooses, widgets.js) and the
// route list. Everything about the boat comes from the server's navigation state (topic
// "nav", core/nav.py).
import { $, api, fmt, fmtDeg, fmtDuration, fmtLatLon, fmtNm, h, initPage, onInfo, onLive, store, toast } from "/static/common.js";
import { hullLatLon, rangeBearing } from "/static/geo.js";
import { WORLD_MAP, initBasemap, legendsEl, loadBathy, worldMap } from "/static/basemap.js";
import { createBoard, loadLayout, saveLayout } from "/static/widgets.js";
import { closeMenu, showMenu } from "/static/ctxmenu.js";
import { createAisLayer } from "/static/ais.js";
import { createSeamarkLayer, markPopup, markTitle } from "/static/seamarks.js";
import { createShoreLayer } from "/static/shore.js";

const L = window.L;
const M_PER_NM = 1852;
const enc = encodeURIComponent;
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const storedJson = (k, fallback) => { try { return JSON.parse(store.get(k, "null")) ?? fallback; } catch { return fallback; } };

const st = {
  settings: null,
  boat: null, // the boat setup (Settings → Boat)
  nav: null, // the last navigation state
  ais: [], // the AIS targets around
  active: { kind: null, id: null },
  follow: store.get("chart.follow", "1") === "1",
  rings: store.get("chart.rings", "0") === "1",
  panel: store.get("chart.panel", "1") === "1",
  sideTab: store.get("chart.sideTab", "inst"),
  tool: null, // "ruler" | "waypoint" | "route" | "edit"
  waypoints: [],
  routes: [],
  selected: null, // the route opened in the route list
  hidden: new Set(storedJson("chart.hiddenRoutes", [])), // routes not drawn on the chart
  planSpeed: Number(store.get("chart.planSpeed", "5")) || 5,
  filter: "",
  markHits: [], // seamarks found by name (route panel search)
  trackTimes: [],
  lastFix: null,
  centered: false,
  cursor: null, // the last position of the mouse on the chart
};

// ---------- map ----------
if (L.PM) L.PM.setOptIn(true); // drawing/editing only on layers that ask for it
const view = storedJson("chart.view", null);
// a remembered view is kept when not following the boat (no jump back to it on reload)
if (view && !st.follow) st.centered = true;
const map = L.map("map", { zoomControl: true, worldCopyJump: true, pmIgnore: false })
  .setView(view ? [view.lat, view.lon] : [54.5, 10.25], view?.z ?? 13);
map.on("moveend", () => {
  const c = map.getCenter();
  store.set("chart.view", JSON.stringify({ lat: c.lat, lon: c.lng, z: map.getZoom() }));
});
map.on("movestart zoomstart", closeMenu);
const layerControl = L.control.layers({}, {}, { position: "topright", collapsed: true }).addTo(map);
L.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);
const LegendControl = L.Control.extend({ onAdd: () => legendsEl });
// the navigation tools (index.html) as a column of buttons on the left, under the zoom
const ToolsControl = L.Control.extend({
  onAdd() {
    const el = $("toolbar");
    L.DomEvent.disableClickPropagation(el);
    L.DomEvent.disableScrollPropagation(el);
    return el;
  },
});
new ToolsControl({ position: "topleft" }).addTo(map);
new LegendControl({ position: "topright" }).addTo(map);
initBasemap(map, layerControl);
// the downloaded shoreline (offline): land, inland water, piers, fairways (shore.js)
const shore = createShoreLayer(map);
shore.layer.addTo(map);
layerControl.addOverlay(shore.layer, "Shoreline (downloaded)");
map.createPane("charts").style.zIndex = 340; // nautical charts: over the background
map.createPane("seamarks").style.zIndex = 360; // over charts and depth grids
map.createPane("track").style.zIndex = 420;
map.createPane("routes").style.zIndex = 450;
map.createPane("seamarkobj").style.zIndex = 590; // downloaded seamarks: under waypoints (600)
map.createPane("ais").style.zIndex = 620;
map.createPane("boat").style.zIndex = 640; // over waypoints (markers: 600)

const wrapLon = (lon) => ((lon + 540) % 360) - 180;
const pt = (ll, name = "") => ({ name, lat: ll.lat, lon: wrapLon(ll.lng ?? ll.lon) });
const hasFix = () => st.nav?.boat?.lat != null;
const boatPt = () => ({ name: "Start", lat: st.nav.boat.lat, lon: st.nav.boat.lon });
const stop = (e) => { L.DomEvent.stopPropagation(e); if (e.originalEvent) L.DomEvent.preventDefault(e.originalEvent); };
const menuAt = (e) => [e.originalEvent?.clientX ?? 100, e.originalEvent?.clientY ?? 100];
const legNm = (a, b) => rangeBearing(a.lat, a.lon, b.lat, b.lon).range / M_PER_NM;
const pathNm = (pts) => pts.slice(1).reduce((s, p, i) => s + legNm(pts[i], p), 0);

// ---------- background, charts, overlays ----------
// No map tiles from the internet: the background is the built-in world map or a tile set
// on this computer (core/boats.py drops online addresses); seamarks are the downloaded
// vector objects (seamarks.js, shore.js)
let background = null;
async function applySettings(s) {
  const changed = !st.settings || st.settings.tile_url !== s.tile_url;
  const trackChanged = st.settings?.track_minutes !== s.track_minutes;
  st.settings = s;
  if (trackChanged) loadTrack();
  if (!changed) return;
  if (background) map.removeLayer(background);
  background = null;
  if (s.tile_url === WORLD_MAP) background = await worldMap();
  else if (s.tile_url && !/^https?:/i.test(s.tile_url)) background = L.tileLayer(s.tile_url, { maxZoom: 20, maxNativeZoom: 19 });
  background?.addTo(map);
  shore.setBase(!s.tile_url || s.tile_url === WORLD_MAP); // a tile set has its own sea
}

const chartLayers = new Map();
async function loadCharts() {
  const { charts } = await api("/api/charts");
  for (const layer of chartLayers.values()) { layerControl.removeLayer(layer); map.removeLayer(layer); }
  chartLayers.clear();
  for (const c of charts.filter((x) => x.status === "ready")) {
    const b = c.bounds;
    const layer = L.tileLayer(`/api/charts/${enc(c.id)}/tiles/{z}/{x}/{y}`, {
      pane: "charts", minZoom: c.minzoom, maxZoom: 20, maxNativeZoom: c.maxzoom,
      bounds: b ? L.latLngBounds([b[1], b[0]], [b[3], b[2]]) : undefined,
    }).addTo(map);
    chartLayers.set(c.id, layer);
    layerControl.addOverlay(layer, `Chart: ${esc(c.name)}`);
  }
}

const overlayLayers = [];
async function loadOverlays() {
  const list = await api("/api/overlays");
  for (const l of overlayLayers.splice(0)) { layerControl.removeLayer(l); map.removeLayer(l); }
  for (const o of list) {
    const gj = await api(`/api/overlays/${enc(o.id)}.geojson`).catch(() => null);
    if (!gj) continue;
    const layer = L.geoJSON(gj, {
      style: { color: o.color, weight: 2, fillOpacity: 0.15 },
      pointToLayer: (f, ll) => L.circleMarker(ll, { radius: 5, color: o.color, weight: 2, fillOpacity: 0.6 }),
      onEachFeature: (f, l) => {
        const name = f.properties?.name ?? f.properties?.Name ?? f.properties?.NAME;
        if (name != null) l.bindTooltip(String(name));
      },
    });
    if (o.show) layer.addTo(map);
    overlayLayers.push(layer);
    layerControl.addOverlay(layer, `Overlay: ${esc(o.name)}`);
  }
}

// ---------- the boat ----------
const boatIcon = L.divIcon({
  className: "boat-icon", iconSize: [26, 26], iconAnchor: [13, 13],
  html: '<svg viewBox="-13 -13 26 26" width="26" height="26"><path d="M0,-12 L7,10 L0,6 L-7,10 Z"/></svg>',
});
const boatLayers = {
  track: L.polyline([], { pane: "track", color: "#ffb000", weight: 2, opacity: 0.85, interactive: false }).addTo(map),
  toWpt: L.polyline([], { pane: "routes", color: "#ff4fd8", weight: 2, dashArray: "8 6", interactive: false }).addTo(map),
  heading: L.polyline([], { pane: "boat", color: "#e6edf3", weight: 1, dashArray: "3 5", interactive: false }).addTo(map),
  cog: L.polyline([], { pane: "boat", color: "#ff7b00", weight: 3, interactive: false }).addTo(map),
  hull: L.polygon([], { pane: "boat", color: "#111", weight: 1, fillOpacity: 0.95, interactive: false }).addTo(map),
  icon: L.marker([0, 0], { pane: "boat", icon: boatIcon, interactive: false, keyboard: false }),
};
layerControl.addOverlay(boatLayers.track, "Boat track");

// the target of a go-to position (no waypoint of its own)
const targetMark = L.marker([0, 0], { pane: "routes", keyboard: false,
  icon: L.divIcon({ className: "", iconSize: [18, 18], iconAnchor: [9, 9], html: '<div class="goto-mark"></div>' }) });
targetMark.on("contextmenu click", (e) => {
  stop(e);
  const a = st.active;
  showMenu(...menuAt(e), [
    { label: "Save as waypoint", action: async () => {
      try {
        const w = await addWaypoint(a.lat, a.lon, { name: a.name && a.name !== "Go-to point" ? a.name : nextWaypointName() });
        await activate("waypoint", w.id);
      } catch (err) { toast(err.message, "bad"); }
    } },
    { label: "Copy position", action: () => copyText(fmtLatLon(a.lat, a.lon)) },
    "-",
    { label: "Stop navigation", danger: true, action: stopNav },
  ], h("div", {}, h("b", {}, a.name || "Go-to point"), h("div", { class: "mono small" }, fmtLatLon(a.lat, a.lon))));
});

/** The point `nm` nautical miles from lat/lon on bearing `brg` (great circle). */
function destination(lat, lon, brg, nm) {
  const d = nm / 3440.065, t = (brg * Math.PI) / 180, p1 = (lat * Math.PI) / 180, l1 = (lon * Math.PI) / 180;
  const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(t));
  const l2 = l1 + Math.atan2(Math.sin(t) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
  return [(p2 * 180) / Math.PI, (l2 * 180) / Math.PI];
}
const metresPerPixel = (lat) => (40075016.686 * Math.cos((lat * Math.PI) / 180)) / 2 ** (map.getZoom() + 8);

function drawBoat() {
  const b = st.nav?.boat;
  const n = st.nav?.navigation;
  if (st.active.kind === "position" && st.active.lat != null) targetMark.setLatLng([st.active.lat, st.active.lon]).addTo(map);
  else targetMark.remove();
  if (!b || b.lat == null || b.lon == null) {
    for (const k of ["heading", "cog", "toWpt"]) boatLayers[k].setLatLngs([]);
    map.getContainer().classList.add("no-fix");
    drawRings();
    return;
  }
  map.getContainer().classList.remove("no-fix");
  const pos = [b.lat, b.lon];
  const hdg = b.heading ?? b.cog ?? 0;
  const setup = st.boat;
  const big = setup && setup.length / metresPerPixel(b.lat) > 18;
  if (big) {
    boatLayers.hull.setLatLngs(hullLatLon(setup, b.lat, b.lon, hdg)).setStyle({ fillColor: setup.color });
    boatLayers.icon.remove();
  } else {
    boatLayers.hull.setLatLngs([]);
    boatLayers.icon.setLatLng(pos).addTo(map);
    const svg = boatLayers.icon.getElement()?.querySelector("svg");
    if (svg) svg.style.transform = `rotate(${hdg}deg)`;
  }
  const minutes = st.settings?.heading_line_minutes ?? 6;
  const cogNm = b.sog != null && b.cog != null ? (b.sog * minutes) / 60 : 0;
  boatLayers.cog.setLatLngs(cogNm > 0 ? [pos, destination(b.lat, b.lon, b.cog, cogNm)] : []);
  const headNm = Math.max(cogNm * 1.5, (60 * metresPerPixel(b.lat)) / M_PER_NM);
  boatLayers.heading.setLatLngs(b.heading != null ? [pos, destination(b.lat, b.lon, b.heading, headNm)] : []);
  boatLayers.toWpt.setLatLngs(n ? [pos, [n.to_lat, n.to_lon]] : []);
  drawRings();
}
map.on("zoomend", drawBoat);

// ---------- range rings ----------
const ringLayer = L.layerGroup().addTo(map);
const NICE = [0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100];
let ringKey = "";
function drawRings() {
  const b = st.nav?.boat;
  if (!st.rings || b?.lat == null) { ringLayer.clearLayers(); ringKey = ""; return; }
  const size = map.getSize();
  const spanNm = (Math.min(size.x, size.y) * metresPerPixel(b.lat)) / M_PER_NM;
  const step = NICE.find((x) => x >= spanNm / 7) ?? 100;
  const key = `${b.lat.toFixed(5)},${b.lon.toFixed(5)},${step}`;
  if (key === ringKey) return;
  ringKey = key;
  ringLayer.clearLayers();
  for (let k = 1; k <= 3; k++) {
    const r = k * step;
    ringLayer.addLayer(L.circle([b.lat, b.lon], { pane: "track", radius: r * M_PER_NM, color: "#e6edf3", weight: 1, opacity: 0.55, dashArray: "2 6", fill: false, interactive: false }));
    ringLayer.addLayer(L.marker(destination(b.lat, b.lon, 0, r), { pane: "track", interactive: false, keyboard: false,
      icon: L.divIcon({ className: "ring-label", iconSize: [60, 14], iconAnchor: [30, 7], html: `<span>${+r.toFixed(2)} nm</span>` }) }));
  }
}
function setRings(on) {
  st.rings = on;
  store.set("chart.rings", on ? "1" : "0");
  $("t-rings").classList.toggle("on", on);
  ringKey = "";
  drawRings();
}

function follow() {
  const b = st.nav?.boat;
  if (!b || b.lat == null) return;
  if (!st.centered) { map.setView([b.lat, b.lon], Math.max(map.getZoom(), 13)); st.centered = true; return; }
  if (!st.follow) return;
  // keep the boat in the middle half of the chart; re-centre when it leaves it
  const p = map.latLngToContainerPoint([b.lat, b.lon]), s = map.getSize();
  if (p.x < s.x / 4 || p.x > (s.x * 3) / 4 || p.y < s.y / 4 || p.y > (s.y * 3) / 4) map.panTo([b.lat, b.lon]);
}
function setFollow(on) {
  st.follow = on;
  store.set("chart.follow", on ? "1" : "0");
  $("t-follow").classList.toggle("on", on);
  if (on) {
    const b = st.nav?.boat;
    if (b?.lat != null) map.panTo([b.lat, b.lon]);
  }
}
map.on("dragstart", () => { if (st.follow) setFollow(false); });

// ---------- the live track ----------
async function loadTrack() {
  const minutes = st.settings?.track_minutes ?? 1440;
  const { boat } = await api(`/api/nav/track?minutes=${minutes}`);
  st.trackTimes = boat.map((p) => Date.parse(p[0]));
  boatLayers.track.setLatLngs(boat.map((p) => [p[1], p[2]]));
}
function extendTrack(nav) {
  const b = nav.boat;
  if (!nav.fix || nav.fix === st.lastFix || b.lat == null) return;
  st.lastFix = nav.fix;
  boatLayers.track.addLatLng([b.lat, b.lon]);
  st.trackTimes.push(Date.parse(nav.fix));
  const cutoff = Date.parse(nav.fix) - (st.settings?.track_minutes ?? 1440) * 60e3;
  let drop = 0;
  while (drop < st.trackTimes.length && st.trackTimes[drop] < cutoff) drop++;
  if (drop > 50) { // in batches: setLatLngs redraws the whole line
    st.trackTimes.splice(0, drop);
    boatLayers.track.setLatLngs(boatLayers.track.getLatLngs().slice(drop));
  }
}

// ---------- AIS ----------
const aisView = createAisLayer(map, { pane: "ais" });
aisView.layer.addTo(map);
layerControl.addOverlay(aisView.layer, "AIS targets");
function applyAis(targets) {
  st.ais = targets || [];
  aisView.update(st.ais, st.settings?.heading_line_minutes ?? 6);
}

// ---------- seamarks (downloaded for offline use) ----------
const smView = createSeamarkLayer(map, {
  pane: "seamarkobj",
  onClick: (m, e) => {
    if (toolClick(L.latLng(m.lat, m.lon), markTitle(m))) return;
    openMarkPopup(m);
  },
  onMenu: (m, e) => { stop(e); seamarkMenu(m, e); },
  hasOutlineName: (id) => shore.hasOutlineName(id), // the name is on the area's outline
});
smView.layer.addTo(map);
layerControl.addOverlay(smView.layer, "Seamarks (downloaded)");
function markActions(m) {
  return [
    h("button", { class: "primary", disabled: !hasFix(), onclick: () => goToPosition(m, markTitle(m)) }, "Go to"),
    h("button", { onclick: () => saveMarkAsWaypoint(m) }, "Save as waypoint"),
  ];
}
function openMarkPopup(m) {
  L.popup({ minWidth: 240, maxWidth: 320, offset: [0, -14] }).setLatLng([m.lat, m.lon])
    .setContent(markPopup(m, { fromBoat: rangeFromBoat(m.lat, m.lon)?.replace(" from the boat", ""), actions: markActions(m) })).openOn(map);
}
const SYMBOL_OF = { harbour: "harbour", small_craft_facility: "harbour", anchorage: "anchor", anchor_berth: "anchor", wreck: "danger", rock: "danger", obstruction: "danger", buoy_isolated_danger: "danger" };
async function saveMarkAsWaypoint(m) {
  try {
    await addWaypoint(m.lat, m.lon, { name: markTitle(m).slice(0, 100), symbol: SYMBOL_OF[m.type] || "mark",
      notes: [m.type_name, m.light?.text].filter(Boolean).join(" · ") });
    map.closePopup();
    toast(`Waypoint ${markTitle(m)} saved.`);
  } catch (e) { toast(e.message, "bad"); }
}
function seamarkMenu(m, e) {
  const building = st.tool === "route";
  const title = markTitle(m);
  showMenu(...menuAt(e), [
    building ? { label: `Add ${title} to the route`, primary: true, action: () => addDraftPoint(L.latLng(m.lat, m.lon), title) } : null,
    building ? "-" : null,
    { label: "Go to", primary: !building, disabled: !hasFix(), action: () => goToPosition(m, title) },
    { label: "Details…", action: () => openMarkPopup(m) },
    "-",
    building ? null : { label: "New route from here", action: () => startRoute([pt(m, title)]) },
    building ? null : { label: "Route from the boat to here", disabled: !hasFix(), action: () => startRoute([boatPt(), pt(m, title)]) },
    { label: "Save as waypoint", action: () => saveMarkAsWaypoint(m) },
    { label: "Measure from here", action: () => startRuler(L.latLng(m.lat, m.lon)) },
    { label: "Copy position", action: () => copyText(fmtLatLon(m.lat, m.lon)) },
  ], h("div", {}, h("b", {}, title), h("div", { class: "small muted" }, [m.type_name, m.light?.text].filter(Boolean).join(" · ")),
    rangeFromBoat(m.lat, m.lon) ? h("div", { class: "small muted" }, rangeFromBoat(m.lat, m.lon)) : null));
}
let markSearch = null;
function searchMarks() {
  clearTimeout(markSearch);
  if (st.filter.length < 2) { st.markHits = []; return; }
  markSearch = setTimeout(async () => {
    st.markHits = await api(`/api/seamarks/search?q=${enc(st.filter)}&limit=20`).catch(() => []);
    renderPanel();
  }, 250);
}

// ---------- side panel: instruments (windows) and routes ----------
const SIDE_KEY = "chart.side.layout.v1";
const SIDE_DEFAULT = [
  { id: "sog" }, { id: "cog" }, { id: "heading" }, { id: "stw" }, { id: "depth" }, { id: "aws" },
  { id: "tws" }, { id: "twd" }, { id: "position", size: "m" }, { id: "navbox", size: "m" },
];
const board = createBoard($("side-board"), {
  items: loadLayout(SIDE_KEY, SIDE_DEFAULT), compact: true,
  onChange: (items) => saveLayout(SIDE_KEY, items),
});
const boardCtx = () => ({ nav: st.nav, ais: st.ais, settings: st.settings });
$("side-edit").addEventListener("click", () => {
  board.setEditing(!board.editing);
  board.update(boardCtx());
  $("side-edit").textContent = board.editing ? "Done" : "Edit";
  $("side-edit").classList.toggle("primary", board.editing);
  $("side-board").after(...(board.editing ? [resetButton()] : []));
  if (!board.editing) document.querySelector(".side-reset")?.remove();
});
function resetButton() {
  return h("button", { class: "side-reset small", onclick: () => {
    if (!confirm("Back to the standard windows of this panel?")) return;
    saveLayout(SIDE_KEY, SIDE_DEFAULT);
    board.setItems(SIDE_DEFAULT);
    board.update(boardCtx());
  } }, "Reset to the standard windows");
}

function showSide(tab, { open = true } = {}) {
  st.sideTab = tab;
  store.set("chart.sideTab", tab);
  $("side-board").hidden = tab !== "inst";
  $("side-edit").hidden = tab !== "inst";
  $("route-panel").hidden = tab !== "routes";
  if (tab !== "inst" && board.editing) $("side-edit").click();
  $("tab-inst").classList.toggle("on", tab === "inst");
  $("tab-routes").classList.toggle("on", tab === "routes");
  if (open && !st.panel) setPanel(true);
  if (tab === "routes") renderPanel();
}
function setPanel(open) {
  st.panel = open;
  store.set("chart.panel", open ? "1" : "0");
  document.querySelector("main.plotter").classList.toggle("side-hidden", !open);
  $("t-panel").classList.toggle("on", open);
  setTimeout(() => map.invalidateSize(), 0);
}

function renderAlarms() {
  const alarms = st.nav?.alarms || [];
  $("alarms").replaceChildren(...alarms.map((a) => h("div", { class: `alarm alarm-${a.id.startsWith("ais") ? "ais" : a.id}` }, a.text)));
}

function applyNav(nav) {
  if (!nav || !nav.boat) return;
  st.nav = nav;
  extendTrack(nav);
  drawBoat();
  follow();
  board.update(boardCtx());
  renderAlarms();
}

// ---------- navigation ----------
async function loadActive() {
  st.active = await api("/api/navigate");
  renderWaypoints();
  renderRoutes();
  renderPanel();
  drawBoat();
}
async function activate(kind, id, opts = {}) {
  try {
    const r = await api("/api/navigate", { method: "PUT", body: {
      kind, id, leg: opts.leg ?? 1, reverse: !!opts.reverse, lat: opts.lat, lon: opts.lon, name: opts.name ?? "" } });
    st.active = r.active;
    if (st.nav) st.nav.navigation = r.navigation;
    map.closePopup();
    renderWaypoints();
    renderRoutes();
    renderPanel();
    drawBoat();
  } catch (e) { toast(e.message, "bad"); }
}
function goToPosition(ll, name = "Go-to point") { return activate("position", null, { lat: ll.lat, lon: wrapLon(ll.lng ?? ll.lon), name }); }
function stopNav() { activate(null, null); }
const isActive = (kind, id) => st.active.kind === kind && st.active.id === id;

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast(`Copied: ${text}`); }
  catch { prompt("Copy:", text); }
}

// ---------- waypoints ----------
const wptLayer = L.layerGroup().addTo(map);
layerControl.addOverlay(wptLayer, "Waypoints");
const wptFields = (w) => ({ name: w.name, lat: w.lat, lon: w.lon, symbol: w.symbol, notes: w.notes });

async function loadWaypoints() {
  st.waypoints = await api("/api/waypoints");
  renderWaypoints();
  renderPanel();
}
function wptIcon(w) {
  return L.divIcon({ className: "", iconSize: [16, 16], iconAnchor: [8, 8],
    html: `<div class="wpt wpt-${w.symbol}${isActive("waypoint", w.id) ? " active" : ""}"></div>` });
}
function renderWaypoints() {
  wptLayer.clearLayers();
  for (const w of st.waypoints) {
    const m = L.marker([w.lat, w.lon], { icon: wptIcon(w), draggable: true, title: w.name, autoPan: true })
      .bindTooltip(esc(w.name), { permanent: true, direction: "right", offset: [8, 0], className: "wpt-label" });
    m.on("click", (e) => {
      if (toolClick(m.getLatLng(), w.name)) return;
      openWptPopup(w, e.latlng);
    });
    m.on("contextmenu", (e) => { stop(e); wptMenu(w, e); });
    m.on("dragend", async () => {
      const ll = m.getLatLng();
      try { await api(`/api/waypoints/${enc(w.id)}`, { method: "PUT", body: { ...wptFields(w), lat: ll.lat, lon: wrapLon(ll.lng) } }); }
      catch (e) { toast(e.message, "bad"); loadWaypoints(); }
    });
    wptLayer.addLayer(m);
  }
}
function openWptPopup(w, ll) {
  L.popup({ minWidth: 220, offset: [0, -2] }).setLatLng(ll || [w.lat, w.lon]).setContent(wptPopup(w)).openOn(map);
}
function rangeFromBoat(lat, lon) {
  const b = st.nav?.boat;
  if (b?.lat == null) return null;
  const rb = rangeBearing(b.lat, b.lon, lat, lon);
  return `${fmtNm(rb.range / M_PER_NM)} · ${fmtDeg(rb.bearing)} from the boat`;
}
function wptPopup(w) {
  const name = h("input", { type: "text", value: w.name, maxlength: 100 });
  const symbol = h("select", {}, ["mark", "anchor", "harbour", "danger", "fuel", "diamond"].map((s) =>
    h("option", { value: s, selected: s === w.symbol }, s)));
  const notes = h("textarea", { rows: 2, placeholder: "Notes", style: { color: "#222", background: "#fff", fontFamily: "inherit" } }, w.notes || "");
  const rb = rangeFromBoat(w.lat, w.lon);
  return h("div", { class: "popup-form" },
    h("div", { class: "row tight" }, name, symbol),
    h("div", { class: "mono small" }, fmtLatLon(w.lat, w.lon)),
    rb ? h("div", { class: "small muted" }, rb) : null,
    notes,
    h("div", { class: "row tight" },
      isActive("waypoint", w.id) ? h("button", { onclick: stopNav }, "Stop")
        : h("button", { class: "primary", onclick: () => activate("waypoint", w.id) }, "Go to"),
      h("button", { onclick: async () => {
        try {
          await api(`/api/waypoints/${enc(w.id)}`, { method: "PUT", body: { ...wptFields(w), name: name.value.trim() || w.name, symbol: symbol.value, notes: notes.value } });
          map.closePopup();
        } catch (e) { toast(e.message, "bad"); }
      } }, "Save"),
      h("button", { class: "danger", onclick: () => deleteWaypoint(w) }, "Delete")));
}
async function deleteWaypoint(w) {
  if (!confirm(`Delete waypoint ${w.name}?`)) return;
  try { await api(`/api/waypoints/${enc(w.id)}`, { method: "DELETE" }); map.closePopup(); }
  catch (e) { toast(e.message, "bad"); }
}
function wptMenu(w, e) {
  const building = st.tool === "route";
  showMenu(...menuAt(e), [
    building ? { label: `Add ${w.name} to the route`, primary: true, action: () => addDraftPoint(L.latLng(w.lat, w.lon), w.name) } : null,
    building ? "-" : null,
    isActive("waypoint", w.id) ? { label: "Stop going there", action: stopNav }
      : { label: "Go to", primary: !building, disabled: !hasFix(), action: () => activate("waypoint", w.id) },
    { label: "Edit…", action: () => openWptPopup(w) },
    "-",
    { label: "New route from here", action: () => startRoute([pt(w, w.name)]) },
    { label: "Route from the boat to here", disabled: !hasFix(), action: () => startRoute([boatPt(), pt(w, w.name)]) },
    { label: "Measure from here", action: () => startRuler(L.latLng(w.lat, w.lon)) },
    { label: "Copy position", action: () => copyText(fmtLatLon(w.lat, w.lon)) },
    "-",
    { label: "Delete", danger: true, action: () => deleteWaypoint(w) },
  ], wptTitle(w));
}
const wptTitle = (w) => h("div", {}, h("b", {}, w.name), h("div", { class: "mono small" }, fmtLatLon(w.lat, w.lon)),
  rangeFromBoat(w.lat, w.lon) ? h("div", { class: "small muted" }, rangeFromBoat(w.lat, w.lon)) : null);

function nextWaypointName(prefix = "WP") {
  const used = new Set(st.waypoints.map((w) => w.name));
  let i = st.waypoints.length + 1;
  while (used.has(`${prefix} ${i}`)) i++;
  return `${prefix} ${i}`;
}
async function addWaypoint(lat, lon, fields = {}) {
  return api("/api/waypoints", { method: "POST", body: { name: nextWaypointName(), lat, lon: wrapLon(lon), ...fields } });
}

// ---------- routes ----------
const routeLayer = L.layerGroup().addTo(map);
layerControl.addOverlay(routeLayer, "Routes");
const legLabels = L.layerGroup().addTo(map); // bearing and distance along a route
async function loadRoutes() {
  st.routes = await api("/api/routes");
  if (st.selected && !st.routes.some((r) => r.id === st.selected)) st.selected = null;
  renderRoutes();
  renderPanel();
}
const routePoints = (r) => r.points.map((p) => ({ name: p.name, lat: p.lat, lon: p.lon }));

function renderRoutes() {
  routeLayer.clearLayers();
  for (const r of st.routes) {
    if (st.tool === "edit" && st.editing?.id === r.id) continue;
    const active = isActive("route", r.id);
    if (st.hidden.has(r.id) && !active && st.selected !== r.id) continue;
    const selected = st.selected === r.id;
    const pts = r.points.map((p) => [p.lat, p.lon]);
    const nav = active ? st.nav?.navigation : null;
    const line = L.polyline(pts, { pane: "routes", color: r.color, weight: active || selected ? 4 : 3, opacity: active || selected ? 1 : 0.8 });
    line.on("click", (e) => {
      if (st.tool) return; // the map's click handler does the tool
      L.popup({ minWidth: 230 }).setLatLng(e.latlng).setContent(routePopup(r)).openOn(map);
    });
    line.on("contextmenu", (e) => { stop(e); routeMenu(r, e); });
    routeLayer.addLayer(line);
    r.points.forEach((p, i) => {
      // the point steered for: highlighted
      const next = nav && i === (st.active.reverse ? r.points.length - 1 - nav.leg : nav.leg);
      const c = L.circleMarker([p.lat, p.lon], { pane: "routes", radius: next ? 6 : 4, color: r.color, weight: 2,
        fillColor: next ? r.color : "#0d1117", fillOpacity: 1 }).bindTooltip(`${esc(r.name)} · ${esc(p.name)}`);
      c.on("click", (e) => {
        stop(e);
        if (toolClick(L.latLng(p.lat, p.lon), p.name)) return;
        pointMenu(r, i, e);
      });
      c.on("contextmenu", (e) => { stop(e); pointMenu(r, i, e); });
      routeLayer.addLayer(c);
    });
  }
  drawLegLabels();
}

/** Bearing and distance on each leg of the selected route (or the one being planned). */
function drawLegLabels() {
  legLabels.clearLayers();
  const pts = draft ? draft.pts : st.routes.find((r) => r.id === st.selected)?.points;
  if (!pts || pts.length < 2) return;
  pts.slice(1).forEach((b, i) => {
    const a = pts[i];
    const rb = rangeBearing(a.lat, a.lon, b.lat, b.lon);
    const a1 = map.latLngToContainerPoint([a.lat, a.lon]), b1 = map.latLngToContainerPoint([b.lat, b.lon]);
    if (a1.distanceTo(b1) < 90) return; // too short to label at this zoom
    let angle = (Math.atan2(b1.y - a1.y, b1.x - a1.x) * 180) / Math.PI;
    if (angle > 90 || angle < -90) angle += 180;
    legLabels.addLayer(L.marker([(a.lat + b.lat) / 2, (a.lon + b.lon) / 2], { pane: "routes", interactive: false, keyboard: false,
      icon: L.divIcon({ className: "leg-label", iconSize: [0, 0],
        html: `<span style="transform:translate(-50%,-50%) rotate(${angle}deg)">${fmtDeg(rb.bearing)} · ${fmtNm(rb.range / M_PER_NM)}</span>` }) }));
  });
}
map.on("zoomend", drawLegLabels);

function routePopup(r) {
  const active = isActive("route", r.id);
  return h("div", { class: "popup-form" },
    h("b", {}, r.name),
    h("div", { class: "small muted" }, `${r.points.length} points · ${fmtNm(r.distance)} · ${fmtDuration((r.distance / st.planSpeed) * 3600)} at ${st.planSpeed} kn`),
    h("div", { class: "row tight" },
      active ? h("button", { onclick: stopNav }, "Stop")
        : h("button", { class: "primary", onclick: () => activate("route", r.id) }, "Follow"),
      active ? null : h("button", { onclick: () => activate("route", r.id, { reverse: true }), title: "From the last point to the first" }, "Reversed"),
      h("button", { onclick: () => { map.closePopup(); editRoute(r); } }, "Edit"),
      h("button", { onclick: () => { map.closePopup(); selectRoute(r.id); } }, "Details")),
    h("div", { class: "small muted" }, "Right-click the route or a point for more."));
}

/** The leg (index of its end point) nearest to a position on the chart. */
function nearestLeg(r, latlng) {
  const p = map.latLngToLayerPoint(latlng);
  let best = 1, bestD = Infinity;
  for (let i = 1; i < r.points.length; i++) {
    const a = map.latLngToLayerPoint([r.points[i - 1].lat, r.points[i - 1].lon]);
    const b = map.latLngToLayerPoint([r.points[i].lat, r.points[i].lon]);
    const d = L.LineUtil.pointToSegmentDistance(p, a, b);
    if (d < bestD) { bestD = d; best = i; }
  }
  return best;
}

async function putRoute(r, patch = {}) {
  try {
    return await api(`/api/routes/${enc(r.id)}`, { method: "PUT",
      body: { name: r.name, points: routePoints(r), color: r.color, notes: r.notes || "", ...patch } });
  } catch (e) { toast(e.message, "bad"); return null; }
}
async function deleteRoute(r) {
  if (!confirm(`Delete route ${r.name}?`)) return;
  try { await api(`/api/routes/${enc(r.id)}`, { method: "DELETE" }); map.closePopup(); }
  catch (e) { toast(e.message, "bad"); }
}
async function renameRoute(r) {
  const name = prompt("Name of the route", r.name);
  if (name && name.trim() !== r.name) await putRoute(r, { name: name.trim() });
}
async function reverseRoute(r) {
  try { await api(`/api/routes/${enc(r.id)}/reverse`, { method: "POST" }); toast(`${r.name}: reversed.`); }
  catch (e) { toast(e.message, "bad"); }
}
function zoomTo(points) {
  if (!points.length) return;
  setFollow(false);
  if (points.length === 1) map.setView([points[0].lat, points[0].lon], Math.max(map.getZoom(), 14));
  else map.fitBounds(L.latLngBounds(points.map((p) => [p.lat, p.lon])), { padding: [50, 50], maxZoom: 16 });
}
function toggleHidden(r) {
  if (st.hidden.has(r.id)) st.hidden.delete(r.id); else st.hidden.add(r.id);
  store.set("chart.hiddenRoutes", JSON.stringify([...st.hidden]));
  renderRoutes();
  renderPanel();
}

function routeMenu(r, e) {
  const active = isActive("route", r.id);
  const leg = nearestLeg(r, e.latlng);
  const to = r.points[leg];
  showMenu(...menuAt(e), [
    active ? { label: "Stop following", action: stopNav } : { label: "Follow", primary: true, action: () => activate("route", r.id) },
    { label: `Follow from here (to ${to.name})`, action: () => activate("route", r.id, { leg }) },
    active ? null : { label: "Follow reversed", action: () => activate("route", r.id, { reverse: true }) },
    "-",
    { label: "Insert a point here", action: () => {
      const points = routePoints(r);
      points.splice(leg, 0, pt(e.latlng));
      putRoute(r, { points });
    } },
    { label: "Extend the route…", action: () => startRoute(routePoints(r), r) },
    { label: "Edit the points on the chart", action: () => editRoute(r) },
    { label: "Reverse the direction", action: () => reverseRoute(r) },
    { label: "Rename…", action: () => renameRoute(r) },
    "-",
    { label: "Zoom to the route", action: () => zoomTo(r.points) },
    { label: "Show legs and details", action: () => selectRoute(r.id) },
    { label: "Hide from the chart", action: () => toggleHidden(r) },
    "-",
    { label: "Delete the route", danger: true, action: () => deleteRoute(r) },
  ], h("div", {}, h("b", {}, r.name), h("div", { class: "small muted" }, `${r.points.length} points · ${fmtNm(r.distance)}`)));
}

function pointMenu(r, i, e) {
  const p = r.points[i];
  const last = i === r.points.length - 1;
  showMenu(...menuAt(e), [
    i > 0 ? { label: `Follow the route from here`, primary: true, action: () => activate("route", r.id, { leg: i }) } : null,
    i === 0 ? { label: "Follow the route", primary: true, action: () => activate("route", r.id) } : null,
    { label: "Go straight to this point", disabled: !hasFix(), action: () => goToPosition(p, `${p.name} (${r.name})`) },
    "-",
    { label: "Rename the point…", action: () => {
      const name = prompt("Name of the point", p.name);
      if (name == null) return;
      const points = routePoints(r);
      points[i].name = name.trim();
      putRoute(r, { points });
    } },
    !last ? { label: "Insert a point after this one", action: () => {
      const points = routePoints(r), q = points[i + 1];
      points.splice(i + 1, 0, { name: "", lat: (p.lat + q.lat) / 2, lon: (p.lon + q.lon) / 2 });
      putRoute(r, { points });
    } } : { label: "Extend the route from here…", action: () => startRoute(routePoints(r), r) },
    { label: "Move points (edit on the chart)", action: () => editRoute(r) },
    { label: "Save as a waypoint", action: () => addWaypoint(p.lat, p.lon, { name: p.name }).then(() => toast(`Waypoint ${p.name} saved.`)).catch((err) => toast(err.message, "bad")) },
    { label: "Copy position", action: () => copyText(fmtLatLon(p.lat, p.lon)) },
    "-",
    { label: "Delete the point", danger: true, disabled: r.points.length <= 2, action: () => {
      const points = routePoints(r);
      points.splice(i, 1);
      putRoute(r, { points });
    } },
  ], h("div", {}, h("b", {}, p.name), h("span", { class: "muted" }, ` · ${r.name} (${i + 1}/${r.points.length})`),
    h("div", { class: "mono small" }, fmtLatLon(p.lat, p.lon)),
    rangeFromBoat(p.lat, p.lon) ? h("div", { class: "small muted" }, rangeFromBoat(p.lat, p.lon)) : null));
}

/** Route editing on the chart: drag points, add them on the line's midpoints (geoman). */
function editRoute(r) {
  endTool();
  st.tool = "edit";
  st.editing = { r, id: r.id, line: L.polyline(r.points.map((p) => [p.lat, p.lon]), { pane: "routes", color: r.color, weight: 3, pmIgnore: false }).addTo(map) };
  renderRoutes();
  st.editing.line.pm.enable({ allowSelfIntersection: true, snappable: false });
  hint(`Editing ${r.name}: drag points, drag a midpoint to add one, right-click a point to remove it.`,
    h("button", { class: "primary", onclick: saveEdit }, "Save"),
    h("button", { onclick: endTool }, "Cancel"));
}
async function saveEdit() {
  const { r, line } = st.editing;
  const lls = line.getLatLngs();
  const near = (p, ll) => Math.abs(p.lat - ll.lat) < 1e-9 && Math.abs(p.lon - ll.lng) < 1e-9;
  const points = lls.map((ll, i) => ({
    name: (lls.length === r.points.length ? r.points[i].name : r.points.find((p) => near(p, ll))?.name) || "",
    lat: ll.lat, lon: wrapLon(ll.lng),
  }));
  if (await putRoute(r, { points })) { toast("Route saved."); endTool(); }
}

// ---------- route planning: click the points ----------
let draft = null; // {pts: [{name, lat, lon}], fixed: points kept from the route extended, extend: route|null, …layers}
function startRoute(initial = [], extend = null) {
  endTool();
  st.tool = "route";
  draft = {
    pts: initial.map((p) => ({ ...p })), fixed: extend ? initial.length : 0, extend,
    line: L.polyline([], { pane: "routes", color: extend?.color || "#ff4fd8", weight: 3, dashArray: "6 4", interactive: false }).addTo(map),
    rubber: L.polyline([], { pane: "routes", color: "#ff4fd8", weight: 2, dashArray: "2 6", interactive: false }).addTo(map),
    marks: L.layerGroup().addTo(map),
    tab: st.sideTab,
  };
  draft.rubber.bindTooltip("", { direction: "right", offset: [12, 0], className: "ruler-label", opacity: 0.9 });
  map.doubleClickZoom.disable();
  map.getContainer().classList.add("tool-active");
  $("t-route").classList.add("on");
  if (st.panel) showSide("routes");
  redrawDraft();
}
function redrawDraft() {
  draft.line.setLatLngs(draft.pts.map((p) => [p.lat, p.lon]));
  draft.marks.clearLayers();
  draft.pts.forEach((p, i) => draft.marks.addLayer(L.circleMarker([p.lat, p.lon], { pane: "routes", radius: i < draft.fixed ? 3 : 5,
    color: "#ff4fd8", weight: 2, fillColor: i < draft.fixed ? "#0d1117" : "#ff4fd8", fillOpacity: 1, interactive: false })));
  if (!draft.pts.length) draft.rubber.setLatLngs([]).closeTooltip();
  drawLegLabels();
  routeHint();
  renderPanel();
}
function routeHint() {
  const n = draft.pts.length - draft.fixed;
  const d = pathNm(draft.pts);
  hint(`${draft.extend ? `Extending ${draft.extend.name}` : "New route"}: click the points (${n} new${d ? `, ${fmtNm(d)}` : ""}). `
    + "Click a waypoint to use it. Right-click for more, Backspace removes the last.",
    h("button", { class: "primary", onclick: finishRoute, disabled: draft.pts.length < 2 || (draft.extend && n < 1) }, "Finish"),
    h("button", { onclick: undoDraft, disabled: n < 1 }, "Undo"),
    h("button", { onclick: endTool }, "Cancel"));
}
function addDraftPoint(ll, name = "") {
  const last = draft.pts[draft.pts.length - 1];
  if (last) {
    const a = map.latLngToContainerPoint([last.lat, last.lon]), b = map.latLngToContainerPoint(ll);
    if (a.distanceTo(b) < 4) return; // a double-click's second click
  }
  draft.pts.push(pt(ll, name));
  redrawDraft();
}
function undoDraft() {
  if (!draft || draft.pts.length <= draft.fixed) return;
  draft.pts.pop();
  redrawDraft();
}
function rubberUpdate(ll) {
  if (!draft?.pts.length) return;
  const a = draft.pts[draft.pts.length - 1];
  draft.rubber.setLatLngs([[a.lat, a.lon], ll]);
  const rb = rangeBearing(a.lat, a.lon, ll.lat, wrapLon(ll.lng));
  const total = pathNm(draft.pts) + rb.range / M_PER_NM;
  draft.rubber.setTooltipContent(`${fmtDeg(rb.bearing)} · ${fmtNm(rb.range / M_PER_NM)}<br><span class="muted">total ${fmtNm(total)}</span>`);
  draft.rubber.openTooltip(ll);
}
async function finishRoute() {
  if (!draft || draft.pts.length < 2) return;
  if (draft.extend) {
    if (draft.pts.length === draft.fixed) return;
    const r = draft.extend;
    if (await putRoute(r, { points: draft.pts })) { toast(`${r.name}: extended.`); st.selected = r.id; endTool(); }
    return;
  }
  const name = prompt("Name of the route", `Route ${new Date().toLocaleDateString()} ${st.routes.length + 1}`);
  if (name === null) return;
  try {
    const r = await api("/api/routes", { method: "POST", body: { name: name.trim() || "Route", points: draft.pts } });
    toast("Route saved: right-click it to follow it.");
    st.selected = r.id;
    endTool();
  } catch (e) { toast(e.message, "bad"); }
}

// ---------- ruler ----------
let ruler = null;
function startRuler(from = null) {
  endTool();
  st.tool = "ruler";
  ruler = { a: from, b: null, line: L.polyline([], { color: "#e6edf3", weight: 2, dashArray: "4 4", interactive: false }).addTo(map) };
  ruler.line.bindTooltip("", { direction: "center", className: "ruler-label" }); // opened by rulerUpdate (not permanent: the line is empty yet)
  hint("Ruler: click the start, then the end point. Esc to stop.", h("button", { onclick: endTool }, "Done"));
  map.getContainer().classList.add("tool-active");
  $("t-ruler").classList.add("on");
}
function rulerUpdate(ll) {
  if (!ruler?.a) return;
  ruler.line.setLatLngs([ruler.a, ll]);
  const rb = rangeBearing(ruler.a.lat, ruler.a.lng, ll.lat, ll.lng);
  ruler.line.setTooltipContent(`${fmtNm(rb.range / M_PER_NM)} · ${fmtDeg(rb.bearing)}`);
  ruler.line.openTooltip(L.latLng((ruler.a.lat + ll.lat) / 2, (ruler.a.lng + ll.lng) / 2));
}
function rulerClick(ll) {
  if (!ruler.a || ruler.b) { ruler.a = ll; ruler.b = null; ruler.line.setLatLngs([]); }
  else { ruler.b = ll; rulerUpdate(ll); }
}

// ---------- tools ----------
function hint(text, ...buttons) {
  const el = $("tool-hint");
  el.replaceChildren(h("span", {}, text), ...buttons);
  el.hidden = false;
}
function endTool() {
  const tab = draft?.tab;
  if (draft) { draft.line.remove(); draft.rubber.remove(); draft.marks.remove(); draft = null; }
  if (ruler) { ruler.line.remove(); ruler = null; }
  if (st.editing) { st.editing.line.pm.disable(); st.editing.line.remove(); st.editing = null; }
  const wasEdit = st.tool === "edit";
  st.tool = null;
  map.doubleClickZoom.enable();
  map.getContainer().classList.remove("tool-active");
  $("tool-hint").hidden = true;
  for (const id of ["t-ruler", "t-wpt", "t-route"]) $(id).classList.remove("on");
  if (wasEdit) renderRoutes();
  drawLegLabels();
  if (tab && tab !== st.sideTab && !st.selected) showSide(tab, { open: false });
  else renderPanel();
}
function setTool(tool) {
  if (st.tool === tool) { endTool(); return; }
  if (tool === "ruler") startRuler();
  else if (tool === "route") startRoute();
  else if (tool === "waypoint") {
    endTool();
    st.tool = "waypoint";
    hint("Click on the chart to place a waypoint.", h("button", { onclick: endTool }, "Cancel"));
    map.getContainer().classList.add("tool-active");
    $("t-wpt").classList.add("on");
  }
}
/** A click on a waypoint or route point while a tool is on: use its exact position. */
function toolClick(ll, name) {
  if (st.tool === "route") { addDraftPoint(ll, name); return true; }
  if (st.tool === "ruler") { rulerClick(ll); return true; }
  return st.tool === "waypoint" || st.tool === "edit";
}

map.on("click", async (e) => {
  closeMenu();
  if (st.tool === "ruler") rulerClick(e.latlng);
  else if (st.tool === "waypoint") {
    try { await addWaypoint(e.latlng.lat, e.latlng.lng); } catch (err) { toast(err.message, "bad"); }
    endTool();
  } else if (st.tool === "route") addDraftPoint(e.latlng);
});
map.on("dblclick", () => { if (st.tool === "route") finishRoute(); });

// ---------- the chart's context menu ----------
map.on("contextmenu", (e) => {
  const ll = e.latlng.wrap();
  const items = [];
  if (st.tool === "route") {
    const n = draft.pts.length - draft.fixed;
    items.push(
      { label: "Add a point here", primary: true, action: () => addDraftPoint(e.latlng) },
      { label: "Undo the last point", hint: "⌫", disabled: n < 1, action: undoDraft },
      { label: draft.extend ? "Finish extending" : "Finish the route…", hint: "↵", disabled: draft.pts.length < 2 || (draft.extend && n < 1), action: finishRoute },
      { label: "Cancel planning", hint: "Esc", action: endTool }, "-");
  } else if (st.tool === "edit") {
    items.push({ label: "Save the route", primary: true, action: saveEdit }, { label: "Cancel editing", action: endTool }, "-");
  } else if (st.tool) {
    items.push({ label: "Stop the tool", hint: "Esc", action: endTool }, "-");
  }
  items.push(
    { label: "Go to here", hint: "G", primary: !st.tool, disabled: !hasFix(), action: () => goToPosition(ll) },
    { label: "Add a waypoint here", action: () => addWaypoint(ll.lat, ll.lng).catch((err) => toast(err.message, "bad")) },
    { label: "Add a waypoint and go to it", disabled: !hasFix(), action: async () => {
      try { const w = await addWaypoint(ll.lat, ll.lng); await activate("waypoint", w.id); } catch (err) { toast(err.message, "bad"); }
    } },
    "-",
    st.tool === "route" ? null : { label: "New route from here", hint: "N", action: () => startRoute([pt(ll)]) },
    st.tool === "route" ? null : { label: "New route from the boat to here", disabled: !hasFix(), action: () => startRoute([boatPt(), pt(ll)]) },
    { label: "Measure from here", hint: "R", action: () => startRuler(e.latlng) },
    "-",
    { label: "Centre the chart here", action: () => { setFollow(false); map.panTo(e.latlng); } },
    { label: "Centre on the boat", hint: "F", disabled: !hasFix(), action: () => setFollow(true) },
    { label: "Copy position", action: () => copyText(fmtLatLon(ll.lat, ll.lng)) },
    st.active.kind ? "-" : null,
    st.active.kind ? { label: `Stop navigation (${st.nav?.active?.name ?? st.active.kind})`, danger: true, action: stopNav } : null,
  );
  const rb = rangeFromBoat(ll.lat, ll.lng);
  showMenu(...menuAt(e), items, h("div", {}, h("div", { class: "mono" }, fmtLatLon(ll.lat, ll.lng)), rb ? h("div", { class: "small muted" }, rb) : null));
});

// cursor readout: position, range and bearing from the boat, chart depth
let depthTimer = null, grids = 0;
map.on("mousemove", (e) => {
  st.cursor = e.latlng;
  if (st.tool === "ruler" && ruler && !ruler.b) rulerUpdate(e.latlng);
  if (st.tool === "route") rubberUpdate(e.latlng);
  const { lat, lng } = e.latlng;
  const b = st.nav?.boat;
  const rb = b?.lat != null ? rangeBearing(b.lat, b.lon, lat, lng) : null;
  const base = [fmtLatLon(lat, wrapLon(lng)), rb ? `${fmtNm(rb.range / M_PER_NM)} ${fmtDeg(rb.bearing)}` : null];
  $("cursor").textContent = base.filter(Boolean).join("  ·  ");
  if (!grids) return;
  clearTimeout(depthTimer);
  depthTimer = setTimeout(async () => {
    const r = await api(`/api/bathy/depth-at?lat=${lat}&lon=${wrapLon(lng)}`).catch(() => null);
    grids = r?.grids ?? grids;
    // 0: land in the depth grid (too coarse near the shore to know the water's depth)
    const text = r?.depth > 0 ? `${r.charted ? "charted depth" : "chart depth"} ${fmt(r.depth, 1)} m${r.charted ? ` (${r.layer})` : ""}`
      : r?.depth === 0 ? "chart depth unknown (grid shows land)" : null;
    if (text) $("cursor").textContent = [...base, text].filter(Boolean).join("  ·  ");
  }, 250);
});
map.on("mouseout", () => { $("cursor").textContent = ""; st.cursor = null; if (draft) draft.rubber.setLatLngs([]).closeTooltip(); });

// ---------- the route list (side panel) ----------
function selectRoute(id) {
  st.selected = st.selected === id && st.sideTab === "routes" ? null : id;
  showSide("routes");
  renderRoutes();
  renderPanel();
  if (st.selected) {
    const r = st.routes.find((x) => x.id === id);
    const b = map.getBounds();
    if (r && !r.points.every((p) => b.contains([p.lat, p.lon]))) zoomTo(r.points);
  }
}

function legsTable(points, { activeLeg = null, speed = st.planSpeed } = {}) {
  let total = 0;
  const rows = points.slice(1).map((b, i) => {
    const a = points[i];
    const rb = rangeBearing(a.lat, a.lon, b.lat, b.lon);
    const d = rb.range / M_PER_NM;
    total += d;
    return h("tr", { class: "clickable" + (activeLeg === i + 1 ? " selected" : ""), title: "Show on the chart", onclick: () => zoomTo([a, b]) },
      h("td", { class: "muted" }, i + 1),
      h("td", {}, b.name || `WP${i + 2}`),
      h("td", { class: "num" }, fmtDeg(rb.bearing)),
      h("td", { class: "num" }, fmtNm(d)),
      h("td", { class: "num" }, fmtNm(total)),
      h("td", { class: "num" }, speed > 0 ? fmtDuration((total / speed) * 3600) : "—"));
  });
  return h("table", { class: "legs" },
    h("thead", {}, h("tr", {}, h("th", {}, "#"), h("th", {}, "To"), h("th", {}, "Brg"), h("th", {}, "Dist"), h("th", {}, "Total"), h("th", {}, "Time"))),
    h("tbody", {}, rows));
}

const panelHead = (() => {
  const speed = h("input", { type: "number", min: 0.5, max: 50, step: 0.5, value: st.planSpeed, title: "Speed for the planned times", style: { width: "4.5rem" },
    onchange: (e) => { const v = Number(e.target.value); if (v > 0) { st.planSpeed = v; store.set("chart.planSpeed", String(v)); renderPanel(); } } });
  const filter = h("input", { type: "search", placeholder: "Find a route, waypoint or seamark", style: { flex: 1 },
    oninput: (e) => { st.filter = e.target.value.trim().toLowerCase(); searchMarks(); renderPanel(); } });
  const file = h("input", { type: "file", accept: ".gpx,application/gpx+xml", hidden: true, onchange: async (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    try {
      const r = await api("/api/import/gpx", { method: "POST", body: f });
      toast(`Imported ${r.routes} routes, ${r.waypoints} waypoints, ${r.tracks} tracks.${r.skipped.length ? `\nSkipped: ${r.skipped.join("; ")}` : ""}`, r.skipped.length ? "bad" : "ok");
    } catch (err) { toast(err.message, "bad"); }
  } });
  return h("div", { class: "rp-head" },
    h("div", { class: "row tight" },
      h("button", { class: "primary", title: "Plan a route: click the points on the chart (N)", onclick: () => setTool("route") }, "+ Route"),
      h("button", { title: "Waypoints, routes and tracks from a GPX file (OpenCPN, Navionics, Garmin, …)", onclick: () => file.click() }, "Import GPX"),
      h("a", { class: "button", href: "/api/export/gpx", download: "logline.gpx", title: "All waypoints, routes and tracks as GPX" }, "Export"),
      file),
    h("div", { class: "row tight" }, filter, h("label", { class: "muted small" }, "at"), speed, h("span", { class: "muted small" }, "kn")));
})();
const panelBody = h("div", { class: "rp-body" });
$("route-panel").replaceChildren(panelHead, panelBody);

function renderPanel() {
  if (st.sideTab !== "routes" || !st.panel) return;
  const q = st.filter;
  const parts = [];
  if (draft) {
    const n = draft.pts.length - draft.fixed;
    parts.push(h("div", { class: "rp-draft" },
      h("b", {}, draft.extend ? `Extending ${draft.extend.name}` : "Planning a new route"),
      h("div", { class: "small muted" }, `${draft.pts.length} points · ${fmtNm(pathNm(draft.pts))} · ${fmtDuration((pathNm(draft.pts) / st.planSpeed) * 3600)} at ${st.planSpeed} kn`),
      draft.pts.length > 1 ? legsTable(draft.pts) : h("p", { class: "small muted" }, "Click on the chart to add points; click a waypoint to use it. Right-click for more."),
      h("div", { class: "row tight" },
        h("button", { class: "primary", onclick: finishRoute, disabled: draft.pts.length < 2 || (draft.extend && n < 1) }, "Finish"),
        h("button", { onclick: undoDraft, disabled: n < 1 }, "Undo"),
        h("button", { onclick: endTool }, "Cancel"))));
  }
  const routes = st.routes.filter((r) => !q || r.name.toLowerCase().includes(q) || r.points.some((p) => p.name.toLowerCase().includes(q)));
  parts.push(h("h3", {}, `Routes (${routes.length})`));
  if (!routes.length) parts.push(h("p", { class: "small muted" }, st.routes.length ? "None matches." : "No routes yet: + Route, or right-click the chart → New route from here."));
  for (const r of routes) {
    const active = isActive("route", r.id), sel = st.selected === r.id, hidden = st.hidden.has(r.id);
    const nav = active ? st.nav?.navigation : null;
    parts.push(h("div", { class: `rp-item${sel ? " selected" : ""}${hidden ? " hidden-route" : ""}`, style: { borderLeftColor: r.color } },
      h("div", { class: "rp-line", onclick: () => selectRoute(r.id) },
        h("b", { class: "rp-name" }, r.name),
        active ? h("span", { class: "active-tag" }, "following") : null,
        h("span", { class: "spacer" }),
        active ? h("button", { class: "icon", title: "Stop", onclick: (e) => { e.stopPropagation(); stopNav(); } }, "■")
          : h("button", { class: "icon", title: "Follow", onclick: (e) => { e.stopPropagation(); activate("route", r.id); } }, "▶"),
        h("button", { class: "icon", title: hidden ? "Show on the chart" : "Hide from the chart", onclick: (e) => { e.stopPropagation(); toggleHidden(r); } }, hidden ? "◌" : "◉"),
        h("button", { class: "icon", title: "Zoom to the route", onclick: (e) => { e.stopPropagation(); zoomTo(r.points); } }, "⌖")),
      h("div", { class: "small muted", onclick: () => selectRoute(r.id) },
        `${r.points.length} points · ${fmtNm(r.distance)} · ${fmtDuration((r.distance / st.planSpeed) * 3600)}`),
      sel ? h("div", { class: "rp-detail" },
        h("div", { class: "row tight" },
          active ? null : h("button", { onclick: () => activate("route", r.id, { reverse: true }), title: "From the last point to the first" }, "Follow reversed"),
          h("button", { onclick: () => editRoute(r), title: "Drag the points on the chart" }, "Edit points"),
          h("button", { onclick: () => startRoute(routePoints(r), r), title: "Add points at the end" }, "Extend"),
          h("button", { onclick: () => reverseRoute(r) }, "Reverse"),
          h("button", { onclick: () => renameRoute(r) }, "Rename"),
          h("input", { type: "color", value: r.color, title: "Colour", onchange: (e) => putRoute(r, { color: e.target.value }) }),
          h("a", { class: "button", href: `/routes#${enc(r.id)}`, title: "Positions as numbers, notes" }, "More"),
          h("button", { class: "danger", onclick: () => deleteRoute(r) }, "Delete")),
        legsTable(st.active.reverse && active ? [...r.points].reverse() : r.points, { activeLeg: nav?.leg ?? null }),
        h("p", { class: "small muted" }, "Times at the planning speed. Click a leg to see it; right-click the route on the chart to follow it from any point.")) : null));
  }
  const wpts = st.waypoints.filter((w) => !q || w.name.toLowerCase().includes(q));
  parts.push(h("h3", {}, `Waypoints (${wpts.length})`));
  if (!wpts.length) parts.push(h("p", { class: "small muted" }, st.waypoints.length ? "None matches." : "No waypoints yet: right-click the chart → Add a waypoint here."));
  const b = st.nav?.boat;
  const withRange = wpts.map((w) => ({ w, rb: b?.lat != null ? rangeBearing(b.lat, b.lon, w.lat, w.lon) : null }));
  if (b?.lat != null) withRange.sort((x, y) => x.rb.range - y.rb.range);
  for (const { w, rb } of withRange) {
    const active = isActive("waypoint", w.id);
    parts.push(h("div", { class: "rp-item rp-wpt" },
      h("div", { class: "rp-line" },
        h("span", { class: `wpt wpt-${w.symbol}`, style: { flex: "none" } }),
        h("b", { class: "rp-name", title: w.notes || "", onclick: () => { zoomTo([w]); openWptPopup(w); } }, w.name),
        active ? h("span", { class: "active-tag" }, "going to") : null,
        h("span", { class: "spacer" }),
        h("span", { class: "small mono muted" }, rb ? `${fmtNm(rb.range / M_PER_NM)} ${fmtDeg(rb.bearing)}` : ""),
        active ? h("button", { class: "icon", title: "Stop", onclick: stopNav }, "■")
          : h("button", { class: "icon", title: "Go to", disabled: !hasFix(), onclick: () => activate("waypoint", w.id) }, "▶"),
        h("button", { class: "icon", title: "Zoom to", onclick: () => zoomTo([w]) }, "⌖"))));
  }
  if (q.length >= 2) {
    parts.push(h("h3", {}, `Seamarks (${st.markHits.length}${st.markHits.length === 20 ? "+" : ""})`));
    if (!smView.areas) parts.push(h("p", { class: "small muted" }, "No seamarks downloaded: Settings → Map & charts → Download seamarks."));
    for (const m of st.markHits) {
      const rb = b?.lat != null ? rangeBearing(b.lat, b.lon, m.lat, m.lon) : null;
      parts.push(h("div", { class: "rp-item rp-wpt" },
        h("div", { class: "rp-line" },
          h("b", { class: "rp-name", title: [m.type_name, m.light?.text].filter(Boolean).join(" · "),
            onclick: () => { zoomTo([m]); openMarkPopup(m); } }, markTitle(m)),
          h("span", { class: "spacer" }),
          h("span", { class: "small mono muted" }, rb ? `${fmtNm(rb.range / M_PER_NM)} ${fmtDeg(rb.bearing)}` : ""),
          h("button", { class: "icon", title: "Go to", disabled: !hasFix(), onclick: () => goToPosition(m, markTitle(m)) }, "▶"),
          h("button", { class: "icon", title: "Zoom to", onclick: () => { zoomTo([m]); openMarkPopup(m); } }, "⌖"))));
    }
  }
  panelBody.replaceChildren(...parts);
}

// ---------- drawings (marks, lines, areas, circles) ----------
const featureLayer = L.layerGroup().addTo(map);
layerControl.addOverlay(featureLayer, "Drawings");
map.pm.addControls({
  position: "topleft", drawMarker: true, drawPolyline: true, drawPolygon: true, drawCircle: true,
  drawRectangle: false, drawCircleMarker: false, drawText: false, editMode: false, dragMode: false,
  cutPolygon: false, removalMode: false, rotateMode: false,
});
map.on("pm:create", async ({ shape, layer }) => {
  layer.remove();
  let body;
  if (shape === "Marker") { const ll = layer.getLatLng(); body = { kind: "marker", geometry: { type: "Point", coordinates: [ll.lng, ll.lat] } }; }
  else if (shape === "Line") body = { kind: "line", geometry: { type: "LineString", coordinates: layer.getLatLngs().map((ll) => [ll.lng, ll.lat]) } };
  else if (shape === "Polygon") {
    const ring = layer.getLatLngs()[0].map((ll) => [ll.lng, ll.lat]);
    body = { kind: "polygon", geometry: { type: "Polygon", coordinates: [[...ring, ring[0]]] } };
  } else if (shape === "Circle") {
    const ll = layer.getLatLng();
    body = { kind: "circle", geometry: { type: "Point", coordinates: [ll.lng, ll.lat] }, radius_m: layer.getRadius() };
  } else return;
  const name = prompt("Name (optional)", "");
  if (name === null) return;
  try { await api("/api/features", { method: "POST", body: { ...body, name: name.trim(), style: { measure: shape !== "Marker" } } }); }
  catch (e) { toast(e.message, "bad"); }
});
async function loadFeatures() {
  const list = await api("/api/features");
  featureLayer.clearLayers();
  for (const f of list.filter((x) => x.visible)) {
    const s = f.style || {};
    const style = { color: s.color, weight: s.weight, fillColor: s.fill || s.color, fillOpacity: s.fill_opacity, dashArray: s.dash ? "6 5" : null };
    const g = f.geometry;
    let layer = null;
    if (f.kind === "circle") layer = L.circle([g.coordinates[1], g.coordinates[0]], { ...style, radius: f.radius_m || 100 });
    else if (g.type === "Point") layer = L.circleMarker([g.coordinates[1], g.coordinates[0]], { ...style, radius: 6, fillOpacity: 0.9 });
    else if (g.type === "LineString") layer = L.polyline(g.coordinates.map(([x, y]) => [y, x]), style);
    else if (g.type === "Polygon") layer = L.polygon(g.coordinates.map((r) => r.map(([x, y]) => [y, x])), style);
    if (!layer) continue;
    if (f.name) layer.bindTooltip(esc(f.name));
    layer.bindPopup(() => h("div", { class: "popup-form" }, h("b", {}, f.name || f.kind),
      f.kind === "line" ? h("div", { class: "small muted" }, fmtNm(lineNm(layer.getLatLngs()))) : null,
      h("div", { class: "row tight" }, h("button", { class: "danger", onclick: async () => {
        try { await api(`/api/features/${enc(f.id)}`, { method: "DELETE" }); map.closePopup(); }
        catch (e) { toast(e.message, "bad"); }
      } }, "Delete"))));
    featureLayer.addLayer(layer);
  }
}
const lineNm = (lls) => lls.slice(1).reduce((s, ll, i) => s + rangeBearing(lls[i].lat, lls[i].lng, ll.lat, ll.lng).range, 0) / M_PER_NM;

// ---------- saved tracks ----------
const savedTracks = L.layerGroup().addTo(map);
layerControl.addOverlay(savedTracks, "Saved tracks");
async function loadSavedTracks() {
  const list = await api("/api/tracks");
  savedTracks.clearLayers();
  for (const t of list.filter((x) => x.visible)) {
    const line = L.polyline(t.points.map((p) => [p[1], p[2]]), { pane: "track", color: t.color, weight: t.weight, opacity: 0.8 });
    line.bindTooltip(esc(t.name)).bindPopup(() => h("div", { class: "popup-form" }, h("b", {}, t.name),
      h("div", { class: "small muted" }, `${t.points.length} points · ${fmtNm(lineNm(line.getLatLngs()))}`),
      h("div", { class: "row tight" }, h("button", { class: "danger", onclick: async () => {
        if (!confirm(`Delete track ${t.name}?`)) return;
        try { await api(`/api/tracks/${enc(t.id)}`, { method: "DELETE" }); map.closePopup(); }
        catch (e) { toast(e.message, "bad"); }
      } }, "Delete"))));
    savedTracks.addLayer(line);
  }
}
async function saveTrack() {
  const minutes = st.settings?.track_minutes ?? 1440;
  const name = prompt(`Save the live track of the last ${fmtDuration(minutes * 60)} as`, `Track ${new Date().toLocaleDateString()}`);
  if (name === null) return;
  try { await api("/api/tracks/from-live", { method: "POST", body: { minutes, name: name.trim() || "Track" } }); toast("Track saved."); }
  catch (e) { toast(e.message, "bad"); }
}

async function manOverboard() {
  const b = st.nav?.boat;
  if (b?.lat == null) { toast("No position: cannot mark the MOB position.", "bad"); return; }
  try {
    const time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    const w = await addWaypoint(b.lat, b.lon, { name: `MOB ${time}`, symbol: "danger" });
    await activate("waypoint", w.id);
    setFollow(true);
    toast(`MOB marked at ${fmtLatLon(b.lat, b.lon)}: navigating to it.`, "bad");
  } catch (e) { toast(e.message, "bad"); }
}

// ---------- start ----------
$("t-follow").addEventListener("click", () => setFollow(!st.follow));
$("t-ruler").addEventListener("click", () => setTool("ruler"));
$("t-wpt").addEventListener("click", () => setTool("waypoint"));
$("t-route").addEventListener("click", () => setTool("route"));
$("t-rings").addEventListener("click", () => setRings(!st.rings));
$("t-mob").addEventListener("click", manOverboard);
$("t-save-track").addEventListener("click", saveTrack);
$("t-panel").addEventListener("click", () => setPanel(!st.panel));
$("tab-inst").addEventListener("click", () => showSide("inst"));
$("tab-routes").addEventListener("click", () => showSide("routes"));
setFollow(st.follow);
setRings(st.rings);
setPanel(st.panel);
showSide(st.sideTab === "routes" ? "routes" : "inst", { open: false });
document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, textarea, select, dialog, .ctx-menu") || e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (e.key === "Escape") endTool();
  else if (e.key === "Enter" && st.tool === "route") finishRoute();
  else if (e.key === "Backspace" && st.tool === "route") { e.preventDefault(); undoDraft(); }
  else if (k === "f") setFollow(!st.follow);
  else if (k === "r") setTool("ruler");
  else if (k === "w") setTool("waypoint");
  else if (k === "n") setTool("route");
  else if (k === "p") setPanel(!st.panel);
  else if (k === "l") showSide(st.sideTab === "routes" ? "inst" : "routes");
  else if (k === "g" && st.cursor && hasFix()) goToPosition(st.cursor.wrap());
});

onInfo((info) => { st.boat = info.boat; drawBoat(); });
onLive("hello", (msg) => { applyNav(msg.nav); applyAis(msg.ais); });
onLive("nav", applyNav);
onLive("ais", applyAis);
onLive("settings", ({ doc }) => {
  if (doc === "nav") api("/api/nav/settings").then(applySettings).catch(console.error);
  else if (doc === "active") loadActive().catch(console.error);
  else if (doc === "overlays") loadOverlays().catch(console.error);
  else if (doc === "bathy") loadBathy().then(() => shore.redraw()).catch(console.error);
  else if (doc === "charts") loadCharts().catch(console.error);
  else if (doc === "seamarks") { smView.reload(); shore.reload().then(() => smView.reload()); }
});
onLive("record", ({ kind }) => {
  const load = { waypoint: loadWaypoints, route: loadRoutes, feature: loadFeatures, track: loadSavedTracks }[kind];
  load?.().catch(console.error);
});
// the distances in the waypoint list follow the boat
setInterval(() => { if (st.sideTab === "routes" && st.panel && !draft && !document.activeElement?.closest("#route-panel")) renderPanel(); }, 10000);

initPage();
(async () => {
  try {
    await applySettings(await api("/api/nav/settings"));
    await Promise.all([loadActive(), loadWaypoints(), loadRoutes(), loadFeatures(), loadSavedTracks()]);
    await Promise.all([loadCharts(), loadOverlays(), loadBathy().then(() => shore.reload()).then(() => smView.reload())]);
    // depth grids, or charted depth areas (shore.js): else the cursor asks for no depth
    grids = (await api("/api/bathy").catch(() => [])).filter((b) => b.kind !== "image").length + shore.depthAreas;
  } catch (e) { toast(e.message, "bad"); }
})();
