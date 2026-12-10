import { sparkPoints } from './lib/evg'

/** A tiny trend line: articles over the event's life (first to last article), drawn left to right. */
export default function Sparkline({ values, color = '#3987e5', w = 84, h = 20 }) {
  const pts = sparkPoints(values, w, h)
  if (!pts) return <span style={{ width: w, display: 'inline-block' }} />
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} role="img" aria-label="articles over time" data-testid="evg-spark">
      <polyline points={pts} fill="none" stroke={color} strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  )
}
