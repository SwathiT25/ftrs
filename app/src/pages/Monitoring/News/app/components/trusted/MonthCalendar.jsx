import { ChevronLeft, ChevronRight } from 'lucide-react'
import { RESULT } from '../../plain'
import { addMonths, firstWeekdayOffset, monthTitle } from '../../dates'

const WEEK = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const nav = { background: 'var(--surface)', border: '1px solid var(--border-soft)', color: 'var(--text-primary)' }
const compact = (n) => (n >= 10000 ? `${(n / 1000).toFixed(0)}k` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n))

/**
 * One month, one square per day. The colour bar is the worst run result of that day; the numbers are runs and
 * new articles. Days before the run log starts show articles only. Click a day to open it.
 */
export function MonthCalendar({ month, days, selected, today, onSelectDay, onMonth }) {
  const byDate = Object.fromEntries((days || []).map((d) => [d.date, d]))
  const blanks = firstWeekdayOffset(month)
  const keys = (days || []).map((d) => d.date)
  return (
    <div>
      <div className="flex items-center gap-2 mb-3">
        <button type="button" onClick={() => onMonth(addMonths(month, -1))} aria-label="Previous month" className="p-2 rounded-lg" style={nav}><ChevronLeft size={16} /></button>
        <div className="text-[15px] font-semibold w-[150px] text-center" aria-live="polite">{monthTitle(month)}</div>
        <button type="button" onClick={() => onMonth(addMonths(month, 1))} aria-label="Next month" className="p-2 rounded-lg" style={nav}><ChevronRight size={16} /></button>
        <button type="button" onClick={() => onSelectDay(today)} className="ml-2 px-3 py-1.5 rounded-lg text-[12.5px] font-medium" style={nav}>Today</button>
      </div>
      <div className="grid grid-cols-7 gap-1.5" role="grid" aria-label={monthTitle(month)}>
        {WEEK.map((w) => <div key={w} className="text-[11px] text-center pb-0.5" style={{ color: 'var(--text-muted)' }} role="columnheader">{w}</div>)}
        {Array.from({ length: blanks }).map((_, i) => <div key={`b${i}`} />)}
        {keys.map((key) => {
          const d = byDate[key]
          const meta = d.worst_result ? RESULT[d.worst_result] : null
          const future = key > today
          const isSel = key === selected
          const label = `${key}: ${future ? 'in the future' : d.runs ? `${d.runs} runs, worst result ${meta?.label}` : d.has_run_log ? 'no runs' : 'run details not kept'}${future ? '' : `, ${d.new_articles} new articles`}`
          return (
            <button key={key} type="button" role="gridcell" disabled={future} onClick={() => onSelectDay(key)} aria-label={label} aria-selected={isSel} title={label}
              className="rounded-lg p-1.5 text-left min-h-[64px] flex flex-col justify-between disabled:opacity-30 hover:brightness-110"
              style={{ background: isSel ? 'var(--accent-soft)' : 'var(--surface)', border: `1px solid ${isSel ? 'var(--accent)' : 'var(--border-soft)'}` }}>
              <div className="flex items-center justify-between">
                <span className="text-[12px] font-medium" style={{ color: key === today ? 'var(--accent)' : 'var(--text-secondary)' }}>{Number(key.slice(8))}</span>
                {d.runs > 0 && <span className="text-[10.5px] font-mono-data px-1 rounded" style={{ color: 'var(--text-secondary)', background: 'var(--border-soft)' }} aria-hidden>{d.runs}</span>}
              </div>
              {!future && (
                <div>
                  <div className="text-[11px] font-mono-data" style={{ color: d.new_articles ? 'var(--text-secondary)' : 'var(--text-muted)' }}>{compact(d.new_articles)} new</div>
                  <div className="h-[4px] rounded-full mt-1" style={{ background: meta ? meta.color : d.has_run_log ? 'var(--border)' : 'transparent', border: !meta && !d.has_run_log ? '1px dashed var(--border)' : 'none' }} />
                </div>
              )}
            </button>
          )
        })}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 mt-3 text-[12px]" style={{ color: 'var(--text-secondary)' }}>
        {Object.values(RESULT).map((m) => (
          <span key={m.label} className="inline-flex items-center gap-1.5"><span className="inline-block rounded-full" style={{ width: 14, height: 4, background: m.color }} />{m.label}</span>
        ))}
        <span className="inline-flex items-center gap-1.5"><span className="inline-block rounded-full" style={{ width: 14, height: 4, border: '1px dashed var(--border)' }} />Articles only (run details not kept)</span>
        <span className="inline-flex items-center gap-1.5"><span className="inline-block px-1 rounded text-[10.5px] font-mono-data" style={{ background: 'var(--border-soft)' }}>3</span>Number of runs that day</span>
      </div>
    </div>
  )
}
