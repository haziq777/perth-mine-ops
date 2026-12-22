// Small dependency-free SVG charts. All take plain numbers and return an SVG string.
export const COLORS = { cyan: "#5fb3c4", amber: "#d6a23f", red: "#d65a54", green: "#4fae7b", blue: "#6a93c9", purple: "#9a84c9", grey: "#66717d" };
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const nice = (max) => { if (max <= 0) return 1; const p = 10 ** Math.floor(Math.log10(max)); const f = max / p; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p; };
const kfmt = (v) => (Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(1) + "M" : Math.abs(v) >= 1e3 ? (v / 1e3).toFixed(v % 1e3 ? 1 : 0) + "k" : String(Math.round(v * 10) / 10));
const awstTime = (ms, withDay) => new Date(ms).toLocaleString("en-AU", { timeZone: "Australia/Perth", hour: "2-digit", minute: "2-digit", hour12: false, ...(withDay ? { day: "2-digit", month: "short" } : {}) });

export function spark(values, { color = COLORS.cyan, limit = null, h = 40 } = {}) {
  if (!values || values.length < 2) return `<div class="muted small">Not enough data yet</div>`;
  const lo = Math.min(...values, limit ?? Infinity), hi = Math.max(...values, limit ?? -Infinity), span = hi - lo || 1;
  const X = (i) => (i / (values.length - 1)) * 300, Y = (v) => h - 3 - ((v - lo) / span) * (h - 6);
  const pts = values.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(" ");
  const lim = limit != null ? `<line x1="0" x2="300" y1="${Y(limit).toFixed(1)}" y2="${Y(limit).toFixed(1)}" stroke="#8e99a5" stroke-dasharray="4 3" stroke-width="1"/>` : "";
  return `<svg class="chart" viewBox="0 0 300 ${h}" preserveAspectRatio="none" role="img" style="height:${h}px">${lim}<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`;
}

/** series: [{name, color, points: [[x, y], ...]}]. x in epoch ms when opts.time. */
export function line(series, { h = 220, unit = "", limit = null, limitLabel = "limit", time = true, min = null, max = null, label = "Line chart" } = {}) {
  const W = 640, m = { l: 44, r: 12, t: 10, b: 24 };
  const all = series.flatMap((s) => s.points);
  if (all.length < 2) return `<div class="empty">Not enough data yet</div>`;
  const xs = all.map((p) => p[0]), ys = all.map((p) => p[1]).concat(limit != null ? [limit] : []);
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  let y0 = min ?? Math.min(...ys), y1 = max ?? Math.max(...ys);
  if (min == null) y0 = y0 >= 0 && y0 < (y1 - y0) * 1.2 ? 0 : y0 - (y1 - y0) * 0.08;
  if (max == null) y1 += (y1 - y0) * 0.08 || 1;
  const X = (x) => m.l + ((x - x0) / (x1 - x0 || 1)) * (W - m.l - m.r), Y = (y) => h - m.b - ((y - y0) / (y1 - y0 || 1)) * (h - m.t - m.b);
  let g = "";
  for (let i = 0; i <= 4; i++) { const v = y0 + ((y1 - y0) * i) / 4, y = Y(v); g += `<line x1="${m.l}" x2="${W - m.r}" y1="${y}" y2="${y}"/><text x="${m.l - 6}" y="${y + 3.5}" text-anchor="end">${kfmt(v)}</text>`; }
  let xl = "";
  for (let i = 0; i <= 4; i++) { const v = x0 + ((x1 - x0) * i) / 4; xl += `<text x="${X(v)}" y="${h - 6}" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}">${time ? awstTime(v, x1 - x0 > 20 * 3600e3) : kfmt(v)}</text>`; }
  const lim = limit != null ? `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(limit)}" y2="${Y(limit)}" stroke="${COLORS.red}" stroke-dasharray="5 4" opacity=".8"/><text x="${W - m.r}" y="${Y(limit) - 4}" text-anchor="end" style="fill:${COLORS.red}">${limitLabel} ${limit}${unit}</text>` : "";
  const lines = series.map((s) => `<polyline fill="none" stroke="${s.color}" stroke-width="1.8" stroke-linejoin="round" points="${s.points.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(" ")}"><title>${esc(s.name)}</title></polyline>`).join("");
  const legend = series.length > 1 ? `<div class="legend">${series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("")}</div>` : "";
  return `<svg class="chart" viewBox="0 0 ${W} ${h}" role="img" aria-label="${esc(label)}"><g class="grid">${g}</g>${xl}${lim}${lines}</svg>${legend}`;
}

