import { Bar, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { AXIS, GRID, TOOLTIP, ChartCard, Legend, NoData, dayLabel } from './common'

const C = { done: 'var(--status-healthy)', failed: 'var(--status-critical)', skipped: 'var(--status-empty)', pending: 'var(--status-not-integrated)', rate: 'var(--text-primary)' }

/** URLs per hourly run: scraped / skipped / still pending, with the success rate on the right axis. */
export function GdeltOutcomesChart({ series }) {
  const data = (series || []).map((r) => ({ ...r, label: dayLabel(r.ts) }))
  return (
    <ChartCard title="URL outcomes per hourly run" subtitle="Bars are the URLs of each hourly run that were scraped, skipped or are still waiting; the line is the share of tried URLs scraped successfully.">
      {data.length === 0 ? <NoData /> : (
        <ResponsiveContainer width="100%" height={260}>
          <ComposedChart data={data} margin={{ left: -10, right: 4 }}>
            <CartesianGrid stroke={GRID} vertical={false} />
            <XAxis dataKey="label" tick={AXIS} interval="preserveStartEnd" minTickGap={32} />
            <YAxis yAxisId="n" tick={AXIS} width={44} />
            <YAxis yAxisId="p" orientation="right" tick={AXIS} width={40} unit="%" domain={[0, 100]} />
            <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} />
            <Bar yAxisId="n" dataKey="done" name="Scraped" stackId="a" fill={C.done} />
            <Bar yAxisId="n" dataKey="skipped" name="Skipped" stackId="a" fill={C.skipped} />
            <Bar yAxisId="n" dataKey="pending" name="No usable text" stackId="a" fill={C.pending} />
            <Line yAxisId="p" dataKey="success_rate" name="Success rate" stroke={C.rate} strokeWidth={2} dot={false} connectNulls />
          </ComposedChart>
        </ResponsiveContainer>
      )}
      <Legend items={[['Scraped', C.done], ['Skipped', C.skipped], ['No usable text', C.pending], ['Success rate (right axis)', C.rate]]} />
    </ChartCard>
  )
}
