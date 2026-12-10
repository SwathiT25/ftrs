import { useSearchParams } from 'react-router-dom'
import { Link } from '../../nav'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { Card, EmptyState, ErrorState, Loading } from '../../components/Primitives'
import { MonthCalendar } from '../../components/trusted/MonthCalendar'
import { DaySummary } from '../../components/trusted/DaySummary'
import { istDateKey, todayIST } from '../../components/RelativeTime'
import { dayTitle, monthOf } from '../../dates'

const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`

function summaryLine(t) {
  const bits = [plural(t.runs, 'run')]
  if (t.complete) bits.push(`${t.complete} complete`)
  if (t.with_issues) bits.push(`${t.with_issues} with issues`)
  if (t.stopped) bits.push(`${t.stopped} stopped early`)
  if (t.failed) bits.push(`${t.failed} failed`)
  if (t.running) bits.push(`${t.running} running`)
  return `${bits.join(' · ')} · ${plural(t.new_articles, 'new article')}${t.websites_failed ? ` · ${plural(t.websites_failed, 'website')} failed` : ''}`
}

export default function RunsTab() {
  const [params, setParams] = useSearchParams()
  const today = todayIST()
  const raw = params.get('date')
  const date = /^\d{4}-\d{2}-\d{2}$/.test(raw || '') ? raw : today
  const month = monthOf(date)
  const select = (key) => setParams({ date: key })
  const goMonth = (m) => setParams({ date: m === monthOf(today) ? today : `${m}-01` })

  const cal = useApi(() => api.websiteScraperMonth(month), [month], { pollMs: 60000 })
  const day = useApi(() => api.websiteScraperDay(date), [date], { pollMs: date === today ? 30000 : 0 })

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
          <Link to={`/website-scraper/content?range=custom&from=${date}&to=${date}`} className="text-[13px]" style={{ color: 'var(--accent)' }}>See the articles saved this day →</Link>
        </div>
        {day.loading && !day.data && <Loading />}
        {day.error && !day.data && <ErrorState message={day.error.message} />}
        {day.data && (
          <>
            {day.data.runs.length > 0 && <div className="text-[13px] mb-4" style={{ color: 'var(--text-secondary)' }}>{summaryLine(day.data.totals)}</div>}
            {day.data.runs.length > 0 && <DaySummary day={day.data} />}
            {day.data.runs.length === 0 && (
              <EmptyState
                title={day.data.has_run_log ? 'No run started on this day' : 'Run details are not kept for this day'}
                message={day.data.has_run_log
                  ? `${plural(day.data.totals.new_articles, 'new article')} saved. ${day.data.totals.typical_runs ? `The scraper normally runs ${day.data.totals.typical_runs} times a day.` : ''}`
                  : `The scraper’s run log starts on ${dayTitle(istDateKey(day.data.run_log_from))}. ${plural(day.data.totals.new_articles, 'new article')} were saved on this day.`} />
            )}
          </>
        )}
      </div>
    </div>
  )
}
