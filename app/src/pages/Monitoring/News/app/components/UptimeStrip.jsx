import { statusMeta } from './Status'
import { formatDateTime } from './RelativeTime'

/**
 * A per-run heartbeat strip, the same visual pattern used by Statuspage,
 * UptimeRobot, and Datadog monitor lists — one bar per check, most recent
 * on the right, color-coded, hoverable for the exact run time.
 */
export function UptimeStrip({ bars, height = 22 }) {
  if (!bars || bars.length === 0) return null
  return (
    <div className="flex items-end gap-[2px]" style={{ height }}>
      {bars.map((bar, i) => {
        const meta = statusMeta(bar.status)
        const isNoData = bar.status === 'NO_DATA'
        return (
          <div
            key={i}
            title={isNoData ? 'No data' : `${meta.label} — ${formatDateTime(bar.ts)}`}
            className="flex-1 rounded-[2px] transition-opacity hover:opacity-70"
            style={{
              height: '100%',
              background: isNoData ? 'var(--border)' : meta.color,
              opacity: isNoData ? 0.4 : 1,
              minWidth: 2,
            }}
          />
        )
      })}
    </div>
  )
}

export function UptimeLabel({ percent }) {
  if (percent == null) return null
  const color = percent >= 95 ? 'var(--status-healthy)' : percent >= 80 ? 'var(--status-warning)' : 'var(--status-critical)'
  return (
    <span className="font-mono-data text-[12px] font-medium" style={{ color }}>
      {percent}% uptime
    </span>
  )
}
