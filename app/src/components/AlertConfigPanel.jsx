import { useCallback, useEffect, useMemo, useState } from 'react'
import { authFetch } from '../auth/api'
import { useAuth } from '../auth/AuthContext'
import { formatDateTime } from '../lib/dateFormat'
import './AlertConfigPanel.css'

const BASE = '/api/adsb/api/alert-config'

const KIND_LABEL = { core: 'Core rule', admin_custom: 'Set by admin', my_custom: 'Your rule', user_custom: 'User rule' }
const STATUS_LABEL = {
  pending_verify: 'Waiting for the address owner to confirm',
  pending_approval: 'Waiting for admin approval',
  approved: 'Approved',
  rejected: 'Rejected by admin',
}

function Msg({ msg }) {
  if (!msg) return null
  return <div className={`msg ${msg.type === 'error' ? 'err' : 'ok'}`} role={msg.type === 'error' ? 'alert' : 'status'}>{msg.text}</div>
}

/**
 * One person's alert configuration: every rule on/off, channels, extra e-mail addresses.
 * `targetUserId` (admin only) edits somebody else; changes then apply at once and are shown to that user as admin-set.
 */
function RulesEditor({ targetUserId, onChanged }) {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const other = targetUserId != null
  const base = other ? `${BASE}/admin/users/${targetUserId}` : `${BASE}/me`
  const [state, setState] = useState(null)
  const [draft, setDraft] = useState({})
  const [chan, setChan] = useState({ email: true, sms: false })
  const [filter, setFilter] = useState('')
  const [kind, setKind] = useState('all')
  const [msg, setMsg] = useState(null)
  const [busy, setBusy] = useState(false)
  const [newEmail, setNewEmail] = useState('')

  const load = useCallback(async () => {
    try {
      const s = await authFetch(base)
      setState(s)
      setDraft(Object.fromEntries(s.rules.map(r => [r.rule_code, r.pending_enabled ?? r.enabled])))
      setChan({ email: s.channels.pending_email ?? s.channels.email_enabled, sms: s.channels.pending_sms ?? s.channels.sms_enabled })
    } catch (e) {
      setMsg({ type: 'error', text: e.message })
    }
  }, [base])
  useEffect(() => { setState(null); load() }, [load])
  useEffect(() => {
    const again = () => { if (document.visibilityState === 'visible') load() }
    document.addEventListener('visibilitychange', again)
    window.addEventListener('focus', again)
    return () => { document.removeEventListener('visibilitychange', again); window.removeEventListener('focus', again) }
  }, [load])

  const dirty = state && (state.rules.some(r => draft[r.rule_code] !== (r.pending_enabled ?? r.enabled)) ||
    chan.email !== (state.channels.pending_email ?? state.channels.email_enabled) || chan.sms !== (state.channels.pending_sms ?? state.channels.sms_enabled))

  const shown = useMemo(() => {
    if (!state) return []
    const q = filter.trim().toLowerCase()
    const order = { my_custom: 0, user_custom: 1, admin_custom: 2, core: 3 }
    return [...state.rules].sort((a, b) => order[a.kind] - order[b.kind]).filter(r => (kind === 'all' || (kind === 'core' && r.kind === 'core') || (kind === 'admin' && r.kind === 'admin_custom') ||
      (kind === 'mine' && (r.kind === 'my_custom' || r.kind === 'user_custom'))) &&
      (!q || `${r.name} ${r.rule_code} ${r.category} ${r.description}`.toLowerCase().includes(q)))
  }, [state, filter, kind])

  const setAll = (value) => setDraft(d => ({ ...d, ...Object.fromEntries(shown.filter(r => r.globally_enabled).map(r => [r.rule_code, value])) }))

  const save = async () => {
    setBusy(true); setMsg(null)
    try {
      const body = {
        // only what the person touched: the value they now want, compared with what they last saw (a pending request counts as seen)
        changes: state.rules.filter(r => draft[r.rule_code] !== (r.pending_enabled ?? r.enabled)).map(r => ({ rule_code: r.rule_code, enabled: draft[r.rule_code] })),
        channels: { email: chan.email, sms: chan.sms },
      }
      const res = await authFetch(base, { method: 'PUT', body: JSON.stringify(body) })
      setMsg({ type: 'ok', text: res.applied_now || other ? 'Saved. The change is active now.' : 'Request sent. It becomes active when an administrator approves it.' })
      await load()
      onChanged?.()
    } catch (e) {
      setMsg({ type: 'error', text: e.message })
    } finally {
      setBusy(false)
    }
  }

  const addEmail = async () => {
    setBusy(true); setMsg(null)
    try {
      const r = await authFetch(`${BASE}/me/emails`, { method: 'POST', body: JSON.stringify({ email: newEmail }) })
      setNewEmail('')
      setMsg({ type: 'ok', text: r.verification_mail === 'sent' ? 'We sent a confirmation link to that address. After it is confirmed, an administrator must approve it.' : 'Added, but the confirmation e-mail could not be sent. Ask an administrator.' })
      await load()
    } catch (e) {
      setMsg({ type: 'error', text: e.message })
    } finally {
      setBusy(false)
    }
  }
  const removeEmail = async (id) => {
    try { await authFetch(`${BASE}/me/emails/${id}`, { method: 'DELETE' }); await load() } catch (e) { setMsg({ type: 'error', text: e.message }) }
  }

  if (!state) return <div className="acp-loading">{msg ? <Msg msg={msg} /> : 'Loading alert settings…'}</div>
  const enabledCount = state.rules.filter(r => r.enabled).length
  const pendingCount = state.rules.filter(r => r.pending_enabled != null).length + (state.channels.pending_email != null ? 1 : 0) + (state.channels.pending_sms != null ? 1 : 0)

  return (
    <div>
      {other && <p className="sub">Editing <b>{state.user.name}</b> ({state.user.email}). As an administrator your changes apply immediately and show as set by the admin.</p>}
      <p className="sub">{enabledCount} of {state.rules.length} rules on{pendingCount ? ` · ${pendingCount} change(s) waiting for approval` : ''}.
        {!other && !isAdmin && ' Your changes are requests: an administrator approves them before they take effect.'}</p>
      <Msg msg={msg} />

      <div className="bar">
        <input type="search" placeholder="Search rules" value={filter} onChange={e => setFilter(e.target.value)} />
        {[['all', 'All'], ['core', 'Core'], ['admin', 'Set by admin'], ['mine', 'Custom (private)']].map(([k, label]) => (
          <button key={k} type="button" className={`tab ${kind === k ? 'on' : ''}`} onClick={() => setKind(k)}>{label}</button>
        ))}
        <button type="button" className="btn" onClick={() => setAll(true)}>Select all shown</button>
        <button type="button" className="btn" onClick={() => setAll(false)}>Clear all shown</button>
      </div>

      {shown.map((r, i) => {
        const pending = r.pending_enabled != null
        const heading = { my_custom: 'Your private rules (alert only you)', user_custom: 'Private rules of this user', admin_custom: 'Set by admin (alert everyone)', core: 'Core system rules' }[r.kind]
        const showHeading = kind === 'all' && (i === 0 || shown[i - 1].kind !== r.kind)
        return (
          <div key={r.rule_code}>
            {showHeading && <h4>{heading}</h4>}
          <label className={`rule ${draft[r.rule_code] ? '' : 'off'}`}>
            <input type="checkbox" checked={Boolean(draft[r.rule_code])} disabled={!r.globally_enabled} onChange={e => setDraft(d => ({ ...d, [r.rule_code]: e.target.checked }))} />
            <div className="grow">
              <div>
                <span className="nm">{r.name}</span>
                <span className="chip">{r.rule_code}</span>
                <span className={`chip sev-${String(r.severity || '').toLowerCase()}`}>{r.severity}</span>
                <span className={`chip ${r.kind === 'admin_custom' ? 'admin' : r.kind === 'my_custom' || r.kind === 'user_custom' ? 'mine' : ''}`}>{KIND_LABEL[r.kind]}</span>
                {r.set_by === 'admin' && <span className="chip admin">Admin set this</span>}
                {pending && <span className="chip pending">Pending approval: turn {r.pending_enabled ? 'on' : 'off'}</span>}
                {!r.globally_enabled && <span className="chip">Switched off by admin for everyone</span>}
              </div>
              {r.description && <div className="ds">{r.description}</div>}
              {r.kind === 'user_custom' && <div className="ds">Owner: {r.owner}</div>}
            </div>
          </label>
          </div>
        )
      })}
      {!shown.length && (
        <div className="muted">
          {kind === 'mine' && !filter.trim()
            ? (other ? 'This user has no private rules.' : (isAdmin ? 'You have no private rules of your own. Other users’ private rules appear under All users.' : 'You have no private rules yet. Create one in Rule Builder, or draw a geofence on the map.'))
            : 'No rules match.'}
        </div>
      )}

      <h4>Delivery channels</h4>
      <div className="row">
        <label className="grow"><input type="checkbox" checked={chan.email} onChange={e => setChan(c => ({ ...c, email: e.target.checked }))} /> E-mail to {state.channels.email_address || 'no address on the account'}
          {state.channels.pending_email != null && <span className="chip pending">pending</span>}</label>
        <label className="grow"><input type="checkbox" checked={chan.sms} disabled={!state.channels.phone} onChange={e => setChan(c => ({ ...c, sms: e.target.checked }))} /> SMS to {state.channels.phone || 'no phone on the account'}
          {state.channels.pending_sms != null && <span className="chip pending">pending</span>}</label>
      </div>

      <div className="bar" style={{ marginTop: 10 }}>
        <button type="button" className="btn primary" disabled={busy || !dirty} onClick={save}>
          {other || isAdmin ? 'Save (applies now)' : 'Request these changes'}
        </button>
        <button type="button" className="btn" disabled={busy || !dirty} onClick={load}>Reset</button>
      </div>

      {!other && (
        <>
          <h4>Extra e-mail addresses</h4>
          <p className="sub">Add another address (for example a shared mailbox) to receive your alerts. The address owner confirms it by link, then an administrator approves it.</p>
          {state.extra_emails.map(x => (
            <div className="row" key={x.id}>
              <div className="grow"><b>{x.email}</b> <span className={`chip ${x.status === 'approved' ? 'mine' : 'pending'}`}>{STATUS_LABEL[x.status] || x.status}</span></div>
              <button type="button" className="btn danger" onClick={() => removeEmail(x.id)}>Remove</button>
            </div>
          ))}
          <div className="bar">
            <input type="email" placeholder="name@example.org" value={newEmail} onChange={e => setNewEmail(e.target.value)} />
            <button type="button" className="btn" disabled={busy || !newEmail.trim()} onClick={addEmail}>Add address</button>
          </div>
        </>
      )}
      {other && state.extra_emails.length > 0 && (
        <>
          <h4>Extra e-mail addresses</h4>
          {state.extra_emails.map(x => <div className="row" key={x.id}><div className="grow">{x.email} <span className="chip">{STATUS_LABEL[x.status] || x.status}</span></div></div>)}
        </>
      )}
      {other && state.audit?.length > 0 && (
        <>
          <h4>Recent changes</h4>
          {state.audit.map((a, i) => <div className="row" key={i}><span className="muted">{formatDateTime(a.at)}</span><span>{a.actor || 'system'}: {a.action}</span></div>)}
        </>
      )}
    </div>
  )
}

