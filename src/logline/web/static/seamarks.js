// Downloaded seamarks on the chart (core/seamarks.py, offline): buoys and beacons in their
// shape and colours with topmarks, lights with a flare and, zoomed in, their sectors;
// dangers, harbours, anchorages. Each mark is an object: click for its details,
// right-click for go to / add to the route / save as waypoint (plotter.js decides).
import { api, fmtDeg, fmtLatLon, h } from "/static/common.js";

const L = window.L;
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const COLOURS = { red: "#d0312d", green: "#2e9e44", yellow: "#f2c200", black: "#151515", white: "#f4f4f4",
  orange: "#f08a24", blue: "#2f6fd6", grey: "#888", gray: "#888", brown: "#7a5230", amber: "#f0a020", violet: "#8a4fd0", magenta: "#d61aa8" };
const SECTOR_COLOURS = { white: "#f2c200", yellow: "#f2c200", red: "#e5332a", green: "#2eb84f", blue: "#2f6fd6", orange: "#f08a24" };
const MIN_ZOOM = 8; // below: nothing
const ALL_ZOOM = 11; // below: only major lights and harbours
const LABEL_ZOOM = 14; // from here: names (and lights) written beside the marks
const SECTOR_ZOOM = 12;
const DETAIL_ZOOM = 14; // below: no rocks, moorings and the like (too many)
const DETAIL_TYPES = new Set(["rock", "mooring", "obstruction", "pile", "anchor_berth", "seabed_area"]);
// small stuff: shown zoomed in only (unnamed unlit special buoys: bathing, mooring, …)
const isDetail = (m) => DETAIL_TYPES.has(m.type) || (m.type === "buoy_special_purpose" && !m.name && !m.light);

