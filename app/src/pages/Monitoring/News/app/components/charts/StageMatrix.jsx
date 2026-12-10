import { ChartCard, Legend, NoData, OUTCOME, dayLabel } from './common'

/** Stages (rows) x hourly runs (columns). Shows exactly which stage breaks and since when. */
export function StageMatrix({ matrix }) {
  const runs = matrix?.runs || []
  const stages = matrix?.stages || []
  return (
    <ChartCard title="Where does each hourly run break?" subtitle={`One column per hourly run (last ${runs.length}, oldest on the left); one row per stage. A red row with green rows above it means the problem is that stage, not the ones before it.`}>
      {runs.length === 0 ? <NoData /> : (
        <div>
          {stages.map((st) => (
            <div key={st.key} className="grid items-center gap-[2px] mb-[3px]" style={{ gridTemplateColumns: `130px repeat(${runs.length}, minmax(0, 1fr))` }}>
              <div className="text-[12px] truncate" title={st.label}>{st.label}</div>
              {st.cells.map((c, i) => (
                <div key={i} className="h-[18px] rounded-[2px]" title={`${st.label} · ${dayLabel(runs[i].started_at)} · ${c ? (OUTCOME[c]?.label || c) : 'did not run'}`}
                  style={{ background: c ? (OUTCOME[c]?.color || 'var(--border)') : 'transparent', border: c ? 'none' : '1px dashed var(--border)' }} />
              ))}
            </div>
          ))}
          <div className="flex justify-between pl-[130px] mt-1 text-[10px] font-mono-data" style={{ color: 'var(--text-muted)' }}>
            <span>{dayLabel(runs[0].started_at)}</span><span>{dayLabel(runs[runs.length - 1].started_at)}</span>
          </div>
        </div>
      )}
      <Legend items={[['Succeeded', OUTCOME.SUCCEEDED.color], ['Failed', OUTCOME.FAILED.color], ['Did not run (dashed)', 'var(--border)']]} />
    </ChartCard>
  )
}
