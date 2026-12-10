import { api } from '../../api'
import { useApi } from '../../useApi'
import { ChartCard, Legend, NoData, OUTCOME } from './common'
import { Loading } from '../Primitives'

/** Waterfall of one crawl: one bar per website from its start to its finish. The 600 s line shows the per-site limit. */
export function RunGantt({ runId, budgetSeconds = 600 }) {
  const { data, loading, error } = useApi(() => api.websiteScraperRunSites(runId), [runId])
  if (loading) return <Loading />
  if (error) return <NoData>Timeline unavailable: {error.message}</NoData>
  const sites = (data.sites || []).filter((s) => s.started_at && s.finished_at)
  if (!sites.length) return <NoData>No website timings recorded for this run.</NoData>
  const t0 = Math.min(...sites.map((s) => +new Date(s.started_at)))
  const t1 = Math.max(...sites.map((s) => +new Date(s.finished_at)))
  const span = Math.max(t1 - t0, 1)
  const ordered = [...sites].sort((a, b) => +new Date(a.started_at) - +new Date(b.started_at))
  const H = 5, GAP = 1
  const hours = span / 3600000
  const ticks = Array.from({ length: Math.min(Math.floor(hours) + 1, 8) }, (_, i) => i * (hours > 7 ? 1 : hours > 3 ? 0.5 : 0.25))
  return (
    <ChartCard title="Run timeline (one bar per website)" subtitle={`Time runs left to right over ${hours.toFixed(1)} h. Long red bars are websites that ran into the ${budgetSeconds} s limit; stacks of them show where the run lost time.`}>
      <div className="relative rounded-lg overflow-hidden" style={{ background: 'var(--bg-elevated)', height: ordered.length * (H + GAP) + 24, border: '1px solid var(--border-soft)' }}>
        {ticks.map((h) => <div key={h} className="absolute top-0 bottom-0 text-[10px] font-mono-data pl-1" style={{ left: `${(h / hours) * 100}%`, borderLeft: '1px solid var(--border-soft)', color: 'var(--text-muted)' }}>+{h}h</div>)}
        {ordered.map((s, i) => {
          const left = ((+new Date(s.started_at) - t0) / span) * 100
          const width = Math.max(((+new Date(s.finished_at) - +new Date(s.started_at)) / span) * 100, 0.25)
          return <div key={s.site} title={`${s.site} · ${OUTCOME[s.status]?.label || s.status} · ${Math.round(s.seconds)} s${s.reason ? ' · ' + s.reason : ''}`}
            className="absolute rounded-[1px]" style={{ left: `${left}%`, width: `${width}%`, top: 20 + i * (H + GAP), height: H, background: (OUTCOME[s.status] || OUTCOME.PARTIAL).color }} />
        })}
      </div>
      <Legend items={[['Succeeded', OUTCOME.SUCCESS.color], ['No new content', OUTCOME.EMPTY.color], ['Failed', OUTCOME.FAILED.color]]} />
    </ChartCard>
  )
}