// ---------- symbols ----------
const DEFAULT_COLOURS = {
  buoy_cardinal: { north: ["black", "yellow"], south: ["yellow", "black"], east: ["black", "yellow", "black"], west: ["yellow", "black", "yellow"] },
  buoy_lateral: { port: ["red"], starboard: ["green"], preferred_channel_port: ["red", "green", "red"], preferred_channel_starboard: ["green", "red", "green"] },
};
function bodyColours(m) {
  if (m.colours.length) return m.colours;
  const kind = m.type.replace("beacon_", "buoy_");
  if (DEFAULT_COLOURS[kind]?.[m.category]) return DEFAULT_COLOURS[kind][m.category];
  if (kind === "buoy_isolated_danger") return ["black", "red", "black"];
  if (kind === "buoy_safe_water") return ["red", "white"];
  if (kind === "buoy_special_purpose") return ["yellow"];
  return ["grey"];
}
const BODIES = { // base of the mark at 0,0
  can: "M-5,-12 h10 v12 h-10 Z", cylinder: "M-5,-12 h10 v12 h-10 Z",
  conical: "M0,-15 L6,0 L-6,0 Z", cone: "M0,-15 L6,0 L-6,0 Z",
  pillar: "M-2.6,-16 L2.6,-16 L5,0 L-5,0 Z", spar: "M-1.8,-17 h3.6 v17 h-3.6 Z",
  spherical: "M-6,-6 a6,6 0 1,0 12,0 a6,6 0 1,0 -12,0 Z", barrel: "M-6,-10 Q0,-14 6,-10 L6,-2 Q0,2 -6,-2 Z",
  super_buoy: "M-7,-9 h14 v9 h-14 Z", stake: "M-1.2,-17 h2.4 v17 h-2.4 Z", tower: "M-3,-17 h6 l2,17 h-10 Z",
};
let clipId = 0;
function body(m) {
  const beacon = m.type.startsWith("beacon_");
  const shape = m.shape || (beacon ? "stake" : { buoy_cardinal: "pillar", buoy_isolated_danger: "pillar", buoy_safe_water: "spherical",
    buoy_special_purpose: "can", buoy_lateral: m.category.includes("starboard") ? "conical" : "can" }[m.type] || "pillar");
  const d = BODIES[shape] || (beacon ? BODIES.stake : BODIES.pillar);
  const cols = bodyColours(m).map((c) => COLOURS[c] || "#888");
  const id = `smc${++clipId}`;
  const top = -17;
  const n = cols.length;
  const vertical = m.pattern === "vertical" || (m.type.endsWith("safe_water") && !m.pattern);
  const bands = cols.map((c, i) => vertical
    ? `<rect x="${-7 + (14 / n) * i}" y="${top}" width="${14 / n + 0.1}" height="${-top}" fill="${c}"/>`
    : `<rect x="-7" y="${top + (-top / n) * i}" width="14" height="${-top / n + 0.1}" fill="${c}"/>`).join("");
  return `<clipPath id="${id}"><path d="${d}"/></clipPath><g clip-path="url(#${id})">${bands}</g><path d="${d}" fill="none" stroke="#000" stroke-width="0.9"/>`;
}
const up = (y, c = "#151515") => `<path d="M-3.2,${y + 4} L0,${y} L3.2,${y + 4} Z" fill="${c}"/>`;
const down = (y, c = "#151515") => `<path d="M-3.2,${y} L3.2,${y} L0,${y + 4} Z" fill="${c}"/>`;
function topmark(m) {
  const base = m.type.startsWith("beacon_") ? -17 : (m.shape === "spherical" ? -12 : -16);
  const y1 = base - 10, y2 = base - 5.5;
  const kind = m.type.replace("beacon_", "buoy_");
  if (kind === "buoy_cardinal") return { north: up(y1) + up(y2), south: down(y1) + down(y2), east: up(y1) + down(y2), west: down(y1) + up(y2) }[m.category] || "";
  if (kind === "buoy_isolated_danger") return `<circle cy="${y1 + 2}" r="1.9" fill="#151515"/><circle cy="${y2 + 2.2}" r="1.9" fill="#151515"/>`;
  if (kind === "buoy_safe_water") return `<circle cy="${y2 + 1}" r="2.3" fill="${COLOURS.red}" stroke="#000" stroke-width=".5"/>`;
  if (kind === "buoy_special_purpose") return `<path d="M-2.6,${y2 - 1} L2.6,${y2 + 4} M2.6,${y2 - 1} L-2.6,${y2 + 4}" stroke="${COLOURS.yellow}" stroke-width="1.6"/>`;
  if (kind === "buoy_lateral" && m.topmark) {
    const c = COLOURS[bodyColours(m)[0]] || "#888";
    return m.topmark.includes("cone") ? up(y2, c) : `<rect x="-2.4" y="${y2}" width="4.8" height="4" fill="${c}" stroke="#000" stroke-width=".4"/>`;
  }
  return "";
}
function flare(m) {
  const c = COLOURS[m.light?.colours?.[0]] && m.light.colours[0] !== "white" ? COLOURS[m.light.colours[0]] : COLOURS.magenta;
  return `<path d="M0,0 C3,-4 3,-10 0,-15 C-3,-10 -3,-4 0,0 Z" transform="rotate(40)" fill="${c}" fill-opacity=".85" stroke="#000" stroke-width=".5"/>`;
}
const glyph = (text, colour, size = 13) =>
  `<text y="${size * 0.36}" text-anchor="middle" font-size="${size}" font-weight="700" fill="${colour}" stroke="#fff" stroke-width="2.5" paint-order="stroke" font-family="system-ui,sans-serif">${text}</text>`;
