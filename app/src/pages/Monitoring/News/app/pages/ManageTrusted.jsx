import { useMemo, useState } from 'react'
import { Pencil, Trash2, Plus, RefreshCw, Play } from 'lucide-react'
import { api } from '../api'
import { useCanEdit } from '../canEdit'
import { useApi } from '../useApi'
import { PageHeader, Card, Loading, ErrorState, EmptyState } from '../components/Primitives'
import { Toggle } from '../components/ui/Toggle'

const inputStyle = { background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }
const primaryBtn = { background: 'var(--accent)', color: '#fff' }
const ghostBtn = { background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }

const TABS = {
  urls: {
    label: 'URLs',
    crawlable: true,
    noun: 'URL',
    list: () => api.websiteScraperSources(),
    rows: (d) => d.sources,
    create: api.websiteScraperAddSource,
    update: api.websiteScraperUpdateSource,
    remove: api.websiteScraperDeleteSource,
    searchKeys: ['url', 'label'],
    columns: [['url', 'URL'], ['label', 'Label'], ['group', 'Group'], ['type', 'Type'], ['language', 'Language']],
    fields: [
      { name: 'url', label: 'URL', placeholder: 'https://www.example.com', required: true },
      { name: 'label', label: 'Label', placeholder: 'e.g. China Daily' },
      { name: 'group', label: 'Group', placeholder: 'e.g. china' },
      { name: 'type', label: 'Type', options: ['news', 'government', 'think-tank', 'other'] },
      { name: 'language', label: 'Language', placeholder: 'en' },
    ],
    defaults: { type: 'news', language: 'en' },
  },
  keywords: {
    label: 'Keywords',
    noun: 'keyword',
    list: () => api.websiteScraperKeywords(),
    rows: (d) => d.keywords,
    create: api.websiteScraperAddKeyword,
    update: api.websiteScraperUpdateKeyword,
    remove: api.websiteScraperDeleteKeyword,
    searchKeys: ['keyword'],
    columns: [['keyword', 'Keyword'], ['group', 'Group'], ['match_type', 'Match type'], ['targets', 'Targets'], ['efficacy', 'Efficacy']],
    fields: [
      { name: 'keyword', label: 'Keyword', placeholder: 'e.g. Balochistan', required: true },
      { name: 'group', label: 'Group', placeholder: 'general' },
      { name: 'match_type', label: 'Match type', options: ['phrase', 'exact', 'any', 'all'] },
    ],
    defaults: { group: 'general', match_type: 'phrase' },
  },
}

