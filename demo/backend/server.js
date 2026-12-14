// The demo's stand-in for the HTTP API (src/logline/api/*): the same paths and JSON
// shapes, answered in the browser from the Runtime. What needs the real server (sonar,
// chart and depth imports, downloads of seamarks and depth data, file uploads) answers
// 501 with a short explanation. Depth grids and seamarks come from the repository
// (mapdata.js); a route may answer with a promise.
import { distanceNm, isoformat, routeSummary } from "./route.js";
import { HttpError } from "./runtime.js";
import { validate, ValidationError } from "./schema.js";
import { NotFound } from "./store.js";
import { dumpDoc, dumpSources, parseDoc } from "./toml.js";
import { choosePort, listPorts } from "./webserial.js";

const NOT_IN_DEMO = "Not available in the browser demo: this needs the Logline server (see the README).";
const json = (body, status = 200) => ({ status, body });
const empty = () => ({ status: 204 });
const file = (text, type, name) => ({ status: 200, text, headers: { "Content-Type": type, "Content-Disposition": `attachment; filename="${name}"` } });

export class Server {
  /** data: the repository's demo data (data/charts.json …), loaded by the shim. */
  constructor(rt, data = {}) {
    this.rt = rt;
    this.data = data;
    this.routes = [];
    this.define();
  }

  on(method, pattern, fn) {
    const keys = [];
    const re = new RegExp(`^${pattern.replace(/:(\w+)/g, (_, k) => { keys.push(k); return "([^/]+)"; })}$`);
    this.routes.push({ method, re, keys, fn });
  }

  /** {method, path ("/api/…"), query (URLSearchParams), body (parsed JSON or text)} → {status, body | text, headers} */
  handle(req) {
    try {
      for (const r of this.routes) {
        if (r.method !== req.method) continue;
        const m = req.path.match(r.re);
        if (!m) continue;
        const params = Object.fromEntries(r.keys.map((k, i) => [k, decodeURIComponent(m[i + 1])]));
        const out = r.fn({ ...req, params });
        return out instanceof Promise ? out.catch((e) => this.error(e)) : out;
      }
      return json({ detail: req.path.startsWith("/api/") ? NOT_IN_DEMO : "Not Found" }, req.path.startsWith("/api/") ? 501 : 404);
    } catch (e) {
      return this.error(e);
    }
  }

  error(e) {
    if (e instanceof ValidationError) return json({ detail: e.detail }, 422);
    if (e instanceof HttpError) return json({ detail: e.detail }, e.status);
    if (e instanceof NotFound) return json({ detail: "not found" }, 404);
    console.error(e);
    return json({ detail: `${e.name}: ${e.message}` }, 500);
  }

