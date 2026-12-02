// Chart page: the plotter. A Leaflet map centred on the boat (follow mode) with its hull
// or symbol turned to the heading, heading and COG lines, the live track; chart layers,
// seamarks, overlays and depth grids; waypoints, routes and drawings; the instruments
// and the navigation to the active waypoint in the sidebar. Everything about the boat
// comes from the server's navigation state (topic "nav", core/nav.py).
import { $, api, fmt, fmtAge, fmtDeg, fmtDuration, fmtEta, fmtLatLon, fmtNm, h, initPage, onInfo, onLive, store, toast } from "/static/common.js";
import { hullLatLon, rangeBearing } from "/static/geo.js";
import { INSTRUMENTS } from "/static/instdefs.js";
import { WORLD_MAP, initBasemap, legendsEl, loadBathy, worldMap } from "/static/basemap.js";

const L = window.L;
const M_PER_NM = 1852;
const SEAMARKS = "https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png";
const enc = encodeURIComponent;
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

const st = {
  settings: null,
  boat: null, // the boat setup (Settings → Boat)
  nav: null, // the last navigation state
  active: { kind: null, id: null },
  follow: store.get("chart.follow", "1") === "1",
  tool: null, // "ruler" | "waypoint" | "route" | "edit"
  waypoints: [],
  routes: [],
  trackTimes: [],
  lastFix: null,
  centered: false,
};

// ---------- map ----------
if (L.PM) L.PM.setOptIn(true); // drawing/editing only on layers that ask for it
const view = (() => { try { return JSON.parse(store.get("chart.view", "null")); } catch { return null; } })();
const map = L.map("map", { zoomControl: true, worldCopyJump: true, pmIgnore: false })
  .setView(view ? [view.lat, view.lon] : [54.5, 10.25], view?.z ?? 13);
map.on("moveend", () => {
  const c = map.getCenter();
  store.set("chart.view", JSON.stringify({ lat: c.lat, lon: c.lng, z: map.getZoom() }));
});
const layerControl = L.control.layers({}, {}, { position: "topright", collapsed: true }).addTo(map);
L.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);
const LegendControl = L.Control.extend({ onAdd: () => legendsEl });
new LegendControl({ position: "topright" }).addTo(map);
initBasemap(map, layerControl);
map.createPane("charts").style.zIndex = 340; // nautical charts: over the background
map.createPane("seamarks").style.zIndex = 360; // over charts and depth grids
map.createPane("track").style.zIndex = 420;
map.createPane("routes").style.zIndex = 450;
map.createPane("boat").style.zIndex = 640; // over waypoints (markers: 600)

