import { useCallback, useEffect, useState } from 'react'
import styles from './SocialDailyDigest.module.css'
import { ENDPOINTS } from './socialApiConfig'
import PlatformHandlePicker from './PlatformHandlePicker'
import { authFetch } from '../../../auth/api'
import { describeSchedule, formatDateTime as formatInZone } from '../../../lib/dateFormat'
import TimeOfDayPicker from '../../../components/TimeOfDayPicker'
import TimezoneSelect from '../../../components/TimezoneSelect'

/*
 * Social Media Insights Daily Digest, laid out to match the reference deployment
 * (http://10.10.116.215:8085/): one always-visible form (no News-style collapsed-behind-"Edit"
 * status card with a scheduled/due/retrying state machine -- this backend has no
 * build_status/classify_error equivalent, see social_summarizer_backend/services/scheduler.py),
 * an inline "Enabled" checkbox saved with the rest of the form, and a manual "Refresh Log"
 * button on the run history instead of a 30s auto-poll.
 */

function looksLikeEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim())
}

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

const STATUS_LABEL = { sent: 'Sent', failed: 'Failed', no_results: 'No matches' }

function formatDateTime(iso) {
  return iso ? formatInZone(iso) : '—'
}

export default function SocialDailyDigest() {
  const [keyword, setKeyword] = useState('')
  const [handles, setHandles] = useState([])
  const [channels, setChannels] = useState([])
  const [email, setEmail] = useState('')
  const [useTempEmail, setUseTempEmail] = useState(false)
  const [sendTime, setSendTime] = useState('08:00')
  const [timezone, setTimezone] = useState('Asia/Kolkata')
  const [enabled, setEnabled] = useState(true)
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [message, setMessage] = useState(null)
  const [history, setHistory] = useState([])
  const [historyLoading, setHistoryLoading] = useState(false)
  const [deletingId, setDeletingId] = useState(null)
  const [analysts, setAnalysts] = useState([])

  const loadHistory = useCallback(() => {
    setHistoryLoading(true)
    authFetch(ENDPOINTS.digestHistory)
      .then(data => setHistory(data || []))
      .catch(err => console.error('Failed to load social digest history:', err))
      .finally(() => setHistoryLoading(false))
  }, [])

  useEffect(() => {
    authFetch(ENDPOINTS.digestSettings)
      .then(data => {
        if (!data) return
        setKeyword(data.keyword || '')
        setHandles(data.handles || [])
        setChannels(data.channels || [])
        const savedEmails = data.to_emails || []
        setUseTempEmail(savedEmails.length > 1)
        setEmail(savedEmails.join(', '))
        setSendTime(data.send_time || '08:00')
        setTimezone(data.timezone || 'Asia/Kolkata')
        setEnabled(data.enabled !== false)
      })
      .catch(err => console.error('Failed to load social digest settings:', err))
      .finally(() => setLoaded(true))

    authFetch(ENDPOINTS.alertUsers)
      .then(data => setAnalysts(((data && data.users) || []).filter(u => u.email)))
      .catch(err => console.error('Failed to load analyst roster:', err))

    loadHistory()
  }, [loadHistory])

  const handleSave = async () => {
    if (!keyword.trim() && !handles.length) {
      setMessage({ kind: 'error', text: 'Enter keywords/@handles, or pick a handle to watch.' })
      return
    }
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
          keyword: keyword.trim(), handles, channels, to_emails: recipients,
          send_time: sendTime, timezone, enabled, mode: 'summary',
        }),
      })
      setMessage({ kind: 'success', text: `Saved. Daily report runs at ${describeSchedule([sendTime], timezone, undefined, { hour12: true })}.` })
    } catch (err) {
      console.error('Failed to save social digest settings:', err)
      setMessage({ kind: 'error', text: err.message || 'Failed to save settings.' })
    } finally {
      setSaving(false)
    }
  }

  const handleTestNow = async () => {
    setTesting(true)
    setMessage(null)
    try {
      const data = await authFetch(ENDPOINTS.digestRunNow, { method: 'POST' })
      if (data.status === 'sent') {
        setMessage({ kind: 'success', text: `Sent — ${data.count} post(s) found for today.` })
      } else if (data.status === 'no_results') {
        setMessage({ kind: 'error', text: 'No matching posts today — nothing was sent.' })
      } else {
        setMessage({ kind: 'error', text: data.error || 'Run failed.' })
      }
      loadHistory()
    } catch (err) {
      console.error('Social digest test run failed:', err)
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
    } catch (err) {
      console.error('Failed to delete social digest history entry:', err)
      setMessage({ kind: 'error', text: 'Failed to delete that run.' })
    } finally {
      setDeletingId(null)
    }
  }

  if (!loaded) return null

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <div className={styles.title}>Social Media Insights</div>
        <div className={styles.subtitle}>EVENT SUMMARIZER &amp; DAILY DIGEST</div>
      </div>

      <div className={styles.subhead}>
        <div className={styles.subheadTitle}>Daily Digest</div>
        <div className={styles.subheadText}>Watch a keyword — get a summarized report of that day's matching posts every morning</div>
      </div>

      {message && <div className={message.kind === 'error' ? styles.error : styles.success}>{message.text}</div>}

      <div className={styles.panel}>
        <div className={styles.topRow}>
          <div className={styles.leftCol}>
            <div className={styles.field}>
              <label className={styles.label}>Keywords &amp; Handles</label>
              <input className={styles.input} type="text" placeholder="@ChinaMilBugle"
                     value={keyword} onChange={e => setKeyword(e.target.value)} />
              <div className={styles.hint}>
                Comma-separate multiple items. Prefix handles with @ (e.g. "@anshu217"). Everything else is treated as a keyword.
              </div>
            </div>
          </div>
          <div className={styles.platformsCol}>
            <PlatformHandlePicker channels={channels} onChannelsChange={setChannels} handles={handles} onHandlesChange={setHandles} />
          </div>
        </div>

        <div className={styles.bottomRow}>
          <div className={styles.sendField}>
            <div className={styles.sendToHeader}>
              <label className={styles.label}>Send report to</label>
              <button type="button" className={styles.tempEmailToggle}
                      onClick={() => { setUseTempEmail(v => !v); setEmail(''); setMessage(null) }}>
                {useTempEmail ? '✕ Use analyst list' : '+ Custom email'}
              </button>
            </div>
            {useTempEmail ? (
              <input className={styles.input} type="email" multiple placeholder="name@example.com, another@example.com"
                     value={email} onChange={e => { setEmail(e.target.value); setMessage(null) }} />
            ) : (
              <select className={styles.input} value={email} onChange={e => { setEmail(e.target.value); setMessage(null) }}>
                <option value="">{analysts.length ? 'choose an analyst…' : 'loading analysts…'}</option>
                {analysts.map(a => <option key={a.id} value={a.email}>{a.name} ({a.email})</option>)}
                {email && !analysts.some(a => a.email === email) && <option value={email}>{email}</option>}
              </select>
            )}
          </div>

          <div className={styles.timeField}>
            <label className={styles.label}>Time</label>
            <TimeOfDayPicker value={sendTime} aria-label="Send time" onChange={e => setSendTime(e.target.value)} />
          </div>

          <div className={styles.tzField}>
            <label className={styles.label}>Timezone</label>
            <TimezoneSelect className={styles.input} value={timezone} onChange={setTimezone} />
          </div>

          <label className={styles.enabledField}>
            <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
            Enabled
          </label>

          <button
            type="button"
            className={styles.saveBtn}
            onClick={handleSave}
            disabled={saving || (useTempEmail && (!parseEmailList(email).length || parseEmailList(email).some(e => !looksLikeEmail(e))))}
          >
            {saving ? 'Saving…' : 'Save'}
          </button>
          <button type="button" className={styles.testBtn} onClick={handleTestNow} disabled={testing}
                  title="Sends the digest now using your SAVED settings (save first), covering today">
            {testing ? 'Running…' : 'Send Test Now'}
          </button>
        </div>
      </div>

      <div className={styles.historyHeader}>
        <span>Run History</span>
        <button type="button" className={styles.refreshBtn} onClick={loadHistory} disabled={historyLoading}>
          ↻ Refresh Log
        </button>
      </div>
      <div className={styles.historyList}>
        {history.length === 0 && <div className={styles.empty}>No runs yet.</div>}
        {history.map(entry => (
          <div key={entry.id} className={styles.runRow}>
            <div className={styles.runMain}>
              <span className={`${styles.statusBadge} ${styles[`status_${entry.status}`] || ''}`}>
                {STATUS_LABEL[entry.status] || entry.status}
              </span>
              <span className={styles.runOutcome}>
                {entry.status === 'sent' ? `${entry.count} post${entry.count === 1 ? '' : 's'}` : (entry.error || STATUS_LABEL[entry.status] || entry.status)}
              </span>
              <span className={styles.historyTime}>{formatDateTime(entry.sent_at)}</span>
              <button type="button" className={styles.historyDeleteBtn} title="Delete this run"
                      disabled={deletingId === entry.id} onClick={() => handleDeleteHistoryEntry(entry.id)}>×</button>
            </div>
            <div className={styles.runMeta}>
              <span>For {entry.date}</span>
              <span className={styles.runKeyword} title={entry.keyword}>{entry.keyword}</span>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
