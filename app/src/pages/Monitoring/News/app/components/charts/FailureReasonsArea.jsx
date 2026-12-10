import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { AXIS, GRID, TOOLTIP, ChartCard, Legend, NoData, dayLabel } from './common'

const KINDS = [['http_error', 'HTTP error', 'var(--status-critical)'], ['empty_content', 'Empty content', 'var(--status-warning)'], ['other_failure', 'Other', 'var(--text-secondary)'], ['timeout', 'Timeout', 'var(--accent-2)'], ['paywall', 'Paywall', 'var(--accent)'], ['blocked_domains', 'Blocked domain', 'var(--status-stalled)']]

/** What kind of failures the scraper hit, hour by hour. */
export function FailureReasonsArea({ series }) {
  const data = (series || []).map((r) => ({ label: dayLabel(r.ts), ...Object.fromEntries(KINDS.map(([k]) => [k, r.failure_breakdown?.[k] || 0])) }))
  const any = data.some((d) => KINDS.some(([k]) => d[k] > 0))
  return (
    <ChartCard title="Why URLs fail" subtitle="Failure types reported by the scraper for each hourly run.">
      {!any ? <NoData /> : (
        <ResponsiveContainer width="100%" height={240}>
          <AreaChart data={data} margin={{ left: -10, right: 4 }}>
            <CartesianGrid stroke={GRID} vertical={false} />
            <XAxis dataKey="label" tick={AXIS} interval="preserveStartEnd" minTickGap={32} />
            <YAxis tick={AXIS} width={44} />
            <Tooltip {...TOOLTIP} />
            {KINDS.map(([k, name, color]) => <Area key={k} type="monotone" dataKey={k} name={name} stackId="1" stroke={color} fill={color} fillOpacity={0.55} />)}
          </AreaChart>
        </ResponsiveContainer>
      )}
      <Legend items={KINDS.map(([, n, c]) => [n, c])} />
    </ChartCard>
  )
}