// ---------- background, seamarks, charts, overlays ----------
let background = null, seamarks = null;
async function applySettings(s) {
  const changed = !st.settings || st.settings.tile_url !== s.tile_url || st.settings.seamarks !== s.seamarks;
  const trackChanged = st.settings?.track_minutes !== s.track_minutes;
  st.settings = s;
  if (trackChanged) loadTrack();
  if (!changed) return;
  if (background) map.removeLayer(background);
  background = null;
  if (s.tile_url === WORLD_MAP) background = await worldMap();
  else if (s.tile_url) {
    background = L.tileLayer(s.tile_url, { maxZoom: 20, maxNativeZoom: 19,
      attribution: s.tile_url.includes("openstreetmap") ? "© OpenStreetMap contributors" : "" });
  }
  background?.addTo(map);
  if (seamarks) { layerControl.removeLayer(seamarks); map.removeLayer(seamarks); seamarks = null; }
  if (s.seamarks) {
    seamarks = L.tileLayer(SEAMARKS, { pane: "seamarks", maxZoom: 20, maxNativeZoom: 18, attribution: "Seamarks © OpenSeaMap" }).addTo(map);
    layerControl.addOverlay(seamarks, "Seamarks (OpenSeaMap)");
  }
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
  if (!b || b.lat == null || b.lon == null) {
    for (const k of ["heading", "cog"]) boatLayers[k].setLatLngs([]);
    map.getContainer().classList.add("no-fix");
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
  const n = st.nav.navigation;
  boatLayers.toWpt.setLatLngs(n ? [pos, [n.to_lat, n.to_lon]] : []);
}
map.on("zoomend", drawBoat);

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

// ---------- sidebar: instruments, position, navigation ----------
const tiles = INSTRUMENTS.map((d) => {
  const value = h("div", { class: "inst-value" }, "—");
  const sub = h("div", { class: "inst-sub muted" });
  const el = h("div", { class: `inst inst-${d.id}`, title: d.title },
    h("div", { class: "inst-label" }, d.label, h("span", { class: "inst-unit" }, d.unit)), value, sub);
  return { d, el, value, sub };
});
$("instruments").replaceChildren(...tiles.map((t) => t.el));

function renderSide() {
  const n = st.nav;
  for (const t of tiles) {
    const v = t.d.value(n);
    t.value.textContent = v == null ? "—" : t.d.text(v);
    t.sub.textContent = t.d.sub ? t.d.sub(n) : "";
    t.el.classList.toggle("missing", v == null);
  }
  const shallow = n?.alarms?.some((a) => a.id === "shallow");
  tiles.find((t) => t.d.id === "depth").el.classList.toggle("alarm", !!shallow);
  const b = n?.boat;
  $("position").replaceChildren(
    h("div", {}, b?.lat != null ? fmtLatLon(b.lat, b.lon) : "no position"),
    h("div", { class: `small state-${n?.fix_state ?? "nodata"}` }, n?.fix ? `fix ${fmtAge(n.fix)} ago` : "no fix"));
  renderNavbox();
  renderAlarms();
}

function navRow(label, value, title) {
  return h("div", { class: "nav-row", title }, h("span", { class: "muted" }, label), h("b", {}, value));
}
function renderNavbox() {
  const n = st.nav?.navigation;
  const box = $("navbox");
  if (!n || !st.active.kind) {
    box.replaceChildren(h("h3", {}, "Navigation"),
      h("p", { class: "muted small" }, "Not navigating. Click a waypoint or a route on the chart to go there, or plan one with ",
        h("b", {}, "+ Route"), " or on the ", h("a", { href: "/routes" }, "Routes"), " page."));
    return;
  }
  const route = st.active.kind === "route" ? st.routes.find((r) => r.id === st.active.id) : null;
  const xte = n.xte == null ? "—" : `${fmtNm(Math.abs(n.xte))} ${n.xte > 0 ? "▶ S" : n.xte < 0 ? "◀ P" : ""}`;
  const steer = n.steer == null ? "—" : `${Math.abs(Math.round(n.steer))}° ${n.steer >= 0 ? "to stbd" : "to port"}`;
  box.replaceChildren(
    h("h3", {}, route ? `Route: ${route.name}` : "Go to waypoint"),
    h("div", { class: "nav-to" }, h("span", { class: "muted" }, "To "), h("b", {}, n.to),
      route ? h("span", { class: "muted" }, ` · leg ${n.leg}/${n.legs}`) : null),
    navRow("DTW", fmtNm(n.dtw), "Distance to the waypoint"),
    navRow("BTW", fmtDeg(n.btw), "Bearing to the waypoint (true)"),
    navRow("XTE", xte, "Cross-track error: off the planned leg, to starboard (S) or port (P)"),
    navRow("Steer", steer, "Turn this much to head for the waypoint (from COG)"),
    navRow("VMG", n.vmg == null ? "—" : `${fmt(n.vmg, 1)} kn`, "Velocity made good towards the waypoint"),
    navRow("TTG", fmtDuration(n.ttg_s), "Time to go at the current VMG"),
    navRow("ETA", fmtEta(n.eta), "Arrival at the waypoint"),
    route ? navRow("Remaining", fmtNm(n.remaining), "To the end of the route") : null,
    route ? navRow("ETA end", fmtEta(n.eta_final), "At the current speed over ground") : null,
    h("div", { class: "row" },
      route ? h("button", { title: "Back to the previous waypoint", onclick: () => nextLeg(-1), disabled: n.leg <= 1 }, "◀") : null,
      route ? h("button", { title: "Skip to the next waypoint", onclick: () => nextLeg(1), disabled: n.leg >= n.legs }, "Next ▶") : null,
      h("span", { class: "spacer" }),
      h("button", { class: "danger", onclick: stopNav }, "Stop")));
}

function renderAlarms() {
  const alarms = st.nav?.alarms || [];
  $("alarms").replaceChildren(...alarms.map((a) => h("div", { class: `alarm alarm-${a.id}` }, a.text)));
}

function applyNav(nav) {
  if (!nav || !nav.boat) return;
  st.nav = nav;
  extendTrack(nav);
  drawBoat();
  follow();
  renderSide();
}

// ---------- navigation ----------
async function loadActive() {
  st.active = await api("/api/navigate");
  renderWaypoints();
  renderRoutes();
  renderSide();
}
async function activate(kind, id, opts = {}) {
  try {
    const r = await api("/api/navigate", { method: "PUT", body: { kind, id, leg: opts.leg ?? 1, reverse: !!opts.reverse } });
    st.active = r.active;
    if (r.navigation && st.nav) st.nav.navigation = r.navigation;
    map.closePopup();
    renderWaypoints();
    renderRoutes();
    renderSide();
    drawBoat();
  } catch (e) { toast(e.message, "bad"); }
}
async function nextLeg(step) {
  try { await api(`/api/navigate/next?step=${step}`, { method: "POST" }); }
  catch (e) { toast(e.message, "bad"); }
}
function stopNav() { activate(null, null); }

// ---------- waypoints ----------
const wptLayer = L.layerGroup().addTo(map);
layerControl.addOverlay(wptLayer, "Waypoints");
const wptFields = (w) => ({ name: w.name, lat: w.lat, lon: w.lon, symbol: w.symbol, notes: w.notes });

async function loadWaypoints() {
  st.waypoints = await api("/api/waypoints");
  renderWaypoints();
}
function wptIcon(w) {
  const active = st.active.kind === "waypoint" && st.active.id === w.id;
  return L.divIcon({ className: "", iconSize: [16, 16], iconAnchor: [8, 8],
    html: `<div class="wpt wpt-${w.symbol}${active ? " active" : ""}"></div>` });
}
function renderWaypoints() {
  wptLayer.clearLayers();
  for (const w of st.waypoints) {
    const m = L.marker([w.lat, w.lon], { icon: wptIcon(w), draggable: true, title: w.name, autoPan: true })
      .bindTooltip(esc(w.name), { permanent: true, direction: "right", offset: [8, 0], className: "wpt-label" })
      .bindPopup(() => wptPopup(w), { minWidth: 220 });
    m.on("dragend", async () => {
      const ll = m.getLatLng();
      try { await api(`/api/waypoints/${enc(w.id)}`, { method: "PUT", body: { ...wptFields(w), lat: ll.lat, lon: ll.lng } }); }
      catch (e) { toast(e.message, "bad"); loadWaypoints(); }
    });
    wptLayer.addLayer(m);
  }
}
function wptPopup(w) {
  const name = h("input", { type: "text", value: w.name, maxlength: 100 });
  const symbol = h("select", {}, ["mark", "anchor", "harbour", "danger", "fuel", "diamond"].map((s) =>
    h("option", { value: s, selected: s === w.symbol }, s)));
  const from = st.nav?.boat;
  const rb = from?.lat != null ? rangeBearing(from.lat, from.lon, w.lat, w.lon) : null;
  const active = st.active.kind === "waypoint" && st.active.id === w.id;
  return h("div", { class: "popup-form" },
    h("div", { class: "row tight" }, name, symbol),
    h("div", { class: "mono small" }, fmtLatLon(w.lat, w.lon)),
    rb ? h("div", { class: "small muted" }, `${fmtNm(rb.range / M_PER_NM)} · ${fmtDeg(rb.bearing)} from the boat`) : null,
    h("div", { class: "row tight" },
      active ? h("button", { onclick: stopNav }, "Stop")
        : h("button", { class: "primary", onclick: () => activate("waypoint", w.id) }, "Go to"),
      h("button", { onclick: async () => {
        try { await api(`/api/waypoints/${enc(w.id)}`, { method: "PUT", body: { ...wptFields(w), name: name.value.trim() || w.name, symbol: symbol.value } }); map.closePopup(); }
        catch (e) { toast(e.message, "bad"); }
      } }, "Save"),
      h("button", { class: "danger", onclick: async () => {
        if (!confirm(`Delete waypoint ${w.name}?`)) return;
        try { await api(`/api/waypoints/${enc(w.id)}`, { method: "DELETE" }); map.closePopup(); }
        catch (e) { toast(e.message, "bad"); }
      } }, "Delete")));
}
function nextWaypointName(prefix = "WP") {
  const used = new Set(st.waypoints.map((w) => w.name));
  let i = st.waypoints.length + 1;
  while (used.has(`${prefix} ${i}`)) i++;
  return `${prefix} ${i}`;
}
async function addWaypoint(lat, lon, fields = {}) {
  return api("/api/waypoints", { method: "POST", body: { name: nextWaypointName(), lat, lon, ...fields } });
}

// ---------- routes ----------
const routeLayer = L.layerGroup().addTo(map);
layerControl.addOverlay(routeLayer, "Routes");
async function loadRoutes() {
  st.routes = await api("/api/routes");
  renderRoutes();
  renderNavbox();
}
function renderRoutes() {
  routeLayer.clearLayers();
  for (const r of st.routes) {
    if (st.tool === "edit" && st.editing?.id === r.id) continue;
    const active = st.active.kind === "route" && st.active.id === r.id;
    const pts = r.points.map((p) => [p.lat, p.lon]);
    const line = L.polyline(pts, { pane: "routes", color: r.color, weight: active ? 4 : 3, opacity: active ? 1 : 0.8 })
      .bindPopup(() => routePopup(r), { minWidth: 230 });
    routeLayer.addLayer(line);
    r.points.forEach((p, i) => {
      routeLayer.addLayer(L.circleMarker([p.lat, p.lon], { pane: "routes", radius: 4, color: r.color, weight: 2, fillColor: "#0d1117", fillOpacity: 1 })
        .bindTooltip(`${esc(r.name)} · ${esc(p.name)}`)
        .on("click", () => (active ? null : activate("route", r.id, { leg: Math.max(1, i) }))));
    });
  }
}
function routePopup(r) {
  const active = st.active.kind === "route" && st.active.id === r.id;
  return h("div", { class: "popup-form" },
    h("b", {}, r.name),
    h("div", { class: "small muted" }, `${r.points.length} points · ${fmtNm(r.distance)}`),
    h("div", { class: "row tight" },
      active ? h("button", { onclick: stopNav }, "Stop")
        : h("button", { class: "primary", onclick: () => activate("route", r.id) }, "Follow"),
      active ? null : h("button", { onclick: () => activate("route", r.id, { reverse: true }), title: "From the last point to the first" }, "Reversed"),
      h("button", { onclick: () => { map.closePopup(); editRoute(r); } }, "Edit"),
      h("a", { class: "button", href: `/routes#${enc(r.id)}` }, "Details")),
    h("div", { class: "small muted" }, "Click a point of the route to follow it from there."));
}

/** Route editing on the chart: drag points, add them on the line's midpoints (geoman). */
function editRoute(r) {
  endTool();
  st.tool = "edit";
  st.editing = { id: r.id, line: L.polyline(r.points.map((p) => [p.lat, p.lon]), { pane: "routes", color: r.color, weight: 3, pmIgnore: false }).addTo(map) };
  renderRoutes();
  st.editing.line.pm.enable({ allowSelfIntersection: true, snappable: false });
  hint(`Editing ${r.name}: drag points, drag a midpoint to add one, right-click a point to remove it.`,
    h("button", { class: "primary", onclick: async () => {
      const lls = st.editing.line.getLatLngs();
      const near = (p, ll) => Math.abs(p.lat - ll.lat) < 1e-9 && Math.abs(p.lon - ll.lng) < 1e-9;
      const points = lls.map((ll, i) => ({
        name: (lls.length === r.points.length ? r.points[i].name : r.points.find((p) => near(p, ll))?.name) || "",
        lat: ll.lat, lon: ll.lng,
      }));
      try {
        await api(`/api/routes/${enc(r.id)}`, { method: "PUT", body: { name: r.name, points, color: r.color, notes: r.notes } });
        toast("Route saved.");
        endTool();
      } catch (e) { toast(e.message, "bad"); }
    } }, "Save"),
    h("button", { onclick: endTool }, "Cancel"));
}

// route planning: click the points
let draft = null;
function startRoute() {
  endTool();
  st.tool = "route";
  draft = { pts: [], line: L.polyline([], { pane: "routes", color: "#ff4fd8", weight: 3, dashArray: "6 4", interactive: false }).addTo(map),
    marks: L.layerGroup().addTo(map) };
  map.doubleClickZoom.disable();
  routeHint();
}
function routeHint() {
  const d = draft.pts.length > 1
    ? draft.pts.slice(1).reduce((s, p, i) => s + rangeBearing(draft.pts[i][0], draft.pts[i][1], p[0], p[1]).range, 0) / M_PER_NM : 0;
  hint(`New route: click the points (${draft.pts.length}${d ? `, ${fmtNm(d)}` : ""}). Backspace removes the last.`,
    h("button", { class: "primary", onclick: finishRoute, disabled: draft.pts.length < 2 }, "Finish"),
    h("button", { onclick: endTool }, "Cancel"));
}
function addDraftPoint(ll) {
  draft.pts.push([ll.lat, ll.lng]);
  draft.line.setLatLngs(draft.pts);
  draft.marks.addLayer(L.circleMarker(ll, { pane: "routes", radius: 4, color: "#ff4fd8", weight: 2, fillOpacity: 1, interactive: false }));
  routeHint();
}
async function finishRoute() {
  if (!draft || draft.pts.length < 2) return;
  const name = prompt("Name of the route", `Route ${new Date().toLocaleDateString()} ${st.routes.length + 1}`);
  if (name === null) return;
  try {
    await api("/api/routes", { method: "POST", body: { name: name.trim() || "Route", points: draft.pts.map(([lat, lon]) => ({ lat, lon })) } });
    toast("Route saved: click it to follow it.");
    endTool();
  } catch (e) { toast(e.message, "bad"); }
}

// ---------- ruler ----------
let ruler = null;
function startRuler() {
  endTool();
  st.tool = "ruler";
  ruler = { a: null, b: null, line: L.polyline([], { color: "#e6edf3", weight: 2, dashArray: "4 4", interactive: false }).addTo(map) };
  ruler.line.bindTooltip("", { permanent: true, direction: "center", className: "ruler-label" });
  hint("Ruler: click the start, then the end point. Esc to stop.", h("button", { onclick: endTool }, "Done"));
}
function rulerUpdate(ll) {
  if (!ruler?.a) return;
  ruler.line.setLatLngs([ruler.a, ll]);
  const rb = rangeBearing(ruler.a.lat, ruler.a.lng, ll.lat, ll.lng);
  ruler.line.setTooltipContent(`${fmtNm(rb.range / M_PER_NM)} · ${fmtDeg(rb.bearing)}`);
  ruler.line.openTooltip(L.latLng((ruler.a.lat + ll.lat) / 2, (ruler.a.lng + ll.lng) / 2));
}

// ---------- tools ----------
function hint(text, ...buttons) {
  const el = $("tool-hint");
  el.replaceChildren(h("span", {}, text), ...buttons);
  el.hidden = false;
}
function endTool() {
  if (draft) { draft.line.remove(); draft.marks.remove(); draft = null; }
  if (ruler) { ruler.line.remove(); ruler = null; }
  if (st.editing) { st.editing.line.pm.disable(); st.editing.line.remove(); st.editing = null; }
  const wasEdit = st.tool === "edit";
  st.tool = null;
  map.doubleClickZoom.enable();
  map.getContainer().classList.remove("tool-active");
  $("tool-hint").hidden = true;
  for (const id of ["t-ruler", "t-wpt", "t-route"]) $(id).classList.remove("on");
  if (wasEdit) renderRoutes();
}
function setTool(tool) {
  if (st.tool === tool) { endTool(); return; }
  if (tool === "ruler") startRuler();
  else if (tool === "route") startRoute();
  else if (tool === "waypoint") {
    endTool();
    st.tool = "waypoint";
    hint("Click on the chart to place a waypoint.", h("button", { onclick: endTool }, "Cancel"));
  }
  map.getContainer().classList.add("tool-active");
  $({ ruler: "t-ruler", route: "t-route", waypoint: "t-wpt" }[tool]).classList.add("on");
}

map.on("click", async (e) => {
  if (st.tool === "ruler") {
    if (!ruler.a || ruler.b) { ruler.a = e.latlng; ruler.b = null; ruler.line.setLatLngs([]); }
    else { ruler.b = e.latlng; rulerUpdate(e.latlng); }
  } else if (st.tool === "waypoint") {
    try { await addWaypoint(e.latlng.lat, e.latlng.lng); } catch (err) { toast(err.message, "bad"); }
    endTool();
  } else if (st.tool === "route") addDraftPoint(e.latlng);
});
map.on("dblclick", () => { if (st.tool === "route") finishRoute(); });

// cursor readout: position, range and bearing from the boat, chart depth
let depthTimer = null, grids = 0;
map.on("mousemove", (e) => {
  if (st.tool === "ruler" && ruler && !ruler.b) rulerUpdate(e.latlng);
  const { lat, lng } = e.latlng;
  const b = st.nav?.boat;
  const rb = b?.lat != null ? rangeBearing(b.lat, b.lon, lat, lng) : null;
  const base = [fmtLatLon(lat, ((lng + 540) % 360) - 180), rb ? `${fmtNm(rb.range / M_PER_NM)} ${fmtDeg(rb.bearing)}` : null];
  $("cursor").textContent = base.filter(Boolean).join("  ·  ");
  if (!grids) return;
  clearTimeout(depthTimer);
  depthTimer = setTimeout(async () => {
    const r = await api(`/api/bathy/depth-at?lat=${lat}&lon=${((lng + 540) % 360) - 180}`).catch(() => null);
    grids = r?.grids ?? grids;
    if (r?.depth != null) $("cursor").textContent = [...base, `chart depth ${fmt(r.depth, 1)} m`].filter(Boolean).join("  ·  ");
  }, 250);
});
map.on("mouseout", () => { $("cursor").textContent = ""; });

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
$("t-mob").addEventListener("click", manOverboard);
$("t-save-track").addEventListener("click", saveTrack);
setFollow(st.follow);
document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, textarea, select")) return;
  if (e.key === "Escape") endTool();
  else if (e.key === "Enter" && st.tool === "route") finishRoute();
  else if (e.key === "Backspace" && st.tool === "route" && draft?.pts.length) {
    draft.pts.pop();
    draft.line.setLatLngs(draft.pts);
    const marks = draft.marks.getLayers();
    draft.marks.removeLayer(marks[marks.length - 1]);
    routeHint();
  } else if (e.key === "f" || e.key === "F") setFollow(!st.follow);
  else if (e.key === "r" || e.key === "R") setTool("ruler");
  else if (e.key === "w" || e.key === "W") setTool("waypoint");
});

onInfo((info) => { st.boat = info.boat; drawBoat(); });
onLive("hello", (msg) => applyNav(msg.nav));
onLive("nav", applyNav);
onLive("settings", ({ doc }) => {
  if (doc === "nav") api("/api/nav/settings").then(applySettings).catch(console.error);
  else if (doc === "active") loadActive().catch(console.error);
  else if (doc === "overlays") loadOverlays().catch(console.error);
  else if (doc === "bathy") loadBathy().catch(console.error);
  else if (doc === "charts") loadCharts().catch(console.error);
});
onLive("record", ({ kind }) => {
  const load = { waypoint: loadWaypoints, route: loadRoutes, feature: loadFeatures, track: loadSavedTracks }[kind];
  load?.().catch(console.error);
});

initPage();
(async () => {
  try {
    await applySettings(await api("/api/nav/settings"));
    await Promise.all([loadActive(), loadWaypoints(), loadRoutes(), loadFeatures(), loadSavedTracks()]);
    await Promise.all([loadCharts(), loadOverlays(), loadBathy()]);
    grids = (await api("/api/bathy").catch(() => [])).filter((b) => b.kind !== "image").length;
  } catch (e) { toast(e.message, "bad"); }
})();
