import { Link } from '../../nav'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { ExternalLink } from 'lucide-react'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { Drawer } from '../ui/Drawer'
import { ErrorState, Loading, MetricTile } from '../Primitives'
import { AXIS, GRID, TOOLTIP } from '../charts/common'
import { formatIST } from '../RelativeTime'
import { dayShort } from '../../dates'
import { duration } from '../../plain'

const OUTCOME = { SUCCESS: ['Got articles', 'var(--status-healthy)'], EMPTY: ['No new articles', 'var(--status-empty)'], FAILED: ['Failed', 'var(--status-critical)'] }
const nf = (v) => Number(v || 0).toLocaleString()

function crawlLine(site) {
  if (!site.crawl_requested_at) return 'No crawl has been asked for from the dashboard.'
  if (site.crawl_state === 'started') return `Crawl asked for ${formatIST(site.crawl_requested_at)}; the scraper started it ${formatIST(site.crawl_started_at)}.`
  return `Crawl asked for ${formatIST(site.crawl_requested_at)}; the scraper has not started it yet${site.crawl_stalled ? ' (waiting over 10 minutes: is the scraper running the database version?)' : '.'}`
}

function Body({ id, onOpenArticle }) {
  const { data, loading, error } = useApi(() => api.websiteScraperSourceDetails(id), [id], { pollMs: 30000 })
  if (loading && !data) return <Loading />
  if (error && !data) return <ErrorState message={error.message} />
  const { site, articles, history, summary } = data
  return (
    <div>
      <a href={site.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-[13px] underline font-mono-data mb-1" style={{ color: 'var(--accent)' }}>{site.url}<ExternalLink size={12} /></a>
      <div className="text-[12.5px] mb-4" style={{ color: 'var(--text-secondary)' }}>{site.enabled ? 'On' : 'Off'} · group {site.group} · {site.type} · {site.language} · added {formatIST(site.created_at)}</div>
      <div className="text-[12.5px] rounded-lg px-3 py-2 mb-5" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)' }}>{crawlLine(site)}</div>

      <div className="grid grid-cols-3 gap-3 mb-5">
        <MetricTile label="Articles stored" value={nf(articles.total)} sub={articles.last_scraped_at ? `last ${formatIST(articles.last_scraped_at)}` : 'none yet'} />
        <MetricTile label="Scrapes seen" value={nf(summary.runs_seen)} sub="last 30 days of the run log" />
        <MetricTile label="Failed" value={nf(summary.failed)} sub={`${nf(summary.ok)} got articles · ${nf(summary.empty)} nothing new`} accent={summary.failed ? 'var(--status-critical)' : undefined} />
      </div>

      <h3 className="text-[13.5px] font-semibold mb-2">New articles per day</h3>
      <div className="mb-5">
        <ResponsiveContainer width="100%" height={150}>
          <BarChart data={articles.per_day.map((p) => ({ ...p, label: dayShort(p.day) }))} margin={{ left: 0, right: 4 }}>
            <CartesianGrid stroke={GRID} vertical={false} />
            <XAxis dataKey="label" tick={AXIS} interval="preserveStartEnd" minTickGap={24} />
            <YAxis tick={AXIS} width={34} allowDecimals={false} />
            <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} formatter={(v) => [Number(v).toLocaleString(), 'New articles']} />
            <Bar dataKey="count" fill="var(--accent)" radius={[2, 2, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      </div>

      <div className="flex items-baseline justify-between mb-2">
        <h3 className="text-[13.5px] font-semibold">Newest articles</h3>
        <Link to={`/website-scraper/content?range=all&source=${encodeURIComponent(site.domain)}`} className="text-[12.5px]" style={{ color: 'var(--accent)' }}>See all {nf(articles.total)} in Content →</Link>
      </div>
      {articles.recent.length === 0 ? <div className="text-[13px] mb-5" style={{ color: 'var(--text-muted)' }}>No article stored for this website yet.</div> : (
        <div className="rounded-lg mb-5" style={{ border: '1px solid var(--border-soft)' }}>
          {articles.recent.map((a, i) => (
            <button key={a.id} type="button" onClick={() => onOpenArticle(a)} className="w-full text-left px-3 py-2 hover:brightness-125 flex gap-3" style={{ borderTop: i ? '1px solid var(--border-soft)' : 'none' }}>
              <span className="flex-1 min-w-0 truncate text-[13px]">{a.title || a.url}</span>
              <span className="text-[11.5px] font-mono-data shrink-0" style={{ color: 'var(--text-muted)' }}>{formatIST(a.scraped_at).replace(' IST', '')}</span>
            </button>
          ))}
        </div>
      )}

      <h3 className="text-[13.5px] font-semibold mb-2">Scraping history</h3>
      {history.length === 0 ? <div className="text-[13px]" style={{ color: 'var(--text-muted)' }}>No scrape of this website in the last 30 days of the run log yet.</div> : (
        <div className="overflow-x-auto rounded-lg" style={{ border: '1px solid var(--border-soft)' }}>
          <table className="w-full text-left text-[12.5px]">
            <thead style={{ color: 'var(--text-muted)' }}><tr>{['When (IST)', 'Result', 'Pages crawled', 'Matched', 'Took', 'Why'].map((h) => <th key={h} className="px-3 py-2 font-medium whitespace-nowrap">{h}</th>)}</tr></thead>
            <tbody>
              {history.map((h, i) => {
                const [label, color] = OUTCOME[h.status] || [h.status, 'var(--text-secondary)']
                return (
                  <tr key={`${h.run_id}-${i}`} style={{ borderTop: '1px solid var(--border-soft)' }}>
                    <td className="px-3 py-2 whitespace-nowrap font-mono-data"><Link to={`/website-scraper/runs/${h.run_id}`} className="underline" title="Open this run">{formatIST(h.at).replace(' IST', '')}</Link></td>
                    <td className="px-3 py-2 whitespace-nowrap" style={{ color }}>{label}</td>
                    <td className="px-3 py-2 font-mono-data">{nf(h.crawled)}</td>
                    <td className="px-3 py-2 font-mono-data">{nf(h.matched)}</td>
                    <td className="px-3 py-2 font-mono-data whitespace-nowrap">{duration(h.seconds)}</td>
                    <td className="px-3 py-2 max-w-[260px] truncate" title={h.note || ''} style={{ color: h.status === 'FAILED' ? 'var(--status-warning)' : 'var(--text-secondary)' }}>{h.reason || '—'}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

/** Everything about one added website: where its crawl request stands, how many articles it gave, and each scrape of it. */
export function SiteDetailDrawer({ site, onClose, onOpenArticle }) {
  return (
    <Drawer open={!!site} onClose={onClose} title={site ? (site.label || site.domain) : ''} width={720}>
      {site && <Body key={site.id} id={site.id} onOpenArticle={onOpenArticle} />}
    </Drawer>
  )
}
