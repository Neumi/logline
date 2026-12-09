// AIS targets on the chart: a triangle per vessel turned to its heading (or course), a
// line where it will be in a few minutes, a diamond for aids to navigation; red when its
// closest point of approach is too close too soon (core/ais.py), grey when lost.
// Zoomed in, a vessel that sends its size is drawn as its hull, true to scale: AIS gives
// the distances from its GPS antenna (the position) to bow, stern, port and starboard.
import { fmt, fmtDeg, fmtLatLon, h } from "/static/common.js";

const L = window.L;
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

function destination(lat, lon, brg, nm) {
  const d = nm / 3440.065, t = (brg * Math.PI) / 180, p1 = (lat * Math.PI) / 180, l1 = (lon * Math.PI) / 180;
  const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(t));
  const l2 = l1 + Math.atan2(Math.sin(t) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
  return [(p2 * 180) / Math.PI, (l2 * 180) / Math.PI];
}

function color(t) {
  if (t.lost) return "#8b949e";
  if (t.danger) return "#f85149";
  if (t.class === "AtoN") return "#d29922";
  return t.class === "B" ? "#3fb950" : "#2fb7c4";
}

const M_PER_DEG = 111320;
const HULL_MIN_PX = 6; // shorter on screen than this: no hull, the symbol only
const HULL_ONLY_PX = 28; // longer: the hull replaces the triangle (a dot marks the antenna)

/** The hull's distances from the antenna in m, or null without a length. */
function dims(t) {
  if (!t.length || t.class === "AtoN") return null;
  let a = t.to_bow, b = t.to_stern, c = t.to_port, d = t.to_starboard;
  if (a == null || b == null) { a = b = t.length / 2; }
  if (c == null || d == null) { const beam = t.beam || Math.max(2, t.length / 6); c = d = beam / 2; }
  return { a, b, c, d };
}

/** The direction the hull points: heading, else the course when moving. */
const hullDir = (t) => t.heading ?? ((t.sog ?? 0) >= 0.5 ? t.cog : null);

/** The hull outline as [lat, lon]: square stern, pointed bow. */
function hullPoints(t, s) {
  const len = s.a + s.b, beam = s.c + s.d;
  const k = Math.min(0.25 * len, 1.5 * beam); // the bow's taper
  const ship = [[-s.c, -s.b], [s.d, -s.b], [s.d, s.a - k], [(s.d - s.c) / 2, s.a], [-s.c, s.a - k]];
  const th = (hullDir(t) * Math.PI) / 180, cos = Math.cos(th), sin = Math.sin(th);
  const mLon = M_PER_DEG * Math.cos((t.lat * Math.PI) / 180);
  return ship.map(([x, y]) => [t.lat + (-x * sin + y * cos) / M_PER_DEG, t.lon + (x * cos + y * sin) / mLon]);
}

/** The vessel's length on screen at the map's zoom, in px. */
function lengthPx(map, t, s) {
  const mPerPx = (40075016.686 * Math.cos((t.lat * Math.PI) / 180)) / 2 ** (map.getZoom() + 8);
  return (s.a + s.b) / mPerPx;
}

function dotIcon(t) {
  return L.divIcon({ className: "ais-icon" + (t.danger ? " danger" : ""), iconSize: [8, 8], iconAnchor: [4, 4],
    html: `<svg viewBox="-4 -4 8 8" width="8" height="8"><circle r="2.5" fill="#000" stroke="${color(t)}" stroke-width="1.2"/></svg>` });
}

function icon(t) {
  const c = color(t);
  if (t.class === "AtoN") {
    return L.divIcon({ className: "ais-icon", iconSize: [14, 14], iconAnchor: [7, 7],
      html: `<svg viewBox="-7 -7 14 14" width="14" height="14"><path d="M0,-6 L6,0 L0,6 L-6,0 Z" fill="${c}" stroke="#000" stroke-width="1"/></svg>` });
  }
  const moving = (t.sog ?? 0) >= 0.5;
  const dir = t.heading ?? t.cog ?? 0;
  const shape = moving || t.heading != null
    ? '<path d="M0,-9 L5,7 L0,4 L-5,7 Z"/>'
    : '<circle r="4.5"/>';
  return L.divIcon({ className: "ais-icon" + (t.danger ? " danger" : ""), iconSize: [22, 22], iconAnchor: [11, 11],
    html: `<svg viewBox="-11 -11 22 22" width="22" height="22" style="transform:rotate(${dir}deg)"><g fill="${c}" fill-opacity="${t.lost ? 0.4 : 0.85}" stroke="#000" stroke-width="1.2">${shape}</g></svg>` });
}

