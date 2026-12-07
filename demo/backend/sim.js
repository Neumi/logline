// The simulated boat for the browser demo: a port of src/logline/sources/simulator.py.
// One source per device (sim-gps, sim-compass, sim-echosounder, sim-log, sim-wind,
// sim-ais) or all in one (sim-boat), each sending NMEA 0183 text as the real devices do.
// Driven by wall-clock time, so every page shows the boat at the same place.
import { encodePosition, encodeStaticA, encodeStaticB, vdmSentences } from "./ais.js";
import { buildSentence, checksum } from "./nmea.js";

const M_PER_NM = 1852;
const VARIATION = 2.5;
const rad = (d) => (d * Math.PI) / 180;
const deg = (r) => (r * 180) / Math.PI;
const mod = (a, n) => ((a % n) + n) % n;

export const BOAT_DEFAULTS = { lat: 54.5, lon: 10.25, speed_kn: 5.5, loop_nm: 1.5, wind_from: 240, wind_kn: 12 };

export const fromEnu = (lat0, lon0, e, n) => [lat0 + n / 111320, lon0 + e / (111320 * Math.cos(rad(lat0)))];

export function boatState(t, o) {
  const side = o.loop_nm * M_PER_NM;
  const corners = [[-side, -side / 2], [-side, side / 2], [side, side / 2], [side, -side / 2]];
  const legs = corners.map((a, i) => [a, corners[(i + 1) % 4]]);
  const lengths = legs.map(([a, b]) => Math.hypot(b[0] - a[0], b[1] - a[1]));
  let s = mod((t * o.speed_kn * M_PER_NM) / 3600, lengths.reduce((x, y) => x + y));
  let e = 0, n = 0, cog = 0;
  for (let i = 0; i < 4; i++) {
    const [a, b] = legs[i];
    if (s <= lengths[i] || i === 3) {
      const f = s / lengths[i];
      e = a[0] + (b[0] - a[0]) * f;
      n = a[1] + (b[1] - a[1]) * f;
      cog = mod(deg(Math.atan2(b[0] - a[0], b[1] - a[1])), 360);
      break;
    }
    s -= lengths[i];
  }
  const [lat, lon] = fromEnu(o.lat, o.lon, e, n);
  const sog = o.speed_kn * (1 + 0.04 * Math.sin(t / 37));
  const windFrom = mod(o.wind_from + 10 * Math.sin(t / 600), 360);
  const tws = o.wind_kn * (1 + 0.2 * Math.sin(t / 90) + 0.1 * Math.sin(t / 13));
  const twaCog = mod(windFrom - cog + 180, 360) - 180;
  const heading = mod(cog + (twaCog > 0 ? 3 : -3), 360);
  const stw = sog * 0.97;
  const twa = rad(mod(windFrom - heading, 360));
  const x = tws * Math.cos(twa) + stw, y = tws * Math.sin(twa);
  return {
    lat, lon, cog, sog, heading, stw,
    depth: 2.5 + 14 * (0.5 + 0.5 * Math.sin(e / 420) * Math.cos(n / 310)),
    awa: mod(deg(Math.atan2(y, x)), 360), aws: Math.hypot(x, y),
    water_temp: 14.5 + Math.sin(t / 3600),
  };
}

// --- noise ---
export function rng(seed) {
  let a = seed === null || seed === undefined ? (Math.random() * 2 ** 32) >>> 0 : seed >>> 0;
  const next = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  return { gauss: (mu, sigma) => mu + sigma * Math.sqrt(-2 * Math.log(1 - next())) * Math.cos(2 * Math.PI * next()) };
}

export function withNoise(b, r) {
  const g = r.gauss;
  return { ...b, cog: mod(b.cog + g(0, 1), 360), sog: Math.max(0, b.sog + g(0, 0.08)), heading: mod(b.heading + g(0, 0.7), 360),
    stw: Math.max(0, b.stw + g(0, 0.08)), depth: Math.max(0.3, b.depth + g(0, 0.1)), awa: mod(b.awa + g(0, 2), 360),
    aws: Math.max(0, b.aws + g(0, 0.4)) };
}

// --- sentences ---
const f = (v, d, w = 0) => v.toFixed(d).padStart(w, "0");
function latField(v) {
  const a = Math.abs(v), d = Math.floor(a);
  return [`${String(d).padStart(2, "0")}${f((a - d) * 60, 4, 7)}`, v >= 0 ? "N" : "S"];
}
function lonField(v) {
  const a = Math.abs(v), d = Math.floor(a);
  return [`${String(d).padStart(3, "0")}${f((a - d) * 60, 4, 7)}`, v >= 0 ? "E" : "W"];
}
const p2 = (n) => String(n).padStart(2, "0");
const hms = (t) => `${p2(t.getUTCHours())}${p2(t.getUTCMinutes())}${p2(t.getUTCSeconds())}.${p2(Math.floor(t.getUTCMilliseconds() / 10))}`;

