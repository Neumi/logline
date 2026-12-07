// Depth grids and seamarks from the repository (demo/data/depth, demo/data/seamarks,
// written by demo/fetch_data.py with the server's own import code): what the server's
// api/bathy.py and api/seamarks.py answer after the same downloads, read only.
// Files are loaded on first use; *.gz files are unpacked in the browser.

const gunzip = async (buf) => {
  const bytes = new Uint8Array(buf);
  if (bytes[0] !== 0x1f || bytes[1] !== 0x8b) return buf; // a server unpacked it already
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).arrayBuffer();
};
const text = (buf) => new TextDecoder().decode(buf);

export class MapData {
  /** load(path) → ArrayBuffer | null, path relative to demo/data (e.g. "depth/layers.json"). */
  constructor(load, lineAreaTypes = []) {
    this.load = load;
    this.lineAreaTypes = new Set(lineAreaTypes);
    this.cache = new Map();
  }

  once(key, fn) {
    if (!this.cache.has(key)) this.cache.set(key, fn().catch((e) => { this.cache.delete(key); throw e; }));
    return this.cache.get(key);
  }

  async raw(path) {
    const buf = await this.load(path);
    return buf ? gunzip(buf) : null;
  }

  async json(path, fallback = null) {
    const buf = await this.raw(path);
    return buf ? JSON.parse(text(buf)) : fallback;
  }

  // --- depth ---
  layers() { return this.once("layers", () => this.json("depth/layers.json", [])); }

  async grids() {
    return this.once("grids", async () => {
      const out = [];
      for (const l of await this.layers()) {
        if (!l.grid) continue;
        const buf = await this.raw(`depth/${l.grid}`);
        if (buf) out.push({ layer: l, meta: l.grid_meta, cells: new Int16Array(buf) });
      }
      return out;
    });
  }

  /** [depth m (positive down; ≤ 0: land), layer name] at a position, finest grid first. */
  async depthAt(lat, lon, shown = () => true) {
    const grids = (await this.grids()).filter((g) => shown(g.layer)).sort((a, b) => a.layer.cell_m - b.layer.cell_m);
    for (const { layer, meta: m, cells } of grids) {
      const c = Math.floor((lon - m.x0) / m.dx), r = Math.floor((lat - m.y0) / m.dy);
      if (c < 0 || r < 0 || c >= m.width || r >= m.height) continue;
      const v = cells[r * m.width + c];
      if (v !== m.nodata) return [Math.round(v * m.scale * 10) / 10, layer.name];
    }
    return null;
  }

  async file(path) { return this.raw(path); }

  // --- seamarks ---
  areas() { return this.once("areas", () => this.json("seamarks/areas.json", [])); }

  marks() {
    return this.once("marks", async () => {
      const byId = new Map();
      for (const a of await this.areas()) {
        for (const m of (await this.json(`seamarks/${a.id}.json.gz`, [])) || []) byId.set(m.id, m);
      }
      return [...byId.values()].filter((m) => !this.lineAreaTypes.has(m.type));
    });
  }

  shore(areaId) { return this.json(`seamarks/${areaId}.shore.json.gz`); }

  /** Like core/seamarks.py SeamarkStore.query: marks in a box, and whether there were more. */
  async query(south, west, north, east, limit = 5000, majorOnly = false) {
    const out = [], across = west > east;
    for (const m of await this.marks()) {
      if (m.lat < south || m.lat > north) continue;
      if (across ? !(m.lon >= west || m.lon <= east) : !(m.lon >= west && m.lon <= east)) continue;
      if (majorOnly && !major(m)) continue;
      out.push(m);
      if (out.length > limit) return [out.slice(0, limit), true];
    }
    return [out, false];
  }

  async search(q, near = null, limit = 30) {
    q = q.trim().toLowerCase();
    if (!q) return [];
    const found = (await this.marks()).filter((m) => m.name.toLowerCase().includes(q));
    if (near) {
      const [lat0, lon0] = near, k = Math.cos((lat0 * Math.PI) / 180);
      const d = (m) => (m.lat - lat0) ** 2 + ((m.lon - lon0) * k) ** 2;
      found.sort((a, b) => d(a) - d(b));
    } else found.sort((a, b) => a.name.localeCompare(b.name));
    return found.slice(0, limit);
  }

  /** Charted depth areas of the shorelines (core/shore.py DepthAreas.at): [least depth, name]. */
  async chartedDepth(lat, lon) {
    const areas = await this.once("depthAreas", async () => {
      const out = [];
      for (const a of (await this.areas()).filter((x) => x.shore)) {
        for (const f of (await this.shore(a.id))?.depth_areas?.features || []) {
          const rings = f.geometry.coordinates, xs = rings[0].map((p) => p[0]), ys = rings[0].map((p) => p[1]);
          out.push({ bbox: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], rings, depth: Number(f.properties.depth), name: f.properties.name });
        }
      }
      return out;
    });
    let best = null;
    for (const { bbox: [w, s, e, n], rings, depth, name } of areas) {
      if (lon < w || lon > e || lat < s || lat > n || (best && best[0] <= depth)) continue;
      if (inRing(lon, lat, rings[0]) && !rings.slice(1).some((h) => inRing(lon, lat, h))) best = [depth, name];
    }
    return { hit: best, count: areas.length };
  }
}

function major(m) {
  if (["light_major", "light_vessel", "harbour"].includes(m.type)) return true;
  return (m.light?.range || 0) >= 8;
}

function inRing(x, y, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}
