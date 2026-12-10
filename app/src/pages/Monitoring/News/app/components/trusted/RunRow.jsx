import { Link } from '../../nav'
import { ResultChip } from '../new/Chips'
import { StackBar } from '../StackBar'
import { formatISTTime } from '../RelativeTime'
import { RESULT, duration } from '../../plain'

export const WEBSITE_LABELS = { success: 'Got articles', empty: 'No new articles', failed: 'Failed', in_progress: 'Crawling now', remaining: 'Not reached' }

/** The website outcome bar for one Trusted Source run (a row from /day). */
export function websiteBreakdown(run) {
  return {
    unit: 'websites', labels: WEBSITE_LABELS, success: run.sites_success || 0, empty: run.sites_empty || 0, failed: run.sites_failed || 0,
    in_progress: run.sites_in_progress || 0, remaining: run.sites_remaining || 0, total: run.expected_sites || run.sites_total || 0,
  }
}

/** One run in a day's list: when, how it went, which websites worked, how many new articles, how long. Opens the run. */
export function RunRow({ run }) {
  const meta = RESULT[run.result] || RESULT.FAILED
  return (
    <Link to={`/website-scraper/runs/${run.run_id}`} className="rounded-xl px-5 py-3 block hover:brightness-110" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', borderLeft: `3px solid ${meta.color}` }}>
      <div className="flex items-center gap-3 flex-wrap">
        <span className="text-[15px] font-semibold font-mono-data w-[78px]">{formatISTTime(run.started_at)}</span>
        <ResultChip result={run.result} size="sm" />
        <span className="text-[12.5px] ml-auto font-mono-data" style={{ color: 'var(--text-secondary)' }}>
          {run.new_articles.toLocaleString()} new article{run.new_articles === 1 ? '' : 's'} · {run.result === 'RUNNING' ? 'running for ' : ''}{duration(run.duration_seconds)}
        </span>
      </div>
      <div className="mt-2.5 grid gap-x-6 gap-y-1 md:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)] items-center">
        <div className="text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>{run.status_message}</div>
        <StackBar data={websiteBreakdown(run)} compact height={8} />
      </div>
    </Link>
  )
}
