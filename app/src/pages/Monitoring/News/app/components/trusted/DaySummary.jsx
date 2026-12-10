import { Link } from '../../nav'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Card, MetricTile } from '../Primitives'
import { StackBar } from '../StackBar'
import { ResultChip } from '../new/Chips'
import { WEBSITE_LABELS } from './RunRow'
import { AXIS, GRID, TOOLTIP } from '../charts/common'
import { formatISTTime } from '../RelativeTime'
import { duration } from '../../plain'

const nf = (v) => Number(v || 0).toLocaleString()
const hour = (h) => `${h % 12 || 12}${h < 12 ? 'am' : 'pm'}`

/** One calendar day, summarised: which websites were covered, what they gave, when the articles came in, and the runs as a short timeline. */
export function DaySummary({ day }) {
  const t = day.totals
  const s = day.sites
  const bar = { unit: 'websites', labels: WEBSITE_LABELS, success: s.success, empty: s.empty, failed: s.failed, remaining: s.not_reached, total: s.expected }
  const hours = day.hourly_new_articles.map((n, h) => ({ h, label: hour(h), count: n }))
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-3 grid-cols-2 xl:grid-cols-4">
        <MetricTile label="Runs" value={nf(t.runs)} sub={t.running ? `${t.running} running now` : t.typical_runs ? `${t.failed ? `${t.failed} failed · ` : ''}usually ${t.typical_runs} a day` : 'all finished'} />
        <MetricTile label="Websites covered" value={`${nf(s.covered)} of ${nf(s.expected)}`} sub="by the newest result of each" />
        <MetricTile label="New articles" value={nf(t.new_articles)} sub={t.typical_new_articles ? `a normal day is about ${nf(t.typical_new_articles)}` : 'saved for the first time'} />
        <MetricTile label="Websites failed" value={nf(s.failed)} sub="still failed at the end of the day" accent={s.failed ? 'var(--status-critical)' : undefined} />
      </div>

      {day.missed_slots?.length > 0 && (
        <Card>
          <h3 className="text-[14px] font-semibold mb-1">Missed schedule slots</h3>
          <p className="text-[12.5px] mb-2" style={{ color: 'var(--text-secondary)' }}>The scheduler skipped these runs (it was offline or still busy), so no run exists for them.</p>
          <div className="flex flex-col">
            {day.missed_slots.map((m, i) => (
              <div key={i} className="py-1.5 text-[12.5px] flex gap-3" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
                <span className="w-[200px] shrink-0 font-mono-data">{formatISTTime(m.slot)}</span>
                <span style={{ color: 'var(--text-secondary)' }}>{m.reason === 'offline_overdue' ? 'missed while offline' : 'skipped, the next slot was already due'}</span>
              </div>
            ))}
          </div>
        </Card>
      )}

      <Card>
        <h3 className="text-[14px] font-semibold mb-1">How the websites went</h3>
        <p className="text-[12.5px] mb-3" style={{ color: 'var(--text-secondary)' }}>Each website counts once, by its newest result that day. One that failed in the morning and worked later counts as worked.</p>
        <StackBar data={bar} />
      </Card>

      <Card>
        <h3 className="text-[14px] font-semibold mb-1">When the articles arrived</h3>
        <p className="text-[12.5px] mb-2" style={{ color: 'var(--text-secondary)' }}>New articles saved in each hour of the day (IST).</p>
        <ResponsiveContainer width="100%" height={140}>
          <BarChart data={hours} margin={{ left: 0, right: 4 }}>
            <CartesianGrid stroke={GRID} vertical={false} /><XAxis dataKey="label" tick={AXIS} interval={2} /><YAxis tick={AXIS} width={40} />
            <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} formatter={(v) => [Number(v).toLocaleString(), 'New articles']} />
            <Bar dataKey="count" fill="var(--accent)" radius={[2, 2, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      </Card>

      <Card>
        <h3 className="text-[14px] font-semibold mb-2">Runs that day</h3>
        <div className="flex flex-col">
          {day.runs.map((r, i) => (
            <Link key={r.run_id} to={`/website-scraper/runs/${r.run_id}`} className="flex items-center gap-3 py-2 text-[13px] hover:brightness-125" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
              <span className="font-mono-data w-[72px] shrink-0">{formatISTTime(r.started_at)}</span>
              <ResultChip result={r.result} size="sm" />
              <span className="text-[12px] ml-auto font-mono-data" style={{ color: 'var(--text-secondary)' }}>{nf(r.sites_total)} sites · {nf(r.new_articles)} new · {duration(r.duration_seconds)}</span>
            </Link>
          ))}
        </div>
      </Card>

      {s.failing.length > 0 && (
        <Card>
          <h3 className="text-[14px] font-semibold mb-2">Websites still failing at the end of the day ({nf(s.failed)})</h3>
          <div className="flex flex-col max-h-[260px] overflow-y-auto">
            {s.failing.map((f, i) => (
              <Link key={f.site} to={`/website-scraper/sources?q=${encodeURIComponent(f.site)}`} className="py-1.5 text-[12.5px] flex gap-3 hover:brightness-125" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }} title={f.reason || ''}>
                <span className="font-mono-data w-[220px] shrink-0 truncate">{f.site}</span>
                <span className="truncate" style={{ color: 'var(--text-secondary)' }}>{f.reason || 'Failed'}</span>
              </Link>
            ))}
          </div>
        </Card>
      )}
    </div>
  )
}
