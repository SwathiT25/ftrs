import ReactMarkdown from 'react-markdown'
import { useEffect, useState } from 'react'
import styles from './SocialAlertSessions.module.css'
import PlatformHandlePicker from './PlatformHandlePicker'
import { ENDPOINTS } from './socialApiConfig'
import { authFetch } from '../../../auth/api'
import { useAuth } from '../../../auth/AuthContext'
import { describeSchedule, formatDateTime as formatInZone } from '../../../lib/dateFormat'
import DateInput from '../../../components/DateInput'
import TimeOfDayPicker from '../../../components/TimeOfDayPicker'
import TimezoneSelect from '../../../components/TimezoneSelect'

/*
 * Social Media Insights Alert Sessions, ported from the standalone sm_summarizer app's Alert
 * Sessions tab. Same shell/pattern as AlertSessions.jsx (the News sibling), with three real
 * behavioural differences this component is honest about rather than copying News's text:
 *   - Delete is a hard delete here (social_summarizer_backend's schema cascades
 *     sm_alert_session_runs ON DELETE CASCADE) -- News soft-deletes and keeps history.
 *   - Run Now returns a single run (the session's current due window), not a list of every
 *     missed window -- this backend's runner only catches up on its own 60s ticker.
 *   - Run history has no per-post drill-down endpoint (no "articles covered" list) -- just the
 *     status, window, delivery outcomes and the summary text for each run.
 */

const FREQUENCY_PRESETS = [
  { hours: 24, label: '1x/day (24h)' },
  { hours: 12, label: '2x/day (12h)' },
  { hours: 8, label: '3x/day (8h)' },
  { hours: 6, label: '4x/day (6h)' },
]
const LOOKBACK_OPTIONS = [
  { value: '24h', label: 'Last 24 Hours' },
  { value: '48h', label: 'Last 48 Hours' },
  { value: '7d', label: 'Last 7 Days' },
]

const STATUS_LABEL = { sent: 'Sent', no_results: 'No matches', failed: 'Failed' }

function parseEmailList(value) {
  const seen = new Set()
  const out = []
  for (const raw of value.split(/[,;]+/)) {
    const email = raw.trim()
    if (!email) continue
    const key = email.toLowerCase()
    if (!seen.has(key)) { seen.add(key); out.push(email) }
  }
  return out
}

function looksLikeEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim())
}

function formatTimestampIST(isoStr) {
  if (!isoStr) return '—'
  try {
    const d = new Date(isoStr)
    if (isNaN(d.getTime())) return isoStr
    const options = {
      day: '2-digit', month: '2-digit', year: 'numeric',
      hour: '2-digit', minute: '2-digit', hour12: true,
      timeZone: 'Asia/Kolkata',
    }
    const parts = new Intl.DateTimeFormat('en-GB', options).formatToParts(d)
    let day = '', month = '', year = '', hour = '', minute = '', dayPeriod = ''
    parts.forEach(p => {
      if (p.type === 'day') day = p.value
      if (p.type === 'month') month = p.value
      if (p.type === 'year') year = p.value
      if (p.type === 'hour') hour = p.value
      if (p.type === 'minute') minute = p.value
      if (p.type === 'dayPeriod') dayPeriod = p.value.toLowerCase()
    })
    return `${day}/${month}/${year}, ${hour}:${minute} ${dayPeriod} IST`
  } catch (e) {
    return isoStr
  }
}

function cleanHandleToken(raw) {
  if (!raw) return ''
  const stripped = String(raw).trim().replace(/^@+/, '')
  return stripped ? `@${stripped}` : ''
}

function formatKeywordToken(raw) {
  if (!raw) return ''
  const trimmed = String(raw).trim()
  if (!trimmed) return ''
  if (trimmed.startsWith('@')) {
    const stripped = trimmed.replace(/^@+/, '')
    return stripped ? `@${stripped}` : ''
  }
  return trimmed
}

