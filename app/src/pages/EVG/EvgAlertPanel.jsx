import { useEffect, useMemo, useRef, useState } from 'react'
import s2 from '../S2Grid/S2Grid.module.css'
import styles from './EvgPage.module.css'
import { S2_ALERTS_V41, S2_ENDPOINTS, s2Post, s2Query } from '../S2Grid/api'
import { useS2Resource } from '../S2Grid/useS2Data'
import S2CountryFilter from '../S2Grid/S2CountryFilter'
import S2TaxonomyFilter from '../S2Grid/S2TaxonomyFilter'
import { DELIVERY_INSTANT_TEXT, SEVERITY_LEGEND, V41_ALERT_TYPES, describeRun, describeTest, regionText } from '../S2Grid/lib/alertsV41'
import { useAuth } from '../../auth/AuthContext'
import { LANES, countryName, laneLabel } from './lib/evg'
import { formatDateTime } from '../../lib/dateFormat'

const SEVERITIES = [['red', 'Critical'], ['yellow', 'Elevated'], ['green', 'Normal']]
const EMAIL = /^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$/
const splitEmails = (text) => [...new Set(String(text || '').split(/[,;\s]+/).map(x => x.trim().toLowerCase()).filter(Boolean))]

const initialDraft = () => ({
  type: 'event', name: '', sev: { red: true, yellow: false, green: false }, lanes: [], countries: [], taxa: [], recipient: '', extra: '',
  mode: 'instant', hours: 1, minutes: 0, cap: 50,
})

const rulePayload = (r, patch = {}) => ({
  source: 'evg', id: r.id, alert_type: r.alert_type || 'event', name: r.name, taxa: r.taxa || [], countries: r.countries || [], cell_level: r.cell_level, cell_tokens: r.cell_tokens || [],
  severities: (r.severities || []).length ? r.severities : (r.alert_type === 'tier' ? (r.min_tier === 'red' ? ['red'] : ['red', 'yellow']) : (r.min_level === 1 ? ['red', 'yellow', 'green'] : r.min_level === 3 ? ['red', 'yellow'] : ['red'])),
  delivery_mode: r.delivery_mode || 'instant', interval_minutes: r.delivery_mode === 'interval' ? r.interval_minutes : null,
  lanes: r.lanes || [], cooldown_minutes: r.cooldown_minutes, daily_cap: r.daily_cap, recipient_user_id: r.recipient_user_id, extra_emails: r.extra_emails || [], ...patch,
})

/** A saved alert as the form's draft (what Edit loads). The type is fixed once an alert exists. */
const ruleToDraft = (r) => {
  const sv = rulePayload(r).severities
  const m = r.delivery_mode === 'interval' ? (r.interval_minutes || 0) : 0
  return {
    type: r.alert_type === 'tier' ? 'tier' : 'event', name: r.name || '', sev: { red: sv.includes('red'), yellow: sv.includes('yellow'), green: sv.includes('green') },
    lanes: r.lanes || [], countries: r.countries || [], taxa: r.taxa || [], recipient: r.recipient_user_id != null ? `u:${r.recipient_user_id}` : '', extra: (r.extra_emails || []).join(', '),
    mode: r.delivery_mode === 'interval' ? 'interval' : 'instant', hours: Math.floor(m / 60), minutes: m % 60, cap: r.daily_cap || 50,
  }
}
const hasBox = (r) => r && r.bbox_n != null && r.bbox_s != null && r.bbox_e != null && r.bbox_w != null && (r.cell_tokens || []).length > 0

