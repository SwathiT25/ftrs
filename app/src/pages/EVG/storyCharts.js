// The daily charts of the storyline tracker, drawn with the S2 grid's SVG helpers (same look, axes, hover bands). One bucket = one IST day.
//   dailyBars      : articles per day, coloured by the burst state of that day (0 normal, 1 burst, 2 strong burst), a day that is not over is faded
//   dailySeverity  : the highest severity among the events of each day, as a line
//   dailyDiff      : velocity / acceleration per day as a line (dots red above zero, blue below), the same drawing as the hourly ones
//   growthChart    : cumulative articles and cumulative events per day
import { VIZ, fmt, el, niceScale, frame, xAxis, hoverBands, showTip, hideTip, tLabel } from '../S2Grid/charts'
import { runNewsTime } from './lib/evg'
import { diffChart, CHART_H } from './trendCharts'

const BURST_COLOR = [VIZ.series1, VIZ.series2, VIZ.up]
const BURST_NAME = ['normal day', 'burst: an unusually busy day', 'strong burst']
const NO_HISTORY = 'burst needs 5 earlier days of history: not enough yet'

export function dailyBars(host, rows, { unit = 'day', bucketHours = 24, title = `Articles per ${unit}`, sub = `bar colour = burst state of the ${unit}`, h = CHART_H } = {}) {
  const vals = rows.map(r => r.items ?? 0)
  const yMax = niceScale(Math.max(...vals, 1), 3)
  const { svg, plot } = frame(host, { h, yMax, title, sub, legend: BURST_COLOR.map((color, i) => ({ color, label: BURST_NAME[i] })) })
  const n = rows.length
  const bw = Math.max(3, Math.min(40, (plot.x1 - plot.x0) / n - 3))
  rows.forEach((r, i) => {
    const y = plot.sy(vals[i])
    el('rect', { x: plot.sx(i, n) - bw / 2, y, width: bw, height: Math.max(vals[i] > 0 ? 1 : 0, plot.y1 - y), fill: BURST_COLOR[r.burst || 0], opacity: r.partial_day ? 0.45 : 0.9 }, svg)
  })
  xAxis(svg, plot, rows, bucketHours)
  hoverBands(svg, plot, rows, bucketHours, (r) => `<br>${fmt(r.items ?? 0)} articles${r.unique_sources != null ? ` from ${fmt(r.unique_sources)} sources` : ''}<br>${BURST_NAME[r.burst || 0]}${r.burst_z != null ? ` (z ${fmt(r.burst_z, 1)})` : ''}`
    + `${r.insufficient_history ? `<br><i>${NO_HISTORY}</i>` : ''}${r.partial_day ? `<br><i>the ${unit} is not over: the figures are still growing</i>` : ''}`)
}

// Severity is shown on a 0-1.0 scale (the pipeline's 0-100 score divided by 100): the y axis runs in steps of 0.2 up to the highest value
function sevAxis(vals01) {
  const m = Math.max(0, ...vals01.filter(v => v != null))
  const yMax = Math.max(0.2, Math.ceil(m * 5) / 5)
  return { yMax, ticks: Math.round(yMax / 0.2) }
}

