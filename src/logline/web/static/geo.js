// Small-area geodesy for map and 3D view. Flat-earth (local tangent plane)
// approximation — accurate to well under a metre within a few km of the boat.

const M_PER_DEG = 111320;
const RAD = Math.PI / 180;

/** lat/lon → metres east/north of an origin. */
export function toEnu(lat0, lon0, lat, lon) {
  return { e: (lon - lon0) * M_PER_DEG * Math.cos(lat0 * RAD), n: (lat - lat0) * M_PER_DEG };
}

/** metres east/north of an origin → [lat, lon]. */
export function fromEnu(lat0, lon0, e, n) {
  return [lat0 + n / M_PER_DEG, lon0 + e / (M_PER_DEG * Math.cos(lat0 * RAD))];
}

/** Boat frame (forward, starboard) → east/north for a heading in degrees. */
export function bodyToEnu(fwd, stbd, headingDeg) {
  const h = (headingDeg || 0) * RAD;
  return { e: fwd * Math.sin(h) + stbd * Math.cos(h), n: fwd * Math.cos(h) - stbd * Math.sin(h) };
}

/** Boat reference point (midship, centreline) from the GNSS antenna position. */
export function boatReference(boat, antLat, antLon, heading) {
  const o = boat.gnss_offset || { forward: 0, starboard: 0 };
  const d = bodyToEnu(o.forward, o.starboard, heading);
  return fromEnu(antLat, antLon, -d.e, -d.n);
}

/** Hull outline in body coordinates [forward, starboard] (m). */
export function hullOutline(boat) {
  const L = boat.length, B = boat.beam;
  const shoulder = L / 2 - Math.min(B * 0.9, L * 0.25);
  return [
    [-L / 2, -B / 2 * 0.9], [-L / 2 + 2, -B / 2], [shoulder, -B / 2], [L / 2, 0],
    [shoulder, B / 2], [-L / 2 + 2, B / 2], [-L / 2, B / 2 * 0.9],
  ];
}

/** Hull outline as [lat, lon] for the map. */
export function hullLatLon(boat, antLat, antLon, heading) {
  const [lat0, lon0] = boatReference(boat, antLat, antLon, heading);
  return hullOutline(boat).map(([f, s]) => {
    const d = bodyToEnu(f, s, heading);
    return fromEnu(lat0, lon0, d.e, d.n);
  });
}

/** A point on the boat (body offset) as [lat, lon]. */
export function boatPointLatLon(boat, antLat, antLon, heading, offset) {
  const [lat0, lon0] = boatReference(boat, antLat, antLon, heading);
  const d = bodyToEnu(offset.forward, offset.starboard, heading);
  return fromEnu(lat0, lon0, d.e, d.n);
}

/** Horizontal range (m) and true bearing (deg) from point 1 to point 2. */
export function rangeBearing(lat1, lon1, lat2, lon2) {
  const { e, n } = toEnu(lat1, lon1, lat2, lon2);
  return { range: Math.hypot(e, n), bearing: (Math.atan2(e, n) / RAD + 360) % 360 };
}
