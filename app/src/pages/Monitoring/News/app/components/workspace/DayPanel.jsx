import { Link } from '../../nav'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Card, MetricTile } from '../Primitives'
import { StackBar } from '../StackBar'
import { ResultChip } from '../new/Chips'
import { AXIS, GRID, TOOLTIP } from '../charts/common'
import { formatISTTime } from '../RelativeTime'
import { duration } from '../../plain'

const nf = (v) => Number(v || 0).toLocaleString()
const hour = (h) => `${h % 12 || 12}${h < 12 ? 'am' : 'pm'}`
const ACCENT = { critical: 'var(--status-critical)', warning: 'var(--status-warning)' }

/**
 * One calendar day of GDELT or SATP, drawn the same way as the Trusted Source day: tiles, how things went, when items arrived,
 * the runs, and what went wrong. The backend describes the day (tiles, progress, chart, problems), so this draws any source.
 */
export function DayPanel({ day, runLink }) {
  const hours = day.chart.hours.map((n, h) => ({ h, label: hour(h), count: n }))
  const p = day.progress
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-3 grid-cols-2 xl:grid-cols-4">
        {day.tiles.map((t) => <MetricTile key={t.label} label={t.label} value={t.value} sub={t.sub} accent={ACCENT[t.accent]} />)}
      </div>

      <Card>
        <h3 className="text-[14px] font-semibold mb-1">{p.title}</h3>
        <p className="text-[12.5px] mb-3" style={{ color: 'var(--text-secondary)' }}>{p.subtitle}</p>
        {p.kind === 'bar' && <StackBar data={p.bar} hide={p.bar.unit === 'URLs' ? ['failed'] : []} />}
        {p.kind === 'pipelines' && (
          <div className="flex flex-col">
            {p.rows.map((r, i) => (
              <div key={r.key} className="flex items-center gap-3 py-2 text-[13px]" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
                <span className="w-[170px] shrink-0 font-medium">{r.label}</span>
                <ResultChip result={r.result} size="sm" />
                <span className="ml-auto text-[12px] font-mono-data" style={{ color: 'var(--text-secondary)' }}>
                  {nf(r.items)} new{r.warnings ? ` · ${r.warnings} warning${r.warnings > 1 ? 's' : ''}` : ''}{r.errors ? ` · ${r.errors} error${r.errors > 1 ? 's' : ''}` : ''}
                </span>
              </div>
            ))}
            {p.rows.length === 0 && <div className="text-[13px]" style={{ color: 'var(--text-muted)' }}>No pipeline ran on this day.</div>}
          </div>
        )}
      </Card>

      <Card>
        <h3 className="text-[14px] font-semibold mb-1">{day.chart.title}</h3>
        <p className="text-[12.5px] mb-2" style={{ color: 'var(--text-secondary)' }}>{day.chart.subtitle}</p>
        <ResponsiveContainer width="100%" height={140}>
          <BarChart data={hours} margin={{ left: 0, right: 4 }}>
            <CartesianGrid stroke={GRID} vertical={false} /><XAxis dataKey="label" tick={AXIS} interval={2} /><YAxis tick={AXIS} width={44} />
            <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} formatter={(v) => [Number(v).toLocaleString(), day.chart.unit]} />
            <Bar dataKey="count" fill="var(--accent)" radius={[2, 2, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      </Card>

      <Card>
        <h3 className="text-[14px] font-semibold mb-2">Runs that day</h3>
        <div className="flex flex-col max-h-[420px] overflow-y-auto">
          {day.runs.map((r, i) => (
            <Link key={r.id} to={runLink(r.id)} className="flex items-center gap-3 py-2 text-[13px] hover:brightness-125" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
              <span className="font-mono-data w-[72px] shrink-0">{formatISTTime(r.started_at)}</span>
              <ResultChip result={r.result} label={r.result_label} size="sm" />
              {r.raw?.processed_late && (
                <span className="text-[11px] px-1.5 py-0.5 rounded" style={{ color: 'var(--status-warning)', border: '1px solid var(--status-warning)' }}
                  title={`These hours were processed late${r.raw.ran_on ? `, on ${r.raw.ran_on}` : ''} (catch-up / back-fill)`}>processed late</span>
              )}
              {day.source === 'satp' && <span className="text-[12.5px]">{r.pipeline_label}</span>}
              <span className="text-[12px] ml-auto font-mono-data" style={{ color: 'var(--text-secondary)' }}>{duration(r.duration_seconds)}</span>
            </Link>
          ))}
        </div>
      </Card>

      {day.problems.items.length > 0 && (
        <Card>
          <h3 className="text-[14px] font-semibold mb-1">{day.problems.title}</h3>
          <p className="text-[12.5px] mb-2" style={{ color: 'var(--text-secondary)' }}>{day.problems.subtitle}</p>
          <div className="flex flex-col max-h-[260px] overflow-y-auto">
            {day.problems.items.map((it, i) => (
              <div key={i} className="py-1.5 text-[12.5px] flex gap-3" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
                <span className="w-[200px] shrink-0 truncate font-medium">{it.name}</span><span style={{ color: 'var(--text-secondary)' }}>{it.text}</span>
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  )
}
