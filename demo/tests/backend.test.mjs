// Tests of the demo backend: node --test demo/tests
// The runtime and API tests need demo/_site/demo/fixtures.json (python demo/build.py),
// or LOGLINE_FIXTURES pointing at one; without it they are skipped.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { AisTargets, cpaTcpa, decode, encodePosition, encodeStaticA, encodeStaticB, vdmSentences } from "../backend/ais.js";
import { History } from "../backend/history.js";
import { SpikeFilter, trueWind } from "../backend/nav.js";
import { NmeaParser, buildSentence, checksum } from "../backend/nmea.js";
import { angleDiff, bearingDeg, crossTrackNm, distanceNm, navigate, routeSummary } from "../backend/route.js";
import { validate, ValidationError } from "../backend/schema.js";
import { BOAT_DEFAULTS, SimSource, aisSentences, boatState } from "../backend/sim.js";

const near = (a, b, tol) => assert.ok(Math.abs(a - b) <= tol, `${a} is not within ${tol} of ${b}`);
const T = new Date("2026-07-01T12:00:00Z");

test("route maths agree with core/route.py", () => {
  near(distanceNm(54, 10, 54 + 1 / 60, 10), 1, 1e-3);
  near(bearingDeg(54, 10, 54, 11), 89.6, 0.1);
  near(bearingDeg(0, 10, 0, 9), 270, 1e-9);
  near(angleDiff(10, 350), 20, 1e-9);
  near(angleDiff(350, 10), -20, 1e-9);
  const [xte, along] = crossTrackNm(54.5, 10.02, [54, 10], [55, 10]);
  near(xte, 0.7, 0.02);
  near(along, 30, 0.1);
  const pts = [{ name: "A", lat: 54, lon: 10 }, { name: "B", lat: 54.1, lon: 10 }, { name: "C", lat: 54.1, lon: 10.2 }];
  near(routeSummary({ points: pts }).distance, 13.05, 0.05);
  const [nav, leg] = navigate(pts, 1, 54.05, 10.00285, 0, 6, T, 0.05);
  assert.equal(leg, 1);
  near(nav.dtw, 3, 0.01);
  near(nav.xte, 0.1, 0.005);
  near(nav.steer, -1.9, 0.2);
  assert.ok(nav.eta.startsWith("2026-07-01T12:30"));
  assert.equal(navigate(pts, 1, 54.0995, 10, 0, 6, T, 0.05)[1], 2);
  const [end] = navigate(pts, 2, 54.1, 10.2, 90, 6, T, 0.05);
  assert.ok(end.arrived && end.finished);
});

test("true wind from apparent wind", () => {
  const w = trueWind(0, 16, 6, 90);
  near(w.speed, 10, 1e-9);
  near(w.direction, 90, 1e-9);
  const p = trueWind(315, 10 * Math.SQRT2, 10, 0);
  near(p.angle, -90, 1e-9);
  near(p.direction, 270, 1e-9);
  assert.equal(trueWind(null, 10, 5, 0).speed, null);
});

test("depth despiking keeps a single wild reading out", () => {
  const f = new SpikeFilter();
  assert.ok(f.check(0, 5));
  assert.ok(!f.check(1, 30));
  assert.ok(f.check(2, 5.5));
});

test("NMEA: the simulator's sentences parse into the values it simulated", () => {
  const b = boatState(T / 1000, BOAT_DEFAULTS);
  const src = new SimSource({ kind: "sim-boat", options: { seed: 1, ais_targets: false } }, BOAT_DEFAULTS);
  const parser = new NmeaParser("sim");
  const samples = parser.parse(src.text(T), T);
  const fields = Object.assign({}, ...samples.map((s) => s.fields));
  near(fields.lat, b.lat, 1e-4);
  near(fields.lon, b.lon, 1e-4);
  near(fields.depth_below_transducer, b.depth, 0.6);
  near(fields.water_depth - fields.depth_below_transducer, 0.5, 1e-9);
  near(fields.clock_offset_s, 0, 0.01);
  assert.ok("heading" in fields && "stw" in fields && "wind_angle" in fields && "water_temp" in fields);
  assert.ok(samples.every((s) => s.quality === "good"));
});