const NAMES = { red: 'Critical', yellow: 'Elevated', green: 'Normal' }
function deliveryText(r) {
  const m = r.interval_minutes || 0
  return r.delivery_mode === 'interval' && m ? `every ${m >= 60 ? `${Math.floor(m / 60)} h ` : ''}${m % 60 ? `${m % 60} min` : ''}`.trim() : 'instant'
}
function ruleLine(r) {
  const sev = (r.severities || []).length ? ['red', 'yellow', 'green'].filter(x => r.severities.includes(x)).map(x => NAMES[x]).join(', ')
    : r.alert_type === 'tier' ? (r.min_tier === 'red' ? 'Critical' : 'Elevated, Critical') : (r.min_level === 1 ? 'Normal, Elevated, Critical' : r.min_level === 3 ? 'Elevated, Critical' : 'Critical')
  const what = r.alert_type === 'tier' ? `grid instability: a cell turns ${sev}` : `taxonomy: ${sev}`
  const where = regionText({ countries: r.countries || [], nCells: (r.cell_tokens || []).length, names: Object.fromEntries((r.countries || []).map(c => [c, countryName(c)])) })
  return `${what} · ${where} · ${(r.lanes || []).length ? r.lanes.map(laneLabel).join(', ') : 'all sources'}${r.alert_type !== 'tier' && (r.taxa || []).length ? ` · ${r.taxa.length} taxonomy ticks` : ''} · ${deliveryText(r)}`
}

/**
 * Alert setting for the All sources view, laid out like the Classic GDELT one: alert type, name, what to watch (taxonomy for a taxonomy alert, countries, grid cells picked on
 * the map), who is told, which severities (tick Critical / Elevated / Normal), and how often (instantly, or every N hours / minutes). The notifications come through the same bell,
 * popup and Alert Center as the GDELT alerts. An event is reported once, and again only if it is re-scored to a higher severity.
 */
