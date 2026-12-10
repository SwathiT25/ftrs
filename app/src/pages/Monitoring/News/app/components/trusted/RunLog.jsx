import { useState } from 'react'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { Loading, ErrorState } from '../Primitives'
import { SearchInput } from '../ui/SearchInput'
import { FilterChips } from '../ui/FilterChips'
import { Link } from '../../nav'
import { formatISTTime } from '../RelativeTime'

const LEVEL = { ERROR: 'var(--status-critical)', WARNING: 'var(--status-warning)', INFO: 'var(--text-muted)' }

/** The log lines of one run (runId) or of one calendar day (date), with a level filter and a text search. */
export function RunLog({ runId, date, source, runLink }) {
  const [level, setLevel] = useState('')
  const [text, setText] = useState('')
  const [applied, setApplied] = useState('')
  const { data, loading, error } = useApi(() => (date ? (source ? api.workspaceDayLog(source, date, { level, search: applied, limit: 200 }) : api.websiteScraperDayLog(date, { level, search: applied, limit: 200 })) : api.websiteScraperRunLog(runId, { level, search: applied, limit: 200 })), [runId, date, source, level, applied], { pollMs: date ? 30000 : 0 })
  return (
    <div>
      <div className="flex items-center gap-3 flex-wrap mb-3">
        <FilterChips label="Level" value={level} set={setLevel} options={[['', 'All'], ['ERROR', 'Errors'], ['WARNING', 'Warnings']]} />
        <SearchInput className="w-[260px]" value={text} onChange={(v) => { setText(v); if (!v) setApplied('') }} onSubmit={() => setApplied(text)} placeholder="Search these lines (press Enter)" />
      </div>
      {loading && !data && <Loading />}
      {error && !data && <ErrorState message={error.message} />}
      {data && (
        <div className="rounded-lg overflow-auto" style={{ border: '1px solid var(--border-soft)', maxHeight: 420, background: 'var(--bg-sunken, var(--bg-elevated))' }}>
          {data.entries.length === 0 && <div className="p-4 text-[13px]" style={{ color: 'var(--text-muted)' }}>No log lines match.</div>}
          {data.entries.map((e, i) => (
            <div key={i} className="flex gap-3 px-3 py-1.5 text-[12px] font-mono-data" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
              <span className="shrink-0" style={{ color: 'var(--text-muted)' }}>{formatISTTime(e.ts)}</span>
              <span className="shrink-0 w-[58px]" style={{ color: LEVEL[e.level] || LEVEL.INFO }}>{e.level}</span>
              <span style={{ color: 'var(--text-secondary)' }} className="break-words min-w-0 flex-1">{e.message}</span>
              {date && e.run_id && <Link to={runLink ? runLink(e.run_id) : `/website-scraper/runs/${e.run_id}`} className="shrink-0 underline" style={{ color: 'var(--text-muted)' }} title="Open this run">{e.run_id.slice(0, 6)}</Link>}
            </div>
          ))}
          {data.entries.length >= 200 && <div className="px-3 py-2 text-[11.5px]" style={{ color: 'var(--text-muted)' }}>Showing the newest 200 lines. Search to narrow them down.</div>}
        </div>
      )}
    </div>
  )
}