  define() {
    const rt = this.rt, fx = rt.fx, rec = rt.records;
    const models = fx.models;
    const body = (req) => (req.body && typeof req.body === "object" ? req.body : {});
    const recordOut = (r) => ({ ...r.data, id: r.id, void: r.void, void_reason: r.void_reason, revision: r.revision,
      created: r.created, created_by: r.created_by, modified: r.modified, modified_by: r.modified_by });
    const dataOf = (req) => { const { id, revision, ...d } = body(req); return d; }; // eslint-disable-line no-unused-vars
    const getRecord = (kind, id) => {
      let r;
      try { r = rec.get(id); } catch { throw new HttpError(404, `${kind} not found`); }
      if (r.kind !== kind) throw new HttpError(404, `${kind} not found`);
      return r;
    };
    const named = (route) => ({ ...route, points: route.points.map((p, i) => (p.name ? p : { ...p, name: `WP${i + 1}` })) });
    const routeOut = (r) => ({ ...recordOut(r), ...routeSummary(r.data) });
    const trackOut = (r, points = true) => {
      const out = recordOut(r), pts = r.data.points || [];
      let len = 0;
      for (let i = 1; i < pts.length; i++) len += distanceNm(pts[i - 1][1], pts[i - 1][2], pts[i][1], pts[i][2]) * 1852;
      const times = pts.map((p) => p[0]).filter((t) => t !== null);
      Object.assign(out, { count: pts.length, length_m: Math.round(len), start: times.length ? isoformat(times[0] * 1000) : null,
        end: times.length ? isoformat(times[times.length - 1] * 1000) : null });
      if (!points) delete out.points;
      return out;
    };
    const unavailable = () => json({ detail: NOT_IN_DEMO }, 501);

    // --- system ---
    this.on("GET", "/api/info", () => json({ version: fx.version, server_time: isoformat(new Date()), mode: "live", user: "demo", boat: rt.activeBoat(), demo: true }));
    this.on("GET", "/api/health", () => json(rt.healthReport()));
    this.on("GET", "/api/latest", () => json(rt.latest.toDict()));

    // --- channels and history ---
    this.on("GET", "/api/channels", () => {
      const out = {};
      for (const c of rt.history.channels()) out[c.channel] = { unit: c.unit, first: c.first, last: c.last };
      for (const [ch, v] of Object.entries(rt.latest.toDict())) {
        out[ch] = { ...(out[ch] || {}), unit: v.unit || out[ch]?.unit || null, value: v.value, received: v.received, quality: v.quality };
      }
      return json(Object.keys(out).sort().map((ch) => {
        const i = ch.indexOf(".");
        return { channel: ch, source: ch.slice(0, i), field: ch.slice(i + 1), color: rt.sourceColor(ch.slice(0, i)), ...out[ch] };
      }));
    });
    this.on("GET", "/api/history", ({ query }) => {
      const channels = query.getAll("channel");
      if (!channels.length) throw new HttpError(422, "channel: Field required");
      const end = query.get("end") ? Date.parse(query.get("end")) / 1000 : Date.now() / 1000;
      const start = query.get("start") ? Date.parse(query.get("start")) / 1000 : end - Number(query.get("minutes") || 60) * 60;
      if (!(start < end)) throw new HttpError(422, "start must be before end");
      return json(rt.history.query(channels, start, end, Number(query.get("max_points") || 1000), new Set(query.getAll("despike"))));
    });

    // --- sources ---
    const sourceDefaults = validate(models.SourceConfig, { name: "x", kind: "x" });
    this.on("GET", "/api/plugins", () => json(rt.plugins));
    // the port pickers (as api/sources.py): the ports this browser may use (Web Serial)
    this.on("GET", "/api/serial-ports", async () => json(await listPorts()));
    this.on("POST", "/api/serial-ports/request", async () => {
      try { return json({ device: await choosePort() }); } catch (e) {
        if (e.name === "NotFoundError") throw new HttpError(400, "No port chosen.");
        throw new HttpError(400, e.message);
      }
    });
    this.on("GET", "/api/sources", () => json([...rt.pipelines.values()].map((p) => ({ config: p.config, status: rt.sourceSummary(p) }))));
    this.on("GET", "/api/sources/export.toml", () =>
      file(`# Exported from the Logline browser demo — paste into your config file.\n# (webserial sources: use kind = "serial" with the port's device path on the server)\n\n${dumpSources(rt.configs(), sourceDefaults)}`, "application/toml", "sources.toml"));
    this.on("POST", "/api/sources/validate", (req) => { rt.checkSource(body(req)); return json({ ok: true }); });
    this.on("POST", "/api/sources", (req) => { rt.addSource(body(req)); const p = rt.pipeline(body(req).name); return json({ config: p.config, status: rt.sourceSummary(p) }, 201); });
    this.on("GET", "/api/sources/:name", ({ params }) => {
      const p = rt.pipeline(params.name);
      return json({ config: p.config, status: rt.sourceSummary(p), channels: rt.latest.toDict(`${params.name}.`) });
    });
    this.on("PUT", "/api/sources/:name", (req) => {
      rt.updateSource(req.params.name, body(req));
      const p = rt.pipeline(body(req).name);
      return json({ config: p.config, status: rt.sourceSummary(p) });
    });
    this.on("DELETE", "/api/sources/:name", ({ params }) => { rt.removeSource(params.name); return empty(); });
    this.on("POST", "/api/sources/:name/restart", ({ params }) => { rt.restartSource(params.name); return empty(); });
    this.on("GET", "/api/sources/:name/messages", ({ params, query }) => {
      const limit = Math.max(1, Math.min(1000, Number(query.get("limit") || 100)));
      return json(rt.pipeline(params.name).traces.slice(-limit).reverse().map((t) => ({ ...t, received: isoformat(t.received) })));
    });

    // --- navigation ---
    this.on("GET", "/api/nav/settings", () => json(rt.navSettings));
    this.on("PUT", "/api/nav/settings", (req) => json(rt.setNavSettings(body(req))));
    this.on("GET", "/api/nav/state", () => json(rt.nav.state));
    this.on("GET", "/api/ais", () => json(rt.updateAis()));
    this.on("GET", "/api/nav/track", ({ query }) => json(rt.nav.tracks(Date.now() - Number(query.get("minutes") || 60) * 60e3)));
    this.on("GET", "/api/navigate", () => json(rt.active));
    this.on("PUT", "/api/navigate", (req) => {
      const b = validate(models.Activate, body(req));
      if (b.kind === "position" && (b.lat === null || b.lon === null)) throw new HttpError(422, "lat and lon are required");
      if (b.kind && b.kind !== "position" && !b.id) throw new HttpError(422, "id is required");
      const active = rt.activate(b.kind, b.id, b.leg, b.reverse, b.kind === "position" ? [b.lat, b.lon, b.name.trim()] : null);
      return json({ active, navigation: rt.nav.state.navigation ?? null });
    });
    this.on("POST", "/api/navigate/next", ({ query }) => {
      const a = rt.active;
      if (a.kind !== "route" || !a.id) throw new HttpError(409, "no route is active");
      const r = getRecord("route", a.id);
      const leg = Math.max(1, Math.min(a.leg + Number(query.get("step") || 1), r.data.points.length - 1));
      return json({ active: rt.activate("route", a.id, leg, a.reverse), navigation: rt.nav.state.navigation ?? null });
    });

    // --- waypoints and routes ---
    this.on("GET", "/api/waypoints", () => json(rec.query("waypoint").map(recordOut)));
    this.on("POST", "/api/waypoints", (req) => json(recordOut(rt.recordChanged(rec.create("waypoint", validate(models.Waypoint, dataOf(req))))), 201));
    this.on("PUT", "/api/waypoints/:id", (req) => {
      getRecord("waypoint", req.params.id);
      return json(recordOut(rt.recordChanged(rec.update(req.params.id, validate(models.Waypoint, dataOf(req))))));
    });
    this.on("DELETE", "/api/waypoints/:id", ({ params }) => { getRecord("waypoint", params.id); rt.recordChanged(rec.void(params.id, "deleted")); return empty(); });
    this.on("GET", "/api/routes", () => json(rec.query("route").map(routeOut)));
    this.on("GET", "/api/routes/:id", ({ params }) => json(routeOut(getRecord("route", params.id))));
    this.on("POST", "/api/routes", (req) => json(routeOut(rt.recordChanged(rec.create("route", named(validate(models.Route, dataOf(req)))))), 201));
    this.on("PUT", "/api/routes/:id", (req) => {
      getRecord("route", req.params.id);
      return json(routeOut(rt.recordChanged(rec.update(req.params.id, named(validate(models.Route, dataOf(req)))))));
    });
    this.on("POST", "/api/routes/:id/reverse", ({ params }) => {
      const r = getRecord("route", params.id);
      return json(routeOut(rt.recordChanged(rec.update(params.id, { ...r.data, points: [...r.data.points].reverse() }))));
    });
    this.on("DELETE", "/api/routes/:id", ({ params }) => {
      getRecord("route", params.id);
      if (rt.active.id === params.id) rt.activate(null, null);
      rt.recordChanged(rec.void(params.id, "deleted"));
      return empty();
    });

    // --- drawings and tracks ---
    this.on("GET", "/api/features", () => json(rec.query("feature").map(recordOut)));
    this.on("GET", "/api/features.geojson", () => file(JSON.stringify({ type: "FeatureCollection", features: rec.query("feature").map((r) => {
      const { geometry, ...props } = recordOut(r);
      return { type: "Feature", id: r.id, geometry, properties: props };
    }) }), "application/geo+json", "features.geojson"));
    this.on("POST", "/api/features", (req) => json(recordOut(rt.recordChanged(rec.create("feature", validate(models.MapFeature, dataOf(req))))), 201));
    this.on("PUT", "/api/features/:id", (req) => {
      getRecord("feature", req.params.id);
      return json(recordOut(rt.recordChanged(rec.update(req.params.id, validate(models.MapFeature, dataOf(req))))));
    });
    this.on("DELETE", "/api/features/:id", ({ params, query }) => {
      getRecord("feature", params.id);
      rt.recordChanged(rec.void(params.id, (query.get("reason") || "deleted on the map").slice(0, 1000)));
      return empty();
    });
    this.on("GET", "/api/tracks", ({ query }) => json(rec.query("track").map((r) => trackOut(r, query.get("points") !== "false"))));
    this.on("POST", "/api/tracks", (req) => json(trackOut(rt.recordChanged(rec.create("track", validate(models.Track, dataOf(req))))), 201));
    this.on("POST", "/api/tracks/from-live", (req) => {
      const b = { minutes: 60, name: "", ...body(req) };
      const end = new Date(), start = new Date(end - b.minutes * 60e3);
      const pts = rt.nav.track.filter((p) => p[0] >= start).map(([t, lat, lon, v]) => [t / 1000, lat, lon, v]);
      if (pts.length < 2) throw new HttpError(422, "no track in that time: fewer than 2 positions");
      const hm = (d) => d.toISOString().slice(11, 16); // UTC, as the server
      const name = b.name || `Track ${start.toISOString().slice(0, 10)} ${hm(start)}-${hm(end)}`;
      const track = validate(models.Track, { name, points: pts, edits: [`saved from the live track ${isoformat(end)}`] });
      return json(trackOut(rt.recordChanged(rec.create("track", track)), false), 201);
    });
    this.on("PUT", "/api/tracks/:id", (req) => {
      const old = getRecord("track", req.params.id);
      const d = dataOf(req), merged = { ...old.data, ...d };
      if ("points" in d && JSON.stringify(d.points) !== JSON.stringify(old.data.points)) merged.edits = [...(old.data.edits || []), `edited by hand ${isoformat(new Date())}`];
      return json(trackOut(rt.recordChanged(rec.update(req.params.id, validate(models.Track, merged)))));
    });
    this.on("POST", "/api/tracks/:id/clean", unavailable);
    this.on("DELETE", "/api/tracks/:id", ({ params, query }) => {
      getRecord("track", params.id);
      rt.recordChanged(rec.void(params.id, (query.get("reason") || "deleted").slice(0, 1000)));
      return empty();
    });
    const lean = (r) => (r.kind === "track" ? { ...recordOut(r), points: null } : recordOut(r));
    this.on("GET", "/api/records/deleted", ({ query }) => {
      const kind = query.get("kind") || "feature", limit = Number(query.get("limit") || 50);
      return json(rec.query(kind, true).filter((r) => r.void).sort((a, b) => (a.modified < b.modified ? 1 : -1)).slice(0, limit).map(lean));
    });
    this.on("GET", "/api/records/:id/revisions", ({ params }) => json(rec.revisions(params.id).map(lean)));
    this.on("POST", "/api/records/:id/restore", (req) => {
      const r = rt.recordChanged(rec.restore(req.params.id, body(req).revision));
      return json(r.kind === "track" ? trackOut(r) : r.kind === "route" ? routeOut(r) : recordOut(r));
    });

    // --- GPX ---
    this.on("GET", "/api/export/gpx", () => file(exportGpx(rec, fx.version), "application/gpx+xml", "logline.gpx"));
    this.on("POST", "/api/import/gpx", (req) => {
      const found = parseGpx(String(req.body || ""));
      const counts = { waypoints: 0, routes: 0, tracks: 0 }, skipped = [...found.skipped];
      for (const [kind, key, model] of [["waypoint", "waypoints", models.Waypoint], ["route", "routes", models.Route], ["track", "tracks", models.Track]]) {
        for (const item of found[key]) {
          try {
            let data = validate(model, item);
            if (kind === "route") data = named(data);
            rt.recordChanged(rec.create(kind, data));
            counts[key] += 1;
          } catch (e) { skipped.push(`${kind} ${item.name}: ${e.message}`); }
        }
      }
      return json({ ...counts, skipped }, 201);
    });

    // --- boats ---
    const boat = (id) => {
      const b = rt.boats.find((x) => x.id === id);
      if (!b) throw new HttpError(404, `boat setup '${id}' not found`);
      return b;
    };
    this.on("GET", "/api/boats", () => json(rt.boats));
    this.on("GET", "/api/boats/library", () => json({ dir: "(this browser)", problems: {}, active: rt.navSettings.active_boat }));
    this.on("POST", "/api/boats/reload", () => empty());
    this.on("GET", "/api/boats/:id", ({ params }) => json(boat(params.id)));
    this.on("GET", "/api/boats/:id/export.toml", ({ params }) => {
      const { id, ...b } = boat(params.id); // eslint-disable-line no-unused-vars
      return file(dumpDoc(b, `# Logline boat setup: ${b.name}\n# Saved ${isoformat(new Date())} in the browser demo.\n# Edit by hand, share, or keep in git; the id is the file name.`), "application/toml", `${params.id}.toml`);
    });
    this.on("POST", "/api/boats", (req) => {
      const b = validate(models.BoatSetup, body(req));
      if (rt.boats.some((x) => x.id === b.id)) throw new HttpError(409, `a boat with id '${b.id}' exists`);
      rt.saveBoats([...rt.boats, b]);
      return json(b, 201);
    });
    this.on("PUT", "/api/boats/:id", (req) => {
      const b = validate(models.BoatSetup, body(req));
      if (b.id !== req.params.id) throw new HttpError(422, "the id cannot be changed (it is the file name)");
      boat(b.id);
      rt.saveBoats(rt.boats.map((x) => (x.id === b.id ? b : x)));
      return json(b);
    });
    this.on("DELETE", "/api/boats/:id", ({ params }) => {
      boat(params.id);
      if (rt.navSettings.active_boat === params.id) throw new HttpError(409, "this is the active boat: choose another one first");
      rt.saveBoats(rt.boats.filter((x) => x.id !== params.id));
      return empty();
    });
    this.on("POST", "/api/boats/import", ({ query, body: text }) => {
      const id = query.get("id");
      let raw;
      try { raw = parseDoc(String(text || "")); } catch (e) { throw new HttpError(422, `invalid TOML: ${e.message}`); }
      const b = validate(models.BoatSetup, { ...raw, id });
      const exists = rt.boats.some((x) => x.id === id);
      if (exists && query.get("replace") !== "true") throw new HttpError(409, `a boat with id '${id}' exists: import with replace`);
      rt.saveBoats(exists ? rt.boats.map((x) => (x.id === id ? b : x)) : [...rt.boats, b]);
      return json(b, 201);
    });

    // --- charts and map data: from the repository (demo/data), read only ---
    const charts = () => ({ dir: "demo/data/charts in the repository", formats: [{ format: "tiles", label: "XYZ tiles (in the repository)" }],
      charts: (this.data.charts?.charts || []).map((c) => ({ format: "tiles", path: c.id, status: "ready", message: "", kind: "raster", bounds: null, minzoom: 0, maxzoom: 18, tile_format: "png", ...c })) });
    this.on("GET", "/api/charts", () => json(charts()));
    this.on("POST", "/api/charts/rescan", () => json(charts()));
    this.on("GET", "/api/gis/tiles", () => json({ dir: "online (demo only)", sets: [{ name: "OpenStreetMap (online, demo only)", zooms: [0, 19], url: this.data.osmTileUrl }] }));
    for (const path of ["/api/overlays", "/api/bathy/downloads", "/api/seamarks/downloads"]) this.on("GET", path, () => json([]));
    this.on("GET", "/api/bathy/download/sources", () => json({ sources: [], max_cells: 0 }));

    // --- depth grids (api/bathy.py): from demo/data/depth; the switches are kept here ---
    const md = this.data.mapdata;
    const EDITABLE = ["name", "show_map", "show_3d", "opacity", "notes", "show_contours", "contour_labels", "contour_interval", "contours_3d"];
    const layerOut = (l) => {
      const { grid, grid_meta, ...out } = l; // eslint-disable-line no-unused-vars
      return { ...out, ...(rt.store.get("bathy", {})[l.id] || {}) };
    };
    const layers = async () => (md ? (await md.layers()).map(layerOut) : []);
    const layer = async (id) => {
      const l = (await layers()).find((x) => x.id === id);
      if (!l) throw new HttpError(404, "bathymetry layer not found");
      return l;
    };
    const gz = (buf) => ({ status: 200, text: new TextDecoder().decode(buf), headers: { "Content-Type": "application/json" } });
    this.on("GET", "/api/bathy", async () => json(await layers()));
    this.on("GET", "/api/bathy/_merged", () => json({ state: "off" })); // one grid: shown as it is
    this.on("GET", "/api/bathy/depth-at", async ({ query }) => {
      const lat = Number(query.get("lat")), lon = Number(query.get("lon"));
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) throw new HttpError(422, "lat, lon: numbers required");
      const shown = await layers();
      const grids = shown.filter((l) => l.kind === "depth").length;
      if (!md) return json({ depth: null, layer: null, charted: false, grids: 0 });
      let hit = await md.depthAt(lat, lon), charted = false;
      const areas = await md.chartedDepth(lat, lon);
      if ((!hit || hit[0] <= 0) && areas.hit) [hit, charted] = [areas.hit, true];
      return json({ depth: hit ? hit[0] : null, layer: hit ? hit[1] : null, charted, grids: grids + areas.count });
    });
    this.on("PUT", "/api/bathy/:id", async ({ params, body: b }) => {
      const old = await layer(params.id);
      if (b?.id !== params.id) throw new HttpError(422, "the id cannot be changed");
      const patch = Object.fromEntries(EDITABLE.filter((k) => b[k] !== undefined).map((k) => [k, b[k]]));
      rt.store.set("bathy", { ...rt.store.get("bathy", {}), [params.id]: { ...(rt.store.get("bathy", {})[params.id] || {}), ...patch } });
      return json({ ...old, ...patch });
    });
    this.on("DELETE", "/api/bathy/:id", () => {
      throw new HttpError(501, "The demo's depth grid comes from the repository and cannot be deleted: switch it off instead.");
    });
    this.on("GET", "/api/bathy/:id/contours", async ({ params }) => {
      await layer(params.id);
      const buf = await md.raw(`depth/${params.id}.contours.json.gz`);
      if (!buf) throw new HttpError(404, "no contours");
      return gz(buf);
    });
    this.on("GET", "/api/bathy/:id/mesh", async ({ params }) => {
      await layer(params.id);
      const buf = await md.raw(`depth/${params.id}.mesh.json.gz`);
      if (!buf) throw new HttpError(404, "no 3D mesh");
      return gz(buf);
    });

