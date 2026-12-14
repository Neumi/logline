// Map backgrounds and depth data on the chart: the built-in world map (Natural Earth,
// offline) and imported depth grids / image overlays with depth contours (Settings →
// Map & charts). From Bubblemaker's map, without the 3D parts.
import { api, fmt, h, toast } from "/static/common.js";

const L = window.L;
let map = null;
let layerControl = null;

// Depth scales (world map, depth grids): a column beside the layers list.
const worldLegendEl = h("div", { class: "layers-legend", hidden: true });
const bathyLegendEl = h("div", { class: "layers-legend", hidden: true });
export const legendsEl = h("div", { class: "layers-legends", hidden: true }, worldLegendEl, bathyLegendEl);
const syncLegends = () => { legendsEl.hidden = worldLegendEl.hidden && bathyLegendEl.hidden; };

/** Call once with the map and its layer control, before the other functions. */
export function initBasemap(m, control) {
  map = m;
  layerControl = control;
  map.createPane("bathy").style.zIndex = 350; // above the basemap, below tracks and marks
  map.createPane("imagery").style.zIndex = 355; // image overlays: over the depth grids
  map.on("overlayadd overlayremove", () => renderBathyLegend());
  map.on("zoomend moveend", onMove);
}

// ---------- built-in world map: a map background (Settings → Map & charts) ----------
// Natural Earth (public domain): land, lakes and borders (1:50m) over depth bands
// (1:10m, 0 … 10,000 m). Vector data drawn on a canvas, so it works without internet
// at any zoom; good for orientation, not for navigation (coastlines ± a few km).
export const WORLD_MAP = "/basemap/world.json"; // its tile_url
/** Shelf light blue → deep sea near black, one clear step per band (0 … 10,000 m). */
const WORLD_DEPTH_COLORS = {
  0: "#5fa3c9", 200: "#4b8fbd", 1000: "#3e7db0", 2000: "#336ca2", 3000: "#2a5c93", 4000: "#224d83",
  5000: "#1b3f72", 6000: "#153262", 7000: "#102752", 8000: "#0c1e44", 9000: "#091737", 10000: "#06112b",
};
const worldDepthColor = (d) => WORLD_DEPTH_COLORS[d] || "#06112b";
let worldLoad = null; // Promise of the layer group, fetched once

