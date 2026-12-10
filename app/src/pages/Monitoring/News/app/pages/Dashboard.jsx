import { useState } from 'react'
import { Link } from '../nav'
import { CheckCircle2, AlertTriangle, XCircle, WifiOff, ArrowUpRight } from 'lucide-react'
import { api } from '../api'
import { useApi } from '../useApi'
import { PageHeader, Card, Loading, ErrorState, EmptyState } from '../components/Primitives'
import { StatusBadge, statusMeta } from '../components/Status'
import { RelativeTime, formatDateTime } from '../components/RelativeTime'
import { UptimeStrip, UptimeLabel } from '../components/UptimeStrip'
import { StackBar } from '../components/StackBar'

const DOWN = ['CRITICAL', 'STOPPED', 'NOT_REPORTING']

export default function Dashboard() {
  const { data, loading, error } = useApi(() => api.healthBoard(), [], { pollMs: 30000 })
  const issues = useApi(() => api.healthIssues(25), [], { pollMs: 60000 })

  if (loading) return <Loading />
  if (error) return <ErrorState message={error.message} />

  const s = data.summary
  const total = s.healthy + s.degraded + s.down + s.not_reporting

  return (
    <div>
      <PageHeader
        title="Pipeline Health"
        subtitle="Is each pipeline healthy, if it stopped and when, and when it last succeeded — SATP, GDELT and Trusted Source."
        right={
          <div className="text-[12px] text-right" style={{ color: 'var(--text-muted)' }}>
            Updated <RelativeTime iso={data.generated_at} />
            <div>auto-refresh 30s</div>
          </div>
        }
      />

      <div className="grid grid-cols-2 xl:grid-cols-4 gap-4 mb-7">
        <Summary icon={CheckCircle2} label="Healthy" value={s.healthy} total={total} tone="var(--status-healthy)" />
        <Summary icon={AlertTriangle} label="Degraded" value={s.degraded} total={total} tone="var(--status-warning)" />
        <Summary icon={XCircle} label="Down / stopped" value={s.down} total={total} tone="var(--status-critical)" />
        <Summary icon={WifiOff} label="Not reporting" value={s.not_reporting} total={total} tone="var(--status-not-reporting)" />
      </div>

      <Attention items={data.attention} />

      {data.sources.map((src) => (
        <SourceBoard key={src.key} source={src} rows={data.pipelines.filter((p) => p.source_key === src.key)} />
      ))}


      <IssuesFeed state={issues} />
    </div>
  )
}

function Summary({ icon: Icon, label, value, total, tone }) {
  return (
    <Card>
      <div className="flex items-center gap-2 text-[12.5px] mb-2" style={{ color: 'var(--text-secondary)' }}>
        <Icon size={15} style={{ color: tone }} />{label}
      </div>
      <div className="text-[30px] font-semibold font-mono-data leading-none" style={{ color: value > 0 ? tone : 'var(--text-primary)' }}>{value}</div>
      <div className="text-[12px] mt-2" style={{ color: 'var(--text-muted)' }}>of {total} pipelines</div>
    </Card>
  )
}

