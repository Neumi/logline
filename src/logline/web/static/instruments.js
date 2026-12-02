// Instruments page: big tiles for the values a helmsman reads (SOG, COG, heading, depth,
// wind, …), each with a sparkline of the last minutes, from the navigation state.
import { $, api, fmtAge, fmtDeg, fmtDuration, fmtEta, fmtLatLon, fmtNm, h, initPage, onLive } from "/static/common.js";
import { INSTRUMENTS } from "/static/instdefs.js";
import { drawSpark } from "/static/spark.js";

const SPARK_SECONDS = 600;
const history = new Map(INSTRUMENTS.map((d) => [d.id, []])); // id → [[t (s), v]]
let nav = null, shallow = 1;

/** Angles jump at 0/360: drawn unwrapped, continuing from the previous point. */
function unwrap(pts, v) {
  if (!pts.length) return v;
  const prev = pts[pts.length - 1][1];
  return prev + ((((v - prev) % 360) + 540) % 360) - 180;
}

const tiles = INSTRUMENTS.map((d) => {
  const value = h("div", { class: "inst-value" }, "—");
  const sub = h("div", { class: "inst-sub muted" });
  const spark = h("canvas", { class: "spark" });
  const el = h("div", { class: "inst", title: d.title },
    h("div", { class: "inst-label" }, h("span", {}, d.label), h("span", { class: "inst-unit" }, d.unit)),
    value, sub, spark);
  return { d, el, value, sub, spark };
});
const posValue = h("div", { class: "inst-value", style: { fontSize: "1.7rem" } }, "—");
const posSub = h("div", { class: "inst-sub muted" });
const navValue = h("div", { class: "inst-value" }, "—");
const navSub = h("div", { class: "inst-sub muted" });
$("tiles").replaceChildren(
  h("div", { class: "inst", title: "Position (GPS)" }, h("div", { class: "inst-label" }, "Position"), posValue, posSub),
  h("div", { class: "inst", title: "Distance and bearing to the active waypoint" }, h("div", { class: "inst-label" }, "Waypoint", h("span", { class: "inst-unit" }, "DTW · BTW")), navValue, navSub),
  ...tiles.map((t) => t.el));

function render() {
  for (const t of tiles) {
    const v = t.d.value(nav);
    t.value.textContent = v == null ? "—" : t.d.text(v);
    t.sub.textContent = t.d.sub ? t.d.sub(nav) : "";
    t.el.classList.toggle("missing", v == null);
    const lines = t.d.id === "depth" ? [{ value: shallow, color: "#f85149" }] : [];
    drawSpark(t.spark, history.get(t.d.id), "#58a6ff", SPARK_SECONDS, { labels: !t.d.angle, digits: 1, invert: t.d.invert, lines });
  }
  tiles.find((t) => t.d.id === "depth").el.classList.toggle("alarm", !!nav?.alarms?.some((a) => a.id === "shallow"));
  const b = nav?.boat;
  posValue.textContent = b?.lat != null ? fmtLatLon(b.lat, b.lon) : "no position";
  posSub.textContent = nav?.fix ? `fix ${fmtAge(nav.fix)} ago` : "";
  const n = nav?.navigation;
  navValue.textContent = n ? `${fmtNm(n.dtw)} ${fmtDeg(n.btw)}` : "—";
  navSub.textContent = n ? `to ${n.to} · XTE ${n.xte == null ? "—" : fmtNm(Math.abs(n.xte)) + (n.xte > 0 ? " S" : " P")} · TTG ${fmtDuration(n.ttg_s)} · ETA ${fmtEta(n.eta)}` : "not navigating";
}

function apply(state) {
  if (!state?.boat) return;
  nav = state;
  const t = Date.parse(state.time) / 1000;
  for (const d of INSTRUMENTS) {
    const v = d.value(state);
    if (v == null) continue;
    const pts = history.get(d.id);
    pts.push([t, d.angle ? unwrap(pts, v) : v]);
    while (pts.length && pts[0][0] < t - SPARK_SECONDS) pts.shift();
  }
  render();
}

onLive("hello", (msg) => apply(msg.nav));
onLive("nav", apply);
window.addEventListener("resize", render);
initPage();
api("/api/nav/settings").then((s) => { shallow = s.shallow_alarm_m; }).catch(() => {});
