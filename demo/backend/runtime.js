// The demo's stand-in for core/runtime.py: runs the data sources (simulated devices,
// Web Serial ports), parses what they send, keeps the latest values, history, the
// navigation state and the AIS targets, and publishes it all to the page.
import { AisTargets } from "./ais.js";
import { History } from "./history.js";
import { LatestValues, NavTracker, SourceHealth, DEFAULT_STALE_AFTER } from "./nav.js";
import { NmeaParser } from "./nmea.js";
import { isoformat } from "./route.js";
import { optionsSchema, validate } from "./schema.js";
import { SIM_KINDS, SimSource, sharedBoat } from "./sim.js";
import { Records, Store } from "./store.js";
import { WEBSERIAL_KIND, WebSerialSource } from "./webserial.js";

export const BACKFILL_MIN = 60; // the history and track a page starts with
const TRACE_LEN = 200;
const BACKOFF_MIN = 1000, BACKOFF_MAX = 30000;

export class HttpError extends Error {
  constructor(status, detail) { super(typeof detail === "string" ? detail : JSON.stringify(detail)); this.status = status; this.detail = detail; }
}

export class Runtime {
  constructor(fixtures, store = new Store()) {
    this.fx = fixtures;
    this.store = store;
    this.records = new Records(store);
    this.latest = new LatestValues();
    this.history = new History();
    this.nav = new NavTracker();
    this.ais = new AisTargets();
    this.aisState = [];
    this.pipelines = new Map();
    this.subscribers = new Set();
    this.startedAt = new Date();
    this.timers = [];
    this.route = null;
    this.activeName = null;

    const kinds = { webserial: { title: WEBSERIAL_KIND.title, doc: WEBSERIAL_KIND.doc, schema: optionsSchema("WebSerialOptions", WEBSERIAL_KIND.properties) } };
    for (const [k, d] of Object.entries(SIM_KINDS)) kinds[k] = { title: d.title, doc: d.doc, schema: optionsSchema(`${k} options`, d.properties) };
    this.plugins = { sources: kinds, parsers: fixtures.parsers, source_config_schema: fixtures.models.SourceConfig };

    this.navSettings = this.load("nav", fixtures.nav_defaults, fixtures.models.NavSettings);
    this.boats = store.get("boats", fixtures.boats);
    this.active = store.get("active", { kind: null, id: null, leg: 1, reverse: false, started: null, lat: null, lon: null, name: null });
  }

  load(key, fallback, schema) {
    try { return validate(schema, this.store.get(key, fallback)); } catch { return structuredClone(fallback); }
  }

  // --- the bus: the page's live connection ---
  subscribe(fn) { this.subscribers.add(fn); return () => this.subscribers.delete(fn); }
  publish(topic, data) { for (const fn of this.subscribers) fn(topic, data); }

  // --- start ---
  start() {
    const configs = this.load("sources", this.fx.default_sources, { type: "array", items: this.fx.models.SourceConfig });
    for (const c of configs) this.pipelines.set(c.name, this.makePipeline(c));
    this.backfill(BACKFILL_MIN);
    this.loadActive();
    for (const p of this.pipelines.values()) this.startPipeline(p);
    this.every(1000, () => { for (const p of this.pipelines.values()) p.health.tick(); this.publish("health", this.healthReport()); });
    this.every(500, () => this.updateNav());
    this.every(2000, () => this.updateAis());
    this.updateNav();
    this.updateAis();
  }

  every(ms, fn) { this.timers.push(setInterval(() => { try { fn(); } catch (e) { console.error(e); } }, ms)); }

  stop() {
    for (const t of this.timers) clearInterval(t);
    for (const p of this.pipelines.values()) this.stopPipeline(p);
  }

  configs() { return [...this.pipelines.values()].map((p) => p.config); }

  makePipeline(config) {
    const health = new SourceHealth(config.name, config.kind, config.parser, config.stale_after);
    if (!config.enabled) health.state = "disabled";
    const parser = config.parser === "nmea" ? new NmeaParser(config.name, config.parser_options) : null;
    return { config, health, parser, source: null, traces: [], running: false };
  }

