import { useParams } from 'react-router-dom'
import { useState } from 'react'
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, BarChart, Bar } from 'recharts'
import { useApi } from '../useApi'
import { useSourceKey } from '../useSourceKey'
import { SOURCE_CONFIG } from '../sourceConfig'
import { PageHeader, Loading, ErrorState, Card, EmptyState } from '../components/Primitives'
import { SourceCharts } from '../components/charts/SourceCharts'
import DateInput from '../../../../../components/DateInput'

const CHART_COLORS = ['var(--accent)', 'var(--status-healthy)', 'var(--status-warning)', 'var(--status-critical)', 'var(--text-secondary)', 'var(--status-stopped)']

export default function Statistics() {
  const sourceKey = useSourceKey()
  const cfg = SOURCE_CONFIG[sourceKey]
  const { data, loading, error } = useApi(() => cfg.trends(), [sourceKey], { pollMs: 60000 })
  const [selectedKey, setSelectedKey] = useState(null)
  const [statsFrom, setStatsFrom] = useState('')
  const [statsTo, setStatsTo] = useState('')

  const hasCharts = sourceKey === 'gdelt' || sourceKey === 'website-scraper'
  if (loading && !hasCharts) return <Loading />
  if (error && !hasCharts) return <ErrorState message={error.message} />
  if (hasCharts && (loading || error || !data?.trends)) {
    return (
      <div>
        <PageHeader title={`${cfg.name} Statistics`} subtitle="How runs, websites and stages behave over time — spot sustained patterns, not just the latest run." />
        <SourceCharts sourceKey={sourceKey} full />
        {error && <div className="text-[12px]" style={{ color: 'var(--text-muted)' }}>Article-volume trends are not available right now: {error.message}</div>}
      </div>
    )
  }

  const trendKeys = Object.keys(data.trends)
  const activeKey = selectedKey || trendKeys[0]
  const activeRaw = data.trends[activeKey]
  const inRange = (ts) => {
    const t = new Date(ts).getTime()
    if (statsFrom && t < new Date(statsFrom + 'T00:00:00').getTime()) return false
    if (statsTo && t > new Date(statsTo + 'T23:59:59').getTime()) return false
    return true
  }
  const active = { ...activeRaw, points: (activeRaw.points || []).filter((p) => inRange(p.ts)) }

  return (
    <div>
      <PageHeader
        title={`${cfg.name} Statistics`}
        subtitle="Volume and reliability over time — spot sustained patterns, not just the latest run."
      />

      {hasCharts && <SourceCharts sourceKey={sourceKey} full />}

      <div className="flex gap-2 mb-5 flex-wrap">
        {trendKeys.map((k) => (
          <button
            key={k}
            onClick={() => setSelectedKey(k)}
            className="px-3 py-1.5 rounded-lg text-[12.5px] font-medium"
            style={{
              background: k === activeKey ? 'var(--accent-soft)' : 'var(--surface)',
              color: k === activeKey ? 'var(--accent)' : 'var(--text-secondary)',
              border: '1px solid var(--border-soft)',
            }}
          >
            {data.trends[k].label}
          </button>
        ))}
      </div>


      <div className="flex items-center gap-3 mb-4 flex-wrap text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>
        <label>From <DateInput value={statsFrom} onChange={(e) => setStatsFrom(e.target.value)} className="ml-1 px-2 py-1 rounded-md" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', color: 'var(--text-primary)' }} /></label>
        <label>To <DateInput value={statsTo} onChange={(e) => setStatsTo(e.target.value)} className="ml-1 px-2 py-1 rounded-md" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', color: 'var(--text-primary)' }} /></label>
        {(statsFrom || statsTo) && <button onClick={() => { setStatsFrom(''); setStatsTo('') }} style={{ color: 'var(--accent)' }}>Clear</button>}
      </div>

      {(!active.points || active.points.length === 0) ? (
        <EmptyState title="No trend data yet" message="Once this pipeline has run a few times, volume and reliability trends will appear here." />
      ) : sourceKey === 'gdelt' ? (
        <GdeltTrendCharts points={active.points} />
      ) : (
        <SatpTrendCharts points={active.points} />
      )}

      {data.checkpoint_windows && data.checkpoint_windows.length > 0 && (
        <Card className="mt-6">
          <div className="text-[13.5px] font-medium mb-3">Throughput (OpenSearch ingestion windows)</div>
          <div className="text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>
            {data.checkpoint_windows.length} known window(s). Latest: {data.checkpoint_windows[0].processed_articles} processed,
            {' '}{data.checkpoint_windows[0].indexed_articles} indexed.
          </div>
        </Card>
      )}
    </div>
  )
}

