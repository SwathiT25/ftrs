import { useParams } from 'react-router-dom'
import { Link, Navigate } from '../nav'
import { Fragment, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, Copy, ExternalLink, ArrowUp, ArrowDown, Check } from 'lucide-react'
import { useApi } from '../useApi'
import { api } from '../api'
import { SOURCE_CONFIG } from '../sourceConfig'
import { PageHeader, Card, MetricTile, Loading, ErrorState, EmptyState } from '../components/Primitives'
import { StatusBadge, statusMeta } from '../components/Status'
import { RelativeTime, formatDateTime } from '../components/RelativeTime'
import { UptimeStrip, UptimeLabel } from '../components/UptimeStrip'
import { StackBar } from '../components/StackBar'
import { SourceCharts } from '../components/charts/SourceCharts'
import NotIntegrated from './NotIntegrated'

export default function SourceOverview() {
  const { sourceKey } = useParams()
  const cfg = SOURCE_CONFIG[sourceKey]

  // The hook comes first (rules of hooks); an unknown or not-yet-integrated source simply fetches nothing.
  const { data, loading, error } = useApi(() => (cfg?.integrated ? cfg.overview() : Promise.resolve(null)), [sourceKey], { pollMs: 20000 })

  if (!cfg) return <Navigate to="/" replace />
  if (!cfg.integrated) return <NotIntegrated sourceKey={sourceKey} />

  if (loading) return <Loading />
  if (error) return <ErrorState message={error.message} />

  return (
    <div>
      <PageHeader
        title={`${cfg.name} Overview`}
        subtitle={cfg.description}
        right={<StatusBadge status={data.aggregate_status} />}
      />

      <StatusBanner status={data.aggregate_status} pipelines={data.pipelines || []} sourceName={cfg.name} />

      {(data.error || data.warning) && (
        <Card className="my-4">
          <div className="text-[13px] font-medium" style={{ color: 'var(--status-warning)' }}>
            {data.error ? 'Live Trusted Source data unavailable' : 'Some Trusted Source metrics are unavailable'}
          </div>
          <div className="text-[12.5px] mt-1" style={{ color: 'var(--text-secondary)' }}>{data.error || data.warning}</div>
          <div className="text-[11.5px] mt-2" style={{ color: 'var(--text-muted)' }}>No substitute or sample metrics are being displayed.</div>
        </Card>
      )}

      {sourceKey === 'website-scraper' && (data.tiles ? <TrustedSourceRunTiles tiles={data.tiles} monitoring={data.monitoring} /> : data.monitoring && <TrustedSourceSnapshot monitoring={data.monitoring} />)}

      {sourceKey === 'gdelt' && data.monitoring && <GdeltMonitoringSnapshot monitoring={data.monitoring} />}

      {sourceKey === 'gdelt' && data.scheduler?.available && <GdeltSchedulerHealth scheduler={data.scheduler} />}
      {sourceKey !== 'gdelt' && data.scheduler && <SchedulerHealth scheduler={data.scheduler} />}

      {(sourceKey === 'gdelt' || sourceKey === 'website-scraper') && <SourceCharts sourceKey={sourceKey} />}

      {sourceKey === 'website-scraper' && <ScrapedSources />}

      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4 my-6">
        {(data.pipelines || []).map((p) => (
          <PipelineTile key={p.key} sourceKey={sourceKey} pipeline={p} />
        ))}
      </div>

      <div className="mb-3 text-[15px] font-semibold">Recent runs</div>
      {(!data.recent_activity || data.recent_activity.length === 0) ? (
        <EmptyState title="No recent activity" message="No runs have been recorded yet for this source." />
      ) : (
        <div className="flex flex-col gap-2">
          {data.recent_activity.map((run, i) => (
            <ActivityRow key={i} run={run} sourceKey={sourceKey} />
          ))}
        </div>
      )}
    </div>
  )
}

function Stat({ label, value }) {
  return (
    <div>
      <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>{label}</div>
      <div className="font-mono-data text-[13.5px] mt-0.5">{value}</div>
    </div>
  )
}

