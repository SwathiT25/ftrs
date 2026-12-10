/* Hand-drawn SVG charts for the metrics panel. No chart library, same rule as the rest of the
   app: nothing is fetched at run time.

   Palette note -- these are not arbitrary colours. The two categorical slots, both arms of the
   cooperation/conflict diverging ramp and the three status steps were each run through the
   dataviz validator against this panel's surface (#161b22) and pass their gates: series pair
   worst-case CVD dE 26.8, each diverging arm monotone in lightness with >=3:1 at its light end.
   Change a hex here and it has to be re-validated. */

const VIZ = {
  surface: "#161b22",
  grid: "#242c37",
  axis: "#8b98a5",
  ink: "#e6edf3",
  series1: "#3987e5",     // categorical slot 1 -- volume, mentions
  series2: "#d95926",     // categorical slot 2
  up: "#cf3b3b",          // diverging: accelerating
  down: "#3987e5",        // diverging: cooling
  tierGreen: "#2ea86a",   // status -- same three the map dots use
  tierYellow: "#e3b23c",
  tierRed: "#e0483c",
  coopVerbal: "#86b6ef",  // cooperation arm, light -> dark
  coopMaterial: "#2a78d6",
  confVerbal: "#e87070",  // conflict arm, light -> dark
  confMaterial: "#c93a3a",
};

const PAD = { t: 10, r: 10, b: 18, l: 34 };
const SVG_NS = "http://www.w3.org/2000/svg";

function el(name, attrs = {}, parent = null) {
  const n = document.createElementNS(SVG_NS, name);
  for (const k in attrs) if (attrs[k] !== null && attrs[k] !== undefined) n.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(n);
  return n;
}

function fmt(v, digits = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const a = Math.abs(v);
  if (a >= 1e6) return (v / 1e6).toFixed(1) + "M";
  if (a >= 1e4) return (v / 1e3).toFixed(0) + "k";
  if (a >= 1000) return v.toLocaleString(undefined, { maximumFractionDigits: 0 });
  return v.toLocaleString(undefined, { maximumFractionDigits: digits });
}

function niceMax(v) {
  if (v <= 0) return 1;
  const mag = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10]) if (v <= m * mag) return m * mag;
  return 10 * mag;
}

/* The axis top has to divide by the tick count into round numbers -- otherwise a max of 25,000
   over 3 ticks prints "8,333", which reads as data rather than as a scale. */
function niceScale(rawMax, ticks) {
  return niceMax(rawMax / ticks) * ticks;
}

function tLabel(iso, bucketHours) {
  const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
  const day = d.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
  if (bucketHours >= 24) return day;
  return day + " " + String(d.getUTCHours()).padStart(2, "0") + "h";
}

/* One shared tooltip element, positioned against the page. */
let tip = null;
function showTip(html, ev) {
  if (!tip) {
    tip = document.createElement("div");
    tip.className = "viztip";
    document.body.appendChild(tip);
  }
  tip.innerHTML = html;
  tip.style.display = "block";
  const r = tip.getBoundingClientRect();
  let x = ev.clientX + 14, y = ev.clientY - r.height - 10;
  if (x + r.width > window.innerWidth - 8) x = ev.clientX - r.width - 14;
  if (y < 8) y = ev.clientY + 16;
  tip.style.left = x + "px";
  tip.style.top = y + "px";
}
function hideTip() { if (tip) tip.style.display = "none"; }

/* Frame shared by every time chart: hairline gridlines, muted ticks, a hover band per bucket. */
function frame(host, { h = 120, yMax, yMin = 0, ticks = 3, title, sub, legend }) {
  host.innerHTML = "";
  if (title) {
    const head = document.createElement("div");
    head.className = "chart-head";
    head.innerHTML = `<span class="chart-title">${title}</span>` +
                     (sub ? `<span class="chart-sub">${sub}</span>` : "");
    host.appendChild(head);
  }
  if (legend && legend.length) {
    const lg = document.createElement("div");
    lg.className = "chart-legend";
    lg.innerHTML = legend.map((l) =>
      `<span><i style="background:${l.color}"></i>${l.label}</span>`).join("");
    host.appendChild(lg);
  }
  const w = Math.max(180, host.clientWidth || 340);
  const svg = el("svg", { width: "100%", height: h, viewBox: `0 0 ${w} ${h}`,
                          preserveAspectRatio: "none", class: "chart" });
  host.appendChild(svg);
  const plot = { x0: PAD.l, x1: w - PAD.r, y0: PAD.t, y1: h - PAD.b, w, h, yMax, yMin };
  plot.sx = (i, n) => plot.x0 + (plot.x1 - plot.x0) * (n > 1 ? i / (n - 1) : 0.5);
  plot.sy = (v) => plot.y1 - (plot.y1 - plot.y0) * ((v - yMin) / (yMax - yMin || 1));

  for (let i = 0; i <= ticks; i++) {
    const v = yMin + (yMax - yMin) * (i / ticks);
    const y = plot.sy(v);
    el("line", { x1: plot.x0, x2: plot.x1, y1: y, y2: y, stroke: VIZ.grid,
                 "stroke-width": 1 }, svg);
    el("text", { x: plot.x0 - 5, y: y + 3.5, "text-anchor": "end", class: "tick" },
       svg).textContent = fmt(v, yMax < 10 ? 1 : 0);
  }
  return { svg, plot };
}