test("NMEA: checksums, bad input and options", () => {
  assert.equal(buildSentence("GPHDT,123.4,T"), `$GPHDT,123.4,T*${checksum("GPHDT,123.4,T")}`);
  const p = new NmeaParser("x");
  assert.throws(() => p.parse("$GPHDT,123.4,T*00", T), /checksum/);
  assert.throws(() => p.parse("$GPHDT,123.4,T", T), /missing checksum/);
  assert.equal(new NmeaParser("x", { require_checksum: false }).parse("$GPHDT,123.4,T", T)[0].fields.heading, 123.4);
  assert.throws(() => p.parse("hello", T), /not an NMEA sentence/);
  const v = new NmeaParser("x").parse(buildSentence("IIMWV,45.0,T,10.0,M,V"), T)[0];
  near(v.fields.wind_speed_true, 10 * 3600 / 1852, 1e-9);
  assert.equal(v.quality, "bad");
  assert.deepEqual(new NmeaParser("x", { sentences: ["HDT"] }).parse(buildSentence("GPVTG,1,T,,M,2,N,,K,A"), T), []);
});

test("AIS: encoded messages decode again, also in two fragments", () => {
  const [pl, fill] = encodePosition(211000001, 54.51, 10.3, 12.3, 181.5, 182);
  const f = decode(pl, fill);
  assert.equal(f.mmsi, 211000001);
  near(f.lat, 54.51, 1e-5);
  near(f.lon, 10.3, 1e-5);
  assert.equal(f.sog, 12.3);
  assert.equal(f.cog, 181.5);
  assert.equal(f.heading, 182);
  const b = decode(...encodePosition(211000002, 54.4, 10.2, 5, 90, null, { classB: true }));
  assert.equal(b.class, "B");
  assert.equal(b.heading, undefined);
  assert.equal(decode(...encodeStaticB(211000002, "SEA BREEZE")).name, "SEA BREEZE");
  const [sp, sf] = encodeStaticA(211000003, "NORDIC TRADER", "DSIM2", 70, 140, 23, "KIEL");
  const parts = vdmSentences(sp, sf, 3);
  assert.equal(parts.length, 2);
  const parser = new NmeaParser("ais");
  const out = parser.parse(parts.map((x) => `!${x}*${checksum(x)}`).join("\r\n"), T);
  assert.equal(out.length, 1);
  assert.equal(out[0].fields.name, "NORDIC TRADER");
  assert.equal(out[0].fields.length, 140);
  assert.equal(out[0].fields.destination, "KIEL");
});

test("AIS: the simulated vessels appear with range and CPA", () => {
  const targets = new AisTargets();
  const parser = new NmeaParser("ais");
  for (let s = 0; s < 31; s++) {
    const at = new Date(+T + s * 1000);
    const lines = aisSentences(at / 1000, BOAT_DEFAULTS);
    if (!lines.length) continue;
    for (const x of parser.parse(lines.join("\r\n"), at)) targets.update(x.fields, at, "ais");
  }
  const own = { lat: 54.5, lon: 10.25, cog: 0, sog: 5 };
  const snap = targets.snapshot(new Date(+T + 31000), own, 0.5, 20);
  assert.equal(snap.length, 4);
  assert.ok(snap.every((t, i) => i === 0 || t.range >= snap[i - 1].range));
  assert.equal(snap.find((t) => t.mmsi === 211000004).sog, 0); // class B: no navigation status
  const [cpa, tcpa] = cpaTcpa([54, 10, 0, 6], [54.1, 10, 180, 6]);
  near(cpa, 0, 1e-6);
  near(tcpa, 30, 0.1);
});

