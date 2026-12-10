import { api } from '../../api'
import { useApi } from '../../useApi'
import { Loading } from '../Primitives'
import { RunOutcomesChart } from './RunOutcomesChart'
import { RunDurationChart } from './RunDurationChart'
import { SiteHeatmap } from './SiteHeatmap'
import { ReasonBars } from './ReasonBars'
import { CalendarStrip } from './CalendarStrip'
import { RunGantt } from './RunGantt'
import { GdeltOutcomesChart } from './GdeltOutcomesChart'
import { StageMatrix } from './StageMatrix'
import { SchedulerLag } from './SchedulerLag'
import { Funnel } from './Funnel'
import { FailureReasonsArea } from './FailureReasonsArea'
import { HourHeatmap } from './HourHeatmap'

function Note({ children }) {
  return <div className="rounded-xl p-4 text-[13px]" style={{ background: 'var(--surface)', border: '1px dashed var(--border)', color: 'var(--text-muted)' }}>{children}</div>
}

/** Charts for one source. `full` = every chart (Statistics page); otherwise the three most useful ones (Overview). */
export function SourceCharts({ sourceKey, full = false }) {
  const supported = sourceKey === 'gdelt' || sourceKey === 'website-scraper'
  const isGdelt = sourceKey === 'gdelt'
  const { data, loading, error } = useApi(() => (!supported ? Promise.resolve(null) : isGdelt ? api.gdeltAnalytics() : api.websiteScraperAnalytics()), [sourceKey], { pollMs: 60000 })
  if (!supported) return null
  if (loading && !data) return <Loading />
  if (error) return <Note>Charts are not available: {error.message}</Note>

  if (isGdelt) {
    return (
      <div className="grid gap-4 my-6 grid-cols-1 xl:grid-cols-2">
        <GdeltOutcomesChart series={data.series} />
        <StageMatrix matrix={data.stage_matrix} />
        <SchedulerLag history={data.scheduler} />
        {full ? (
          <>
            <Funnel funnel={data.funnel} />
            <HourHeatmap runs={data.runs_14d} />
          </>
        ) : <Funnel funnel={data.funnel} />}
      </div>
    )
  }
  const latestId = data.runs?.length ? data.runs[data.runs.length - 1].run_id : null
  return (
    <div className="grid gap-4 my-6 grid-cols-1 xl:grid-cols-2">
      <RunOutcomesChart runs={data.runs} compact={!full} />
      <RunDurationChart runs={data.runs} cadenceSeconds={data.cadence_seconds} />
      <div className="xl:col-span-2"><SiteHeatmap heatmap={data.heatmap} limit={full ? 60 : 20} /></div>
      {full && (
        <>
          <ReasonBars reasons={data.reasons} />
          <CalendarStrip runs={data.runs} />
          {latestId && <div className="xl:col-span-2"><RunGantt runId={latestId} budgetSeconds={data.site_budget_seconds} /></div>}
        </>
      )}
    </div>
  )
}