function fmtTick(ts) {
  const d = new Date(ts)
  const p = (n) => String(n).padStart(2, '0')
  return `${p(d.getDate())}/${p(d.getMonth() + 1)}/${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function SatpTrendCharts({ points }) {
  const chartData = points.map((p) => ({ ...p, warning_count: p.warning_count ?? 0, rows_new: p.rows_new ?? 0, tickLabel: fmtTick(p.ts) }))
  const noWarnings = chartData.every((p) => !p.warning_count)
  return (
    <div className="grid grid-cols-1 xl:grid-cols-2 gap-5">
      <Card>
        <div className="text-[13.5px] font-medium mb-3">New items ingested per run</div>
        <ResponsiveContainer width="100%" height={240}>
          <LineChart data={chartData}>
            <CartesianGrid stroke="var(--border-dim)" vertical={false} />
            <XAxis dataKey="tickLabel" tick={{ fontSize: 11, fill: 'var(--text-muted)' }} interval={Math.ceil(chartData.length / 6)} />
            <YAxis tick={{ fontSize: 11, fill: 'var(--text-muted)' }} width={30} />
            <Tooltip contentStyle={{ background: 'var(--border-dim)', border: '1px solid var(--border-dim)', fontSize: 12 }} />
            <Line type="monotone" dataKey="rows_new" stroke={CHART_COLORS[0]} strokeWidth={2} dot={false} />
          </LineChart>
        </ResponsiveContainer>
      </Card>
      <Card>
        <div className="text-[13.5px] font-medium mb-3">Warnings per run</div>
        {noWarnings && <div className="text-[12px] mb-2" style={{ color: 'var(--text-muted)' }}>No warnings were logged in the runs shown (value 0 for every run).</div>}
        <ResponsiveContainer width="100%" height={240}>
          <BarChart data={chartData}>
            <CartesianGrid stroke="var(--border-dim)" vertical={false} />
            <XAxis dataKey="tickLabel" tick={{ fontSize: 11, fill: 'var(--text-muted)' }} interval={Math.ceil(chartData.length / 6)} />
            <YAxis tick={{ fontSize: 11, fill: 'var(--text-muted)' }} width={30} />
            <Tooltip contentStyle={{ background: 'var(--border-dim)', border: '1px solid var(--border-dim)', fontSize: 12 }} />
            <Bar dataKey="warning_count" fill={CHART_COLORS[2]} radius={[3, 3, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      </Card>
    </div>
  )
}

function GdeltTrendCharts({ points }) {
  const chartData = points.map((p) => ({ ...p, tickLabel: fmtTick(p.ts) }))
  const validDuration = chartData.filter((p) => p.duration_seconds != null).map((p) => p.duration_seconds)
  const avgDuration = validDuration.length ? (validDuration.reduce((a,b)=>a+b,0)/validDuration.length).toFixed(1) : '—'
  return (
    <div>
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3 mb-5">
                <Card><div className="text-[12px]" style={{color:'var(--text-secondary)'}}>Average scrape duration</div><div className="text-[24px] font-semibold font-mono-data mt-1">{avgDuration === '—' ? '—' : `${avgDuration}s`}</div></Card>
        <Card><div className="text-[12px]" style={{color:'var(--text-secondary)'}}>Runs tracked</div><div className="text-[24px] font-semibold font-mono-data mt-1">{chartData.length}</div></Card>
        <Card><div className="text-[12px]" style={{color:'var(--text-secondary)'}}>Fully successful</div><div className="text-[24px] font-semibold font-mono-data mt-1" style={{color:'var(--status-healthy)'}}>{chartData.filter(p=>p.status==='SUCCESS').length}</div></Card>
        <Card><div className="text-[12px]" style={{color:'var(--text-secondary)'}}>Partial (ran, but with real failures)</div><div className="text-[24px] font-semibold font-mono-data mt-1" style={{color:'var(--status-warning, var(--status-warning))'}}>{chartData.filter(p=>p.status==='PARTIAL').length}</div></Card>
        <Card><div className="text-[12px]" style={{color:'var(--text-secondary)'}}>Failed</div><div className="text-[24px] font-semibold font-mono-data mt-1" style={{color:'var(--status-critical)'}}>{chartData.filter(p=>p.status==='FAILED').length}</div></Card>
      </div>
      {(() => {
        const other = chartData.length - chartData.filter(p => ['SUCCESS','PARTIAL','FAILED'].includes(p.status)).length
        return other > 0 ? (
          <div className="text-[12px] mb-3" style={{color:'var(--text-secondary)'}}>
            {other} additional run(s) skipped — no time window to process yet (not a failure).
          </div>
        ) : null
      })()}


      <div className="grid grid-cols-1 xl:grid-cols-2 gap-5 mt-5">
        <Card>
          <div className="text-[13.5px] font-medium mb-3">Articles / URLs processed per run</div>
          <ResponsiveContainer width="100%" height={240}>
            <BarChart data={chartData}><CartesianGrid stroke="var(--border-dim)" vertical={false}/><XAxis dataKey="tickLabel" tick={{fontSize:11,fill:'var(--text-muted)'}} interval={Math.ceil(chartData.length/8)}/><YAxis tick={{fontSize:11,fill:'var(--text-muted)'}} width={45}/><Tooltip contentStyle={{background:'var(--border-dim)',border:'1px solid var(--border-dim)',fontSize:12}}/><Bar dataKey="done" fill={CHART_COLORS[1]} radius={[3,3,0,0]}/></BarChart>
          </ResponsiveContainer>
        </Card>
        <Card>
          <div className="text-[13.5px] font-medium mb-3">Scrape duration per run</div>
          <ResponsiveContainer width="100%" height={240}>
            <LineChart data={chartData}><CartesianGrid stroke="var(--border-dim)" vertical={false}/><XAxis dataKey="tickLabel" tick={{fontSize:11,fill:'var(--text-muted)'}} interval={Math.ceil(chartData.length/8)}/><YAxis tick={{fontSize:11,fill:'var(--text-muted)'}} width={45} unit="s"/><Tooltip contentStyle={{background:'var(--border-dim)',border:'1px solid var(--border-dim)',fontSize:12}}/><Line type="monotone" dataKey="duration_seconds" stroke={CHART_COLORS[0]} strokeWidth={2} dot={false}/></LineChart>
          </ResponsiveContainer>
        </Card>
      </div>
    </div>
  )
}



