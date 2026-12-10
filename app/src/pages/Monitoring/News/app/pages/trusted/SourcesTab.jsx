import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useCanEdit } from '../../canEdit'
import { AlertTriangle, ExternalLink, Pencil, Play, Plus, Trash2 } from 'lucide-react'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { EmptyState, ErrorState, Loading } from '../../components/Primitives'
import { FilterChips } from '../../components/ui/FilterChips'
import { SearchInput } from '../../components/ui/SearchInput'
import { Toggle } from '../../components/ui/Toggle'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { SiteFormDrawer } from '../../components/trusted/SiteFormDrawer'
import { SiteDetailDrawer } from '../../components/trusted/SiteDetailDrawer'
import { ArticleDrawer } from '../../components/trusted/ArticleDrawer'
import { RelativeTime, formatIST } from '../../components/RelativeTime'
import ManageTrusted from '../ManageTrusted'

const nf = (v) => Number(v || 0).toLocaleString()
const iconBtn = { color: 'var(--text-secondary)', border: '1px solid var(--border-soft)' }

// What a website's row says about it: a crawl that was asked for takes precedence until the scraper reports a result.
function statusOf(s) {
  if (!s.enabled) return { key: 'off', label: 'Off', color: 'var(--text-muted)', tip: 'Switched off: the scraper skips it.' }
  if (s.crawl_state === 'requested') {
    return s.crawl_stalled
      ? { key: 'waiting', label: 'Scraper hasn’t picked this up', color: 'var(--status-warning)', warn: true, tip: 'Saved over 10 minutes ago but the scraper has not started it. Is the scraper running the database-backed version?' }
      : { key: 'waiting', label: 'Waiting for the scraper', color: 'var(--status-running)', tip: 'The scraper reads new websites about once a minute.' }
  }
  const r = s.last_result
  const crawlingNow = s.crawl_state === 'started' && (!r || new Date(r.at) < new Date(s.crawl_started_at))
  if (crawlingNow) return { key: 'crawling', label: 'Crawling now', color: 'var(--status-running)', tip: 'The scraper started this website’s first crawl.' }
  if (!r) return { key: 'none', label: 'No run yet', color: 'var(--text-muted)', tip: 'No result in the last 3 days of the run log.' }
  if (r.status === 'FAILED') return { key: 'failed', label: 'Failed', color: 'var(--status-critical)', tip: r.reason || 'The last crawl failed.' }
  if (r.status === 'EMPTY') return { key: 'empty', label: 'No new articles', color: 'var(--status-empty)', tip: r.reason || 'Crawled, nothing new.' }
  return { key: 'ok', label: 'Got articles', color: 'var(--status-healthy)', tip: 'The last crawl saved articles.' }
}

const pretty = (key) => key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())
const groupLabel = (list, key) => { const l = (list || []).find((g) => g.key === key)?.label; return !l || l === key ? pretty(key) : l }
const FILTERS = [['all', 'All'], ['failed', 'Failing'], ['empty', 'No new articles'], ['waiting', 'Waiting for first crawl'], ['off', 'Off']]
const SORTS = { label: (a, b) => (a.label || a.domain).localeCompare(b.label || b.domain), articles: (a, b) => b.articles_total - a.articles_total, scraped: (a, b) => (b.last_scraped_at || '').localeCompare(a.last_scraped_at || '') }