const STATE_META = {
  OK: { label: 'OK', color: 'var(--status-healthy)', bg: 'var(--status-healthy-bg)' },
  WARNING: { label: 'Warning', color: 'var(--status-warning)', bg: 'var(--status-warning-bg)' },
  ERROR: { label: 'Error', color: 'var(--status-critical)', bg: 'var(--status-critical-bg)' },
  RUNNING: { label: 'Running', color: 'var(--accent)', bg: 'var(--accent-soft)' },
  NOT_CRAWLED: { label: 'Not crawled', color: 'var(--text-muted)', bg: 'var(--bg-elevated)' },
}

function fmtSize(bytes) {
  if (bytes == null) return null
  const mb = bytes / (1024 * 1024)
  return mb >= 1024 ? `${(mb / 1024).toFixed(2)} GB` : `${mb.toFixed(2)} MB`
}

function epoch(v) {
  const t = Date.parse(v)
  return Number.isNaN(t) ? 0 : t
}

function SortHead({ label, k, sort, setSort, align = 'left' }) {
  const active = sort.key === k
  return (
    <th className={`px-4 py-3 font-medium whitespace-nowrap text-${align}`}>
      <button onClick={() => setSort({ key: k, dir: active && sort.dir === 'desc' ? 'asc' : 'desc' })} className="inline-flex items-center gap-1" style={{ color: active ? 'var(--text-primary)' : 'var(--text-muted)' }}>
        {label}
        {active && (sort.dir === 'desc' ? <ArrowDown size={12} /> : <ArrowUp size={12} />)}
      </button>
    </th>
  )
}

function CopyButton({ text }) {
  const [ok, setOk] = useState(false)
  return (
    <button
      title="Copy URL" className="shrink-0"
      onClick={(e) => {
        e.stopPropagation()
        try { navigator.clipboard.writeText(text); setOk(true); setTimeout(() => setOk(false), 1200) } catch { /* clipboard unavailable */ }
      }}
      style={{ color: 'var(--text-muted)' }}
    >{ok ? <Check size={13} /> : <Copy size={13} />}</button>
  )
}

