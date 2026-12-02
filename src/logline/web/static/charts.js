// Time-series chart (uPlot) for history + live data, for the Data page.
//
// Series colours derive from the source colour, so lines from the same source are
// one colour family: the first channel of a source uses the source colour itself,
// further channels lighter/darker shades. Channels with different units get
// separate y scales (first unit on the left axis, second on the right).
import uPlot from "/static/vendor/uplot/uPlot.esm.js";
import { fmt, h, serverNow, sourceColor } from "/static/common.js";

const SHADES = [0, 0.4, -0.35, 0.65, -0.55];

export function shade(hex, i) {
  const f = SHADES[i % SHADES.length];
  if (!f) return hex;
  const n = parseInt(hex.slice(1), 16);
  const adj = (c) => (f > 0 ? Math.round(c + (255 - c) * f) : Math.round(c * (1 + f)));
  return "#" + [n >> 16, (n >> 8) & 255, n & 255].map((c) => adj(c).toString(16).padStart(2, "0")).join("");
}

const AXIS = {
  stroke: "#8b949e",
  grid: { stroke: "#21262d", width: 1 },
  ticks: { stroke: "#30363d", width: 1 },
  font: "11px system-ui, sans-serif",
};

/** UTC tick labels, 24 h clock; the date is shown where it changes. */
function timeTicks(u, splits) {
  const span = (u.scales.x.max ?? 0) - (u.scales.x.min ?? 0);
  let lastDay = null;
  return splits.map((t) => {
    const iso = new Date(t * 1000).toISOString();
    const day = iso.slice(5, 10);
    const time = span < 600 ? iso.slice(11, 19) : iso.slice(11, 16);
    const label = span > 3 * 86400 ? day : day !== lastDay && lastDay !== null ? `${time}\n${day}` : time;
    lastDay = day;
    return label;
  });
}

export class HistoryChart {
  /**
   * @param container element to render into
   * @param opts.height plot height (px)
   * @param opts.onZoom (startSec, endSec) => void, called after drag-selecting a range
   * @param opts.onRemove channel => void; shows a remove button on each chip when set
   * @param opts.thresholds [{value, unit, color, label}] horizontal reference lines
   * @param opts.emptyText shown when no channels are selected
   * @param opts.fill size the plot to its container's height (set by CSS) instead of opts.height
   */
  constructor(container, opts = {}) {
    this.opts = opts;
    this.channels = [];
    this.x = [];
    this.ys = [];
    this.step = 1;
    this.origin = 0;
    this.liveSpan = null; // seconds, when following live data
    this.range = null; // [min, max] seconds, when showing a fixed range
    this.chips = h("div", { class: "chart-chips" });
    this.plotEl = h("div", { class: "chart-plot" });
    container.append(this.chips, this.plotEl);
    this.u = null;
    this.timer = 0;
    new ResizeObserver(() => this.u?.setSize(this._size())).observe(this.plotEl);
  }

  _size() {
    const height = this.opts.fill ? Math.max(60, this.plotEl.clientHeight) : this.opts.height || 220;
    return { width: Math.max(200, this.plotEl.clientWidth), height };
  }

  /** channels: [{channel, source, field, unit, color?}]; color: line colour instead of the source's */
  setChannels(channels) {
    this.channels = channels.map((c) => ({ ...c }));
    this.x = [];
    this.ys = this.channels.map(() => []);
    this._build();
  }

  setThresholds(thresholds) {
    this.opts.thresholds = thresholds;
    if (this.channels.length) this._build();
  }

