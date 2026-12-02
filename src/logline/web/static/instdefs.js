// The instruments, read from the server's navigation state (topic "nav", core/nav.py):
// shared by the chart sidebar and the Instruments page.
import { fmt, fmtDeg } from "/static/common.js";

const wind = (n) => n?.boat?.wind || {};
/** Apparent/true wind angle as "32° S" (starboard) / "48° P" (port). */
const side = (a) => (a == null ? "—" : `${Math.abs(Math.round(a))}° ${a >= 0 ? "S" : "P"}`);

/** id, label, unit, value(nav) → number|null, text(value) → string, spark options. */
export const INSTRUMENTS = [
  { id: "sog", label: "SOG", unit: "kn", title: "Speed over ground", value: (n) => n?.boat?.sog, text: (v) => fmt(v, 1) },
  { id: "cog", label: "COG", unit: "°T", title: "Course over ground", value: (n) => n?.boat?.cog, text: fmtDeg, angle: true },
  { id: "heading", label: "HDG", unit: "°T", title: "Heading", value: (n) => n?.boat?.heading, text: fmtDeg, angle: true },
  { id: "stw", label: "STW", unit: "kn", title: "Speed through water (log)", value: (n) => n?.boat?.stw, text: (v) => fmt(v, 1) },
  { id: "depth", label: "Depth", unit: "m", title: "Depth under the keel (and the water depth)", value: (n) => n?.boat?.depth_under_keel,
    text: (v) => fmt(v, 1), sub: (n) => (n?.boat?.water_depth != null ? `water ${fmt(n.boat.water_depth, 1)} m` : ""), invert: true },
  { id: "aws", label: "AWS", unit: "kn", title: "Apparent wind speed", value: (n) => wind(n).apparent_speed, text: (v) => fmt(v, 1),
    sub: (n) => `AWA ${side(wind(n).apparent_angle)}` },
  { id: "tws", label: "TWS", unit: "kn", title: "True wind speed", value: (n) => wind(n).true_speed, text: (v) => fmt(v, 1),
    sub: (n) => `TWA ${side(wind(n).true_angle)}` },
  { id: "twd", label: "TWD", unit: "°T", title: "True wind direction (where it blows from)", value: (n) => wind(n).true_direction, text: fmtDeg, angle: true },
  { id: "temp", label: "Water", unit: "°C", title: "Water temperature", value: (n) => n?.boat?.water_temp, text: (v) => fmt(v, 1) },
];