// Drawn as canvas tiles (L.GridLayer): a tile is drawn once and kept while in view, so
// panning costs nothing, and a tile draws only the shapes over it, simplified for its
// zoom. (As vector layers all ~430,000 points were redrawn on every move.)
const WORLD_PIECE_ZOOM = 3; // from here on: the shapes cut into small pieces, at full detail
const PIECE_POINTS = 512; // at most this many points per piece (fewer where pieces get small)
const MERC_MAX_LAT = 85.0511287798;
/** Web Mercator at zoom 0 (the world 256 px wide), as Leaflet's EPSG:3857. */
export function mercator(lon, lat, out, i) {
  const s = Math.sin(Math.max(-MERC_MAX_LAT, Math.min(MERC_MAX_LAT, lat)) * Math.PI / 180);
  out[i] = (lon + 180) / 360 * 256;
  out[i + 1] = (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 256;
}
/** GeoJSON (collection, feature or geometry) → {style, closed, parts: [{bb, rings, simple}]}
 * with rings as flat x, y arrays at zoom 0; a polygon (with its holes) is one part. */
export function worldShapes(geo, style) {
  const out = { style, closed: false, parts: [] };
  const ring = (coords) => {
    const a = new Float64Array(coords.length * 2);
    coords.forEach(([lon, lat], i) => mercator(lon, lat, a, i * 2));
    return a;
  };
  const part = (rings) => {
    const bb = [Infinity, Infinity, -Infinity, -Infinity];
    for (const r of rings) for (let i = 0; i < r.length; i += 2) {
      bb[0] = Math.min(bb[0], r[i]); bb[1] = Math.min(bb[1], r[i + 1]); bb[2] = Math.max(bb[2], r[i]); bb[3] = Math.max(bb[3], r[i + 1]);
    }
    out.parts.push({ bb, rings, simple: new Map() });
  };
  const geometry = (g) => {
    if (!g) return;
    if (g.type === "FeatureCollection") g.features.forEach((f) => geometry(f.geometry));
    else if (g.type === "Feature") geometry(g.geometry);
    else if (g.type === "GeometryCollection") g.geometries.forEach(geometry);
    else if (g.type === "Polygon") { out.closed = true; part(g.coordinates.map(ring)); }
    else if (g.type === "MultiPolygon") { out.closed = true; g.coordinates.forEach((p) => part(p.map(ring))); }
    else if (g.type === "LineString") part([ring(g.coordinates)]);
    else if (g.type === "MultiLineString") g.coordinates.forEach((l) => part([ring(l)]));
  };
  geometry(geo);
  return out;
}
/** Douglas–Peucker on a flat x, y array: the points that stay within `tol` of it. */
function simplifyFlat(a, tol) {
  const n = a.length / 2;
  if (n <= 3) return a;
  const keep = new Uint8Array(n);
  keep[0] = keep[n - 1] = 1;
  const stack = [0, n - 1], t2 = tol * tol;
  while (stack.length) {
    const j = stack.pop(), i = stack.pop();
    const ax = a[i * 2], ay = a[i * 2 + 1], dx = a[j * 2] - ax, dy = a[j * 2 + 1] - ay, len2 = dx * dx + dy * dy;
    let worst = -1, far = t2;
    for (let k = i + 1; k < j; k++) {
      const px = a[k * 2] - ax, py = a[k * 2 + 1] - ay;
      const d2 = len2 ? (px * dy - py * dx) ** 2 / len2 : px * px + py * py;
      if (d2 > far) { far = d2; worst = k; }
    }
    if (worst >= 0) { keep[worst] = 1; stack.push(i, worst, worst, j); }
  }
  const out = new Float64Array(keep.reduce((s, v) => s + v, 0) * 2);
  for (let k = 0, m = 0; k < n; k++) if (keep[k]) { out[m++] = a[k * 2]; out[m++] = a[k * 2 + 1]; }
  return out;
}
/** A ring clipped to one side of x (axis 0) or y (axis 1) = m (Sutherland–Hodgman). */
function clipHalf(r, axis, m, low) {
  const out = [];
  const n = r.length / 2;
  const inside = (i) => (low ? r[i * 2 + axis] <= m : r[i * 2 + axis] >= m);
  for (let i = 0; i < n; i++) {
    const j = (i + n - 1) % n, a = inside(i), b = inside(j);
    if (a !== b) {
      const f = (m - r[j * 2 + axis]) / (r[i * 2 + axis] - r[j * 2 + axis]);
      out.push(r[j * 2] + (r[i * 2] - r[j * 2]) * f, r[j * 2 + 1] + (r[i * 2 + 1] - r[j * 2 + 1]) * f);
    }
    if (a) out.push(r[i * 2], r[i * 2 + 1]);
  }
  return Float64Array.from(out);
}
/** A polygon (rings) cut in halves until each piece is small: [{bb, rings}]. Filled
 * even-odd, the pieces together are the polygon (holes clipped the same way). */
function cutPolygon(rings, bb, out) {
  const n = rings.reduce((k, r) => k + r.length / 2, 0);
  if (!n) return out;
  const w = bb[2] - bb[0], ht = bb[3] - bb[1];
  if (n <= PIECE_POINTS || Math.max(w, ht) < 0.25) { out.push({ bb, rings }); return out; }
  const axis = w >= ht ? 0 : 1, m = (bb[axis] + bb[axis + 2]) / 2;
  for (const low of [true, false]) {
    const half = [...bb];
    if (low) half[axis + 2] = m; else half[axis] = m;
    cutPolygon(rings.map((r) => clipHalf(r, axis, m, low)).filter((r) => r.length >= 6), half, out);
  }
  return out;
}
/** Lines (or polygon outlines) as runs of at most PIECE_POINTS points: [{bb, rings: [run]}]. */
function cutLines(rings) {
  const out = [];
  for (const r of rings) {
    for (let i = 0; i < r.length / 2 - 1; i += PIECE_POINTS - 1) {
      const run = r.subarray(i * 2, Math.min(r.length, (i + PIECE_POINTS) * 2));
      const bb = [Infinity, Infinity, -Infinity, -Infinity];
      for (let k = 0; k < run.length; k += 2) {
        bb[0] = Math.min(bb[0], run[k]); bb[1] = Math.min(bb[1], run[k + 1]); bb[2] = Math.max(bb[2], run[k]); bb[3] = Math.max(bb[3], run[k + 1]);
      }
      out.push({ bb, rings: [run] });
    }
  }
  return out;
}
/** A shape's pieces for detailed tiles (cut once, when first needed). */
function pieces(shape) {
  shape.fills ??= shape.closed && shape.style.fill ? shape.parts.flatMap((p) => cutPolygon(p.rings, p.bb, [])) : [];
  shape.lines ??= shape.style.stroke ? cutLines(shape.parts.flatMap((p) => p.rings)) : [];
  return shape;
}
/** A part's rings for a low zoom: simplified to about half a pixel (kept per zoom). */
function ringsAt(part, z, closed) {
  let r = part.simple.get(z);
  if (!r) {
    const tol = 0.5 / 2 ** z;
    r = part.rings.map((x) => simplifyFlat(x, tol)).filter((x) => x.length >= (closed ? 8 : 4));
    part.simple.set(z, r);
  }
  return r;
}
export const WorldTiles = L.GridLayer.extend({
  options: { updateWhenZooming: false, keepBuffer: 4, maxZoom: 22 },
  initialize(layers, options) { this._shapes = layers; L.setOptions(this, options); },
  createTile(c) {
    const size = this.getTileSize().x, dpr = Math.min(window.devicePixelRatio || 1, 2);
    const canvas = L.DomUtil.create("canvas", "leaflet-tile");
    canvas.width = canvas.height = size * dpr;
    const g = canvas.getContext("2d");
    const s = 2 ** c.z * size / 256, k = s * dpr; // zoom 0 → this zoom; → canvas pixels
    const x0 = c.x * size / s, y0 = c.y * size / s, pad = 2 / s;
    const bx = [x0 - pad, y0 - pad, x0 + size / s + pad, y0 + size / s + pad];
    /** A path of the pieces over this tile; false when none is. */
    const path = (list, close, rings = (p) => p.rings) => {
      g.beginPath();
      let any = false;
      for (const p of list) {
        if (p.bb[0] > bx[2] || p.bb[2] < bx[0] || p.bb[1] > bx[3] || p.bb[3] < bx[1]) continue;
        for (const r of rings(p)) {
          g.moveTo((r[0] - x0) * k, (r[1] - y0) * k);
          for (let i = 2; i < r.length; i += 2) g.lineTo((r[i] - x0) * k, (r[i + 1] - y0) * k);
          if (close) g.closePath();
          any = true;
        }
      }
      return any;
    };
    // style.cut: the shape is cut out of what was drawn before it (fill colour unused)
    const fill = (style) => {
      g.fillStyle = style.fill;
      if (style.cut) g.globalCompositeOperation = "destination-out";
      g.fill("evenodd");
      g.globalCompositeOperation = "source-over";
    };
    // metres per pixel in this tile (for widths in metres: style.widthM)
    const latC = Math.atan(Math.sinh(Math.PI * (1 - (2 * (y0 + size / s / 2)) / 256)));
    const mpp = (40075016.686 * Math.cos(latC)) / (256 * s);
    const stroke = (style) => {
      g.strokeStyle = style.stroke;
      const w = style.widthM ? Math.min(style.maxWidth ?? 60, Math.max(style.width ?? 1, style.widthM / mpp)) : style.width;
      g.lineWidth = w * dpr;
      g.setLineDash((style.dash || []).map((d) => d * dpr));
      g.stroke();
    };
    for (const shape of this._shapes) {
      const { style, closed } = shape;
      // style.clip(): boxes [x0, y0, x1, y1] at zoom 0 that the shape is drawn in only
      const clip = style.clip?.();
      if (clip) {
        const over = clip.filter((b) => !(b[0] > bx[2] || b[2] < bx[0] || b[1] > bx[3] || b[3] < bx[1]));
        if (!over.length) continue;
        g.save();
        g.beginPath();
        for (const b of over) g.rect((b[0] - x0) * k, (b[1] - y0) * k, (b[2] - b[0]) * k, (b[3] - b[1]) * k);
        g.clip();
      }
      drawShape(shape, style, closed);
      if (clip) g.restore();
    }
    return canvas;
    function drawShape(shape, style, closed) {
      if (c.z < WORLD_PIECE_ZOOM) { // whole shapes, simplified: few points
        if (!path(shape.parts, closed, (p) => ringsAt(p, c.z, closed))) return;
        if (style.fill) fill(style);
        if (style.stroke) stroke(style);
        return;
      }
      pieces(shape); // detailed: only the pieces over this tile (outlines apart: no cut edges)
      if (style.fill && path(shape.fills, true)) fill(style);
      if (style.stroke && path(shape.lines, false)) stroke(style);
    }
  },
});

export function worldMap() {
  // ?v: an earlier version told browsers to keep this file a week; raise it when the file changes
  worldLoad ??= fetch(`${WORLD_MAP}?v=3`).then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.statusText)))).then((w) => {
    map.createPane("world").style.zIndex = 200; // where tile sets go
    const layers = [ // drawn in this order; each band covers the sea deeper than its depth
      ...(w.depth || []).map((b) => worldShapes(b.shape, { fill: worldDepthColor(b.depth), stroke: "rgba(158,197,224,0.35)", width: 0.6 })),
      worldShapes(w.land, { fill: "#33402f", stroke: "#5b6b55", width: 0.6 }),
      worldShapes(w.lakes, { fill: "#16344f" }),
      worldShapes(w.borders, { stroke: "rgba(139,148,158,0.6)", width: 0.7, dash: [3, 3] }),
    ];
    const group = L.layerGroup([new WorldTiles(layers, { pane: "world", attribution: "Natural Earth" })]);
    worldLegendEl.replaceChildren(h("b", { title: "Depth bands of the world map (Natural Earth)" }, "World map depth (m)"),
      h("div", { class: "world-bands" }, [0, 200, 1000, 2000, 3000, 4000, 5000, 6000].map((d) =>
        h("span", { class: "world-band" }, h("i", { style: { background: worldDepthColor(d) } }), d.toLocaleString("en")))));
    group.on("add", () => { map.getContainer().classList.add("world-on"); worldLegendEl.hidden = false; syncLegends(); });
    group.on("remove", () => { map.getContainer().classList.remove("world-on"); worldLegendEl.hidden = true; syncLegends(); });
    return group;
  }).catch((e) => { worldLoad = null; toast(`World map: ${e.message}`, "bad"); return null; });
  return worldLoad;
}

