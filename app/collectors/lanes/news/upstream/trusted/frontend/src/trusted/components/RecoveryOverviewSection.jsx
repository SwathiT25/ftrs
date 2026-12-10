import React, { useState } from 'react'
import { tsApi } from '../api/tsClient'
import { useApiResource } from '../hooks/useApiResource'

export default function RecoveryOverviewSection() {
  const recovery = useApiResource(() => tsApi.recoverySummary(), [], { pollInterval: 30000 })
  const [downloadingKey, setDownloadingKey] = useState(null)
  const [regenerating, setRegenerating] = useState(false)
  const [feedback, setFeedback] = useState(null)

  const data = recovery.data
  const kpis = data?.kpis || {}
  const categories = data?.stage2_categories || []
  const cycles = data?.cycle_history || []
  const reports = data?.reports || []
  const execCfg = data?.stage1_config || {}

  const handleRegenerate = async () => {
    if (regenerating) return
    setRegenerating(true)
    setFeedback({ type: 'info', message: 'Regenerating all 5 Excel workbooks from live telemetry...' })
    try {
      const res = await tsApi.regenerateRecoveryReports()
      setFeedback({ type: 'success', message: `All 5 Excel workbooks refreshed (${res?.generated_at_ist || 'IST'}).` })
      recovery.refetch()
    } catch (err) {
      setFeedback({ type: 'error', message: `Report regeneration failed: ${err?.message || 'Error'}` })
    } finally {
      setRegenerating(false)
    }
  }

  const handleDownload = async (rep) => {
    if (downloadingKey) return
    setDownloadingKey(rep.key)
    try {
      await tsApi.downloadRecoveryReport(rep.key, rep.filename)
    } catch (err) {
      setFeedback({ type: 'error', message: `Download failed for ${rep.filename}: ${err?.message || 'Error'}` })
    } finally {
      setDownloadingKey(null)
    }
  }

  const metricCards = [
    { label: 'Total Monitored Websites', value: kpis.total_monitored ?? '—', color: '#06b6d4', sub: `Baseline Healthy: ${kpis.baseline_healthy ?? 121}` },
    { label: 'Current Healthy Websites', value: kpis.current_healthy ?? '—', color: '#10b981', sub: `${kpis.current_health_pct ?? 0}% overall (+${kpis.net_health_improvement_pct ?? 0} pp)` },
    { label: 'Verified Recovered (Stage 3)', value: kpis.recovered_count ?? '—', color: '#22c55e', sub: `${kpis.recovery_rate_pct ?? 0}% of 132 baseline failing` },
    { label: 'VPN Restricted (Stage 4)', value: kpis.vpn_restricted_count ?? '—', color: '#f59e0b', sub: execCfg.vpn_disabled ? 'Queue 2 Isolated (No VPN retries)' : 'VPN Active' },
    { label: 'CAPTCHA / Bot-Blocked', value: kpis.captcha_blocked_count ?? '—', color: '#ec4899', sub: 'No anti-bot bypass attempted' },
    { label: 'Under Investigation', value: kpis.under_investigation_count ?? '—', color: '#94a3b8', sub: `Permanent Dead/Robots: ${kpis.permanent_dead_or_disallowed_count ?? 0}` },
  ]

  return (
    <div className="content-card" style={{ marginBottom: '2rem' }}>
      <div className="card-header border-bottom" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.75rem', padding: '1rem 1.25rem' }}>
        <div>
          <h2 style={{ margin: 0, fontSize: '1.15rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <i className="fa-solid fa-heart-pulse" style={{ color: '#10b981' }} />
            Stages 1–5 Website Failure Recovery &amp; Excel Reporting
          </h2>
          <div className="text-muted" style={{ fontSize: '0.78rem', marginTop: '2px' }}>
            8-Hour Dynamic Scheduler ({data?.scheduler?.interval_hours || 8}h {data?.scheduler?.timezone || 'Asia/Kolkata'}) • Timeout: {execCfg.connect_timeout_seconds ?? 10}s/{execCfg.read_timeout_seconds ?? 25}s • Exponential Retries: {execCfg.max_site_retries ?? 3}x ({(execCfg.retry_backoff_schedule_seconds || [5, 10, 20]).join('/')}s) • Classification Coverage: {kpis.classification_coverage_pct ?? 100}%
          </div>
        </div>
        <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
          <button
            type="button"
            className="btn btn-sm btn-outline"
            onClick={() => recovery.refetch()}
            disabled={recovery.isFetching}
          >
            <i className={`fa-solid fa-arrows-rotate ${recovery.isFetching ? 'fa-spin' : ''}`} /> Refresh
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={handleRegenerate}
            disabled={regenerating}
            style={{ background: '#0ea5e9', borderColor: '#0ea5e9', color: '#fff', fontWeight: 600 }}
          >
            <i className={`fa-solid ${regenerating ? 'fa-spinner fa-spin' : 'fa-file-excel'}`} style={{ marginRight: '6px' }} />
            {regenerating ? 'Regenerating...' : 'Regenerate 5 Excel Reports'}
          </button>
        </div>
      </div>

      <div className="card-body" style={{ padding: '1.25rem', display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
        {feedback && (
          <div style={{
            padding: '10px 14px',
            borderRadius: '6px',
            fontSize: '0.82rem',
            background: feedback.type === 'error' ? 'rgba(239,68,68,0.12)' : feedback.type === 'success' ? 'rgba(16,185,129,0.12)' : 'rgba(6,182,212,0.12)',
            border: `1px solid ${feedback.type === 'error' ? 'rgba(239,68,68,0.35)' : feedback.type === 'success' ? 'rgba(16,185,129,0.35)' : 'rgba(6,182,212,0.35)'}`,
          }}>
            {feedback.message}
          </div>
        )}

        {/* Website Recovery Overview Cards */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(185px, 1fr))', gap: '0.75rem' }}>
          {metricCards.map((c) => (
            <div key={c.label} style={{ background: 'rgba(255,255,255,0.02)', padding: '0.85rem 1rem', borderRadius: '8px', border: '1px solid var(--border-subtle, rgba(255,255,255,0.08))' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase' }}>{c.label}</div>
              <div style={{ fontSize: '1.65rem', fontWeight: 800, color: c.color, marginTop: '4px' }}>{c.value}</div>
              <div style={{ fontSize: '0.73rem', color: 'var(--text-muted, #94a3b8)', marginTop: '2px' }}>{c.sub}</div>
            </div>
          ))}
        </div>

        {/* Two-column Stage 2 Classification Progress & Cycle Trend */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '1rem' }}>
          <div style={{ background: 'rgba(255,255,255,0.02)', borderRadius: '8px', border: '1px solid var(--border-subtle)', padding: '1rem' }}>
            <div style={{ fontSize: '0.85rem', fontWeight: 700, marginBottom: '0.65rem', display: 'flex', justifyContent: 'space-between' }}>
              <span>Stage 2 Baseline Classification ({kpis.baseline_failing ?? 132} Sites)</span>
              <span style={{ color: '#10b981' }}>{kpis.classification_coverage_pct ?? 100}% Classified</span>
            </div>
            <div style={{ maxHeight: '220px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '6px', fontSize: '0.78rem' }}>
              {categories.filter((c) => c.count > 0).map((c) => (
                <div key={c.category} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '4px 8px', background: 'rgba(255,255,255,0.02)', borderRadius: '4px' }}>
                  <span>{c.category}</span>
                  <strong>{c.count} ({c.pct_of_failing}%)</strong>
                </div>
              ))}
            </div>
          </div>

          <div style={{ background: 'rgba(255,255,255,0.02)', borderRadius: '8px', border: '1px solid var(--border-subtle)', padding: '1rem' }}>
            <div style={{ fontSize: '0.85rem', fontWeight: 700, marginBottom: '0.65rem' }}>
              Recent 8-Hour Execution Cycle Trend
            </div>
            <div style={{ maxHeight: '220px', overflowY: 'auto' }}>
              <table className="table" style={{ width: '100%', fontSize: '0.76rem' }}>
                <thead>
                  <tr>
                    <th>Started (IST)</th>
                    <th>Status</th>
                    <th style={{ textAlign: 'right' }}>OK / Total</th>
                    <th style={{ textAlign: 'right' }}>Matched</th>
                  </tr>
                </thead>
                <tbody>
                  {cycles.slice(0, 6).map((r) => (
                    <tr key={r.run_id}>
                      <td>{r.started_at_ist}</td>
                      <td>{r.status}</td>
                      <td style={{ textAlign: 'right' }}>{r.sites_succeeded} / {r.sites_total}</td>
                      <td style={{ textAlign: 'right' }}>{r.urls_matched}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        {/* 5 Automated Excel Report Downloads */}
        <div>
          <div style={{ fontSize: '0.85rem', fontWeight: 700, marginBottom: '0.65rem' }}>
            <i className="fa-solid fa-file-excel" style={{ color: '#22c55e', marginRight: '6px' }} />
            Stage 1–5 Automated Excel Workbooks (<code>failure_recovery_reports/</code>)
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '0.75rem' }}>
            {reports.map((rep) => (
              <div key={rep.key} style={{ background: 'rgba(255,255,255,0.02)', borderRadius: '8px', border: '1px solid var(--border-subtle)', padding: '0.85rem', display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: '8px' }}>
                <div>
                  <div style={{ fontSize: '0.72rem', fontWeight: 700, color: 'var(--accent-cyan)', textTransform: 'uppercase' }}>{rep.stage}</div>
                  <div style={{ fontSize: '0.88rem', fontWeight: 700, marginTop: '2px' }}>{rep.filename}</div>
                  <div className="text-muted" style={{ fontSize: '0.74rem', marginTop: '4px', lineHeight: 1.35 }}>{rep.description}</div>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '4px' }}>
                  <span className="text-muted" style={{ fontSize: '0.72rem' }}>
                    {rep.exists ? `${Math.max(1, Math.round((rep.size_bytes || 0) / 1024))} KB` : 'Pending build'}
                  </span>
                  <button
                    type="button"
                    className="btn btn-xs btn-outline"
                    onClick={() => handleDownload(rep)}
                    disabled={Boolean(downloadingKey)}
                  >
                    <i className={`fa-solid ${downloadingKey === rep.key ? 'fa-spinner fa-spin' : 'fa-download'}`} style={{ marginRight: '5px' }} />
                    Download .xlsx
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