export default function EvgAlertPanel({ countries: countriesRes, taxa, grid, onGrid, onHighlight, onFlyTo, gridLevel, gridLoading, gridNote, onClose, onSaved }) {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const users = useS2Resource(S2_ALERTS_V41.users)
  const rules = useS2Resource(`${S2_ALERTS_V41.rules}${s2Query({ source: 'evg', scope: isAdmin ? 'all' : 'mine' })}`)
  const [d, setD] = useState(initialDraft)
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState(null)
  const [openId, setOpenId] = useState(null)             // the saved alert the viewer clicked: its rules are shown and its cells outlined on the map
  const [editingId, setEditingId] = useState(null)       // the saved alert loaded into the form (Save changes instead of Create)
  const [view, setView] = useState('all')                 // admin only: whose alerts to list: all | mine | others
  const [owner, setOwner] = useState('')                  // admin only, with 'others': one user's alerts
  const set = (patch) => { setD(x => ({ ...x, ...patch })); setError('') }
  const isTier = d.type === 'tier'

  const countryItems = useMemo(() => (countriesRes?.data?.countries || []).map(c => ({ code: c.code, description: countryName(c.code), n_events: c.n_events })), [countriesRes?.data])
  const countryNames = useMemo(() => Object.fromEntries(countryItems.map(c => [c.code, c.description])), [countryItems])

  useEffect(() => {
    if (d.recipient || !users.data?.users?.length || !user?.email) return
    const mine = users.data.users.find(u => (u.email || '').toLowerCase() === user.email.toLowerCase())
    if (mine) setD(x => (x.recipient ? x : { ...x, recipient: `u:${mine.id}` }))
  }, [users.data, user?.email, d.recipient])

  const emails = splitEmails(d.extra)
  const badEmails = emails.filter(e => !EMAIL.test(e))
  const sevList = SEVERITIES.map(([k]) => k).filter(k => d.sev[k] && !(isTier && k === 'green'))
  const minutes = (Number(d.hours) || 0) * 60 + (Number(d.minutes) || 0)
  const intervalOk = d.mode !== 'interval' || (minutes >= 1 && minutes <= 1440)
  const hasRegion = d.countries.length > 0 || grid.tokens.length > 0
  const hasRecipient = Boolean(d.recipient) || (emails.length > 0 && !badEmails.length)
  const canSave = hasRecipient && hasRegion && sevList.length > 0 && intervalOk && !badEmails.length

  const why = !hasRegion ? 'Choose a country or add a grid cell.' : !hasRecipient ? (badEmails.length ? `Not a valid e-mail address: ${badEmails.join(', ')}` : 'Choose who receives it.')
    : !sevList.length ? 'Tick at least one severity.' : !intervalOk ? 'Choose how often: between 1 minute and 24 hours.' : ''

  const save = async () => {
    setBusy('save'); setError(''); setNotice(null)
    try {
      const body = {
        source: 'evg', alert_type: d.type, name: d.name.trim(), taxa: isTier ? [] : d.taxa, countries: d.countries, cell_level: grid.level ?? 4, cell_tokens: grid.tokens,
        severities: sevList, lanes: d.lanes, delivery_mode: d.mode, interval_minutes: d.mode === 'interval' ? minutes : null,
        cooldown_minutes: 0, daily_cap: Math.max(1, Math.min(500, Math.round(Number(d.cap)) || 50)), recipient_user_id: d.recipient.startsWith('u:') ? Number(d.recipient.slice(2)) : null, extra_emails: emails,
      }
      if (editingId != null) {
        const was = list.find(x => x.id === editingId)
        const r = await s2Post(S2_ALERTS_V41.ruleUpdate, { ...body, id: editingId, active: was ? was.active !== false : true })
        if (r?.error) throw new Error(r.error)
        rules.reload()
        setNotice({ id: editingId, text: r.restarted ? 'Changes saved. What it watches changed, so it starts again from now.' : 'Changes saved.' })
        cancelEdit(true)
        return
      }
      const r = await s2Post(S2_ALERTS_V41.rules, body)
      if (r?.error) throw new Error(r.error)
      rules.reload()
      onSaved?.(r.rule)
    } catch (err) { setError(err.message || String(err)) } finally { setBusy(null) }
  }
  const act = async (id, kind, fn) => {
    setBusy(`${kind}:${id}`); setNotice(null)
    try { setNotice({ id, text: await fn() }) } catch (err) { setNotice({ id, text: `Error: ${err.message || err}` }) } finally { setBusy(null) }
  }
  const preview = (r) => act(r.id, 'test', async () => describeTest(await s2Post(S2_ALERTS_V41.test, { id: r.id }), r.id))
  const runNow = (r) => act(r.id, 'run', async () => { const out = await s2Post(S2_ALERTS_V41.run, { id: r.id }); rules.reload(); return describeRun(out) })
  const toggle = (r) => act(r.id, 'pause', async () => { const out = await s2Post(S2_ALERTS_V41.ruleUpdate, rulePayload(r, { active: r.active === false })); if (out?.error) throw new Error(out.error); rules.reload(); return r.active === false ? 'Resumed.' : 'Paused.' })
  const remove = (r) => { if (!window.confirm('Delete this alert? This cannot be undone.')) return; act(r.id, 'del', async () => { const out = await s2Post(S2_ALERTS_V41.ruleDelete, { id: r.id }); if (out?.error) throw new Error(out.error); rules.reload(); return 'Deleted.' }) }
  const list = useMemo(() => rules.data?.rules || [], [rules.data])
  const selectedRule = list.find(r => r.id === (editingId ?? openId)) || null

  // The clicked (or edited) alert's own cells, fetched at its saved level and box -- not the map's current view -- so they can be outlined wherever the map is.
  const ruleGridUrl = hasBox(selectedRule) ? `${S2_ENDPOINTS.grid}${s2Query({ n: selectedRule.bbox_n, s: selectedRule.bbox_s, e: selectedRule.bbox_e, w: selectedRule.bbox_w, level: selectedRule.cell_level })}` : null
  const ruleGrid = useS2Resource(ruleGridUrl, { enabled: Boolean(ruleGridUrl) })
  const ruleCells = useMemo(() => {
    const want = new Set(selectedRule?.cell_tokens || [])
    return ruleGrid.data?.cells ? ruleGrid.data.cells.filter(c => want.has(c.token)) : null
  }, [ruleGrid.data, selectedRule])
  const flownTo = useRef(null)
  useEffect(() => {
    if (!selectedRule) { onHighlight?.(null); flownTo.current = null; return }
    if (editingId == null && ruleCells) onHighlight?.({ cells: ruleCells, tokens: selectedRule.cell_tokens || [] })
    else onHighlight?.(null)
    if (editingId != null && ruleCells) onGrid(g => ({ ...g, polys: { ...g.polys, ...Object.fromEntries(ruleCells.map(c => [c.token, c.poly])) } }))
    if (hasBox(selectedRule) && flownTo.current !== selectedRule.id) {
      flownTo.current = selectedRule.id
      onFlyTo?.({ bounds: [[selectedRule.bbox_s, selectedRule.bbox_w], [selectedRule.bbox_n, selectedRule.bbox_e]], t: Date.now() })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRule?.id, ruleCells, editingId])
  useEffect(() => () => onHighlight?.(null), [onHighlight])

  const startEdit = (r) => {
    setEditingId(r.id); setOpenId(r.id); setD(ruleToDraft(r)); setError(''); setNotice(null)
    onGrid(g => ({ ...g, picking: false, tokens: [...(r.cell_tokens || [])], level: r.cell_level ?? null, polys: {} }))
  }
  const cancelEdit = (keepOpen = false) => {
    setEditingId(null); if (!keepOpen) setOpenId(null)
    setD(initialDraft()); setError('')
    onGrid({ picking: false, tokens: [], level: null, polys: {} })
  }
  const pick = (r) => setOpenId(id => (id === r.id && editingId == null ? null : r.id))
  const mine = list.filter(r => r.mine)           // the server marks the caller's own rules; an admin also receives everybody else's, a user only their own
  const others = list.filter(r => !r.mine)

  const detail = (r) => {
    const sev = (r.severities || []).length ? ['red', 'yellow', 'green'].filter(x => r.severities.includes(x)).map(x => NAMES[x]).join(', ') : '—'
    const cells = (r.cell_tokens || []).length
    const rows = [
      ['Type', r.alert_type === 'tier' ? 'Grid instability: alerts when the colour of a cell in the region gets worse' : 'Taxonomy: alerts on new events in the region'],
      ['Severity', sev],
      ['Countries', (r.countries || []).length ? r.countries.map(countryName).join(', ') + ' (whole countries)' : 'none'],
      ['Grid cells', cells ? `${cells} at level ${r.cell_level}${ruleGrid.loading && selectedRule?.id === r.id ? ' (loading outline…)' : ''}` : 'none'],
      ...(r.alert_type !== 'tier' ? [['Taxonomy', (r.taxa || []).length ? `${r.taxa.length} node${r.taxa.length === 1 ? '' : 's'}: ${r.taxa.slice(0, 8).join(', ')}${r.taxa.length > 8 ? '…' : ''}` : 'any category']] : []),
      ['Sources', (r.lanes || []).length ? r.lanes.map(laneLabel).join(', ') : 'all sources'],
      ['How often', `${deliveryText(r)} · most ${r.daily_cap ?? 50} a day`],
      ['Notifies', `${r.user_name || 'no account'}${(r.extra_emails || []).length ? `, ${r.extra_emails.join(', ')}` : ''}`],
      ['Set by', r.owner_name || '—'],
      ['Created', r.created_at ? formatDateTime(r.created_at) : '—'],
      ['Last run', r.last_run_at ? formatDateTime(r.last_run_at) : 'not yet'],
    ]
    return (
      <dl className={s2.hint} data-testid="evg-alert-detail" style={{ margin: '6px 0 2px', display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '2px 10px' }}>
        {rows.map(([k, v]) => <div key={k} style={{ display: 'contents' }}><dt style={{ opacity: 0.7 }}>{k}</dt><dd style={{ margin: 0 }}>{v}</dd></div>)}
      </dl>
    )
  }
  const renderRule = (r) => {
    const open = (editingId ?? openId) === r.id
    const stop = (fn) => (e) => { e.stopPropagation(); fn() }
    return (
      <div key={r.id} className={`${styles.card} ${open ? styles.cardSel : ''}`} data-testid="evg-alert-rule" aria-expanded={open} onClick={() => pick(r)}
        title={open ? 'Click to close' : 'Click to see its rules and outline its grid cells on the map'}>
        <p className={styles.headline}>{r.name}{r.active === false ? ' (paused)' : ''}{editingId === r.id ? ' · editing' : ''}</p>
        <div className={styles.meta}><span>{ruleLine(r)}</span>{isAdmin && r.owner_name && <span>by {r.owner_name}</span>}</div>
        <div className={styles.meta}><span>Notifies: {r.user_name || 'no account'}{(r.extra_emails || []).length ? `, ${r.extra_emails.join(', ')}` : ''}</span></div>
        {open && detail(r)}
        {r.last_error && <p className={s2.errorText}>Last run failed: {r.last_error}</p>}
        {r.can_edit !== false && (
          <div className={styles.meta}>
            <button type="button" className={styles.linkBtn} disabled={!!busy} onClick={stop(() => startEdit(r))} data-testid="evg-alert-edit">Edit</button>
            <button type="button" className={styles.linkBtn} disabled={!!busy} onClick={stop(() => preview(r))}>Preview</button>
            <button type="button" className={styles.linkBtn} disabled={!!busy} onClick={stop(() => runNow(r))}>Run now</button>
            <button type="button" className={styles.linkBtn} disabled={!!busy} onClick={stop(() => toggle(r))}>{r.active === false ? 'Resume' : 'Pause'}</button>
            <button type="button" className={styles.linkBtn} disabled={!!busy} onClick={stop(() => remove(r))}>Delete</button>
          </div>
        )}
        {notice?.id === r.id && <p className={s2.hint} role="status" data-testid="evg-alert-notice">{notice.text}</p>}
      </div>
    )
  }
  const section = (title, rs, empty, testId) => (
    <section data-testid={testId}>
      <p className={styles.h3}>{title} ({rs.length})</p>
      {rs.length === 0 && <p className={s2.hint}>{empty}</p>}
      {rs.map(renderRule)}
    </section>
  )
  // Admin only: whose alerts to list. A user is only ever sent (and shown) their own by the server.
  const owners = useMemo(() => [...new Set(others.map(r => r.owner_name).filter(Boolean))].sort((a, b) => a.localeCompare(b)), [others])
  const shownOthers = owner ? others.filter(r => r.owner_name === owner) : others

  const regionSummary = regionText({ countries: d.countries, nCells: grid.tokens.length, names: countryNames })
  return (
    <div className={s2.bellPanel} data-testid="evg-alert-panel">
      <div className={s2.labelRow}>
        <h2 className={s2.bellPanelTitle} style={{ margin: 0 }}>Alert setting</h2>
        <button type="button" className={styles.btn} onClick={onClose} aria-label="Close alert setting" title="Close: back to the filters" data-testid="evg-alert-close">✕ Close</button>
      </div>

      <div className={`${s2.alertBuilder} ${s2.alertScroll}`} data-testid="evg-alert-form">
        <div className={s2.labelRow}><span>{editingId != null ? `Editing: ${list.find(x => x.id === editingId)?.name || 'alert'}` : 'Set an alert'}</span></div>
        <div className={s2.typeToggle} role="group" aria-label="Alert type" data-testid="evg-alert-type">
          {V41_ALERT_TYPES.map(t => <button key={t.id} type="button" className={d.type === t.id ? s2.typeOn : ''} title={editingId != null ? 'The type of an alert cannot be changed' : t.hint} disabled={editingId != null && d.type !== t.id} onClick={() => set({ type: t.id })}>{t.label}</button>)}
        </div>
        <p className={s2.hint} data-testid="evg-alert-type-hint">
          {isTier
            ? <>Alerts when the <b>colour</b> of a grid cell in your region gets worse ({SEVERITY_LEGEND}). A cell is Critical if an event of level 4-5 was active there in the last 24 h of data, Elevated for level 3, otherwise Normal. The first check only records the colours; improvements never alert.</>
            : <>Alerts on <b>new</b> events (from GDELT, Trusted and SATP articles) anywhere in your region, for the categories you choose, at the severities you tick, and again if an event is re-scored to a higher severity.</>}
          {' '}Your <b>region</b> is the whole countries you tick <b>plus</b> the grid cells you add on the map.
        </p>

        <input type="text" placeholder="alert name (optional)" value={d.name} maxLength={200} onChange={e => set({ name: e.target.value })} aria-label="Alert name" />

        <details className={s2.alertPick} open>
          <summary data-testid="evg-alert-summary">
            {isTier ? 'Region to watch' : `What to watch: ${d.taxa.length ? `${d.taxa.length} taxonomy node${d.taxa.length === 1 ? '' : 's'}` : 'any category'}`}
            {' · '}{regionSummary}
          </summary>
          {!isTier && (
            <div data-testid="evg-alert-taxonomy">
              <S2TaxonomyFilter tree={taxa?.data} loading={taxa?.loading} error={taxa?.error} value={d.taxa} onChange={v => set({ taxa: v })} inputId="evg-alert-taxa-search" />
            </div>
          )}
          <p className={s2.hint}>Countries below are watched completely: every event or grid cell in them counts.</p>
          <div data-testid="evg-alert-countries">
            <S2CountryFilter items={countryItems} loading={!countriesRes?.data} value={d.countries} onChange={v => set({ countries: v })} inputId="evg-alert-country-search" showCounts={false} />
          </div>
        </details>

        <div className={s2.hint}>Sources</div>
        <div>{LANES.map(l => (
          <label key={l.code} className={styles.check}><input type="checkbox" checked={!d.lanes.length || d.lanes.includes(l.code)}
            onChange={e => { const cur = d.lanes.length ? d.lanes : LANES.map(x => x.code); const next = e.target.checked ? [...new Set([...cur, l.code])] : cur.filter(x => x !== l.code); set({ lanes: next.length === LANES.length ? [] : next }) }} />{l.label}</label>
        ))}</div>

        <label className={s2.hint} htmlFor="evg-alert-user">Alert recipient</label>
        <select id="evg-alert-user" value={d.recipient} onChange={e => set({ recipient: e.target.value })} data-testid="evg-alert-recipient">
          <option value="">{users.loading ? 'loading recipients…' : users.error ? 'Recipients unavailable' : (users.data?.users || []).length ? 'select a recipient…' : 'No recipients available'}</option>
          {(users.data?.users || []).map(u => <option key={u.id} value={`u:${u.id}`}>{u.email ? `${u.name} (${u.email})` : u.name}</option>)}
        </select>
        <input type="text" placeholder="also notify (emails, comma-separated)…" value={d.extra} onChange={e => set({ extra: e.target.value })} aria-label="Additional recipient emails" data-testid="evg-alert-emails" />
        {emails.length > 0 && <p className={badEmails.length ? s2.errorText : s2.hint} data-testid="evg-alert-email-check">{badEmails.length ? `Not a valid e-mail address: ${badEmails.join(', ')}` : `${emails.length} e-mail address${emails.length === 1 ? '' : 'es'}: ${emails.join(', ')}`}</p>}

        <div className={s2.hint}>Severity (tick the ones to be alerted about)</div>
        <div data-testid="evg-alert-severity">
          {SEVERITIES.map(([k, label]) => {
            const off = isTier && k === 'green'
            return (
              <label key={k} className={styles.check} title={off ? 'A grid cell cannot turn Normal: it only alerts when it gets worse' : undefined} style={off ? { opacity: 0.5 } : undefined}>
                <input type="checkbox" checked={!off && Boolean(d.sev[k])} disabled={off} onChange={e => set({ sev: { ...d.sev, [k]: e.target.checked } })} data-testid={`evg-alert-sev-${k}`} />{label}
              </label>
            )
          })}
        </div>
        <p className={s2.hint} data-testid="evg-alert-severity-legend">Severity: {SEVERITY_LEGEND}.</p>

        <div className={s2.hint}>How often to receive alerts</div>
        <div data-testid="evg-alert-delivery">
          <label className={styles.check}><input type="radio" name="evg-alert-mode" checked={d.mode === 'instant'} onChange={() => set({ mode: 'instant' })} data-testid="evg-alert-mode-instant" />{DELIVERY_INSTANT_TEXT}</label>
          <label className={styles.check}><input type="radio" name="evg-alert-mode" checked={d.mode === 'interval'} onChange={() => set({ mode: 'interval' })} data-testid="evg-alert-mode-interval" />Time interval: the gap between one alert and the next</label>
          {d.mode === 'interval' && (
            <div className={styles.row} style={{ paddingLeft: 22 }}>
              <label className={s2.hint}><input className={styles.select} style={{ width: 64 }} type="number" min={0} max={24} value={d.hours} onChange={e => set({ hours: e.target.value })} aria-label="Hours" data-testid="evg-alert-hours" /> hours</label>
              <label className={s2.hint}><input className={styles.select} style={{ width: 64 }} type="number" min={0} max={59} value={d.minutes} onChange={e => set({ minutes: e.target.value })} aria-label="Minutes" data-testid="evg-alert-minutes" /> minutes</label>
              {!intervalOk && <span className={s2.errorText}>between 1 minute and 24 hours</span>}
            </div>
          )}
          <label className={s2.hint}>Most per day <input className={styles.select} style={{ width: 80 }} type="number" min={1} max={500} value={d.cap} onChange={e => set({ cap: e.target.value })} aria-label="Most alerts per day" data-testid="evg-alert-daily-cap" /></label>
          <p className={s2.hint}>Each event is sent once, never repeated{d.mode === 'interval' ? '; what is found between two alerts is sent together in the next one' : ''}.</p>
        </div>

        <button type="button" className={grid.picking ? s2.ghostFullOn : s2.ghostFull} onClick={() => onGrid(g => ({ ...g, picking: !g.picking }))} data-testid="evg-alert-add-grid">
          {grid.picking ? 'Done picking cells' : (grid.tokens.length ? 'Add more grid cells' : 'Add grid')}
        </button>
        <p className={s2.hint} data-testid="evg-alert-grid-hint">
          {grid.tokens.length
            ? `${grid.tokens.length} cell(s) selected at grid level ${grid.level ?? '?'}${d.countries.length ? '; cells entirely inside a ticked country add nothing, the country covers them' : ''}.`
            : (grid.picking ? (gridLoading ? 'loading the grid…' : 'click cells on the map to add them (zoom in for smaller cells)') : (d.countries.length ? 'no extra cells: the whole country is watched.' : 'no cells selected yet: add grid cells on the map or tick a country.'))}
          {grid.picking && gridLevel != null && <> Grid shown: level {gridLevel}.</>}
        </p>
        {grid.tokens.length > 0 && (
          <div className={styles.meta}>
            {grid.tokens.map(t => <button key={t} type="button" className={`${styles.pill} ${styles.linkPill}`} onClick={() => onGrid(g => ({ ...g, tokens: g.tokens.filter(x => x !== t) }))} title="Remove this cell">cell {t} ✕</button>)}
          </div>
        )}
        {gridNote && <p className={s2.errorText} role="alert">{gridNote}</p>}

        <button type="button" className={s2.primaryBtn} disabled={!canSave || busy === 'save'} onClick={save} data-testid="evg-alert-save">
          {busy === 'save' ? 'Saving…' : editingId != null ? 'Save changes' : (isTier ? 'Create grid instability alert' : 'Create taxonomy alert')}
        </button>
        {editingId != null && <button type="button" className={s2.ghostFull} onClick={() => cancelEdit()} data-testid="evg-alert-cancel-edit">Cancel editing</button>}
        {!canSave && why && <p className={s2.hint} data-testid="evg-alert-why">{why}</p>}
        {error && <p className={s2.errorText} role="alert" data-testid="evg-alert-error">{error}</p>}
      </div>

      <div className={s2.alertListScroll} data-testid="evg-lists-scroll">
      {rules.loading && !rules.data && <p className={s2.hint}>loading alerts…</p>}
      {rules.error && <p className={s2.errorText} role="alert">{rules.error}</p>}
      {rules.data && isAdmin && (
        <div className={s2.alertBuilder} data-testid="evg-alert-filter">
          <div className={s2.typeToggle} role="group" aria-label="Whose alerts to show">
            {[['all', `All (${list.length})`], ['mine', `Mine (${mine.length})`], ['others', `Users' (${others.length})`]].map(([k, label]) => (
              <button key={k} type="button" className={view === k ? s2.typeOn : ''} aria-pressed={view === k} onClick={() => { setView(k); if (k !== 'others') setOwner('') }} data-testid={`evg-alert-view-${k}`}>{label}</button>
            ))}
          </div>
          {view === 'others' && owners.length > 0 && (
            <select value={owner} onChange={e => setOwner(e.target.value)} aria-label="Show the alerts of one user" data-testid="evg-alert-owner">
              <option value="">All users</option>
              {owners.map(o => <option key={o} value={o}>{o}</option>)}
            </select>
          )}
        </div>
      )}
      {rules.data && (!isAdmin || view !== 'others') && section('Your alerts', mine, 'You have not set any alert on these sources yet.', 'evg-my-alerts')}
      {rules.data && isAdmin && view !== 'mine' && section("Users' alerts", shownOthers, 'Nobody else has set an alert on these sources.', 'evg-all-alerts')}
      </div>
    </div>
  )
}
