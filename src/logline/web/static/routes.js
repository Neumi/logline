// Routes page: the routes and waypoints, a route's points and legs (distance, bearing,
// running total), editing the points, following, reversing and deleting.
import { $, api, fmtDeg, fmtLatLon, fmtNm, h, initPage, onLive, toast } from "/static/common.js";

const enc = encodeURIComponent;
const st = { routes: [], waypoints: [], active: { kind: null, id: null }, selected: decodeURIComponent(location.hash.slice(1)) || null, draft: null };
const current = () => st.routes.find((r) => r.id === st.selected);

async function load() {
  [st.routes, st.waypoints, st.active] = await Promise.all([api("/api/routes"), api("/api/waypoints"), api("/api/navigate")]);
  if (!st.draft && !current()) st.selected = st.routes[0]?.id ?? null;
  renderList();
  if (!st.draft) renderDetail();
}

function select(id) {
  st.selected = id;
  st.draft = null;
  history.replaceState(null, "", `#${enc(id)}`);
  renderList();
  renderDetail();
}

const isActive = (kind, id) => st.active.kind === kind && st.active.id === id;

function renderList() {
  $("routes").replaceChildren(...(st.routes.length ? st.routes.map((r) =>
    h("div", { class: "list-item" + (r.id === st.selected && !st.draft ? " selected" : ""), onclick: () => select(r.id) },
      h("div", {}, h("span", { style: { color: r.color } }, "━ "), h("b", {}, r.name), isActive("route", r.id) ? h("span", { class: "active-tag" }, "following") : null),
      h("div", { class: "meta" }, `${r.points.length} points · ${fmtNm(r.distance)} · ${r.points[0].name} → ${r.points[r.points.length - 1].name}`)))
    : [h("p", { class: "muted" }, "No routes yet.")]));
  $("waypoints").replaceChildren(st.waypoints.length ? h("table", {}, h("tbody", {}, st.waypoints.map((w) => h("tr", {},
    h("td", {}, h("b", {}, w.name), isActive("waypoint", w.id) ? h("span", { class: "active-tag" }, "going to") : null),
    h("td", { class: "mono small" }, fmtLatLon(w.lat, w.lon)),
    h("td", {}, isActive("waypoint", w.id)
      ? h("button", { onclick: () => navigate(null, null) }, "Stop")
      : h("button", { onclick: () => navigate("waypoint", w.id) }, "Go to")),
    h("td", {}, h("button", { class: "danger", title: "Delete", onclick: async () => {
      if (!confirm(`Delete waypoint ${w.name}?`)) return;
      try { await api(`/api/waypoints/${enc(w.id)}`, { method: "DELETE" }); } catch (e) { toast(e.message, "bad"); }
    } }, "✕")))))) : h("p", { class: "muted" }, "No waypoints yet."));
}

async function navigate(kind, id, reverse = false) {
  try { await api("/api/navigate", { method: "PUT", body: { kind, id, reverse } }); await load(); }
  catch (e) { toast(e.message, "bad"); }
}

/** Distance and bearing per leg, as core/route.py (great circle). */
function legs(points) {
  const R = 3440.065, rad = Math.PI / 180;
  let total = 0;
  return points.slice(1).map((b, i) => {
    const a = points[i];
    const p1 = a.lat * rad, p2 = b.lat * rad, dl = (b.lon - a.lon) * rad;
    const d = 2 * R * Math.asin(Math.min(1, Math.sqrt(Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2)));
    const brg = (Math.atan2(Math.sin(dl) * Math.cos(p2), Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl)) / rad + 360) % 360;
    total += d;
    return { d, brg, total };
  });
}

