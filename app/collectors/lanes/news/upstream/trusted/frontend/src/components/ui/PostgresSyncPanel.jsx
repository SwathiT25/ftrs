import React from 'react'

function timeAgo(ts) {
  if (!ts) return null
  const diffSec = Math.floor((Date.now() - ts) / 1000)
  if (diffSec < 5) return 'just now'
  if (diffSec < 60) return `${diffSec}s ago`
  const diffMin = Math.floor(diffSec / 60)
  if (diffMin < 60) return `${diffMin}m ago`
  const diffHr = Math.floor(diffMin / 60)
  return `${diffHr}h ago`
}

/**
 * Displays the result of the last manual "Export to PostgreSQL" call
 * (backend already returns inserted/updated counts — this panel just keeps
 * that response visible in the UI instead of a one-off alert()) plus a
 * button to trigger another sync. Automatic incremental sync runs in the
 * background on the server; its live counters aren't exposed by the API,
 * so this panel only reports what a sync call actually returned.
 */
export default function PostgresSyncPanel({ syncInfo, onSync, syncing, disabled }) {
  return (
    <div className="content-card sync-panel-card">
      <div className="sync-panel-header">
        <div className="sync-panel-title">
          <i className="fa-solid fa-database"></i> PostgreSQL Sync
        </div>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          onClick={onSync}
          disabled={syncing || disabled}
        >
          {syncing ? (
            <><i className="fa-solid fa-circle-notch fa-spin"></i> Syncing…</>
          ) : (
            <><i className="fa-solid fa-rotate"></i> Sync Now</>
          )}
        </button>
      </div>

      {!syncInfo ? (
        <div className="sync-panel-empty">
          <i className="fa-solid fa-circle-info"></i>
          Waiting for next sync — no manual sync has been run yet for this crawl.
          Incremental sync also runs automatically in the background.
        </div>
      ) : syncInfo.error ? (
        <div className="sync-panel-row sync-panel-error">
          <i className="fa-solid fa-triangle-exclamation"></i>
          <span>Last sync failed: {syncInfo.error}</span>
        </div>
      ) : (
        <div className="sync-panel-stats">
          <div className="sync-stat">
            <span className="sync-stat-lbl">Last Sync</span>
            <span className="sync-stat-val">
              {syncInfo.inserted} new, {syncInfo.updated} updated
            </span>
          </div>
          <div className="sync-stat">
            <span className="sync-stat-lbl">Total Exported (this run)</span>
            <span className="sync-stat-val">{syncInfo.totalExported}</span>
          </div>
          <div className="sync-stat">
            <span className="sync-stat-lbl">When</span>
            <span className="sync-stat-val sync-stat-val-muted">{timeAgo(syncInfo.ts)}</span>
          </div>
        </div>
      )}
    </div>
  )
}