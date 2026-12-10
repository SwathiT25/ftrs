import { Link } from '../../nav'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { Card, EmptyState, ErrorState, Loading } from '../../components/Primitives'
import { DaySummary } from '../../components/trusted/DaySummary'
import { RunLog } from '../../components/trusted/RunLog'
import { todayIST } from '../../components/RelativeTime'
import { dayTitle } from '../../dates'

/** Today only: today's runs, graphs and log lines. Other days are in Runs by day. */
export default function TodayTab() {
  const today = todayIST()
  const day = useApi(() => api.websiteScraperDay(today), [today], { pollMs: 30000 })
  if (day.loading && !day.data) return <Loading />
  if (day.error && !day.data) return <ErrorState message={day.error.message} />
  const d = day.data
  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-baseline gap-3 flex-wrap">
        <h2 className="text-[18px] font-semibold">Today · {dayTitle(today)}</h2>
        <span className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>refreshes every 30 seconds</span>
        <Link to={`/website-scraper/runs?date=${today}`} className="text-[13px] ml-auto" style={{ color: 'var(--accent)' }}>Other days →</Link>
      </div>

      {d.runs.length === 0
        ? <EmptyState title="No run has started today yet" message={d.totals.typical_runs ? `The scraper normally runs ${d.totals.typical_runs} times a day.` : 'Nothing has been recorded for today.'} />
        : <DaySummary day={d} />}

      <Card>
        <h2 className="text-[16px] font-semibold mb-1">Today’s log</h2>
        <p className="text-[12.5px] mb-3" style={{ color: 'var(--text-secondary)' }}>Log lines written today by every run, newest first.</p>
        <RunLog date={today} />
      </Card>
    </div>
  )
}