function pointSymbol(m) {
  switch (m.type) {
    case "light_major": case "light_minor":
      return `<circle r="2.2" fill="#151515" stroke="#fff" stroke-width=".8"/>${m.type === "light_major" ? '<circle r="5" fill="none" stroke="#151515" stroke-width=".8"/>' : ""}`;
    case "light_vessel": case "light_float":
      return `<path d="M-7,-4 L7,-4 L5,1 L-5,1 Z" fill="${COLOURS.red}" stroke="#000" stroke-width=".8"/><path d="M0,-4 V-11" stroke="#000" stroke-width="1.2"/>`;
    case "harbour": return `<circle r="7.5" fill="#fff" stroke="${COLOURS.magenta}" stroke-width="1.4"/>${glyph("⚓", COLOURS.magenta, 11)}`;
    case "small_craft_facility": return `<rect x="-7" y="-7" width="14" height="14" rx="3" fill="#2f6fd6" stroke="#fff" stroke-width="1"/>${glyph("⛵", "#fff", 10)}`;
    case "anchorage": case "anchor_berth": return glyph("⚓", COLOURS.magenta, 15);
    case "mooring": return `<circle r="4" fill="#fff" stroke="#151515" stroke-width="1.2"/><circle r="1.4" fill="#151515"/>`;
    case "pilot_boarding": return `<path d="M0,-7 L7,0 L0,7 L-7,0 Z" fill="#fff" stroke="${COLOURS.magenta}" stroke-width="1.3"/>${glyph("P", COLOURS.magenta, 9)}`;
    case "calling-in_point": return `<circle r="6" fill="none" stroke="${COLOURS.magenta}" stroke-width="1.3"/><circle r="2" fill="${COLOURS.magenta}"/>`;
    case "hulk": return '<path d="M-7,-2 L7,-2 L5,3 L-5,3 Z" fill="#151515"/>';
    case "wreck": return '<path d="M-8,0 H8 M-3.5,-3.5 V3.5 M0,-5 V5 M3.5,-3.5 V3.5" stroke="#151515" stroke-width="1.6" fill="none"/>';
    case "rock": return '<path d="M-5,0 H5 M0,-5 V5 M-3.5,-3.5 L3.5,3.5 M-3.5,3.5 L3.5,-3.5" stroke="#151515" stroke-width="1.5"/>';
    case "obstruction": return '<circle r="6" fill="rgba(80,170,230,.35)" stroke="#151515" stroke-width="1" stroke-dasharray="1.5 1.5"/>';
    case "landmark": return '<circle r="5" fill="none" stroke="#151515" stroke-width="1.4"/><circle r="1.6" fill="#151515"/>';
    case "platform": case "pile": return '<rect x="-3.5" y="-3.5" width="7" height="7" fill="#151515"/>';
    case "rescue_station": return `<rect x="-6" y="-6" width="12" height="12" fill="#fff" stroke="${COLOURS.red}" stroke-width="1.4"/>${glyph("+", COLOURS.red, 13)}`;
    case "restricted_area": return `<circle r="6" fill="none" stroke="${COLOURS.magenta}" stroke-width="1.3" stroke-dasharray="3 2"/>`;
    default: return '<circle r="3" fill="#8b949e" stroke="#151515" stroke-width=".8"/>';
  }
}
const isBuoy = (m) => /^(buoy|beacon)_/.test(m.type);
// added to a mark, as on paper charts: a radar transponder (Racon) a magenta circle, a fog
// signal magenta arcs, a radar reflector a small "Ra"
function decorations(m) {
  const x = extras(m);
  return (x.racon ? `<circle cy="-7" r="10.5" fill="none" stroke="${COLOURS.magenta}" stroke-width="1.3"/>` : "")
    + (x.fog ? `<path d="M5.5,-11 a5,5 0 0,1 0,7 M8.5,-13.5 a8.5,8.5 0 0,1 0,12" fill="none" stroke="${COLOURS.magenta}" stroke-width="1.2" stroke-linecap="round"/>` : "")
    + (x.reflector ? `<text x="-9" y="-12" font-size="6" font-style="italic" fill="#151515" font-family="system-ui,sans-serif">Ra</text>` : "");
}
function icon(m) {
  if (m.type === "seabed_area") {
    return L.divIcon({ className: "seabed-label", iconSize: [0, 0], html: `<span>${esc(seabedText(m) || "")}</span>` });
  }
  const inner = (isBuoy(m) ? body(m) + topmark(m) : pointSymbol(m)) + (m.light ? flare(m) : "") + decorations(m);
  return L.divIcon({ className: "seamark-icon", iconSize: [28, 40], iconAnchor: [14, 32],
    html: `<svg viewBox="-14 -32 28 40" width="28" height="40">${isBuoy(m) ? '<path d="M-5,0 H5" stroke="#000" stroke-width="1"/>' : ""}${inner}</svg>` });
}

// ---------- details ----------
const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1).replaceAll("_", " ") : "");
export function markTitle(m) { return m.name || cap(m.type_name); }
const t = (m, k) => m.tags?.[k];
const has = (m, prefix) => Object.keys(m.tags || {}).some((k) => k === prefix || k.startsWith(`${prefix}:`));
// seabed (INT 1, J): abbreviations of the surface and its quality
const SEABED = { sand: "S", mud: "M", clay: "Cy", silt: "Si", stone: "St", stones: "St", gravel: "G", pebbles: "P",
  cobbles: "Cb", rock: "R", rocky: "R", lava: "Lv", coral: "Co", shells: "Sh", boulder: "Bo", boulders: "Bo",
  weed: "Wd", chalk: "Ck", ooze: "Oz", ground: "Gd" };
