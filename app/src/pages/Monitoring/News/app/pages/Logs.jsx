import { useParams } from 'react-router-dom'
import { useState } from 'react'
import { useApi } from '../useApi'
import { useSourceKey } from '../useSourceKey'
import { SOURCE_CONFIG } from '../sourceConfig'
import { PageHeader, Loading, ErrorState, EmptyState } from '../components/Primitives'
import { StatusBadge } from '../components/Status'
import { formatDateTime } from '../components/RelativeTime'
import { RunDetail } from '../components/RunDetail'

const SEVERITIES = ['', 'ERROR', 'WARNING', 'INFO']

export default function Logs() {
  const sourceKey = useSourceKey()
  const cfg = SOURCE_CONFIG[sourceKey]
  const [severity, setSeverity] = useState('')
  const [search, setSearch] = useState('')
  const [showRawFor, setShowRawFor] = useState(null)

  const { data, loading, error } = useApi(
    () => cfg.logs({ severity, search }),
    [sourceKey, severity, search],
    { pollMs: 20000 }
  )

  return (
    <div>
      <PageHeader
        title={`${cfg.name} Logs`}
        subtitle="Plain-language explanations for every pipeline event. Raw technical detail is available per line."
      />

      <div className="flex flex-wrap gap-3 mb-5">
        <select
          value={severity}
          onChange={(e) => setSeverity(e.target.value)}
          className="rounded-lg px-3 py-2 text-[13px]"
          style={{ background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }}
        >
          {SEVERITIES.map((s) => (
            <option key={s} value={s}>{s === '' ? 'All severities' : s}</option>
          ))}
        </select>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search logs…"
          className="flex-1 min-w-[220px] rounded-lg px-3 py-2 text-[13px]"
          style={{ background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }}
        />
      </div>

      {loading && <Loading />}
      {error && <ErrorState message={error.message} />}

      {data && (
        <>
          <div className="text-[12.5px] mb-3" style={{ color: 'var(--text-muted)' }}>
            Showing {Math.min(data.total, data.entries.length)} of {data.total} log entries.
          </div>

          {data.warnings?.length > 0 && (
            <div className="text-[12px] mb-3 rounded-lg px-3 py-2" style={{ color: 'var(--status-warning)', background: 'var(--surface)', border: '1px solid var(--border-soft)' }}>
              Some run logs could not be loaded: {data.warnings.join(' | ')}
            </div>
          )}

          {data.entries.length === 0 ? (
            <EmptyState title="No matching logs" message="Try a different severity filter or search term." />
          ) : (
            <div className="flex flex-col gap-1.5">
              {data.entries.map((entry, i) => (
                <LogRow
                  key={i}
                  entry={entry}
                  expanded={showRawFor === i}
                  onToggle={() => setShowRawFor(showRawFor === i ? null : i)}
                />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}

function LogRow({ entry, expanded, onToggle }) {
  const showToggle = (entry.raw && entry.raw !== entry.message) || !!entry.detail
  return (
    <div
      className="rounded-lg px-4 py-2.5"
      style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)' }}
    >
      <div className="flex items-start gap-3">
        <StatusBadge status={entry.level} subtle />
        <div className="flex-1 min-w-0">
          <div className="flex items-baseline gap-2 flex-wrap">
            <span className="text-[12px] font-medium" style={{ color: 'var(--text-secondary)' }}>{entry.pipeline}{entry.site ? ` · ${entry.site}` : ''}</span>
            <span className="text-[11.5px] font-mono-data" style={{ color: 'var(--text-muted)' }}>
              {formatDateTime(entry.ts)}
            </span>
          </div>
          <div className="text-[13.5px] mt-0.5">{entry.message}</div>
          {showToggle && (
            <button onClick={onToggle} className="text-[11.5px] mt-1 underline" style={{ color: 'var(--text-muted)' }}>
              {expanded ? 'Hide run detail' : (entry.detail ? 'Show run detail' : 'Show technical details')}
            </button>
          )}
          {expanded && entry.detail && <RunDetail detail={entry.detail} />}
          {expanded && (
            <pre
              className="text-[11.5px] font-mono-data mt-2 p-2.5 rounded-md overflow-x-auto whitespace-pre-wrap"
              style={{ background: 'var(--bg-sunken, var(--bg-elevated))', color: 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}
            >
              {entry.raw}
            </pre>
          )}
        </div>
      </div>
    </div>
  )
}