function popup(t) {
  const row = (k, v) => (v == null || v === "" ? null : h("tr", {}, h("td", { class: "muted" }, k), h("td", {}, v)));
  const cpa = t.cpa != null && t.tcpa != null ? (t.tcpa >= 0 ? `${t.cpa.toFixed(2)} nm in ${Math.round(t.tcpa)} min` : "passed") : null;
  return h("div", { class: "popup-form" },
    h("b", {}, t.name || `MMSI ${t.mmsi}`),
    h("table", { class: "props" }, h("tbody", {},
      row("MMSI", String(t.mmsi)),
      row("Class", t.class),
      row("Type", t.ship_type_text),
      row("Call sign", t.call_sign),
      row("Status", t.nav_status),
      row("SOG / COG", t.sog != null ? `${fmt(t.sog, 1)} kn / ${fmtDeg(t.cog)}` : null),
      row("Heading", t.heading != null ? fmtDeg(t.heading) : null),
      row("Range", t.range != null ? `${t.range.toFixed(2)} nm ${fmtDeg(t.bearing)}` : null),
      row("CPA", cpa),
      row("Size", t.length ? `${t.length} × ${t.beam ?? "?"} m` : null),
      row("Destination", t.destination),
      row("Position", fmtLatLon(t.lat, t.lon)),
      row("Seen", `${Math.round(t.age_s)} s ago${t.lost ? " (lost)" : ""}`))));
}

/** createAisLayer(map, {pane}) → { layer, update(targets, minutes) } */
export function createAisLayer(map, { pane = "markerPane" } = {}) {
  const layer = L.layerGroup();
  const shown = new Map(); // mmsi → {marker, vector}
  let minutes = 6;
  function update(targets, vectorMinutes = minutes) {
    minutes = vectorMinutes;
    const seen = new Set();
    for (const t of targets) {
      seen.add(t.mmsi);
      let s = shown.get(t.mmsi);
      if (!s) {
        s = {
          hull: L.polygon([], { pane, weight: 1.2, fillOpacity: 0.55, bubblingMouseEvents: false }).addTo(layer),
          marker: L.marker([t.lat, t.lon], { pane, keyboard: false }).addTo(layer),
          vector: L.polyline([], { pane, weight: 1.5, interactive: false }).addTo(layer),
          t,
        };
        s.hull.on("click", () => L.popup({ minWidth: 220 }).setLatLng(s.marker.getLatLng()).setContent(popup(s.t)).openOn(map));
        s.marker.bindTooltip("", { direction: "right", offset: [10, 0], className: "wpt-label" });
        s.marker.on("click", () => L.popup({ minWidth: 220 }).setLatLng(s.marker.getLatLng()).setContent(popup(s.t)).openOn(map));
        shown.set(t.mmsi, s);
      }
      s.t = t;
      s.marker.setLatLng([t.lat, t.lon]);
      draw(s);
      s.marker.setTooltipContent(esc(t.name || t.mmsi));
      const nm = t.sog != null && t.cog != null && !t.lost ? (t.sog * minutes) / 60 : 0;
      s.vector.setLatLngs(nm > 0.005 ? [[t.lat, t.lon], destination(t.lat, t.lon, t.cog, nm)] : [])
        .setStyle({ color: color(t), dashArray: t.danger ? null : "4 3" });
    }
    for (const [mmsi, s] of shown) {
      if (!seen.has(mmsi)) { for (const l of [s.marker, s.vector, s.hull]) layer.removeLayer(l); shown.delete(mmsi); }
    }
  }
  /** The hull when it is big enough on screen; the symbol unless the hull says it all. */
  function draw(s) {
    const t = s.t, d = dims(t);
    const px = d && hullDir(t) != null ? lengthPx(map, t, d) : 0;
    const c = color(t);
    s.hull.setLatLngs(px >= HULL_MIN_PX ? hullPoints(t, d) : [])
      .setStyle({ color: t.danger ? c : "#000", fillColor: c, fillOpacity: t.lost ? 0.25 : 0.6, weight: t.danger ? 2 : 1 });
    s.marker.setIcon(px >= HULL_ONLY_PX ? dotIcon(t) : icon(t));
  }
  map.on("zoomend", () => { for (const s of shown.values()) draw(s); });
  return { layer, update };
}
