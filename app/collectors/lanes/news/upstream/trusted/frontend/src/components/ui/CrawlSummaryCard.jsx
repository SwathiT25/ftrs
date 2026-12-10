import React from 'react'
import { formatRuntime } from '../../utils/crawlProgress'

function SummaryRow({ label, value }) {
  return (
    <div className="summary-row">
      <span className="summary-row-lbl">{label}</span>
      <span className="summary-row-val">{value}</span>
    </div>
  )
}

/**
 * Shown once a crawl reaches a terminal state (completed/failed/stopped).
 * Every value here is sourced directly from search_meta / the loaded result
 * rows / the last Postgres sync response — nothing is invented.
 */
export default function CrawlSummaryCard({ meta, keyword, sourceLabel, breakdown, syncInfo }) {
  if (!meta) return null

  const statusLabel = {
    completed: 'Completed',
    failed: 'Failed',
    stopped: 'Stopped'
  }[meta.status] || meta.status

  return (
    <div className="content-card summary-card">
      <div className="summary-card-header">
        <i className={meta.status === 'completed' ? 'fa-solid fa-circle-check color-summary-ok' : 'fa-solid fa-triangle-exclamation color-summary-warn'}></i>
        <h3>Crawl {statusLabel}</h3>
      </div>

      <div className="summary-grid">
        <SummaryRow label="Website / Source" value={sourceLabel} />
        <SummaryRow label="Keyword(s)" value={keyword || '(none — scrape all)'} />
        <SummaryRow label="Total Runtime" value={formatRuntime(meta.created_at, meta.updated_at)} />
        <SummaryRow label="Article URLs Found" value={meta.total_urls_found ?? 0} />
        <SummaryRow label="Pages Crawled" value={meta.total_urls_crawled ?? 0} />
        <SummaryRow label="Matches" value={meta.total_urls_matched ?? 0} />
        <SummaryRow label="Skipped" value={breakdown?.skipped ?? '—'} />
        <SummaryRow label="Failed Pages" value={breakdown?.failed ?? '—'} />
        <SummaryRow label="Duplicates" value={breakdown?.duplicates ?? '—'} />
        <SummaryRow label="Already in DB" value={breakdown?.alreadyInDb ?? '—'} />
        <SummaryRow
          label="Exported to PostgreSQL"
          value={syncInfo && !syncInfo.error ? `${syncInfo.inserted} new / ${syncInfo.updated} updated` : 'Not yet synced'}
        />
      </div>

      {breakdown?.isPartial && (
        <div className="summary-partial-note">
          <i className="fa-solid fa-circle-info"></i>
          Skipped / failed / duplicate counts are based on the {breakdown.loadedCount} result rows currently loaded in the UI, since the API returns results paginated.
        </div>
      )}

      {meta.error_message && (
        <div className="summary-error-note">
          <i className="fa-solid fa-triangle-exclamation"></i>
          {meta.error_message}
        </div>
      )}
    </div>
  )
}