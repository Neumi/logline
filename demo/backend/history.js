// Channel history in memory for the browser demo, as storage/timeseries.py keeps it:
// one-second buckets (average, min, max) per channel, queried in wider buckets.
// Not kept across page loads: each page fills the last hour again from the simulator.
import { SpikeFilter } from "./nav.js";

const KEEP_S = 6 * 3600;

export class History {
  constructor(resolution = 1) {
    this.resolution = resolution;
    this.series = new Map(); // channel → {unit, t[], v[], lo[], hi[], n[], first, last}
  }

  record(s) {
    if (s.quality === "bad") return;
    const t = s.received / 1000;
    const bt = Math.floor(t / this.resolution) * this.resolution;
    for (const [name, value] of Object.entries(s.fields)) {
      if (typeof value !== "number" || !Number.isFinite(value)) continue;
      const ch = `${s.source}.${name}`;
      let x = this.series.get(ch);
      if (!x) this.series.set(ch, (x = { unit: s.units[name] ?? null, t: [], v: [], lo: [], hi: [], n: [], first: bt }));
      const i = x.t.length - 1;
      if (i >= 0 && x.t[i] === bt) {
        x.v[i] += value;
        x.n[i] += 1;
        x.lo[i] = Math.min(x.lo[i], value);
        x.hi[i] = Math.max(x.hi[i], value);
      } else if (i < 0 || bt > x.t[i]) {
        x.t.push(bt); x.v.push(value); x.n.push(1); x.lo.push(value); x.hi.push(value);
      }
      x.last = bt;
      if (x.t.length > KEEP_S / this.resolution + 600) this.trim(x, bt - KEEP_S);
    }
  }

  trim(x, cutoff) {
    let i = 0;
    while (i < x.t.length && x.t[i] < cutoff) i++;
    for (const k of ["t", "v", "lo", "hi", "n"]) x[k].splice(0, i);
    x.first = x.t[0];
  }

  channels() {
    return [...this.series].map(([channel, x]) => ({ channel, unit: x.unit, first: x.first, last: x.last }));
  }

  /** start, end in unix seconds → {start, end, step, series} as /api/history */
  query(channels, t0, t1, maxPoints = 1000, despike = new Set()) {
    const step = Math.max(this.resolution, (t1 - t0) / Math.max(1, maxPoints));
    const out = { start: t0, end: t1, step, series: {} };
    for (const ch of channels) {
      const x = this.series.get(ch);
      const s = { unit: x?.unit ?? null, t: [], v: [], lo: [], hi: [] };
      out.series[ch] = s;
      if (!x) continue;
      const f = despike.has(ch) ? new SpikeFilter() : null;
      let key = null, g = null;
      const flush = () => { if (g) { s.t.push(g[0]); s.v.push(g[1] / g[2]); s.lo.push(g[3]); s.hi.push(g[4]); } };
      for (let i = 0; i < x.t.length; i++) {
        const t = x.t[i];
        if (t < t0 || t >= t1) continue;
        const v = x.v[i] / x.n[i];
        if (f && (x.hi[i] - x.lo[i] > f.jump || !f.check(t, v))) continue;
        const k = Math.floor((t - t0) / step);
        if (k !== key) { flush(); key = k; g = [t, 0, 0, Infinity, -Infinity]; }
        // the SQL version averages the bucket averages: so does this
        g[1] += v; g[2] += 1; g[3] = Math.min(g[3], x.lo[i]); g[4] = Math.max(g[4], x.hi[i]);
      }
      flush();
    }
    return out;
  }
}