export function gpsSentences(now, b) {
  const [la, ns] = latField(b.lat), [lo, ew] = lonField(b.lon), t = hms(now);
  const dd = p2(now.getUTCDate()), mm = p2(now.getUTCMonth() + 1), yyyy = now.getUTCFullYear();
  return [
    buildSentence(`GPZDA,${t},${dd},${mm},${yyyy},00,00`),
    buildSentence(`GPRMC,${t},A,${la},${ns},${lo},${ew},${f(b.sog, 2)},${f(b.cog, 1)},${dd}${mm}${String(yyyy).slice(2)},${f(VARIATION, 1)},E,A`),
    buildSentence(`GPGGA,${t},${la},${ns},${lo},${ew},1,10,0.9,2.0,M,40.0,M,,`),
    buildSentence(`GPVTG,${f(b.cog, 1)},T,${f(mod(b.cog - VARIATION, 360), 1)},M,${f(b.sog, 2)},N,${f(b.sog * 1.852, 2)},K,A`),
  ];
}
export const compassSentences = (b) => [
  buildSentence(`HCHDG,${f(mod(b.heading - VARIATION, 360), 1)},0.0,E,${f(VARIATION, 1)},E`),
  buildSentence(`HEHDT,${f(b.heading, 1)},T`),
];
export const echosounderSentences = (b) => [buildSentence(`SDDPT,${f(b.depth, 1)},0.5`), buildSentence(`YXMTW,${f(b.water_temp, 1)},C`)];
export const logSentences = (b) =>
  [buildSentence(`VWVHW,${f(b.heading, 1)},T,${f(mod(b.heading - VARIATION, 360), 1)},M,${f(b.stw, 2)},N,${f(b.stw * 1.852, 2)},K`)];
export const windSentences = (b) => [buildSentence(`IIMWV,${f(b.awa, 1)},R,${f(b.aws, 1)},N,A`)];

// --- AIS vessels ---
export const SIM_VESSELS = [
  { mmsi: 211000001, name: "FERRY KIELER FOERDE", classB: false, shipType: 60, length: 70, status: 0 },
  { mmsi: 211000002, name: "SEA BREEZE", classB: true, shipType: 36, length: 11, status: 0 },
  { mmsi: 211000003, name: "NORDIC TRADER", classB: false, shipType: 70, length: 140, status: 0 },
  { mmsi: 211000004, name: "ANKERLIEGER", classB: true, shipType: 37, length: 9, status: 1 },
];

export function aisState(t, o, i) {
  const side = o.loop_nm * M_PER_NM;
  let e, n, cog, sog;
  if (i === 0) {
    const span = 4 * side, s = mod((t * 12 * M_PER_NM) / 3600, 2 * span);
    n = -span / 2 + (s < span ? s : 2 * span - s);
    [cog, e, sog] = [s < span ? 0 : 180, side * 0.3, 12];
  } else if (i === 1) {
    const r = side * 0.8, a = (t * 5 * M_PER_NM) / 3600 / r;
    [e, n, cog, sog] = [side * 1.6 + r * Math.cos(a), r * Math.sin(a), mod(deg(-a), 360), 5];
  } else if (i === 2) {
    const span = 12 * side, s = mod((t * 14 * M_PER_NM) / 3600, span);
    [e, n, cog, sog] = [span / 2 - s, side * 1.4, 270, 14];
  } else {
    [e, n, cog, sog] = [-side * 1.4, side * 0.9, mod(t / 30, 360), 0];
  }
  return [...fromEnu(o.lat, o.lon, e, n), cog, sog];
}

export function aisSentences(t, o) {
  const out = [], tick = Math.floor(t);
  SIM_VESSELS.forEach((v, i) => {
    if ((tick + i) % 3) return;
    const [lat, lon, cog, sog] = aisState(t, o, i);
    const heading = v.classB && sog === 0 ? null : cog;
    const payloads = [encodePosition(v.mmsi, lat, lon, sog, cog, heading, { classB: v.classB, status: v.status })];
    if ((tick + 3 * i) % 30 < 3) {
      payloads.push(v.classB ? encodeStaticB(v.mmsi, v.name)
        : encodeStaticA(v.mmsi, v.name, `DSIM${i}`, v.shipType, v.length, Math.max(Math.floor(v.length / 6), 4), "KIEL"));
    }
    for (const [payload, fill] of payloads) for (const b of vdmSentences(payload, fill, i % 10)) out.push(`!${b}*${checksum(b)}`);
  });
  return out;
}

// --- the source kinds ---
const DEVICE = { rate_hz: { type: "number", default: 1.0, exclusiveMinimum: 0, maximum: 20, description: "sentences per second" },
  seed: { anyOf: [{ type: "integer" }, { type: "null" }], default: null, description: "for the same noise every time" } };
