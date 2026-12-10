import { useSearchParams } from 'react-router-dom'
import { Link } from '../../nav'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { Card, EmptyState, ErrorState, Loading } from '../../components/Primitives'
import { MonthCalendar } from '../../components/trusted/MonthCalendar'
import { RunLog } from '../../components/trusted/RunLog'
import { DayPanel } from '../../components/workspace/DayPanel'
import { istDateKey, todayIST } from '../../components/RelativeTime'
import { dayTitle, monthOf } from '../../dates'
import { useSourceKey } from '../../useSourceKey'
import { RunTrackerView } from '../new/RunTracker'
import { useParams } from 'react-router-dom'

const plural = (n, word) => `${Number(n).toLocaleString()} ${word}${n === 1 ? '' : 's'}`

function summaryLine(t, itemWord) {
  const bits = [plural(t.runs, 'run')]
  if (t.complete) bits.push(`${t.complete} complete`)
  if (t.with_issues) bits.push(`${t.with_issues} with issues`)
  if (t.stopped) bits.push(`${t.stopped} stopped early`)
  if (t.failed) bits.push(`${t.failed} failed`)
  if (t.running) bits.push(`${t.running} running`)
  return `${bits.join(' · ')} · ${itemWord === 'article scraped' ? `${Number(t.new_articles).toLocaleString()} article${t.new_articles === 1 ? '' : 's'} scraped` : plural(t.new_articles, itemWord)}`
}

const itemWord = (sourceKey) => (sourceKey === 'gdelt' ? 'article scraped' : 'new item')
const runPath = (sourceKey) => (id) => `/${sourceKey}/runs/${id}`

/** Today only: today's runs, graphs and log lines. Other days are in Runs by day. */
export function WorkspaceToday() {
  const sourceKey = useSourceKey()
  const today = todayIST()
  const day = useApi(() => api.workspaceDay(sourceKey, today), [sourceKey, today], { pollMs: 30000 })
  if (day.loading && !day.data) return <Loading />
  if (day.error && !day.data) return <ErrorState message={day.error.message} />
  const d = day.data
  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-baseline gap-3 flex-wrap">
        <h2 className="text-[18px] font-semibold">Today · {dayTitle(today)}</h2>
        <span className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>refreshes every 30 seconds</span>
        <Link to={`/${sourceKey}/runs?date=${today}`} className="text-[13px] ml-auto" style={{ color: 'var(--accent)' }}>Other days →</Link>
      </div>
      {d.runs.length === 0
        ? <EmptyState title="No run has started today yet" message={d.totals.typical_runs ? `Normally ${d.totals.typical_runs} runs a day.` : 'Nothing has been recorded for today.'} />
        : <DayPanel day={d} runLink={runPath(sourceKey)} />}
      <Card>
        <h2 className="text-[16px] font-semibold mb-1">{sourceKey === 'gdelt' ? 'Today’s activity' : 'Today’s log'}</h2>
        <p className="text-[12.5px] mb-3" style={{ color: 'var(--text-secondary)' }}>{sourceKey === 'gdelt' ? 'What each stage of today’s runs did, newest first.' : 'Log lines written today by every pipeline, newest first.'}</p>
        <RunLog date={today} source={sourceKey} runLink={runPath(sourceKey)} />
      </Card>
    </div>
  )
}

/** A month calendar and, for the day clicked, only that day's progress. */
export function WorkspaceRuns() {
  const sourceKey = useSourceKey()
  const [params, setParams] = useSearchParams()
  const today = todayIST()
  const raw = params.get('date')
  const date = /^\d{4}-\d{2}-\d{2}$/.test(raw || '') ? raw : today
  const month = monthOf(date)
  const select = (key) => setParams({ date: key })
  const goMonth = (m) => setParams({ date: m === monthOf(today) ? today : `${m}-01` })
  const cal = useApi(() => api.workspaceMonth(sourceKey, month), [sourceKey, month], { pollMs: 60000 })
  const day = useApi(() => api.workspaceDay(sourceKey, date), [sourceKey, date], { pollMs: date === today ? 30000 : 0 })
  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,430px)_minmax(0,1fr)] items-start">
      <Card>
        {cal.error && !cal.data && <ErrorState message={cal.error.message} />}
        {!cal.data && !cal.error && <Loading />}
        {cal.data && <MonthCalendar month={month} days={cal.data.days} selected={date} today={today} onSelectDay={select} onMonth={goMonth} />}
      </Card>
      <div className="min-w-0">
        <div className="flex items-baseline gap-3 flex-wrap mb-1">
          <h2 className="text-[18px] font-semibold">{dayTitle(date)}{date === today ? ' (today)' : ''}</h2>
          {sourceKey === 'gdelt' && <Link to={`/gdelt/content?range=custom&from=${date}&to=${date}`} className="text-[13px]" style={{ color: 'var(--accent)' }}>See the articles scraped this day →</Link>}
          {sourceKey === 'satp' && <Link to={`/satp/content?range=custom&from=${date}&to=${date}`} className="text-[13px]" style={{ color: 'var(--accent)' }}>See what was saved this day →</Link>}
        </div>
        {day.loading && !day.data && <Loading />}
        {day.error && !day.data && <ErrorState message={day.error.message} />}
        {day.data && (day.data.runs.length === 0
          ? <EmptyState title={day.data.has_run_log ? 'No run started on this day' : 'Run details are not kept for this day'} message={day.data.has_run_log ? 'Nothing ran on this day.' : `Runs are recorded from ${dayTitle(istDateKey(day.data.run_log_from))}.`} />
          : (
            <>
              <div className="text-[13px] mb-4" style={{ color: 'var(--text-secondary)' }}>{summaryLine(day.data.totals, itemWord(sourceKey))}</div>
              <DayPanel day={day.data} runLink={runPath(sourceKey)} />
            </>
          ))}
      </div>
    </div>
  )
}

export function WorkspaceRunDetail() {
  const sourceKey = useSourceKey()
  const { runId } = useParams()
  return (
    <RunTrackerView source={sourceKey} runId={runId}
      backTo={(run) => ({ to: `/${sourceKey}/runs?date=${istDateKey(run.started_at)}`, label: `← Runs on ${dayTitle(istDateKey(run.started_at))}` })}
      runLink={(_s, id) => `/${sourceKey}/runs/${id}`} />
  )
}