function SourceBoard({ source, rows }) {
  const meta = statusMeta(source.status)
  return (
    <Card className="mb-5 !p-0 overflow-hidden" style={{ borderTop: `2.5px solid ${meta.color}` }}>
      <div className="px-5 py-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="text-[15px] font-semibold">{source.name}</div>
          <StatusBadge status={source.status} />
          {source.note && <span className="text-[12px]" style={{ color: 'var(--text-muted)' }}>{source.note}</span>}
        </div>
        <div className="flex gap-4 text-[12.5px]">
          <Link to={`/${source.key}`} className="flex items-center gap-1" style={{ color: 'var(--accent)' }}>Overview <ArrowUpRight size={12} /></Link>
          <Link to={`/${source.key}/logs`} style={{ color: 'var(--accent)' }}>Logs</Link>
        </div>
      </div>

      <LastRun source={source} />

      {rows.length === 0 ? (
        <div className="px-5 pb-5 text-[13px]" style={{ color: 'var(--text-muted)' }}>No pipeline data reported.</div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12.5px]">
            <thead>
              <tr style={{ background: 'var(--bg-elevated)', color: 'var(--text-muted)' }}>
                {['Pipeline', 'Status', 'Last success', 'Last activity', 'Stopped since', 'Uptime', 'Recent runs', 'Latest issue'].map((h) => (
                  <th key={h} className="px-4 py-2.5 font-medium whitespace-nowrap">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => <Row key={r.key} r={r} />)}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

function LastRun({ source }) {
  const last = source.last_run
  if (!last) return null
  const b = source.breakdown
  return (
    <div className="px-5 pb-4 grid gap-4 md:grid-cols-[minmax(220px,300px)_1fr] items-start">
      <div>
        <div className="text-[11.5px] mb-1" style={{ color: 'var(--text-muted)' }}>Last run{last.label ? ` · ${last.label}` : ''}</div>
        <div className="flex items-center gap-2 flex-wrap">
          <StatusBadge status={last.status} />
          <span className="text-[12.5px] font-mono-data" title={formatDateTime(last.started_at)}>started <RelativeTime iso={last.started_at} /></span>
        </div>
        {last.finished_at && <div className="text-[12px] mt-1" style={{ color: 'var(--text-muted)' }}>finished <RelativeTime iso={last.finished_at} /></div>}
      </div>
      <div>
        {b ? <StackBar data={b} hide={source.key === 'gdelt' ? ['failed'] : []} /> : <div className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>This source reports one result per run, with no per-item counts.</div>}
        {last.message && <div className="text-[12.5px] mt-2" style={{ color: 'var(--text-secondary)' }}>{last.message}</div>}
      </div>
    </div>
  )
}

function Attention({ items }) {
  if (!items || items.length === 0) return null
  return (
    <Card className="mb-6" style={{ borderLeft: '3px solid var(--status-critical)' }}>
      <div className="text-[14px] font-semibold mb-2.5">Needs attention</div>
      <div className="flex flex-col gap-2">
        {items.map((a, i) => (
          <Link key={i} to={a.link || '/'} className="flex items-start gap-3 text-[13px]">
            <StatusBadge status={a.severity} subtle />
            <span><strong>{a.source}</strong> · {a.pipeline} — <span style={{ color: 'var(--text-secondary)' }}>{a.message}</span></span>
          </Link>
        ))}
      </div>
    </Card>
  )
}

function Row({ r }) {
  const stopped = DOWN.includes(r.status)
  const to = `/${r.source_key}/pipelines/${r.key}`
  return (
    <tr className="hover:brightness-110" style={{ borderTop: '1px solid var(--border-soft)' }}>
      <td className="px-4 py-3 font-medium whitespace-nowrap"><Link to={to}>{r.label}</Link></td>
      <td className="px-4 py-3" title={r.reason || ''}><StatusBadge status={r.status} /></td>
      <td className="px-4 py-3 font-mono-data whitespace-nowrap" title={r.last_success ? formatDateTime(r.last_success) : ''}>
        {r.last_success ? <RelativeTime iso={r.last_success} /> : 'Never'}
      </td>
      <td className="px-4 py-3 font-mono-data whitespace-nowrap" title={r.last_activity ? formatDateTime(r.last_activity) : ''}>
        {r.last_activity ? <RelativeTime iso={r.last_activity} /> : '—'}
      </td>
      <td className="px-4 py-3 font-mono-data whitespace-nowrap" style={{ color: stopped ? 'var(--status-critical)' : 'var(--text-muted)' }}
          title={r.stopped_since ? formatDateTime(r.stopped_since) : ''}>
        {stopped ? (r.stopped_since ? <RelativeTime iso={r.stopped_since} /> : (r.last_activity ? <RelativeTime iso={r.last_activity} /> : 'Unknown')) : '—'}
      </td>
      <td className="px-4 py-3 whitespace-nowrap">{r.uptime_percent != null ? <><UptimeLabel percent={r.uptime_percent} />{r.clean_percent != null && r.clean_percent < r.uptime_percent && <div className="text-[10.5px] font-mono-data" style={{ color: 'var(--text-muted)' }} title="Uptime counts Success and Partial runs as up. Fully clean = Success only.">{r.clean_percent}% fully clean</div>}</> : <span style={{ color: 'var(--text-muted)' }}>—</span>}</td>
      <td className="px-4 py-3 w-[180px]">{r.run_strip.length > 0 ? <UptimeStrip bars={r.run_strip} height={16} /> : <span style={{ color: 'var(--text-muted)' }}>—</span>}</td>
      <td className="px-4 py-3 max-w-[320px] truncate" title={r.latest_issue || ''} style={{ color: r.latest_issue ? 'var(--status-warning)' : 'var(--text-muted)' }}>
        {r.latest_issue || 'None'}
      </td>
    </tr>
  )
}

function IssuesFeed({ state }) {
  const [filter, setFilter] = useState('')
  const { data, loading, error } = state
  const sources = ['SATP', 'GDELT', 'Trusted Source']
  const shown = data ? data.issues.filter((i) => !filter || i.source === filter) : []

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-[15px] font-semibold">Recent errors &amp; warnings</h2>
        <div className="flex gap-2">
          {['', ...sources].map((s) => (
            <button key={s || 'all'} onClick={() => setFilter(s)} className="px-3 py-1 rounded-lg text-[12px] font-medium"
              style={{ background: filter === s ? 'var(--accent-soft)' : 'var(--surface)', color: filter === s ? 'var(--accent)' : 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}>
              {s || 'All'}
            </button>
          ))}
        </div>
      </div>
      {loading && !data && <Loading />}
      {error && <ErrorState message={error.message} />}
      {data?.notes?.length > 0 && (
        <div className="text-[12px] mb-3" style={{ color: 'var(--status-warning)' }}>Some sources could not be read: {data.notes.join(' | ')}</div>
      )}
      {data && (shown.length === 0 ? (
        <EmptyState title="No recent errors or warnings" message="Nothing to report for the selected source." />
      ) : (
        <div className="flex flex-col gap-1.5">
          {shown.map((i, idx) => (
            <Link key={idx} to={i.link}>
              <div className="rounded-lg px-4 py-2.5 flex items-start gap-3" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)' }}>
                <StatusBadge status={i.level} subtle />
                <div className="flex-1 min-w-0">
                  <div className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                    <span className="font-medium">{i.source}</span> · {i.pipeline}{i.site ? ` · ${i.site}` : ''}
                    <span className="font-mono-data ml-2" style={{ color: 'var(--text-muted)' }}>{i.ts ? formatDateTime(i.ts) : ''}</span>
                  </div>
                  <div className="text-[13px] mt-0.5 truncate">{i.message}</div>
                </div>
              </div>
            </Link>
          ))}
        </div>
      ))}
    </div>
  )
}