    // --- seamarks and shorelines (api/seamarks.py): from demo/data/seamarks ---
    const num = (query, k, lo, hi) => {
      const v = Number(query.get(k));
      if (query.get(k) === null || !Number.isFinite(v) || v < lo || v > hi) throw new HttpError(422, `${k}: a number from ${lo} to ${hi} required`);
      return v;
    };
    this.on("GET", "/api/seamarks/areas", async () => json(md ? await md.areas() : []));
    this.on("GET", "/api/seamarks/areas/:id/shore", async ({ params }) => {
      if (!md || !(await md.areas()).some((a) => a.id === params.id)) throw new HttpError(404, "area not found");
      const buf = await md.raw(`seamarks/${params.id}.shore.json.gz`);
      if (!buf) throw new HttpError(404, "no shoreline for this area");
      return gz(buf);
    });
    this.on("DELETE", "/api/seamarks/areas/:id", () => {
      throw new HttpError(501, "The demo's seamarks come from the repository and cannot be deleted.");
    });
    this.on("GET", "/api/seamarks", async ({ query }) => {
      const s = num(query, "south", -90, 90), w = num(query, "west", -180, 180), n = num(query, "north", -90, 90), e = num(query, "east", -180, 180);
      const limit = query.get("limit") ? num(query, "limit", 1, 20000) : 5000;
      if (!md) return json({ marks: [], more: false, areas: 0 });
      const [marks, more] = await md.query(s, w, n, e, limit, query.get("major") === "true");
      return json({ marks, more, areas: (await md.areas()).length });
    });
    this.on("GET", "/api/seamarks/search", async ({ query }) => {
      const q = query.get("q") || "";
      if (!q || q.length > 100) throw new HttpError(422, "q: 1 to 100 characters");
      const boat = rt.nav.state.boat || {};
      const near = boat.lat !== null && boat.lat !== undefined ? [boat.lat, boat.lon] : null;
      return json(md ? await md.search(q, near, Number(query.get("limit") || 30)) : []);
    });
  }
}

