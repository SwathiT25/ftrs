import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { AXIS, GRID, TOOLTIP, ChartCard, NoData, dayLabel } from './common'

/** How many hourly GDELT windows the scheduler is behind. 0 = on time; a rising line = a growing backlog. */
export function SchedulerLag({ history }) {
  const data = (history || []).map((h) => ({ ...h, label: dayLabel(h.ts) }))
  const now = data.length ? data[data.length - 1].windows_behind : 0
  return (
    <ChartCard title="Hourly scheduler backlog" subtitle="Windows of GDELT data waiting behind the failing one. It grows by one every hour while the scheduler keeps failing."
      right={<div className="text-right"><div className="text-[22px] font-semibold font-mono-data leading-none" style={{ color: now ? 'var(--status-critical)' : 'var(--status-healthy)' }}>{now}</div><div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>windows behind now</div></div>}>
      {data.length === 0 ? <NoData /> : (
        <ResponsiveContainer width="100%" height={200}>
          <AreaChart data={data} margin={{ left: -10, right: 4 }}>
            <CartesianGrid stroke={GRID} vertical={false} />
            <XAxis dataKey="label" tick={AXIS} interval="preserveStartEnd" minTickGap={32} />
            <YAxis tick={AXIS} width={36} allowDecimals={false} />
            <Tooltip {...TOOLTIP} />
            <Area type="stepAfter" dataKey="windows_behind" name="Windows behind" stroke="var(--status-critical)" fill="var(--status-critical)" fillOpacity={0.3} />
          </AreaChart>
        </ResponsiveContainer>
      )}
    </ChartCard>
  )
}