// ---------- bathymetry (GeoTIFF grids, Settings → Map & charts) ----------

/** Depth grids stack in order of importance, each opaque over the ones below, with its
 *  contours: downloaded (Settings → Map & charts, online sources) under uploaded, coarse
 *  under fine. One pane per place in that order, inside the "bathy" pane. */
const isDownloaded = (b) => b.file.startsWith("download:");
const depthOrder = (list) => list.filter((b) => b.kind !== "image")
  .sort((a, b) => (isDownloaded(b) - isDownloaded(a)) || (b.cell_m - a.cell_m));
function depthPane(rank) {
  const name = `bathy-${rank}`;
  if (!map.getPane(name)) {
    const pane = map.createPane(name, map.getPane("bathy"));
    pane.style.zIndex = rank + 1;
    pane.style.pointerEvents = "none";
    pane.classList.add("depth-pane");
  }
  return name;
}
const bathyLayers = new Map(); // id → L.imageOverlay, or CornerImage for image overlays

// An image placed by its NW, NE and SW corners with a CSS affine transform: GeoTIFFs in UTM
// are turned against north, which L.imageOverlay (north-up bounds) cannot show.
const CornerImage = L.Layer.extend({
  initialize(url, corners, size, options) {
    this._url = url;
    this._corners = corners.map((c) => L.latLng(c[0], c[1]));
    this._size = size;
    L.setOptions(this, options);
  },
  onAdd() {
    const img = this._img = L.DomUtil.create("img", "leaflet-image-layer leaflet-zoom-animated");
    Object.assign(img.style, { transformOrigin: "0 0", width: `${this._size[0]}px`, height: `${this._size[1]}px`,
      opacity: this.options.opacity ?? 1 });
    img.alt = "";
    img.src = this._url;
    this.getPane().appendChild(img);
    this._place();
  },
  onRemove() { this._img.remove(); },
  getEvents() { return { zoom: this._place, viewreset: this._place, zoomanim: this._animate }; },
  setOpacity(o) { this.options.opacity = o; if (this._img) this._img.style.opacity = o; return this; },
  _matrix([a, b, c]) {
    const [w, h] = this._size;
    return `matrix(${(b.x - a.x) / w},${(b.y - a.y) / w},${(c.x - a.x) / h},${(c.y - a.y) / h},${a.x},${a.y})`;
  },
  _place() { this._img.style.transform = this._matrix(this._corners.map((c) => this._map.latLngToLayerPoint(c))); },
  _animate(e) {
    this._img.style.transform = this._matrix(this._corners.map((c) => this._map._latLngToNewLayerPoint(c, e.zoom, e.center)));
  },
});
let bathyList = [];
// One fixed colour scale for all depth grids and charted depth areas (core/bathy.py
// DEPTH_STOPS): [depth m, rgb], evenly between the stops, the last colour beyond.
export const DEPTH_STOPS = [[0, [240, 249, 168]], [2, [143, 224, 181]], [5, [72, 194, 210]], [10, [82, 160, 216]],
  [20, [58, 110, 192]], [50, [52, 62, 152]], [200, [42, 24, 108]]];

