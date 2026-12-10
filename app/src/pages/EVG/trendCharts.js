// The two activity charts of the EVG metrics panel, drawn with the S2 grid's hand-made SVG helpers (same look, axes, hover bands and IST labels).
//   busyChart  : items per hour as a blue area (burst hours = ringed blue dots); with K > 1 also the K-hour average as a line
//   velocityChart     : items this hour minus the hour before (K = 1), as red (up) / blue (down) bars
//   accelerationChart : velocity minus the velocity K hours earlier, as red (up) / blue (down) bars
import { VIZ, fmt, el, niceMax, niceScale, frame, xAxis, hoverBands } from '../S2Grid/charts'

// every chart of the activity block has the same plot height, so the stacked charts line up and read as one set
export const CHART_H = 124

export function busyChart(host, rows, { smooth, k = 1, title = 'Items per hour', sub, h = CHART_H } = {}) {
  const vals = rows.map(r => r.n ?? 0)
  const sm = rows.map((_, i) => smooth?.[i] ?? null)
  const yMax = niceScale(Math.max(...vals, ...sm.filter(v => v != null), 1), 3)
  const burst = rows.map(r => (r.burst_z ?? 0) >= 2)
  const { svg, plot } = frame(host, {
    h, yMax, title, sub: `${sub ? `${sub} · ` : ''}trend · 1 hour`,
    legend: [{ color: VIZ.series1, label: 'items per hour' }, { color: VIZ.series1, label: 'ringed dot: burst hour (unusually busy)' }, ...(k > 1 ? [{ color: VIZ.ink, label: `${k}-hour average` }] : [])],
  })
  const n = rows.length
  // the Classic panel's look: a blue line over a light fill; burst hours are the same blue, as filled dots with a ring
  const line = vals.map((v, i) => `${i ? 'L' : 'M'}${plot.sx(i, n).toFixed(1)},${plot.sy(v).toFixed(1)}`).join('')
  el('path', { d: `${line}L${plot.x1},${plot.y1}L${plot.x0},${plot.y1}Z`, fill: VIZ.series1, opacity: 0.10 }, svg)
  el('path', { d: line, fill: 'none', stroke: VIZ.series1, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg)
  const pts = sm.map((v, i) => (v == null ? null : `${plot.sx(i, n).toFixed(1)},${plot.sy(v).toFixed(1)}`)).filter(Boolean)
  if (k > 1 && pts.length > 1) el('path', { d: 'M' + pts.join('L'), fill: 'none', stroke: VIZ.ink, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', opacity: 0.8 }, svg)
  rows.forEach((_, i) => {
    if (!burst[i]) return
    el('circle', { cx: plot.sx(i, n), cy: plot.sy(vals[i]), r: 5.5, fill: 'none', stroke: VIZ.series1, 'stroke-width': 1.5, opacity: 0.9 }, svg)
    el('circle', { cx: plot.sx(i, n), cy: plot.sy(vals[i]), r: 3.4, fill: VIZ.series1, stroke: VIZ.surface, 'stroke-width': 1 }, svg)
  })
  const peak = vals.indexOf(Math.max(...vals))
  for (const [i, cls] of [[peak, 'peak'], [n - 1, 'end']]) {
    if (i < 0 || (cls === 'end' && i === peak)) continue
    if (!burst[i]) el('circle', { cx: plot.sx(i, n), cy: plot.sy(vals[i]), r: 4, fill: VIZ.series1, stroke: VIZ.surface, 'stroke-width': 2 }, svg)
    el('text', { x: plot.sx(i, n), y: plot.sy(vals[i]) - 9, 'text-anchor': i > n * 0.75 ? 'end' : 'middle', class: 's2-dlabel' }, svg).textContent = (cls === 'peak' ? 'peak ' : '') + fmt(vals[i], 1)
  }
  xAxis(svg, plot, rows, 1)
  hoverBands(svg, plot, rows, 1, (r) => {
    const i = rows.indexOf(r)
    return `<br>${fmt(r.n ?? 0)} items${burst[i] ? ' · burst hour' : ''}${k > 1 ? `<br>${k}-hour average ${sm[i] == null ? '–' : fmt(sm[i], 1)}` : ''}`
  })
}

/** Velocity / acceleration as the Classic panel draws them: one bar per hour from a zero line, red above it, blue below. Only hours with enough history have a bar. */
export function diffChart(host, rows, { series, k, title, sub, h, tip, bucketHours = 1, nullTip = 'not enough earlier hours yet' }) {
  const vals = rows.map((_, i) => series?.[i] ?? null)
  const m = niceMax(Math.max(...vals.map(v => Math.abs(v ?? 0)), 0.5))
  const { svg, plot } = frame(host, { h, yMax: m, yMin: -m, ticks: 2, title, sub })
  const n = rows.length
  const zero = plot.sy(0)
  const bw = Math.max(1.5, Math.min(24, (plot.x1 - plot.x0) / n - 2))
  vals.forEach((v, i) => {
    if (v == null || v === 0) return
    const y = plot.sy(v)
    el('rect', { x: plot.sx(i, n) - bw / 2, y: Math.min(y, zero), width: bw, height: Math.max(1, Math.abs(zero - y)), fill: v > 0 ? VIZ.up : VIZ.down, rx: bw > 6 ? 2 : 0 }, svg)
  })
  el('line', { x1: plot.x0, x2: plot.x1, y1: zero, y2: zero, stroke: VIZ.axis, 'stroke-width': 1 }, svg)
  xAxis(svg, plot, rows, bucketHours)
  hoverBands(svg, plot, rows, bucketHours, (r) => {
    const v = vals[rows.indexOf(r)]
    return v == null ? `<br>${nullTip}` : `<br>${tip(v, k)}`
  })
}

const ago = (k) => (k === 1 ? 'the hour before' : `${k} h before`)

export function velocityChart(host, rows, { trend, k = 1, sub = k === 1 ? 'items per hour: change from the hour before (red = busier, blue = quieter)' : `items per hour now minus ${k} hours earlier (red = busier, blue = quieter)`, h = CHART_H } = {}) {
  diffChart(host, rows, {
    series: trend, k, title: 'Velocity', sub, h,
    tip: (v) => (Math.abs(v) < 0.05 ? `0 /h: about the same as ${ago(k)}` : `${v > 0 ? '+' : '−'}${fmt(Math.abs(v), 1)} /h: ${v > 0 ? 'more' : 'fewer'} items per hour than ${ago(k)}`),
  })
}

export function accelerationChart(host, rows, { accel, k = 1, sub = k === 1 ? 'change in velocity between hours (red = speeding up, blue = slowing down)' : `velocity now minus ${k} hours earlier (red = speeding up, blue = slowing down)`, h = CHART_H } = {}) {
  diffChart(host, rows, {
    series: accel, k, title: 'Acceleration', sub, h,
    tip: (v) => (Math.abs(v) < 0.05 ? `0 /h²: velocity unchanged vs ${ago(k)}` : `${v > 0 ? '+' : '−'}${fmt(Math.abs(v), 1)} /h²: velocity ${v > 0 ? 'higher' : 'lower'} than ${ago(k)}`),
  })
}
