import { Link } from '../../nav'
import { ChartCard, Legend, NoData, OUTCOME, dayLabel } from './common'

const CELL = { SUCCESS: OUTCOME.SUCCESS.color, EMPTY: OUTCOME.EMPTY.color, FAILED: OUTCOME.FAILED.color }

/** Websites (rows) x recent runs (columns). A row that is red all the way across is a chronic failure, not a one-off. */
export function SiteHeatmap({ heatmap, limit = 40 }) {
  const runs = heatmap?.runs || []
  const sites = (heatmap?.sites || []).slice(0, limit)
  return (
    <ChartCard title="Which websites keep failing?"
      subtitle={`Websites that failed at least once in the last ${runs.length} runs (${heatmap?.sites_with_failures ?? 0} of ${heatmap?.sites_total ?? 0}), worst first. Oldest run on the left.`}>
      {sites.length === 0 ? <NoData>No website failed in these runs.</NoData> : (
        <div className="overflow-x-auto">
          <div className="inline-block min-w-full">
            <div className="flex items-end gap-[3px] mb-1 pl-[190px]">
              {runs.map((r) => <div key={r.run_id} className="w-[18px] shrink-0 text-[9px] text-center font-mono-data" style={{ color: 'var(--text-muted)' }} title={dayLabel(r.started_at)}>{new Date(r.started_at).getDate()}</div>)}
              <div className="ml-3 text-[11px]" style={{ color: 'var(--text-muted)' }}>failed in</div>
            </div>
            {sites.map((s) => (
              <div key={s.site} className="flex items-center gap-[3px] mb-[3px]">
                <div className="w-[187px] shrink-0 truncate text-[12px] font-mono-data" title={s.site}>{s.site}</div>
                {s.cells.map((c, i) => (
                  <Link key={i} to={`/website-scraper/pipelines/ts-1`} title={`${s.site} · ${dayLabel(runs[i].started_at)} · ${c ? (OUTCOME[c]?.label || c) : 'not reached'}`}
                    className="w-[18px] h-[18px] shrink-0 rounded-[3px]"
                    style={{ background: c ? CELL[c] || 'var(--border)' : 'transparent', border: c ? 'none' : '1px dashed var(--border)' }} />
                ))}
                <div className="ml-3 text-[12px] font-mono-data" style={{ color: 'var(--status-critical)' }}>{s.failed}/{runs.length}</div>
              </div>
            ))}
          </div>
        </div>
      )}
      <Legend items={[['Succeeded', CELL.SUCCESS], ['No new content', CELL.EMPTY], ['Failed', CELL.FAILED], ['Not reached (dashed)', 'var(--border)']]} />
    </ChartCard>
  )
}