/** Vertical stacked columns. buckets: [{label, parts:[{name,color,v}]}] */
export function columns(buckets, { h = 220, unit = "", target = null, label = "Column chart" } = {}) {
  const W = 640, m = { l: 48, r: 10, t: 10, b: 26 };
  if (!buckets.length) return `<div class="empty">No data in this period</div>`;
  const tot = buckets.map((b) => b.parts.reduce((s, p) => s + p.v, 0));
  const top = nice(Math.max(...tot, target ?? 0, 1));
  const bw = (W - m.l - m.r) / buckets.length, Y = (v) => h - m.b - (v / top) * (h - m.t - m.b);
  let g = "";
  for (let i = 0; i <= 4; i++) { const v = (top * i) / 4; g += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${m.l - 6}" y="${Y(v) + 3.5}" text-anchor="end">${kfmt(v)}</text>`; }
  const step = Math.ceil(buckets.length / 8);
  const bars = buckets.map((b, i) => {
    let acc = 0, out = "";
    for (const p of b.parts) { const y1 = Y(acc + p.v), y0 = Y(acc); out += `<rect x="${m.l + i * bw + bw * 0.12}" y="${y1}" width="${bw * 0.76}" height="${Math.max(0, y0 - y1)}" fill="${p.color}"><title>${esc(b.label)}: ${esc(p.name)} ${kfmt(p.v)}${unit}</title></rect>`; acc += p.v; }
    return out + (i % step === 0 ? `<text x="${m.l + i * bw + bw / 2}" y="${h - 8}" text-anchor="middle">${esc(b.label)}</text>` : "");
  }).join("");
  const tl = target != null ? `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(target)}" y2="${Y(target)}" stroke="${COLORS.amber}" stroke-dasharray="5 4"/><text x="${W - m.r}" y="${Y(target) - 4}" text-anchor="end" style="fill:${COLORS.amber}">target ${kfmt(target)}${unit}</text>` : "";
  const names = [...new Map(buckets.flatMap((b) => b.parts).map((p) => [p.name, p.color]))];
  return `<svg class="chart" viewBox="0 0 ${W} ${h}" role="img" aria-label="${esc(label)}"><g class="grid">${g}</g>${bars}${tl}</svg>` +
    (names.length > 1 ? `<div class="legend">${names.map(([n, c]) => `<span><i style="background:${c}"></i>${esc(n)}</span>`).join("")}</div>` : "");
}

/** Horizontal bars. items: [{label, value, color?, note?}] */
export function hbars(items, { unit = "", max = null, fmt = null, label = "Bar chart" } = {}) {
  if (!items.length) return `<div class="empty">No data</div>`;
  const top = max ?? Math.max(...items.map((i) => i.value), 1);
  return `<div role="img" aria-label="${esc(label)}">` + items.map((i) => `<div style="display:grid;grid-template-columns:96px 1fr 84px;gap:10px;align-items:center;padding:4px 0">
    <span class="mono muted" style="overflow:hidden;text-overflow:ellipsis">${esc(i.label)}</span>
    <div class="bar" style="height:10px"><i style="width:${Math.max(0, Math.min(100, (i.value / top) * 100))}%;background:${i.color || COLORS.cyan}"></i></div>
    <span class="right" style="font-variant-numeric:tabular-nums">${fmt ? fmt(i.value) : kfmt(i.value)}${unit}${i.note ? ` <small class="muted">${esc(i.note)}</small>` : ""}</span></div>`).join("") + `</div>`;
}

/** Budget-variance waterfall. steps: [{label, value, kind: 'total'|'delta'}] */
export function waterfall(steps, { h = 230, label = "Budget variance waterfall", cur = "A$" } = {}) {
  const W = 640, m = { l: 12, r: 12, t: 22, b: 40 };
  let run = 0; const bars = steps.map((s) => { const a = s.kind === "total" ? 0 : run, b = s.kind === "total" ? s.value : run + s.value; if (s.kind === "total") run = s.value; else run += s.value; return { ...s, a, b }; });
  const lo = Math.min(0, ...bars.map((b) => Math.min(b.a, b.b))), hi = Math.max(...bars.map((b) => Math.max(b.a, b.b)));
  const floor = lo === 0 ? Math.min(...bars.filter((b) => b.kind === "total").map((b) => b.b)) * 0.9 : lo, span = hi - floor || 1;
  const Y = (v) => h - m.b - ((v - floor) / span) * (h - m.t - m.b), bw = (W - m.l - m.r) / bars.length;
  return `<svg class="chart" viewBox="0 0 ${W} ${h}" role="img" aria-label="${esc(label)}">` + bars.map((b, i) => {
    const y0 = Y(Math.max(b.a, b.b)), y1 = Y(Math.max(floor, Math.min(b.a, b.b)));
    const col = b.kind === "total" ? COLORS.blue : b.value > 0 ? COLORS.red : COLORS.green;
    const txt = (b.kind === "delta" ? (b.value > 0 ? "+" : "\u2212") : "") + cur + Math.abs(Math.round(b.value)).toLocaleString("en-AU");
    return `<rect x="${m.l + i * bw + bw * 0.15}" y="${y0}" width="${bw * 0.7}" height="${Math.max(2, y1 - y0)}" fill="${col}" rx="2"><title>${esc(b.label)}: ${txt}</title></rect>
      <text x="${m.l + i * bw + bw / 2}" y="${y0 - 5}" text-anchor="middle" style="fill:#e4e8ec">${txt}</text>
      <text x="${m.l + i * bw + bw / 2}" y="${h - 22}" text-anchor="middle">${esc(b.label)}</text>`;
  }).join("") + `<text x="${m.l}" y="${h - 4}" style="font-size:10.5px">Red: over budget. Green: under budget. Axis does not start at zero.</text></svg>`;
}

export function donut(parts, { size = 150, label = "Breakdown" } = {}) {
  const tot = parts.reduce((s, p) => s + p.v, 0) || 1; let a = -Math.PI / 2; const r = 56, c = 75;
  const arcs = parts.map((p) => { const d = (p.v / tot) * Math.PI * 2, x0 = c + r * Math.cos(a), y0 = c + r * Math.sin(a); a += d; const x1 = c + r * Math.cos(a), y1 = c + r * Math.sin(a);
    return `<path d="M${x0} ${y0} A${r} ${r} 0 ${d > Math.PI ? 1 : 0} 1 ${x1} ${y1}" fill="none" stroke="${p.color}" stroke-width="18"><title>${esc(p.name)} ${Math.round((p.v / tot) * 100)}%</title></path>`; }).join("");
  return `<div style="display:flex;gap:16px;align-items:center"><svg viewBox="0 0 150 150" width="${size}" height="${size}" role="img" aria-label="${esc(label)}">${arcs}</svg>
    <div class="legend" style="flex-direction:column;gap:5px">${parts.map((p) => `<span><i style="background:${p.color}"></i>${esc(p.name)} <b style="color:var(--text)">${Math.round((p.v / tot) * 100)}%</b></span>`).join("")}</div></div>`;
}
