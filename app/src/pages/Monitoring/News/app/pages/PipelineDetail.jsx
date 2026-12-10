import { useParams } from 'react-router-dom'
import { Link } from '../nav'
import { useState } from 'react'
import { useApi } from '../useApi'
import { useSourceKey } from '../useSourceKey'
import { SOURCE_CONFIG } from '../sourceConfig'
import { PageHeader, Loading, ErrorState, Card, EmptyState, MetricTile } from '../components/Primitives'
import { StatusBadge, statusMeta } from '../components/Status'
import { formatDateTime } from '../components/RelativeTime'
import { UptimeStrip, UptimeLabel } from '../components/UptimeStrip'
import { StackBar } from '../components/StackBar'
import { TsRunSites } from '../components/TsRunSites'
import { GdeltRunSteps } from '../components/GdeltRunSteps'

export default function PipelineDetail() {
  const { pipelineKey } = useParams()
  const sourceKey = useSourceKey()
  const [shown, setShown] = useState(10)
  const cfg = SOURCE_CONFIG[sourceKey]
  const { data, loading, error } = useApi(
    () => cfg.pipelineDetail(pipelineKey),
    [sourceKey, pipelineKey],
    { pollMs: 30000 }
  )

  if (loading) return <Loading />
  if (error) return <ErrorState message={error.message} />

  return (
    <div>
      <div className="mb-4">
        <Link to={`/${sourceKey}/pipelines`} className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
          ← All {cfg.name} pipelines
        </Link>
      </div>

      <PageHeader
        title={data.label}
        subtitle={data.status.reason}
        right={<StatusBadge status={data.status.status} />}
      />

      {sourceKey === 'gdelt' && data.monitoring && <GdeltDetailSnapshot monitoring={data.monitoring} pipelineKey={pipelineKey} />}

      <div className="mb-6 flex flex-wrap gap-x-8 gap-y-3 text-[13px]">
        <Stat label="Total runs recorded" value={data.total_runs ?? '—'} />
        <Stat label="Cadence" value={data.status.cadence} />
        <Stat
          label={data.status.stopped_since ? 'Inactive since' : 'Last activity'}
          value={data.status.stopped_since ? formatDateTime(data.status.stopped_since) : (data.status.last_activity ? formatDateTime(data.status.last_activity) : '—')}
        />
        {data.status.uptime_percent != null && (
          <div>
            <div className="text-[11.5px] mb-0.5" style={{ color: 'var(--text-muted)' }}>Uptime (last 30 runs)</div>
            <UptimeLabel percent={data.status.uptime_percent} />
          </div>
        )}
        {data.status.last_success && data.status.status !== 'RUNNING' && (
          <Stat label="Last successful run" value={formatDateTime(data.status.last_success)} />
        )}
        {data.status.hours_since_activity != null && data.status.stopped_since && (
          <Stat label="Inactive for" value={`${data.status.hours_since_activity.toFixed(1)}h`} accent="var(--status-critical)" />
        )}
        {data.status.chronic_failure && (
          <Stat label="Pattern" value="Chronic — sustained across recent runs" accent="var(--status-warning)" />
        )}
      </div>

      {data.status.run_strip && (
        <Card className="mb-6">
          <div className="flex items-center justify-between mb-2.5">
            <div className="text-[12.5px] font-medium" style={{ color: 'var(--text-secondary)' }}>
              Run history — last {data.status.run_strip.length} checks
            </div>
            <UptimeLabel percent={data.status.uptime_percent} />
          </div>
          <UptimeStrip bars={data.status.run_strip} height={28} />
        </Card>
      )}

      <div className="text-[15px] font-semibold mb-3">Run history</div>

      {(!data.recent_runs || data.recent_runs.length === 0) ? (
        <EmptyState title={data.total_runs == null ? 'Detailed run history unavailable' : 'No runs recorded'} message={data.total_runs == null ? 'The latest pipeline summary is available, but detailed historical runs were not returned by the API.' : "This pipeline hasn't logged any activity yet."} />
      ) : (
        <div className="flex flex-col gap-3">
          {data.recent_runs.slice(0, shown).map((run, i) => (
            <RunCard key={run.run_id || i} run={run} sourceKey={sourceKey} />
          ))}
          {data.recent_runs.length > shown && (
            <button onClick={() => setShown((n) => n + 20)} className="text-[12.5px] py-2 rounded-lg" style={{ background: 'var(--surface)', color: 'var(--accent)', border: '1px solid var(--border-soft)' }}>
              Show older runs ({data.recent_runs.length - shown} more)
            </button>
          )}
        </div>
      )}
    </div>
  )
}