function formatKeywords(session) {
  const handles = (session.handles || []).map(cleanHandleToken).filter(Boolean)
  const kwList = (session.keyword || '')
    .split(',')
    .map(formatKeywordToken)
    .filter(Boolean)
  const combined = [...handles, ...kwList]
  const seen = new Set()
  const result = []
  for (const item of combined) {
    const key = item.toLowerCase()
    if (!seen.has(key)) {
      seen.add(key)
      result.push(item)
    }
  }
  return result.join(', ') || 'All Content'
}

function formatCurrentWindow(session) {
  if (session.current_window?.window_start && session.current_window?.window_end) {
    return `${formatTimestampIST(session.current_window.window_start)} – ${formatTimestampIST(session.current_window.window_end)}`
  }
  if (session.last_run?.window_start && session.last_run?.window_end) {
    return `${formatTimestampIST(session.last_run.window_start)} – ${formatTimestampIST(session.last_run.window_end)}`
  }
  return 'not yet run'
}

function formatLastRun(session) {
  if (!session.last_run?.run_at) return 'never'
  const time = formatTimestampIST(session.last_run.run_at)
  const status = session.last_run.status === 'sent' ? 'sent' : (STATUS_LABEL[session.last_run.status] || session.last_run.status)
  const posts = session.last_run.post_count ?? 0
  return `${time} – ${status} (${posts} posts)`
}

function formatAlertTimes(session) {
  const tz = session.timezone || 'Asia/Kolkata'
  if (session.alert_times && session.alert_times.length) {
    return `${session.alert_times.join(', ')} (${tz})`
  }
  return `${describeSchedule(session.alert_times || [], tz, undefined, { hour12: false })} (${tz})`
}

function formatDateTime(iso) {
  return iso ? formatInZone(iso) : '—'
}

function postCountLabel(run) {
  const n = run.post_count || 0
  return `${n} post${n === 1 ? '' : 's'}`
}

function emptyDraft() {
  return {
    name: '', keyword: '', mode: 'summary',
    scheduleMode: 'preset', intervalHours: 24, customTimes: [],
    timezone: 'Asia/Kolkata', enabled: true,
    lookback: '24h', lookbackMode: 'preset', startDate: '', endDate: '',
    channels: [], handles: [],
    recipients: '', useTempEmail: false,
  }
}

function draftFromSession(session) {
  const hasCustom = !!(session.custom_times && session.custom_times.length)
  const hasCustomRange = !!session.start_date
  const recipients = session.to_emails || []
  return {
    name: session.name,
    keyword: (session.keyword || '').replace(/@@+/g, '@'),
    mode: session.mode || 'summary',
    scheduleMode: hasCustom ? 'custom' : 'preset',
    intervalHours: session.interval_hours || 24,
    customTimes: hasCustom ? [...session.custom_times] : [],
    timezone: session.timezone, enabled: session.enabled !== false,
    lookback: session.lookback || '24h',
    lookbackMode: hasCustomRange ? 'custom' : 'preset',
    startDate: session.start_date || '', endDate: session.end_date || '',
    channels: session.channels || [],
    handles: (session.handles || []).map(h => String(h).trim().replace(/^@+/, '')),
    // >1 saved recipient only ever came from the ad-hoc field (the analyst <select> only ever
    // holds one) -- reopen it in that mode so the full list is still visible and editable.
    recipients: recipients.join(', '), useTempEmail: recipients.length > 1,
  }
}

