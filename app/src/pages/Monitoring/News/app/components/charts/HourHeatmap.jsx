import { ChartCard, Legend, NoData, OUTCOME } from './common'

const RANK = { FAILED: 3, PARTIAL: 2, RUNNING: 1, SUCCESS: 0, SKIPPED_NO_WINDOW: -1 }

/** Day x hour grid of GDELT runs: when did the pipeline last run cleanly, and when did it start failing? */
export function HourHeatmap({ runs }) {
  const cells = {}
  for (const r of runs || []) {
    const d = new Date(r.ts)
    const key = d.toISOString().slice(0, 10), h = d.getUTCHours()
    const cur = (cells[key] ||= {})[h]
    if (!cur || (RANK[r.status] ?? 0) > (RANK[cur] ?? 0)) cells[key][h] = r.status
  }
  const days = Object.keys(cells).sort()
  return (
    <ChartCard title="Run health by day and hour (UTC)" subtitle="Each square is one hour; colour is the worst result of the runs in it. Empty (dashed) = no run in that hour.">
      {days.length === 0 ? <NoData /> : (
        <div className="overflow-x-auto">
          <div className="inline-block">
            <div className="flex gap-[2px] pl-[56px] mb-1">{Array.from({ length: 24 }, (_, h) => <div key={h} className="w-[16px] text-[9px] text-center font-mono-data" style={{ color: 'var(--text-muted)' }}>{h % 3 === 0 ? h : ''}</div>)}</div>
            {days.map((d) => (
              <div key={d} className="flex items-center gap-[2px] mb-[2px]">
                <div className="w-[52px] text-[11px] font-mono-data" style={{ color: 'var(--text-secondary)' }}>{d.slice(5)}</div>
                {Array.from({ length: 24 }, (_, h) => {
                  const st = cells[d][h]
                  const meta = st && (OUTCOME[st] || OUTCOME.PARTIAL)
                  return <div key={h} className="w-[16px] h-[16px] rounded-[3px]" title={`${d} ${String(h).padStart(2, '0')}:00 · ${meta ? meta.label : 'no run'}`}
                    style={{ background: meta ? meta.color : 'transparent', border: meta ? 'none' : '1px dashed var(--border-soft)' }} />
                })}
              </div>
            ))}
          </div>
        </div>
      )}
      <Legend items={['SUCCESS', 'PARTIAL', 'FAILED', 'RUNNING'].map((k) => [OUTCOME[k].label, OUTCOME[k].color])} />
    </ChartCard>
  )
}