  makeSource(config) {
    if (config.kind === "webserial") return new WebSerialSource(config);
    if (SIM_KINDS[config.kind]) return new SimSource(config, sharedBoat(this.configs()));
    throw new HttpError(422, `unknown source kind ${config.kind}`);
  }

  startPipeline(p) {
    if (!p.config.enabled) return;
    p.source = this.makeSource(p.config);
    p.running = true;
    p.health.onStart();
    const emit = (text, received) => this.handleRaw(p, text, received, true);
    if (p.source instanceof SimSource) { p.source.start(emit); return; }
    let backoff = BACKOFF_MIN;
    const run = async () => {
      while (p.running) {
        const started = performance.now();
        try {
          await p.source.run(emit);
          if (!p.running) return;
        } catch (e) {
          if (!p.running) return;
          p.health.onError(e.message || String(e));
        }
        if (performance.now() - started > 60000) backoff = BACKOFF_MIN;
        await new Promise((r) => setTimeout(r, backoff));
        if (!p.running) return;
        p.health.restarts += 1;
        backoff = Math.min(backoff * 2, BACKOFF_MAX);
        p.source = this.makeSource(p.config);
      }
    };
    run();
  }

  stopPipeline(p) {
    p.running = false;
    p.source?.stop();
    p.source = null;
  }

  /** text from a source → health, traces, parsed samples → latest values, history, AIS. */
  handleRaw(p, text, received, live) {
    if (!this.pipelines.has(p.config.name)) return;
    if (live) p.health.onMessage(received);
    const trace = { received, text, bytes: new TextEncoder().encode(text).length, samples: 0, error: null };
    if (live) { p.traces.push(trace); if (p.traces.length > TRACE_LEN) p.traces.shift(); }
    if (!p.parser) return;
    let samples;
    try {
      samples = p.parser.parse(text, received);
    } catch (e) {
      if (live) { p.health.parse_errors += 1; p.health.last_error = `parse: ${e.message}`; }
      trace.error = `${e.name === "Error" ? "ParseError" : e.name}: ${e.message}`;
      return;
    }
    trace.samples = samples.length;
    for (const s of samples) {
      if (s.kind === "ais") {
        if (!this.ownMmsi(s.fields.mmsi)) this.ais.update(s.fields, received, p.config.name);
        continue;
      }
      this.latest.update(s);
      this.history.record(s);
      if (live) this.publish("sample", sampleDict(s));
    }
  }

  ownMmsi(mmsi) {
    const own = this.activeBoat()?.mmsi;
    return !!own && String(mmsi) === own;
  }

  /** The last minutes of the simulated devices, so the history and track are not empty. */
  backfill(minutes) {
    const now = Date.now(), t0 = now - minutes * 60e3;
    const sims = [...this.pipelines.values()].filter((p) => p.config.enabled && SIM_KINDS[p.config.kind]);
    const sources = sims.map((p) => [p, new SimSource(p.config, sharedBoat(this.configs()))]);
    for (let t = t0; t < now; t += 1000) {
      const at = new Date(t);
      for (const [p, src] of sources) {
        const text = src.text(at);
        if (text) this.handleRaw(p, text, at, false);
      }
      if ((t - t0) % 2000 === 0) this.nav.update(this.latest, this.navSettings, this.activeBoat(), at, this.navArgs());
    }
  }

  // --- navigation ---
  activeBoat() { return this.boats.find((b) => b.id === this.navSettings.active_boat) || this.boats[0] || null; }
  staleAfter = (channel) => this.pipelines.get(channel.split(".")[0])?.config.stale_after ?? DEFAULT_STALE_AFTER;
  navArgs() { return { route: this.route, leg: this.active.leg, staleAfter: this.staleAfter, sources: this.configs().map((c) => c.name) }; }

