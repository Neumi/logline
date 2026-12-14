// Settings → Map & GIS: depth grids for an area from open online sources (EMODnet, GMRT,
// NOAA ETOPO; core/depthdownload.py). The area is drawn on a small map or typed; the server
// downloads and imports it (api/bathy.py), this page follows the progress.
import { $, api, fmt, h, toast } from "/static/common.js";

const L = window.L;
const M_PER_DEG_LAT = 110_574, M_PER_DEG_LON = 111_320; // as core/depthdownload.py
const EMODNET_STEP = 1 / 960; // degrees: its cells are square in degrees, not metres
const POLL_MS = 1500;

export function initDepthDownload({ imported, changed }) {
  const st = { sources: [], maxCells: 256_000_000, pieceCells: 16_000_000, layers: [], jobs: [], timer: null, drawing: false, start: null };
  const fields = { n: $("dl-n"), s: $("dl-s"), w: $("dl-w"), e: $("dl-e") };

  // ---------- map: land of the built-in world map, the area, coverage, imported grids ----------
  const map = L.map("dl-map", { worldCopyJump: false, attributionControl: true }).setView([50, 0], 2);
  L.control.scale({ imperial: false }).addTo(map);
  fetch("/basemap/world.json?v=3").then((r) => (r.ok ? r.json() : null)).then((w) => {
    if (!w) return;
    const renderer = L.canvas({ padding: 0.5 });
    L.geoJSON(w.land, { renderer, interactive: false, attribution: "Natural Earth", color: "#5b6b55", weight: 0.6, fillColor: "#33402f", fillOpacity: 1 }).addTo(map);
  }).catch(() => {});
  const coverage = L.rectangle([[0, 0], [0, 0]], { color: "#6ea8fe", weight: 1, dashArray: "4 4", fill: false, interactive: false });
  const existing = L.layerGroup().addTo(map);
  const area = L.rectangle([[0, 0], [0, 0]], { color: "#ffd33d", weight: 2, fillOpacity: 0.12, interactive: false });

  // ---------- drawing a box ----------
  $("dl-draw").addEventListener("click", () => setDrawing(!st.drawing));
  function setDrawing(on) {
    st.drawing = on;
    $("dl-draw").classList.toggle("active", on);
    map.getContainer().classList.toggle("drawing", on);
    if (on) map.dragging.disable(); else map.dragging.enable();
  }
  map.on("mousedown", (ev) => { if (st.drawing) st.start = ev.latlng; });
  map.on("mousemove", (ev) => { if (st.drawing && st.start) setArea(L.latLngBounds(st.start, ev.latlng), false); });
  map.on("mouseup", (ev) => {
    if (!st.drawing || !st.start) return;
    const b = L.latLngBounds(st.start, ev.latlng);
    st.start = null;
    setDrawing(false);
    if (b.getNorth() - b.getSouth() > 1e-4 && b.getEast() - b.getWest() > 1e-4) setArea(b, true);
  });

  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const round = (v) => Math.round(v * 1e4) / 1e4;
  function setArea(b, done) {
    fields.n.value = round(clamp(b.getNorth(), -90, 90));
    fields.s.value = round(clamp(b.getSouth(), -90, 90));
    fields.w.value = round(clamp(b.getWest(), -180, 180));
    fields.e.value = round(clamp(b.getEast(), -180, 180));
    update(done);
  }
  for (const f of Object.values(fields)) f.addEventListener("change", () => update(true));

  const box = () => {
    const [n, s, w, e] = [fields.n, fields.s, fields.w, fields.e].map((f) => Number.parseFloat(f.value));
    return [n, s, w, e].every(Number.isFinite) ? { n, s, w, e } : null;
  };
  const source = () => st.sources.find((x) => x.id === $("dl-source").value);
  /** Columns and rows at a cell size, as the server counts them. */
  function size(b, cell) {
    const src = source();
    if (src?.id === "emodnet") {
      const step = EMODNET_STEP * cell / src.native_m;
      return [Math.max(1, Math.round((b.e - b.w) / step)), Math.max(1, Math.round((b.n - b.s) / step))];
    }
    const mid = ((b.s + b.n) / 2) * Math.PI / 180;
    return [Math.max(1, Math.ceil((b.e - b.w) * M_PER_DEG_LON * Math.max(Math.cos(mid), 0.01) / cell)),
      Math.max(1, Math.ceil((b.n - b.s) * M_PER_DEG_LAT / cell))];
  }

  // ---------- source, cell size, estimate ----------
  $("dl-source").addEventListener("change", () => { fillCells(); update(false); });
  $("dl-cell").addEventListener("change", () => update(false, true));

  function fillCells() {
    const src = source();
    if (!src) return;
    const steps = [1, 2, 4, 8, 16, 32, 64].map((k) => src.native_m * k);
    $("dl-cell").replaceChildren(...steps.map((m, i) =>
      h("option", { value: m }, `${m >= 1000 ? `${fmt(m / 1000, 1)} km` : `${Math.round(m)} m`}${i === 0 ? " (finest)" : ""}`)));
    $("dl-source-help").replaceChildren(`${src.region} · finest ~${Math.round(src.native_m)} m · © ${src.credit}, ${src.license} · `,
      h("a", { href: src.info_url, target: "_blank", rel: "noopener" }, "about"));
    if (src.coverage) coverage.setBounds(src.coverage).addTo(map); else coverage.remove();
  }

  /** Map, estimate and button for the current inputs. `fit`: zoom to a new area; the
   *  finest cell size that fits in one piece (one request to the service, a quick
   *  download) is chosen unless the cell size was just picked by hand: finer ones, up to
   *  maxCells, take several pieces. */
  function update(fit, keepCell = false) {
    const b = box(), src = source();
    changed?.(b);
    const out = $("dl-estimate");
    $("dl-start").disabled = true;
    if (!b || !src) { area.remove(); out.textContent = "Draw or type an area."; return; }
    if (b.n <= b.s || b.e <= b.w) {
      area.remove();
      out.replaceChildren(h("span", { class: "dl-bad" }, b.e <= b.w ? "East must be east of west (across 180°: two downloads)." : "North must be north of south."));
      return;
    }
    area.setBounds([[b.s, b.w], [b.n, b.e]]).addTo(map);
    if (fit) map.fitBounds(area.getBounds(), { padding: [30, 30], maxZoom: 9 });
    if (!keepCell) {
      const fits = [...$("dl-cell").options].find((o) => { const [c, r] = size(b, Number(o.value)); return c * r <= st.pieceCells; });
      if (fits) $("dl-cell").value = fits.value;
    }
    const [cols, rows] = size(b, Number($("dl-cell").value));
    const mb = (cols * rows * 4) / 1e6;
    const problems = [];
    if (cols * rows > st.maxCells) problems.push(`too large (max ${(st.maxCells / 1e6).toFixed(0)} million cells): a larger cell size or a smaller area`);
    const cov = src.coverage;
    if (cov && (b.n <= cov[0][0] || b.s >= cov[1][0] || b.e <= cov[0][1] || b.w >= cov[1][1])) {
      problems.push(`${src.name} has no data there (${src.region} only, dashed box)`);
    }
    // several requests beyond pieceCells (as core/depthdownload.py pieces(), about)
    const side = Math.floor(Math.sqrt(st.pieceCells)) - 20;
    const n = cols * rows > st.pieceCells ? Math.ceil(cols / side) * Math.ceil(rows / side) : 1;
    out.replaceChildren(`${cols.toLocaleString("en")} × ${rows.toLocaleString("en")} cells · about ${mb < 10 ? fmt(mb, 1) : Math.round(mb)} MB`,
      n > 1 ? ` in ${n} pieces` : "",
      src.id === "gmrt" ? " (GMRT may round the size)" : "",
      cols * rows > 50e6 && cols * rows <= st.maxCells
        ? h("div", { class: "muted" }, `Large: the download and the import take a while (minutes), and the grid needs about ${Math.round(mb * 1.34)} MB on disk.`)
        : "",
      ...problems.map((p) => h("div", { class: "dl-bad" }, p)));
    $("dl-start").disabled = problems.length > 0;
  }

  // ---------- downloads ----------
  $("dl-start").addEventListener("click", async () => {
    const b = box();
    if (!b) return;
    $("dl-start").disabled = true;
    try {
      await api("/api/bathy/downloads", { method: "POST", body: {
        source: $("dl-source").value, south: b.s, north: b.n, west: b.w, east: b.e,
        cell_m: Number($("dl-cell").value), name: $("dl-name").value.trim(),
      } });
      $("dl-name").value = "";
      toast("Download started.");
      pollJobs();
    } catch (e) { toast(e.message, "bad"); }
    finally { update(false, true); }
  });

  const ACTIVE = new Set(["downloading", "importing"]);
  async function pollJobs() {
    clearTimeout(st.timer);
    const before = new Map(st.jobs.map((j) => [j.id, j.state]));
    try { st.jobs = await api("/api/bathy/downloads"); } catch { st.timer = setTimeout(pollJobs, POLL_MS * 4); return; }
    for (const j of st.jobs) {
      if (j.state === "done" && before.get(j.id) && before.get(j.id) !== "done") { toast(`${j.name} imported.`); imported(); }
      if (j.state === "failed" && before.get(j.id) && before.get(j.id) !== "failed") toast(`${j.name}: ${j.error}`, "bad");
    }
    renderJobs();
    if (st.jobs.some((j) => ACTIVE.has(j.state))) st.timer = setTimeout(pollJobs, POLL_MS);
  }

  function renderJobs() {
    const name = (id) => st.sources.find((s) => s.id === id)?.name || id;
    const mb = (b) => `${fmt(b / 1e6, b < 1e7 ? 1 : 0)} MB`;
    $("dl-jobs").replaceChildren(...st.jobs.map((j) => {
      const active = ACTIVE.has(j.state);
      const status = {
        downloading: `downloading ${(j.pieces || 1) > 1 ? `piece ${j.piece} of ${j.pieces}, ` : ""}${mb(j.received)} of ~${mb(j.expected)}`,
        importing: "importing…",
        done: "imported (in the list above)",
        failed: `failed: ${j.error}`,
        cancelled: "cancelled",
      }[j.state] || j.state;
      return h("div", { class: "dl-job" },
        h("div", {}, h("b", {}, j.name), h("div", { class: `small ${j.state === "failed" ? "dl-bad" : "muted"}` },
          `${name(j.source)} · ${j.cells[0].toLocaleString("en")} × ${j.cells[1].toLocaleString("en")} cells · ${status}`)),
        active ? h("progress", j.state === "importing" ? {} : { max: Math.max(j.expected, j.received, 1), value: j.received }) : h("span"),
        h("button", { onclick: async () => {
          try { await api(`/api/bathy/downloads/${encodeURIComponent(j.id)}`, { method: "DELETE" }); pollJobs(); } catch (e) { toast(e.message, "bad"); }
        } }, active ? "Cancel" : "Remove"));
    }));
  }

  // ---------- start ----------
  api("/api/bathy/download/sources").then(async (r) => {
    st.sources = r.sources;
    st.maxCells = r.max_cells;
    st.pieceCells = r.piece_cells || r.max_cells;
    $("dl-source").replaceChildren(...r.sources.map((s) => h("option", { value: s.id }, `${s.name} — ${s.region}`)));
    fillCells();
    renderJobs(); // with the sources' names
    // a first area: ±0.5° around the boat, when it has a position
    const boat = (await api("/api/nav/state").catch(() => null))?.boat;
    if (boat?.lat != null && boat?.lon != null) {
      setArea(L.latLngBounds([boat.lat - 0.5, boat.lon - 0.5], [boat.lat + 0.5, boat.lon + 0.5]), true);
    } else update(false);
  }).catch((e) => toast(e.message, "bad"));
  pollJobs();

  return {
    map,
    box,
    /** The imported grids, drawn as grey outlines (what is there already). */
    layers(list) {
      st.layers = list;
      existing.clearLayers();
      for (const b of list.filter((x) => x.kind !== "image" && x.bounds?.length === 2)) {
        existing.addLayer(L.rectangle(b.bounds, { color: "#8b949e", weight: 1, fill: false, interactive: false }).bindTooltip(b.name));
      }
    },
  };
}