/** A depth's colour (m, positive down) on the fixed scale, as the depth grids draw it. */
export function depthColor(depth) {
  let rgb = DEPTH_STOPS.at(-1)[1];
  if (depth <= DEPTH_STOPS[0][0]) rgb = DEPTH_STOPS[0][1];
  else for (let i = 1; i < DEPTH_STOPS.length; i++) {
    const [d0, c0] = DEPTH_STOPS[i - 1], [d1, c1] = DEPTH_STOPS[i];
    if (depth <= d1) { rgb = c0.map((a, k) => Math.round(a + (c1[k] - a) * (depth - d0) / (d1 - d0))); break; }
  }
  return `rgb(${rgb.join(",")})`;
}

/** The scale as a bar with the stop depths under it (each step the same width). */
export function depthScaleEl() {
  const n = DEPTH_STOPS.length - 1;
  const stops = DEPTH_STOPS.map(([, c], i) => `rgb(${c.join(",")}) ${((i / n) * 100).toFixed(1)}%`).join(", ");
  return h("div", { class: "depth-scale", title: "depth colours (the same for every grid)" },
    h("i", { style: { background: `linear-gradient(90deg, ${stops})` } }),
    h("div", {}, ...DEPTH_STOPS.map(([d], i) =>
      h("span", { style: { left: `${(i / n) * 100}%` } }, i === n ? `${d} m` : String(d)))));
}