function GdeltDetailSnapshot({ monitoring, pipelineKey }) {
  const latest = monitoring.latest?.[pipelineKey === 'trusted_scraping' ? 'trusted' : 'daily']
  const summary = monitoring.latest?.daily_summary || {}
  const scrape = pipelineKey === 'trusted_scraping'
    ? { ...(latest || {}) , ...{ done: latest?.outcome_counts?.DONE || 0, failed: latest?.outcome_counts?.FAILED || 0, pending: latest?.outcome_counts?.PENDING || 0, total: Object.values(latest?.outcome_counts || {}).reduce((a,b)=>a+b,0) } }
    : (summary.scrape || {})
  return (
    <div className="mb-6">
      <div className="grid grid-cols-2 md:grid-cols-3 gap-3 mb-4">
        <MetricTile label="Processed" value={fmt(latest?.processed_articles ?? summary.records_received)} sub="Records in latest evidence" />
        <MetricTile label="Scraped / indexed" value={fmt(scrape.done ?? latest?.index_stats?.indexed ?? latest?.index_stats?.articles)} sub="Successful items" accent="var(--status-healthy)" />
        <MetricTile label="No usable text" value={fmt(scrape.pending ?? latest?.active_urls_pending)} sub="Pages that came back empty, after the retry" />
      </div>
    </div>
  )
}

function fmt(v) {
  return v == null ? '—' : Number(v).toLocaleString()
}
function formatDuration(s) {
  if (s == null) return '—'
  return s < 60 ? `${Number(s).toFixed(1)}s` : `${Math.floor(s/60)}m ${Math.round(s%60)}s`
}

function Stat({ label, value, accent }) {
  return (
    <div>
      <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>{label}</div>
      <div className="font-mono-data text-[13.5px] mt-0.5" style={{ color: accent || 'var(--text-primary)' }}>{value}</div>
    </div>
  )
}

function RunCard({ run, sourceKey }) {
  const [expanded, setExpanded] = useState(false)
  const meta = statusMeta(run.status)

  const isGdelt = sourceKey === 'gdelt'
  const isTs = sourceKey === 'website-scraper' && run.sites_total !== undefined

  return (
    <Card style={{ borderLeft: `3px solid ${meta.color}` }}>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5 mb-1">
            <StatusBadge status={run.status} />
            <span className="text-[12.5px] font-mono-data" style={{ color: 'var(--text-muted)' }}>
              {formatDateTime(run.started_at)} → {run.finished_at ? formatDateTime(run.finished_at) : 'in progress'}
            </span>
          </div>

          {isTs && <TsRunSummary run={run} />}

          {!isGdelt && !isTs && (
            <div className="text-[13.5px]" style={{ color: 'var(--text-secondary)' }}>
              {run.rows_new == null ? 'Item count unavailable' : `${run.rows_new} new item${run.rows_new === 1 ? '' : 's'} found`}
              {run.friendly_warnings?.length > 0 && ` · ${run.friendly_warnings.length} item(s) needed a closer look`}
            </div>
          )}

          {isGdelt && (
            <GdeltRunSummary run={run} />
          )}
        </div>

        {true && (
          <button
            onClick={() => setExpanded((e) => !e)}
            className="text-[12px] px-3 py-1.5 rounded-md shrink-0"
            style={{ background: 'var(--surface-hover)', color: 'var(--text-secondary)' }}
          >
            {expanded ? 'Hide details' : 'Show details'}
          </button>
        )}
      </div>

      {expanded && (
        <div className="mt-4 pt-4" style={{ borderTop: '1px solid var(--border-soft)' }}>
          {isTs ? <TsRunTimeline run={run} /> : <RunTimeline run={run} isGdelt={isGdelt} />}
          {isTs && <TsRunSites runId={run.run_id} />}
          {isGdelt && run.run_id && <GdeltRunSteps runId={run.parent_run_id || run.run_id} />}
          {!isGdelt && !isTs && <SatpRunDetails run={run} />}
          {isGdelt && <GdeltRunDetails run={run} />}
        </div>
      )}
    </Card>
  )
}