function ScrapedSources() {
  const { data, loading, error } = useApi(() => api.websiteScraperSites(), [], { pollMs: 60000 })
  const [filter, setFilter] = useState('')
  const [search, setSearch] = useState('')
  const [sort, setSort] = useState({ key: 'last_crawl', dir: 'desc' })
  const [showAll, setShowAll] = useState(false)
  const [open, setOpen] = useState({})

  const rows = useMemo(() => {
    if (!data) return []
    const q = search.toLowerCase()
    const acc = {
      url: (r) => String(r.name).toLowerCase(), articles: (r) => r.articles ?? -1, size_bytes: (r) => r.size_bytes ?? -1,
      last_crawl: (r) => epoch(r.last_crawl), state: (r) => ['ERROR', 'WARNING', 'NOT_CRAWLED', 'RUNNING', 'OK'].indexOf(r.state),
    }[sort.key]
    const list = data.sites.filter((r) => (!filter || r.state === filter) && (!q || `${r.name} ${r.url} ${r.group}`.toLowerCase().includes(q)))
    list.sort((x, y) => (acc(x) > acc(y) ? 1 : acc(x) < acc(y) ? -1 : 0) * (sort.dir === 'desc' ? -1 : 1))
    return list
  }, [data, filter, search, sort])

  if (loading && !data) return <Loading />
  if (error) {
    return <Card className="mb-6"><div className="text-[14px] font-semibold">Scraped sources</div><div className="text-[12.5px] mt-2" style={{ color: 'var(--status-warning)' }}>Unavailable: {error.message}</div></Card>
  }

  const t = data.totals
  const visible = showAll || filter || search ? rows : rows.slice(0, 25)
  const chips = [['', 'All', data.total], ['OK', 'OK', t.ok], ['WARNING', 'Warning', t.warning], ['ERROR', 'Error', t.error]]

  return (
    <Card className="mb-6 !p-0 overflow-hidden">
      <div className="px-5 py-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-[15px] font-semibold">Scraped sources</div>
          <div className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>Every configured website — articles scraped, data size, last time scraped and pipeline status.</div>
        </div>
        <div className="flex flex-wrap gap-2">
          {chips.map(([k, label, n]) => (
            <button key={k || 'all'} onClick={() => setFilter(k)} className="px-3 py-1 rounded-lg text-[12px] font-medium"
              style={{ background: filter === k ? 'var(--accent-soft)' : 'var(--bg-elevated)', color: filter === k ? 'var(--accent)' : 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}>
              {label} · {n}
            </button>
          ))}
        </div>
      </div>
      <div className="px-5 pb-3">
        <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search URL or label…" className="w-full rounded-lg px-3 py-2 text-[13px]" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text-primary)' }} />
        {data.size_info && (
          <div className="text-[11.5px] mt-2" style={{ color: 'var(--text-muted)' }}>
            Size of data: {data.size_info.label || 'stored data'}{data.size_info.updated_at ? ` · updated ${formatDateTime(data.size_info.updated_at)}` : ''} · {data.size_info.covered} of {data.total} websites have data.
          </div>
        )}
        {data.fields_missing?.length > 0 && (
          <div className="text-[11.5px] mt-2" style={{ color: 'var(--status-warning)' }}>The scraper API does not report: {data.fields_missing.join(', ')}. Those columns show “—”.</div>
        )}
      </div>

      {rows.length === 0 ? (
        <div className="px-5 pb-5 text-[13px]" style={{ color: 'var(--text-muted)' }}>No websites match.</div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-[12.5px]">
            <thead>
              <tr style={{ background: 'var(--bg-elevated)', fontSize: 11.5 }}>
                <SortHead label="URL" k="url" sort={sort} setSort={setSort} />
                <SortHead label="No. of articles scraped (total in database)" k="articles" sort={sort} setSort={setSort} align="right" />
                <SortHead label="Size of data" k="size_bytes" sort={sort} setSort={setSort} align="right" />
                <SortHead label="Last time scraped" k="last_crawl" sort={sort} setSort={setSort} align="right" />
                <SortHead label="Pipeline status" k="state" sort={sort} setSort={setSort} align="right" />
              </tr>
            </thead>
            <tbody>
              {visible.map((r, i) => {
                const key = `${r.url}-${i}`
                const m = STATE_META[r.state] || STATE_META.NOT_CRAWLED
                const isOpen = !!open[key]
                const size = fmtSize(r.size_bytes)
                return (
                  <Fragment key={key}>
                    <tr onClick={() => setOpen({ ...open, [key]: !isOpen })} className="cursor-pointer hover:brightness-110" style={{ borderTop: '1px solid var(--border-soft)' }}>
                      <td className="px-4 py-3 max-w-[380px]">
                        <div className="flex items-start gap-2">
                          {isOpen ? <ChevronDown size={14} className="mt-0.5 shrink-0" style={{ color: 'var(--text-muted)' }} /> : <ChevronRight size={14} className="mt-0.5 shrink-0" style={{ color: 'var(--text-muted)' }} />}
                          <div className="min-w-0">
                            <div className="flex items-center gap-2">
                              <span className="font-semibold truncate">{r.name}</span>
                              {(r.group || r.type) && <span className="text-[11px] truncate" style={{ color: 'var(--text-muted)' }}>{r.group || r.type}</span>}
                            </div>
                            <div className="flex items-center gap-1.5 mt-0.5">
                              <span className="font-mono-data text-[11.5px] truncate" style={{ color: 'var(--text-secondary)' }}>{r.url}</span>
                              {r.url && <CopyButton text={r.url} />}
                              {r.url && <a href={r.url} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()} title="Open website" style={{ color: 'var(--text-muted)' }}><ExternalLink size={13} /></a>}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td className="px-4 py-3 text-right">
                        <div className="font-mono-data text-[14px] font-semibold">{r.articles != null ? Number(r.articles).toLocaleString() : '—'}</div>
                        {(r.buffer != null || r.parsed_pct != null) && (
                          <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                            {r.buffer != null && <span>{Number(r.buffer).toLocaleString()} in buffer</span>}
                            {r.buffer != null && r.parsed_pct != null && ' · '}
                            {r.parsed_pct != null && <span style={{ color: 'var(--status-healthy)' }}>{r.parsed_pct}% parsed</span>}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <div className="font-mono-data text-[14px] font-semibold" style={{ color: size ? 'var(--accent)' : undefined }}>{size || '—'}</div>
                        {r.size_bytes != null && <div className="font-mono-data text-[11px]" style={{ color: 'var(--text-muted)' }}>{Number(r.size_bytes).toLocaleString()} bytes</div>}
                      </td>
                      <td className="px-4 py-3 text-right whitespace-nowrap">
                        <div className="font-semibold">{r.last_crawl ? <RelativeTime iso={r.last_crawl} /> : 'Never'}</div>
                        {r.last_crawl && (
                          <div className="font-mono-data text-[11px]" style={{ color: 'var(--text-muted)' }}>
                            {formatDateTime(r.last_crawl)}{r.duration_s != null ? ` (${Number(r.duration_s).toFixed(2)}s)` : ''}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <span className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[12px] font-semibold" style={{ color: m.color, background: m.bg, border: `1px solid color-mix(in srgb, ${m.color} 33%, transparent)` }}>
                          <span className="inline-block rounded-full" style={{ width: 6, height: 6, background: m.color }} />{m.label}
                        </span>
                        <div className="text-[10.5px] mt-1 max-w-[220px] ml-auto truncate" title={r.detail} style={{ color: r.state === 'ERROR' ? 'var(--status-critical)' : 'var(--text-muted)' }}>{r.detail}</div>
                      </td>
                    </tr>
                    {isOpen && (
                      <tr style={{ background: 'var(--bg-elevated)' }}>
                        <td colSpan={5} className="px-10 py-3">
                          <div className="flex flex-wrap gap-x-10 gap-y-2 text-[12px]">
                            <span><span style={{ color: 'var(--text-muted)' }}>Last success: </span>{r.last_success ? formatDateTime(r.last_success) : '—'}</span>
                            <span><span style={{ color: 'var(--text-muted)' }}>Enabled: </span>{r.enabled ? 'Yes' : 'No'}</span>
                            {r.http_status != null && <span><span style={{ color: 'var(--text-muted)' }}>HTTP status: </span>{r.http_status}</span>}
                            {r.error && <span style={{ color: 'var(--status-warning)' }}>Last error: {r.error}</span>}
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                )
              })}
            </tbody>
            <tfoot>
              <tr style={{ background: 'var(--bg-elevated)', borderTop: '1px solid var(--border)' }} className="font-semibold">
                <td className="px-4 py-3">Summary Totals: <span style={{ color: 'var(--text-muted)', fontWeight: 400 }}>({t.endpoints} endpoints)</span></td>
                <td className="px-4 py-3 text-right font-mono-data">{t.articles != null ? `${Number(t.articles).toLocaleString()} articles` : '—'}</td>
                <td className="px-4 py-3 text-right font-mono-data" style={{ color: 'var(--accent)' }}>{fmtSize(t.size_bytes) || '—'}</td>
                <td className="px-4 py-3 text-right whitespace-nowrap">Latest: {t.latest ? <RelativeTime iso={t.latest} /> : '—'}</td>
                <td className="px-4 py-3 text-right whitespace-nowrap"><span style={{ color: 'var(--status-healthy)' }}>● {t.ok} OK</span> / <span style={{ color: 'var(--status-critical)' }}>● {t.error} Error</span></td>
              </tr>
            </tfoot>
          </table>
        </div>
      )}
      {!showAll && !filter && !search && rows.length > 25 && (
        <button onClick={() => setShowAll(true)} className="w-full py-3 text-[12.5px]" style={{ color: 'var(--accent)', borderTop: '1px solid var(--border-soft)' }}>Show all {rows.length} websites</button>
      )}
    </Card>
  )
}

function TrustedSourceSnapshot({ monitoring }) {
  const fmt = (value) => value == null ? '—' : Number(value).toLocaleString()
  const metrics = [
    ['Configured websites', monitoring.configured],
    ['Healthy websites', monitoring.pipelines_healthy],
    ['Failed websites', monitoring.pipelines_failed],
    ['Currently running', monitoring.pipelines_running],
    ['Articles recorded', monitoring.articles_total],
    ['Enabled keywords', monitoring.keywords_enabled],
  ]
  return (
    <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 my-6">
      {metrics.map(([label, value]) => <MetricTile key={label} label={label} value={fmt(value)} />)}
    </div>
  )
}

function TrustedSourceRunTiles({ tiles, monitoring }) {
  const total = tiles.expected_sites || tiles.sites_total
  const pct = (n) => (total ? ` · ${Math.round((n / total) * 100)}%` : '')
  return (
    <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 my-6">
      <MetricTile label="Expected websites" value={fmt(total)} sub={monitoring?.configured != null ? `${fmt(monitoring.configured)} configured` : 'seen in recent runs'} />
      <MetricTile label="Succeeded" value={fmt(tiles.sites_success)} sub={`latest run${pct(tiles.sites_success)}`} accent="var(--status-healthy)" />
      <MetricTile label="No new content" value={fmt(tiles.sites_empty)} sub={`latest run${pct(tiles.sites_empty)}`} accent="var(--status-empty)" />
      <MetricTile label="Failed" value={fmt(tiles.sites_failed)} sub={`latest run${pct(tiles.sites_failed)}`} accent={tiles.sites_failed ? 'var(--status-critical)' : undefined} />
      <MetricTile label="Remaining" value={fmt(tiles.sites_remaining)} sub={tiles.sites_in_progress ? `${fmt(tiles.sites_in_progress)} in progress` : 'not yet reached'} />
      <MetricTile label="Next expected run" value={tiles.next_expected_run ? <RelativeTime iso={tiles.next_expected_run} /> : '—'} sub={`last run ${statusMeta(tiles.status).label.toLowerCase()}`} />
    </div>
  )
}

function GdeltSchedulerHealth({ scheduler }) {
  const stuck = (scheduler.consecutive_failures || 0) >= 3
  const status = stuck ? 'CRITICAL' : scheduler.consecutive_failures ? 'WARNING' : 'HEALTHY'
  return (
    <Card className="my-6">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div>
          <div className="text-[14px] font-semibold">Scheduler health</div>
          <div className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>Hourly GDELT windows (the scheduler works through one hour of GDELT data per step)</div>
        </div>
        <StatusBadge status={status} />
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <Stat label="Last fully successful run" value={scheduler.last_success_at ? formatDateTime(scheduler.last_success_at) : '—'} />
        <Stat label="Failed runs in a row" value={scheduler.consecutive_failures ?? 0} />
        <Stat label="Stuck on window" value={scheduler.failed_window ? formatDateTime(scheduler.failed_window) : 'None'} />
        <Stat label="Windows behind" value={scheduler.windows_behind ?? 0} />
      </div>
      <div className="text-[11.5px] mt-3" style={{ color: 'var(--text-muted)' }}>
        Read from the database: one scheduler run per hour. When a window fails, later windows wait behind it, so the backlog grows by one every hour until it is fixed.
      </div>
    </Card>
  )
}

function GdeltMonitoringSnapshot({ monitoring }) {
  const k = monitoring.kpis || {}
  const latest = monitoring.latest || {}
  const scrape = (latest.daily_summary || {}).scrape || {}

  return (
    <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3 my-6">
      <MetricTile label="Articles received" value={fmt(k.articles_received)} sub="GDELT records" />
      <MetricTile label="Articles scraped" value={fmt(k.articles_scraped)} sub="Successful fetches" accent="var(--status-healthy)" />
      <MetricTile label="Failed URLs" value={fmt(scrape.failed)} sub={scrape.total ? `${fmt(scrape.failed)} of ${fmt(scrape.total)} URLs · ${scrape.failure_rate}% of latest scrape${scrape.recovered_by_retry ? ` (${fmt(scrape.recovered_by_retry)} recovered by retry counted as done)` : ''}` : 'Latest scrape'} accent={scrape.failed ? 'var(--status-warning)' : undefined} />
      <MetricTile label="Pending URLs" value={scrape.pending != null ? fmt(scrape.pending) : '—'} sub="Current backlog" />
      <MetricTile label="Last successful run" value={k.last_successful_ingestion ? <RelativeTime iso={k.last_successful_ingestion} /> : '—'} sub="GDELT fetch" accent="var(--status-healthy)" />
      <MetricTile label="Next expected run" value={k.next_expected_run ? <RelativeTime iso={k.next_expected_run} /> : '—'} sub="Hourly cadence" />
    </div>
  )
}

function fmt(v) {
  if (v == null) return '—'
  return Number(v).toLocaleString()
}

function formatDuration(seconds) {
  if (seconds == null) return '—'
  if (seconds < 60) return `${Number(seconds).toFixed(1)}s`
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`
}

function StatusBanner({ status, pipelines, sourceName }) {
  const meta = statusMeta(status)
  let message
  if (status === 'HEALTHY') message = 'Everything is running on schedule with no issues.'
  else if (status === 'RUNNING') message = `A ${sourceName} run is in progress right now and is reporting recent activity.`
  else if (status === 'HEALTHY_PARTIAL') message = 'Running normally — some items were skipped or unavailable, within expected range.'
  else if (status === 'NOT_REPORTING') {
    const worst = (pipelines || []).find((p) => p.status?.status === 'NOT_REPORTING')
    message = worst ? worst.status.reason : 'This source has stopped reporting.'
  } else if (status === 'CRITICAL') {
    const worst = (pipelines || []).find((p) => p.status?.status === 'CRITICAL')
    message = worst ? worst.status.reason : 'One or more pipelines are in a critical state.'
  } else if (status === 'WARNING') {
    const worst = (pipelines || []).find((p) => p.status?.status === 'WARNING')
    message = worst ? worst.status.reason : 'One or more pipelines are running behind schedule.'
  }

  return (
    <div
      className="rounded-xl px-5 py-4 flex items-start gap-3"
      style={{ background: meta.bg, border: `1px solid color-mix(in srgb, ${meta.color} 27%, transparent)` }}
    >
      <StatusBadge status={status} />
      <div className="text-[13.5px] flex-1" style={{ color: 'var(--text-primary)' }}>{message}</div>
    </div>
  )
}

function SchedulerHealth({ scheduler }) {
  const status = scheduler.status || 'HEALTHY'
  const meta = statusMeta(status)
  const recovered = status === 'HEALTHY' && (scheduler.failure_count || 0) > 0

  return (
    <Card className="my-6">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div>
          <div className="text-[14px] font-semibold">Scheduler health</div>
          <div className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
            Daily SATP extraction (fixed schedule)
          </div>
        </div>
        <div className="flex items-center gap-2">
          <StatusBadge status={status} />
          {recovered && (
            <span
              className="text-[11px] px-2 py-1 rounded-md"
              style={{
                color: 'var(--status-success)',
                background: 'color-mix(in srgb, var(--status-success) 8%, transparent)',
                border: '1px solid color-mix(in srgb, var(--status-success) 19%, transparent)',
              }}
            >
              Recovered
            </span>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <Stat
          label="Last successful pipeline activity"
          value={scheduler.last_success ? formatDateTime(scheduler.last_success) : '—'}
        />
        <Stat
          label="Last failure"
          value={scheduler.last_failure?.ts ? formatDateTime(scheduler.last_failure.ts) : 'None'}
        />
        <Stat
          label="Recorded scheduler failures"
          value={scheduler.failure_count ?? 0}
        />
        <Stat
          label="Current state"
          value={recovered ? 'Healthy / recovered' : status}
        />
      </div>
      <div className="text-[11.5px] mt-3" style={{ color: 'var(--text-muted)' }}>
        How these four values are checked: the dashboard re-reads satp_live.log every 30 seconds. The extraction job runs on a fixed daily schedule (the log shows each run time). A failure is a log line containing "Live extraction failed."; "None" and 0 mean no such line exists in the log file. Last successful pipeline activity is the finish time of the most recent run that ended Success or Partial (Failed runs are ignored).
      </div>
    </Card>
  )
}

function PipelineTile({ sourceKey, pipeline }) {
  const meta = statusMeta(pipeline.status.status)
  return (
    <Link to={`/${sourceKey}/pipelines/${pipeline.key}`}>
      <div
        className="rounded-xl p-4 h-full transition-colors hover:brightness-110"
        style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', borderLeft: `3px solid ${meta.color}` }}
      >
        <div className="flex items-center justify-between mb-2">
          <div className="text-[14px] font-semibold">{pipeline.label}</div>
          <StatusBadge status={pipeline.status.status} />
        </div>
        <div className="text-[12.5px] mb-2" style={{ color: 'var(--text-secondary)' }}>
          {pipeline.status.reason}
        </div>
        {pipeline.status.run_strip && (
          <div className="mb-2">
            <UptimeStrip bars={pipeline.status.run_strip} height={18} />
            {pipeline.status.run_strip.some((b) => b.status === 'WARNING') && (
              <div className="text-[11px] mt-1" style={{ color: 'var(--status-warning)' }}>
                Some runs had data-quality warnings
              </div>
            )}
          </div>
        )}
        <div className="flex items-center justify-between text-[11.5px] font-mono-data" style={{ color: 'var(--text-muted)' }}>
          <span>
            {pipeline.total_runs == null ? 'Run count unavailable' : `${pipeline.total_runs} run${pipeline.total_runs === 1 ? '' : 's'}`}
            {pipeline.status.last_activity && <> · last <RelativeTime iso={pipeline.status.last_activity} /></>}
            {pipeline.status.stopped_since && <> · stopped <RelativeTime iso={pipeline.status.stopped_since} /></>}
          </span>
          <UptimeLabel percent={pipeline.status.uptime_percent} />
        </div>
        {pipeline.note && (
          <div className="text-[12px] mt-2 italic" style={{ color: 'var(--text-muted)' }}>{pipeline.note}</div>
        )}
      </div>
    </Link>
  )
}

function ActivityRow({ run, sourceKey }) {
  const status = run.status
  const time = run.finished_at || run.started_at
  const summary = run.summary || (run.rows_new != null
    ? `${run.rows_new} new item${run.rows_new === 1 ? '' : 's'} found`
    : (run.outcome_counts ? `${run.outcome_counts.FAILED || 0} failed, ${run.outcome_counts.PENDING || 0} pending, ${run.outcome_counts.SKIPPED || 0} skipped` : ''))
  const to = run.pipeline_key ? `/${sourceKey}/pipelines/${run.pipeline_key}` : null
  const card = (
    <Card className="!py-3">
      <div className="flex items-start justify-between gap-4">
        <div className="flex items-start gap-3 min-w-0 flex-1">
          <StatusBadge status={status} />
          <div className="min-w-0 flex-1">
            <div className="text-[13.5px] font-medium">{run.pipeline}</div>
            {summary && <div className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>{summary}</div>}
            {run.breakdown && <div className="mt-2 max-w-[560px]"><StackBar data={run.breakdown} /></div>}
          </div>
        </div>
        <div className="text-[12px] font-mono-data shrink-0" style={{ color: 'var(--text-muted)' }}>{formatDateTime(time)}</div>
      </div>
    </Card>
  )
  return to ? <Link to={to} className="block hover:brightness-110">{card}</Link> : card
}
