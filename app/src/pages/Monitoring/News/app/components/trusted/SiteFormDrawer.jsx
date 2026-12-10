import { useEffect, useRef, useState } from 'react'
import { CheckCircle2, AlertTriangle } from 'lucide-react'
import { api } from '../../api'
import { Drawer } from '../ui/Drawer'

const field = { background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }
const LANGS = ['en', 'hi', 'bn', 'ur', 'ne', 'si', 'zh', 'my', 'ar']
const TYPE_LABEL = { news: 'News', government: 'Government', think_tank: 'Think tank', defense: 'Defence', military: 'Military', international: 'International body', journal: 'Journal', academic_journal: 'Academic journal', portal: 'Portal', maritime: 'Maritime', tracker: 'Tracker', other: 'Other' }

function Label({ text, hint, children }) {
  return (
    <label className="block mb-4">
      <span className="text-[12.5px] font-medium">{text}</span>
      {hint && <span className="text-[12px] ml-2" style={{ color: 'var(--text-muted)' }}>{hint}</span>}
      <div className="mt-1">{children}</div>
    </label>
  )
}

/** Add a website, or edit one. site=null means add. Saves through the dashboard; the scraper reads it from the database. */
export function SiteFormDrawer({ open, site, groups, types, onClose, onSaved }) {
  const editing = !!site
  const blank = { url: '', label: '', group: 'general', type: 'news', language: 'en' }
  const [form, setForm] = useState(blank)
  const [check, setCheck] = useState(null)         // result of the address check
  const [probe, setProbe] = useState(null)         // result of "check that it opens"
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(null)         // the saved site, shown as a confirmation
  const urlRef = useRef(null)

  useEffect(() => {
    if (!open) return
    setForm(editing ? { url: site.url, label: site.label, group: site.group, type: site.type, language: site.language } : blank)
    setCheck(null); setProbe(null); setError(''); setSaved(null)
    setTimeout(() => urlRef.current?.focus(), 50)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, site?.id])

  const set = (k, v) => { setForm((f) => ({ ...f, [k]: v })); if (k === 'url') { setCheck(null); setProbe(null) } }
  const changedUrl = editing && form.url.trim() !== site.url

  const checkUrl = async (withProbe = false) => {
    if (!form.url.trim() || (editing && !changedUrl)) return
    try {
      const r = await api.websiteScraperValidateUrl(form.url, withProbe)
      setCheck(r)
      if (withProbe) setProbe(r)
    } catch (e) { setCheck({ valid: false, reason: e.message }) }
  }

  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setError('')
    try {
      const body = { label: form.label.trim(), group: form.group.trim() || 'general', type: form.type, language: form.language.trim() || 'en' }
      if (!editing || changedUrl) body.url = form.url
      const r = editing ? await api.websiteScraperUpdateSource(site.id, body) : await api.websiteScraperAddSource({ ...body, url: form.url })
      setSaved(r)
      onSaved(r.source, editing ? 'edit' : 'add')
    } catch (err) { setError(err.message) } finally { setBusy(false) }
  }

  const addAnother = () => { setSaved(null); setForm({ ...blank, group: form.group, type: form.type, language: form.language }); setCheck(null); setProbe(null); setTimeout(() => urlRef.current?.focus(), 50) }

  return (
    <Drawer open={open} onClose={onClose} title={editing ? `Edit ${site.label || site.domain}` : 'Add a website'} width={500}>
      {saved ? (
        <div role="status">
          <div className="flex items-start gap-3 rounded-xl p-4 mb-5" style={{ background: 'var(--status-healthy-bg)', border: '1px solid color-mix(in srgb, var(--status-healthy) 27%, transparent)' }}>
            <CheckCircle2 size={20} style={{ color: 'var(--status-healthy)' }} className="shrink-0 mt-0.5" />
            <div className="text-[13.5px]">
              <div className="font-semibold mb-1">{saved.source.label || saved.source.domain} saved</div>
              {saved.crawl?.message || (changedUrl ? 'The scraper will crawl the new address within about a minute.' : 'Your changes are saved.')}
            </div>
          </div>
          <div className="flex gap-2">
            {!editing && <button type="button" onClick={addAnother} className="px-4 py-2 rounded-lg text-[13px] font-medium" style={{ background: 'var(--accent)', color: '#fff' }}>Add another website</button>}
            <button type="button" onClick={onClose} className="px-4 py-2 rounded-lg text-[13px] font-medium" style={{ background: 'var(--surface)', border: '1px solid var(--border)' }}>Close</button>
          </div>
        </div>
      ) : (
        <form onSubmit={submit} noValidate>
          <Label text="Website address" hint="required">
            <input ref={urlRef} value={form.url} onChange={(e) => set('url', e.target.value)} onBlur={() => checkUrl(false)} placeholder="https://www.example.com" inputMode="url" autoComplete="off" spellCheck={false}
              className="w-full rounded-lg px-3 py-2 text-[13.5px] font-mono-data" style={field} aria-describedby="site-url-help" />
            <div id="site-url-help" className="mt-1.5 text-[12.5px] min-h-[18px]" aria-live="polite">
              {check && (check.valid
                ? <span style={{ color: 'var(--status-healthy)' }}>Looks good — {check.domain} isn’t in the list yet.</span>
                : <span style={{ color: 'var(--status-critical)' }}>{check.reason}</span>)}
              {changedUrl && <div style={{ color: 'var(--text-secondary)' }}>Changing the address asks the scraper to crawl it again.</div>}
            </div>
            {form.url.trim() && check?.valid && (
              <div className="mt-1 text-[12.5px]">
                <button type="button" onClick={() => checkUrl(true)} className="underline" style={{ color: 'var(--accent)' }}>Check that the website opens</button>
                {probe && (probe.reachable
                  ? <span className="ml-2" style={{ color: 'var(--status-healthy)' }}>Opens (HTTP {probe.http_status}).</span>
                  : <span className="ml-2 inline-flex items-center gap-1" style={{ color: 'var(--status-warning)' }}><AlertTriangle size={13} />This server couldn’t open it{probe.http_status ? ` (HTTP ${probe.http_status})` : ''}. The scraper’s network may still manage.</span>)}
              </div>
            )}
          </Label>
          <Label text="Name" hint="shown in lists; defaults to the domain">
            <input value={form.label} onChange={(e) => set('label', e.target.value)} placeholder="e.g. Dawn" className="w-full rounded-lg px-3 py-2 text-[13.5px]" style={field} />
          </Label>
          <div className="grid grid-cols-2 gap-3">
            <Label text="Group" hint="pick or type a new one">
              <input list="site-groups" value={form.group} onChange={(e) => set('group', e.target.value)} className="w-full rounded-lg px-3 py-2 text-[13.5px]" style={field} />
              <datalist id="site-groups">{groups.map((g) => <option key={g.key} value={g.key}>{g.label}</option>)}</datalist>
            </Label>
            <Label text="Kind of website">
              <select value={form.type} onChange={(e) => set('type', e.target.value)} className="w-full rounded-lg px-3 py-2 text-[13.5px]" style={field}>
                {[...new Set([form.type, ...types])].map((t) => <option key={t} value={t}>{TYPE_LABEL[t] || t}</option>)}
              </select>
            </Label>
          </div>
          <Label text="Language" hint="code, e.g. en, hi, zh">
            <input list="site-langs" value={form.language} onChange={(e) => set('language', e.target.value)} className="w-[120px] rounded-lg px-3 py-2 text-[13.5px]" style={field} />
            <datalist id="site-langs">{LANGS.map((l) => <option key={l} value={l} />)}</datalist>
          </Label>
          {error && <div role="alert" className="rounded-lg px-3 py-2 mb-4 text-[13px]" style={{ background: 'var(--status-critical-bg)', color: 'var(--text-primary)', border: '1px solid color-mix(in srgb, var(--status-critical) 33%, transparent)' }}>{error}</div>}
          <div className="flex gap-2">
            <button type="submit" disabled={busy || !form.url.trim()} className="px-4 py-2 rounded-lg text-[13px] font-medium disabled:opacity-50" style={{ background: 'var(--accent)', color: '#fff' }}>{busy ? 'Saving…' : editing ? 'Save changes' : 'Save and crawl'}</button>
            <button type="button" onClick={onClose} className="px-4 py-2 rounded-lg text-[13px] font-medium" style={{ background: 'var(--surface)', border: '1px solid var(--border)' }}>Cancel</button>
          </div>
          {!editing && <p className="text-[12px] mt-3" style={{ color: 'var(--text-muted)' }}>The website is saved in the database. The scraper reads the list from there and starts crawling new websites within about a minute.</p>}
        </form>
      )}
    </Drawer>
  )
}
