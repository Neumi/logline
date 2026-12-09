// The downloaded shoreline on the chart (core/shore.py, offline): land, inland water,
// piers and breakwaters, fairway outlines, sharp to a few metres, over the depth grids
// (whose ~100 m cells blur the shore) and the rough world map.
//
// Two layers:
//   "shore" (over the depth grids): the land (cut exactly at the shoreline) with inland
//     water cut out of it (the Schlei, the Kiel Canal: their depths show where a grid has
//     them), structures, the shoreline itself, fairways.
//   "shorebase" (under the depth grids, over the world map): the areas' boxes in the
//     very shallow colour (no depth data: assume shallow). It shows wherever the grids
//     have no water: off their edges, lakes, and harbours that a coarse grid takes for
//     land (grids draw no land), so neither the world map's rough land nor a made-up
//     depth shows there. On it, the charted depth areas (dredged areas, harbour basins:
//     their least depth, in the depth grids' colours, labelled from DEPTH_LABEL_ZOOM):
//     under the grids, so they fill in only where a grid has no water.
import { api } from "/static/common.js";
import { WorldTiles, depthColor, worldShapes } from "/static/basemap.js";

const L = window.L;
const MIN_ZOOM = 7; // below: the world map alone
const LAND = "#33402f"; // as the world map and the depth grids' land
const NO_DEPTH = "#f0f9a8"; // water without depth data: as very shallow (basemap.js DEPTH_STOPS[0]), the safe side
const STRUCTURE = "#8a9880";
const COAST = "#b8c7aa";
const FAIRWAY = "rgba(214, 26, 168, 0.75)";
const DEPTH_LABEL_ZOOM = 14;
const AREA_NAME_ZOOM = 13; // area names along their outline
const ARROW_ZOOM = 10; // traffic lane arrows
const CLEARANCE_ZOOM = 13; // clearance under overhead cables
// areas whose name is written along the outline (their centre symbol then shows none)
const NAMED_AREAS = new Set(["restricted_area", "military_area", "precautionary_area", "dumping_ground",
  "inshore_traffic_zone", "seaplane_landing_area", "marine_farm", "fishing_facility", "production_area",
  "anchorage", "cable_area", "pipeline_area", "separation_zone", "fairway", "dredged_area"]);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const fmtM = (v) => (Number.isInteger(v) ? String(v) : v.toFixed(1));

/** The longest straight piece of a feature's lines (zoom-0 Web Mercator): where to write
 * along it. → {lat, lon, angle (deg, screen, kept upright), length (px at zoom 0), above
 * (the text's upper side faces the area's inside: write above the line, else below)}. */
