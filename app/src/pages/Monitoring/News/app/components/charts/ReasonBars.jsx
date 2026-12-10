import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { AXIS, GRID, TOOLTIP, ChartCard, NoData } from './common'

/** Why websites failed or came back empty (count of website results over the last 10 runs). */
export function ReasonBars({ reasons }) {
  const data = (reasons || []).map((r) => ({ ...r, name: r.reason }))
  return (
    <ChartCard title="Why websites failed or were empty" subtitle="Reason recorded by the scraper for each non-successful website result, last 10 runs.">
      {data.length === 0 ? <NoData /> : (
        <ResponsiveContainer width="100%" height={Math.max(160, data.length * 38)}>
          <BarChart data={data} layout="vertical" margin={{ left: 10, right: 24 }}>
            <CartesianGrid stroke={GRID} horizontal={false} />
            <XAxis type="number" tick={AXIS} />
            <YAxis type="category" dataKey="name" tick={AXIS} width={170} />
            <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} />
            <Bar dataKey="count" name="Websites" radius={[0, 3, 3, 0]} label={{ position: 'right', fill: 'var(--text-secondary)', fontSize: 11 }}>
              {data.map((d, i) => <Cell key={i} fill={d.outcome === 'FAILED' ? 'var(--status-critical)' : 'var(--status-empty)'} />)}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      )}
    </ChartCard>
  )
}
