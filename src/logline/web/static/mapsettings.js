// Settings → Map & charts: chart display settings, nautical charts, GeoJSON/shapefile
// overlays, bathymetry grids (GeoTIFF), depth downloads and offline XYZ tile sets.
import { $, api, fmt, h, initPage, onLive, toast } from "/static/common.js";
import { initDepthDownload } from "/static/depthdl.js";

const st = { settings: null };
const enc = encodeURIComponent;

// ---------- chart display (NavSettings) ----------
const NAV_FIELDS = [["ns-track", "track_minutes"], ["ns-cogline", "heading_line_minutes"], ["ns-arrival", "arrival_radius_nm"],
  ["ns-shallow", "shallow_alarm_m"], ["ns-maxage", "max_age_s"]];

function fillNav(settings) {
  st.settings = settings;
  $("ns-seamarks").checked = settings.seamarks;
  for (const [id, key] of NAV_FIELDS) $(id).value = settings[key];
}

async function saveNav() {
  const body = { ...st.settings, seamarks: $("ns-seamarks").checked };
  for (const [id, key] of NAV_FIELDS) body[key] = Number($(id).value);
  try { fillNav(await api("/api/nav/settings", { method: "PUT", body })); toast("Chart settings saved."); }
  catch (e) { toast(e.message, "bad"); }
}

// ---------- nautical charts ----------
const STATUS = { ready: "ok", unsupported: "warn", error: "bad" };
function renderCharts({ dir, charts }) {
  $("charts-dir").textContent = `${dir}/`;
  $("charts").replaceChildren(...(charts.length ? charts.map((c) => h("tr", {},
    h("td", { title: c.path }, c.name),
    h("td", { class: "muted" }, c.format),
    h("td", { class: "muted" }, c.status === "ready" ? `${c.minzoom}–${c.maxzoom}` : ""),
    h("td", {}, h("span", { class: `badge ${STATUS[c.status]}`, title: c.message }, c.status),
      c.message ? h("span", { class: "muted" }, ` ${c.message}`) : null)))
    : [h("tr", {}, h("td", { colspan: 4, class: "muted" }, "No chart files found."))]));
}
async function loadCharts() { renderCharts(await api("/api/charts")); }
async function rescanCharts() {
  try { await api("/api/charts/rescan", { method: "POST" }); await loadCharts(); toast("Charts folder read again."); }
  catch (e) { toast(e.message, "bad"); }
}

// ---------- overlays ----------
async function loadOverlays() {
  const overlays = await api("/api/overlays");
  $("overlays").replaceChildren(...(overlays.length ? overlays.map((o) => {
    const show = h("input", { type: "checkbox", checked: o.show });
    const color = h("input", { type: "color", value: o.color });
    const save = (patch) => api(`/api/overlays/${enc(o.id)}`, { method: "PUT", body: { ...o, ...patch } })
      .then(loadOverlays).catch((e) => toast(e.message, "bad"));
    show.addEventListener("change", () => save({ show: show.checked }));
    color.addEventListener("change", () => save({ color: color.value }));
    return h("tr", {},
      h("td", {}, color),
      h("td", {}, h("a", { href: `/api/overlays/${enc(o.id)}.geojson`, title: "Download" }, o.name)),
      h("td", { class: "num" }, String(o.features)),
      h("td", {}, show),
      h("td", {}, h("button", { class: "danger", onclick: async () => {
        if (!confirm(`Delete overlay "${o.name}"?`)) return;
        try { await api(`/api/overlays/${enc(o.id)}`, { method: "DELETE" }); loadOverlays(); } catch (e) { toast(e.message, "bad"); }
      } }, "Delete")));
  }) : [h("tr", {}, h("td", { colspan: 5, class: "muted" }, "No overlays yet."))]));
}

const slug = (s) => s.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "overlay";

