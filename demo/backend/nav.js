// Navigation state, latest values, depth despiking and source health for the browser
// demo: ports of core/nav.py, core/latest.py, core/despike.py and core/health.py.
import { isoformat, navigate } from "./route.js";

export const DEFAULT_STALE_AFTER = 5.0;

/** The most recent value per channel ("source.field"), in the order first seen. */
export class LatestValues {
  constructor() { this.values = new Map(); }
  update(s) {
    for (const [name, value] of Object.entries(s.fields)) {
      this.values.set(`${s.source}.${name}`, { value, received: s.received, unit: s.units[name] ?? null,
        quality: s.flags.includes(name) ? "suspect" : s.quality });
    }
  }
  get(ch) { return this.values.get(ch); }
  names() { return [...this.values.keys()]; }
  drop(source) { for (const k of this.names()) if (k.startsWith(`${source}.`)) this.values.delete(k); }
  toDict(prefix = "") {
    const out = {};
    for (const [k, v] of this.values) {
      if (k.startsWith(prefix)) out[k] = { value: v.value, received: isoformat(v.received), unit: v.unit, quality: v.quality };
    }
    return out;
  }
}

// --- despike (core/despike.py) ---
export class SpikeFilter {
  constructor(jump = 8.0, rate = 2.0, confirm = 10.0) {
    Object.assign(this, { jump, rate, confirm, good: null, last: null, pending: [] });
  }
  allowed(dt) { return this.jump + this.rate * Math.max(0, dt); }
  check(t, v) {
    if (this.last && t <= this.last[0]) return this.last[1];
    const kept = this._check(t, v);
    this.last = [t, kept];
    return kept;
  }
  _check(t, v) {
    if (!this.good || Math.abs(v - this.good[1]) <= this.allowed(t - this.good[0])) {
      this.good = [t, v];
      this.pending = [];
      return true;
    }
    if (this.pending.length) {
      const [pt, pv] = this.pending[this.pending.length - 1];
      if (Math.abs(v - pv) > this.allowed(t - pt)) this.pending = [];
    }
    this.pending.push([t, v]);
    if (t - this.pending[0][0] >= this.confirm) {
      this.good = [t, v];
      this.pending = [];
      return true;
    }
    return false;
  }
}

// --- health (core/health.py) ---
export function ageState(age, staleAfter, lostAfter) {
  if (age === null || age === undefined || age > Math.max(lostAfter, staleAfter)) return "failed";
  return age <= staleAfter ? "ok" : "stale";
}

export class SourceHealth {
  constructor(name, kind, parser, staleAfter) {
    Object.assign(this, { name, kind, parser, staleAfter, state: "starting", messages: 0, parse_errors: 0, restarts: 0,
      rate_hz: 0, last_received: null, last_error: null, rejected: 0, last_rejected: null });
    this.lastMessage = null;
    this.started = performance.now();
    this.window = [];
  }
  onStart() { this.state = "starting"; this.started = performance.now(); }
  onMessage(received) {
    this.messages += 1;
    this.last_received = received;
    this.lastMessage = performance.now();
    if (this.state === "starting" || this.state === "stale") this.state = "ok";
  }
  onError(error) { this.state = "failed"; this.last_error = error; }
  tick() {
    const now = performance.now();
    this.window.push([now, this.messages]);
    if (this.window.length > 11) this.window.shift();
    const [t0, n0] = this.window[0];
    if (now > t0) this.rate_hz = ((this.messages - n0) / (now - t0)) * 1000;
    if (this.state === "ok" || this.state === "starting") {
      const last = this.lastMessage ?? this.started;
      if (ageState((now - last) / 1000, this.staleAfter, Infinity) !== "ok") this.state = "stale";
    }
  }
  toDict() {
    return { name: this.name, kind: this.kind, parser: this.parser, state: this.state, messages: this.messages,
      parse_errors: this.parse_errors, restarts: this.restarts, rate_hz: Math.round(this.rate_hz * 100) / 100,
      last_received: this.last_received ? isoformat(this.last_received) : null, last_error: this.last_error,
      rejected: this.rejected, last_rejected: this.last_rejected };
  }
}

// --- navigation state (core/nav.py) ---
function resolve(latest, ref, now, maxAge) {
  if (!ref) return null;
  const sign = ref.startsWith("-") ? -1 : 1;
  const ch = latest.get(ref.replace(/^-+/, ""));
  if (!ch || ch.quality === "bad" || typeof ch.value !== "number" || !Number.isFinite(ch.value)) return null;
  if ((now - ch.received) / 1000 > maxAge) return null;
  return sign * ch.value;
}

export function anySource(latest, ref, now, maxAge, sources) {
  if (!ref || !ref.replace(/^-+/, "").startsWith("*.")) return ref;
  const sign = ref.startsWith("-") ? "-" : "", field = ref.replace(/^-+/, "").slice(2);
  const names = sources ?? latest.names().filter((k) => k.endsWith(`.${field}`)).map((k) => k.slice(0, k.lastIndexOf(".")));
  const found = names.map((n) => `${sign}${n}.${field}`).filter((c) => latest.get(c.replace(/^-+/, "")));
  for (const c of found) if (resolve(latest, c, now, maxAge) !== null) return c;
  return found[0] ?? null;
}

