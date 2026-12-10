import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Download, X } from 'lucide-react'
import { Bar, BarChart, ResponsiveContainer, Tooltip, XAxis } from 'recharts'
import { downloadArticlesCsv } from '../../api'
import { useApi } from '../../useApi'
import { Card, EmptyState, ErrorState, Loading } from '../Primitives'
import { FilterChips } from '../ui/FilterChips'
import { Pagination } from '../ui/Pagination'
import { SearchInput } from '../ui/SearchInput'
import { ArticleDrawer } from '../trusted/ArticleDrawer'
import { AXIS, TOOLTIP } from '../charts/common'
import { formatDay, formatIST, todayIST } from '../RelativeTime'
import DateInput from '../../../../../../components/DateInput'
import { addDays, dayShort } from '../../dates'

const RANGES = [['today', 'Today'], ['7d', 'Last 7 days'], ['30d', 'Last 30 days'], ['all', 'All time'], ['custom', 'Pick dates']]
const inputStyle = { background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }

/** The saved-date window for a range choice. Dates are calendar days in IST. */
function window_(range, from, to, today) {
  if (range === 'today') return { from: today, to: today }
  if (range === '30d') return { from: addDays(today, -29), to: '' }
  if (range === 'all') return { from: '', to: '' }
  if (range === 'custom') return { from, to }
  return { from: addDays(today, -6), to: '' }
}

/**
 * Search and read the articles one source has stored. cfg says where the data comes from and what to call things:
 *   search(params) / article(id) / csvPath, listSources() (optional, fills the website suggestions),
 *   keywordLabel, keywordPlaceholder, emptyHint, allTimeNote (optional warning when "All time" is chosen), sourceHint.
 */
