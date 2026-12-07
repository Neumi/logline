// AIS for the browser demo: a port of src/logline/core/ais.py — decoding AIVDM
// payloads, encoding them (the simulator) and the vessels around with CPA/TCPA.
import { bearingDeg, distanceNm } from "./route.js";

const SIXBIT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?";
const NAV_STATUS = ["under way using engine", "at anchor", "not under command", "restricted manoeuvrability",
  "constrained by draught", "moored", "aground", "engaged in fishing", "under way sailing"];

class Bits {
  constructor(payload, fill) {
    const bits = [];
    for (const ch of payload) {
      let c = ch.charCodeAt(0) - 48;
      if (c > 40) c -= 8;
      if (c < 0 || c >= 64) throw new Error(`bad AIS payload character ${ch}`);
      for (let i = 5; i >= 0; i--) bits.push((c >> i) & 1);
    }
    this.bits = bits.slice(0, bits.length - fill);
  }
  u(start, len) {
    if (start + len > this.bits.length) return null;
    let v = 0;
    for (let i = start; i < start + len; i++) v = v * 2 + this.bits[i];
    return v;
  }
  s(start, len) {
    const x = this.u(start, len);
    if (x === null) return null;
    return x >= 2 ** (len - 1) ? x - 2 ** len : x;
  }
  text(start, chars) {
    let out = "";
    for (let i = 0; i < chars; i++) {
      const c = this.u(start + 6 * i, 6);
      if (c === null) break;
      out += SIXBIT[c];
    }
    const s = out.split("@")[0].trim();
    return s || null;
  }
}

function pos(b, lonAt, latAt) {
  const lon = b.s(lonAt, 28), lat = b.s(latAt, 27);
  return lon !== null && lat !== null && lon !== 181 * 600000 && lat !== 91 * 600000 ? { lon: lon / 600000, lat: lat / 600000 } : {};
}
function motion(b, sogAt, cogAt, hdgAt) {
  const out = {}, sog = b.u(sogAt, 10), cog = b.u(cogAt, 12), hdg = b.u(hdgAt, 9);
  if (sog !== null && sog !== 1023) out.sog = sog / 10;
  if (cog !== null && cog < 3600) out.cog = cog / 10;
  if (hdg !== null && hdg < 360) out.heading = hdg;
  return out;
}
function dims(b, at) {
  const bow = b.u(at, 9), stern = b.u(at + 9, 9), port = b.u(at + 18, 6), stbd = b.u(at + 24, 6);
  const out = {};
  if (bow !== null && stern !== null && bow + stern) Object.assign(out, { length: bow + stern, to_bow: bow, to_stern: stern });
  if (port !== null && stbd !== null && port + stbd) Object.assign(out, { beam: port + stbd, to_port: port, to_starboard: stbd });
  return out;
}

/** The fields of one (reassembled) AIVDM payload; null for types not decoded. */
export function decode(payload, fill = 0) {
  const b = new Bits(payload, fill);
  const msg = b.u(0, 6), mmsi = b.u(8, 30);
  if (msg === null || mmsi === null) throw new Error("AIS payload too short");
  const f = { mmsi, msg_type: msg };
  const set = (k, v) => { if (v !== null && v !== undefined && v !== 0) f[k] = v; };
  if (msg >= 1 && msg <= 3) {
    f.class = "A";
    const st = b.u(38, 4);
    if (st !== null && st < NAV_STATUS.length) f.nav_status = NAV_STATUS[st];
    Object.assign(f, pos(b, 61, 89), motion(b, 50, 116, 128));
  } else if (msg === 18 || msg === 19) {
    f.class = "B";
    Object.assign(f, pos(b, 57, 85), motion(b, 46, 112, 124));
    if (msg === 19) { set("name", b.text(143, 20)); set("ship_type", b.u(263, 8)); Object.assign(f, dims(b, 271)); }
  } else if (msg === 5) {
    f.class = "A";
    set("call_sign", b.text(70, 7));
    set("name", b.text(112, 20));
    set("ship_type", b.u(232, 8));
    Object.assign(f, dims(b, 240));
    const d = b.u(294, 8);
    if (d) f.draught = d / 10;
    set("destination", b.text(302, 20));
  } else if (msg === 24) {
    f.class = "B";
    const part = b.u(38, 2);
    if (part === 0) set("name", b.text(40, 20));
    else if (part === 1) { set("ship_type", b.u(40, 8)); set("call_sign", b.text(90, 7)); Object.assign(f, dims(b, 132)); }
  } else if (msg === 21) {
    f.class = "AtoN";
    set("name", b.text(43, 20));
    Object.assign(f, pos(b, 164, 192));
  } else return null;
  return f;
}

