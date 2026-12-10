import ReactMarkdown from 'react-markdown'
import { useEffect, useState } from 'react'
import styles from './AlertSessions.module.css'
import TaxonomyPicker from './TaxonomyPicker'
import CountryPicker from './CountryPicker'
import SourcePicker from './SourcePicker'
import { describeSources, normalizeSelection } from './sources'
import { ENDPOINTS } from './apiConfig'
import { authFetch } from '../../../auth/api'
import { useAuth } from '../../../auth/AuthContext'
import { IST_TZ, describeSchedule, formatDateTime as formatInZone } from '../../../lib/dateFormat'
import TimeOfDayPicker from '../../../components/TimeOfDayPicker'
import TimezoneSelect from '../../../components/TimezoneSelect'

const FREQUENCY_PRESETS = [
  { hours: 24, label: '1×/day (24h)' },
  { hours: 12, label: '2×/day (12h)' },
  { hours: 8, label: '3×/day (8h)' },
  { hours: 6, label: '4×/day (6h)' },
]

const STATUS_LABEL = { active: 'Active', paused: 'Paused', deleted: 'Deleted' }

function parseEmailList(value) {
  const seen = new Set()
  const out = []
  for (const raw of value.split(/[,;]+/)) {
    const email = raw.trim()
    if (!email) continue
    const key = email.toLowerCase()
    if (!seen.has(key)) {
      seen.add(key)
      out.push(email)
    }
  }
  return out
}

function looksLikeEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim())
}

// Rendered in the module's chosen zone (src/lib/dateFormat.js); a session's own zone only governs
// when its alerts fire, shown via describeSchedule.
function formatDateTime(iso) {
  return iso ? formatInZone(iso) : '—'
}

// Raw SMTP errors ("(550, b'5.4.5 Daily user sending limit exceeded...')") in plain words.
function describeDeliveryError(error) {
  if (!error) return ''
  const text = error.toLowerCase()
  if (text.includes('5.4.5') || text.includes('sending limit') || text.includes('sending paused')) {
    return 'mail account reached its daily sending limit — will be retried'
  }
  if (text.includes('username and password not accepted') || text.includes('535')) {
    return 'mail login rejected — the sending account\'s app password needs checking'
  }
  if (text.includes('connection unexpectedly closed') || text.includes('timed out')) {
    return 'mail server dropped the connection — will be retried'
  }
  return error
}

function articleCountLabel(run) {
  const shown = run.article_count
  const total = run.config_snapshot && run.config_snapshot.matched_total
  const noun = `article${shown === 1 ? '' : 's'}`
  return total && total > shown ? `${shown} of ${total} ${noun}` : `${shown} ${noun}`
}

function emptyDraft() {
  return {
    name: '', keywords: '', mode: 'current',
    scheduleMode: 'preset', intervalHours: 12, customTimes: [],
    // A schedule's zone is its own setting (IST by default), not the viewer's display zone.
    timezone: IST_TZ, status: 'active',
    domainCodes: new Set(), categoryCodes: new Set(), topicCodes: new Set(),
    taxonomyCodes: [],
    countries: [],
    sources: ['all'],
    recipients: '',
  }
}

function draftFromSession(session) {
  const hasCustom = !!(session.custom_times && session.custom_times.length)
  return {
    name: session.name, keywords: session.keywords,
    mode: session.mode,
    scheduleMode: hasCustom ? 'custom' : 'preset',
    intervalHours: session.interval_hours || 12,
    customTimes: hasCustom ? [...session.custom_times] : [],
    timezone: session.timezone,
    status: session.status,
    domainCodes: new Set(session.domain_codes), categoryCodes: new Set(session.category_codes),
    topicCodes: new Set(session.topic_codes), recipients: session.recipients.join(', '),
    taxonomyCodes: session.taxonomy_codes || [],
    countries: session.countries || [],
    sources: normalizeSelection(session.sources),
  }
}

