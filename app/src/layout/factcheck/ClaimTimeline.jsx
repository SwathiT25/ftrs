import { useState } from 'react'
import { dateOf, timeOf } from './dates'

// When each published fact-check and trusted report appeared, on one date axis, with the claim's own date marked when it is known.
// Fact-checks sit above the axis (coloured by rating), trusted outlets below it (green). Dots that would overlap are stacked.

const RATING_DOT = { False: 'fcx-r-false', Misleading: 'fcx-r-mislead', True: 'fcx-r-true' }
const DAY = 86400000

export default function ClaimTimeline({ fcs, sources, claimDate }) {
  const [tip, setTip] = useState(null)
  const pts = [
    ...fcs.map((f, i) => ({ kind: 'fc', t: timeOf(f.published), key: `f${i}`, url: f.url, who: f.org, title: f.title, label: f.rating, cls: RATING_DOT[f.rating] || 'fcx-r-none', date: f.published })),
    ...sources.map((s, i) => ({ kind: 'news', t: timeOf(s.date), key: `n${i}`, url: s.url, who: s.outlet, title: s.title, label: 'Trusted outlet', cls: 'fcx-r-trust', date: s.date })),
  ].filter(p => p.t != null)
  const claimT = timeOf(claimDate)
  if (pts.length < 1) return null

  const all = [...pts.map(p => p.t), ...(claimT != null ? [claimT] : [])]
  const min = Math.min(...all), max = Math.max(...all)
  const span = Math.max(max - min, 2 * DAY)
  const lo = min - span * 0.07, hi = max + span * 0.07
  const x = t => 2 + ((t - lo) / (hi - lo)) * 96
  const lanes = { fc: [], news: [] }
  const placed = pts.slice().sort((a, b) => a.t - b.t).map(p => {
    const left = x(p.t)
    const lane = lanes[p.kind]
    let row = 0
    while (lane.some(q => q.row === row && Math.abs(q.left - left) < 3)) row += 1
    lane.push({ left, row })
    return { ...p, left, row: Math.min(row, 3) }
  })
  const rowsTop = Math.max(0, ...placed.filter(p => p.kind === 'fc').map(p => p.row)) + 1
  const rowsBottom = Math.max(0, ...placed.filter(p => p.kind === 'news').map(p => p.row)) + 1
  const lane = rows => 22 + rows * 15
  const axisY = lane(rowsTop)
  const height = axisY + lane(rowsBottom) + 6

  return (
    <div className="fcx-tl" aria-label="Timeline of published fact-checks and trusted reports">
      <div className="fcx-tl-plot" style={{ height }}>
        <span className="fcx-tl-name" style={{ top: 2 }}>Fact-checks</span>
        <span className="fcx-tl-name" style={{ bottom: 2 }}>Trusted outlets</span>
        <div className="fcx-tl-axis" style={{ top: axisY }}>
          <span className="fcx-tl-end" style={{ left: 0 }}>{dateOf(min)}</span>
          {max - min >= DAY && <span className="fcx-tl-end" style={{ right: 0 }}>{dateOf(max)}</span>}
          {claimT != null && (
            <span className="fcx-tl-claim" style={{ left: `${x(claimT)}%` }} title={`Cited source dated ${dateOf(claimDate)}`}>
              <i aria-hidden="true" /><em>Source</em>
            </span>
          )}
        </div>
        {placed.map(p => {
          const style = p.kind === 'fc' ? { left: `${p.left}%`, top: axisY - 14 - p.row * 15 } : { left: `${p.left}%`, top: axisY + 5 + p.row * 15 }
          return (
            <a
              key={p.key} className={`fcx-tl-dot ${p.cls}`} href={p.url || undefined} target="_blank" rel="noopener noreferrer" style={style}
              onMouseEnter={() => setTip(p)} onFocus={() => setTip(p)} onMouseLeave={() => setTip(null)} onBlur={() => setTip(null)}
              aria-label={`${p.who}, ${p.label}, ${dateOf(p.date)}: ${p.title}`}
            />
          )
        })}
      </div>
      <div className="fcx-tl-tip" aria-live="polite">
        {tip
          ? <><b>{tip.who}</b> · {tip.label} · {dateOf(tip.date)}<br /><span className="fcx-faint">{tip.title}</span></>
          : <span className="fcx-faint">Hover or tab to a dot to see what it is.{claimT != null ? ' The dashed line is the date of the source the answer cited for this claim.' : ''}</span>}
      </div>
    </div>
  )
}