function DbSources() {
  const canEdit = useCanEdit()
  const [params, setParams] = useSearchParams()
  const [tick, setTick] = useState(0)
  const reload = () => setTick((t) => t + 1)
  const sites = useApi(() => api.websiteScraperSources(), [tick], { pollMs: 20000 })
  const groups = useApi(() => api.websiteScraperGroups(), [tick])
  const store = useApi(() => api.websiteScraperStore(), [])
  const q = params.get('q') || ''
  const filter = params.get('show') || 'all'
  const group = params.get('group') || ''
  const sortKey = params.get('sort') || 'label'
  // Read the address bar, not the hook's copy: that copy is one render behind when two changes come in quick succession.
  const setParam = (k, v) => { const n = new URLSearchParams(window.location.search); if (v) n.set(k, v); else n.delete(k); setParams(n, { replace: true }) }

  const [form, setForm] = useState({ open: false, site: null })
  const [confirm, setConfirm] = useState(null)
  const [busyId, setBusyId] = useState(null)
  const [note, setNote] = useState(null)
  const [detail, setDetail] = useState(null)
  const [article, setArticle] = useState(null)
  const say = (text, bad = false) => { setNote({ text, bad }); setTimeout(() => setNote((n) => (n && n.text === text ? null : n)), 7000) }

  const all = sites.data?.sources || []
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return all
      .filter((s) => (!needle || `${s.label} ${s.url} ${s.domain}`.toLowerCase().includes(needle)) && (!group || s.group === group))
      .filter((s) => filter === 'all' || (filter === 'waiting' ? statusOf(s).key === 'waiting' || statusOf(s).key === 'crawling' : statusOf(s).key === filter))
      .sort(SORTS[sortKey] || SORTS.label)
  }, [all, q, group, filter, sortKey])
  const count = (k) => all.filter((s) => (k === 'all' ? true : k === 'waiting' ? ['waiting', 'crawling'].includes(statusOf(s).key) : statusOf(s).key === k)).length

  const act = async (id, fn, ok) => {
    setBusyId(id)
    try { await fn(); if (ok) say(ok); reload() } catch (e) { say(e.message, true) } finally { setBusyId(null) }
  }

  if (sites.loading && !sites.data) return <Loading />
  if (sites.error && !sites.data) return <ErrorState message={sites.error.message} />
  const stalled = all.filter((s) => s.crawl_stalled).length

  return (
    <div>
      <div className="flex items-center gap-3 flex-wrap mb-4">
        <h2 className="text-[16px] font-semibold">{nf(all.length)} websites <span className="font-normal text-[13px]" style={{ color: 'var(--text-secondary)' }}>· {nf(all.filter((s) => s.enabled).length)} on</span></h2>
        {canEdit
          ? <button type="button" onClick={() => setForm({ open: true, site: null })} className="ml-auto inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-[13px] font-medium" style={{ background: 'var(--accent)', color: '#fff' }}><Plus size={15} />Add website</button>
          : <span className="ml-auto text-[12px]" style={{ color: 'var(--text-muted)' }}>View only — administrators can add or change websites</span>}
      </div>

      {stalled > 0 && (
        <div role="alert" className="flex items-start gap-2.5 rounded-xl px-4 py-3 mb-4 text-[13px]" style={{ background: 'var(--status-warning-bg)', border: '1px solid color-mix(in srgb, var(--status-warning) 33%, transparent)' }}>
          <AlertTriangle size={17} style={{ color: 'var(--status-warning)' }} className="shrink-0 mt-0.5" />
          <span>{stalled} website{stalled > 1 ? 's were' : ' was'} saved over {store.data?.stalled_after_minutes || 10} minutes ago and the scraper hasn’t started {stalled > 1 ? 'them' : 'it'}. Check that the scraper is running the version that reads websites from the database.</span>
        </div>
      )}
      {note && <div role="status" className="rounded-lg px-4 py-2.5 mb-4 text-[13px]" style={{ background: note.bad ? 'var(--status-critical-bg)' : 'var(--status-healthy-bg)', border: `1px solid ${note.bad ? 'var(--status-critical)' : 'var(--status-healthy)'}55` }}>{note.text}</div>}

      <div className="flex items-center gap-3 flex-wrap mb-3">
        <FilterChips label="Show" value={filter} set={(v) => setParam('show', v === 'all' ? '' : v)} options={FILTERS.map(([k, l]) => [k, `${l} ${count(k)}`])} />
      </div>
      <div className="flex items-center gap-3 flex-wrap mb-4">
        <SearchInput className="w-[280px]" value={q} onChange={(v) => setParam('q', v)} placeholder="Search name or address" label="Search websites" />
        <select aria-label="Group" value={group} onChange={(e) => setParam('group', e.target.value)} className="rounded-lg px-3 py-2 text-[13px]" style={{ background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }}>
          <option value="">All groups</option>
          {(groups.data?.groups || []).filter((g) => g.sites > 0).map((g) => <option key={g.key} value={g.key}>{groupLabel([g], g.key)} ({g.sites})</option>)}
        </select>
        <select aria-label="Sort by" value={sortKey} onChange={(e) => setParam('sort', e.target.value === 'label' ? '' : e.target.value)} className="rounded-lg px-3 py-2 text-[13px]" style={{ background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }}>
          <option value="label">Sort: name</option><option value="articles">Sort: most articles</option><option value="scraped">Sort: scraped most recently</option>
        </select>
        <span className="text-[12.5px] ml-auto" style={{ color: 'var(--text-muted)' }}>{nf(rows.length)} shown</span>
      </div>

      {rows.length === 0 ? <EmptyState title="No websites match" message="Clear the search or pick another filter." /> : (
        <div className="overflow-x-auto rounded-xl" style={{ border: '1px solid var(--border-soft)', background: 'var(--surface)' }}>
          <table className="w-full text-left text-[13px]">
            <thead style={{ color: 'var(--text-muted)' }}>
              <tr>{['#', 'Website', 'Group', 'On', 'Last result', 'Articles', 'Last scraped', ''].map((h) => <th key={h || 'a'} className="px-3.5 py-2.5 font-medium text-[12px] whitespace-nowrap">{h}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((s, i) => {
                const st = statusOf(s)
                return (
                  <tr key={s.id} style={{ borderTop: '1px solid var(--border-soft)', opacity: s.enabled ? 1 : 0.65 }}>
                    <td className="px-3.5 py-2.5 font-mono-data text-[12px] text-right" style={{ color: 'var(--text-muted)' }}>{i + 1}</td>
                    <td className="px-3.5 py-2.5 max-w-[320px]">
                      <button type="button" onClick={() => setDetail(s)} className="block font-medium truncate max-w-full text-left hover:underline" title="Open details: stats, articles and scraping history">{s.label || s.domain}</button>
                      <a href={s.url} target="_blank" rel="noreferrer" className="text-[12px] font-mono-data inline-flex items-center gap-1 max-w-full" style={{ color: 'var(--text-muted)' }}><span className="truncate">{s.url}</span><ExternalLink size={11} className="shrink-0" /></a>
                    </td>
                    <td className="px-3.5 py-2.5 max-w-[190px] truncate" style={{ color: 'var(--text-secondary)' }} title={groupLabel(groups.data?.groups, s.group)}>{groupLabel(groups.data?.groups, s.group)}</td>
                    <td className="px-3.5 py-2.5"><Toggle on={s.enabled} label={`${s.enabled ? 'Switch off' : 'Switch on'} ${s.label || s.domain}`} disabled={!canEdit || busyId === s.id} onChange={(v) => act(s.id, () => api.websiteScraperUpdateSource(s.id, { enabled: v }), v ? `${s.label || s.domain} is on. The scraper will crawl it.` : `${s.label || s.domain} is off.`)} /></td>
                    <td className="px-3.5 py-2.5 whitespace-nowrap" title={st.tip}>
                      <span className="inline-flex items-center gap-1.5 text-[12.5px] font-medium" style={{ color: st.color }}>
                        {st.warn ? <AlertTriangle size={13} /> : <span className="inline-block rounded-full" style={{ width: 7, height: 7, background: st.color }} />}{st.label}
                      </span>
                      {s.last_result && st.key !== 'waiting' && <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}><RelativeTime iso={s.last_result.at} /></div>}
                    </td>
                    <td className="px-3.5 py-2.5 font-mono-data whitespace-nowrap"><span title="All articles stored">{nf(s.articles_total)}</span><span className="text-[11.5px] ml-1.5" style={{ color: 'var(--text-muted)' }} title="Scraped in the last 24 hours">+{nf(s.articles_24h)} today</span></td>
                    <td className="px-3.5 py-2.5 whitespace-nowrap text-[12.5px]" style={{ color: 'var(--text-secondary)' }} title={formatIST(s.last_scraped_at)}>{s.last_scraped_at ? <RelativeTime iso={s.last_scraped_at} /> : 'Never'}</td>
                    <td className="px-3.5 py-2.5 whitespace-nowrap">
                      {canEdit && <div className="flex gap-1.5 justify-end">
                        <button type="button" title="Crawl now" aria-label={`Crawl ${s.label || s.domain} now`} disabled={!s.enabled || busyId === s.id} onClick={() => act(s.id, () => api.websiteScraperCrawlOne(s.id), `Crawl requested for ${s.label || s.domain}. The scraper picks it up within about a minute.`)} className="p-1.5 rounded-lg disabled:opacity-40" style={iconBtn}><Play size={14} /></button>
                        <button type="button" title="Edit" aria-label={`Edit ${s.label || s.domain}`} onClick={() => setForm({ open: true, site: s })} className="p-1.5 rounded-lg" style={iconBtn}><Pencil size={14} /></button>
                        <button type="button" title="Remove" aria-label={`Remove ${s.label || s.domain}`} onClick={() => setConfirm(s)} className="p-1.5 rounded-lg" style={{ ...iconBtn, color: 'var(--status-critical)' }}><Trash2 size={14} /></button>
                      </div>}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      <SiteDetailDrawer site={detail} onClose={() => setDetail(null)} onOpenArticle={setArticle} />
      <ArticleDrawer id={article?.id ?? null} title={article?.title} fetcher={api.websiteScraperArticle} onClose={() => setArticle(null)} />
      <SiteFormDrawer open={form.open} site={form.site} groups={groups.data?.groups || []} types={store.data?.types || ['news']} onClose={() => setForm({ open: false, site: null })}
        onSaved={(site, kind) => { reload(); say(kind === 'add' ? `${site.label || site.domain} saved. The scraper picks it up within about a minute.` : `${site.label || site.domain} updated.`) }} />
      <ConfirmDialog open={!!confirm} danger title={`Remove ${confirm?.label || confirm?.domain}?`} confirmLabel="Remove website" busy={busyId === confirm?.id}
        message="The scraper stops crawling it. Articles already collected stay in the database and in Content."
        onCancel={() => setConfirm(null)} onConfirm={async () => { const s = confirm; await act(s.id, () => api.websiteScraperDeleteSource(s.id), `${s.label || s.domain} removed.`); setConfirm(null) }} />
    </div>
  )
}

/** Which version to show: the database-backed list when the backend runs with TS_SITES_STORE=db, otherwise the original page that saves through the scraper's API. */
export default function SourcesTab() {
  const store = useApi(() => api.websiteScraperStore(), [])
  if (store.loading && !store.data) return <Loading />
  if (store.data?.store === 'db') return <DbSources />
  return (
    <div>
      <div className="rounded-xl px-4 py-3 mb-5 text-[12.5px]" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', color: 'var(--text-secondary)' }}>
        This dashboard is saving websites through the scraper’s API. To save them in the database instead, start the backend with <code className="font-mono-data">TS_SITES_STORE=db</code>.
      </div>
      <ManageTrusted embedded />
    </div>
  )
}