export function shipTypeText(t) {
  if (!t) return null;
  const named = { 30: "fishing", 31: "towing", 32: "towing", 33: "dredging", 34: "diving", 35: "military", 36: "sailing",
    37: "pleasure craft", 50: "pilot", 51: "search and rescue", 52: "tug", 53: "port tender", 55: "law enforcement", 58: "medical" };
  return named[t] ?? { 2: "wing in ground", 4: "high speed craft", 6: "passenger", 7: "cargo", 8: "tanker", 9: "other" }[Math.floor(t / 10)] ?? null;
}

// --- encoding (the simulator) ---
class Writer {
  constructor() { this.bits = ""; }
  u(v, len) {
    const m = 2 ** len;
    this.bits += (((Math.round(v) % m) + m) % m).toString(2).padStart(len, "0");
    return this;
  }
  text(s, chars) {
    for (const c of s.toUpperCase().slice(0, chars).padEnd(chars, "@")) this.u(Math.max(0, SIXBIT.indexOf(c)), 6);
    return this;
  }
  payload() {
    const fill = (6 - (this.bits.length % 6)) % 6;
    const bits = this.bits + "0".repeat(fill);
    let out = "";
    for (let i = 0; i < bits.length; i += 6) {
      const v = parseInt(bits.slice(i, i + 6), 2);
      out += String.fromCharCode(v < 40 ? v + 48 : v + 56);
    }
    return [out, fill];
  }
}

export function encodePosition(mmsi, lat, lon, sog, cog, heading, { classB = false, status = 0 } = {}) {
  const w = new Writer();
  const hdg = heading === null || heading === undefined ? 511 : Math.round(heading) % 360;
  const lonI = Math.round(lon * 600000), latI = Math.round(lat * 600000);
  const sogI = Math.min(Math.round(sog * 10), 1022), cogI = Math.round(cog * 10) % 3600;
  if (classB) {
    w.u(18, 6).u(0, 2).u(mmsi, 30).u(0, 8).u(sogI, 10).u(1, 1).u(lonI, 28).u(latI, 27);
    w.u(cogI, 12).u(hdg, 9).u(60, 6).u(0, 2).u(1, 1).u(0, 1).u(0, 1).u(0, 1).u(0, 1).u(0, 1).u(0, 20);
  } else {
    w.u(1, 6).u(0, 2).u(mmsi, 30).u(status, 4).u(-128, 8).u(sogI, 10).u(1, 1);
    w.u(lonI, 28).u(latI, 27).u(cogI, 12).u(hdg, 9).u(60, 6).u(0, 2).u(0, 3).u(0, 1).u(0, 19);
  }
  return w.payload();
}
export const encodeStaticB = (mmsi, name) => new Writer().u(24, 6).u(0, 2).u(mmsi, 30).u(0, 2).text(name, 20).payload();
export function encodeStaticA(mmsi, name, callSign, shipType, length, beam, destination) {
  const w = new Writer().u(5, 6).u(0, 2).u(mmsi, 30).u(0, 2).u(0, 30).text(callSign, 7);
  w.text(name, 20).u(shipType, 8).u(Math.floor(length / 2), 9).u(length - Math.floor(length / 2), 9);
  w.u(Math.floor(beam / 2), 6).u(beam - Math.floor(beam / 2), 6).u(1, 4).u(0, 20).u(50, 8).text(destination, 20).u(0, 1).u(0, 1);
  return w.payload();
}
/** !AIVDM sentence bodies (without "!" and checksum), at most 60 payload characters each. */
export function vdmSentences(payload, fill, seq = 0) {
  const parts = [];
  for (let i = 0; i < payload.length; i += 60) parts.push(payload.slice(i, i + 60));
  if (!parts.length) parts.push("");
  const n = parts.length;
  return parts.map((p, i) => `AIVDM,${n},${i + 1},${n > 1 ? seq : ""},A,${p},${i + 1 === n ? fill : 0}`);
}