function renderDetail() {
  const r = st.draft || current();
  const el = $("detail");
  if (!r) { el.replaceChildren(h("p", { class: "muted" }, "Plan a route on the chart (+ Route) or here.")); return; }
  const isNew = !r.id;
  const pts = r.points.map((p) => ({ ...p }));
  const name = h("input", { type: "text", value: r.name, maxlength: 100 });
  const color = h("input", { type: "color", value: r.color || "#ff4fd8" });
  const notes = h("textarea", { rows: 2 }, r.notes || "");
  const errors = h("div", { class: "error-box" });
  const tbody = h("tbody");
  const legsBody = h("tbody");

  function num(v, min, max) { const x = Number(v); return Number.isFinite(x) && x >= min && x <= max ? x : null; }
  function renderPoints() {
    tbody.replaceChildren(...pts.map((p, i) => {
      const nm = h("input", { type: "text", value: p.name, placeholder: `WP${i + 1}`, oninput: (e) => { p.name = e.target.value; } });
      const lat = h("input", { type: "number", step: "any", value: p.lat, oninput: (e) => { p.lat = num(e.target.value, -90, 90); renderLegs(); } });
      const lon = h("input", { type: "number", step: "any", value: p.lon, oninput: (e) => { p.lon = num(e.target.value, -180, 180); renderLegs(); } });
      const move = (d) => { const j = i + d; if (j < 0 || j >= pts.length) return; [pts[i], pts[j]] = [pts[j], pts[i]]; renderPoints(); };
      return h("tr", {}, h("td", { class: "muted" }, i + 1), h("td", {}, nm), h("td", {}, lat), h("td", {}, lon),
        h("td", {}, h("button", { title: "Up", onclick: () => move(-1), disabled: i === 0 }, "↑"),
          h("button", { title: "Down", onclick: () => move(1), disabled: i === pts.length - 1 }, "↓"),
          h("button", { class: "danger", title: "Remove", onclick: () => { pts.splice(i, 1); renderPoints(); } }, "✕")));
    }));
    renderLegs();
  }
  function renderLegs() {
    const ok = pts.every((p) => p.lat != null && p.lon != null);
    legsBody.replaceChildren(...(ok ? legs(pts).map((l, i) => h("tr", {},
      h("td", {}, `${pts[i].name || `WP${i + 1}`} → ${pts[i + 1].name || `WP${i + 2}`}`),
      h("td", { class: "mono" }, fmtDeg(l.brg)), h("td", { class: "mono" }, fmtNm(l.d)), h("td", { class: "mono" }, fmtNm(l.total))))
      : [h("tr", {}, h("td", { colspan: 4, class: "muted" }, "Fix the positions to see the legs."))]));
  }
  renderPoints();

  async function save() {
    errors.textContent = "";
    const body = { name: name.value.trim(), color: color.value, notes: notes.value, points: pts.map((p) => ({ name: p.name.trim(), lat: p.lat, lon: p.lon })) };
    try {
      const saved = isNew ? await api("/api/routes", { method: "POST", body }) : await api(`/api/routes/${enc(r.id)}`, { method: "PUT", body });
      toast("Route saved.");
      st.draft = null;
      st.selected = saved.id;
      await load();
    } catch (e) { errors.textContent = e.message; }
  }

  const active = !isNew && isActive("route", r.id);
  el.replaceChildren(
    h("div", { class: "row" }, h("h2", { style: { flex: 1, margin: 0 } }, isNew ? "New route" : r.name),
      isNew ? null : active
        ? h("button", { onclick: () => navigate(null, null) }, "Stop")
        : h("button", { class: "primary", onclick: () => navigate("route", r.id) }, "Follow"),
      isNew || active ? null : h("button", { onclick: () => navigate("route", r.id, true), title: "Follow from the last point to the first" }, "Follow reversed"),
      isNew ? null : h("button", { title: "Turn the route around (saved)", onclick: async () => {
        try { await api(`/api/routes/${enc(r.id)}/reverse`, { method: "POST" }); await load(); } catch (e) { toast(e.message, "bad"); }
      } }, "Reverse"),
      isNew ? null : h("button", { class: "danger", onclick: async () => {
        if (!confirm(`Delete route ${r.name}?`)) return;
        try { await api(`/api/routes/${enc(r.id)}`, { method: "DELETE" }); st.selected = null; await load(); } catch (e) { toast(e.message, "bad"); }
      } }, "Delete")),
    h("div", { class: "form" },
      h("label", {}, "Name"), name,
      h("label", {}, "Colour"), color,
      h("label", {}, "Notes"), notes),
    h("h3", {}, "Points"),
    h("table", { class: "points-table" }, h("thead", {}, h("tr", {}, h("th", {}, "#"), h("th", {}, "Name"), h("th", {}, "Latitude"), h("th", {}, "Longitude"), h("th", {}))), tbody),
    h("div", { class: "row" },
      h("button", { onclick: () => { const last = pts[pts.length - 1]; pts.push({ name: "", lat: last?.lat ?? 0, lon: last?.lon ?? 0 }); renderPoints(); } }, "+ point"),
      st.waypoints.length ? h("select", { onchange: (e) => {
        const w = st.waypoints.find((x) => x.id === e.target.value);
        if (w) { pts.push({ name: w.name, lat: w.lat, lon: w.lon }); renderPoints(); }
        e.target.value = "";
      } }, h("option", { value: "" }, "+ a waypoint…"), st.waypoints.map((w) => h("option", { value: w.id }, w.name))) : null),
    h("div", { class: "hint" }, "Decimal degrees (WGS 84), south and west negative. Unnamed points are numbered WP1, WP2, …"),
    errors,
    h("div", { class: "row" }, h("button", { class: "primary", onclick: save }, isNew ? "Create route" : "Save"),
      isNew ? h("button", { onclick: () => { st.draft = null; renderList(); renderDetail(); } }, "Cancel") : null),
    h("h3", {}, "Legs"),
    h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Leg"), h("th", {}, "Bearing"), h("th", {}, "Distance"), h("th", {}, "Total"))), legsBody),
    isNew ? null : h("p", { class: "hint" }, `Changed ${new Date(r.modified).toLocaleString()} by ${r.modified_by} · revision ${r.revision}`));
}

$("new-route").addEventListener("click", async () => {
  const nav = await api("/api/nav/state").catch(() => null);
  const lat = nav?.boat?.lat ?? 0, lon = nav?.boat?.lon ?? 0;
  st.draft = { name: `Route ${st.routes.length + 1}`, color: "#ff4fd8", notes: "",
    points: [{ name: "", lat: +lat.toFixed(5), lon: +lon.toFixed(5) }, { name: "", lat: +(lat + 0.02).toFixed(5), lon: +lon.toFixed(5) }] };
  renderList();
  renderDetail();
});
onLive("record", ({ kind }) => { if (["route", "waypoint"].includes(kind)) load().catch(console.error); });
onLive("settings", ({ doc }) => { if (doc === "active") load().catch(console.error); });
initPage();
load().catch((e) => toast(e.message, "bad"));
