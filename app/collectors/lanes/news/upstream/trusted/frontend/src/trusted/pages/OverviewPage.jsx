import React, { useState } from 'react'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import StatCard from '../components/StatCard'
import StatusChip from '../components/StatusChip'
import Badge from '../../components/ui/Badge'

// Per-source health (a real query against pipeline_run_sites) is fetched
// LAZILY, only when a card is expanded -- fetching it upfront for all ~61
// sources on page load would be 61 extra requests for data most of the
// time nobody looks at. Expanding a card is a deliberate simplification
// noted in the fork report.
function SourceCard({ source }) {
  const [expanded, setExpanded] = useState(false)
  const health = useApiResource(() => (expanded ? tsApi.sourceHealth(source.id) : Promise.resolve(null)), [expanded, source.id])

  return (
    <div className="content-card" style={{ marginBottom: '0.75rem' }}>
      <div
        className="card-header"
        style={{ cursor: 'pointer' }}
        onClick={() => setExpanded((e) => !e)}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <i className={`fa-solid fa-chevron-${expanded ? 'down' : 'right'}`} style={{ fontSize: '0.75rem', opacity: 0.6 }}></i>
          <strong>{source.label || source.url}</strong>
          <span className="text-muted" style={{ fontSize: '0.8rem' }}>{source.url}</span>
        </div>
        <Badge status={source.enabled ? 'completed' : 'pending'} label={source.enabled ? 'Enabled' : 'Disabled'} />
      </div>
      {expanded && (
        <div className="card-body">
          {health.loading && <span className="text-muted">Loading recent runs...</span>}
          {health.error && <span style={{ color: 'var(--accent-red)' }}>Failed to load source health.</span>}
          {health.data && (
            <>
              <p className="text-muted" style={{ marginBottom: '0.5rem' }}>
                Domain: <code>{health.data.domain}</code>
              </p>
              {(health.data.recent_runs || []).length === 0 ? (
                <p className="text-muted">No recorded pipeline activity for this source yet.</p>
              ) : (
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Run</th><th>Status</th><th>Matched</th><th>Failed</th><th>Articles Stored</th>
                    </tr>
                  </thead>
                  <tbody>
                    {health.data.recent_runs.map((r) => (
                      <tr key={r.id}>
                        <td>{r.run_started_at ? new Date(r.run_started_at).toLocaleString() : '--'}</td>
                        <td><StatusChip status={r.status} /></td>
                        <td>{r.urls_matched}</td>
                        <td>{r.urls_failed}</td>
                        <td>{r.articles_stored}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

export default function OverviewPage() {
  const health = useApiResource(() => tsApi.pipelineHealth(), [])
  const sources = useApiResource(() => tsApi.listSources(), [])

  const urls = sources.data?.urls || []
  const enabledCount = urls.filter((s) => s.enabled !== false).length

  return (
    <section className="view-section active">
      <div className="content-card">
        <div className="card-body" style={{ display: 'flex', gap: '10px', alignItems: 'center' }}>
          <i className="fa-solid fa-shield-halved" style={{ fontSize: '1.5rem', color: 'var(--accent-cyan)' }}></i>
          <div>
            <strong>Trusted Sources Overview</strong>
            <p className="text-muted" style={{ margin: '2px 0 0' }}>
              {health.loading ? 'Loading pipeline health...' :
                health.error ? 'Failed to load pipeline health.' :
                `${health.data.healthy} healthy, ${health.data.running} running, ${health.data.failed} failed, out of ${health.data.configured} configured sources.`}
            </p>
          </div>
        </div>
      </div>

      <div className="metrics-grid" style={{ marginTop: '1rem' }}>
        <StatCard icon="fa-link" bg="bg-cyan" label="Total Sources" value={urls.length} loading={sources.loading} />
        <StatCard icon="fa-toggle-on" bg="bg-green" label="Enabled Sources" value={enabledCount} loading={sources.loading} />
        <StatCard icon="fa-heart-pulse" bg="bg-violet" label="Healthy Pipelines" value={health.data?.healthy} loading={health.loading} />
        <StatCard icon="fa-triangle-exclamation" bg="bg-red" label="Failed Pipelines" value={health.data?.failed} loading={health.loading} />
      </div>

      <div style={{ marginTop: '1rem' }}>
        {sources.loading && <div className="text-center py-5 text-muted">Loading sources...</div>}
        {sources.error && <div className="text-center py-5 text-muted">Failed to load sources.</div>}
        {urls.map((s) => <SourceCard key={s.id} source={s} />)}
      </div>
    </section>
  )
}