// --- the vessels around ---
const LOST_AFTER_S = 180, FORGET_AFTER_S = 600;

export function cpaTcpa([lat0, lon0, cog0, sog0], [lat1, lon1, cog1, sog1]) {
  if ([cog0, sog0, cog1, sog1].some((v) => v === null || v === undefined)) return [null, null];
  const k = Math.cos((lat0 * Math.PI) / 180);
  const px = (lon1 - lon0) * 60 * k, py = (lat1 - lat0) * 60;
  const vel = (c, s) => [s * Math.sin((c * Math.PI) / 180), s * Math.cos((c * Math.PI) / 180)];
  const [ox, oy] = vel(cog0, sog0), [tx, ty] = vel(cog1, sog1);
  const vx = tx - ox, vy = ty - oy, v2 = vx * vx + vy * vy;
  if (v2 < 1e-9) return [Math.hypot(px, py), null];
  const t = -(px * vx + py * vy) / v2;
  if (t < 0) return [Math.hypot(px, py), t * 60];
  return [Math.hypot(px + vx * t, py + vy * t), t * 60];
}

export class AisTargets {
  constructor() { this.targets = new Map(); }

  update(fields, received, source) {
    const mmsi = fields.mmsi;
    if (!Number.isInteger(mmsi) || mmsi <= 0) return;
    if (!this.targets.has(mmsi)) this.targets.set(mmsi, { mmsi });
    const t = this.targets.get(mmsi);
    for (const [k, v] of Object.entries(fields)) if (v !== null && v !== undefined && k !== "msg_type") t[k] = v;
    t.source = source;
    t.received = received;
    if ("lat" in fields) t.pos_received = received;
  }

  snapshot(now, own, cpaLimit, tcpaLimit) {
    for (const [m, t] of this.targets) if ((now - t.received) / 1000 > FORGET_AFTER_S) this.targets.delete(m);
    const out = [];
    for (const t of this.targets.values()) {
      if (t.lat === undefined || t.lon === undefined) continue;
      const age = (now - t.pos_received) / 1000;
      const { received, pos_received, ...item } = t; // eslint-disable-line no-unused-vars
      Object.assign(item, { age_s: Math.round(age * 10) / 10, lost: age > LOST_AFTER_S, ship_type_text: shipTypeText(t.ship_type),
        range: null, bearing: null, cpa: null, tcpa: null, danger: false });
      if (own?.lat != null && own?.lon != null) {
        item.range = distanceNm(own.lat, own.lon, t.lat, t.lon);
        item.bearing = bearingDeg(own.lat, own.lon, t.lat, t.lon);
        if (t.class !== "AtoN" && !item.lost) {
          const [cpa, tcpa] = cpaTcpa([own.lat, own.lon, own.cog, own.sog], [t.lat, t.lon, t.cog, t.sog]);
          Object.assign(item, { cpa, tcpa, danger: cpa !== null && tcpa !== null && cpa < cpaLimit && tcpa >= 0 && tcpa < tcpaLimit });
        }
      }
      out.push(item);
    }
    out.sort((a, b) => (a.range === null) - (b.range === null) || (a.range || 0) - (b.range || 0));
    return out;
  }

  static alarms(targets) {
    return targets.filter((t) => t.danger).map((t) => ({
      id: `ais-${t.mmsi}`, text: `AIS ${t.name || `MMSI ${t.mmsi}`}: CPA ${t.cpa.toFixed(2)} nm in ${t.tcpa.toFixed(0)} min`,
    }));
  }
}
