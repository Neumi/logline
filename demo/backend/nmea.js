// NMEA 0183 parser for the browser demo: a port of src/logline/parsers/nmea.py.
// GGA, RMC, VTG, HDT, HDG, DPT, DBT, MWV, MWD, VHW, MTW, XTE, ZDA and !AIVDM (ais.js).
// Talker IDs are ignored; unknown sentence types are skipped.
import { decode as decodeAis } from "./ais.js";

const DEG = "deg";
const TO_KN = { N: 1, K: 1 / 1.852, M: 3600 / 1852 };

export function checksum(body) {
  let x = 0;
  for (let i = 0; i < body.length; i++) x ^= body.charCodeAt(i);
  return x.toString(16).toUpperCase().padStart(2, "0");
}

/** "GPHDT,123.4,T" → "$GPHDT,123.4,T*hh" */
export const buildSentence = (body) => `$${body}*${checksum(body)}`;

export class ParseError extends Error {}

const num = (s) => {
  if (s === undefined || s === "") return null;
  const v = Number(s);
  if (!Number.isFinite(v)) throw new ParseError(`not a number: ${s}`);
  return v;
};
const int = (s) => (s === undefined || s === "" ? null : Math.trunc(num(s)));

function coord(value, hemi) {
  if (!value) return null;
  const v = num(value);
  const deg = Math.floor(v / 100);
  const r = deg + (v - deg * 100) / 60;
  return hemi === "S" || hemi === "W" ? -r : r;
}

function timeOfDay(hms) {
  const sec = Number(hms.slice(4));
  return [Number(hms.slice(0, 2)), Number(hms.slice(2, 4)), Math.floor(sec), Math.round((sec % 1) * 1000)];
}

/** A time-of-day-only sentence: the date from our clock, fixing midnight rollover. */
function onDate(hms, ref) {
  const [h, m, s, ms] = timeOfDay(hms);
  const t = new Date(Date.UTC(ref.getUTCFullYear(), ref.getUTCMonth(), ref.getUTCDate(), h, m, s, ms));
  if (t - ref > 12 * 3600e3) t.setUTCDate(t.getUTCDate() - 1);
  else if (ref - t > 12 * 3600e3) t.setUTCDate(t.getUTCDate() + 1);
  return t;
}

const sample = (source, kind, received, fields, units = {}, extra = {}) =>
  ({ source, kind, received, time: null, fields, units, quality: "good", flags: [], ...extra });

const HANDLERS = {
  GGA(src, f, rx) {
    const lat = coord(f[2], f[3]), lon = coord(f[4], f[5]);
    const fix = int(f[6]) || 0;
    return sample(src, "gga", rx,
      { lat, lon, fix_quality: fix, satellites: int(f[7]), hdop: num(f[8]), altitude: num(f[9]) },
      { lat: DEG, lon: DEG, altitude: "m" },
      { time: f[1] ? onDate(f[1], rx) : null, quality: fix > 0 && lat !== null && lon !== null ? "good" : "bad" });
  },
  RMC(src, f, rx) {
    let time = null;
    if (f[1] && f[9]) {
      const [h, m, s, ms] = timeOfDay(f[1]);
      const d = f[9];
      time = new Date(Date.UTC(2000 + Number(d.slice(4, 6)), Number(d.slice(2, 4)) - 1, Number(d.slice(0, 2)), h, m, s, ms));
    }
    return sample(src, "rmc", rx,
      { lat: coord(f[3], f[4]), lon: coord(f[5], f[6]), sog: num(f[7]), cog: num(f[8]) },
      { lat: DEG, lon: DEG, sog: "kn", cog: DEG }, { time, quality: f[2] === "A" ? "good" : "bad" });
  },
  HDT: (src, f, rx) => sample(src, "hdt", rx, { heading: num(f[1]) }, { heading: DEG }),
  VTG: (src, f, rx) => sample(src, "vtg", rx, { cog: num(f[1]), sog: num(f[5]) }, { cog: DEG, sog: "kn" }),
  ZDA(src, f, rx) {
    const [h, m, s, ms] = timeOfDay(f[1]);
    const time = new Date(Date.UTC(Number(f[4]), Number(f[3]) - 1, Number(f[2]), h, m, s, ms));
    return sample(src, "zda", rx, { clock_offset_s: (rx - time) / 1000 }, { clock_offset_s: "s" }, { time });
  },
  DPT(src, f, rx) {
    const depth = num(f[1]);
    const offset = f.length > 2 ? num(f[2]) : null;
    const water = depth === null ? null : depth + Math.max(offset || 0, 0);
    return sample(src, "dpt", rx, { depth_below_transducer: depth, transducer_offset: offset, water_depth: water },
      { depth_below_transducer: "m", transducer_offset: "m", water_depth: "m" });
  },
  DBT(src, f, rx) {
    let metres = num(f[3]);
    if (metres === null && num(f[1]) !== null) metres = Math.round(num(f[1]) * 0.3048 * 100) / 100;
    return sample(src, "dbt", rx, { depth_below_transducer: metres, water_depth: metres },
      { depth_below_transducer: "m", water_depth: "m" });
  },
  MWV(src, f, rx) {
    const angle = num(f[1]);
    let speed = num(f[3]);
    if (speed !== null) speed *= TO_KN[(f[4] || "").trim().toUpperCase() || "N"] ?? 1;
    const sfx = f[2] === "R" ? "" : "_true";
    const valid = f.length <= 5 || f[5].trim().toUpperCase() !== "V";
    return sample(src, "mwv", rx, { [`wind_angle${sfx}`]: angle, [`wind_speed${sfx}`]: speed },
      { [`wind_angle${sfx}`]: DEG, [`wind_speed${sfx}`]: "kn" }, { quality: valid ? "good" : "bad" });
  },
  MWD: (src, f, rx) => sample(src, "mwd", rx, { wind_direction_true: num(f[1]), wind_speed_true: num(f[5]) },
    { wind_direction_true: DEG, wind_speed_true: "kn" }),
  VHW(src, f, rx) {
    const fields = { stw: num(f[5]) }, units = { stw: "kn" };
    if (f[1]) { fields.heading_vhw = num(f[1]); units.heading_vhw = DEG; }
    return sample(src, "vhw", rx, fields, units);
  },
  MTW: (src, f, rx) => sample(src, "mtw", rx, { water_temp: num(f[1]) }, { water_temp: "°C" }),
  HDG(src, f, rx) {
    const mag = num(f[1]);
    let dev = f.length > 2 ? num(f[2]) : null;
    let vari = f.length > 4 ? num(f[4]) : null;
    if (dev !== null && f[3] === "W") dev = -dev;
    if (vari !== null && f[5] === "W") vari = -vari;
    const fields = { heading_mag: mag }, units = { heading_mag: DEG };
    if (mag !== null && vari !== null) {
      fields.heading_mag_true = (((mag + (dev || 0) + vari) % 360) + 360) % 360;
      units.heading_mag_true = DEG;
    }
    return sample(src, "hdg", rx, fields, units);
  },
  XTE(src, f, rx) {
    let xte = num(f[3]);
    if (xte !== null && f[4] === "L") xte = -xte;
    return sample(src, "xte", rx, { xte }, { xte: "nm" });
  },
};