test("history: one-second buckets, wider buckets on query", () => {
  const h = new History();
  for (let s = 0; s < 120; s++) h.record({ source: "a", received: 1e12 + s * 500, quality: "good", fields: { x: s }, units: { x: "m" } });
  const q = h.query(["a.x", "a.none"], 1e9, 1e9 + 60, 6);
  assert.equal(q.step, 10);
  assert.equal(q.series["a.x"].t.length, 6);
  assert.equal(q.series["a.x"].lo[0], 0);
  assert.equal(q.series["a.x"].hi[0], 19);
  assert.deepEqual(q.series["a.none"].t, []);
});

test("schema checks: defaults, limits, extra fields", () => {
  const schema = { type: "object", additionalProperties: false, required: ["name"], $defs: { P: { type: "object", properties: { lat: { type: "number", minimum: -90, maximum: 90 } }, required: ["lat"] } },
    properties: { name: { type: "string", minLength: 1 }, symbol: { enum: ["mark", "anchor"], default: "mark" }, points: { type: "array", items: { $ref: "#/$defs/P" }, minItems: 2 } } };
  assert.deepEqual(validate(schema, { name: "A", points: [{ lat: 1 }, { lat: 2 }] }), { name: "A", symbol: "mark", points: [{ lat: 1 }, { lat: 2 }] });
  assert.throws(() => validate(schema, { name: "A", points: [{ lat: 91 }, { lat: 2 }] }), (e) => e instanceof ValidationError && e.detail[0].loc.join(".") === "body.points.0.lat");
  assert.throws(() => validate(schema, { name: "A", x: 1 }), /Extra inputs/);
  assert.throws(() => validate(schema, {}), /Field required/);
});

// --- with the fixtures from the Python package ---
const here = fileURLToPath(new URL(".", import.meta.url));
const fixturesPath = process.env.LOGLINE_FIXTURES || `${here}../_site/demo/fixtures.json`;
const haveFixtures = existsSync(fixturesPath);

class MemoryStorage {
  constructor() { this.m = new Map(); }
  get length() { return this.m.size; }
  key(i) { return [...this.m.keys()][i] ?? null; }
  getItem(k) { return this.m.has(k) ? this.m.get(k) : null; }
  setItem(k, v) { this.m.set(k, String(v)); }
  removeItem(k) { this.m.delete(k); }
}