function Approvals({ onChanged }) {
  const [pending, setPending] = useState(null)
  const [msg, setMsg] = useState(null)
  const load = useCallback(async () => {
    try { const o = await authFetch(`${BASE}/admin/overview`); setPending(o.pending) } catch (e) { setMsg({ type: 'error', text: e.message }) }
  }, [])
  useEffect(() => { load() }, [load])
  const act = async (fn) => { try { await fn(); await load(); onChanged?.() } catch (e) { setMsg({ type: 'error', text: e.message }) } }
  const decide = (p, approve) => act(() => authFetch(`${BASE}/admin/decide`, { method: 'POST', body: JSON.stringify({ user_id: p.user_id, approve, channels: Boolean(p.channels) }) }))
  const decideEmail = (id, approve, override = false) => act(() => authFetch(`${BASE}/admin/emails/${id}/decide`, { method: 'POST', body: JSON.stringify({ approve, override }) }))
  if (!pending) return <div>{msg ? <Msg msg={msg} /> : 'Loading approvals…'}</div>
  return (
    <div>
      <Msg msg={msg} />
      {!pending.length && <div className="muted">Nothing is waiting for approval.</div>}
      {pending.map(p => (
        <div className="rule" key={p.user_id} style={{ display: 'block' }}>
          <div className="bar" style={{ marginBottom: 6 }}>
            <b>{p.name}</b><span className="muted">{p.email}</span>
            {(p.subscriptions.length > 0 || p.channels) && <>
              <button type="button" className="btn primary" onClick={() => decide(p, true)}>Approve rule/channel changes</button>
              <button type="button" className="btn danger" onClick={() => decide(p, false)}>Reject</button></>}
          </div>
          {p.subscriptions.map(s => <div className="ds" key={s.rule_code}>{s.name} ({s.rule_code}): turn {s.to ? 'ON' : 'OFF'}</div>)}
          {p.channels && <div className="ds">Channels: {p.channels.email != null && `e-mail ${p.channels.email ? 'on' : 'off'}`} {p.channels.sms != null && `SMS ${p.channels.sms ? 'on' : 'off'}`}</div>}
          {p.emails.map(e => (
            <div className="bar" key={e.id} style={{ marginTop: 6 }}>
              <span>New address <b>{e.email}</b> {e.verified ? '(confirmed by its owner)' : <span className="chip pending">owner has not confirmed the link</span>}</span>
              <button type="button" className="btn primary" onClick={() => decideEmail(e.id, true, !e.verified)}
                title={e.verified ? '' : 'Approve without the owner confirming. Alerts will be sent to this address.'}>{e.verified ? 'Approve' : 'Approve anyway (admin)'}</button>
              <button type="button" className="btn danger" onClick={() => decideEmail(e.id, false)}>Reject</button>
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}

function DeliveryView() {
  const [d, setD] = useState(null)
  const [hours, setHours] = useState(24)
  const [msg, setMsg] = useState(null)
  const load = useCallback(() => { authFetch(`${BASE}/admin/deliveries?hours=${hours}`).then(setD).catch(e => setMsg({ type: 'error', text: e.message })) }, [hours])
  useEffect(() => { load() }, [load])
  if (!d) return <div>{msg ? <Msg msg={msg} /> : 'Loading…'}</div>
  return (
    <div>
      <Msg msg={msg} />
      <h4>Who receives alerts right now ({d.recipients.length})</h4>
      {!d.recipients.length && <div className="muted">Nobody. Alerts are in the app only until someone turns e-mail on (or an admin does it in All users), or an extra address is approved.</div>}
      {d.recipients.map(r => (
        <div className="row" key={r.user_id}>
          <div className="grow"><b>{r.name}</b>
            <div className="muted">{[r.account_email && `account: ${r.account_email}`, ...r.extra_emails.map(e => `extra: ${e}`), r.sms && `SMS: ${r.sms}`].filter(Boolean).join(' · ')}</div></div>
          <span className="muted">{r.rules_off ? `${r.rules_off} rule(s) off` : 'all rules on'}</span>
        </div>
      ))}
      <h4>Sent in the last
        <select value={hours} onChange={e => setHours(Number(e.target.value))} style={{ margin: '0 6px' }}>{[1, 6, 24, 72, 168].map(h => <option key={h} value={h}>{h} h</option>)}</select>
        ({d.sent.length}{d.sent.length >= 200 ? '+' : ''})
        <button type="button" className="btn" style={{ marginLeft: 8 }} onClick={load}>Refresh</button></h4>
      <table>
        <thead><tr><th>Time</th><th>To</th><th>Status</th><th>Alert</th><th>From</th></tr></thead>
        <tbody>
          {d.sent.map((x, i) => (
            <tr key={i}><td>{formatDateTime(x.at)}</td><td>{x.to}</td><td>{x.status}</td><td>{x.subject || x.channel}</td>
              <td className={x.source === 'new delivery' ? '' : 'muted'}>{x.source}</td></tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function UsersView() {
  const [rows, setRows] = useState(null)
  const [sel, setSel] = useState(null)
  const [q, setQ] = useState('')
  const [msg, setMsg] = useState(null)
  useEffect(() => { authFetch(`${BASE}/admin/overview`).then(o => setRows(o.users)).catch(e => setMsg({ type: 'error', text: e.message })) }, [])
  if (sel) return (<div><button type="button" className="btn" onClick={() => setSel(null)}>&larr; All users</button><RulesEditor targetUserId={sel} /></div>)
  if (!rows) return <div>{msg ? <Msg msg={msg} /> : 'Loading users…'}</div>
  const shown = rows.filter(r => !q.trim() || `${r.name} ${r.email}`.toLowerCase().includes(q.trim().toLowerCase()))
  return (
    <div>
      <div className="bar"><input type="search" placeholder="Search users" value={q} onChange={e => setQ(e.target.value)} /></div>
      <table>
        <thead><tr><th>User</th><th>Role</th><th>Rules off</th><th>Pending</th><th>E-mail</th><th>Extra addresses</th><th>Own rules</th></tr></thead>
        <tbody>
          {shown.map(r => (
            <tr key={r.user_id} className="click" onClick={() => setSel(r.user_id)}>
              <td><b>{r.name}</b><div className="muted">{r.email}</div></td><td>{r.role}{r.active ? '' : ' (disabled)'}</td><td>{r.rules_off}</td>
              <td>{r.pending_changes + r.pending_emails || ''}</td><td>{r.email_enabled ? 'on' : 'off'}</td><td>{r.extra_emails}</td><td>{r.private_rules}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default function AlertConfigPanel({ theme = 'platform' }) {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const [tab, setTab] = useState('mine')
  const [pendingCount, setPendingCount] = useState(0)
  const refreshPending = useCallback(() => {
    if (!isAdmin) return
    authFetch(`${BASE}/admin/overview`).then(o => setPendingCount(o.pending.reduce((n, p) => n + p.subscriptions.length + p.emails.length + (p.channels ? 1 : 0), 0))).catch(() => {})
  }, [isAdmin])
  useEffect(() => { refreshPending() }, [refreshPending])
  return (
    <div className="acp" data-theme={theme}>
      <h3>ADS-B alert settings</h3>
      <p className="sub">Choose which alert rules reach you and where. Everything is on by default. Rules set by an administrator are marked; rules you create are private to you. To change what a rule looks at (airports, countries, distances, areas) or to choose between the original and your own version, open the <a href="/adsb-data/rule-builder">Rule Builder</a>.</p>
      <div className="tabs">
        <button type="button" className={`tab ${tab === 'mine' ? 'on' : ''}`} onClick={() => setTab('mine')}>My alerts</button>
        {isAdmin && <button type="button" className={`tab ${tab === 'approvals' ? 'on' : ''}`} onClick={() => setTab('approvals')}>Approvals{pendingCount ? ` (${pendingCount})` : ''}</button>}
        {isAdmin && <button type="button" className={`tab ${tab === 'users' ? 'on' : ''}`} onClick={() => setTab('users')}>All users</button>}
        {isAdmin && <button type="button" className={`tab ${tab === 'delivery' ? 'on' : ''}`} onClick={() => setTab('delivery')}>Delivery log</button>}
      </div>
      {tab === 'mine' && <RulesEditor onChanged={refreshPending} />}
      {isAdmin && tab === 'approvals' && <Approvals onChanged={refreshPending} />}
      {isAdmin && tab === 'users' && <UsersView />}
      {isAdmin && tab === 'delivery' && <DeliveryView />}
    </div>
  )
}
