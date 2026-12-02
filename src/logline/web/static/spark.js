// Sparklines: a small line of the last minutes on a canvas, no axes (instrument tiles).
import { fmt, serverNow } from "/static/common.js";

/**
 * Draws pts ([[t (s), v]], oldest first) for the last `seconds` up to now.
 * @param opts.gap seconds without a value that break the line (default 30)
 * @param opts.labels write the highest and lowest value in the corners (opts.digits decimals)
 * @param opts.lines [{value, color}] horizontal reference lines (e.g. the shallow alarm), when in range
 * @param opts.invert higher values lower down (depths)
 * @param opts.range [lo, hi] a fixed scale (values beyond it run along the edge) instead of the data's
 */
export function drawSpark(canvas, pts, color, seconds, opts = {}) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, hgt = canvas.clientHeight;
  if (!w || !hgt) return;
  canvas.width = w * dpr;
  canvas.height = hgt * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const t1 = serverNow().getTime() / 1000, t0 = t1 - seconds;
  const shown = pts.filter(([t, v]) => t >= t0 && v != null);
  if (shown.length < 2) return;
  let lo = Infinity, hi = -Infinity;
  for (const [, v] of shown) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  const [vlo, vhi] = opts.range || (hi - lo < 1e-9 ? [lo - 0.5, hi + 0.5] : [lo, hi]);
  const X = (t) => ((t - t0) / (t1 - t0)) * w;
  const Y = (v) => {
    const f = Math.min(1, Math.max(0, (v - vlo) / (vhi - vlo)));
    return opts.invert ? 2 + f * (hgt - 4) : hgt - 2 - f * (hgt - 4);
  };
  for (const l of opts.lines || []) {
    if (l.value < vlo || l.value > vhi) continue;
    ctx.strokeStyle = l.color;
    ctx.setLineDash([4, 3]);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, Y(l.value));
    ctx.lineTo(w, Y(l.value));
    ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.2;
  ctx.beginPath();
  const gap = opts.gap ?? 30;
  shown.forEach(([t, v], i) => {
    if (i === 0 || t - shown[i - 1][0] > gap) ctx.moveTo(X(t), Y(v)); else ctx.lineTo(X(t), Y(v));
  });
  ctx.stroke();
  if (opts.labels) {
    ctx.font = "10px ui-monospace, monospace";
    ctx.fillStyle = "#8b949e";
    const [top, bottom] = opts.range ? [vhi, vlo] : [hi, lo]; // a fixed scale: its ends
    ctx.textBaseline = "top";
    ctx.fillText(fmt(opts.invert ? bottom : top, opts.digits), 2, 1);
    ctx.textBaseline = "bottom";
    ctx.fillText(fmt(opts.invert ? top : bottom, opts.digits), 2, hgt - 1);
  }
}
