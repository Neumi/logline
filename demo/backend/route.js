// Route maths and navigation along a route: a port of src/logline/core/route.py.
// Distances are nautical miles on a sphere (great circles), bearings degrees true.

export const EARTH_RADIUS_NM = 3440.065;
export const MIN_SPEED_KN = 0.2;
const rad = (d) => (d * Math.PI) / 180;
const deg = (r) => (r * 180) / Math.PI;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

export function distanceNm(lat1, lon1, lat2, lon2) {
  const p1 = rad(lat1), p2 = rad(lat2), dp = p2 - p1, dl = rad(lon2 - lon1);
  const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  return 2 * EARTH_RADIUS_NM * Math.asin(Math.min(1, Math.sqrt(a)));
}

export function bearingDeg(lat1, lon1, lat2, lon2) {
  const p1 = rad(lat1), p2 = rad(lat2), dl = rad(lon2 - lon1);
  const y = Math.sin(dl) * Math.cos(p2);
  const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
  return (deg(Math.atan2(y, x)) + 360) % 360;
}

/** [cross-track error, along-track distance] against the great circle a → b; XTE > 0: to starboard. */
export function crossTrackNm(lat, lon, a, b) {
  const d13 = distanceNm(a[0], a[1], lat, lon) / EARTH_RADIUS_NM;
  const t13 = rad(bearingDeg(a[0], a[1], lat, lon));
  const t12 = rad(bearingDeg(a[0], a[1], b[0], b[1]));
  const xt = Math.asin(clamp(Math.sin(d13) * Math.sin(t13 - t12), -1, 1));
  const cosXt = Math.cos(xt);
  let at = cosXt ? Math.acos(clamp(Math.cos(d13) / cosXt, -1, 1)) : 0;
  if (Math.cos(t13 - t12) < 0) at = -at;
  return [xt * EARTH_RADIUS_NM, at * EARTH_RADIUS_NM];
}

/** a - b folded into -180…180 */
export const angleDiff = (a, b) => ((((a - b + 180) % 360) + 360) % 360) - 180;

export function routeLegs(points) {
  const out = [];
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i];
    out.push({ from: a.name, to: b.name, distance: distanceNm(a.lat, a.lon, b.lat, b.lon), bearing: bearingDeg(a.lat, a.lon, b.lat, b.lon) });
  }
  return out;
}

export function routeSummary(route) {
  const legs = routeLegs(route.points);
  return { legs, distance: legs.reduce((s, l) => s + l.distance, 0) };
}

export const isoformat = (d) => new Date(d).toISOString().replace(/\.(\d{3})Z$/, ".$1000Z");

const eta = (now, distance, speed) =>
  speed === null || speed === undefined || speed < MIN_SPEED_KN ? null : isoformat(now.getTime() + (distance / speed) * 3600e3);

/** Navigation values towards points[leg] and the leg to use next time: [values, leg]. */
export function navigate(points, leg, lat, lon, cog, sog, now, arrivalRadiusNm) {
  leg = Math.max(1, Math.min(leg, points.length - 1));
  const target = points[leg], start = points[leg - 1];
  const out = {
    leg, legs: points.length - 1, from: start.name, to: target.name, to_lat: target.lat, to_lon: target.lon,
    leg_bearing: bearingDeg(start.lat, start.lon, target.lat, target.lon),
    leg_distance: distanceNm(start.lat, start.lon, target.lat, target.lon),
    dtw: null, btw: null, xte: null, vmg: null, steer: null, ttg_s: null, eta: null,
    remaining: null, eta_final: null, arrived: false, finished: false,
  };
  if (lat === null || lon === null || lat === undefined || lon === undefined) return [out, leg];
  const dtw = distanceNm(lat, lon, target.lat, target.lon);
  const btw = bearingDeg(lat, lon, target.lat, target.lon);
  const [xte, along] = crossTrackNm(lat, lon, [start.lat, start.lon], [target.lat, target.lon]);
  if (dtw <= arrivalRadiusNm || along >= out.leg_distance) {
    out.arrived = true;
    if (leg + 1 < points.length) return navigate(points, leg + 1, lat, lon, cog, sog, now, arrivalRadiusNm);
    out.finished = true;
  }
  let later = 0;
  for (let i = leg; i + 1 < points.length; i++) later += distanceNm(points[i].lat, points[i].lon, points[i + 1].lat, points[i + 1].lon);
  const vmg = sog !== null && sog !== undefined && cog !== null && cog !== undefined ? sog * Math.cos(rad(angleDiff(cog, btw))) : null;
  Object.assign(out, {
    dtw, btw, xte, vmg,
    steer: cog !== null && cog !== undefined ? angleDiff(btw, cog) : null,
    ttg_s: vmg !== null && vmg >= MIN_SPEED_KN ? (dtw / vmg) * 3600 : null,
    eta: eta(now, dtw, vmg),
    remaining: dtw + later,
    eta_final: eta(now, dtw + later, sog),
  });
  return [out, leg];
}
