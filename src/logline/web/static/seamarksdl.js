// Settings → Map & charts: seamarks for offline use (core/seamarks.py). The area is the box
// of the depth download (depthdl.js); the server asks the Overpass API once and keeps the
// marks; this page lists the downloaded areas (refresh, delete) and follows the jobs.
import { $, api, h, toast } from "/static/common.js";

const L = window.L;
const MAX_DEG2 = 16; // as core/seamarks.py MAX_AREA_DEG2
const POLL_MS = 1500;
const ACTIVE = new Set(["downloading", "importing"]);

export function initSeamarkDownload({ map, box }) {
  const st = { areas: [], jobs: [], timer: null, box: null };
  const outlines = L.layerGroup().addTo(map);

  function area(b) {
    st.box = b;
    const out = $("sm-estimate");
    if (!b || b.n <= b.s || b.e <= b.w) { out.textContent = ""; $("sm-start").disabled = true; return; }
    const deg2 = (b.n - b.s) * (b.e - b.w);
    const big = deg2 > MAX_DEG2;
    $("sm-start").disabled = big;
    out.replaceChildren(big
      ? h("span", { class: "dl-bad" }, `area too large for one download (${deg2.toFixed(1)} of max ${MAX_DEG2} square degrees)`)
      : `${deg2.toFixed(2)} square degrees${deg2 > 4 ? " — a big area can take a few minutes" : ""}`);
  }

  async function start(body) {
    try {
      await api("/api/seamarks/downloads", { method: "POST", body });
      toast("Download started.");
      poll();
    } catch (e) { toast(e.message, "bad"); }
  }
  $("sm-start").addEventListener("click", () => {
    const b = st.box || box();
    if (!b) return;
    start({ south: b.s, north: b.n, west: b.w, east: b.e, name: $("sm-name").value.trim() });
    $("sm-name").value = "";
  });

  async function loadAreas() {
    st.areas = await api("/api/seamarks/areas");
    outlines.clearLayers();
    for (const a of st.areas) {
      outlines.addLayer(L.rectangle(a.bounds, { color: "#ff4fd8", weight: 1, dashArray: "3 3", fill: false, interactive: false }).bindTooltip(a.name));
    }
    const busy = new Set(st.jobs.filter((j) => ACTIVE.has(j.state) && j.area_id).map((j) => j.area_id));
    $("sm-areas").replaceChildren(...(st.areas.length ? st.areas.map((a) => h("tr", {},
      h("td", {}, h("b", {}, a.name), h("div", { class: "small muted mono" },
        `${a.bounds[0][0].toFixed(2)}…${a.bounds[1][0].toFixed(2)} N, ${a.bounds[0][1].toFixed(2)}…${a.bounds[1][1].toFixed(2)} E`)),
      h("td", { class: "num" }, a.count.toLocaleString("en")),
      h("td", { class: "num", title: a.shore ? "length of the shoreline in the area" : "downloaded before shorelines existed: Refresh (needs internet)" },
        a.shore ? `${a.shore_km.toLocaleString("en")} km` : h("span", { class: "muted" }, "— refresh")),
      h("td", { class: "muted" }, a.downloaded ? new Date(a.downloaded).toLocaleString() : "—"),
      h("td", {}, h("div", { class: "row tight" },
        h("button", { title: "Show on the map", onclick: () => map.fitBounds(a.bounds, { padding: [20, 20] }) }, "Show"),
        h("button", { title: "Download this area again (needs internet)", disabled: busy.has(a.id), onclick: () => start({ south: 0, west: 0, north: 1, east: 1, area_id: a.id }) }, "Refresh"),
        h("button", { class: "danger", onclick: async () => {
          if (!confirm(`Delete the seamarks of ${a.name}?`)) return;
          try { await api(`/api/seamarks/areas/${encodeURIComponent(a.id)}`, { method: "DELETE" }); loadAreas(); }
          catch (e) { toast(e.message, "bad"); }
        } }, "Delete")))))
      : [h("tr", {}, h("td", { colspan: 5, class: "muted" }, "Nothing downloaded yet: choose an area above, then Download for this area."))]));
  }

  async function poll() {
    clearTimeout(st.timer);
    const before = new Map(st.jobs.map((j) => [j.id, j.state]));
    try { st.jobs = await api("/api/seamarks/downloads"); } catch { st.timer = setTimeout(poll, POLL_MS * 4); return; }
    let changed = false;
    for (const j of st.jobs) {
      const was = before.get(j.id);
      if (j.state === "done" && was && was !== "done") { toast(`${j.name}: ${j.count.toLocaleString("en")} seamarks and the shoreline stored.`); changed = true; }
      if (j.state === "failed" && was && was !== "failed") toast(`${j.name}: ${j.error}`, "bad");
    }
    renderJobs();
    if (changed) loadAreas();
    if (st.jobs.some((j) => ACTIVE.has(j.state))) st.timer = setTimeout(poll, POLL_MS);
  }

  function renderJobs() {
    $("sm-jobs").replaceChildren(...st.jobs.filter((j) => j.state !== "done").map((j) => {
      const active = ACTIVE.has(j.state);
      const status = {
        downloading: `${j.step === "shoreline" ? "2/2 shoreline" : "1/2 seamarks"}: ${j.retry || (j.received ? `receiving ${(j.received / 1e6).toFixed(1)} MB` : `waiting for ${j.server || "the Overpass server"} (can take a minute or two)…`)}`,
        importing: "storing…", failed: `failed: ${j.error}`, cancelled: "cancelled",
      }[j.state] || j.state;
      return h("div", { class: "dl-job" },
        h("div", {}, h("b", {}, j.name), h("div", { class: `small ${j.state === "failed" ? "dl-bad" : "muted"}` }, status)),
        active ? h("progress", {}) : h("span"),
        h("button", { onclick: async () => {
          try { await api(`/api/seamarks/downloads/${encodeURIComponent(j.id)}`, { method: "DELETE" }); poll(); } catch (e) { toast(e.message, "bad"); }
        } }, active ? "Cancel" : "Remove"));
    }));
  }

  loadAreas().catch((e) => toast(e.message, "bad"));
  poll();
  return { area, loadAreas };
}