// --- GPX ---
const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const pt = (tag, lat, lon, name, extra = "") => `<${tag} lat="${lat.toFixed(7)}" lon="${lon.toFixed(7)}"><name>${esc(name)}</name>${extra}</${tag}>`;

function exportGpx(rec, version) {
  const out = ['<?xml version="1.0" encoding="UTF-8"?>', `<gpx version="1.1" creator="Logline ${esc(version)} (browser demo)" xmlns="http://www.topografix.com/GPX/1/1">`,
    `<metadata><time>${isoformat(new Date())}</time></metadata>`];
  for (const r of rec.query("waypoint")) {
    const w = r.data;
    out.push(pt("wpt", w.lat, w.lon, w.name, (w.notes ? `<desc>${esc(w.notes)}</desc>` : "") + `<sym>${w.symbol}</sym>`));
  }
  for (const r of rec.query("route")) out.push(`<rte><name>${esc(r.data.name)}</name>${r.data.points.map((p) => pt("rtept", p.lat, p.lon, p.name)).join("")}</rte>`);
  for (const r of rec.query("track")) {
    const seg = r.data.points.map(([t, lat, lon]) => `<trkpt lat="${lat.toFixed(7)}" lon="${lon.toFixed(7)}">${t !== null ? `<time>${new Date(t * 1000).toISOString()}</time>` : ""}</trkpt>`).join("");
    out.push(`<trk><name>${esc(r.data.name)}</name><trkseg>${seg}</trkseg></trk>`);
  }
  out.push("</gpx>");
  return out.join("\n");
}