function RunHistory({ sessionId, refreshKey }) {
  const [runs, setRuns] = useState(null)

  useEffect(() => {
    authFetch(ENDPOINTS.alertSessionHistory(sessionId))
      .then(data => setRuns(Array.isArray(data) ? data : []))
      .catch(() => setRuns([]))
  }, [sessionId, refreshKey])

  if (runs === null) return <div className={styles.hint}>Loading run history…</div>
  if (runs.length === 0) return <div className={styles.hint}>No runs yet.</div>

  return (
    <div className={styles.runList}>
      {runs.map(run => (
        <div key={run.id} className={styles.runRow}>
          <div className={styles.runSummary}>
            <span className={`${styles.statusBadge} ${styles[`status_${run.status}`] || ''}`}>{STATUS_LABEL[run.status] || run.status}</span>
            <span>{formatDateTime(run.window_start)} – {formatDateTime(run.window_end)}</span>
            <span>{postCountLabel(run)}</span>
          </div>
          <div className={styles.runDetail}>
            {run.error && <div className={styles.error}>{run.error}</div>}
            {(run.deliveries || []).length > 0 && (
              <>
                <div className={styles.hint}>Delivery:</div>
                <ul className={styles.deliveryList}>
                  {run.deliveries.map(d => (
                    <li key={d.recipient_email}>
                      {d.recipient_email} — <span className={d.status === 'sent' ? styles.deliverySent : styles.deliveryFailed}>{d.status}</span>
                      {d.error ? ` (${d.error})` : ''}
                    </li>
                  ))}
                </ul>
              </>
            )}
            {run.summary && (
              <>
                <div className={styles.hint}>Summary:</div>
                <div className={styles.runSummaryText}>
                  <ReactMarkdown>{run.summary}</ReactMarkdown>
                </div>
              </>
            )}
          </div>
        </div>
      ))}
    </div>
  )
}

