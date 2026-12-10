import { api } from '../api'
import { useApi } from '../useApi'
import { StatusBadge } from './Status'
import { StackBar } from './StackBar'
import { Loading, ErrorState } from './Primitives'
import { formatDateTime } from './RelativeTime'

const STEP_LABELS = {
  gdelt_download_load: 'Download & load GDELT files',
  scrape_gdelt_urls: 'Scrape article URLs',
  publication_metadata_inline: 'Publication metadata',
  opensearch_gdelt: 'Index into OpenSearch',
  retry_scrape_gdelt: 'Retry scrape (failed URLs)',
  retry_opensearch_gdelt: 'Retry OpenSearch indexing',
  trusted_subpipeline: 'Trusted articles sub-pipeline',
  log_archive: 'Archive logs',
  trusted_scrape: 'Scrape trusted URLs',
  trusted_opensearch: 'Index trusted articles',
}

const toBar = (rc) => rc && ({ unit: 'URLs', success: rc.DONE || 0, empty: rc.SKIPPED || 0, empty_label: 'Skipped', labels: { remaining: 'No usable text' }, failed: rc.FAILED || 0, remaining: rc.PENDING || 0, total: Object.values(rc).reduce((a, b) => a + b, 0) })

function StepTable({ steps, hideFailures = false }) {
  // GDELT's own screens do not show why individual URLs failed: drop that part of an error text.
  const shownError = (s) => (hideFailures && s.error && /ailure breakdown/.test(s.error) ? null : s.error)
  return (
    <div className="overflow-x-auto rounded-lg" style={{ border: '1px solid var(--border-soft)' }}>
      <table className="w-full text-left text-[12.5px]">
        <thead style={{ background: 'var(--bg-elevated)', color: 'var(--text-muted)' }}>
          <tr>{['Stage', 'Result', 'Exit', 'Took', 'Rows', hideFailures ? 'URLs: done / no usable text' : 'URLs: done / failed / no usable text', 'Error'].map((h) => <th key={h} className="px-3 py-2 font-medium whitespace-nowrap">{h}</th>)}</tr>
        </thead>
        <tbody>
          {steps.map((s, i) => (
            <tr key={i} style={{ borderTop: '1px solid var(--border-soft)' }}>
              <td className="px-3 py-2 whitespace-nowrap">{STEP_LABELS[s.step] || s.step}{s.retry_pass && <span style={{ color: 'var(--text-muted)' }}> · retry</span>}{s.attempt > 1 && <span style={{ color: 'var(--text-muted)' }}> · attempt {s.attempt}</span>}</td>
              <td className="px-3 py-2 whitespace-nowrap"><StatusBadge status={s.status} /></td>
              <td className="px-3 py-2 font-mono-data">{s.exit_code ?? '—'}</td>
              <td className="px-3 py-2 font-mono-data whitespace-nowrap">{s.seconds != null ? `${Math.round(s.seconds)} s` : '—'}</td>
              <td className="px-3 py-2 font-mono-data">{s.rows_affected != null ? Number(s.rows_affected).toLocaleString() : '—'}</td>
              <td className="px-3 py-2 min-w-[180px]">{s.result_counts ? <StackBar data={toBar(s.result_counts)} compact height={8} hide={hideFailures ? ['failed'] : []} /> : '—'}
                {s.result_counts && <div className="text-[11px] font-mono-data mt-1" style={{ color: 'var(--text-muted)' }}>{hideFailures ? `${s.result_counts.DONE || 0} / ${s.result_counts.PENDING || 0}` : `${s.result_counts.DONE || 0} / ${s.result_counts.FAILED || 0} / ${s.result_counts.PENDING || 0}`}</div>}</td>
              <td className="px-3 py-2 max-w-[300px] truncate" title={shownError(s) || ''} style={{ color: shownError(s) ? 'var(--status-warning)' : 'var(--text-muted)' }}>{shownError(s) || '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** Stage-by-stage timeline of one GDELT run, read from raw.gdelt_pipeline_steps. */
export function GdeltRunSteps({ runId, scope = 'gdelt' }) {
  const { data, loading, error } = useApi(() => api.gdeltRunSteps(runId), [runId])
  if (loading) return <Loading />
  if (error) return <div className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>Stage detail is not available: {error.message}</div>
  // GDELT's own screens show only GDELT's stages: the trusted-articles sub-pipeline is shown under Trusted Source.
  const steps = scope === 'gdelt' ? data.steps.filter((s) => s.step !== 'trusted_subpipeline') : data.steps
  const children = scope === 'gdelt' ? [] : data.children
  const breakdown = scope === 'gdelt' ? null : steps.flatMap((s) => (s.failure_breakdown ? [s] : [])).pop()
  return (
    <div className="mb-3">
      <div className="text-[12.5px] font-medium mb-2" style={{ color: 'var(--text-secondary)' }}>
        Stages of this run <span className="font-normal" style={{ color: 'var(--text-muted)' }}>· started {formatDateTime(data.run.started_at)}</span>
      </div>
      {steps.length > 0 && <StepTable steps={steps} hideFailures={scope === 'gdelt'} />}
      {breakdown && (
        <div className="text-[12px] mt-2 font-mono-data" style={{ color: 'var(--text-secondary)' }}>
          Why URLs failed: {Object.entries(breakdown.failure_breakdown).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`).join(' · ')}
        </div>
      )}
      {children.map((c) => (
        <div key={c.run_id} className="mt-3">
          <div className="flex items-center gap-2 text-[12.5px] mb-1.5"><StatusBadge status={c.status} subtle /> <span className="font-medium">{c.pipeline_name}</span></div>
          <StepTable steps={c.steps} />
        </div>
      ))}
    </div>
  )
}