  updateNav() {
    const now = new Date();
    const state = this.nav.update(this.latest, this.navSettings, this.activeBoat(), now, this.navArgs());
    this.nav.prune(this.navSettings.track_minutes, now);
    state.active = { kind: this.active.kind, id: this.active.id, name: this.activeName, reverse: this.active.reverse };
    state.alarms = [...state.alarms, ...AisTargets.alarms(this.aisState)];
    if (state.navigation && state.navigation.leg !== this.active.leg) this.saveActive({ ...this.active, leg: state.navigation.leg });
    this.publish("nav", state);
    return state;
  }

  updateAis() {
    const s = this.navSettings;
    this.aisState = this.ais.snapshot(new Date(), this.nav.state.boat, s.ais_cpa_nm, s.ais_tcpa_min);
    this.publish("ais", this.aisState);
    return this.aisState;
  }

  startPoint() {
    const b = this.nav.state.boat || {};
    return b.lat === null || b.lat === undefined ? { name: "start", lat: 0, lon: 0 } : { name: "start", lat: b.lat, lon: b.lon };
  }

  loadActive() {
    const a = this.active;
    this.route = null;
    this.activeName = null;
    if (a.kind === "position" && a.lat !== null && a.lon !== null) {
      this.activeName = a.name || "position";
      this.route = [this.startPoint(), { name: this.activeName, lat: a.lat, lon: a.lon }];
      return;
    }
    if (!a.kind || !a.id) return;
    let rec = null;
    try { rec = this.records.get(a.id); } catch { /* gone */ }
    if (!rec || rec.void || rec.kind !== a.kind) { this.saveActive(emptyActive()); return; }
    this.activeName = rec.data.name;
    if (a.kind === "route") this.route = a.reverse ? [...rec.data.points].reverse() : rec.data.points;
    else this.route = [this.startPoint(), { name: rec.data.name, lat: rec.data.lat, lon: rec.data.lon }];
  }

  saveActive(active) {
    this.active = active;
    this.store.set("active", active);
    this.publish("settings", { doc: "active" });
  }

  activate(kind, id, leg = 1, reverse = false, point = null) {
    let active;
    const hasFix = this.nav.state.boat?.lat !== null && this.nav.state.boat?.lat !== undefined;
    if (!kind) active = emptyActive();
    else if (kind === "position") {
      if (!hasFix) throw new HttpError(422, "no current position: a go-to starts at the boat");
      active = { ...emptyActive(), kind, lat: point[0], lon: point[1], name: point[2] || "position", started: isoformat(new Date()) };
    } else {
      let rec;
      try { rec = this.records.get(id || ""); } catch { rec = null; }
      if (!rec || rec.kind !== kind || rec.void) throw new HttpError(404, `${kind} '${id}' not found`);
      if (kind === "waypoint" && !hasFix) throw new HttpError(422, "no current position: a go-to starts at the boat");
      if (kind === "route") {
        const n = rec.data.points.length;
        if (!(leg >= 1 && leg < n)) throw new HttpError(422, `leg ${leg}: the route has ${n - 1} legs`);
      }
      active = { ...emptyActive(), kind, id, leg: kind === "route" ? leg : 1, reverse: !!reverse && kind === "route", started: isoformat(new Date()) };
    }
    this.saveActive(active);
    this.loadActive();
    this.updateNav();
    return this.active;
  }

  recordChanged(rec) {
    this.publish("record", { kind: rec.kind, id: rec.id, void: rec.void });
    if (this.active.id === rec.id) this.loadActive();
    return rec;
  }

  // --- settings ---
  setNavSettings(body) {
    const s = validate(this.fx.models.NavSettings, body);
    if (!this.boats.some((b) => b.id === s.active_boat)) throw new HttpError(404, `boat setup '${s.active_boat}' not found`);
    this.navSettings = s;
    this.store.set("nav", s);
    this.publish("settings", { doc: "nav" });
    return s;
  }

  saveBoats(boats) {
    this.boats = boats;
    this.store.set("boats", boats);
    this.publish("settings", { doc: "boats" });
  }