function longestEdge(parts) {
  let best = null;
  for (const line of parts) {
    for (let i = 1; i < line.length; i++) {
      const a = L.CRS.EPSG3857.latLngToPoint(L.latLng(line[i - 1][1], line[i - 1][0]), 0);
      const b = L.CRS.EPSG3857.latLngToPoint(L.latLng(line[i][1], line[i][0]), 0);
      const len = a.distanceTo(b);
      if (!best || len > best.length) best = { a, b, length: len, i, line };
    }
  }
  if (!best) return null;
  let angle = (Math.atan2(best.b.y - best.a.y, best.b.x - best.a.x) * 180) / Math.PI;
  if (angle > 90) angle -= 180;
  else if (angle < -90) angle += 180;
  const mid = best.a.add(best.b).divideBy(2);
  const p = L.CRS.EPSG3857.pointToLatLng(mid, 0);
  // which side is inside (closed outlines): a step from the middle towards the text's top
  let above = true;
  const ring = best.line;
  if (ring.length >= 4 && ring[0][0] === ring.at(-1)[0] && ring[0][1] === ring.at(-1)[1]) {
    const r = (angle * Math.PI) / 180, eps = Math.max(best.length * 0.01, 1e-7);
    const probe = L.CRS.EPSG3857.pointToLatLng(L.point(mid.x + Math.sin(r) * eps, mid.y - Math.cos(r) * eps), 0);
    above = labelInside([probe.lng, probe.lat], ring);
  }
  return { lat: p.lat, lon: p.lng, angle, length: best.length, above };
}
function labelInside(pt, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if ((yi > pt[1]) !== (yj > pt[1]) && pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}
const textMarker = (lat, lon, cls, html) => L.marker([lat, lon], {
  pane: "shorelabels", interactive: false, keyboard: false,
  icon: L.divIcon({ className: cls, iconSize: [0, 0], html }),
});
// a traffic lane's direction: an outlined arrow, rotated to its bearing
const arrowHtml = (bearing) => `<svg viewBox="-10 -14 20 28" width="26" height="36" style="transform: translate(-50%, -50%) rotate(${bearing}deg)">
  <path d="M0,-12 L7,-3 L2.5,-3 L2.5,12 L-2.5,12 L-2.5,-3 L-7,-3 Z" fill="rgba(200,30,160,.3)" stroke="#c81ea0" stroke-width="1.4" stroke-linejoin="round"/></svg>`;
// seamark lines and area outlines, as on paper charts (INT 1): magenta for areas, cables,
// traffic separation; black for tracks and leading lines. Not listed: not drawn.
const MAGENTA = "rgba(200, 30, 160, 0.85)";
const AREA = { stroke: MAGENTA, width: 1.3, dash: [8, 4] };
const LINE_STYLES = {
  restricted_area: AREA, military_area: AREA, precautionary_area: AREA, dumping_ground: AREA,
  inshore_traffic_zone: AREA, seaplane_landing_area: AREA, marine_farm: AREA, fishing_facility: AREA,
  production_area: AREA,
  anchorage: { stroke: MAGENTA, width: 1.2, dash: [4, 4] },
  cable_area: { stroke: MAGENTA, width: 1.2, dash: [8, 3, 2, 3] },
  pipeline_area: { stroke: MAGENTA, width: 1.2, dash: [8, 3, 2, 3] },
  cable_submarine: { stroke: MAGENTA, width: 1.1, dash: [3, 3] },
  pipeline_submarine: { stroke: MAGENTA, width: 1.5, dash: [10, 4] },
  cable_overhead: { stroke: "#5a6670", width: 1.2 },
  pipeline_overhead: { stroke: "#5a6670", width: 1.5 },
  fairway: { stroke: FAIRWAY, width: 1.3, dash: [7, 5] },
  dredged_area: { stroke: "#5a6670", width: 1.1, dash: [2, 3] },
  recommended_track: { stroke: "#1b1f24", width: 1.2, dash: [6, 4] },
  navigation_line: { stroke: "#1b1f24", width: 1.1 },
  ferry_route: { stroke: "#1b1f24", width: 1.1, dash: [10, 3, 2, 3] },
  separation_line: { stroke: "rgba(200, 30, 160, 0.45)", widthM: 60, width: 3, maxWidth: 14 },
  separation_boundary: { stroke: MAGENTA, width: 1.3, dash: [8, 4] },
  separation_zone: { stroke: "rgba(200, 30, 160, 0.45)", width: 2 },
  separation_roundabout: { stroke: "rgba(200, 30, 160, 0.45)", width: 2 },
  "calling-in_point": { stroke: MAGENTA, width: 1.6 },
  shoreline_construction: { stroke: STRUCTURE, widthM: 4, width: 1.3, maxWidth: 10 },
  dyke: { stroke: STRUCTURE, widthM: 8, width: 1.3, maxWidth: 14 },
  dam: { stroke: STRUCTURE, widthM: 8, width: 1.3, maxWidth: 14 },
  gate: { stroke: STRUCTURE, width: 2 },
};
/** A point to label a polygon at: its centroid if inside, else null. */
function labelPoint(ring) {
  let a = 0, x = 0, y = 0;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const f = ring[j][0] * ring[i][1] - ring[i][0] * ring[j][1];
    a += f; x += (ring[j][0] + ring[i][0]) * f; y += (ring[j][1] + ring[i][1]) * f;
  }
  if (!a) return null;
  const p = [x / (3 * a), y / (3 * a)];
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if ((yi > p[1]) !== (yj > p[1]) && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside ? p : null;
}

const boxPolygon = ([[s, w], [n, e]]) => ({ type: "Polygon", coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] });

/**
 * createShoreLayer(map, { onBase }) → { layer, reload(), redraw(), setBase(on) }
 * ``layer``: for the layer control (both panes). ``setBase(false)``: no sea boxes (when the
 * background is a tile set, which has its own sea).
 */
