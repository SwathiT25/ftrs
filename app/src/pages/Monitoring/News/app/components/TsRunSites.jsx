import { useState } from 'react'
import { api } from '../api'
import { useApi } from '../useApi'
import { StatusBadge } from './Status'
import { Loading, ErrorState } from './Primitives'
import { formatDateTime } from './RelativeTime'

const FILTERS = [
  ['ALL', 'All'], ['SUCCESS', 'Got articles'], ['EMPTY', 'No new articles'], ['FAILED', 'Failed'], ['IN_PROGRESS', 'Crawling now'], ['REMAINING', 'Not reached'],
]

const OUTCOME_LABEL = { SUCCESS: 'Got articles', EMPTY: 'No new articles', IN_PROGRESS: 'Crawling now', REMAINING: 'Not reached' }

/** Every website in one Trusted Source run: what finished, what failed and why, what is still running, what was never reached. */
export function TsRunSites({ runId }) {
  const [filter, setFilter] = useState('ALL')
  const { data, loading, error } = useApi(() => api.websiteScraperRunSites(runId), [runId])
  if (loading) return <Loading />
  if (error) return <ErrorState message={error.message} />

  const rows = [
    ...data.sites,
    ...data.in_progress,
    ...data.remaining,
  ]
  const shown = rows.filter((r) => filter === 'ALL' || r.status === filter)
  const count = (k) => (k === 'ALL' ? rows.length : rows.filter((r) => r.status === k).length)

  return (
    <div>
      <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
        Expected {data.expected_sites} websites: every site that reported a result in the last few runs. “Not reached” websites had not started in this run.
      </div>
      <div className="flex flex-wrap gap-2 mt-3 mb-2" role="tablist" aria-label="Filter websites by outcome">
        {FILTERS.map(([k, label]) => (
          <button key={k} role="tab" aria-selected={filter === k} onClick={() => setFilter(k)} className="px-2.5 py-1 rounded-lg text-[12px] font-medium"
            style={{ background: filter === k ? 'var(--accent-soft)' : 'var(--surface)', color: filter === k ? 'var(--accent)' : 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}>
            {label} <span className="font-mono-data">{count(k)}</span>
          </button>
        ))}
      </div>
      <div className="overflow-x-auto rounded-lg" style={{ border: '1px solid var(--border-soft)', maxHeight: 380, overflowY: 'auto' }}>
        <table className="w-full text-left text-[12.5px]">
          <thead style={{ background: 'var(--bg-elevated)', color: 'var(--text-muted)', position: 'sticky', top: 0 }}>
            <tr>{['#', 'Website', 'Outcome', 'Why', 'Pages crawled', 'Matched', 'Took', 'Finished'].map((h) => <th key={h} className="px-3 py-2 font-medium whitespace-nowrap">{h}</th>)}</tr>
          </thead>
          <tbody>
            {shown.length === 0 && <tr><td colSpan={8} className="px-3 py-4" style={{ color: 'var(--text-muted)' }}>No websites in this group.</td></tr>}
            {shown.slice(0, 400).map((r, i) => (
              <tr key={r.site} style={{ borderTop: '1px solid var(--border-soft)' }}>
                <td className="px-3 py-2 font-mono-data text-right" style={{ color: 'var(--text-muted)' }}>{i + 1}</td>
                <td className="px-3 py-2 font-mono-data whitespace-nowrap">{r.site}</td>
                <td className="px-3 py-2 whitespace-nowrap"><StatusBadge status={r.status === 'SUCCESS' ? 'SUCCEEDED' : r.status} label={OUTCOME_LABEL[r.status]} /></td>
                <td className="px-3 py-2 max-w-[280px] truncate" title={r.note || ''} style={{ color: r.status === 'FAILED' ? 'var(--status-warning)' : 'var(--text-secondary)' }}>{r.reason || (r.status === 'REMAINING' ? 'Not reached yet' : r.status === 'IN_PROGRESS' ? 'Crawling now' : '—')}</td>
                <td className="px-3 py-2 font-mono-data">{r.crawled ?? '—'}</td>
                <td className="px-3 py-2 font-mono-data">{r.matched ?? '—'}</td>
                <td className="px-3 py-2 font-mono-data whitespace-nowrap">{r.seconds != null ? `${Math.round(r.seconds)} s` : '—'}</td>
                <td className="px-3 py-2 font-mono-data whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>{r.finished_at ? formatDateTime(r.finished_at) : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