/** The bounds [[s, w], [n, e]] of the depth grids shown on the chart (not images). */
export async function loadBathy() {
  const [list, merged] = await Promise.all([
    api("/api/bathy").catch(() => []),
    api("/api/bathy/_merged").catch(() => ({ state: "off" }))]);
  mergeState = merged;
  for (const [, layer] of bathyLayers) { layerControl.removeLayer(layer); layer.remove(); }
  bathyLayers.clear();
  if (depthTiles) { layerControl.removeLayer(depthTiles); depthTiles.remove(); depthTiles = null; }
  for (const [, c] of contourLayers) { layerControl.removeLayer(c.group); c.group.remove(); }
  contourLayers.clear();
  // all depth grids shown as one (api/bathy.py, merged on the server): one image and one
  // set of contour lines, so they run on where one grid ends; the grids in it are not
  // drawn on their own (until it is built, they are)
  const inMerged = new Set(merged.state === "ready" ? merged.layers : []);
  const parts = list.filter((b) => inMerged.has(b.id));
  const shown = list.filter((b) => !inMerged.has(b.id));
  if (parts.length) shown.unshift({
    id: "_merged", kind: "depth", name: `all depth grids (${parts.length})`, file: parts.map((b) => b.file).join(", "),
    imported: merged.key, image_style: "", bounds: merged.bounds, cell_m: merged.cell_m, contour_interval: merged.interval,
    color_range: [], show_map: true, show_contours: parts.some((b) => b.show_contours),
    contour_labels: parts.some((b) => b.contour_labels),
  });
  bathyList = shown;
  // the depth colours of all grids shown: map tiles drawn by the server at every zoom
  // (core/depthtiles.py), in the lowest depth pane; without them (the demo) one image each
  const tiles = merged.tiles;
  if (tiles) {
    depthTiles = L.tileLayer(`/api/bathy/tiles/{z}/{x}/{y}.png?v=${encodeURIComponent(tiles.key)}`, {
      pane: depthPane(0), bounds: tiles.bounds, maxNativeZoom: tiles.maxzoom, maxZoom: 22, opacity: 1,
    });
    layerControl.addOverlay(depthTiles, "Bathymetry: depth grids");
    depthTiles.addTo(map);
  }
  const order = depthOrder(shown.filter((b) => b.id !== "_merged"));
  for (const b of shown) {
    const url = `/api/bathy/${encodeURIComponent(b.id)}.png?v=${encodeURIComponent(`${b.imported}-${b.image_style}`)}`;
    const image = b.kind === "image";
    const pane = image ? "imagery" : depthPane(b.id === "_merged" ? 0 : order.indexOf(b) + 1);
    const name = b.name.replace(/</g, "&lt;");
    if (image || !tiles) {
      const img = image
        ? new CornerImage(url, b.corners, b.image_size, { pane, opacity: b.opacity })
        : L.imageOverlay(url, b.bounds, { pane, opacity: 1, interactive: false });
      bathyLayers.set(b.id, img);
      layerControl.addOverlay(img, `${image ? "Image" : "Bathymetry"}: ${name}`);
      if (b.show_map) img.addTo(map);
    }
    if (image) continue;
    const c = contourLayer(b, pane);
    contourLayers.set(b.id, c);
    layerControl.addOverlay(c.group, `Contours: ${name}`);
    if (b.show_contours) c.group.addTo(map);
  }
  renderBathyLegend();
}
let mergeState = { state: "off" };
let depthTiles = null; // L.tileLayer of all depth grids shown, when the server draws tiles