const QUALITY = { fine: "f", medium: "m", coarse: "c", broken: "bk", sticky: "sy", soft: "so", stiff: "sf", hard: "h", volcanic: "v", calcareous: "ca" };
/** "fS.M" for fine sand and mud; null if it says nothing. */
export function seabedText(m) {
  const surfaces = String(t(m, "seamark:seabed_area:surface") || "").split(";").filter(Boolean);
  if (!surfaces.length) return null;
  const quality = String(t(m, "seamark:seabed_area:quality") || "").split(";");
  return surfaces.map((s, i) => `${QUALITY[quality[i]] || ""}${SEABED[s.trim()] || s.trim()}`).join(".");
}
const metres = (v) => (v == null || v === "" ? null : `${String(v).replace(/\s*m$/, "")} m`);
const period = (a, b) => {
  const day = (v) => (v ? String(v).replace(/^--(\d\d)(\d\d)$/, "$2.$1.").replace(/^--(\d\d)$/, "month $1") : "");
  return a || b ? `${day(a)} – ${day(b)}` : null;
};
/** What else a mark says, as short texts (null: not there). */
export function extras(m) {
  const racon = has(m, "seamark:radar_transponder") || m.type === "radar_transponder";
  const rGroup = t(m, "seamark:radar_transponder:group");
  const ramark = t(m, "seamark:radar_transponder:category") === "ramark";
  const fog = has(m, "seamark:fog_signal") || m.type === "fog_signal";
  const fogText = fog ? [cap(t(m, "seamark:fog_signal:category") || "fog signal"),
    t(m, "seamark:fog_signal:group") ? `(${t(m, "seamark:fog_signal:group")})` : "",
    t(m, "seamark:fog_signal:period") ? ` ${t(m, "seamark:fog_signal:period")}s` : ""].join("") : null;
  const reflector = (t(m, "seamark:radar_reflector") && t(m, "seamark:radar_reflector") !== "no") || m.type === "radar_reflector";
  const kind = m.type;
  const closed = t(m, `seamark:${kind}:clearance_height_closed`), open = t(m, `seamark:${kind}:clearance_height_open`);
  const height = t(m, `seamark:${kind}:clearance_height`) || t(m, `seamark:${kind}:vertical_clearance_safe`) || t(m, `seamark:${kind}:vertical_clearance`);
  const clearance = closed || open
    ? [closed ? `closed ${metres(closed)}` : null, open ? `open ${metres(open)}` : null].filter(Boolean).join(", ")
    : height ? metres(height) : null;
  const notice = kind === "notice" ? [cap(t(m, "seamark:notice:category") || t(m, "seamark:notice:function") || ""),
    t(m, "seamark:notice:information"), t(m, "seamark:notice:addition")].filter(Boolean).join(" ") || null : null;
  return {
    racon: racon ? `${ramark ? "Ramark" : "Racon"}${rGroup ? ` (${rGroup})` : ""}` : null,
    fog: fogText,
    reflector: reflector ? "Radar reflector" : null,
    clearance: clearance ? `clearance ${clearance}` : null,
    notice,
    restriction: cap(t(m, `seamark:${kind}:restriction`) || ""),
    period: period(t(m, `seamark:${kind}:persta`) || t(m, "seamark:persta"), t(m, `seamark:${kind}:perend`) || t(m, "seamark:perend")),
    information: t(m, "seamark:information") || t(m, `seamark:${kind}:information`) || null,
    description: t(m, "seamark:description") || t(m, `seamark:${kind}:description`) || t(m, "description") || null,
    seabed: kind === "seabed_area" ? seabedText(m) : null,
  };
}
/** The short texts written on the chart beside a mark (not its name). */
const chartNotes = (x) => [x.notice, x.clearance, x.racon, x.fog].filter(Boolean);