  // --- sources ---
  healthReport() {
    return { server_time: isoformat(new Date()), started_at: isoformat(this.startedAt), version: this.fx.version, mode: "live",
      sources: [...this.pipelines.values()].map((p) => this.sourceSummary(p)), disk: { free_bytes: null, total_bytes: null },
      rawlog_errors: 0, clients: this.subscribers.size };
  }

  sourceSummary(p) {
    return { ...p.health.toDict(), enabled: p.config.enabled, color: this.sourceColor(p.config.name), transport: p.source?.status() ?? {} };
  }

  sourceColor(name) {
    const names = [...this.pipelines.keys()];
    const c = this.pipelines.get(name)?.config.color;
    if (c) return c;
    const i = names.includes(name) ? names.indexOf(name) : names.length;
    return this.fx.palette[i % this.fx.palette.length];
  }

  pipeline(name) {
    const p = this.pipelines.get(name);
    if (!p) throw new HttpError(404, `source '${name}' not found`);
    return p;
  }

  checkSource(body) {
    const c = validate(this.fx.models.SourceConfig, body);
    const kind = this.plugins.sources[c.kind];
    if (!kind) throw new HttpError(422, `unknown source kind '${c.kind}'${["serial", "tcp", "udp", "file", "gpsd", "signalk"].includes(c.kind) ? ": not available in the browser demo (use webserial for a device on a serial port)" : ""}`);
    if (c.parser && !this.plugins.parsers[c.parser]) throw new HttpError(422, `unknown parser '${c.parser}': the browser demo has the nmea parser only`);
    try {
      c.options = validate(kind.schema, c.options);
      if (c.parser) c.parser_options = validate(this.plugins.parsers[c.parser].schema, c.parser_options);
    } catch (e) {
      throw new HttpError(422, `${c.name}: invalid options: ${e.message}`);
    }
    return c;
  }

  saveSources() {
    this.store.set("sources", this.configs());
    this.publish("settings", { doc: "sources" });
  }

  addSource(body) {
    const c = this.checkSource(body);
    if (this.pipelines.has(c.name)) throw new HttpError(422, `a source named '${c.name}' exists`);
    const p = this.makePipeline(c);
    this.pipelines.set(c.name, p);
    this.startPipeline(p);
    this.saveSources();
    this.restartSimsIfShared(c);
  }

  updateSource(name, body) {
    const old = this.pipeline(name);
    const c = this.checkSource(body);
    if (c.name !== name && this.pipelines.has(c.name)) throw new HttpError(422, `a source named '${c.name}' exists`);
    this.stopPipeline(old);
    // keep the position in the list (colours go by position)
    const entries = [...this.pipelines.entries()].map(([k, v]) => (k === name ? [c.name, this.makePipeline(c)] : [k, v]));
    this.pipelines = new Map(entries);
    if (c.name !== name) this.latest.drop(name);
    this.startPipeline(this.pipelines.get(c.name));
    this.saveSources();
    this.restartSimsIfShared(c);
  }

  removeSource(name) {
    const p = this.pipeline(name);
    this.stopPipeline(p);
    this.pipelines.delete(name);
    this.latest.drop(name);
    this.saveSources();
  }

  restartSource(name) {
    const p = this.pipeline(name);
    this.stopPipeline(p);
    p.health.restarts += 1;
    this.startPipeline(p);
  }

  /** The GPS and wind simulators set the boat all simulated devices measure. */
  restartSimsIfShared(c) {
    if (!SIM_KINDS[c.kind]?.shares) return;
    for (const p of this.pipelines.values()) {
      if (p.config.name !== c.name && SIM_KINDS[p.config.kind] && p.running) { this.stopPipeline(p); this.startPipeline(p); }
    }
  }
}

const emptyActive = () => ({ kind: null, id: null, leg: 1, reverse: false, started: null, lat: null, lon: null, name: null });

export const sampleDict = (s) => ({ source: s.source, kind: s.kind, received: isoformat(s.received), time: s.time ? isoformat(s.time) : null,
  fields: { ...s.fields }, units: { ...s.units }, quality: s.quality, flags: [...s.flags] });