export function dailySeverity(host, rows, { unit = 'day', bucketHours = 24, title = `Severity per ${unit}`, sub = `the highest severity among the events reported that ${unit}`, h = CHART_H } = {}) {
  const vals = rows.map(r => (r.severity == null ? null : Number(r.severity) / 100))
  const { yMax, ticks } = sevAxis(vals)
  const { svg, plot } = frame(host, { h, yMax, ticks, title, sub })
  const n = rows.length
  let d = '', pen = false
  vals.forEach((v, i) => {
    if (v == null) { pen = false; return }
    d += `${pen ? 'L' : 'M'}${plot.sx(i, n).toFixed(1)},${plot.sy(v).toFixed(1)}`
    pen = true
  })
  if (d) el('path', { d, fill: 'none', stroke: VIZ.ink, 'stroke-width': 1.6, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', opacity: 0.85 }, svg)
  vals.forEach((v, i) => { if (v != null) el('circle', { cx: plot.sx(i, n), cy: plot.sy(v), r: 3.6, fill: VIZ.series1, stroke: VIZ.surface, 'stroke-width': 1 }, svg) })
  xAxis(svg, plot, rows, bucketHours)
  hoverBands(svg, plot, rows, bucketHours, (r) => `<br>${r.severity == null ? `no scored event that ${unit}` : `highest severity ${fmt(r.severity / 100, 2)}`}`)
}

/** velocity / acceleration of the daily series (the worker's dynamics: a 3-day smoothing of the articles per day). */
export function dailyDiff(host, rows, { key, title, sub, up, down, unit = 'articles/day', bucketHours = 24, nullTip = 'the day is not over, or too little history yet', h = CHART_H } = {}) {
  diffChart(host, rows, {
    series: rows.map(r => (r.partial_day ? null : r[key] ?? null)), k: 1, title, sub, h, up, down, bucketHours, nullTip,
    tip: (v) => (Math.abs(v) < 0.05 ? `${key} 0` : `${key} ${v > 0 ? '+' : '−'}${fmt(Math.abs(v), 1)} ${unit}`)
      + (rows.find(r => r[key] === v)?.insufficient_history ? '<br><i>the first days: little history behind this figure</i>' : ''),
  })
}

export function growthChart(host, rows, { title = 'Overall so far', sub = 'running totals since the storyline began', bucketHours = 24, h = CHART_H } = {}) {
  const yMax = niceScale(Math.max(...rows.map(r => Math.max(r.cum_items ?? 0, r.cum_events ?? 0)), 1), 3)
  const { svg, plot } = frame(host, { h, yMax, title, sub, legend: [{ color: VIZ.series1, label: `articles: ${fmt(rows[rows.length - 1]?.cum_items ?? 0)} so far` }, { color: VIZ.series2, label: `events: ${fmt(rows[rows.length - 1]?.cum_events ?? 0)} so far` }] })
  const n = rows.length
  for (const [key, color] of [['cum_items', VIZ.series1], ['cum_events', VIZ.series2]]) {
    const d = rows.map((r, i) => `${i ? 'L' : 'M'}${plot.sx(i, n).toFixed(1)},${plot.sy(r[key] ?? 0).toFixed(1)}`).join('')
    el('path', { d, fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg)
    if (n) el('circle', { cx: plot.sx(n - 1, n), cy: plot.sy(rows[n - 1][key] ?? 0), r: 3.6, fill: color, stroke: VIZ.surface, 'stroke-width': 1 }, svg)
  }
  xAxis(svg, plot, rows, bucketHours)
  hoverBands(svg, plot, rows, bucketHours, (r) => `<br>${fmt(r.cum_items ?? 0)} articles and ${fmt(r.cum_events ?? 0)} events so far`)
}

/** An event's running totals by hour: articles and outlets (each outlet counted from the hour it first reported). */
export function cumulativeChart(host, rows, { unit = 'hour', bucketHours = 1, title = 'Articles and outlets over time', sub = `running totals by ${unit}`, h = CHART_H } = {}) {
  const yMax = niceScale(Math.max(...rows.map(r => Math.max(r.cum_articles ?? 0, r.cum_outlets ?? 0)), 1), 3)
  const { svg, plot } = frame(host, { h, yMax, title, sub, legend: [{ color: VIZ.series1, label: 'articles' }, { color: VIZ.series2, label: 'outlets' }] })
  const n = rows.length
  for (const [key, color] of [['cum_articles', VIZ.series1], ['cum_outlets', VIZ.series2]]) {
    const d = rows.map((r, i) => `${i ? 'L' : 'M'}${plot.sx(i, n).toFixed(1)},${plot.sy(r[key] ?? 0).toFixed(1)}`).join('')
    el('path', { d, fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg)
    if (n) el('circle', { cx: plot.sx(n - 1, n), cy: plot.sy(rows[n - 1][key] ?? 0), r: 3.6, fill: color, stroke: VIZ.surface, 'stroke-width': 1 }, svg)
  }
  xAxis(svg, plot, rows, bucketHours)
  hoverBands(svg, plot, rows, bucketHours, (r) => `<br>${fmt(r.cum_articles ?? 0)} articles from ${fmt(r.cum_outlets ?? 0)} outlets so far`)
}

/** An event's articles and outlets in each hour / day / week / month, as two lines with a dot per period (not running totals). */
export function periodChart(host, rows, { unit = 'day', bucketHours = 24, title = `Articles and outlets per ${unit}`, sub = `how many came in each ${unit}`, h = CHART_H } = {}) {
  const art = rows.map(r => r.articles ?? 0), out = rows.map(r => r.outlets ?? 0)
  const yMax = niceScale(Math.max(...art, ...out, 1), 3)
  const { svg, plot } = frame(host, { h, yMax, title, sub, legend: [{ color: VIZ.series1, label: `articles per ${unit} (most ${fmt(Math.max(0, ...art))})` }, { color: VIZ.series2, label: `outlets per ${unit} (most ${fmt(Math.max(0, ...out))})` }] })
  const n = rows.length
  for (const [vals, color] of [[art, VIZ.series1], [out, VIZ.series2]]) {
    const d = vals.map((v, i) => `${i ? 'L' : 'M'}${plot.sx(i, n).toFixed(1)},${plot.sy(v).toFixed(1)}`).join('')
    el('path', { d, fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg)
    vals.forEach((v, i) => el('circle', { cx: plot.sx(i, n), cy: plot.sy(v), r: 3, fill: color, stroke: VIZ.surface, 'stroke-width': 1 }, svg))
  }
  xAxis(svg, plot, rows, bucketHours)
  hoverBands(svg, plot, rows, bucketHours, (r) => `<br>${fmt(r.articles ?? 0)} article${(r.articles ?? 0) === 1 ? '' : 's'} from ${fmt(r.outlets ?? 0)} outlet${(r.outlets ?? 0) === 1 ? '' : 's'} this ${unit}`)
}

/** The count in each day (week, month), as two lines: the articles reported that day and the events that first reported that day. Pairs with growthChart's running totals. */
export function perPeriodChart(host, rows, { unit = 'day', title = `Per ${unit}`, sub = `how many came in each ${unit}`, bucketHours = 24, h = CHART_H } = {}) {
  const art = rows.map(r => r.items ?? 0), ev = rows.map(r => r.new_events ?? 0)
  const yMax = niceScale(Math.max(...art, ...ev, 1), 3)
  const peak = (a) => Math.max(0, ...a)
  const { svg, plot } = frame(host, { h, yMax, title, sub, legend: [{ color: VIZ.series1, label: `articles per ${unit} (most ${fmt(peak(art))})` }, { color: VIZ.series2, label: `new events per ${unit} (most ${fmt(peak(ev))})` }] })
  const n = rows.length
  for (const [vals, color] of [[art, VIZ.series1], [ev, VIZ.series2]]) {
    const d = vals.map((v, i) => `${i ? 'L' : 'M'}${plot.sx(i, n).toFixed(1)},${plot.sy(v).toFixed(1)}`).join('')
    el('path', { d, fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg)
    vals.forEach((v, i) => el('circle', { cx: plot.sx(i, n), cy: plot.sy(v), r: 3, fill: color, stroke: VIZ.surface, 'stroke-width': 1 }, svg))
  }
  xAxis(svg, plot, rows, bucketHours)
  hoverBands(svg, plot, rows, bucketHours, (r) => `<br>${fmt(r.items ?? 0)} articles and ${fmt(r.new_events ?? 0)} new events this ${unit}`)
}

/** The event's severity as it stood after each pipeline run. */
const ADJ_COLOR = '#a371f7'      // the trend-adjusted line (purple, apart from the tier colours and the two series colours)
// severity bands in the 0-1 scale (the pipeline's level cuts 30.5 / 41.2 divided by 100): Normal (levels 1-2), Elevated (3), Critical (4-5)
const BANDS = [{ from: 0, to: 0.305, color: VIZ.tierGreen, label: 'Normal' }, { from: 0.305, to: 0.412, color: VIZ.tierYellow, label: 'Elevated' }, { from: 0.412, to: 1, color: VIZ.tierRed, label: 'Critical' }]

/**
 * The shared drawing of the severity-with-trend chart: plain scores (dots + thin line), the 3-day rolling mean (dashed), and the trend-adjusted severity (thick purple
 * line, one diamond per news day, a stem from each day's plain value to its adjusted one) on a true time axis. The scale is zoomed to where the values are (not 0 up), the
 * Normal / Elevated / Critical zones are shaded behind, and the latest values are written at the right edge.
 *   plain: [{x (ms), v (0-1), tip (html)}], roll: [{x, v, tip}], adj: [{x, v, raw, tip}], plainLabel: legend text of the dots.
 */
function drawSeverityTrend(host, { plain, roll, adj, title, sub, plainLabel, h = 200 }) {
  const hasRoll = roll.length > 1, hasAdj = adj.length > 0
  const xs = [...plain.map(p => p.x), ...(hasRoll ? roll.map(p => p.x) : []), ...adj.map(p => p.x)]
  const t0 = Math.min(...xs), t1 = Math.max(...xs)
  // zoomed y scale: the data range plus a margin, in steps of 0.05 (at least 0.2 tall), never below 0 or above 1
  const vals = [...plain.map(p => p.v), ...(hasRoll ? roll.map(p => p.v) : []), ...adj.flatMap(p => [p.v, p.raw])].filter(v => v != null)
  const lo = Math.min(...vals), hi = Math.max(...vals)
  let yMin = Math.max(0, Math.floor((lo - 0.04) / 0.05) * 0.05), yMax = Math.min(1, Math.ceil((hi + 0.04) / 0.05) * 0.05)
  if (yMax - yMin < 0.2) { const mid = (yMax + yMin) / 2; yMin = Math.max(0, mid - 0.1); yMax = Math.min(1, yMin + 0.2) }
  const ticks = Math.max(2, Math.round((yMax - yMin) / 0.05))
  const legend = [{ color: VIZ.series1, label: plainLabel }]
  if (hasRoll) legend.push({ color: VIZ.series2, label: '3-day rolling mean' })
  if (hasAdj) legend.push({ color: ADJ_COLOR, label: 'trend-adjusted' })
  const { svg, plot } = frame(host, { h, yMax, yMin, ticks: Math.min(ticks, 8), title, sub, legend, yDecimals: 2 })
  const x0 = plot.x0 + 8, x1 = plot.x1 - 46          // room on the right for the latest-value labels
  const sx = (ms) => (t1 > t0 ? x0 + (x1 - x0) * ((ms - t0) / (t1 - t0)) : (x0 + x1) / 2)
  const sy = plot.sy
  for (const b of BANDS) {                           // severity zones behind everything
    const a = Math.max(b.from, yMin), z = Math.min(b.to, yMax)
    if (z <= a) continue
    el('rect', { x: plot.x0, y: sy(z), width: plot.x1 - plot.x0, height: sy(a) - sy(z), fill: b.color, opacity: 0.09 }, svg)
    el('text', { x: plot.x1 - 2, y: sy(z) + 10, 'text-anchor': 'end', class: 's2-tick', fill: b.color, opacity: 0.85 }, svg).textContent = b.label
  }
  // the plain scores: a thin line (the raw material)
  const d = plain.map((p, i) => `${i ? 'L' : 'M'}${sx(p.x).toFixed(1)},${sy(p.v).toFixed(1)}`).join('')
  if (d) el('path', { d, fill: 'none', stroke: VIZ.ink, 'stroke-width': 1.2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', opacity: 0.55 }, svg)
  // the 3-day rolling mean: thin dashed, held to the right end (later runs only re-score, they add no news day)
  if (hasRoll) {
    const lastRoll = roll[roll.length - 1]
    const line = t1 > lastRoll.x ? [...roll, { x: t1, v: lastRoll.v }] : roll
    el('path', { d: line.map((p, i) => `${i ? 'L' : 'M'}${sx(p.x).toFixed(1)},${sy(p.v).toFixed(1)}`).join(''), fill: 'none', stroke: VIZ.series2, 'stroke-width': 1.6, 'stroke-dasharray': '5 4', 'stroke-linejoin': 'round', 'stroke-linecap': 'round', opacity: 0.9 }, svg)
    roll.forEach((p) => {
      const c = el('rect', { x: sx(p.x) - 3, y: sy(p.v) - 3, width: 6, height: 6, fill: VIZ.series2, stroke: VIZ.surface, 'stroke-width': 1 }, svg)
      c.addEventListener('mousemove', (ev) => showTip(p.tip, ev))
      c.addEventListener('mouseleave', hideTip)
    })
  }
  // trend-adjusted: stems from each day's plain value to the adjusted one, the thick purple line through the adjusted values, a diamond per news day
  if (hasAdj) {
    const lastAdj = adj[adj.length - 1]
    const line = t1 > lastAdj.x ? [...adj, { x: t1, v: lastAdj.v }] : adj
    adj.forEach((p) => { if (Math.abs(p.v - p.raw) > 0.004) el('line', { x1: sx(p.x), x2: sx(p.x), y1: sy(p.raw), y2: sy(p.v), stroke: ADJ_COLOR, 'stroke-width': 1.5, opacity: 0.8 }, svg) })
    el('path', { d: line.map((p, i) => `${i ? 'L' : 'M'}${sx(p.x).toFixed(1)},${sy(p.v).toFixed(1)}`).join(''), fill: 'none', stroke: ADJ_COLOR, 'stroke-width': 2.8, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg)
    adj.forEach((p) => {
      const cx = sx(p.x), cy = sy(p.v)
      const c = el('path', { d: `M${cx.toFixed(1)},${(cy - 5.5).toFixed(1)}L${(cx + 5.5).toFixed(1)},${cy.toFixed(1)}L${cx.toFixed(1)},${(cy + 5.5).toFixed(1)}L${(cx - 5.5).toFixed(1)},${cy.toFixed(1)}Z`, fill: ADJ_COLOR, stroke: VIZ.surface, 'stroke-width': 1.3 }, svg)
      c.addEventListener('mousemove', (ev) => showTip(p.tip, ev))
      c.addEventListener('mouseleave', hideTip)
    })
  }
  // the plain dots on top (a long run of identical scores keeps only its first and last dot)
  plain.forEach((p, i) => {
    if (i > 0 && i < plain.length - 1 && plain[i - 1].v === p.v && plain[i + 1].v === p.v) return
    const c = el('circle', { cx: sx(p.x), cy: sy(p.v), r: 3.4, fill: VIZ.series1, stroke: VIZ.surface, 'stroke-width': 1.2 }, svg)
    c.addEventListener('mousemove', (ev) => showTip(p.tip, ev))
    c.addEventListener('mouseleave', hideTip)
  })
  // the latest values, written at the right edge (pushed apart when they would overlap)
  const ends = []
  const lastPt = plain[plain.length - 1]
  if (lastPt) ends.push({ v: lastPt.v, text: lastPt.v.toFixed(2), color: VIZ.series1 })
  if (hasAdj) ends.push({ v: adj[adj.length - 1].v, text: adj[adj.length - 1].v.toFixed(2), color: ADJ_COLOR, bold: true })
  ends.sort((a, b) => a.v - b.v).forEach((e, i, a) => { e.y = sy(e.v) + 3.5; if (i > 0 && a[i - 1].y - e.y < 12) e.y = a[i - 1].y - 12 })
  ends.forEach(e => el('text', { x: x1 + 10, y: e.y, 'text-anchor': 'start', class: 's2-tick', fill: e.color, 'font-weight': e.bold ? 700 : 500 }, svg).textContent = e.text)
  // the ends of the time axis (and the middle): real dates, in IST
  const tk = [t0, (t0 + t1) / 2, t1].filter((v, i, a) => i === 0 || v !== a[i - 1])
  const long = t1 - t0 >= 36 * 3600e3
  tk.forEach((ms, k) => el('text', { x: sx(ms), y: plot.h - 5, 'text-anchor': k === 0 ? 'start' : k === tk.length - 1 ? 'end' : 'middle', class: 's2-tick' }, svg).textContent = tLabel(new Date(ms).toISOString(), long ? 24 : 1))
}

const adjTip = (r, v, raw, unit = 'news day') => `<b>${r.day}</b> (IST ${unit})<br>trend-adjusted ${fmt(v, 2)} = plain ${fmt(raw, 2)} ${r.adj < 0 ? '−' : '+'} ${fmt(Math.abs(r.adj) / 100, 2)} trend`
  + `<br>${r.w > 0 ? `${r.adj > 0.05 ? 'rising' : r.adj < -0.05 ? 'cooling' : 'steady'} · ${fmt(r.days)} ${unit}${r.days === 1 ? '' : 's'} · ${fmt(r.articles)} articles · ${fmt(r.outlets)} outlets` : 'too little history to adjust (needs 2 news days, 3 articles, 2 outlets)'}`

/** An EVENT's severity after each pipeline run (dots), its 3-day rolling mean and the trend-adjusted severity, on a true time axis (see drawSeverityTrend). */
export function runSeverityChart(host, rows, { title = 'Severity along the event timeline', sub = 'dots = score after each run · purple = score moved by the trend', daily = [], adjusted = [], h = 200 } = {}) {
  // x = WHEN the news happened (the time of the articles that run added), not when the pipeline processed them
  const ts = (r) => { const n = runNewsTime(r); const v = n.to || n.from || r.t; return v ? new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(v) ? v : `${v}Z`).getTime() : NaN }
  const plain = rows.map(r => ({ r, x: ts(r), v: r.sev_s == null ? null : Number(r.sev_s) / 100 })).filter(p => Number.isFinite(p.x) && p.v != null).sort((a, b) => a.x - b.x)
    .map(p => ({ x: p.x, v: p.v, tip: `<b>${tLabel(new Date(p.x).toISOString(), 1)}</b><br>run #${p.r.run_id}: severity ${fmt(p.v, 2)} · ${fmt(p.r.n_articles ?? p.r.n_items ?? 0)} articles`
      + `${p.r.ts && Math.abs(new Date(p.r.ts).getTime() - p.x) > 2 * 3600e3 ? `<br>processed ${tLabel(p.r.ts, 1)}` : ''}` }))
  const roll = (daily || []).map(r => ({ r, x: ts({ t: r.at }), v: r.rolling == null ? null : Number(r.rolling) / 100 })).filter(p => Number.isFinite(p.x) && p.v != null)
    .map(p => ({ x: p.x, v: p.v, tip: `<b>${p.r.day}</b> (IST news day)<br>3-day rolling mean ${fmt(p.v, 2)} over ${fmt(p.r.n)} news day${p.r.n === 1 ? '' : 's'}<br>that day's severity ${fmt(Number(p.r.sev) / 100, 2)}` }))
  // drawn only when the trend moved at least one day's value
  const showAdj = (adjusted || []).some(r => r.w > 0 && Math.abs(r.adj) >= 0.05)
  const adj = showAdj ? (adjusted || []).map(r => ({ r, x: ts({ t: r.at }), v: Number(r.adjusted) / 100, raw: Number(r.sev) / 100 })).filter(p => Number.isFinite(p.x))
    .map(p => ({ x: p.x, v: p.v, raw: p.raw, tip: adjTip(p.r, p.v, p.raw) })) : []
  if (!plain.length) return
  drawSeverityTrend(host, { plain, roll, adj, title, sub, plainLabel: 'score after a run', h })
}

/** A STORYLINE's severity per day: the highest severity of its events each day (dots), the 3-day rolling mean of those, and the trend-adjusted severity. */
export function storySeverityChart(host, rows, { title = 'Severity per day, trend-adjusted', sub = 'dots = highest severity of the storyline\'s events that day · purple = moved by the trend', adjusted = [], h = 200 } = {}) {
  const at = (r) => new Date(r.at).getTime()
  const plain = (adjusted || []).map(r => ({ r, x: at(r), v: Number(r.sev) / 100 })).filter(p => Number.isFinite(p.x))
    .map(p => ({ x: p.x, v: p.v, tip: `<b>${p.r.day}</b> (IST day)<br>highest severity of the storyline's events: ${fmt(p.v, 2)}` }))
  // the rolling mean on the same days: the plain value minus its momentum
  const roll = (adjusted || []).map(r => ({ r, x: at(r), v: (Number(r.sev) - Number(r.ms)) / 100 })).filter(p => Number.isFinite(p.x))
    .map(p => ({ x: p.x, v: p.v, tip: `<b>${p.r.day}</b> (IST day)<br>3-day rolling mean ${fmt(p.v, 2)}<br>that day's severity ${fmt(Number(p.r.sev) / 100, 2)}` }))
  const showAdj = (adjusted || []).some(r => r.w > 0 && Math.abs(r.adj) >= 0.05)
  const adj = showAdj ? (adjusted || []).map(r => ({ r, x: at(r), v: Number(r.adjusted) / 100, raw: Number(r.sev) / 100 })).filter(p => Number.isFinite(p.x))
    .map(p => ({ x: p.x, v: p.v, raw: p.raw, tip: adjTip(p.r, p.v, p.raw, 'day') })) : []
  if (!plain.length) return
  drawSeverityTrend(host, { plain, roll, adj, title, sub, plainLabel: 'highest severity that day', h })
}