const LOOP = { lat: { type: "number", default: 54.5, minimum: -80, maximum: 80, description: "centre of the loop" },
  lon: { type: "number", default: 10.25, minimum: -180, maximum: 180, description: "centre of the loop" },
  speed_kn: { type: "number", default: 5.5, exclusiveMinimum: 0, maximum: 40 },
  loop_nm: { type: "number", default: 1.5, exclusiveMinimum: 0.05, maximum: 50, description: "side of the loop" } };
const WIND = { wind_from: { type: "number", default: 240.0, minimum: 0, exclusiveMaximum: 360, description: "true, degrees" },
  wind_kn: { type: "number", default: 12.0, minimum: 0, maximum: 80 } };

/** kind → {title, doc, properties, lines(now, boat-with-noise, t, shared)} */
export const SIM_KINDS = {
  "sim-gps": { title: "simulated GPS receiver", shares: Object.keys(LOOP), properties: { ...DEVICE, ...LOOP },
    doc: "Simulated GPS receiver: position, course and speed over ground, time (RMC, GGA, VTG, ZDA). Its loop (centre, side, speed) is the boat all simulated devices measure. Use with the nmea parser.",
    lines: (now, b) => gpsSentences(now, b) },
  "sim-compass": { title: "simulated compass", properties: { ...DEVICE },
    doc: "Simulated heading sensor (fluxgate compass): magnetic and true heading (HDG, HDT). Use with the nmea parser.",
    lines: (now, b) => compassSentences(b) },
  "sim-echosounder": { title: "simulated echo sounder", properties: { ...DEVICE },
    doc: "Simulated echo sounder: depth below the transducer (DPT) and the water temperature from its transducer (MTW). Use with the nmea parser.",
    lines: (now, b) => echosounderSentences(b) },
  "sim-log": { title: "simulated speed log", properties: { ...DEVICE },
    doc: "Simulated speed log (paddle wheel): speed through the water (VHW). Use with the nmea parser.",
    lines: (now, b) => logSentences(b) },
  "sim-wind": { title: "simulated wind instrument", shares: Object.keys(WIND), properties: { ...DEVICE, ...WIND },
    doc: "Simulated wind instrument (masthead unit): apparent wind angle and speed (MWV). Its true wind is the wind all simulated devices sail in. Use with the nmea parser.",
    lines: (now, b) => windSentences(b) },
  "sim-ais": { title: "simulated AIS receiver", properties: {}, fixedRate: 1,
    doc: "Simulated AIS receiver: four vessels around the simulated boat (!AIVDM), a ferry crossing, a yacht, a freighter and one at anchor. Use with the nmea parser.",
    lines: (now, b, t, shared) => aisSentences(t, shared) },
  "sim-boat": { title: "simulated boat, all devices in one", own: true,
    properties: { ...DEVICE, ...LOOP, ...WIND, ais_targets: { type: "boolean", default: true, description: "simulate AIS vessels around" } },
    doc: "A simulated boat sailing a loop: all instruments in one, as a multiplexer sends them (NMEA 0183, with AIS). For separate devices use the sim-gps, sim-compass, … kinds. Use with the nmea parser.",
    lines: (now, b, t, shared, o) => [...gpsSentences(now, b), ...compassSentences(b), ...echosounderSentences(b), ...windSentences(b),
      ...logSentences(b), ...(o.ais_targets ? aisSentences(t, shared) : [])] },
};

/** The boat all simulated devices measure: the loop from the first sim-gps, the wind from the first sim-wind. */
export function sharedBoat(configs) {
  const o = { ...BOAT_DEFAULTS };
  for (const kind of ["sim-gps", "sim-wind"]) {
    const c = configs.find((x) => x.kind === kind && x.enabled !== false);
    if (c) for (const k of SIM_KINDS[kind].shares) if (c.options?.[k] !== undefined) o[k] = c.options[k];
  }
  return o;
}

/** A running simulated device: emit(text, Date) at its rate. */
export class SimSource {
  constructor(config, shared) {
    this.config = config;
    this.def = SIM_KINDS[config.kind];
    this.options = config.options || {};
    this.shared = this.def.own ? { ...BOAT_DEFAULTS, ...this.options } : shared;
    this.rng = rng(this.options.seed);
    this.timer = null;
  }
  get periodMs() { return 1000 / (this.def.fixedRate || this.options.rate_hz || 1); }
  /** The text the device sends at time now (Date); "" when nothing. */
  text(now) {
    const t = now / 1000;
    const b = withNoise(boatState(t, this.shared), this.rng);
    return this.def.lines(now, b, t, this.shared, this.options).join("\r\n");
  }
  start(emit) {
    const loop = () => {
      const now = new Date();
      const text = this.text(now);
      if (text) emit(text, now);
    };
    loop();
    this.timer = setInterval(loop, this.periodMs);
  }
  stop() { clearInterval(this.timer); this.timer = null; }
  status() { return {}; }
}