export default function SocialAlertSessions() {
  const { user, isAdmin } = useAuth()
  const [sessions, setSessions] = useState(null)
  const [editingId, setEditingId] = useState(null) // 'new' | session id | null
  const [draft, setDraft] = useState(emptyDraft())
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState(null)
  const [expandedRuns, setExpandedRuns] = useState(null)
  const [runningId, setRunningId] = useState(null)
  const [viewFilter, setViewFilter] = useState('mine')
  const [otherUsers, setOtherUsers] = useState([])
  const [analysts, setAnalysts] = useState([])

  useEffect(() => {
    authFetch(ENDPOINTS.alertUsers)
      .then(data => setAnalysts(((data && data.users) || []).filter(u => u.email)))
      .catch(err => console.error('Failed to load analyst roster:', err))
  }, [])

  const loadSessions = (filter = viewFilter) => {
    const params = new URLSearchParams()
    if (filter === 'all') params.set('all_users', 'true')
    else if (filter !== 'mine') params.set('user_id', filter)
    const qs = params.toString()
    authFetch(qs ? `${ENDPOINTS.alertSessions}?${qs}` : ENDPOINTS.alertSessions)
      .then(data => setSessions(data.sessions || []))
      .catch(err => { console.error('Failed to load social alert sessions:', err); setSessions([]) })
  }

  const handleViewFilterChange = (e) => {
    const filter = e.target.value
    setViewFilter(filter)
    loadSessions(filter)
  }

  useEffect(() => { loadSessions() }, [])

  useEffect(() => {
    if (!isAdmin) return
    authFetch(ENDPOINTS.usersList).then(data => setOtherUsers(data.users || [])).catch(err => {
      console.error('Failed to load user roster:', err)
    })
  }, [isAdmin])

  // Always resolved, not admin-gated: the reference app shows "Created by" on every card. A
  // session's own account can always name itself (useAuth already has it); naming someone
  // else's session needs the admin-only roster, which only loads for admins in the first place.
  const createdByLabel = (session) => {
    if (session.user_id === user?.id) return user?.full_name || user?.username || 'you'
    const u = otherUsers.find(o => o.id === session.user_id)
    return u ? (u.full_name || u.username) : `user #${session.user_id}`
  }

  const startCreate = () => { setDraft(emptyDraft()); setEditingId('new'); setMessage(null) }
  const startEdit = (session) => { setDraft(draftFromSession(session)); setEditingId(session.id); setMessage(null) }
  const cancelEdit = () => { setEditingId(null); setMessage(null) }

  const recipients = parseEmailList(draft.recipients)
  const recipientsValid = recipients.length > 0 && recipients.every(looksLikeEmail)

  const handleSave = async () => {
    if (!draft.name.trim()) { setMessage({ kind: 'error', text: 'Give this session a name.' }); return }
    if (!recipientsValid) { setMessage({ kind: 'error', text: 'Enter at least one valid recipient email.' }); return }
    if (!draft.keyword.trim() && !draft.handles.length) {
      setMessage({ kind: 'error', text: 'Enter a keyword/@handle, or pick at least one handle to watch.' })
      return
    }
    const customTimes = [...new Set(draft.customTimes.filter(Boolean))].sort()
    if (draft.scheduleMode === 'custom' && customTimes.length === 0) {
      setMessage({ kind: 'error', text: 'Add at least one custom alert time.' })
      return
    }
    const cleanKeyword = (draft.keyword || '')
      .split(',')
      .map(k => {
        const t = k.trim()
        if (t.startsWith('@')) return `@${t.replace(/^@+/, '')}`
        return t
      })
      .filter(Boolean)
      .join(', ')

    const cleanHandles = (draft.handles || []).map(h => String(h).trim().replace(/^@+/, '')).filter(Boolean)

    const body = {
      name: draft.name.trim(),
      keyword: cleanKeyword,
      handles: cleanHandles,
      channels: draft.channels,
      to_emails: recipients,
      schedule_mode: draft.scheduleMode,
      interval_hours: draft.scheduleMode === 'preset' ? draft.intervalHours : 24,
      custom_times: draft.scheduleMode === 'custom' ? customTimes : [],
      timezone: draft.timezone,
      enabled: draft.enabled,
      mode: draft.mode,
      lookback: draft.lookback,
      start_date: draft.startDate || null,
      end_date: draft.endDate || null,
    }
    setSaving(true)
    setMessage(null)
    try {
      if (editingId === 'new') {
        await authFetch(ENDPOINTS.alertSessions, { method: 'POST', body: JSON.stringify(body) })
      } else {
        await authFetch(ENDPOINTS.alertSession(editingId), { method: 'PUT', body: JSON.stringify(body) })
      }
      setMessage({ kind: 'success', text: 'Saved.' })
      setEditingId(null)
      loadSessions()
    } catch (err) {
      console.error('Failed to save social alert session:', err)
      setMessage({ kind: 'error', text: err.message || 'Failed to save session.' })
    } finally {
      setSaving(false)
    }
  }

  const handleStatusToggle = async (session) => {
    try {
      await authFetch(ENDPOINTS.alertSession(session.id), {
        method: 'PUT',
        body: JSON.stringify({ ...draftFromSessionForToggle(session), enabled: !session.enabled }),
      })
      loadSessions()
    } catch (err) {
      setMessage({ kind: 'error', text: err.message || 'Failed to update status.' })
    }
  }

  // PUT replaces the whole row (unlike News's PATCH-style partial update), so pausing/resuming
  // from the session list has to resend every field, not just `enabled`.
  function draftFromSessionForToggle(session) {
    return {
      name: session.name, keyword: session.keyword || '',
      handles: session.handles || [], channels: session.channels || [],
      to_emails: session.to_emails || [],
      schedule_mode: session.schedule_mode || 'preset',
      interval_hours: session.interval_hours || 24,
      custom_times: session.custom_times || [],
      timezone: session.timezone, mode: session.mode || 'summary',
      lookback: session.lookback || '24h',
      start_date: session.start_date || null, end_date: session.end_date || null,
    }
  }

  const handleDelete = async (session) => {
    if (!window.confirm(`Delete "${session.name}"? This cannot be undone and its run history will be deleted too.`)) return
    try {
      await authFetch(ENDPOINTS.alertSession(session.id), { method: 'DELETE' })
      loadSessions()
    } catch (err) {
      setMessage({ kind: 'error', text: err.message || 'Failed to delete session.' })
    }
  }

  const handleRunNow = async (session) => {
    setRunningId(session.id)
    setMessage(null)
    try {
      const run = await authFetch(ENDPOINTS.alertSessionRunNow(session.id), { method: 'POST' })
      const span = `${formatDateTime(run.window_start)} – ${formatDateTime(run.window_end)}`
      if (run.status === 'failed') {
        setMessage({ kind: 'error', text: `Run failed for ${span}: ${run.error || 'unknown error'}` })
      } else if (run.status === 'no_results') {
        setMessage({ kind: 'success', text: `No matching posts for ${span} — nothing to email.` })
      } else {
        setMessage({ kind: 'success', text: `Report sent for ${span} (${postCountLabel(run)}).` })
      }
      loadSessions()
    } catch (err) {
      setMessage({ kind: 'error', text: err.message || 'Run failed.' })
    } finally {
      setRunningId(null)
    }
  }

  // Numbered-step layout matches the reference app's own "CREATE ALERT SESSION" modal exactly
  // (http://10.10.116.215:8085/), including its step numbering -- this is a dialog there, not an
  // inline panel, so it's rendered as one here too (see the modal markup below), not per-card.
  const editModal = (
    <div className={styles.modalBackdrop} onClick={cancelEdit}>
      <div className={styles.modal} onClick={e => e.stopPropagation()}>
        <div className={styles.modalHeader}>
          <h2 className={styles.modalTitle}>{editingId === 'new' ? 'CREATE ALERT SESSION' : 'EDIT ALERT SESSION'}</h2>
          <button type="button" className={styles.modalClose} onClick={cancelEdit} aria-label="Close">✕</button>
        </div>

        <div className={styles.modalBody}>
          <div className={styles.step}>
            <label className={styles.stepLabel}>1. SESSION NAME <span style={{ color: 'var(--blue-electric)' }}>*</span></label>
            <input className={styles.input} type="text" value={draft.name} placeholder="e.g. Regional Crisis Watch"
                   onChange={e => setDraft(d => ({ ...d, name: e.target.value }))} />
          </div>

          <PlatformHandlePicker
            variant="list"
            channels={draft.channels} onChannelsChange={codes => setDraft(d => ({ ...d, channels: codes }))}
            handles={draft.handles} onHandlesChange={codes => setDraft(d => ({ ...d, handles: codes }))}
            keyword={draft.keyword} onKeywordChange={kw => setDraft(d => ({ ...d, keyword: kw }))}
          />

          <div className={styles.step}>
            <label className={styles.stepLabel}>4. Initial lookback date range</label>
            <div className={styles.hint}>Controls how far back in the database to fetch posts for your first initial alert report.</div>
            <div className={styles.toggleGroup}>
              {LOOKBACK_OPTIONS.map(opt => (
                <button key={opt.value} type="button"
                        className={`${styles.modeBtn} ${draft.lookbackMode === 'preset' && draft.lookback === opt.value ? styles.modeBtnActive : ''}`}
                        onClick={() => setDraft(d => ({ ...d, lookback: opt.value, lookbackMode: 'preset', startDate: '', endDate: '' }))}>
                  {opt.label}
                </button>
              ))}
              <button type="button" className={`${styles.modeBtn} ${draft.lookbackMode === 'custom' ? styles.modeBtnActive : ''}`}
                      onClick={() => setDraft(d => ({ ...d, lookbackMode: 'custom' }))}>
                Custom Range
              </button>
            </div>
            {draft.lookbackMode === 'custom' && (
              <div className={styles.dateRangeRow}>
                <DateInput className={styles.input} type="date" value={draft.startDate}
                           onChange={e => setDraft(d => ({ ...d, startDate: e.target.value }))} />
                <span className={styles.rangeSep}>to</span>
                <DateInput className={styles.input} type="date" value={draft.endDate}
                           onChange={e => setDraft(d => ({ ...d, endDate: e.target.value }))} />
              </div>
            )}
          </div>

          <div className={styles.step}>
            <label className={styles.stepLabel}>5. Recurring alert frequency</label>
            <div className={styles.toggleGroup}>
              {FREQUENCY_PRESETS.map(p => (
                <button key={p.hours} type="button"
                        className={`${styles.modeBtn} ${draft.scheduleMode === 'preset' && draft.intervalHours === p.hours ? styles.modeBtnActive : ''}`}
                        onClick={() => setDraft(d => ({ ...d, scheduleMode: 'preset', intervalHours: p.hours }))}>
                  {p.label}
                </button>
              ))}
              <button type="button" className={`${styles.modeBtn} ${draft.scheduleMode === 'custom' ? styles.modeBtnActive : ''}`}
                      onClick={() => setDraft(d => ({ ...d, scheduleMode: 'custom', customTimes: d.customTimes.length ? d.customTimes : ['00:00'] }))}>
                Custom
              </button>
            </div>

            {draft.scheduleMode === 'custom' ? (
              <div className={styles.customTimesList}>
                {draft.customTimes.map((time, i) => (
                  <div key={i} className={styles.customTimeRow}>
                    <TimeOfDayPicker value={time} aria-label={`Alert time ${i + 1}`}
                           onChange={e => setDraft(d => ({ ...d, customTimes: d.customTimes.map((t, ti) => ti === i ? e.target.value : t) }))} />
                    <button type="button" className={styles.removeTimeBtn}
                            onClick={() => setDraft(d => ({ ...d, customTimes: d.customTimes.filter((_, ti) => ti !== i) }))}>
                      Remove
                    </button>
                  </div>
                ))}
                <button type="button" className={styles.addTimeBtn}
                        onClick={() => setDraft(d => ({ ...d, customTimes: [...d.customTimes, '00:00'] }))}>
                  + Add time
                </button>
                <div className={styles.hint}>
                  You'll be alerted at: {describeSchedule([...draft.customTimes].sort(), draft.timezone, undefined, { hour12: true })}
                </div>
              </div>
            ) : (
              <div className={styles.hint}>
                You'll be alerted at: {describeSchedule(alertTimesPreview(draft.intervalHours), draft.timezone, undefined, { hour12: true })}
              </div>
            )}
          </div>

          <div className={styles.step}>
            <div className={styles.stepHeader}>
              <label className={styles.stepLabel}>6. Send alert report to *</label>
              <button type="button" className={styles.tempEmailToggle}
                      onClick={() => setDraft(d => ({ ...d, useTempEmail: !d.useTempEmail, recipients: '' }))}>
                {draft.useTempEmail ? '✕ Use analyst list' : '+ Custom email'}
              </button>
            </div>
            {draft.useTempEmail ? (
              <input className={styles.input} type="text" value={draft.recipients}
                     placeholder="name@example.com, another@example.com"
                     onChange={e => setDraft(d => ({ ...d, recipients: e.target.value }))} />
            ) : (
              <select className={styles.input} value={draft.recipients}
                      onChange={e => setDraft(d => ({ ...d, recipients: e.target.value }))}>
                <option value="">{analysts.length ? 'choose an analyst…' : 'loading analysts…'}</option>
                {analysts.map(a => <option key={a.id} value={a.email}>{a.name} ({a.email})</option>)}
              </select>
            )}
          </div>

          <div className={styles.fieldRow}>
            <div className={styles.step}>
              <label className={styles.stepLabel}>Timezone</label>
              <TimezoneSelect className={styles.input} value={draft.timezone} onChange={tz => setDraft(d => ({ ...d, timezone: tz }))} />
            </div>
            <div className={styles.step}>
              <label className={styles.stepLabel}>Status</label>
              <div className={styles.toggleGroup}>
                <button type="button" className={`${styles.modeBtn} ${draft.enabled ? styles.modeBtnActive : ''}`}
                        onClick={() => setDraft(d => ({ ...d, enabled: true }))}>Active</button>
                <button type="button" className={`${styles.modeBtn} ${!draft.enabled ? styles.modeBtnActive : ''}`}
                        onClick={() => setDraft(d => ({ ...d, enabled: false }))}>Paused</button>
              </div>
            </div>
          </div>
        </div>

        <div className={styles.modalActions}>
          <button type="button" className={styles.saveBtn} onClick={handleSave} disabled={saving}>
            {saving ? 'Saving…' : 'Save session'}
          </button>
          <button type="button" className={styles.testBtn} onClick={cancelEdit}>Cancel</button>
        </div>
      </div>
    </div>
  )

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <div>
          <div className={styles.title}>ALERT SESSIONS</div>
          <div className={styles.subtitle}>Persistent, independently-scheduled alerts by taxonomy topic and/or keyword — each session has its own recipients and schedule.</div>
        </div>

        <div className={styles.headerActions}>
          {isAdmin && (
            <label className={styles.viewFilter}>
              <span className={styles.label}>Viewing</span>
              <select className={styles.input} value={viewFilter} onChange={handleViewFilterChange}>
                <option value="mine">My alerts</option>
                <option value="all">All users</option>
                {otherUsers.filter(u => u.id !== user?.id).map(u => (
                  <option key={u.id} value={u.id}>{u.full_name || u.username}</option>
                ))}
              </select>
            </label>
          )}
          {editingId === null && (
            <button type="button" className={styles.saveBtn} onClick={startCreate}>+ New session</button>
          )}
        </div>
      </div>

      {message && <div className={message.kind === 'error' ? styles.error : styles.success}>{message.text}</div>}

      {editingId !== null && editModal}

      <div className={styles.sessionList}>
        {sessions === null && <div className={styles.hint}>Loading sessions…</div>}
        {sessions !== null && sessions.length === 0 && <div className={styles.hint}>No alert sessions yet.</div>}
        {sessions !== null && sessions.map(session => {
          return (
            <div key={session.id} className={styles.sessionCard}>
              <div className={styles.sessionCardHeader}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                  <span className={`${styles.statusBadge} ${session.enabled ? styles.status_active : styles.status_paused}`}>
                    {session.enabled ? 'ACTIVE' : 'PAUSED'}
                  </span>
                  <span className={styles.sessionName}>
                    {session.name} <span className={styles.sessionCardId}>#{session.id}</span>
                  </span>
                </div>
                <div className={styles.sessionActions}>
                  <button type="button" className={styles.cardActionBtn} disabled={runningId === session.id} onClick={() => handleRunNow(session)}>
                    {runningId === session.id ? 'Running…' : 'Run now'}
                  </button>
                  <button type="button" className={styles.cardActionBtn} onClick={() => startEdit(session)}>Edit</button>
                  <button type="button" className={styles.cardActionBtn} onClick={() => handleStatusToggle(session)}>
                    {session.enabled ? 'Pause' : 'Resume'}
                  </button>
                  <button type="button" className={styles.cardDeleteBtn} onClick={() => handleDelete(session)}>Delete</button>
                </div>
              </div>

              <div className={styles.sessionMeta}>
                <div><strong className={styles.metaLabel}>KEYWORDS:</strong> {formatKeywords(session)}</div>
                <div><strong className={styles.metaLabel}>PLATFORMS:</strong> {(session.channels && session.channels.length) ? session.channels.join(', ') : 'All Platforms'}</div>
                <div><strong className={styles.metaLabel}>RECIPIENTS:</strong> {(session.to_emails || []).join(', ') || 'No recipients'}</div>
                <div><strong className={styles.metaLabel}>CREATED BY:</strong> {createdByLabel(session)} on {formatTimestampIST(session.created_at)}</div>
                <div><strong className={styles.metaLabel}>ALERT TIMES:</strong> {formatAlertTimes(session)}</div>
                <div><strong className={styles.metaLabel}>CURRENT WINDOW:</strong> {formatCurrentWindow(session)}</div>
                <div><strong className={styles.metaLabel}>LAST RUN:</strong> {formatLastRun(session)}</div>
                <div><strong className={styles.metaLabel}>NEXT RUN:</strong> {formatTimestampIST(session.next_run)}</div>
              </div>

              <div className={styles.sessionCardFooter}>
                <button type="button" className={styles.historyToggleBtn}
                        onClick={() => setExpandedRuns(prev => (prev === session.id ? null : session.id))}>
                  {expandedRuns === session.id ? '▲ Hide run history' : '▼ Show run history'}
                </button>
              </div>
              {expandedRuns === session.id && (
                <RunHistory sessionId={session.id} refreshKey={`${session.last_run ? session.last_run.run_at : ''}|${session.enabled}`} />
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function alertTimesPreview(intervalHours) {
  const times = []
  for (let h = 0; h < 24; h += intervalHours) times.push(`${String(h).padStart(2, '0')}:00`)
  return times
}
