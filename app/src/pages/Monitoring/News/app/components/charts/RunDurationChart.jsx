import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { AXIS, GRID, TOOLTIP, ChartCard, Legend, NoData, OUTCOME, dayLabel } from './common'

/** How long each crawl ran, against the 6-hour schedule. A bar touching the line was cut off by the next run. */
export function RunDurationChart({ runs, cadenceSeconds = 21600 }) {
  const data = (runs || []).filter((r) => r.duration_seconds != null).map((r) => ({ ...r, label: dayLabel(r.started_at), hours: +(r.duration_seconds / 3600).toFixed(2) }))
  return (
    <ChartCard title="Run duration vs schedule" subtitle="Crawls start every 6 hours. A run that reaches the dashed line used the whole window, so it ended because the next one was due.">
      {data.length === 0 ? <NoData /> : (
        <ResponsiveContainer width="100%" height={220}>
          <BarChart data={data} margin={{ left: -10, right: 8 }}>
            <CartesianGrid stroke={GRID} vertical={false} />
            <XAxis dataKey="label" tick={AXIS} interval="preserveStartEnd" minTickGap={32} />
            <YAxis tick={AXIS} width={40} unit=" h" />
            <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} formatter={(v, n, p) => [`${v} h`, OUTCOME[p.payload.status]?.label || p.payload.status]} />
            <ReferenceLine y={cadenceSeconds / 3600} stroke="var(--status-warning)" strokeDasharray="4 4" label={{ value: '6 h schedule', fill: 'var(--status-warning)', fontSize: 11, position: 'insideTopRight' }} />
            <Bar dataKey="hours" name="Duration" radius={[3, 3, 0, 0]}>
              {data.map((d) => <Cell key={d.run_id} fill={(OUTCOME[d.status] || OUTCOME.PARTIAL).color} />)}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      )}
      <Legend items={['SUCCESS', 'PARTIAL', 'INTERRUPTED', 'STALLED', 'FAILED', 'RUNNING'].map((k) => [OUTCOME[k].label, OUTCOME[k].color])} />
    </ChartCard>
  )
}