/** The VHF channel of a mark ("Ch 12"), or null. */
export function markChannel(m) {
  const t = m.tags || {};
  const v = t[`seamark:${m.type}:channel`] || t["seamark:radio_station:channel"] || t["communication:vhf_channel"] || t.vhf_channel;
  return v ? `Ch ${String(v).replace(/^ch\s*/i, "").replace(/;/g, ", ")}` : null;
}
export function markPopup(m, { fromBoat, actions }) {
  const row = (k, v) => (v == null || v === "" ? null : h("tr", {}, h("td", { class: "muted" }, k), h("td", {}, v)));
  const light = m.light;
  const x = extras(m);
  return h("div", { class: "popup-form seamark-popup" },
    h("b", {}, markTitle(m)),
    h("div", { class: "small muted" }, [cap(m.type_name), m.category ? cap(m.category) : null].filter(Boolean).join(" · ")),
    h("table", { class: "props" }, h("tbody", {},
      row("Colours", m.colours.join(", ")),
      row("Shape", cap(m.shape)),
      row("Topmark", cap(m.topmark)),
      row("VHF", markChannel(m)),
      row("Notice", x.notice),
      row("Restriction", x.restriction),
      row("Period", x.period),
      row("Clearance", x.clearance?.replace(/^clearance /, "")),
      row("Seabed", x.seabed),
      row("Racon", x.racon),
      row("Fog signal", x.fog),
      row("Radar reflector", x.reflector ? "yes" : null),
      row("Light", light?.text),
      row("Height", light?.height ? `${light.height} m` : null),
      row("Range", light?.range ? `${light.range} nm` : null),
      row("Ref.", m.tags.ref || m.tags["seamark:ref"]),
      row("Position", fmtLatLon(m.lat, m.lon)),
      row("From boat", fromBoat))),
    light?.sectors?.length ? h("table", { class: "props" }, h("tbody", {},
      h("tr", {}, h("td", { class: "muted" }, "Sector"), h("td", { class: "muted" }, "Light")),
      light.sectors.map((s) => h("tr", {}, h("td", {}, `${fmtDeg(s.start)}–${fmtDeg(s.end)}`),
        h("td", {}, h("span", { class: "sector-dot", style: { background: SECTOR_COLOURS[s.colour] || "#ccc" } }), ` ${s.text || s.colour}`))))) : null,
    x.information ? h("div", { class: "small" }, x.information) : null,
    x.description && x.description !== x.information ? h("div", { class: "small" }, x.description) : null,
    h("details", { class: "small" }, h("summary", {}, "All tags"),
      h("table", { class: "props" }, h("tbody", {}, Object.entries(m.tags).map(([k, v]) => row(k.replace("seamark:", ""), v))))),
    h("div", { class: "row tight" }, actions),
    h("div", { class: "small muted" }, "© OpenStreetMap contributors · not for navigation on its own"));
}

// ---------- the layer ----------
function destination(lat, lon, brg, nm) {
  const d = nm / 3440.065, t = (brg * Math.PI) / 180, p1 = (lat * Math.PI) / 180, l1 = (lon * Math.PI) / 180;
  const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(t));
  const l2 = l1 + Math.atan2(Math.sin(t) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
  return [(p2 * 180) / Math.PI, (l2 * 180) / Math.PI];
}

/**
 * createSeamarkLayer(map, { pane, onClick(mark, e), onMenu(mark, e) })
 * → { layer, reload(), marks() (those shown), count }
 */