function FormDialog({ tab, initial, onClose, onSaved }) {
  const editing = Boolean(initial)
  const [values, setValues] = useState(initial ? { ...initial } : { ...tab.defaults })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const [done, setDone] = useState(null) // { label, crawl, validation }
  const [invalid, setInvalid] = useState(null) // reason when the URL is not valid to scrape

  async function retryCrawl() {
    setBusy(true)
    try {
      const r = await api.websiteScraperCrawl([done.label])
      setDone({ ...done, crawl: { started: true, endpoint: r.result?.endpoint } })
    } catch (e3) {
      setDone({ ...done, crawl: { started: false, error: e3.message } })
    } finally { setBusy(false) }
  }

  async function submit(e) {
    e.preventDefault()
    setBusy(true); setErr(null)
    try {
      const body = {}
      tab.fields.forEach((f) => { if (values[f.name] !== undefined && values[f.name] !== '') body[f.name] = values[f.name] })
      if (editing) {
        await tab.update(initial.id, body)
        onSaved()
        return
      }
      const res = await tab.create({ ...body, enabled: true })
      setDone({ label: body.url || body.keyword, kind: tab.noun, crawl: res.crawl || null, validation: res.validation || null })
      setBusy(false)
    } catch (e2) {
      if (/^Invalid URL:/.test(e2.message)) setInvalid(e2.message.replace(/^Invalid URL:\s*/, ''))
      else setErr(e2.message)
      setBusy(false)
    }
  }

  const crawl = done?.crawl
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: 'var(--newsmon-overlay)' }} onClick={done ? onSaved : onClose}>
      {done ? (
        <div onClick={(e) => e.stopPropagation()} className="w-full max-w-[480px] rounded-2xl p-6" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
          <div className="text-[16px] font-semibold mb-2">{done.kind === 'URL' ? 'Website added' : 'Keyword added'}</div>
          <div className="text-[13px] mb-3 break-all" style={{ color: 'var(--text-secondary)' }}>{done.label}</div>
          {done.validation && (
            <div className="text-[12.5px] mb-3" style={{ color: 'var(--text-secondary)' }}>
              Checked and valid{done.validation.adapter ? ` · adapter: ${done.validation.adapter}` : ''}{done.validation.links_found != null ? ` · ${done.validation.links_found} article links found` : ''}
              {done.validation.sample_title ? <div className="mt-1" style={{ color: 'var(--text-muted)' }}>Sample: {done.validation.sample_title}{done.validation.sample_chars ? ` (${done.validation.sample_chars} characters)` : ''}</div> : null}
            </div>
          )}
          {crawl?.started ? (
            <div className="text-[12.5px] mb-4" style={{ color: 'var(--status-healthy)' }}>
              Saved. {crawl.message || 'The scraper crawl was started automatically.'} Progress appears in Logs; the website table updates when it finishes.
            </div>
          ) : crawl?.scheduled || crawl?.skipped ? (
            <div className="text-[12.5px] mb-4" style={{ color: 'var(--text-secondary)' }}>
              {crawl.message}
            </div>
          ) : (
            <div className="text-[12.5px] mb-4" style={{ color: 'var(--status-warning)' }}>
              Saved. The immediate crawl could not be started: {crawl?.error || 'no response from the scraper'}. The scraper will still pick it up in its next scheduled run.
            </div>
          )}
          <div className="flex justify-end gap-2">
            {!crawl?.started && !crawl?.scheduled && !crawl?.skipped && done.kind === 'URL' && (
              <button type="button" disabled={busy} onClick={retryCrawl} className="rounded-lg px-4 py-2 text-[13px]" style={ghostBtn}>{busy ? 'Starting…' : 'Retry crawl'}</button>
            )}
            <button type="button" onClick={onSaved} className="rounded-lg px-4 py-2 text-[13px] font-medium" style={primaryBtn}>Done</button>
          </div>
        </div>
      ) : (
        <form onSubmit={submit} onClick={(e) => e.stopPropagation()} className="w-full max-w-[460px] rounded-2xl p-6" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
          <div className="text-[16px] font-semibold mb-4">{editing ? `Edit ${tab.noun}` : `Add ${tab.noun}`}</div>
          <div className="flex flex-col gap-3">
            {tab.fields.map((f) => (
              <label key={f.name} className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                {f.label}
                {f.options ? (
                  <select value={values[f.name] || ''} onChange={(e) => setValues({ ...values, [f.name]: e.target.value })} className="mt-1 w-full rounded-lg px-3 py-2 text-[13px]" style={inputStyle}>
                    {f.options.map((o) => <option key={o} value={o}>{o}</option>)}
                  </select>
                ) : (
                  <input
                    autoFocus={f.required} required={f.required} placeholder={f.placeholder}
                    value={values[f.name] || ''} onChange={(e) => setValues({ ...values, [f.name]: e.target.value })}
                    className="mt-1 w-full rounded-lg px-3 py-2 text-[13px]" style={inputStyle}
                  />
                )}
              </label>
            ))}
          </div>
          {!editing && <div className="text-[11.5px] mt-3" style={{ color: 'var(--text-muted)' }}>{tab.noun === 'URL' ? 'The website is checked first. Only a valid website is saved; the scraper then collects it automatically.' : 'After saving, the scraper uses this keyword in its next scheduled run.'}</div>}
          {err && <div className="text-[12.5px] mt-3" style={{ color: 'var(--status-critical)' }}>{err}</div>}
          {invalid && (
            <div className="fixed inset-0 z-[60] flex items-center justify-center p-4" style={{ background: 'var(--newsmon-overlay)' }} onClick={() => setInvalid(null)}>
              <div role="alertdialog" onClick={(e) => e.stopPropagation()} className="w-full max-w-[440px] rounded-2xl p-6" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--status-critical)' }}>
                <div className="text-[16px] font-semibold mb-2" style={{ color: 'var(--status-critical)' }}>Invalid URL</div>
                <div className="text-[12.5px] mb-2 break-all" style={{ color: 'var(--text-muted)' }}>{values.url}</div>
                <div className="text-[13px] mb-4" style={{ color: 'var(--text-secondary)' }}>Reason: {invalid}</div>
                <div className="text-[12px] mb-4" style={{ color: 'var(--text-muted)' }}>Nothing was saved. Fix the address and try again.</div>
                <div className="flex justify-end"><button type="button" autoFocus onClick={() => setInvalid(null)} className="rounded-lg px-4 py-2 text-[13px] font-medium" style={primaryBtn}>OK</button></div>
              </div>
            </div>
          )}
          <div className="flex justify-end gap-2 mt-5">
            <button type="button" onClick={onClose} className="rounded-lg px-4 py-2 text-[13px]" style={ghostBtn}>Cancel</button>
            <button type="submit" disabled={busy} className="rounded-lg px-4 py-2 text-[13px] font-medium disabled:opacity-60" style={primaryBtn}>
              {busy ? (tab.noun === 'URL' && !editing ? 'Checking URL…' : 'Saving…') : editing ? 'Save changes' : `Add ${tab.noun}`}
            </button>
          </div>
        </form>
      )}
    </div>
  )
}