function parseGpx(text) {
  if (text.length > 20e6) throw new HttpError(413, "file too large");
  const doc = new DOMParser().parseFromString(text, "application/xml");
  if (doc.getElementsByTagName("parsererror").length || doc.documentElement.localName !== "gpx") throw new HttpError(422, "not a GPX file");
  const kids = (el, name) => [...el.children].filter((c) => c.localName === name);
  const textOf = (el, name) => kids(el, name)[0]?.textContent.trim() || "";
  const pos = (el) => ({ lat: Number(el.getAttribute("lat")), lon: Number(el.getAttribute("lon")) });
  const root = doc.documentElement;
  const out = { waypoints: [], routes: [], tracks: [], skipped: [] };
  kids(root, "wpt").forEach((w, i) => out.waypoints.push({ name: textOf(w, "name") || `WPT ${i + 1}`, ...pos(w), ...(textOf(w, "desc") ? { notes: textOf(w, "desc").slice(0, 2000) } : {}) }));
  kids(root, "rte").forEach((r, i) => out.routes.push({ name: textOf(r, "name") || `Route ${i + 1}`, points: kids(r, "rtept").map((p) => ({ name: textOf(p, "name").slice(0, 100), ...pos(p) })) }));
  kids(root, "trk").forEach((t, i) => {
    const pts = kids(t, "trkseg").flatMap((s) => kids(s, "trkpt")).map((p) => {
      const time = textOf(p, "time");
      const { lat, lon } = pos(p);
      return [time ? Date.parse(time) / 1000 : null, lat, lon, null];
    });
    out.tracks.push({ name: textOf(t, "name") || `Track ${i + 1}`, points: pts });
  });
  return out;
}