export function createShoreLayer(map) {
  map.createPane("shorebase").style.zIndex = 300; // over the world map (200), under depth grids (350)
  map.createPane("shore").style.zIndex = 352; // over the depth grids, under image overlays (355)
  map.getPane("shorebase").style.pointerEvents = "none";
  map.getPane("shore").style.pointerEvents = "none";
  map.createPane("shorelabels").style.zIndex = 353;
  map.getPane("shorelabels").style.pointerEvents = "none";
  const layer = L.layerGroup();
  // text and arrows on the chart, each group from its zoom on
  const groups = [
    { layer: L.layerGroup(), zoom: DEPTH_LABEL_ZOOM }, // charted depths
    { layer: L.layerGroup(), zoom: AREA_NAME_ZOOM }, // area names
    { layer: L.layerGroup(), zoom: ARROW_ZOOM }, // traffic lane arrows
    { layer: L.layerGroup(), zoom: CLEARANCE_ZOOM }, // overhead clearances
  ];
  const [depthLabels, areaNames, arrows, clearances] = groups.map((g) => g.layer);
  const cache = new Map(); // area id → {key, shore}
  let top = null, base = null, baseOn = true, seq = 0;
  let outlined = new Set(); // ids of the seamark areas whose name is on their outline
  const showLabels = () => {
    for (const g of groups) {
      const on = map.getZoom() >= g.zoom;
      if (on && !layer.hasLayer(g.layer)) layer.addLayer(g.layer);
      else if (!on && layer.hasLayer(g.layer)) layer.removeLayer(g.layer);
    }
  };
  map.on("zoomend", showLabels);

  function build(shores) {
    if (top) layer.removeLayer(top);
    if (base) layer.removeLayer(base);
    top = base = null;
    for (const g of groups) g.layer.clearLayers();
    outlined = new Set();
    if (!shores.length) return;
    const depthAreas = shores.flatMap((s) => s.depth_areas?.features ?? []); // deepest first
    const all = (key, style) => shores.map((s) => worldShapes(s[key], style));
    const shapes = [
      ...all("land", { fill: LAND }),
      ...all("water", { fill: "#000", cut: true }),
      ...all("structure_areas", { fill: STRUCTURE }),
      ...all("structures", { stroke: STRUCTURE, widthM: 6, width: 1.3, maxWidth: 14 }),
      ...all("coast", { stroke: COAST, width: 1.1 }),
      ...shores.flatMap((s) => (s.seamark_lines
        ? s.seamark_lines.features.filter((f) => LINE_STYLES[f.properties.type])
          .map((f) => worldShapes(f.geometry, LINE_STYLES[f.properties.type]))
        : [worldShapes(s.fairways, LINE_STYLES.fairway)])), // downloaded before: fairways only
    ].filter((s) => s.parts.length);
    top = new WorldTiles(shapes, { pane: "shore", minZoom: MIN_ZOOM, attribution: "© OpenStreetMap contributors" });
    layer.addLayer(top);
    const below = [
      ...(baseOn ? shores.map((s) => worldShapes(boxPolygon(s.bounds), { fill: NO_DEPTH })) : []),
      ...depthAreas.map((f) => worldShapes(f.geometry, { fill: depthColor(f.properties.depth) })),
    ].filter((s) => s.parts.length);
    if (below.length) {
      base = new WorldTiles(below, { pane: "shorebase", minZoom: MIN_ZOOM });
      layer.addLayer(base);
    }
    for (const f of depthAreas) {
      const p = labelPoint(f.geometry.coordinates[0]);
      if (!p) continue;
      const d = f.properties.depth;
      depthLabels.addLayer(textMarker(p[1], p[0], "contour-label depth-area-label",
        `<span title="${esc(f.properties.name)}">${fmtM(d)}</span>`));
    }
    for (const f of shores.flatMap((s) => s.seamark_lines?.features ?? [])) {
      const { type, name, id } = f.properties;
      if (f.properties.arrows) {
        for (const [lon, lat, b] of f.properties.arrows) arrows.addLayer(textMarker(lat, lon, "lane-arrow", arrowHtml(b)));
      }
      if (name && NAMED_AREAS.has(type)) {
        const e = longestEdge(f.geometry.coordinates);
        if (!e) continue;
        outlined.add(id);
        const text = name.length > 48 ? `${name.slice(0, 46)}…` : name;
        areaNames.addLayer(textMarker(e.lat, e.lon, "area-name",
          `<span style="transform: translate(-50%, -50%) rotate(${e.angle.toFixed(1)}deg) translate(0, ${e.above ? -70 : 70}%)" title="${esc(name)}">${esc(text)}</span>`));
      }
      if (f.properties.clearance != null) {
        const e = longestEdge(f.geometry.coordinates);
        if (e) clearances.addLayer(textMarker(e.lat, e.lon, "area-name clearance-label",
          `<span style="transform: translate(-50%, -50%) rotate(${e.angle.toFixed(1)}deg) translate(0, ${e.above ? -70 : 70}%)">clearance ${fmtM(f.properties.clearance)} m</span>`));
      }
    }
    depthAreaCount = depthAreas.length;
    showLabels();
  }
  let depthAreaCount = 0;

  let shown = [];
  async function reload() {
    const my = ++seq;
    const areas = (await api("/api/seamarks/areas").catch(() => [])).filter((a) => a.shore);
    const shores = [];
    for (const a of areas) {
      const key = a.downloaded;
      let c = cache.get(a.id);
      if (!c || c.key !== key) {
        const shore = await api(`/api/seamarks/areas/${encodeURIComponent(a.id)}/shore`).catch(() => null);
        if (!shore) continue;
        c = { key, shore };
        cache.set(a.id, c);
      }
      shores.push(c.shore);
    }
    if (my !== seq) return;
    for (const id of cache.keys()) if (!areas.some((a) => a.id === id)) cache.delete(id);
    shown = shores;
    build(shores);
  }

  return {
    layer,
    reload,
    redraw: () => build(shown),
    setBase(on) {
      if (on === baseOn) return;
      baseOn = on;
      build(shown);
    },
    get count() { return shown.length; },
    /** Charted depth areas shown (for the depth readout). */
    get depthAreas() { return depthAreaCount; },
    /** True when a seamark area's name is written along its outline (by seamark id). */
    hasOutlineName: (id) => outlined.has(id),
  };
}