function ManageTable({ tab }) {
  const canEdit = useCanEdit()
  const [tick, setTick] = useState(0)
  const [search, setSearch] = useState('')
  const [group, setGroup] = useState('')
  const [dialog, setDialog] = useState(null) // null | {item?: row}
  const [rowError, setRowError] = useState(null)
  const [busyId, setBusyId] = useState(null)
  const { data, loading, error } = useApi(tab.list, [tab.label, tick])
  const refresh = () => setTick((t) => t + 1)

  const rows = data ? tab.rows(data) : []
  const groups = useMemo(() => [...new Set(rows.map((r) => r.group).filter(Boolean))].sort(), [rows])
  const shown = rows.filter((r) =>
    (!group || r.group === group) &&
    (!search || tab.searchKeys.some((k) => String(r[k] || '').toLowerCase().includes(search.toLowerCase())))
  )

  async function act(id, fn) {
    setBusyId(id); setRowError(null)
    try { await fn(); refresh() } catch (e) { setRowError(e.message) } finally { setBusyId(null) }
  }

  return (
    <Card>
      <div className="flex items-start justify-between gap-3 mb-4">
        <div>
          <div className="text-[15px] font-semibold">{tab.label === 'URLs' ? 'Trusted Source URLs' : 'Search Keywords'}</div>
          <div className="text-[12.5px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
            {data ? `${rows.length} configured ${tab.noun}(s)` : ' '}
          </div>
        </div>
        <div className="flex gap-2">
          <button onClick={refresh} className="rounded-lg px-3 py-2 text-[13px] flex items-center gap-1.5" style={ghostBtn}><RefreshCw size={14} />Refresh</button>
          {canEdit && <button onClick={() => setDialog({})} className="rounded-lg px-3.5 py-2 text-[13px] font-medium flex items-center gap-1.5" style={primaryBtn}><Plus size={14} />Add {tab.noun}</button>}
        </div>
      </div>

      <div className="flex flex-wrap gap-3 mb-4">
        {tab.label === 'URLs' && (
          <select value={group} onChange={(e) => setGroup(e.target.value)} className="rounded-lg px-3 py-2 text-[13px]" style={inputStyle}>
            <option value="">All groups ({rows.length})</option>
            {groups.map((g) => <option key={g} value={g}>{g}</option>)}
          </select>
        )}
        <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder={`Search ${tab.label.toLowerCase()}…`} className="flex-1 min-w-[220px] rounded-lg px-3 py-2 text-[13px]" style={inputStyle} />
      </div>

      {rowError && <div className="text-[12.5px] mb-3" style={{ color: 'var(--status-critical)' }}>{rowError}</div>}
      {loading && !data && <Loading />}
      {error && <ErrorState message={error.message} />}
      {data && (shown.length === 0 ? (
        <EmptyState title={`No ${tab.label.toLowerCase()} found`} message="Change the search or add a new one." />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-[13px]">
            <thead>
              <tr className="text-left text-[11px] uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
                {tab.columns.map(([, h]) => <th key={h} className="py-2 pr-4 font-medium">{h}</th>)}
                <th className="py-2 pr-4 font-medium">Enabled</th>
                <th className="py-2 font-medium text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.id || r.url || r.keyword} style={{ borderTop: '1px solid var(--border-soft)' }}>
                  {tab.columns.map(([k]) => <td key={k} className="py-2.5 pr-4 max-w-[360px] truncate">{r[k] == null || r[k] === '' ? '--' : String(r[k])}</td>)}
                  <td className="py-2.5 pr-4">
                    <Toggle on={r.enabled} disabled={!canEdit || busyId === r.id} onChange={(v) => act(r.id, () => tab.update(r.id, { enabled: v }))} />
                  </td>
                  <td className="py-2.5">
                    {canEdit && <div className="flex justify-end gap-2">
                      {tab.crawlable && (
                        <button
                          title="Crawl this website now" disabled={busyId === r.id}
                          onClick={() => { if (window.confirm(`Start a crawl for ${r.url}?`)) act(r.id, () => api.websiteScraperCrawl([r.url])) }}
                          className="rounded-lg p-2" style={ghostBtn}
                        ><Play size={13} /></button>
                      )}
                      <button title="Edit" onClick={() => setDialog({ item: r })} className="rounded-lg p-2" style={ghostBtn}><Pencil size={13} /></button>
                      <button
                        title="Delete" disabled={busyId === r.id}
                        onClick={() => { if (window.confirm(`Delete this ${tab.noun}?`)) act(r.id, () => tab.remove(r.id)) }}
                        className="rounded-lg p-2" style={{ ...ghostBtn, color: 'var(--status-critical)' }}
                      ><Trash2 size={13} /></button>
                    </div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}

      {dialog && (
        <FormDialog tab={tab} initial={dialog.item} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); refresh() }} />
      )}
    </Card>
  )
}

