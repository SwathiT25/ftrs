import { Bar, BarChart, CartesianGrid, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { AXIS, GRID, TOOLTIP, ChartCard, Legend, NoData, dayLabel } from './common'

const C = { success: 'var(--status-healthy)', empty: 'var(--status-empty)', failed: 'var(--status-critical)', in_progress: 'var(--accent)', remaining: 'var(--status-not-integrated)' }

/** Stacked bar per Trusted Source run: succeeded / no new content / failed / in progress / remaining. */
export function RunOutcomesChart({ runs, compact = false }) {
  const data = (runs || []).map((r) => ({
    ...r, label: dayLabel(r.started_at),
    success: r.sites_success || 0, empty: r.sites_empty || 0, failed: r.sites_failed || 0, in_progress: r.sites_in_progress || 0, remaining: r.sites_remaining || 0,
  }))
  return (
    <ChartCard title="Website outcomes per run" subtitle={compact ? null : 'Each bar is one crawl. Taller red = more websites failed; grey = websites the run never reached.'}>
      {data.length === 0 ? <NoData /> : (
        <ResponsiveContainer width="100%" height={compact ? 200 : 260}>
          <BarChart data={data} margin={{ left: -10, right: 8 }}>
            <CartesianGrid stroke={GRID} vertical={false} />
            <XAxis dataKey="label" tick={AXIS} interval="preserveStartEnd" minTickGap={32} />
            <YAxis tick={AXIS} width={40} />
            <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} />
            <Bar dataKey="success" name="Succeeded" stackId="a" fill={C.success} />
            <Bar dataKey="empty" name="No new content" stackId="a" fill={C.empty} />
            <Bar dataKey="failed" name="Failed" stackId="a" fill={C.failed} />
            <Bar dataKey="in_progress" name="In progress" stackId="a" fill={C.in_progress} />
            <Bar dataKey="remaining" name="Not reached" stackId="a" fill={C.remaining} />
            {data[0]?.expected_sites && <ReferenceLine y={data[0].expected_sites} stroke="var(--status-not-reporting)" strokeDasharray="4 4" label={{ value: `${data[0].expected_sites} sites`, fill: 'var(--status-not-reporting)', fontSize: 11, position: 'insideTopRight' }} />}
          </BarChart>
        </ResponsiveContainer>
      )}
      <Legend items={[['Succeeded', C.success], ['No new content', C.empty], ['Failed', C.failed], ['In progress', C.in_progress], ['Not reached', C.remaining]]} />
    </ChartCard>
  )
}
