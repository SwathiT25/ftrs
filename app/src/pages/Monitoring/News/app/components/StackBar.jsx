/**
 * One bar that answers "how did this run go?": succeeded / no-new-content (or skipped) / failed /
 * in progress / remaining. Colour, label and number are all shown, so it never relies on colour alone.
 */
const SEGMENTS = [
  { key: 'success', label: 'Succeeded', color: 'var(--status-healthy)' },
  { key: 'empty', label: 'No new content', color: 'var(--status-empty)' },
  { key: 'failed', label: 'Failed', color: 'var(--status-critical)' },
  { key: 'in_progress', label: 'In progress', color: 'var(--status-running)' },
  { key: 'remaining', label: 'Remaining', color: 'var(--status-remaining)', hollow: true },
]

/** hide: segment keys to leave out entirely (bar, legend and total), e.g. ['failed']. */
export function StackBar({ data, height = 10, compact = false, hide = [] }) {
  if (!data) return null
  const emptyLabel = data.empty_label || 'No new content'
  // data.labels can rename any segment, e.g. { success: 'Got articles', remaining: 'Not reached' }
  const segs = SEGMENTS.filter((s) => !hide.includes(s.key)).map((s) => ({ ...s, label: data.labels?.[s.key] || (s.key === 'empty' ? emptyLabel : s.label), value: Number(data[s.key]) || 0 }))
  const sum = segs.reduce((a, s) => a + s.value, 0)
  const total = hide.length ? sum : Math.max(Number(data.total) || 0, sum)
  if (!total) return null
  const unit = data.unit || 'items'
  const summary = segs.filter((s) => s.value > 0).map((s) => `${s.label} ${s.value.toLocaleString()}`).join(', ')
  return (
    <div>
      <div role="img" aria-label={`${summary} of ${total.toLocaleString()} ${unit}`} className="flex w-full overflow-hidden rounded-[4px]"
           style={{ height, background: 'var(--border-soft)' }}>
        {segs.filter((s) => s.value > 0).map((s) => (
          <div key={s.key} title={`${s.label}: ${s.value.toLocaleString()} ${unit}`}
               style={{ width: `${(s.value / total) * 100}%`, background: s.hollow ? 'repeating-linear-gradient(45deg, var(--border) 0 3px, transparent 3px 6px)' : s.color, minWidth: 2 }} />
        ))}
      </div>
      {!compact && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 mt-2 text-[12px]">
          {segs.map((s) => (
            <span key={s.key} className="inline-flex items-center gap-1.5" style={{ color: s.value ? 'var(--text-secondary)' : 'var(--text-muted)' }}>
              <span className="inline-block rounded-[2px]" style={{ width: 9, height: 9, background: s.hollow ? 'transparent' : s.color, border: s.hollow ? `1px dashed ${s.color}` : 'none' }} />
              {s.label} <strong className="font-mono-data" style={{ color: s.value ? 'var(--text-primary)' : 'var(--text-muted)' }}>{s.value.toLocaleString()}</strong>
            </span>
          ))}
          <span style={{ color: 'var(--text-muted)' }}>of {total.toLocaleString()} {unit}</span>
        </div>
      )}
    </div>
  )
}
