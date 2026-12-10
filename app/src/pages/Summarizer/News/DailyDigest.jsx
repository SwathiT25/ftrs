import { useCallback, useEffect, useState } from 'react'
import styles from './DailyDigest.module.css'
import { ENDPOINTS } from './apiConfig'
import TaxonomyPicker from './TaxonomyPicker'
import CountryPicker from './CountryPicker'
import { authFetch } from '../../../auth/api'
import { describeSchedule, formatDateTime as formatInZone } from '../../../lib/dateFormat'
import TimeOfDayPicker from '../../../components/TimeOfDayPicker'
import TimezoneSelect from '../../../components/TimezoneSelect'
import {
  FILTERS, attemptLabel, describeFailure, describeOutcome, filterHistory, historyCounts, isTest, nextRunText,
  recipientsLabel, stateMeta, watchingText,
} from './digestStatus'

// A loose check, not the backend's authority -- DigestSettingsIn validates
// the real format server-side. This only decides when Save should stop
// being clickable for an obviously-incomplete typed address.
function looksLikeEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim())
}

// The ad-hoc "Send To" field accepts a comma/semicolon-separated batch, not
// just one address -- split, trim, drop empties from trailing separators
// ("a@b.com, "), and dedupe case-insensitively so the same address typed
// twice (or matching an analyst-list pick) doesn't produce two sends.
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

const STATUS_LABEL = {
  sent: 'Sent',
  failed: 'Failed',
  no_results: 'No matches',
}

// How often the status card and the history refresh themselves, so a retry or a scheduled run shows up without a reload.
const REFRESH_MS = 30000

// Instants from the server (scheduler.py, UTC) shown in this module's chosen zone (default IST), never the browser's own.
function formatDateTime(iso) {
  return iso ? formatInZone(iso) : '—'
}

function Fact({ label, children, wide = false }) {
  return (
    <div className={`${styles.fact} ${wide ? styles.factWide : ''}`}>
      <dt className={styles.factLabel}>{label}</dt>
      <dd className={styles.factValue}>{children}</dd>
    </div>
  )
}