test("runtime and API: the simulated boat, navigation, records", { skip: !haveFixtures && "no fixtures.json: run python demo/build.py" }, async () => {
  const { Runtime } = await import("../backend/runtime.js");
  const { Server } = await import("../backend/server.js");
  const { Store } = await import("../backend/store.js");
  const fx = JSON.parse(readFileSync(fixturesPath, "utf-8"));
  const rt = new Runtime(fx, new Store(new MemoryStorage()));
  rt.start();
  try {
    const srv = new Server(rt, { charts: { charts: [] }, osmTileUrl: "/tiles/osm/{z}/{x}/{y}.png" });
    const call = (method, path, body) => {
      const u = new URL(path, "http://demo");
      return srv.handle({ method, path: u.pathname, query: u.searchParams, body });
    };
    // the simulator setup of config/simulator.toml, without the sonar
    const names = call("GET", "/api/sources").body.map((s) => s.config.name);
    assert.ok(names.includes("gps-sim") && names.includes("ais-sim") && !names.includes("sonar-sim"));
    const state = call("GET", "/api/nav/state").body;
    assert.equal(state.fix_state, "ok");
    near(state.boat.lat, 54.5, 0.05);
    assert.ok(state.boat.wind.true_speed > 0);
    // an hour of history and track from the start
    const hist = call("GET", "/api/history?channel=gps-sim.sog&minutes=60&max_points=60").body;
    assert.ok(hist.series["gps-sim.sog"].t.length >= 55);
    assert.ok(call("GET", "/api/nav/track?minutes=60").body.boat.length > 1000);
    assert.equal(call("GET", "/api/ais").body.length, 4);
    // routes: named points, navigation, records with revisions
    const r = call("POST", "/api/routes", { name: "Test", points: [{ lat: 54.5, lon: 10.25 }, { lat: 54.52, lon: 10.27, name: "Mark" }] });
    assert.equal(r.status, 201);
    assert.deepEqual(r.body.points.map((p) => p.name), ["WP1", "Mark"]);
    const go = call("PUT", "/api/navigate", { kind: "route", id: r.body.id });
    assert.equal(go.body.navigation.to, "Mark");
    assert.equal(call("PUT", `/api/routes/${r.body.id}`, { name: "Renamed", points: r.body.points }).body.revision, 2);
    assert.equal(call("GET", `/api/records/${r.body.id}/revisions`).body.length, 2);
    assert.equal(call("DELETE", `/api/routes/${r.body.id}`).status, 204);
    assert.equal(rt.active.kind, null);
    assert.equal(call("POST", "/api/routes", { name: "x", points: [{ lat: 1, lon: 1 }] }).status, 422);
    // sources: checked like the server does
    assert.equal(call("POST", "/api/sources", { name: "BAD NAME", kind: "sim-gps" }).status, 422);
    assert.match(call("POST", "/api/sources", { name: "usb", kind: "serial" }).body.detail, /webserial/);
    assert.equal(call("POST", "/api/sources", { name: "gps2", kind: "sim-gps", parser: "nmea", options: { rate_hz: 2 } }).status, 201);
    assert.match(call("GET", "/api/sources/export.toml").text, /name = "gps2"/);
    assert.equal(call("DELETE", "/api/sources/gps2").status, 204);
    assert.equal(call("PUT", "/api/nav/settings", { ...rt.navSettings, max_age_s: -1 }).status, 422);
    assert.equal(call("GET", "/api/bathy/geotiff").status, 501);
  } finally {
    rt.stop();
  }
});

test("depth grid and seamarks from demo/data answer like api/bathy.py and api/seamarks.py", async () => {
  const { MapData } = await import("../backend/mapdata.js");
  const data = new URL("../data/", import.meta.url);
  if (!existsSync(new URL("depth/layers.json", data))) return; // no data fetched (demo/fetch_data.py)
  const load = async (path) => {
    const f = new URL(path, data);
    if (!existsSync(f)) return null;
    const b = readFileSync(f);
    return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
  };
  const md = new MapData(load, ["fairway"]);
  const [layer] = await md.layers();
  assert.equal(layer.kind, "depth");
  const [depth, name] = await md.depthAt(54.5, 10.25); // the simulator's loop: water
  assert.ok(depth > 2 && depth < 40, `depth ${depth}`);
  assert.equal(name, layer.name);
  assert.ok((await md.depthAt(54.33, 10.13))[0] <= 0); // Kiel: land
  assert.equal(await md.depthAt(60, 20), null); // outside the grid
  const [marks, more] = await md.query(54.3, 10.0, 54.5, 10.3);
  assert.ok(marks.length > 100 && !more);
  assert.ok(marks.every((m) => m.lat >= 54.3 && m.lat <= 54.5 && m.type !== "fairway"));
  const [few, cut] = await md.query(54.3, 10.0, 54.5, 10.3, 5);
  assert.equal(few.length, 5);
  assert.ok(cut);
  const [majors] = await md.query(54.3, 9.8, 54.75, 10.75, 5000, true);
  assert.ok(majors.length > 0 && majors.length < marks.length);
  const hits = await md.search("kiel", [54.5, 10.25], 3);
  assert.ok(hits.length > 0 && hits.every((m) => m.name.toLowerCase().includes("kiel")));
  const [area] = await md.areas();
  assert.ok((await md.shore(area.id)).coast.coordinates.length > 0);
});