$("ov-file").addEventListener("change", () => {
  const files = [...$("ov-file").files];
  const main = files.find((f) => /\.(shp|zip)$/i.test(f.name)) || files[0];
  if (main && !$("ov-name").value) $("ov-name").value = main.name.replace(/\.(geo)?json$|\.shp$|\.zip$/i, "");
});
/** File → base64 (without the data: prefix). */
const base64 = (file) => new Promise((resolve, reject) => {
  const r = new FileReader();
  r.onload = () => resolve(String(r.result).split(",", 2)[1] || "");
  r.onerror = () => reject(r.error);
  r.readAsDataURL(file);
});
$("ov-upload").addEventListener("click", async () => {
  $("ov-errors").textContent = "";
  const files = [...$("ov-file").files];
  const name = $("ov-name").value.trim();
  if (!files.length || !name) { $("ov-errors").textContent = "Choose a GeoJSON file or a shapefile's files and give it a name."; return; }
  const overlay = { id: slug(name), name, color: $("ov-color").value, show: true };
  const shapefile = files.some((f) => /\.(shp|shx|dbf|prj|cpg|sbn|sbx|zip)$/i.test(f.name));
  try {
    let saved;
    if (shapefile) {
      if (files.reduce((n, f) => n + f.size, 0) > 60 * 1024 * 1024) { $("ov-errors").textContent = "Files too large (max 60 MB)."; return; }
      if (!files.some((f) => /\.(shp|zip)$/i.test(f.name))) { $("ov-errors").textContent = "The .shp file is missing — select all of the shapefile's files at once."; return; }
      const parts = Object.fromEntries(await Promise.all(files.map(async (f) => [f.name, await base64(f)])));
      saved = await api("/api/overlays/shapefile", { method: "POST", body: { overlay, files: parts } });
      if (!files.some((f) => /\.(prj|zip)$/i.test(f.name))) toast("No .prj file: taken as WGS 84 longitude/latitude.");
    } else {
      const file = files[0];
      if (file.size > 20 * 1024 * 1024) { $("ov-errors").textContent = "File too large (max 20 MB)."; return; }
      let geojson;
      try { geojson = JSON.parse(await file.text()); } catch { $("ov-errors").textContent = "Not a JSON file."; return; }
      saved = await api("/api/overlays", { method: "POST", body: { overlay, geojson } });
    }
    toast(`${saved.name}: ${saved.features} features — shown on the Navigation map.`);
    $("ov-file").value = ""; $("ov-name").value = "";
    loadOverlays();
  } catch (e) { $("ov-errors").textContent = e.message; }
});

// ---------- from QGIS: tiles ----------
// ---------- from QGIS: bathymetry (GeoTIFF) ----------
const depthDownload = initDepthDownload({ imported: () => loadBathy() });
async function loadBathy() {
  const layers = await api("/api/bathy");
  depthDownload.layers(layers);
  $("bathy").replaceChildren(...(layers.length ? layers.map(bathyCard) : [h("p", { class: "muted" }, "No bathymetry or image overlays imported yet.")]));
}

function bathyCard(b) {
  const save = (patch) => api(`/api/bathy/${enc(b.id)}`, { method: "PUT", body: { ...b, ...patch } })
    .then(loadBathy).catch((e) => toast(e.message, "bad"));
  const check = (key, label) => h("label", {}, h("input", { type: "checkbox", checked: b[key],
    onchange: (e) => save({ [key]: e.target.checked }) }), ` ${label}`);
  const opacity = h("input", { type: "range", min: 0.1, max: 1, step: 0.05, value: b.opacity,
    onchange: (e) => save({ opacity: Number(e.target.value) }) });
  const [[s, w], [n, e]] = b.bounds;
  const remove = h("button", { class: "danger", onclick: async () => {
    if (!confirm(`Delete "${b.name}"? (The original file is kept on the server.)`)) return;
    try { await api(`/api/bathy/${enc(b.id)}`, { method: "DELETE" }); loadBathy(); } catch (err) { toast(err.message, "bad"); }
  } }, "Delete");
  if (b.kind === "image") {
    const reduced = b.image_size[0] < b.width;
    return h("div", { class: "bathy-card" },
      h("img", { src: `/api/bathy/${enc(b.id)}.png?v=${enc(b.imported)}`, alt: "", class: "bathy-thumb" }),
      h("div", {},
        h("b", {}, b.name), h("span", { class: "muted" }, ` · ${b.file} · image overlay`),
        h("div", { class: "mono small" },
          `${b.image_kind} · ${b.width}×${b.height} · ${fmt(b.cell_m, 2)} m pixels`,
          reduced ? ` · shown as ${b.image_size[0]}×${b.image_size[1]} (${fmt(b.cell_m * b.width / b.image_size[0], 2)} m)` : "",
          ` · ${Math.round(b.coverage * 100)} % filled`),
        h("div", { class: "mono small muted" }, `${b.crs} · ${fmt(s, 5)}…${fmt(n, 5)}°, ${fmt(w, 5)}…${fmt(e, 5)}°`),
        h("div", { class: "row" }, check("show_map", "on the map"), h("label", {}, "opacity ", opacity), remove)));
  }
  const [lo, hi] = b.color_range.length ? b.color_range : [b.depth_min, b.depth_max];
  return h("div", { class: "bathy-card" },
    h("img", { src: `/api/bathy/${enc(b.id)}.png?v=${enc(`${b.imported}-${b.image_style}`)}`, alt: "", class: "bathy-thumb" }),
    h("div", {},
      h("b", {}, b.name), h("span", { class: "muted" }, ` · ${b.file}`),
      h("div", { class: "mono small" },
        `depth ${fmt(b.depth_min, 1)}–${fmt(b.depth_max, 1)} m · ${fmt(b.cell_m, 1)} m cells · `,
        `${b.width}×${b.height} · ${Math.round(b.coverage * 100)} % filled`),
      h("div", { class: "mono small muted" }, `${b.crs} · ${fmt(s, 5)}…${fmt(n, 5)}°, ${fmt(w, 5)}…${fmt(e, 5)}°`,
        b.values === "depth" ? " · values read as depth (positive down)" : ""),
      h("div", { class: "bathy-ramp", title: "map colours" },
        h("span", {}, `${fmt(lo, 0)} m`), h("i"), h("span", {}, `${fmt(hi, 0)} m`)),
      h("div", { class: "row" }, check("show_map", "on the map"), check("show_3d", "as 3D seafloor"), check("contours_3d", "with contours"),
        h("span", { class: "muted small", title: "Depth grids are opaque. Uploaded ones lie over downloaded ones, finer over coarser." },
          b.file.startsWith("download:") ? "downloaded: under uploaded grids" : "uploaded: over downloaded grids")),
      h("div", { class: "row" }, check("show_contours", "depth contours"), check("contour_labels", "with labels"),
        h("label", { title: "metres between lines; empty = automatic (about 15 lines over the colour range)" }, "every ",
          h("input", { type: "number", min: 0, step: "any", value: b.contour_interval || "", placeholder: "auto",
            style: { width: "5rem" },
            onchange: (e) => save({ contour_interval: Number(e.target.value) || 0 }) }), " m"),
        remove)));
}