function RunHistory({ sessionId, refreshKey }) {
  const [runs, setRuns] = useState(null)
  const [openRunId, setOpenRunId] = useState(null)
  const [runDetail, setRunDetail] = useState(null)
  const [showArticles, setShowArticles] = useState(false)

  // "(see #12)" in the summary -> open the article list and jump to article 12.
  const jumpToArticle = (runId, number) => {
    setShowArticles(true)
    window.setTimeout(() => {
      const el = document.getElementById(`alert-src-${runId}-${number}`)
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }, 50)
  }

  // refreshKey changes after Run Now / Pause / Edit, so the list doesn't stay stale.
  useEffect(() => {
    authFetch(ENDPOINTS.alertSessionRuns(sessionId))
      .then(setRuns)
      .catch(() => setRuns([]))
  }, [sessionId, refreshKey])

  const openRun = (runId) => {
    if (openRunId === runId) { setOpenRunId(null); setRunDetail(null); return }
    setOpenRunId(runId)
    setRunDetail(null)
    setShowArticles(false)
    authFetch(ENDPOINTS.alertSessionRun(sessionId, runId)).then(setRunDetail).catch(() => setRunDetail(null))
  }

  if (runs === null) return <div className={styles.hint}>Loading run history…</div>
  if (runs.length === 0) return <div className={styles.hint}>No runs yet.</div>

  return (
    <div className={styles.runList}>
      {runs.map(run => (
        <div key={run.id} className={styles.runRow}>
          <div className={styles.runSummary} onClick={() => openRun(run.id)}>
            <span className={`${styles.statusBadge} ${styles[`status_${run.status}`] || ''}`}>
              {run.status}
            </span>
            <span>{formatDateTime(run.window_start)} – {formatDateTime(run.window_end)}</span>
            {run.config_snapshot?.trigger === 'run_now' && <span className={styles.runNowBadge}>RUN NOW</span>}
            {run.config_snapshot?.sources && <span className={styles.hint}>{describeSources(run.config_snapshot.sources)}</span>}
            <span>{articleCountLabel(run)}</span>
            <span className={styles.hint}>{openRunId === run.id ? '▲' : '▼'}</span>
          </div>
          {openRunId === run.id && (
            <div className={styles.runDetail}>
              {!runDetail ? <div className={styles.hint}>Loading…</div> : (
                <>
                  {run.error && <div className={styles.error}>{run.error}</div>}
                  <div className={styles.hint}>Delivery:</div>
                  <ul className={styles.deliveryList}>
                    {runDetail.deliveries.map(d => (
                      <li key={d.email}>
                        {d.email} — <span className={d.status === 'sent' ? styles.deliverySent : styles.deliveryFailed}>
                          {d.status}
                        </span>
                        {d.error ? ` (${describeDeliveryError(d.error)})` : ''}
                      </li>
                    ))}
                    {runDetail.deliveries.length === 0 && <li>No deliveries recorded.</li>}
                  </ul>
                  <div className={styles.hint}>Summary:</div>
                  <div className={styles.runSummaryText}>
                    {runDetail.summary ? (
                      <ReactMarkdown
                        components={{
                          a: ({ href, children }) => (href && href.startsWith('#src-')
                            ? <a href={href} onClick={(e) => { e.preventDefault(); jumpToArticle(run.id, href.slice(5)) }}>{children}</a>
                            : <a href={href} target="_blank" rel="noreferrer">{children}</a>),
                        }}
                      >
                        {runDetail.summary.replace(/#(\d+)/g, (m, n) => `[#${n}](#src-${n})`)}
                      </ReactMarkdown>
                    ) : <span className={styles.hint}>No summary for this run.</span>}
                  </div>
                  <button type="button" className={styles.tempEmailToggle}
                          onClick={() => setShowArticles(v => !v)}>
                    {showArticles ? '▾' : '▸'} Articles covered ({runDetail.articles.length})
                  </button>
                  {showArticles && (
                    <ul className={styles.articleList}>
                      {runDetail.articles.map((a, i) => (
                        <li key={a.ordinal ?? i} id={`alert-src-${run.id}-${(a.ordinal ?? i) + 1}`}>
                          <span className={styles.hint}>#{(a.ordinal ?? i) + 1}</span>{' '}
                          <a href={a.article_url} target="_blank" rel="noreferrer">{a.headline || a.article_url}</a>
                          {' — '}{a.source}
                        </li>
                      ))}
                    </ul>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

export default function AlertSessions() {
  const { user, isAdmin } = useAuth()
  const [sessions, setSessions] = useState(null)
  const [editingId, setEditingId] = useState(null) // 'new' | session id | null
  const [draft, setDraft] = useState(emptyDraft())
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState(null)
  const [expandedRuns, setExpandedRuns] = useState(null)
  const [runningId, setRunningId] = useState(null)
  // Admin-only "viewing" filter: 'mine' (default, same as a non-admin always gets) | 'all' |
  // a specific user's id (string, since <select> values are always strings).
  const [viewFilter, setViewFilter] = useState('mine')
  const [otherUsers, setOtherUsers] = useState([])

  const loadSessions = (filter = viewFilter) => {
    const params = new URLSearchParams()
    if (filter === 'all') params.set('all_users', 'true')
    else if (filter !== 'mine') params.set('user_id', filter)
    const qs = params.toString()
    authFetch(qs ? `${ENDPOINTS.alertSessions}?${qs}` : ENDPOINTS.alertSessions).then(setSessions).catch(err => {
      console.error('Failed to load alert sessions:', err)
      setSessions([])
    })
  }

  const handleViewFilterChange = (e) => {
    const filter = e.target.value
    setViewFilter(filter)
    loadSessions(filter)
  }

  useEffect(() => {
    loadSessions()
  }, [])

  useEffect(() => {
    if (!isAdmin) return
    authFetch(ENDPOINTS.usersList).then(data => setOtherUsers(data.users || [])).catch(err => {
      console.error('Failed to load user roster:', err)
    })
  }, [isAdmin])

  const startCreate = () => { setDraft(emptyDraft()); setEditingId('new'); setMessage(null) }
  const startEdit = (session) => { setDraft(draftFromSession(session)); setEditingId(session.id); setMessage(null) }
  const cancelEdit = () => { setEditingId(null); setMessage(null) }

  const recipients = parseEmailList(draft.recipients)
  const recipientsValid = recipients.length > 0 && recipients.every(looksLikeEmail)

  const handleSave = async () => {
    if (!draft.name.trim()) { setMessage({ kind: 'error', text: 'Give this session a name.' }); return }
    if (!recipientsValid) { setMessage({ kind: 'error', text: 'Enter at least one valid recipient email.' }); return }
    if (!draft.taxonomyCodes.length && !draft.domainCodes.size && !draft.categoryCodes.size
        && !draft.topicCodes.size && !draft.keywords.trim()) {
      setMessage({ kind: 'error', text: 'Select at least one taxonomy item, or enter keywords.' })
      return
    }
    const customTimes = [...new Set(draft.customTimes.filter(Boolean))].sort()
    if (draft.scheduleMode === 'custom' && customTimes.length === 0) {
      setMessage({ kind: 'error', text: 'Add at least one custom alert time.' })
      return
    }
    const body = {
      name: draft.name.trim(),
      keywords: draft.keywords.trim(),
      mode: draft.mode,
      interval_hours: draft.scheduleMode === 'preset' ? draft.intervalHours : null,
      custom_times: draft.scheduleMode === 'custom' ? customTimes : null,
      timezone: draft.timezone,
      status: draft.status,
      domain_codes: [...draft.domainCodes],
      category_codes: [...draft.categoryCodes],
      topic_codes: [...draft.topicCodes],
      taxonomy_codes: draft.taxonomyCodes,
      countries: draft.countries,
      sources: normalizeSelection(draft.sources),
      recipients,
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
      console.error('Failed to save alert session:', err)
      setMessage({ kind: 'error', text: err.message || 'Failed to save session.' })
    } finally {
      setSaving(false)
    }
  }

  const handleStatusToggle = async (session) => {
    const nextStatus = session.status === 'active' ? 'paused' : 'active'
    try {
      await authFetch(ENDPOINTS.alertSession(session.id), {
        method: 'PUT', body: JSON.stringify({ status: nextStatus }),
      })
      loadSessions()
    } catch (err) {
      setMessage({ kind: 'error', text: err.message || 'Failed to update status.' })
    }
  }

  const handleDelete = async (session) => {
    if (!window.confirm(`Delete "${session.name}"? Its run history will be preserved.`)) return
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
      const runs = await authFetch(ENDPOINTS.alertSessionRunNow(session.id), { method: 'POST' })
      const last = runs[runs.length - 1]
      const span = last ? `${formatDateTime(last.window_start)} – ${formatDateTime(last.window_end)}` : ''
      const scheduledNote = session.next_run
        ? ` The scheduled alert at ${formatDateTime(session.next_run)} will still be sent as usual.`
        : ''
      if (!last) {
        setMessage({ kind: 'success', text: 'Nothing new since the last report (it was less than a minute ago).' })
      } else if (last.status === 'failed') {
        setMessage({ kind: 'error', text: `Run failed for ${span}: ${last.error || 'unknown error'}` })
      } else if (last.status === 'no_results') {
        setMessage({ kind: 'success', text: `No matching articles for ${span} — nothing to email.${scheduledNote}` })
      } else {
        setMessage({
          kind: last.status === 'partial' ? 'error' : 'success',
          text: `${last.status === 'partial' ? 'Report generated but some emails failed' : 'Report sent'} for ${span} (${last.article_count} article${last.article_count === 1 ? '' : 's'}).${scheduledNote}`,
        })
      }
      loadSessions()
    } catch (err) {
      setMessage({ kind: 'error', text: err.message || 'Run failed.' })
    } finally {
      setRunningId(null)
    }
  }


  // The edit form. A NEW session opens it at the top; EDITING a session opens it right inside that session's card,
  // so the form appears where the Edit button was clicked and the user never has to scroll up to find it.
  const editPanel = (
      <div className={styles.editPanel}>
        <div className={styles.controlGroup}>
          <label className={styles.label}>Session name</label>
          <input className={styles.input} type="text" value={draft.name}
                 onChange={e => setDraft(d => ({ ...d, name: e.target.value }))} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Keywords (optional, comma-separated)</label>
          <input className={styles.input} type="text" value={draft.keywords}
                 placeholder="e.g. Kashmir, border, arms seizure"
                 onChange={e => setDraft(d => ({ ...d, keywords: e.target.value }))} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Country (optional)</label>
          <CountryPicker value={draft.countries}
                         onChange={codes => setDraft(d => ({ ...d, countries: codes }))} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Source (optional)</label>
          <SourcePicker value={draft.sources} countries={draft.countries}
                        onChange={next => setDraft(d => ({ ...d, sources: next }))} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Taxonomy — Domain / Topic / Category / Sub-Topic</label>
          <TaxonomyPicker value={draft.taxonomyCodes}
                          onChange={codes => setDraft(d => ({ ...d, taxonomyCodes: codes }))} />
          {(draft.domainCodes.size + draft.categoryCodes.size + draft.topicCodes.size > 0) && (
            <div className={styles.hint}>
              Earlier taxonomy selections still active for this session:{' '}
              {[...draft.domainCodes, ...draft.categoryCodes, ...draft.topicCodes].join(', ')}
            </div>
          )}
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Recipients (comma-separated emails)</label>
          <input className={styles.input} type="text" value={draft.recipients}
                 placeholder="name@example.com, another@example.com"
                 onChange={e => setDraft(d => ({ ...d, recipients: e.target.value }))} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Frequency</label>
          <div className={styles.toggleGroup}>
            {FREQUENCY_PRESETS.map(p => (
              <button key={p.hours} type="button"
                      className={`${styles.modeBtn} ${draft.scheduleMode === 'preset' && draft.intervalHours === p.hours ? styles.modeBtnActive : ''}`}
                      onClick={() => setDraft(d => ({ ...d, scheduleMode: 'preset', intervalHours: p.hours }))}>
                {p.label}
              </button>
            ))}
            <button type="button"
                    className={`${styles.modeBtn} ${draft.scheduleMode === 'custom' ? styles.modeBtnActive : ''}`}
                    onClick={() => setDraft(d => ({
                      ...d, scheduleMode: 'custom',
                      customTimes: d.customTimes.length ? d.customTimes : ['00:00'],
                    }))}>
              Custom
            </button>
          </div>

          {draft.scheduleMode === 'custom' ? (
            <div className={styles.customTimesList}>
              {draft.customTimes.map((time, i) => (
                <div key={i} className={styles.customTimeRow}>
                  <TimeOfDayPicker value={time} aria-label={`Alert time ${i + 1}`}
                         onChange={e => setDraft(d => ({
                           ...d, customTimes: d.customTimes.map((t, ti) => ti === i ? e.target.value : t),
                         }))} />
                  <button type="button" className={styles.removeTimeBtn}
                          onClick={() => setDraft(d => ({
                            ...d, customTimes: d.customTimes.filter((_, ti) => ti !== i),
                          }))}>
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

        <div className={styles.controlGroup}>
          <label className={styles.label}>Timezone</label>
          <TimezoneSelect className={styles.input} value={draft.timezone}
                          onChange={tz => setDraft(d => ({ ...d, timezone: tz }))} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Status</label>
          <div className={styles.toggleGroup}>
            <button type="button" className={`${styles.modeBtn} ${draft.status === 'active' ? styles.modeBtnActive : ''}`}
                    onClick={() => setDraft(d => ({ ...d, status: 'active' }))}>Active</button>
            <button type="button" className={`${styles.modeBtn} ${draft.status === 'paused' ? styles.modeBtnActive : ''}`}
                    onClick={() => setDraft(d => ({ ...d, status: 'paused' }))}>Paused</button>
          </div>
        </div>

        <div className={styles.actions}>
          <button type="button" className={styles.saveBtn} onClick={handleSave} disabled={saving}>
            {saving ? 'Saving…' : 'Save session'}
          </button>
          <button type="button" className={styles.testBtn} onClick={cancelEdit}>Cancel</button>
        </div>
      </div>
  )

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <div>
          <div className={styles.title}>ALERT SESSIONS</div>
          <div className={styles.subtitle}>
            Persistent, independently-scheduled alerts by taxonomy topic and/or keyword — each session has its own recipients and schedule.
          </div>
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

      {message && (
        <div className={message.kind === 'error' ? styles.error : styles.success}>{message.text}</div>
      )}

      {editingId === 'new' && editPanel}

      <div className={styles.sessionList}>
        {sessions === null && <div className={styles.hint}>Loading sessions…</div>}
        {sessions !== null && sessions.length === 0 && <div className={styles.hint}>No alert sessions yet.</div>}
        {sessions !== null && sessions.map(session => (
          <div key={session.id} className={styles.sessionCard}>
            <div className={styles.sessionCardHeader}>
              <div>
                <span className={`${styles.statusBadge} ${styles[`status_${session.status}`] || ''}`}>
                  {STATUS_LABEL[session.status] || session.status}
                </span>
                <strong className={styles.sessionName}>{session.name}</strong>
                <span className={styles.hint}> #{session.id}</span>
              </div>
              <div className={styles.sessionActions}>
                <button type="button" className={styles.testBtn} disabled={runningId === session.id}
                        onClick={() => handleRunNow(session)}>
                  {runningId === session.id ? 'Running…' : 'Run now'}
                </button>
                <button type="button" className={styles.testBtn} onClick={() => startEdit(session)}>Edit</button>
                <button type="button" className={styles.testBtn} onClick={() => handleStatusToggle(session)}>
                  {session.status === 'active' ? 'Pause' : 'Resume'}
                </button>
                <button type="button" className={styles.dangerBtn} onClick={() => handleDelete(session)}>Delete</button>
              </div>
            </div>

            {editingId === session.id && editPanel}

            <div className={styles.sessionMeta}>
              {session.keywords && <div><span className={styles.metaLabel}>Keywords:</span> {session.keywords}</div>}
              {session.countries?.length > 0 && (
                <div><span className={styles.metaLabel}>Countries:</span> {session.countries.join(', ')}</div>
              )}
              <div><span className={styles.metaLabel}>Sources:</span> {describeSources(session.sources)}</div>
              {session.taxonomy_codes?.length > 0 && (
                <div>
                  <span className={styles.metaLabel}>Taxonomy:</span> {session.taxonomy_codes.join(', ')}
                </div>
              )}
              {(session.domain_codes.length + session.category_codes.length + session.topic_codes.length > 0) && (
                <div>
                  <span className={styles.metaLabel}>Earlier taxonomy:</span>{' '}
                  {[...session.domain_codes, ...session.category_codes, ...session.topic_codes].join(', ')}
                </div>
              )}
              <div><span className={styles.metaLabel}>Recipients:</span> {session.recipients.join(', ')}</div>
              <div><span className={styles.metaLabel}>Created by:</span> {session.created_by_name || `user #${session.created_by}`} on {formatDateTime(session.created_at)}</div>
              <div><span className={styles.metaLabel}>Alert times:</span> {describeSchedule(session.alert_times, session.timezone, undefined, { hour12: true })}</div>
              <div>
                <span className={styles.metaLabel}>Current window:</span>{' '}
                {session.current_window
                  ? `${formatDateTime(session.current_window.window_start)} – ${formatDateTime(session.current_window.window_end)}`
                  : 'not yet run'}
              </div>
              <div>
                <span className={styles.metaLabel}>Last run:</span>{' '}
                {session.last_run
                  ? `${formatDateTime(session.last_run.run_at)} — ${session.last_run.status} (${session.last_run.article_count} articles)`
                  : 'never'}
              </div>
              <div><span className={styles.metaLabel}>Next run:</span> {formatDateTime(session.next_run)}</div>
            </div>

            <button type="button" className={styles.tempEmailToggle}
                    onClick={() => setExpandedRuns(prev => (prev === session.id ? null : session.id))}>
              {expandedRuns === session.id ? '✕ Hide run history' : '▸ Show run history'}
            </button>
            {expandedRuns === session.id && (
              <RunHistory
                sessionId={session.id}
                refreshKey={`${session.last_run ? session.last_run.id : ''}|${session.status}|${session.updated_at}`}
              />
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

function alertTimesPreview(intervalHours) {
  const times = []
  for (let h = 0; h < 24; h += intervalHours) times.push(`${String(h).padStart(2, '0')}:00`)
  return times
}
