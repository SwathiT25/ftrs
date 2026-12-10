import React, { useState } from 'react'
import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip,
  PieChart, Pie, Cell, BarChart, Bar, Legend,
} from 'recharts'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import SectionHeader from '../components/SectionHeader'
import StatCard from '../components/StatCard'
import ChartCard from '../components/ChartCard'

const RANGES = [
  { value: '24h', label: 'Last 24h' },
  { value: '7d', label: 'Last 7 days' },
  { value: '30d', label: 'Last 30 days' },
  { value: '90d', label: 'Last 90 days' },
  { value: 'all', label: 'All time' },
]

const PIE_COLORS = ['#06b6d4', '#22c55e', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899', '#14b8a6', '#f97316']

function DistributionPie({ data }) {
  if (!data || data.length === 0) return <div className="text-muted" style={{ padding: '1rem', fontSize: '0.85rem' }}>No data.</div>
  return (
    <ResponsiveContainer width="100%" height={220}>
      <PieChart>
        <Pie data={data} dataKey="count" nameKey="value" cx="50%" cy="50%" innerRadius={45} outerRadius={80} paddingAngle={2}>
          {data.map((_, i) => <Cell key={i} fill={PIE_COLORS[i % PIE_COLORS.length]} />)}
        </Pie>
        <Tooltip />
        <Legend />
      </PieChart>
    </ResponsiveContainer>
  )
}

export default function StatisticsPage() {
  const [range, setRange] = useState('7d')
  const overview = useApiResource(() => tsApi.statsOverview(), [])
  const timeseries = useApiResource(() => tsApi.statsTimeseries({ date_range: range, group_by: range === '24h' ? 'hour' : 'day' }), [range])
  const topSources = useApiResource(() => tsApi.statsSources(10), [])
  const topKeywords = useApiResource(() => tsApi.statsKeywords(10), [])
  const content = useApiResource(() => tsApi.statsContent(), [])

  const ov = overview.data || {}
  const points = timeseries.data?.points || []
  const sources = topSources.data?.sources || []
  const keywords = topKeywords.data?.keywords || []

  return (
    <section className="view-section active">
      <div className="content-card" style={{ marginBottom: '1.25rem' }}>
        <SectionHeader
          title="Statistics"
          subtitle="Articles collected, pipeline health, and content analysis"
          actions={
            <select className="form-control" style={{ maxWidth: '180px' }} value={range} onChange={(e) => setRange(e.target.value)}>
              {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
          }
        />
      </div>

      <div className="metrics-grid" style={{ marginBottom: '1.25rem' }}>
        <StatCard icon="fa-newspaper" bg="bg-cyan" label="Articles Collected" value={ov.articles_total ?? '--'} loading={overview.loading} />
        <StatCard icon="fa-calendar-days" bg="bg-violet" label="Articles (30d)" value={ov.articles_window ?? '--'} loading={overview.loading} />
        <StatCard icon="fa-heart-pulse" bg="bg-green" label="Healthy Pipelines" value={ov.pipelines_healthy ?? '--'} loading={overview.loading} />
        <StatCard icon="fa-triangle-exclamation" bg="bg-red" label="Failed Pipelines" value={ov.pipelines_failed ?? '--'} loading={overview.loading} />
        <StatCard icon="fa-globe" bg="bg-pink" label="Sources Enabled" value={`${ov.sources_enabled ?? '--'}/${ov.sources_total ?? '--'}`} loading={overview.loading} />
        <StatCard icon="fa-key" bg="bg-amber" label="Keywords Enabled" value={`${ov.keywords_enabled ?? '--'}/${ov.keywords_total ?? '--'}`} loading={overview.loading} />
      </div>

      <div className="ts-grid-2" style={{ marginBottom: '1.25rem' }}>
        <ChartCard title="Runs & Articles Over Time">
          {timeseries.loading && <div className="text-muted" style={{ padding: '1rem' }}>Loading...</div>}
          {!timeseries.loading && points.length === 0 && <div className="text-muted" style={{ padding: '1rem' }}>No pipeline runs in this window.</div>}
          {!timeseries.loading && points.length > 0 && (
            <ResponsiveContainer width="100%" height={260}>
              <LineChart data={points}>
                <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                <XAxis dataKey="bucket" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend />
                <Line type="monotone" dataKey="articles" stroke="#06b6d4" strokeWidth={2} dot={false} name="Articles matched" />
                <Line type="monotone" dataKey="runs" stroke="#22c55e" strokeWidth={2} dot={false} name="Runs" />
                <Line type="monotone" dataKey="failed" stroke="#ef4444" strokeWidth={2} dot={false} name="Failed runs" />
              </LineChart>
            </ResponsiveContainer>
          )}
        </ChartCard>

        <ChartCard title="Top Sources by Article Count">
          {topSources.loading && <div className="text-muted" style={{ padding: '1rem' }}>Loading...</div>}
          {!topSources.loading && sources.length === 0 && <div className="text-muted" style={{ padding: '1rem' }}>No matched articles yet.</div>}
          {!topSources.loading && sources.length > 0 && (
            <ResponsiveContainer width="100%" height={260}>
              <BarChart data={sources} layout="vertical" margin={{ left: 24 }}>
                <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                <XAxis type="number" tick={{ fontSize: 11 }} />
                <YAxis type="category" dataKey="domain" width={140} tick={{ fontSize: 10 }} />
                <Tooltip />
                <Bar dataKey="articles" fill="#06b6d4" radius={[0, 4, 4, 0]} />
              </BarChart>
            </ResponsiveContainer>
          )}
        </ChartCard>
      </div>

      <div className="content-card" style={{ marginBottom: '1.25rem' }}>
        <SectionHeader title="Keyword Efficacy" subtitle="Total matches across recent pipeline runs" />
        <div className="card-body p-0 scroll-table-container">
          <table className="data-table">
            <thead><tr><th>Keyword</th><th>Total Matches</th><th>Runs Seen In</th><th>Status</th></tr></thead>
            <tbody>
              {topKeywords.loading && <tr><td colSpan={4} className="text-center py-4 text-muted">Loading...</td></tr>}
              {!topKeywords.loading && keywords.length === 0 && (
                <tr><td colSpan={4} className="text-center py-4 text-muted">No keyword data yet.</td></tr>
              )}
              {keywords.map((k) => (
                <tr key={k.keyword}>
                  <td>{k.keyword}</td>
                  <td>{k.total_matches}</td>
                  <td>{k.runs_seen_in}</td>
                  <td>
                    {k.zero_hits
                      ? <span style={{ color: 'var(--accent-red)' }}><i className="fa-solid fa-triangle-exclamation"></i> Zero hits</span>
                      : <span style={{ color: 'var(--accent-green)' }}><i className="fa-solid fa-circle-check"></i> Matching</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="content-card">
        <SectionHeader title="Content Analysis" subtitle="Distribution across synced articles" />
        <div className="card-body">
          {content.loading && <div className="text-muted">Loading...</div>}
          {!content.loading && content.data && content.data.available === false && (
            <div className="text-muted">
              Content analysis unavailable: {content.data.reason || 'sync target unreachable.'}
            </div>
          )}
          {!content.loading && content.data && content.data.available !== false && (
            <div className="ts-grid-2">
              <ChartCard title="By Category">
                <DistributionPie data={content.data.category} />
              </ChartCard>
              <ChartCard title="By Country">
                <DistributionPie data={content.data.country} />
              </ChartCard>
              <ChartCard title="By Language">
                <DistributionPie data={content.data.language} />
              </ChartCard>
              <ChartCard title="By Sentiment">
                <DistributionPie data={content.data.sentiment} />
              </ChartCard>
            </div>
          )}
        </div>
      </div>
    </section>
  )
}