$("bt-file").addEventListener("change", () => {
  const f = $("bt-file").files[0];
  if (f && !$("bt-name").value.trim()) $("bt-name").value = f.name.replace(/\.tiff?$/i, "").replace(/[_]+/g, " ");
});
$("bt-upload").addEventListener("click", async () => {
  $("bt-errors").textContent = "";
  const f = $("bt-file").files[0];
  const name = $("bt-name").value.trim();
  if (!f) { $("bt-errors").textContent = "Choose a GeoTIFF file first."; return; }
  if (!name) { $("bt-errors").textContent = "Give it a name."; return; }
  $("bt-upload").disabled = true;
  $("bt-busy").textContent = "importing…";
  try {
    const b = await api(`/api/bathy?name=${enc(name)}&file=${enc(f.name)}&kind=${enc($("bt-kind").value)}`, { method: "POST", body: f });
    toast(b.kind === "image" ? `${b.name} imported as image overlay (${b.image_kind}).`
      : `${b.name} imported: ${fmt(b.depth_min, 0)}–${fmt(b.depth_max, 0)} m.`);
    $("bt-file").value = ""; $("bt-name").value = "";
    loadBathy();
  } catch (e) { $("bt-errors").textContent = e.message; }
  finally { $("bt-upload").disabled = false; $("bt-busy").textContent = ""; }
});

const WORLD_MAP = "/basemap/world.json"; // plotter.js: land and depth bands, drawn in the browser

async function loadTiles() {
  const [{ dir, sets: tiles }, settings] = await Promise.all([api("/api/gis/tiles"), api("/api/nav/settings")]);
  st.settings = settings;
  const lost = settings.tile_url.startsWith("/tiles/") && !tiles.some((t) => t.url === settings.tile_url);
  $("tile-url").textContent = (settings.tile_url || "(none)")
    + (lost ? " — not a tile set in the folder any more; choose one below" : "");
  $("tiles-dir").textContent = `${dir}/`;
  // the row in use can be switched off again: "No background" is a choice like the others
  const choice = (name, zooms, urlText, url, inUse) => h("tr", {},
    h("td", {}, name), h("td", { class: "muted" }, zooms), h("td", { class: "mono" }, urlText),
    h("td", {}, inUse
      ? h("span", { class: "row tight" }, h("span", { class: "badge ok" }, "in use"),
        url ? h("button", { title: "Show no map background", onclick: () => useTiles("") }, "Switch off") : null)
      : h("button", { onclick: () => useTiles(url) }, url ? "Use as map background" : "Use no background")));
  const osm = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
  $("tiles").replaceChildren(
    ...(tiles.length ? tiles.map((t) => choice(t.name, `${t.zooms[0]}–${t.zooms[1]}`, t.url, t.url, settings.tile_url === t.url))
      : [h("tr", {}, h("td", { colspan: 4, class: "muted" }, "No tile sets in the tiles folder yet."))]),
    choice("World map with depths (built in, offline)", "all", "Natural Earth", WORLD_MAP, settings.tile_url === WORLD_MAP),
    choice("OpenStreetMap (online)", "0–19", "tile.openstreetmap.org", osm, settings.tile_url.includes("openstreetmap")),
    choice("No background", "", "—", "", !settings.tile_url));
}

async function useTiles(url) {
  try {
    await api("/api/nav/settings", { method: "PUT", body: { ...st.settings, tile_url: url } });
    toast("Map background changed.");
    loadTiles();
  } catch (e) { toast(e.message, "bad"); }
}

// ---------- start ----------
$("ns-save").addEventListener("click", saveNav);
$("charts-rescan").addEventListener("click", rescanCharts);
onLive("settings", ({ doc }) => { if (doc === "overlays") loadOverlays(); if (doc === "nav") { loadTiles(); api("/api/nav/settings").then(fillNav); } if (doc === "bathy") loadBathy(); if (doc === "charts") loadCharts(); });

initPage();
Promise.all([api("/api/nav/settings").then(fillNav), loadCharts(), loadOverlays(), loadBathy(), loadTiles()]).catch((e) => toast(e.message, "bad"));
