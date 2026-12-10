/**
 * Stat-tile trend sparkline: a compact multi-point line in the muted ink,
 * with the most-recent point picked out in the accent color -- just enough
 * to show direction at a glance, not a full chart (no axis/gridlines).
 */
export default function Sparkline({ values, width = 120, height = 32 }) {
  if (!values || values.length < 2) return null

  const max = Math.max(...values, 1)
  const min = Math.min(...values, 0)
  const range = max - min || 1
  const stepX = width / (values.length - 1)

  const points = values.map((v, i) => {
    const x = i * stepX
    const y = height - ((v - min) / range) * (height - 4) - 2
    return [x, y]
  })

  const path = points.map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ')
  const [lastX, lastY] = points[points.length - 1]

  return (
    <svg className="aut-sparkline" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <path d={path} fill="none" stroke="var(--text-muted)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={lastX} cy={lastY} r="2.6" fill="var(--blue-electric)" stroke="var(--bg-panel)" strokeWidth="2" />
    </svg>
  )
}