/** The keywords table on its own, for the Sources tab. */
export function KeywordsManager() {
  return <ManageTable tab={TABS.keywords} />
}

export default function ManageTrusted({ embedded = false }) {
  const canEdit = useCanEdit()
  const [active, setActive] = useState('urls')
  const [showDiag, setShowDiag] = useState(false)
  const diag = useApi(() => (showDiag ? api.websiteScraperDiagnostics() : Promise.resolve(null)), [showDiag])

  return (
    <div>
      {!embedded && (
        <PageHeader
          title="Manage Trusted Sources"
          subtitle="Add, edit, enable or remove the websites and keywords the Website Scraper uses. Changes are sent to the scraper API."
        />
      )}
      <div className="flex gap-2 mb-5">
        {Object.entries(TABS).map(([key, t]) => (
          <button
            key={key} onClick={() => setActive(key)} className="rounded-lg px-4 py-2 text-[13px] font-medium"
            style={active === key ? { background: 'var(--accent-soft)', color: 'var(--accent)' } : { color: 'var(--text-secondary)' }}
          >{t.label}</button>
        ))}
      </div>

      <ManageTable key={active} tab={TABS[active]} />

      {canEdit && (
        <>
          <button onClick={() => setShowDiag(true)} className="text-[12px] underline mt-5" style={{ color: 'var(--text-muted)' }}>
            Run scraper API diagnostics
          </button>
          {showDiag && diag.loading && <Loading />}
          {diag.data && (
            <pre className="text-[11.5px] font-mono-data mt-2 p-3 rounded-md overflow-x-auto" style={{ background: 'var(--bg-sunken, var(--bg-elevated))', color: 'var(--text-secondary)' }}>
              {JSON.stringify(diag.data, null, 2)}
            </pre>
          )}
        </>
      )}
    </div>
  )
}