function xAxis(svg, plot, rows, bucketHours) {
  const n = rows.length;
  const want = Math.min(4, n);
  for (let k = 0; k < want; k++) {
    const i = Math.round((k / (want - 1 || 1)) * (n - 1));
    const anchor = k === 0 ? "start" : (k === want - 1 ? "end" : "middle");
    el("text", { x: plot.sx(i, n), y: plot.h - 5, "text-anchor": anchor, class: "tick" },
       svg).textContent = tLabel(rows[i].t, bucketHours);
  }
}

/* Invisible hover bands, one per bucket: hit targets far larger than the marks they select. */
function hoverBands(svg, plot, rows, bucketHours, rowHtml, onPick) {
  const n = rows.length;
  const bw = (plot.x1 - plot.x0) / Math.max(1, n - 1);
  const cursor = el("line", { x1: 0, x2: 0, y1: plot.y0, y2: plot.y1, stroke: VIZ.axis,
                              "stroke-width": 1, opacity: 0, "pointer-events": "none" }, svg);
  rows.forEach((r, i) => {
    const x = plot.sx(i, n);
    const band = el("rect", { x: x - bw / 2, y: plot.y0, width: Math.max(bw, 2),
                              height: plot.y1 - plot.y0, fill: "transparent" }, svg);
    band.addEventListener("mousemove", (ev) => {
      cursor.setAttribute("x1", x);
      cursor.setAttribute("x2", x);
      cursor.setAttribute("opacity", 0.5);
      showTip(`<b>${tLabel(r.t, bucketHours)}</b>${rowHtml(r)}`, ev);
    });
    band.addEventListener("mouseleave", () => { cursor.setAttribute("opacity", 0); hideTip(); });
    if (onPick) band.addEventListener("click", () => onPick(r, i));
  });
}

/* --- forms ------------------------------------------------------------------------------ */

/* Trend: one series, so no legend box -- the title names it. Area is a 10% wash under a 2px
   line, endpoint and peak direct-labelled and nothing else. */
