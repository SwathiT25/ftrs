import React, { useEffect, useState, useMemo } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import StatusChip from '../components/StatusChip'
import SectionHeader from '../components/SectionHeader'
import Badge from '../../components/ui/Badge'
import BatchExecutionGrid, { deriveClientBatchCards } from '../components/BatchExecutionGrid'
import SystemOptimizationsBanner from '../components/SystemOptimizationsBanner'
import { fmtDate } from '../utils/formatters'

export default function PipelineRunDetailPage() {
  const { runId } = useParams()
  const navigate = useNavigate()
  const run = useApiResource(() => tsApi.getRun(runId), [runId])
  const log = useApiResource(() => tsApi.getRunLog(runId, { limit: 200 }), [runId])
  const [selectedBatch, setSelectedBatch] = useState(null)

  const isRunning = run.data?.status === 'RUNNING'
  useEffect(() => {
    if (!isRunning) return
    const id = setInterval(() => { run.refetch(); log.refetch() }, 4000)
    return () => clearInterval(id)
  }, [isRunning])

  const r = run.data || {}
  const allSites = r.sites || []
  const batchCards = useMemo(() => {
    if (Array.isArray(r.batches) && r.batches.length === 6) return r.batches
    return deriveClientBatchCards(allSites)
  }, [r.batches, allSites])

  const visibleSites = useMemo(() => {
    if (selectedBatch === null) return allSites
    return allSites.filter((s) => Number(s.batch_number) === Number(selectedBatch))
  }, [allSites, selectedBatch])

  if (run.loading) {
    return <section className="view-section active"><div className="content-card"><div className="card-body">Loading run...</div></div></section>
  }
  if (run.error || !run.data) {
    return <section className="view-section active"><div className="content-card"><div className="card-body text-muted">Run not found or failed to load.</div></div></section>
  }

  const warningEntries = Object.entries(r.warning_summary || {})
  const errorEntries = Object.entries(r.error_summary || {})
  const keywordEntries = Object.entries(r.keyword_stats || {})

  const liveOutcomes = r.live_site_outcomes || null
  const liveSucceeded = liveOutcomes ? liveOutcomes.filter(s => ['SUCCESS', 'EMPTY', 'STALE', 'COMPLETED', 'PARTIAL_SUCCESS'].includes(s.status)).length : null
  const liveFailed = liveOutcomes ? liveOutcomes.filter(s => s.status === 'FAILED').length : null
  const liveEmpty = liveOutcomes ? liveOutcomes.filter(s => s.status === 'EMPTY').length : null
  const sitesOkDisplay = isRunning && liveOutcomes ? `${liveSucceeded}/${r.live_progress?.sites_total ?? liveOutcomes.length}` : `${r.sites_succeeded}/${r.sites_total}`

  return (
    <section className="view-section active">
      <div className="content-card">
        <SectionHeader
          title={`Run ${r.run_id.slice(0, 8)} -- ${r.pipeline_name}`}
          subtitle={`Trigger: ${r.trigger}${r.search_id ? ` | Search ID: ${r.search_id}` : ''}`}
          actions={
            <button className="btn btn-sm btn-outline" onClick={() => navigate('/ts/sources/pipelines')}>
              <i className="fa-solid fa-arrow-left"></i> Back to Pipelines
            </button>
          }
        />
        <div className="card-body">
          <div style={{ display: 'flex', gap: '16px', alignItems: 'center', flexWrap: 'wrap', marginBottom: '1rem' }}>
            <StatusChip status={r.status} />
            <span className="text-muted">Started: {fmtDate(r.started_at)}</span>
            <span className="text-muted">Finished: {fmtDate(r.finished_at)}</span>
            <span className="text-muted">Duration: {r.duration_seconds ?? '--'}s</span>
          </div>
          {r.status_message && <p style={{ marginBottom: '1rem' }}>{r.status_message}</p>}

          {isRunning && r.live_progress && (
            <div style={{ marginBottom: '1.5rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.85rem', marginBottom: '4px' }}>
                <span>
                  {r.live_progress.current_site ? `Crawling ${r.live_progress.current_site}...` : 'Working...'}
                  <i className="fa-solid fa-spinner fa-spin" style={{ marginLeft: '6px' }}></i>
                </span>
                <span className="text-muted">{r.live_progress.sites_attempted} / {r.live_progress.sites_total} sites attempted</span>
              </div>
              <div style={{ background: 'rgba(255,255,255,0.08)', borderRadius: '6px', height: '8px', overflow: 'hidden' }}>
                <div style={{
                  height: '100%', borderRadius: '6px', background: 'var(--accent-cyan, #06b6d4)',
                  width: `${Math.min(100, (r.live_progress.sites_attempted / Math.max(1, r.live_progress.sites_total)) * 100)}%`,
                  transition: 'width 0.4s ease',
                }}></div>
              </div>
              {liveOutcomes && (
                <p style={{ fontSize: '0.8rem', marginTop: '6px' }}>
                  <span style={{ color: 'var(--accent-green, #22c55e)' }}>{liveSucceeded} produced results</span>
                  {' · '}
                  <span className="text-muted">{liveEmpty} attempted, no new results</span>
                  {' · '}
                  <span style={{ color: 'var(--accent-red, #ef4444)' }}>{liveFailed} failed</span>
                  {' · '}
                  {/* liveOutcomes only ever contains domains with >=1 committed
                      CrawledURL row (see _compute_site_outcomes's GROUP BY) --
                      a site whose dispatch already finished (counted in
                      sites_attempted) but hasn't committed any rows yet (still
                      working via the generic-pipeline fallback, or genuinely
                      produced nothing) previously fell through the cracks:
                      "not yet attempted" was computed as sites_total minus
                      liveOutcomes.length instead of minus sites_attempted, so
                      it silently absorbed these in-progress sites too --
                      confirmed live 2026-08-28 (52 attempted, only 37 with any
                      outcome yet, but "not yet attempted" claimed 24 instead
                      of the correct 9). Split it into its own bucket instead
                      of hiding it. */}
                  <span className="text-muted">{Math.max(0, (r.live_progress.sites_attempted || 0) - liveOutcomes.length)} attempted, no data yet</span>
                  {' · '}
                  <span className="text-muted">{Math.max(0, (r.live_progress.sites_total || 0) - (r.live_progress.sites_attempted || 0))} not yet attempted</span>
                </p>
              )}
              <p className="text-muted" style={{ fontSize: '0.75rem', marginTop: '4px' }}>
                "Attempted" means dispatch finished for that site -- it does NOT mean the site produced results.
                See the success/empty/failed breakdown above, or the Sites table below, for real outcomes.
                One site fully finishes (discovery + extraction) before the attempted-counter advances -- a slow site can hold it steady for a while, that's expected.
              </p>
            </div>
          )}
          {isRunning && !r.live_progress && (
            <p className="text-muted" style={{ marginBottom: '1.5rem' }}>
              <i className="fa-solid fa-spinner fa-spin"></i> Running -- refreshing automatically...
            </p>
          )}

          <div className="metrics-grid" style={{ marginBottom: '1.5rem' }}>
            <div className="metric-card"><div className="metric-info"><span className="metric-label">Sites (ok/total)</span><h3 className="metric-val">{sitesOkDisplay}</h3></div></div>
            <div className="metric-card"><div className="metric-info"><span className="metric-label">URLs Matched</span><h3 className="metric-val">{r.urls_matched}</h3></div></div>
            <div className="metric-card"><div className="metric-info"><span className="metric-label">URLs Failed</span><h3 className="metric-val">{r.urls_failed}</h3></div></div>
            <div className="metric-card"><div className="metric-info"><span className="metric-label">Rows Synced</span><h3 className="metric-val">{r.rows_synced}</h3></div></div>
          </div>

          <h3 style={{ marginBottom: '0.5rem' }}>Warnings &amp; Errors</h3>
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '1.5rem' }}>
            {warningEntries.length === 0 && errorEntries.length === 0 && <span className="text-muted">None recorded.</span>}
            {warningEntries.map(([msg, count]) => (
              <Badge key={`w-${msg}`} status="pending" label={`${msg} (${count})`} />
            ))}
            {errorEntries.map(([msg, count]) => (
              <Badge key={`e-${msg}`} status="failed" label={`${msg} (${count})`} />
            ))}
          </div>

          <h3 style={{ marginBottom: '0.5rem' }}>Keyword Efficacy</h3>
          {keywordEntries.length === 0 ? (
            <p className="text-muted" style={{ marginBottom: '1.5rem' }}>No keyword-scoped matches recorded for this run.</p>
          ) : (
            <table className="data-table" style={{ marginBottom: '1.5rem' }}>
              <thead><tr><th>Keyword</th><th>Matches</th></tr></thead>
              <tbody>
                {keywordEntries.map(([kw, count]) => (
                  <tr key={kw} style={count === 0 ? { color: 'var(--accent-red)' } : undefined}>
                    <td>{kw}{count === 0 && <i className="fa-solid fa-triangle-exclamation" style={{ marginLeft: '6px' }}></i>}</td>
                    <td>{count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          <SystemOptimizationsBanner optimizations={r.system_optimizations} />

          <BatchExecutionGrid
            batches={batchCards}
            totalWebsites={allSites.length}
            selectedBatchNumber={selectedBatch}
            onSelectBatch={(bnum) => setSelectedBatch(bnum)}
            runLabel="Pipeline Run"
            runId={r.run_id}
          />

          <h3 style={{ marginBottom: '0.5rem' }}>
            Sites ({visibleSites.length}{selectedBatch !== null ? ` in Batch ${selectedBatch}` : ''})
          </h3>
          {isRunning && liveOutcomes && (
            <p className="text-muted" style={{ fontSize: '0.75rem', marginTop: '-0.25rem', marginBottom: '0.5rem' }}>
              Live, computed directly from crawled pages -- updates as the run progresses, not just at the end.
            </p>
          )}
          <table className="data-table" style={{ marginBottom: '1.5rem' }}>
            <thead>
              <tr>
                <th>Domain</th>
                <th>Batch</th>
                <th>Status</th>
                <th>Adapter</th>
                <th>Time / Limit</th>
                <th>New</th>
                <th>Updated</th>
                <th>Duplicates</th>
                <th>Reason &amp; System Action</th>
              </tr>
            </thead>
            <tbody>
              {visibleSites.length === 0 ? (
                <tr><td colSpan={9} className="text-center text-muted py-3">No per-site data yet.</td></tr>
              ) : visibleSites.map((s) => (
                <tr key={s.id ?? s.domain}>
                  <td><code>{s.domain}</code></td>
                  <td><span className="ts-batch-pill">B{s.batch_number || 2}</span></td>
                  <td><StatusChip status={s.status} /></td>
                  <td>{s.adapter_used || '-'}</td>
                  <td>{s.duration_seconds != null ? `${s.duration_seconds}s` : '—'} / {s.site_timeout_sec || 120}s</td>
                  <td style={{ color: (s.new_articles ?? s.urls_matched ?? 0) > 0 ? '#10b981' : 'inherit' }}>{s.new_articles ?? s.urls_matched ?? 0}</td>
                  <td>{s.updated_articles ?? 0}</td>
                  <td>{s.duplicates ?? 0}</td>
                  <td className="text-muted" style={{ fontSize: '0.8rem', maxWidth: '340px' }}>
                    <div>{s.reason_summary || s.error_message || (s.status === 'SUCCESS' ? 'Collected cleanly' : '-')}</div>
                    {Array.isArray(s.applied_optimizations) && s.applied_optimizations.length > 0 && (
                      <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap', marginTop: '3px' }}>
                        {s.applied_optimizations.map((opt) => (
                          <span key={opt} className="ts-fix-badge">{opt}</span>
                        ))}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>

          <h3 style={{ marginBottom: '0.5rem' }}>Log</h3>
          {log.loading && <p className="text-muted">Loading log...</p>}
          {log.error && <p className="text-muted">No log available for this run.</p>}
          {log.data && (
            <pre style={{
              background: 'rgba(0,0,0,0.3)', padding: '1rem', borderRadius: '8px',
              maxHeight: '400px', overflow: 'auto', fontSize: '0.75rem', lineHeight: '1.4',
            }}>
              {(log.data.lines || []).join('\n') || '(no matching log lines)'}
            </pre>
          )}
        </div>
      </div>
    </section>
  )
}
