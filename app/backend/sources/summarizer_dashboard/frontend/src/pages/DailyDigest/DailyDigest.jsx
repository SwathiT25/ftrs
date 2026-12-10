import { useEffect, useMemo, useState } from 'react'
import styles from './DailyDigest.module.css'
import { ENDPOINTS } from '../../apiConfig'
import FilterCheckboxList from './FilterCheckboxList'

const STATUS_LABEL = {
  sent: 'Sent',
  failed: 'Failed',
  no_results: 'No matches',
}

function formatDateTime(iso) {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

export default function DailyDigest() {
  const [keyword, setKeyword] = useState('')
  const [email, setEmail] = useState('')
  const [sendTime, setSendTime] = useState('07:00')
  const [timezone, setTimezone] = useState('Asia/Kolkata')
  const [enabled, setEnabled] = useState(true)
  const [selectedCountries, setSelectedCountries] = useState(new Set())
  const [selectedRootCodes, setSelectedRootCodes] = useState(new Set())
  const [selectedEventCodes, setSelectedEventCodes] = useState(new Set())
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [deletingId, setDeletingId] = useState(null)
  const [message, setMessage] = useState(null)
  const [history, setHistory] = useState([])
  const [filterOptions, setFilterOptions] = useState({ countries: [], roots: [], events: [] })
  const [filtersError, setFiltersError] = useState(null)

  const loadHistory = () => {
    fetch(ENDPOINTS.digestHistory)
      .then(res => (res.ok ? res.json() : []))
      .then(setHistory)
      .catch(err => console.error('Failed to load digest history:', err))
  }

  useEffect(() => {
    fetch(ENDPOINTS.digestSettings)
      .then(res => (res.ok ? res.json() : null))
      .then(data => {
        if (data) {
          setKeyword(data.keyword || '')
          setEmail(data.email || '')
          setSendTime(data.send_time || '07:00')
          setTimezone(data.timezone || 'Asia/Kolkata')
          setEnabled(data.enabled !== false)
          setSelectedCountries(new Set(data.countries || []))
          setSelectedRootCodes(new Set(data.root_codes || []))
          setSelectedEventCodes(new Set(data.event_codes || []))
        }
        setLoaded(true)
      })
      .catch(err => {
        console.error('Failed to load digest settings:', err)
        setLoaded(true)
      })

    fetch(ENDPOINTS.digestFilters)
      .then(res => (res.ok ? res.json() : Promise.reject(new Error(`status ${res.status}`))))
      .then(data => setFilterOptions(data))
      .catch(err => {
        console.error('Failed to load digest filter options:', err)
        setFiltersError('Country/thematic code filters are unavailable right now (ShaktiDB unreachable?). Keyword-only digests still work.')
      })

    loadHistory()
  }, [])

  // Event codes are shown cascaded under the ticked root codes only (same
  // behavior as S2_Grid's /api/codes) -- 174 flat event codes would be
  // unusable as one list. Selections whose root just got unticked are
  // pruned so a hidden filter can't silently stay active.
  const visibleEventCodes = useMemo(
    () => filterOptions.events.filter(event => selectedRootCodes.has(event.root_code)),
    [filterOptions.events, selectedRootCodes]
  )
  useEffect(() => {
    setSelectedEventCodes(prev => {
      const visibleCodes = new Set(visibleEventCodes.map(event => event.code))
      const next = new Set([...prev].filter(code => visibleCodes.has(code)))
      return next.size === prev.size ? prev : next
    })
  }, [visibleEventCodes])

  const handleSave = async () => {
    if (!keyword.trim()) {
      setMessage({ kind: 'error', text: 'Enter a keyword to watch.' })
      return
    }
    if (!email.trim()) {
      setMessage({ kind: 'error', text: 'Enter the email address to send reports to.' })
      return
    }
    setSaving(true)
    setMessage(null)
    try {
      const res = await fetch(ENDPOINTS.digestSettings, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          keyword: keyword.trim(),
          email: email.trim(),
          send_time: sendTime,
          timezone,
          enabled,
          countries: [...selectedCountries],
          root_codes: [...selectedRootCodes],
          event_codes: [...selectedEventCodes],
        }),
      })
      const data = await res.json()
      if (!res.ok) {
        throw new Error(data?.detail?.detail || data?.detail || 'Failed to save settings.')
      }
      setMessage({ kind: 'success', text: `Saved. Daily report runs at ${sendTime} (${timezone}).` })
    } catch (err) {
      console.error('Failed to save digest settings:', err)
      setMessage({ kind: 'error', text: err.message || 'Failed to save settings.' })
    } finally {
      setSaving(false)
    }
  }

  const handleTestNow = async () => {
    setTesting(true)
    setMessage(null)
    try {
      const res = await fetch(ENDPOINTS.digestRunNow, { method: 'POST' })
      const data = await res.json()
      if (!res.ok) {
        throw new Error(data?.detail?.detail || data?.detail || 'Test run failed.')
      }
      if (data.status === 'sent') {
        setMessage({ kind: 'success', text: `Sent — ${data.count} article(s) found for today.` })
      } else if (data.status === 'no_results') {
        setMessage({ kind: 'error', text: 'No matching articles found for today — nothing was sent.' })
      } else {
        setMessage({ kind: 'error', text: data.error || 'Run failed.' })
      }
      loadHistory()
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
      const res = await fetch(ENDPOINTS.digestHistoryEntry(id), { method: 'DELETE' })
      if (!res.ok) throw new Error(`status ${res.status}`)
      setHistory(prev => prev.filter(entry => entry.id !== id))
    } catch (err) {
      console.error('Failed to delete history entry:', err)
      setMessage({ kind: 'error', text: 'Failed to delete that run.' })
    } finally {
      setDeletingId(null)
    }
  }

  if (!loaded) return null

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <div>
          <div className={styles.title}>DAILY DIGEST</div>
          <div className={styles.subtitle}>Watch a keyword — get a summarized report of that day's matching articles every morning</div>
        </div>
      </div>

      <div className={styles.controls}>
        <div className={styles.controlGroup}>
          <label className={styles.label}>Keyword</label>
          <input
            className={styles.input}
            type="text"
            placeholder="e.g. Myanmar, port project, election"
            value={keyword}
            onChange={e => setKeyword(e.target.value)}
          />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Send report to</label>
          <input
            className={styles.input}
            type="email"
            placeholder="you@example.com"
            value={email}
            onChange={e => setEmail(e.target.value)}
          />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Time</label>
          <input
            className={styles.input}
            type="time"
            value={sendTime}
            onChange={e => setSendTime(e.target.value)}
          />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Timezone</label>
          <input
            className={styles.input}
            type="text"
            value={timezone}
            onChange={e => setTimezone(e.target.value)}
            placeholder="Asia/Kolkata"
          />
        </div>

        <div className={styles.controlGroupInline}>
          <label className={styles.toggleLabel}>
            <input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
            Enabled
          </label>
        </div>

        <div className={styles.actions}>
          <button type="button" className={styles.saveBtn} onClick={handleSave} disabled={saving}>
            {saving ? 'Saving…' : 'Save'}
          </button>
          <button type="button" className={styles.testBtn} onClick={handleTestNow} disabled={testing}>
            {testing ? 'Running…' : 'Send Test Now'}
          </button>
        </div>
      </div>

      <div className={styles.filtersHeader}>
        NARROW BY GDELT FIELDS <span className={styles.filtersHeaderHint}>(optional — narrows the keyword search further)</span>
      </div>
      {filtersError && <div className={styles.error}>{filtersError}</div>}
      <div className={styles.filtersRow}>
        <FilterCheckboxList
          title="Country"
          items={filterOptions.countries.map(c => ({ code: c.code, label: c.name }))}
          selected={selectedCountries}
          onChange={setSelectedCountries}
          emptyHint="Loading…"
        />
        <FilterCheckboxList
          title="Thematic root codes"
          items={filterOptions.roots}
          selected={selectedRootCodes}
          onChange={setSelectedRootCodes}
          emptyHint="Loading…"
        />
        <FilterCheckboxList
          title="Thematic event codes"
          items={visibleEventCodes}
          selected={selectedEventCodes}
          onChange={setSelectedEventCodes}
          emptyHint="Select a thematic root code above to see its event codes."
        />
      </div>

      {message && (
        <div className={message.kind === 'error' ? styles.error : styles.success}>{message.text}</div>
      )}

      <div className={styles.historyHeader}>RUN HISTORY</div>
      <div className={styles.historyList}>
        {history.length === 0 && <div className={styles.empty}>No runs yet.</div>}
        {history.map(entry => (
          <div key={entry.id} className={styles.historyRow}>
            <span className={`${styles.statusBadge} ${styles[`status_${entry.status}`] || ''}`}>
              {STATUS_LABEL[entry.status] || entry.status}
            </span>
            <span className={styles.historyKeyword}>{entry.keyword}</span>
            <span className={styles.historyDate}>{entry.date}</span>
            <span className={styles.historyCount}>{entry.count} article{entry.count === 1 ? '' : 's'}</span>
            <span className={styles.historyTime}>{formatDateTime(entry.sent_at)}</span>
            {entry.error && <span className={styles.historyError} title={entry.error}>{entry.error}</span>}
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
        ))}
      </div>
    </div>
  )
}