const GDELT_STAGES = {
  ingest_exit: 'GDELT ingestion',
  scrape_exit: 'URL scraping',
  publication_exit: 'Publication metadata',
  index_bootstrap_exit: 'OpenSearch bootstrap',
  opensearch_exit: 'OpenSearch indexing',
  trusted_pipeline_exit: 'Article scraping',
  retry_scrape_exit: 'Retry URL scraping',
  retry_opensearch_exit: 'Retry OpenSearch indexing',
  log_archive_exit: 'Log archive',
}

function durationText(a, b) {
  if (!a || !b) return '—'
  const s = Math.max(0, Math.round((new Date(b) - new Date(a)) / 1000))
  if (s < 60) return `${s} s`
  return `${Math.floor(s / 60)} min ${s % 60} s`
}

function RunTimeline({ run, isGdelt }) {
  const rows = []
  rows.push(['Started', run.started_at ? formatDateTime(run.started_at) : '—'])
  rows.push(['Finished', run.finished_at ? formatDateTime(run.finished_at) : 'in progress'])
  rows.push(['Run duration', durationText(run.started_at, run.finished_at)])

  let stages = []
  if (isGdelt) {
    const exits = run.exits || {
      scrape_exit: run.scrape_exit,
      publication_exit: run.publication_exit,
      opensearch_exit: run.opensearch_exit,
    }
    stages = Object.entries(exits)
      .filter(([, v]) => v !== undefined && v !== null)
      .map(([k, v]) => ({ name: GDELT_STAGES[k] || k, code: v, ok: Number(v) === 0 }))
  }
  const stopped = stages.find((s) => !s.ok)

  let reason = null
  if (isGdelt) {
    if (run.status === 'FAILED') {
      reason = stopped
        ? `This run stopped at the "${stopped.name}" stage (exit code ${stopped.code}). Later stages may also show non-zero codes because they depend on it.`
        : 'This run failed. No stage exit code was recorded for it.'
    } else if (run.status === 'PARTIAL') {
      reason = 'The run finished without a crash in ingestion and scraping, but a later stage returned a non-zero exit code.'
    } else if (run.status === 'SUCCESS') {
      reason = 'All stages exited with code 0.'
    }
  } else {
    const w = (run.warnings || []).length
    const e = (run.errors || []).length
    if (run.status === 'FAILED') reason = `Marked Failed because ${e} error line(s) were logged during this run.`
    else if (run.status === 'PARTIAL') reason = `Marked Partial because ${w} warning line(s) were logged during this run. Partial does not mean nothing was saved: ${run.rows_new ?? 0} new item(s) were found in the same run.`
    else reason = 'Marked Success because no warning or error lines were logged during this run.'
    if (run.rows_new === 0) {
      reason += w > 0
        ? ` 0 new items: the warnings below explain what was not found.`
        : ' 0 new items: no warnings or errors were logged, so the source had nothing new since the previous check, or every item was already saved. The log does not record duplicates separately.'
    }
  }

  const events = [...(run.warnings || []).map((x) => ({ ...x, level: 'WARNING' })), ...(run.errors || []).map((x) => ({ ...x, level: 'ERROR' }))]
    .sort((a, b) => String(a.ts).localeCompare(String(b.ts)))

  return (
    <div className="mb-4">
      <div className="text-[12.5px] font-medium mb-2" style={{ color: 'var(--text-secondary)' }}>Run timeline and reason</div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
        {rows.map(([k, v]) => <Stat key={k} label={k} value={v} />)}
        {!isGdelt && <Stat label="New items found" value={run.rows_new ?? '—'} />}
        {!isGdelt && <Stat label="Warnings / errors" value={`${(run.warnings || []).length} / ${(run.errors || []).length}`} />}
      </div>
      {reason && <div className="text-[13px] mb-3" style={{ color: 'var(--text-secondary)' }}>{reason}</div>}
      {stages.length > 0 && (
        <div className="mb-3">
          <div className="text-[11.5px] mb-1" style={{ color: 'var(--text-muted)' }}>Stages (exit code 0 = finished OK)</div>
          <div className="flex flex-col gap-1">
            {stages.map((s) => (
              <div key={s.name} className="flex items-center gap-2 text-[12.5px] font-mono-data">
                <StatusBadge status={s.ok ? 'SUCCESS' : 'FAILED'} subtle />
                <span>{s.name}</span>
                <span style={{ color: 'var(--text-muted)' }}>exit {s.code}</span>
                {stopped && s.name === stopped.name && <span style={{ color: 'var(--status-critical)' }}>stopped here</span>}
              </div>
            ))}
          </div>
        </div>
      )}
      {isGdelt && run.scraping && (run.scraping.start_time || run.scraping.end_time) && (
        <div className="text-[12.5px] font-mono-data mb-3" style={{ color: 'var(--text-secondary)' }}>
          Scraping: {run.scraping.start_time ? formatDateTime(run.scraping.start_time) : '—'} to {run.scraping.end_time ? formatDateTime(run.scraping.end_time) : '—'}
          {run.scraping.duration_s != null && ` (${formatDuration(run.scraping.duration_s)})`}
        </div>
      )}
      {events.length > 0 && (
        <div>
          <div className="text-[11.5px] mb-1" style={{ color: 'var(--text-muted)' }}>Events logged in this run (time, message)</div>
          <div className="flex flex-col gap-1">
            {events.slice(0, 40).map((ev, i) => (
              <div key={i} className="text-[12px] font-mono-data flex gap-2">
                <span style={{ color: 'var(--text-muted)' }}>{ev.ts ? formatDateTime(ev.ts) : ''}</span>
                <span style={{ color: statusMeta(ev.level).color }}>{ev.level}</span>
                <span className="break-all" style={{ color: 'var(--text-secondary)' }}>{ev.raw}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function TsRunSummary({ run }) {
  return (
    <div>
      <div className="text-[13.5px] mb-2" style={{ color: 'var(--text-secondary)' }}>{run.status_message}</div>
      <div className="max-w-[560px]">
        <StackBar data={{ unit: 'sites', success: run.sites_success, empty: run.sites_empty, failed: run.sites_failed, in_progress: run.sites_in_progress, remaining: run.sites_remaining, total: run.expected_sites || run.sites_total }} />
      </div>
    </div>
  )
}

function TsRunTimeline({ run }) {
  const items = [
    ['Started', formatDateTime(run.started_at)],
    ['Finished', run.finished_at ? formatDateTime(run.finished_at) : 'in progress'],
    ['Duration', formatDuration(run.duration_seconds)],
    ['Trigger', run.trigger || '—'],
    ['Pages crawled', fmt(run.urls_crawled)],
    ['Pages matched', fmt(run.urls_matched)],
    ['Pages failed', fmt(run.urls_failed)],
    ['Warnings / errors', `${run.warnings ?? '—'} / ${run.errors ?? '—'}`],
  ]
  return (
    <div className="mb-4">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
        {items.map(([k, v]) => <Stat key={k} label={k} value={v} />)}
      </div>
      {run.stop_reason && <div className="text-[12.5px] mb-3" style={{ color: 'var(--text-secondary)' }}><strong>Run record says:</strong> {run.stop_reason} {run.run_record_status ? `(status ${run.run_record_status})` : ''}</div>}
    </div>
  )
}

function GdeltRunSummary({ run }) {
  const daily = !!run.ingestion
  const counts = daily ? (run.scraping?.outcome_counts || {}) : (run.outcome_counts || {})
  const inserted = daily ? run.scraping?.inserted : run.inserted
  const first = run.scraping?.outcome_counts || {}
  const retry = run.retry_scraping?.outcome_counts || {}
  const final = Object.keys(retry).length ? retry : (daily ? first : counts)
  // Final result: a URL the retry pass recovered counts as a success. The bar, the sentence and the tiles all use these numbers.
  const bar = Object.keys(final).length ? { unit: 'URLs', labels: { remaining: 'No usable text' }, success: (daily ? (first.DONE || 0) : 0) + (final.DONE || 0), empty: (daily && retry.DONE != null ? first.SKIPPED || 0 : 0) + (final.SKIPPED || 0), empty_label: 'Skipped', failed: final.FAILED || 0, remaining: final.PENDING || 0,
    total: (daily ? (first.DONE || 0) + (retry.DONE != null ? first.SKIPPED || 0 : 0) : 0) + Object.values(final).reduce((a, b) => a + b, 0) } : null
  const total = bar ? bar.total : 0
  const failed = bar ? bar.failed : 0
  const done = bar ? bar.success : 0
  const recovered = daily ? (retry.DONE || 0) : 0
  if (run.status === 'FAILED') {
    return (
      <div className="text-[13.5px]" style={{ color: 'var(--text-secondary)' }}>
        Failed during <strong style={{ color: 'var(--text-primary)' }}>{run.root_cause_stage || 'the GDELT pipeline'}</strong>.
        {run.friendly_error && <> {run.friendly_error}</>}
      </div>
    )
  }
  return (
    <div className="text-[13.5px]" style={{ color: 'var(--text-secondary)' }}>
      {inserted != null ? `${Number(inserted).toLocaleString()} article(s) inserted` : `${Number(done).toLocaleString()} URL(s) completed`}
      {total > 0 && <> · {Number(done).toLocaleString()} URLs scraped</>}
      {(run.embed_error_type || run.friendly_embed_error) && <div className="mt-1" style={{ color: 'var(--status-warning)' }}>Indexing problem: {run.friendly_embed_error || run.embed_error_type}</div>}
      {bar && <div className="mt-2 max-w-[560px]"><StackBar data={bar} hide={daily ? ['failed'] : []} /></div>}
    </div>
  )
}

function SatpRunDetails({ run }) {
  return (
    <div className="flex flex-col gap-2">
      {run.friendly_warnings?.map((msg, i) => (
        <DetailLine key={`w${i}`} level="WARNING" message={msg} raw={run.warnings[i]?.raw} />
      ))}
      {run.friendly_errors?.map((msg, i) => (
        <DetailLine key={`e${i}`} level="ERROR" message={msg} raw={run.errors[i]?.raw} />
      ))}
    </div>
  )
}

function GdeltRunDetails({ run }) {
  const daily = !!run.ingestion
  const counts = daily ? (run.scraping?.outcome_counts || {}) : (run.outcome_counts || {})
  const ingestTotal = Object.values(run.ingestion || {}).reduce((a, v) => a + ((v && v.inserted) || 0), 0)
  return (
    <div className="flex flex-col gap-3">
      {run.status === 'FAILED' && (
        <DetailLine level="ERROR" message={run.friendly_error || `Run failed during ${run.root_cause_stage || 'the pipeline'}.`} raw={run.raw_error} rawIsTrace />
      )}
      {run.friendly_blocked_reasons?.map((msg, i) => (
        <DetailLine key={i} level="WARNING" message={msg} raw={run.blocked_reasons?.[i]} />
      ))}

      {daily && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <Stat label="GDELT records inserted" value={ingestTotal.toLocaleString()} />
          <Stat label="Unique URLs" value={run.scraping?.unique_urls?.toLocaleString() ?? '—'} />
          <Stat label="Already scraped" value={run.scraping?.already_in_db?.toLocaleString() ?? '—'} />
          <Stat label="To scrape" value={run.scraping?.to_scrape?.toLocaleString() ?? '—'} />
        </div>
      )}

      <div className="flex flex-col gap-1 text-[12.5px] font-mono-data" style={{ color: 'var(--text-secondary)' }}>
        <div className="flex flex-wrap gap-4"><span style={{ color: 'var(--text-muted)' }}>{daily ? 'First pass:' : 'Result:'}</span>{Object.entries(counts).filter(([k]) => !daily || k !== 'FAILED').map(([k, v]) => <span key={k}>{k === 'PENDING' ? 'NO USABLE TEXT' : k}: {Number(v).toLocaleString()}</span>)}</div>
        {daily && Object.keys(run.retry_scraping?.outcome_counts || {}).length > 0 && (
          <div className="flex flex-wrap gap-4"><span style={{ color: 'var(--text-muted)' }}>Retry of what was left:</span>{Object.entries(run.retry_scraping.outcome_counts).filter(([k]) => k !== 'FAILED').map(([k, v]) => <span key={k}>{k === 'PENDING' ? 'NO USABLE TEXT' : k}: {Number(v).toLocaleString()}</span>)}</div>
        )}
      </div>

    </div>
  )
}

function DetailLine({ level, message, raw, rawIsTrace }) {
  const [showRaw, setShowRaw] = useState(false)
  const meta = statusMeta(level)
  return (
    <div className="rounded-lg px-3 py-2" style={{ background: 'var(--bg-elevated)' }}>
      <div className="flex items-start gap-2">
        <StatusBadge status={level} subtle />
        <div className="text-[13px] flex-1">{message}</div>
      </div>
      {raw && (
        <button
          onClick={() => setShowRaw((s) => !s)}
          className="text-[11.5px] mt-1.5 underline"
          style={{ color: 'var(--text-muted)' }}
        >
          {showRaw ? 'Hide technical details' : 'Show technical details'}
        </button>
      )}
      {showRaw && (
        <pre
          className="text-[11.5px] font-mono-data mt-2 p-2.5 rounded-md overflow-x-auto whitespace-pre-wrap"
          style={{ background: 'var(--bg-sunken, var(--bg-elevated))', color: 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}
        >
          {raw}
        </pre>
      )}
    </div>
  )
}
