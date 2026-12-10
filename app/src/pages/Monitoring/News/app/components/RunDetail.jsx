import { formatDateTime } from './RelativeTime'

/** Full run detail panel (time, duration, stage where it stopped, timeline, reason for 0 new items). */
export function RunDetail({ detail }) {
  if (!detail) return null
  const fmt = (v) => {
    if (v === null || v === undefined || v === '') return '—'
    if (typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(v)) return formatDateTime(v)
    return String(v)
  }
  return (
    <div className="mt-2 pt-2" style={{ borderTop: '1px solid var(--border-soft)' }}>
      <div className="text-[12px] font-medium mb-1.5" style={{ color: 'var(--text-secondary)' }}>Run detail</div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-1">
        {(detail.rows || []).map(([k, v]) => (
          <div key={k} className="flex justify-between gap-3 text-[12px]">
            <span style={{ color: 'var(--text-muted)' }}>{k}</span>
            <span className="font-mono-data text-right break-words min-w-0">{fmt(v)}</span>
          </div>
        ))}
      </div>
      {detail.timeline?.length > 0 && (
        <div className="mt-2">
          <div className="text-[11.5px] mb-1" style={{ color: 'var(--text-muted)' }}>Stage timeline (exit code 0 = finished OK)</div>
          {detail.timeline.map((t) => (
            <div key={t.stage} className="text-[12px] font-mono-data">
              {t.stage}: <span style={{ color: t.result === 'OK' ? 'var(--status-healthy)' : 'var(--status-critical)' }}>{t.result}</span>
            </div>
          ))}
        </div>
      )}
      {detail.zero_reason && (
        <div className="text-[12.5px] mt-2" style={{ color: 'var(--text-secondary)' }}><strong>Why 0 new items:</strong> {detail.zero_reason}</div>
      )}
      {detail.why_partial && (
        <div className="text-[12.5px] mt-2" style={{ color: 'var(--text-secondary)' }}><strong>Why Partial:</strong> {detail.why_partial}</div>
      )}
      {detail.failure_breakdown && (
        <div className="text-[12px] mt-2 font-mono-data" style={{ color: 'var(--text-secondary)' }}>
          Failure breakdown: {Object.entries(detail.failure_breakdown).map(([k, v]) => `${k}: ${v}`).join(', ')}
        </div>
      )}
    </div>
  )
}