function renderBathyLegend() {
  const on = (layer) => layer && map.hasLayer(layer);
  // a grid's colours are on the map as its own image, or in the depth tiles
  const coloured = (b) => on(bathyLayers.get(b.id)) || (on(depthTiles) && b.show_map);
  const shown = bathyList.filter((b) => b.kind !== "image"
    && (coloured(b) || on(contourLayers.get(b.id)?.group)));
  bathyLegendEl.hidden = !shown.length;
  syncLegends();
  const anyMap = shown.some(coloured);
  const note = { building: "joining the contour lines of the grids …", failed: `could not join the contour lines: ${mergeState.error}` }[mergeState.state];
  bathyLegendEl.replaceChildren(h("b", {}, "Depth grids"), anyMap ? depthScaleEl() : null, ...shown.map((b) => {
    const interval = contourLayers.get(b.id)?.fc?.interval;
    return h("div", { class: "layers-legend-item", title: `${b.file} · ${fmt(b.cell_m, 1)} m cells` }, b.name,
      on(contourLayers.get(b.id)?.group) && interval
        ? h("div", { class: "muted" }, `contours every ${contourText(interval)} m depth`) : null);
  }), note ? h("div", { class: "muted" }, note) : null);
}

// Depth contours: lines from the server (built from the GeoTIFF), labels placed on the
// client along the lines, so they follow zoom and stay upright; in their grid's pane.
const contourLayers = new Map(); // id → {group, fc, ...}, see contourLayer()
const contourCache = new Map(); // id → {key, fc}: survives settings reloads
const LABEL_SPACING_PX = 320; // along a line
const LABEL_GAP_PX = 70; // between any two labels
const MAX_LABELS = 250;
const contourText = (d) => (Number.isInteger(d) ? String(d) : d.toFixed(Math.abs(d) < 10 ? 2 : 1).replace(/0+$/, ""));

/** The layer's contour lines (GeoJSON), fetched once per import and interval. */
async function contoursOf(b) {
  const key = `${b.imported}|${b.contour_interval}|${b.color_range}`;
  const cached = contourCache.get(b.id);
  if (cached?.key === key) return cached.fc;
  const fc = await api(`/api/bathy/${encodeURIComponent(b.id)}/contours`).catch((e) => { console.error(e); return null; });
  if (fc) contourCache.set(b.id, { key, fc });
  return fc;
}