export function trueWind(awa, aws, speed, heading) {
  if (awa === null || aws === null || awa === undefined || aws === undefined) return { angle: null, speed: null, direction: null };
  const v = speed || 0, a = (awa * Math.PI) / 180;
  const x = aws * Math.cos(a) - v, y = aws * Math.sin(a);
  const tws = Math.hypot(x, y);
  const twa = tws > 1e-9 ? (Math.atan2(y, x) * 180) / Math.PI : 0;
  const direction = heading === null || heading === undefined ? null : (((heading + twa) % 360) + 360) % 360;
  return { angle: twa, speed: tws, direction };
}

export class NavTracker {
  constructor() {
    this.track = []; // [Date, lat, lon, sog]
    this.lastFix = null;
    this.state = {};
    this.depthFilter = new SpikeFilter();
  }

  addTrack(fix, lat, lon, v) {
    if (!fix || +fix === +this.lastFix || lat === null || lon === null || !Number.isFinite(lat) || !Number.isFinite(lon)) return;
    this.lastFix = fix;
    this.track.push([fix, lat, lon, v]);
  }

  /** route: the points of the active route (a go-to: start and target); leg: the point steered for. */
  update(latest, s, boat, now, { route = null, leg = 1, staleAfter = () => DEFAULT_STALE_AFTER, sources = null } = {}) {
    const refs = { ...(boat?.channels || {}) };
    refs.lat = anySource(latest, refs.lat, now, s.max_age_s, sources);
    if ((refs.lon || "").replace(/^-+/, "").startsWith("*.") && refs.lat) {
      const l = refs.lat.replace(/^-+/, "");
      refs.lon = `${l.slice(0, l.lastIndexOf("."))}.lon`;
    }
    for (const k of Object.keys(refs)) refs[k] = anySource(latest, refs[k], now, s.max_age_s, sources);
    const get = (k) => resolve(latest, refs[k], now, s.max_age_s);
    const fixTime = (ref) => (ref ? latest.get(ref.replace(/^-+/, ""))?.received ?? null : null);

    const lat = get("lat"), lon = get("lon"), heading = get("heading"), cog = get("cog"), sog = get("sog"), stw = get("stw");
    const fix = fixTime(refs.lat);
    let depth = get("depth"), outlier = null;
    const depthFix = fixTime(refs.depth);
    if (depth !== null && depthFix && !this.depthFilter.check(depthFix / 1000, depth)) {
      outlier = depth;
      depth = this.depthFilter.good ? this.depthFilter.good[1] : null;
    }
    const transducer = boat ? boat.transducer_offset.down : 0, draft = boat ? boat.draft : 0;
    const water = depth === null ? null : depth + transducer;
    const underKeel = water === null ? null : water - draft;
    const awa = get("wind_angle"), aws = get("wind_speed");
    const tw = trueWind(awa, aws, stw || sog, heading || cog);
    const wind = { apparent_angle: awa === null ? null : ((((awa + 180) % 360) + 360) % 360) - 180, apparent_speed: aws,
      true_angle: tw.angle, true_speed: tw.speed, true_direction: tw.direction };
    this.addTrack(fix, lat, lon, sog);
    const age = fix ? (now - fix) / 1000 : null;
    const stale = refs.lat ? staleAfter(refs.lat.replace(/^-+/, "")) : DEFAULT_STALE_AFTER;

    let navigation = null;
    if (route && route.length >= 2) [navigation] = navigate(route, leg, lat, lon, cog, sog, now, s.arrival_radius_nm);
    const alarms = [];
    if (underKeel !== null && underKeel < s.shallow_alarm_m) alarms.push({ id: "shallow", text: `Shallow: ${underKeel.toFixed(1)} m under the keel` });
    if (lat === null && fix) alarms.push({ id: "position", text: "No current position" });
    if (navigation?.finished) alarms.push({ id: "arrived", text: `Arrived at ${navigation.to}` });

    this.state = {
      time: isoformat(now),
      boat: { id: boat?.id ?? null, lat, lon, heading, cog, sog, stw, depth, depth_outlier: outlier, water_depth: water,
        depth_under_keel: underKeel, wind, water_temp: get("water_temp") },
      fix: fix ? isoformat(fix) : null,
      fix_state: ageState(age, stale, s.max_age_s),
      navigation,
      alarms,
    };
    return this.state;
  }

  tracks(since) {
    return { boat: this.track.filter((p) => p[0] >= since).map(([t, lat, lon, v]) => [isoformat(t), lat, lon, v]) };
  }

  prune(minutes, now) {
    const cutoff = now - minutes * 60e3;
    let i = 0;
    while (i < this.track.length && this.track[i][0] < cutoff) i++;
    if (i) this.track.splice(0, i);
  }
}