export function areaChart(host, rows, opts) {
  const key = opts.key, color = opts.color || VIZ.series1;
  const vals = rows.map((r) => r[key] ?? 0);
  const yMax = niceScale(Math.max(...vals, 1), 3);
  const { svg, plot } = frame(host, { h: opts.h || 124, yMax, title: opts.title, sub: opts.sub });
  const n = rows.length;
  const line = vals.map((v, i) => `${i ? "L" : "M"}${plot.sx(i, n).toFixed(1)},${plot.sy(v).toFixed(1)}`).join("");
  el("path", { d: `${line}L${plot.x1},${plot.y1}L${plot.x0},${plot.y1}Z`, fill: color,
               opacity: 0.10 }, svg);
  el("path", { d: line, fill: "none", stroke: color, "stroke-width": 2,
               "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);

  const peak = vals.indexOf(Math.max(...vals));
  for (const [i, cls] of [[peak, "peak"], [n - 1, "end"]]) {
    if (i < 0) continue;
    el("circle", { cx: plot.sx(i, n), cy: plot.sy(vals[i]), r: 4, fill: color,
                   stroke: VIZ.surface, "stroke-width": 2 }, svg);
    const anchor = i > n * 0.75 ? "end" : "middle";
    el("text", { x: plot.sx(i, n), y: plot.sy(vals[i]) - 8, "text-anchor": anchor,
                 class: "dlabel" }, svg).textContent =
      (cls === "peak" ? "peak " : "") + fmt(vals[i], 1);
  }
  xAxis(svg, plot, rows, opts.bucketHours);
  hoverBands(svg, plot, rows, opts.bucketHours, opts.rowHtml ||
             ((r) => `<br>${fmt(r[key], 2)} ${opts.unit || ""}`), opts.onPick);
}

/* Acceleration: change against a baseline, so a diverging bar -- red above zero (surging),
   blue below (cooling), neutral zero rule between them. */
export function divergingBars(host, rows, opts) {
  const key = opts.key;
  const vals = rows.map((r) => r[key] ?? 0);
  const m = niceMax(Math.max(Math.max(...vals), Math.abs(Math.min(...vals)), 0.5));
  const { svg, plot } = frame(host, { h: opts.h || 110, yMax: m, yMin: -m, ticks: 2,
                                      title: opts.title, sub: opts.sub });
  const n = rows.length;
  const bw = Math.max(1.5, Math.min(24, (plot.x1 - plot.x0) / n - 2));
  const zero = plot.sy(0);
  vals.forEach((v, i) => {
    const y = plot.sy(v);
    el("rect", { x: plot.sx(i, n) - bw / 2, y: Math.min(y, zero), width: bw,
                 height: Math.max(1, Math.abs(zero - y)),
                 fill: v >= 0 ? VIZ.up : VIZ.down, rx: bw > 6 ? 2 : 0 }, svg);
  });
  el("line", { x1: plot.x0, x2: plot.x1, y1: zero, y2: zero, stroke: VIZ.axis,
               "stroke-width": 1 }, svg);
  xAxis(svg, plot, rows, opts.bucketHours);
  hoverBands(svg, plot, rows, opts.bucketHours, opts.rowHtml ||
             ((r) => `<br>${r[key] > 0 ? "+" : ""}${fmt(r[key], 2)} ${opts.unit || ""}`),
             opts.onPick);
}

/* Part-to-whole over time. `series` is ordered bottom-to-top; each segment is separated by a
   2px gap in the surface colour rather than a stroke. */
export function stackedColumns(host, rows, opts) {
  const series = opts.series;
  const totals = rows.map((r) => series.reduce((a, s) => a + (r[s.key] ?? 0), 0));
  const asShare = opts.share;
  const yMax = asShare ? 1 : niceScale(Math.max(...totals, 1), 3);
  const { svg, plot } = frame(host, {
    h: opts.h || 118, yMax, title: opts.title, sub: opts.sub,
    legend: series.map((s) => ({ color: s.color, label: s.label })),
    ticks: asShare ? 2 : 3,
  });
  const n = rows.length;
  const bw = Math.max(1.5, Math.min(24, (plot.x1 - plot.x0) / n - 2));
  rows.forEach((r, i) => {
    const tot = totals[i] || 1;
    let acc = 0;
    series.forEach((s) => {
      const raw = r[s.key] ?? 0;
      if (!raw) return;
      const v = asShare ? raw / tot : raw;
      const y0 = plot.sy(acc), y1 = plot.sy(acc + v);
      const gap = y0 - y1 > 5 ? 2 : 0;          // surface gap, only when there is room for it
      el("rect", { x: plot.sx(i, n) - bw / 2, y: y1, width: bw,
                   height: Math.max(0.8, y0 - y1 - gap), fill: s.color }, svg);
      acc += v;
    });
  });
  xAxis(svg, plot, rows, opts.bucketHours);
  hoverBands(svg, plot, rows, opts.bucketHours, (r) => {
    const tot = series.reduce((a, s) => a + (r[s.key] ?? 0), 0) || 1;
    return series.map((s) => `<br><i style="background:${s.color}"></i>${s.label}: ` +
      `${fmt(r[s.key] ?? 0)} (${Math.round(100 * (r[s.key] ?? 0) / tot)}%)`).join("");
  }, opts.onPick);
}

/* A line that can go either side of zero (tone, Goldstein): the zero rule is the reference,
   so the fill is split — warm below, cool above. */
export function baselineLine(host, rows, opts) {
  const key = opts.key;
  const vals = rows.map((r) => (r[key] === null || r[key] === undefined ? null : r[key]));
  const present = vals.filter((v) => v !== null);
  if (!present.length) { host.innerHTML = `<p class="hint">no ${opts.title} in this window.</p>`; return; }
  const m = niceMax(Math.max(Math.max(...present), Math.abs(Math.min(...present)), 1));
  const { svg, plot } = frame(host, { h: opts.h || 110, yMax: m, yMin: -m, ticks: 2,
                                      title: opts.title, sub: opts.sub });
  const n = rows.length;
  let d = "", pen = false;
  vals.forEach((v, i) => {
    if (v === null) { pen = false; return; }
    d += `${pen ? "L" : "M"}${plot.sx(i, n).toFixed(1)},${plot.sy(v).toFixed(1)}`;
    pen = true;
  });
  el("line", { x1: plot.x0, x2: plot.x1, y1: plot.sy(0), y2: plot.sy(0), stroke: VIZ.axis,
               "stroke-width": 1 }, svg);
  el("path", { d, fill: "none", stroke: opts.color || VIZ.series2, "stroke-width": 2,
               "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  const last = vals.map((v, i) => [v, i]).filter(([v]) => v !== null).pop();
  if (last) {
    el("circle", { cx: plot.sx(last[1], n), cy: plot.sy(last[0]), r: 4,
                   fill: opts.color || VIZ.series2, stroke: VIZ.surface, "stroke-width": 2 }, svg);
    el("text", { x: plot.sx(last[1], n), y: plot.sy(last[0]) - 8, "text-anchor": "end",
                 class: "dlabel" }, svg).textContent = fmt(last[0], 2);
  }
  xAxis(svg, plot, rows, opts.bucketHours);
  hoverBands(svg, plot, rows, opts.bucketHours,
             (r) => `<br>${opts.title}: ${r[key] === null ? "–" : fmt(r[key], 2)}`, opts.onPick);
}

/* Ranked magnitude: horizontal bars, one hue, value at the tip. */
export function rankBars(host, rows, opts) {
  host.innerHTML = "";
  const head = document.createElement("div");
  head.className = "chart-head";
  head.innerHTML = `<span class="chart-title">${opts.title}</span>` +
                   (opts.sub ? `<span class="chart-sub">${opts.sub}</span>` : "");
  host.appendChild(head);
  if (!rows.length) { host.insertAdjacentHTML("beforeend", '<p class="hint">nothing here.</p>'); return; }
  const max = Math.max(...rows.map((r) => r.value), 1);
  const list = document.createElement("div");
  list.className = "rankbars";
  list.innerHTML = rows.map((r) => `
    <div class="rb" title="${r.label}">
      <span class="rb-label">${r.label}</span>
      <span class="rb-track"><i style="width:${Math.max(2, 100 * r.value / max)}%;
            background:${r.color || VIZ.series1}"></i></span>
      <span class="rb-value">${fmt(r.value, 2)}</span>
    </div>`).join("");
  host.appendChild(list);
}

/* The decay model, judged by eye: observed mentions per hour as bars, the fitted exponential
   over them. fit_r2 averages ~0.40 across the corpus, so this is the chart that says whether
   the number on the tile means anything for *this* event. */
export function decayChart(host, rawCurve, fit, opts = {}) {
  if (!rawCurve.length) { host.innerHTML = '<p class="hint">no mentions recorded for this event.</p>'; return; }
  // SQL only returns hours that had mentions. Plotting those back to back would stretch a
  // quiet tail into a flat run and make the decay look slower than it is, so the empty hours
  // are filled in and the x axis stays linear in time.
  const curve = [];
  const t0 = new Date(rawCurve[0].t), tEnd = new Date(rawCurve[rawCurve.length - 1].t);
  const byHour = new Map(rawCurve.map((c) => [new Date(c.t).getTime(), c.n]));
  for (let t = t0.getTime(); t <= tEnd.getTime() && curve.length < 2000; t += 3.6e6) {
    curve.push({ t: new Date(t).toISOString(), n: byHour.get(t) || 0 });
  }
  const vals = curve.map((c) => c.n);
  const yMax = niceScale(Math.max(...vals, 1), 3);
  const { svg, plot } = frame(host, { h: 118, yMax, title: opts.title || "Mentions per hour",
                                      sub: opts.sub });
  const n = curve.length;
  const bw = Math.max(2, Math.min(24, (plot.x1 - plot.x0) / n - 2));
  curve.forEach((c, i) => {
    const y = plot.sy(c.n);
    el("rect", { x: plot.sx(i, n) - bw / 2, y, width: bw, height: plot.y1 - y,
                 fill: VIZ.series1, rx: bw > 6 ? 2 : 0 }, svg);
  });
  if (fit && fit.lambda) {
    const n0 = vals[0] || 1;
    let d = "";
    for (let i = 0; i < n; i++) {
      const hrs = (new Date(curve[i].t) - new Date(curve[0].t)) / 3.6e6;
      d += `${i ? "L" : "M"}${plot.sx(i, n).toFixed(1)},${plot.sy(n0 * Math.exp(-fit.lambda * hrs)).toFixed(1)}`;
    }
    el("path", { d, fill: "none", stroke: VIZ.series2, "stroke-width": 2,
                 "stroke-dasharray": "4 3" }, svg);
  }
  xAxis(svg, plot, curve, 1);
  hoverBands(svg, plot, curve, 1, (c) => `<br>${c.n} mention${c.n === 1 ? "" : "s"}`);
}

export { VIZ, fmt };