  _build() {
    this.u?.destroy();
    this.u = null;
    const perSource = {};
    for (const c of this.channels) {
      const i = (perSource[c.source] = (perSource[c.source] ?? -1) + 1);
      c.stroke = c.color || shade(sourceColor(c.source), i);
    }
    this._renderChips();
    if (!this.channels.length) {
      this.plotEl.replaceChildren(h("div", { class: "chart-empty muted" }, this.opts.emptyText || "No channels."));
      return;
    }
    this.plotEl.replaceChildren();
    const units = [...new Set(this.channels.map((c) => c.unit || ""))];
    const scales = { x: { time: true } };
    for (const u of units) {
      // Keep threshold lines (e.g. tension limits) in view.
      const lines = (this.opts.thresholds || []).filter((t) => (t.unit || "") === u).map((t) => t.value);
      scales[`u:${u}`] = lines.length
        ? { range: (_u, min, max) => {
          const lo = Math.min(min ?? lines[0], ...lines), hi = Math.max(max ?? lines[0], ...lines);
          const pad = (hi - lo) * 0.05 || 1;
          return [lo - pad, hi + pad];
        } }
        : { auto: true };
    }
    const axes = [{ ...AXIS, space: 70, values: timeTicks }];
    units.forEach((u, i) => axes.push({
      ...AXIS,
      scale: `u:${u}`,
      side: i === 0 ? 3 : 1,
      label: u || undefined,
      labelSize: u ? 16 : 0,
      size: 56,
      grid: i === 0 ? AXIS.grid : { show: false },
      show: i < 2,
    }));
    const series = [{}, ...this.channels.map((c) => ({
      label: c.channel,
      scale: `u:${c.unit || ""}`,
      stroke: c.stroke,
      width: 1.5,
      points: { show: false },
    }))];
    this.u = new uPlot({
      ...this._size(),
      scales,
      axes,
      series,
      legend: { show: false },
      tzDate: (ts) => uPlot.tzDate(new Date(ts * 1e3), "Etc/UTC"),
      cursor: { drag: { x: true, y: false, setScale: false } },
      hooks: {
        setSelect: [(u) => {
          if (u.select.width < 5 || !this.opts.onZoom) return;
          const a = u.posToVal(u.select.left, "x");
          const b = u.posToVal(u.select.left + u.select.width, "x");
          u.setSelect({ left: 0, width: 0, top: 0, height: 0 }, false);
          this.opts.onZoom(a, b);
        }],
        setCursor: [(u) => this._updateChipValues(u.cursor.idx)],
        draw: [(u) => this._drawThresholds(u)],
      },
    }, [this.x, ...this.ys], this.plotEl);
    this._redraw();
  }

  _renderChips() {
    this.chipValues = new Map();
    this.chips.replaceChildren(...this.channels.map((c) => {
      const value = h("span", { class: "chip-value" }, "—");
      this.chipValues.set(c.channel, value);
      return h("span", { class: "chip", title: c.channel },
        h("span", { class: "chip-line", style: { background: c.stroke } }),
        h("span", { style: { color: sourceColor(c.source) } }, c.source),
        h("span", { class: "muted" }, "·"), c.field,
        value, c.unit ? h("span", { class: "muted" }, c.unit) : null,
        this.opts.onRemove ? h("button", { class: "chip-x", title: "Remove", onclick: () => this.opts.onRemove(c.channel) }, "✕") : null);
    }));
  }

  _updateChipValues(idx) {
    this.channels.forEach((c, i) => {
      const ys = this.ys[i];
      let v = null;
      if (idx !== null && idx !== undefined) v = ys[idx];
      else for (let j = ys.length - 1; j >= 0 && v === null; j--) v = ys[j];
      const el = this.chipValues?.get(c.channel);
      if (el) el.textContent = v === null || v === undefined ? "—" : fmt(v);
    });
  }

  _drawThresholds(u) {
    const ctx = u.ctx;
    for (const t of this.opts.thresholds || []) {
      const key = `u:${t.unit || ""}`;
      if (!u.scales[key] || u.scales[key].min === undefined) continue;
      const y = u.valToPos(t.value, key, true);
      if (y < u.bbox.top || y > u.bbox.top + u.bbox.height) continue;
      ctx.save();
      ctx.strokeStyle = t.color;
      ctx.setLineDash([6, 4]);
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(u.bbox.left, y);
      ctx.lineTo(u.bbox.left + u.bbox.width, y);
      ctx.stroke();
      if (t.label) {
        ctx.fillStyle = t.color;
        ctx.font = `${11 * devicePixelRatio}px system-ui`;
        ctx.textAlign = "right";
        ctx.fillText(t.label, u.bbox.left + u.bbox.width - 6, y - 4);
      }
      ctx.restore();
    }
  }