// Contour lines on a canvas (one per depth pane, so a finer grid still covers them):
// thousands of lines as SVG made every move slow.
const paneRenderers = new Map();
const paneRenderer = (pane) => {
  if (!paneRenderers.has(pane)) paneRenderers.set(pane, L.canvas({ pane, padding: 0.2 }));
  return paneRenderers.get(pane);
};
/** A grid this small on screen (px) gets no contour lines: unreadable, and costly. */
const MIN_CONTOUR_PX = 160;
function contoursFit(c) {
  const [[s, w], [n, e]] = c.layer.bounds;
  const a = map.latLngToContainerPoint([s, w]), b = map.latLngToContainerPoint([n, e]);
  return Math.max(Math.abs(b.x - a.x), Math.abs(b.y - a.y)) >= MIN_CONTOUR_PX;
}
function fitContours(c) {
  if (!c.lines) return;
  const fits = contoursFit(c), shown = c.group.hasLayer(c.lines);
  if (fits && !shown) c.group.addLayer(c.lines);
  else if (!fits && shown) c.group.removeLayer(c.lines);
}

function contourLayer(b, pane) {
  const c = { layer: b, pane, group: L.layerGroup(), lines: null, labels: L.layerGroup(), fc: null };
  c.group.addLayer(c.labels);
  c.group.on("add", async () => {
    if (!c.fc) {
      const fc = await contoursOf(b);
      if (!fc) return;
      c.fc = fc;
      c.lines = L.geoJSON(c.fc, {
        pane: c.pane, renderer: paneRenderer(c.pane), interactive: false,
        style: (f) => ({ color: "#0b0e14", weight: f.properties.index ? 1.4 : 0.7, opacity: f.properties.index ? 0.75 : 0.5 }),
      });
      fitContours(c);
      renderBathyLegend();
    }
    fitContours(c);
    placeContourLabels(c);
  });
  return c;
}

/** Depth labels along the lines in view: every LABEL_SPACING_PX of line, rotated with
 * it, never closer than LABEL_GAP_PX to another. Index lines first, the others where
 * there is still room (zoomed in, often no index line crosses the view). */
function placeContourLabels(c) {
  c.labels.clearLayers();
  if (!c.fc || !c.layer.contour_labels || !map.hasLayer(c.group) || !c.lines || !c.group.hasLayer(c.lines)) return;
  const view = map.getBounds();
  const inView = (f) => {
    f.bb ??= f.geometry.coordinates.reduce((bb, [lon, lat]) => [Math.min(bb[0], lat), Math.min(bb[1], lon), Math.max(bb[2], lat), Math.max(bb[3], lon)],
      [Infinity, Infinity, -Infinity, -Infinity]);
    return f.bb[0] <= view.getNorth() && f.bb[2] >= view.getSouth() && f.bb[1] <= view.getEast() && f.bb[3] >= view.getWest();
  };
  const labelled = c.fc.features.filter(inView).sort((a, b) => b.properties.index - a.properties.index);
  const size = map.getSize();
  const placed = [];
  for (const f of labelled) {
    const pts = f.geometry.coordinates.map(([lon, lat]) => map.latLngToContainerPoint([lat, lon]));
    let along = 0, next = LABEL_SPACING_PX / 2;
    for (let i = 1; i < pts.length && placed.length < MAX_LABELS; i++) {
      const seg = pts[i].distanceTo(pts[i - 1]);
      while (seg > 0 && along + seg >= next) {
        const p = pts[i - 1].add(pts[i].subtract(pts[i - 1]).multiplyBy((next - along) / seg));
        next += LABEL_SPACING_PX;
        if (p.x < 20 || p.y < 20 || p.x > size.x - 20 || p.y > size.y - 20) continue;
        if (placed.some((q) => q.distanceTo(p) < LABEL_GAP_PX)) continue;
        placed.push(p);
        let angle = Math.atan2(pts[i].y - pts[i - 1].y, pts[i].x - pts[i - 1].x) * 180 / Math.PI;
        if (angle > 90) angle -= 180; else if (angle < -90) angle += 180; // keep text upright
        c.labels.addLayer(L.marker(map.containerPointToLatLng(p), {
          pane: c.pane, interactive: false, keyboard: false,
          icon: L.divIcon({ className: "contour-label", iconSize: [0, 0],
            html: `<span style="transform: translate(-50%, -50%) rotate(${angle.toFixed(1)}deg)">${contourText(f.properties.depth)}</span>` }),
        }));
      }
      along += seg;
    }
  }
}
function onMove() {
  for (const c of contourLayers.values()) {
    if (map.hasLayer(c.group)) fitContours(c);
    placeContourLabels(c);
  }
}