export default function DailyDigest() {
  const [keyword, setKeyword] = useState('')
  const [taxonomyCodes, setTaxonomyCodes] = useState([])
  const [email, setEmail] = useState('')
  const [useTempEmail, setUseTempEmail] = useState(false)
  const [sendTime, setSendTime] = useState('07:00')
  const [timezone, setTimezone] = useState('Asia/Kolkata')
  const [enabled, setEnabled] = useState(true)
  // Country focus (codes): folded into every search query; empty = all countries.
  const [countries, setCountries] = useState([])
  const [loaded, setLoaded] = useState(false)
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [pausing, setPausing] = useState(false)
  const [deletingId, setDeletingId] = useState(null)
  const [message, setMessage] = useState(null)
  const [history, setHistory] = useState([])
  const [status, setStatus] = useState(null)
  const [statusFailed, setStatusFailed] = useState(false)
  const [historyFilter, setHistoryFilter] = useState('all')
  const [analysts, setAnalysts] = useState([])

  const loadHistory = useCallback(() => {
    authFetch(ENDPOINTS.digestHistory)
      .then(data => setHistory(data || []))
      .catch(err => console.error('Failed to load digest history:', err))
  }, [])

  const loadStatus = useCallback(() => {
    authFetch(ENDPOINTS.digestStatus)
      .then(data => { setStatus(data); setStatusFailed(false) })
      .catch(err => { console.error('Failed to load digest status:', err); setStatusFailed(true) })
  }, [])

  const refresh = useCallback(() => { loadStatus(); loadHistory() }, [loadStatus, loadHistory])

  // Puts the saved settings into the form. Returns whether a digest was saved at all.
  const loadSettings = useCallback(() => authFetch(ENDPOINTS.digestSettings)
    .then(data => {
      if (!data) return false
      setKeyword(data.keyword || '')
      setTaxonomyCodes(data.taxonomy_codes || [])
      const savedEmails = data.to_emails || (data.email ? [data.email] : [])
      // More than one saved address only ever came from the ad-hoc field
      // (the analyst <select> only ever holds one) -- reopen it in that
      // mode so the full list is still visible and editable, not
      // silently collapsed to whichever address happened to be first.
      setUseTempEmail(savedEmails.length > 1)
      setEmail(savedEmails.join(', '))
      setSendTime(data.send_time || '07:00')
      setTimezone(data.timezone || 'Asia/Kolkata')
      setEnabled(data.enabled !== false)
      setCountries(data.countries || [])
      return true
    }), [])

  useEffect(() => {
    loadSettings()
      .then(configured => {
        setEditing(!configured)          // first visit: straight into the setup form
        setLoaded(true)
      })
      .catch(err => {
        console.error('Failed to load digest settings:', err)
        setLoaded(true)
      })

    authFetch(ENDPOINTS.alertUsers)
      .then(data => setAnalysts(((data && data.users) || []).filter(u => u.email)))
      .catch(err => console.error('Failed to load analyst roster:', err))

    refresh()
    const timer = setInterval(() => { if (!document.hidden) refresh() }, REFRESH_MS)
    return () => clearInterval(timer)
  }, [loadSettings, refresh])

  const handleSave = async () => {
    if (!keyword.trim() && !taxonomyCodes.length) {
      setMessage({ kind: 'error', text: 'Enter a keyword or select a taxonomy topic to watch.' })
      return
    }
    // The analyst <select> only ever holds one address; the temp-email field
    // can hold a comma/semicolon-separated batch -- parseEmailList handles
    // both (a single address parses to a one-item list).
    const recipients = useTempEmail ? parseEmailList(email) : (email ? [email] : [])
    if (!recipients.length) {
      setMessage({ kind: 'error', text: 'Choose an analyst, or enter at least one email, to send reports to.' })
      return
    }
    setSaving(true)
    setMessage(null)
    try {
      await authFetch(ENDPOINTS.digestSettings, {
        method: 'PUT',
        body: JSON.stringify({
          keyword: keyword.trim(),
          taxonomy_codes: taxonomyCodes,
          to_emails: recipients,
          send_time: sendTime,
          timezone,
          enabled,
          countries,
          // The thematic root/event code filters are gone from this page; sending empty lists also clears any saved earlier.
          root_codes: [],
          event_codes: [],
        }),
      })
      setMessage({ kind: 'success', text: `Saved. Daily report runs at ${describeSchedule([sendTime], timezone, undefined, { hour12: true })}.` })
      setEditing(false)
      refresh()
    } catch (err) {
      console.error('Failed to save digest settings:', err)
      setMessage({ kind: 'error', text: err.message || 'Failed to save settings.' })
    } finally {
      setSaving(false)
    }
  }

  // Throw away unsaved edits: reload what is saved and close the editor.
  const handleCancelEdit = () => {
    setMessage(null)
    loadSettings()
      .then(configured => { if (configured) setEditing(false) })
      .catch(err => console.error('Failed to reload digest settings:', err))
  }

  const handleTogglePause = async () => {
    const next = !enabled
    setPausing(true)
    setMessage(null)
    try {
      await authFetch(ENDPOINTS.digestEnabled, { method: 'POST', body: JSON.stringify({ enabled: next }) })
      setEnabled(next)
      setMessage({
        kind: 'success',
        text: next ? 'Resumed. The digest will run at its next send time.' : 'Paused. No digest will be sent until you resume it.',
      })
      loadStatus()
    } catch (err) {
      console.error('Failed to change the digest state:', err)
      setMessage({ kind: 'error', text: err.message || 'Could not change the digest state.' })
    } finally {
      setPausing(false)
    }
  }

  const handleTestNow = async () => {
    setTesting(true)
    setMessage(null)
    try {
      const data = await authFetch(ENDPOINTS.digestRunNow, { method: 'POST' })
      if (data.status === 'sent') {
        setMessage({ kind: 'success', text: `Sent — ${data.count} article(s) found in the last 24 hours.` })
      } else if (data.status === 'no_results') {
        setMessage({ kind: 'error', text: 'No matching articles in the last 24 hours — nothing was sent.' })
      } else {
        const why = describeFailure(data)
        setMessage({ kind: 'error', text: why ? `${why.title}. ${why.hint}` : (data.error || 'Run failed.') })
      }
      refresh()
    } catch (err) {
      console.error('Digest test run failed:', err)
      setMessage({ kind: 'error', text: err.message || 'Test run failed.' })
    } finally {
      setTesting(false)
    }
  }

  const handleDeleteHistoryEntry = async (id) => {
    setDeletingId(id)
    try {
      await authFetch(ENDPOINTS.digestHistoryEntry(id), { method: 'DELETE' })
      setHistory(prev => prev.filter(entry => entry.id !== id))
      loadStatus()
    } catch (err) {
      console.error('Failed to delete history entry:', err)
      setMessage({ kind: 'error', text: 'Failed to delete that run.' })
    } finally {
      setDeletingId(null)
    }
  }

  if (!loaded) return null

  const configured = Boolean(status?.configured)
  const meta = stateMeta(status?.state)
  const saved = status?.settings
  const lastRun = status?.last_run
  const lastFailure = lastRun && lastRun.status === 'failed' ? describeFailure(lastRun) : null
  const counts = historyCounts(history)
  const shownHistory = filterHistory(history, historyFilter)
  // Without a status card there would be no Edit button, so a failed status request falls back to the form.
  const showEditor = editing || (statusFailed && !status)
  const showAttempts = status && (status.attempts_in_slot > 0 || ['retrying', 'gave_up'].includes(status.state))

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <div>
          <div className={styles.title}>DAILY DIGEST</div>
          <div className={styles.subtitle}>Watch a keyword — get a summarized report of that day's matching articles every morning</div>
        </div>
      </div>

      {configured && saved && (
        <section className={styles.statusCard} aria-label="Digest status">
          <div className={styles.statusTop}>
            <div className={styles.statusState}>
              <span className={`${styles.stateBadge} ${styles[`tone_${meta.tone}`] || ''}`}>{meta.label}</span>
              <span className={styles.stateText}>{meta.text}</span>
            </div>
            <div className={styles.statusActions}>
              <button type="button" className={styles.cardBtn} onClick={() => (editing ? handleCancelEdit() : setEditing(true))}>
                {editing ? 'Close editor' : 'Edit'}
              </button>
              <button type="button" className={styles.cardBtn} onClick={handleTogglePause} disabled={pausing}>
                {pausing ? 'Working…' : (enabled ? 'Pause' : 'Resume')}
              </button>
              <button type="button" className={styles.testBtn} onClick={handleTestNow} disabled={testing}
                      title="Sends the digest now using your SAVED settings (save first), covering the last 24 hours">
                {testing ? 'Running…' : 'Send Test Now'}
              </button>
            </div>
          </div>

          {lastFailure && (
            <div className={styles.statusAlert} role="alert">
              <strong>{lastFailure.title}.</strong> {lastFailure.hint}
              {status.failures_in_a_row > 1 && <> The last {status.failures_in_a_row} scheduled runs in a row failed.</>}
            </div>
          )}
          {!lastFailure && status.state === 'missed' && (
            <div className={styles.statusAlert} role="alert">
              No attempt ran in the {status.catch_up_hours}-hour window after the send time. The server may have been
              down or the digest paused; it tries again at the next send time.
            </div>
          )}

          <dl className={styles.facts}>
            <Fact label="Schedule">Every day at {describeSchedule([saved.send_time], saved.timezone, undefined, { hour12: true })}</Fact>
            <Fact label="Next run">{nextRunText(status, formatDateTime)}</Fact>
            <Fact label="Last run">
              {lastRun ? (
                <>
                  <span className={`${styles.statusBadge} ${styles[`status_${lastRun.status}`] || ''}`}>
                    {STATUS_LABEL[lastRun.status] || lastRun.status}
                  </span>{' '}
                  {describeOutcome(lastRun)} · {formatDateTime(lastRun.sent_at)}
                </>
              ) : 'No runs yet'}
            </Fact>
            <Fact label="Last sent">
              {status.last_success
                ? `${formatDateTime(status.last_success.sent_at)} · ${status.last_success.count} article${status.last_success.count === 1 ? '' : 's'}`
                : 'Never'}
            </Fact>
            <Fact label="Sends to" wide>{(saved.to_emails || []).join(', ') || '—'}</Fact>
            <Fact label="Watching" wide>{watchingText(saved)}</Fact>
            <Fact label="Settings last changed">{formatDateTime(saved.updated_at)}</Fact>
            <Fact label="Totals">
              {status.totals.sent} sent · {status.totals.failed} failed · {status.totals.no_results} no matches
              {status.totals.tests ? ` · ${status.totals.tests} test${status.totals.tests === 1 ? '' : 's'}` : ''}
            </Fact>
            {showAttempts && (
              <Fact label="This send time" wide>
                {status.attempts_in_slot} of {status.max_attempts} attempts failed · retries every {status.retry_gap_minutes} min · keeps trying for {status.catch_up_hours} h after the send time
              </Fact>
            )}
          </dl>
        </section>
      )}

      {message && (
        <div className={message.kind === 'error' ? styles.error : styles.success}>{message.text}</div>
      )}

      {showEditor && (
        <>
          <div className={styles.controls}>
            <div className={styles.controlGroup}>
              <label className={styles.label}>Keyword (optional when a taxonomy topic is selected)</label>
              <input
                className={styles.input}
                type="text"
                placeholder="e.g. Myanmar, port project, election"
                value={keyword}
                onChange={e => setKeyword(e.target.value)}
              />
              <div className={styles.tempEmailHint}>
                Comma-separate multiple keywords (e.g. "India, China, Pakistan") to search each one
                individually every day — results are merged, not treated as one combined phrase.
              </div>
            </div>

            <div className={styles.controlGroup}>
              <div className={styles.sendToHeader}>
                <label className={styles.label}>Send report to</label>
                <button
                  type="button"
                  className={styles.tempEmailToggle}
                  onClick={() => { setUseTempEmail(v => !v); setEmail(''); setMessage(null) }}
                >
                  {useTempEmail ? '✕ Use analyst list' : '+ Custom email'}
                </button>
              </div>
              {useTempEmail ? (
                <input
                  className={styles.input}
                  type="email"
                  multiple
                  placeholder="name@example.com, another@example.com"
                  value={email}
                  onChange={e => { setEmail(e.target.value); setMessage(null) }}
                />
              ) : (
                <select
                  className={styles.input}
                  value={email}
                  onChange={e => { setEmail(e.target.value); setMessage(null) }}
                >
                  <option value="">
                    {analysts.length ? 'choose an analyst…' : 'loading analysts…'}
                  </option>
                  {analysts.map(a => (
                    <option key={a.id} value={a.email}>{a.name} ({a.email})</option>
                  ))}
                  {/* Keeps a saved setting visible even if it predates this roster
                      (a custom address, or one no longer in the list). */}
                  {email && !analysts.some(a => a.email === email) && (
                    <option value={email}>{email}</option>
                  )}
                </select>
              )}
              {useTempEmail && (
                <div className={styles.tempEmailHint}>Comma-separate multiple addresses.</div>
              )}
            </div>

            <div className={styles.controlGroup}>
              <label className={styles.label}>Time</label>
              <TimeOfDayPicker
                value={sendTime}
                aria-label="Send time"
                onChange={e => setSendTime(e.target.value)}
              />
            </div>

            <div className={styles.controlGroup}>
              <label className={styles.label}>Timezone</label>
              <TimezoneSelect className={styles.input} value={timezone} onChange={setTimezone} />
              <div className={styles.hint}>Runs at {describeSchedule([sendTime], timezone, undefined, { hour12: true })}</div>
            </div>

            <div className={styles.actions}>
              <button
                type="button"
                className={styles.saveBtn}
                onClick={handleSave}
                disabled={
                  saving ||
                  // Every comma/semicolon-separated entry has to look like an
                  // email, not just the first -- a good address followed by a
                  // typo'd one should still block Save rather than silently
                  // drop the bad one.
                  (useTempEmail && (!parseEmailList(email).length || parseEmailList(email).some(e => !looksLikeEmail(e))))
                }
              >
                {saving ? 'Saving…' : 'Save'}
              </button>
              {(configured || statusFailed) && (
                <button type="button" className={styles.cardBtn} onClick={handleCancelEdit} disabled={saving}>
                  Cancel
                </button>
              )}
            </div>
          </div>

          <div className={styles.filtersHeader}>
            TAXONOMY — DOMAIN / TOPIC / CATEGORY / SUB-TOPIC <span className={styles.filtersHeaderHint}>(searched together with the keyword — save to apply)</span>
          </div>
          <TaxonomyPicker value={taxonomyCodes} onChange={setTaxonomyCodes} />

          <div className={styles.filtersHeader}>
            COUNTRY <span className={styles.filtersHeaderHint}>(optional — the keyword/taxonomy news in these countries; none = all countries)</span>
          </div>
          <CountryPicker value={countries} onChange={setCountries} />
        </>
      )}

      <div className={styles.historyHeader}>RUN HISTORY</div>
      <div className={styles.filterChips} role="group" aria-label="Filter runs">
        {FILTERS.map(f => (
          <button
            key={f.key}
            type="button"
            className={`${styles.chip} ${historyFilter === f.key ? styles.chipActive : ''}`}
            aria-pressed={historyFilter === f.key}
            onClick={() => setHistoryFilter(f.key)}
          >
            {f.label} <span className={styles.chipCount}>{counts[f.key]}</span>
          </button>
        ))}
      </div>
      <div className={styles.historyList}>
        {history.length === 0 && <div className={styles.empty}>No runs yet.</div>}
        {history.length > 0 && shownHistory.length === 0 && <div className={styles.empty}>No runs match this filter.</div>}
        {shownHistory.map(entry => {
          const failure = describeFailure(entry)
          const attempt = attemptLabel(entry, status?.max_attempts)
          const to = recipientsLabel(entry)
          return (
            <div key={entry.id} className={styles.runRow}>
              <div className={styles.runMain}>
                <span className={`${styles.statusBadge} ${styles[`status_${entry.status}`] || ''}`}>
                  {STATUS_LABEL[entry.status] || entry.status}
                </span>
                {isTest(entry) && <span className={styles.typeChip}>Test</span>}
                <span className={styles.runOutcome}>{describeOutcome(entry)}</span>
                <span className={styles.historyTime} title="When this run happened">{formatDateTime(entry.sent_at)}</span>
                <button
                  type="button"
                  className={styles.historyDeleteBtn}
                  title="Delete this run"
                  disabled={deletingId === entry.id}
                  onClick={() => handleDeleteHistoryEntry(entry.id)}
                >
                  ×
                </button>
              </div>
              <div className={styles.runMeta}>
                {entry.scheduled_for && <span title="The send time this run belongs to">Scheduled for {formatDateTime(entry.scheduled_for)}</span>}
                {attempt && <span>{attempt}</span>}
                <span title="The report date">For {entry.date}</span>
                {to && <span title={(entry.recipients || []).join(', ')}>To {to}</span>}
                <span className={styles.runKeyword} title={entry.keyword}>{entry.keyword}</span>
              </div>
              {failure && (
                <div className={styles.failure}>
                  <strong>{failure.title}.</strong> {failure.hint}
                  {failure.detail && (
                    <details className={styles.failureDetail}>
                      <summary>Technical detail</summary>
                      <pre>{failure.detail}</pre>
                    </details>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