  /** Load a /api/history response (aligned on its bucket grid; gaps stay gaps). */
  setHistory(resp) {
    this.origin = resp.start;
    this.step = resp.step;
    const bucket = (t) => Math.floor((t - resp.start) / resp.step + 1e-9);
    const keys = new Set();
    let unitsChanged = false;
    for (const c of this.channels) {
      const s = resp.series[c.channel];
      if (!s) continue;
      for (const t of s.t) keys.add(bucket(t));
      if (!c.unit && s.unit) { c.unit = s.unit; unitsChanged = true; }
    }
    const ks = [...keys].sort((a, b) => a - b);
    const row = new Map(ks.map((k, i) => [k, i]));
    const x = ks.map((k) => resp.start + k * resp.step);
    const ys = this.channels.map((c) => {
      const arr = new Array(ks.length).fill(null);
      const s = resp.series[c.channel];
      if (s) s.t.forEach((t, j) => { arr[row.get(bucket(t))] = s.v[j]; });
      return arr;
    });
    // Break lines where data is missing for more than a few buckets.
    this.x = [];
    this.ys = this.channels.map(() => []);
    x.forEach((t, i) => {
      if (i && t - x[i - 1] > 3 * this.step) this._pushRow(x[i - 1] + this.step);
      this.x.push(t);
      ys.forEach((arr, ci) => this.ys[ci].push(arr[i]));
    });
    if (unitsChanged) this._build(); // units decide the y scales
    else this._redraw();
  }

  _pushRow(t) {
    this.x.push(t);
    for (const a of this.ys) a.push(null);
  }

  /** Add a live value (seconds since epoch). Values in the same bucket overwrite. */
  append(channel, t, v) {
    const ci = this.channels.findIndex((c) => c.channel === channel);
    if (ci < 0 || typeof v !== "number") return;
    const xt = this.origin + Math.floor((t - this.origin) / this.step) * this.step;
    const last = this.x.length - 1;
    if (last >= 0 && xt < this.x[last]) return;
    if (last < 0 || xt > this.x[last]) {
      if (last >= 0 && xt - this.x[last] > 3 * this.step) this._pushRow(this.x[last] + this.step);
      this._pushRow(xt);
    }
    this.ys[ci][this.x.length - 1] = v;
    this._schedule();
  }

  /** Follow live data, showing the last `seconds`. */
  follow(seconds) { this.liveSpan = seconds; this.range = null; this._schedule(); }

  /** Show a fixed range (seconds since epoch). */
  showRange(min, max) { this.liveSpan = null; this.range = [min, max]; this._schedule(); }

  _schedule() {
    if (!this.timer) this.timer = setTimeout(() => { this.timer = 0; this._redraw(); }, 400);
  }

  _redraw() {
    if (!this.u) return;
    let min, max;
    if (this.liveSpan) {
      max = serverNow().getTime() / 1000;
      min = max - this.liveSpan;
      // drop rows that scrolled out of view
      let cut = 0;
      while (cut < this.x.length && this.x[cut] < min - this.step) cut++;
      if (cut) { this.x.splice(0, cut); for (const a of this.ys) a.splice(0, cut); }
    } else if (this.range) [min, max] = this.range;
    this.u.setData([this.x, ...this.ys]);
    if (min !== undefined) this.u.setScale("x", { min, max });
    this._updateChipValues(null);
  }

  /** Re-colour after source colours changed. */
  recolor() { if (this.channels.length) this._build(); }

  destroy() { this.u?.destroy(); clearTimeout(this.timer); }
}
