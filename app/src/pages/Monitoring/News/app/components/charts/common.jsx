import { formatDateTime } from '../RelativeTime'

export const AXIS = { fontSize: 11, fill: 'var(--status-not-reporting)' }
export const GRID = 'var(--border-dim)'
export const TOOLTIP = { contentStyle: { background: 'var(--surface)', border: '1px solid var(--border)', fontSize: 12, borderRadius: 6, boxShadow: 'var(--card-shadow)' }, labelStyle: { color: 'var(--text-primary)' }, itemStyle: { color: 'var(--text-secondary)' } }

// one colour per outcome, always paired with a text label somewhere nearby
export const OUTCOME = {
  SUCCESS: { label: 'Succeeded', color: 'var(--status-healthy)' },
  SUCCEEDED: { label: 'Succeeded', color: 'var(--status-healthy)' },
  EMPTY: { label: 'No new content', color: 'var(--status-empty)' },
  FAILED: { label: 'Failed', color: 'var(--status-critical)' },
  PARTIAL: { label: 'Partial', color: 'var(--status-warning)' },
  RUNNING: { label: 'Running', color: 'var(--status-running)' },
  INTERRUPTED: { label: 'Interrupted', color: 'var(--status-interrupted)' },
  STALLED: { label: 'Stalled', color: 'var(--status-stalled)' },
}

export const dayLabel = (iso) => { const d = new Date(iso); return `${d.getDate()}/${d.getMonth() + 1} ${String(d.getHours()).padStart(2, '0')}:00` }
export const when = (iso) => (iso ? formatDateTime(iso) : '—')

export function ChartCard({ title, subtitle, children, right }) {
  return (
    <div className="rounded-2xl p-5" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', boxShadow: 'var(--shadow-card)' }}>
      <div className="flex items-start justify-between gap-3 mb-3">
        <div>
          <div className="text-[14px] font-semibold">{title}</div>
          {subtitle && <div className="text-[12px] mt-0.5 max-w-[640px]" style={{ color: 'var(--text-secondary)' }}>{subtitle}</div>}
        </div>
        {right}
      </div>
      {children}
    </div>
  )
}

export function Legend({ items }) {
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 mt-3 text-[12px]" style={{ color: 'var(--text-secondary)' }}>
      {items.map(([label, color]) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          <span className="inline-block rounded-[2px]" style={{ width: 9, height: 9, background: color }} />{label}
        </span>
      ))}
    </div>
  )
}

export function NoData({ children = 'No data in this period.' }) {
  return <div className="py-8 text-center text-[13px]" style={{ color: 'var(--text-muted)' }}>{children}</div>
}