/** Parses NMEA text of one source; keeps the fragments of multi-sentence AIS messages. */
export class NmeaParser {
  constructor(source, options = {}) {
    this.source = source;
    this.requireChecksum = options.require_checksum ?? true;
    this.only = options.sentences || [];
    this.fragments = new Map();
  }

  /** text, received (Date) → samples; throws the first error if nothing parsed. */
  parse(text, received) {
    const samples = [], errors = [];
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) continue;
      try {
        const s = this.sentence(line, received);
        if (s) samples.push(s);
      } catch (e) { errors.push(e); }
    }
    if (errors.length && !samples.length) throw errors[0];
    return samples;
  }

  sentence(line, received) {
    if (line[0] !== "$" && line[0] !== "!") throw new ParseError(`not an NMEA sentence: ${line.slice(0, 40)}`);
    const star = line.indexOf("*");
    const body = star >= 0 ? line.slice(1, star) : line.slice(1);
    if (star >= 0) {
      if (checksum(body) !== line.slice(star + 1, star + 3).toUpperCase()) throw new ParseError(`checksum mismatch: ${line.slice(0, 80)}`);
    } else if (this.requireChecksum) throw new ParseError(`missing checksum: ${line.slice(0, 80)}`);
    const f = body.split(",");
    const formatter = f[0].startsWith("P") ? f[0] : f[0].slice(2);
    if (this.only.length && !this.only.includes(formatter)) return null;
    if (formatter === "VDM") return this.vdm(f, received, line);
    if (formatter === "VDO") return null;
    const handler = HANDLERS[formatter];
    if (!handler) return null;
    try { return handler(this.source, f, received); }
    catch (e) { throw new ParseError(`bad ${formatter} sentence (${e.message}): ${line.slice(0, 80)}`); }
  }

  vdm(f, received, line) {
    try {
      const count = Number(f[1]), n = Number(f[2]), key = `${f[3]}/${f[4]}`;
      let payload = f[5];
      const fill = Number(f[6] || 0);
      if (count > 1) {
        if (n === 1) this.fragments.set(key, []);
        const parts = this.fragments.get(key);
        if (!parts || parts.length !== n - 1) { this.fragments.delete(key); return null; }
        parts.push(payload);
        if (n < count) {
          if (this.fragments.size > 50) this.fragments.delete(this.fragments.keys().next().value);
          return null;
        }
        payload = parts.join("");
        this.fragments.delete(key);
      }
      const fields = decodeAis(payload, fill);
      return fields ? sample(this.source, "ais", received, fields) : null;
    } catch (e) {
      throw new ParseError(`bad AIS sentence (${e.message}): ${line.slice(0, 80)}`);
    }
  }
}
