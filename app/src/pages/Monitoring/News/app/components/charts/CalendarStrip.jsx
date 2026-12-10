import { ChartCard, Legend, NoData, OUTCOME } from './common'

/** Day x scheduled slot grid for Trusted Source (4 crawls a day) — did every slot run, and how did it end? */
export function CalendarStrip({ runs }) {
  const slots = [0, 6, 12, 18]
  const days = {}
  for (const r of runs || []) {
    const d = new Date(r.started_at)
    const key = d.toISOString().slice(0, 10)
    const slot = slots.reduce((best, s) => (Math.abs(d.getUTCHours() + d.getUTCMinutes() / 60 - s) < Math.abs(d.getUTCHours() + d.getUTCMinutes() / 60 - best) ? s : best), 0)
    ;(days[key] ||= {})[slot] = r
  }
  const keys = Object.keys(days).sort()
  return (
    <ChartCard title="Scheduled crawls by day" subtitle="Columns are the four daily start times (UTC). An empty box means that slot never started a run.">
      {keys.length === 0 ? <NoData /> : (
        <div className="inline-block">
          <div className="flex gap-1 mb-1 pl-[72px]">{slots.map((s) => <div key={s} className="w-[54px] text-[11px] text-center font-mono-data" style={{ color: 'var(--text-muted)' }}>{String(s).padStart(2, '0')}:30</div>)}</div>
          {keys.map((k) => (
            <div key={k} className="flex items-center gap-1 mb-1">
              <div className="w-[68px] text-[12px] font-mono-data" style={{ color: 'var(--text-secondary)' }}>{k.slice(5)}</div>
              {slots.map((s) => {
                const r = days[k][s]
                const meta = r && (OUTCOME[r.status] || OUTCOME.PARTIAL)
                return <div key={s} className="w-[54px] h-[24px] rounded-[4px] text-[10px] flex items-center justify-center font-medium"
                  title={r ? `${meta.label} · ${r.sites_failed} failed of ${r.expected_sites || '?'} sites` : 'No run started'}
                  style={{ background: r ? meta.color : 'transparent', border: r ? 'none' : '1px dashed var(--border)', color: r ? 'var(--bg)' : 'var(--text-muted)' }}>{r ? meta.label.slice(0, 7) : ''}</div>
              })}
            </div>
          ))}
        </div>
      )}
      <Legend items={['SUCCESS', 'PARTIAL', 'INTERRUPTED', 'STALLED', 'FAILED', 'RUNNING'].map((k) => [OUTCOME[k].label, OUTCOME[k].color])} />
    </ChartCard>
  )
}