export function createSeamarkLayer(map, { pane = "markerPane", onClick, onMenu, hasOutlineName } = {}) {
  const layer = L.layerGroup();
  const sectors = L.layerGroup().addTo(layer);
  const shown = new Map(); // id → {marker, m, labelled}
  let timer = null, seq = 0, areas = 0, lastMore = false;

  // the name is not repeated where it is written along the area's outline (shore.js)
  const nameOf = (m) => (m.name && !(m.area && hasOutlineName?.(m.id)) ? m.name : "");
  function label(m, onChart = false) {
    const light = m.light?.text && map.getZoom() >= LABEL_ZOOM + 1 ? `<br><span class="muted">${esc(m.light.text)}</span>` : "";
    const notes = chartNotes(extras(m));
    const ch = markChannel(m);
    const name = onChart ? nameOf(m) : m.name;
    const title = [name, ch, ...notes].filter(Boolean).join(" · ") || markTitle(m);
    return `${esc(title)}${light}`;
  }
  const writes = (m) => !!(nameOf(m) || markChannel(m) || chartNotes(extras(m)).length);
  function add(m, labelled) {
    const marker = L.marker([m.lat, m.lon], { pane, icon: icon(m), keyboard: false, riseOnHover: true });
    // names, channels, clearances, notices … are written on the chart; the rest say what
    // they are on hover. Seabed letters are their own label.
    if (m.type !== "seabed_area") {
      const permanent = labelled && writes(m);
      marker.bindTooltip(label(m, permanent), { permanent, direction: "right", offset: [6, -8], className: "seamark-label" });
    }
    marker.on("click", (e) => onClick?.(m, e));
    marker.on("contextmenu", (e) => onMenu?.(m, e));
    layer.addLayer(marker);
    shown.set(m.id, { marker, m, labelled });
  }

  function drawSectors() {
    sectors.clearLayers();
    if (map.getZoom() < SECTOR_ZOOM) return;
    const mpp = (lat) => (40075016.686 * Math.cos((lat * Math.PI) / 180)) / 2 ** (map.getZoom() + 8);
    for (const { m } of shown.values()) {
      const secs = m.light?.sectors;
      if (!secs?.length) continue;
      const r = (55 * mpp(m.lat)) / 1852; // nm: a fixed size on the screen, as on a paper chart
      for (const s of secs) {
        // bearings are given from seaward: the light shines the opposite way
        let a = (s.start + 180) % 360, b = (s.end + 180) % 360;
        if (b <= a) b += 360;
        const pts = [];
        for (let x = a; x <= b + 0.01; x += Math.max(1, (b - a) / 40)) pts.push(destination(m.lat, m.lon, x, r));
        const colour = SECTOR_COLOURS[s.colour] || "#ccc";
        sectors.addLayer(L.polyline(pts, { pane, color: "#000", weight: 6, opacity: 0.5, interactive: false }));
        sectors.addLayer(L.polyline(pts, { pane, color: colour, weight: 4, opacity: 0.95, interactive: false }));
        for (const lim of [a, b]) {
          sectors.addLayer(L.polyline([[m.lat, m.lon], destination(m.lat, m.lon, lim, r * 1.7)],
            { pane, color: "#151515", weight: 1, dashArray: "4 4", opacity: 0.8, interactive: false }));
        }
      }
    }
  }

  async function reload() {
    const z = map.getZoom();
    const my = ++seq;
    if (z < MIN_ZOOM || !map.hasLayer(layer)) {
      for (const s of shown.values()) layer.removeLayer(s.marker);
      shown.clear();
      sectors.clearLayers();
      return;
    }
    const b = map.getBounds().pad(0.15);
    const wrap = (x) => ((x + 540) % 360) - 180;
    const span = b.getEast() - b.getWest();
    const west = span >= 360 ? -180 : wrap(b.getWest()), east = span >= 360 ? 180 : wrap(b.getEast());
    const q = new URLSearchParams({ south: Math.max(-90, b.getSouth()), north: Math.min(90, b.getNorth()), west, east,
      limit: 3000, major: z < ALL_ZOOM });
    const r = await api(`/api/seamarks?${q}`).catch(() => null);
    if (!r || my !== seq) return;
    areas = r.areas;
    lastMore = r.more;
    const labelled = z >= LABEL_ZOOM;
    const want = new Map(r.marks.filter((m) => z >= DETAIL_ZOOM || !isDetail(m)).map((m) => [m.id, m]));
    for (const [id, s] of shown) {
      if (!want.has(id) || s.labelled !== labelled || labelled) { layer.removeLayer(s.marker); shown.delete(id); }
    }
    for (const m of want.values()) if (!shown.has(m.id)) add(m, labelled);
    drawSectors();
  }
  const schedule = () => { clearTimeout(timer); timer = setTimeout(reload, 150); };
  map.on("moveend zoomend", schedule);
  layer.on("add", schedule);
  layer.on("remove", () => { for (const s of shown.values()) layer.removeLayer(s.marker); shown.clear(); sectors.clearLayers(); });

  return {
    layer,
    reload: schedule,
    marks: () => [...shown.values()].map((s) => s.m),
    get areas() { return areas; },
    get more() { return lastMore; },
  };
}