export default function ArticleExplorer({ cfg }) {
  const [params, setParams] = useSearchParams()
  const today = todayIST()
  const q = params.get('q') || ''
  const source = params.get('source') || ''           // one or more websites, separated by commas
  const SEP = cfg.sourceSep || ','
  const picked = source.split(SEP).filter(Boolean)
  const url = params.get('url') || ''
  const range = params.get('range') || '7d'
  const kind = cfg.kinds ? (params.get('kind') || cfg.kinds[0][0]) : undefined       // SATP has several kinds of content
  const facet = (cfg.facetLabels && cfg.facetLabels[kind]) || cfg.facetLabel || 'Website'
  const page = Math.max(1, Number(params.get('page')) || 1)
  const win = window_(range, params.get('from') || '', params.get('to') || '', today)

  // Read the address bar, not the hook's copy: that copy is one render behind when two changes come in quick succession.
  const set = (patch) => {
    const next = new URLSearchParams(window.location.search)
    Object.entries(patch).forEach(([k, v]) => { if (v === '' || v == null) next.delete(k); else next.set(k, String(v)) })
    if (!('page' in patch)) next.delete('page')
    setParams(next, { replace: true })
  }

  // Typing is applied after a short pause so every keystroke does not run a search.
  const [qDraft, setQDraft] = useState(q)
  const [urlDraft, setUrlDraft] = useState(url)
  const [srcDraft, setSrcDraft] = useState('')
  useEffect(() => { setQDraft(q) }, [q])
  useEffect(() => { setUrlDraft(url) }, [url])
  useEffect(() => {
    if (qDraft === q && urlDraft === url) return undefined
    const t = setTimeout(() => set({ q: qDraft.trim(), url: urlDraft.trim() }), 450)
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qDraft, urlDraft])

  const filters = { q, source, url, from: win.from, to: win.to }
  const result = useApi(() => cfg.search({ ...filters, kind, page, page_size: 50 }), [q, source, url, win.from, win.to, page, kind])
  const sources = useApi(() => (cfg.listSources ? cfg.listSources(kind) : Promise.resolve(null)), [kind])
  const sourceNames = useMemo(() => (sources.data?.sources || sources.data?.values || []).map((s) => (typeof s === 'string' ? s : s.source)), [sources.data])
  const [open, setOpen] = useState(null)
  const [csv, setCsv] = useState({ busy: false, error: '' })
  const exportCsv = async () => {
    setCsv({ busy: true, error: '' })
    try { await downloadArticlesCsv({ ...filters, kind }, cfg.csvPath); setCsv({ busy: false, error: '' }) }
    catch (e) { setCsv({ busy: false, error: e.message }) }
  }
  const setPicked = (list) => set({ source: [...new Set(list)].join(SEP) })
  const addSource = (raw) => {
    const typed = raw.trim()
    const name = sourceNames.find((n) => n.toLowerCase() === typed.toLowerCase()) || (cfg.sourceSep ? typed : typed.toLowerCase())   // use the stored spelling when there is one
    if (name && !picked.includes(name)) setPicked([...picked, name])
    setSrcDraft('')
  }
  const toggleSource = (name) => setPicked(picked.includes(name) ? picked.filter((p) => p !== name) : [...picked, name])

  const active = [q && ['Keyword', q, () => set({ q: '' })], url && ['Link contains', url, () => set({ url: '' })]].filter(Boolean)
  const clearAll = () => setParams({ range: '7d' }, { replace: true })
  const d = result.data
  const pickDate = (name) => (
    <DateInput aria-label={name === 'from' ? 'From date' : 'To date'} value={win[name]} max={today} onChange={(e) => set({ range: 'custom', from: name === 'from' ? e.target.value : win.from, to: name === 'to' ? e.target.value : win.to })}
      className="rounded-lg px-2.5 py-1.5 text-[12.5px]" style={inputStyle} />
  )

  return (
    <div>
      {cfg.kinds && <div className="mb-4"><FilterChips label="What to show" value={kind} set={(k) => set({ kind: k, source: '', q: '', page: '' })} options={cfg.kinds} /></div>}
      <Card className="mb-5">
        <div className="grid gap-3 md:grid-cols-3">
          <label className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>{cfg.keywordLabel}
            <SearchInput className="mt-1" value={qDraft} onChange={setQDraft} placeholder={cfg.keywordPlaceholder} label="Keyword" />
          </label>
          <div className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
            <label htmlFor="ts-source-input">{facet}s <span style={{ color: 'var(--text-muted)' }}>— pick one or several</span></label>
            <input id="ts-source-input" list="ts-sources" value={srcDraft} autoComplete="off"
              onChange={(e) => { const v = e.target.value; setSrcDraft(v); if (sourceNames.some((n) => n.toLowerCase() === v.trim().toLowerCase())) addSource(v) }}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addSource(srcDraft) } }}
              placeholder={picked.length ? `Add another ${facet.toLowerCase()}…` : (cfg.sourceHint || 'Start typing a website, e.g. dawn.com')} className="mt-1 w-full rounded-lg px-3 py-2 text-[13px]" style={inputStyle} />
            <datalist id="ts-sources">{sourceNames.filter((n) => !picked.includes(n)).map((n) => <option key={n} value={n} />)}</datalist>
            {picked.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-2" aria-label="Selected websites">
                {picked.map((n) => (
                  <span key={n} className="inline-flex items-center gap-1 pl-2.5 pr-1 py-0.5 rounded-lg text-[12px] font-mono-data" style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}>
                    {n}<button type="button" onClick={() => toggleSource(n)} aria-label={`Remove ${n}`} className="p-1 rounded"><X size={12} /></button>
                  </span>
                ))}
              </div>
            )}
          </div>
          <label className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>Link contains
            <SearchInput className="mt-1" value={urlDraft} onChange={setUrlDraft} placeholder="Part of an article link" label="Link contains" />
          </label>
        </div>
        <div className="flex items-center gap-3 flex-wrap mt-4">
          <span className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>Saved</span>
          <FilterChips label="Saved when" value={range} set={(r) => set({ range: r, from: r === 'custom' ? win.from || addDays(today, -6) : '', to: r === 'custom' ? win.to : '' })} options={RANGES} />
          {range === 'custom' && <span className="flex items-center gap-2">{pickDate('from')}<span style={{ color: 'var(--text-muted)' }}>to</span>{pickDate('to')}</span>}
        </div>
      </Card>

      {range === 'all' && cfg.allTimeNote && <div className="text-[12.5px] mb-3" style={{ color: 'var(--text-muted)' }}>{cfg.allTimeNote}</div>}
      {result.loading && !d && <Loading />}
      {result.error && !d && <ErrorState message={result.error.message} />}
      {d && (
        <>
          <div className="flex items-center gap-3 flex-wrap mb-3">
            <h2 className="text-[18px] font-semibold"><span className="font-mono-data">{d.total.toLocaleString()}</span> {cfg.noun || 'article'}{d.total === 1 ? '' : 's'} match</h2>
            {active.map(([label, value, remove]) => (
              <span key={label} className="inline-flex items-center gap-1.5 pl-2.5 pr-1 py-0.5 rounded-lg text-[12px]" style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}>
                {label}: <strong className="font-medium max-w-[200px] truncate">{value}</strong>
                <button type="button" onClick={remove} aria-label={`Remove ${label} filter`} className="p-1 rounded"><X size={12} /></button>
              </span>
            ))}
            {(active.length > 0 || picked.length > 0 || range !== '7d') && <button type="button" onClick={clearAll} className="text-[12.5px] underline" style={{ color: 'var(--text-muted)' }}>Clear all</button>}
            {csv.error && <span className="ml-auto text-[12px]" style={{ color: 'var(--status-critical)' }} role="alert">{csv.error}</span>}
            <button type="button" onClick={exportCsv} disabled={csv.busy} className={`${csv.error ? '' : 'ml-auto '}text-[12.5px] px-3 py-1.5 rounded-lg inline-flex items-center gap-1.5 disabled:opacity-60`} style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', color: 'var(--text-primary)' }} title="Up to 5,000 articles">
              <Download size={14} />{csv.busy ? 'Preparing…' : 'Download CSV'}
            </button>
          </div>

          {d.total === 0 ? (
            <EmptyState title="No articles match" message={cfg.emptyHint} />
          ) : (
            <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_300px] items-start">
              <div className="min-w-0">
                <div className="overflow-x-auto rounded-xl" style={{ border: '1px solid var(--border-soft)', background: 'var(--surface)' }}>
                  <table className="w-full text-left text-[13px]">
                    <thead style={{ color: 'var(--text-muted)' }}>
                      <tr>{['#', 'Title', facet, ...(cfg.hasPublished === false ? [] : [cfg.publishedLabel || 'Published']), cfg.savedLabel || 'Scraped (IST)'].map((h) => <th key={h} className="px-3.5 py-2.5 font-medium text-[12px] whitespace-nowrap">{h}</th>)}</tr>
                    </thead>
                    <tbody>
                      {d.items.map((a, i) => (
                        <tr key={a.id} onClick={() => setOpen(a)} className="cursor-pointer hover:brightness-125" style={{ borderTop: '1px solid var(--border-soft)' }}>
                          <td className="px-3.5 py-2.5 font-mono-data text-[12px] whitespace-nowrap text-right" style={{ color: 'var(--text-muted)' }}>{((d.page || 1) - 1) * (d.page_size || 50) + i + 1}</td>
                          <td className="px-3.5 py-2.5 max-w-[460px]">
                            <button type="button" onClick={(e) => { e.stopPropagation(); setOpen(a) }} className="text-left font-medium hover:underline">{a.title || a.url}</button>
                          </td>
                          <td className="px-3.5 py-2.5 font-mono-data text-[12px] whitespace-nowrap">{a.source || '—'}</td>
                          {cfg.hasPublished !== false && <td className="px-3.5 py-2.5 font-mono-data text-[12px] whitespace-nowrap" style={{ color: 'var(--text-secondary)' }}>{formatDay(a.published_at)}</td>}
                          <td className="px-3.5 py-2.5 font-mono-data text-[12px] whitespace-nowrap" style={{ color: 'var(--text-secondary)' }}>{formatIST(a.scraped_at).replace(' IST', '')}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <Pagination page={d.page} pages={d.pages} onPage={(p) => set({ page: p })} />
              </div>

              <div className="flex flex-col gap-4">
                <Card>
                  <h3 className="text-[13.5px] font-semibold mb-2">By {facet.toLowerCase()}</h3>
                  <div className="flex flex-col gap-1">
                    {d.by_source.map((s) => (
                      <button key={s.source} type="button" onClick={() => toggleSource(s.source)} aria-pressed={picked.includes(s.source)} className="text-left rounded-md px-2 py-1 hover:brightness-125" style={{ background: picked.includes(s.source) ? 'var(--accent-soft)' : 'transparent' }}>
                        <div className="flex justify-between gap-2 text-[12.5px]"><span className="truncate font-mono-data">{s.source}</span><span className="font-mono-data shrink-0">{s.count.toLocaleString()}</span></div>
                        <div className="h-[3px] rounded-full mt-1" style={{ background: 'var(--border-soft)' }}><div className="h-full rounded-full" style={{ width: `${(s.count / d.by_source[0].count) * 100}%`, background: 'var(--accent)' }} /></div>
                      </button>
                    ))}
                  </div>
                  {d.by_source.length >= 15 && <div className="text-[11.5px] mt-2" style={{ color: 'var(--text-muted)' }}>Top 15. Click to add or remove one; use the box above for others.</div>}
                </Card>
                {d.by_day.length > 1 && (
                  <Card>
                    <h3 className="text-[13.5px] font-semibold mb-2">By day saved</h3>
                    <ResponsiveContainer width="100%" height={110}>
                      <BarChart data={d.by_day.slice(-45).map((p) => ({ ...p, label: dayShort(p.day) }))} margin={{ left: 0, right: 0 }}>
                        <XAxis dataKey="label" tick={AXIS} interval="preserveStartEnd" minTickGap={28} />
                        <Tooltip {...TOOLTIP} cursor={{ fill: 'color-mix(in srgb, var(--text-primary) 6%, transparent)' }} formatter={(v) => [Number(v).toLocaleString(), 'Articles']} />
                        <Bar dataKey="count" fill="var(--accent)" radius={[2, 2, 0, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                  </Card>
                )}
              </div>
            </div>
          )}
        </>
      )}
      <ArticleDrawer id={open?.id ?? null} title={open?.title} fetcher={(id) => cfg.article(id, kind)} onClose={() => setOpen(null)} />
    </div>
  )
}
