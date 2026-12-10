import { useEffect, useState } from 'react'
import styles from './SourcePicker.module.css'
import { ENDPOINTS } from './apiConfig'
import { authFetch } from '../../../auth/api'
import { formatDate } from '../../../lib/dateFormat'
import { SOURCE_LABELS, normalizeSelection, satpCountryNote, toggleSource } from './sources'

/*
 * News "Source" filter, shared by the Report Generator and Alert Sessions. Four chips: All sources (the default) and GDELT news /
 * SATP / Trusted sources, each with its article count and latest date from GET /api/summarizer/sources. `value` is a selection
 * (see sources.js): ['all'] or a subset; `onChange` receives the next normalised selection. `countries` (codes) only feeds the
 * "SATP covers South Asia only" note.
 */

let statsPromise = null
function loadStats() {
  if (!statsPromise) {
    statsPromise = authFetch(ENDPOINTS.sources).catch(err => {
      statsPromise = null
      throw err
    })
  }
  return statsPromise
}

const ORDER = ['all', 'gdelt', 'satp', 'trusted']

export default function SourcePicker({ value, onChange, disabled = false, countries = [] }) {
  const [stats, setStats] = useState(null)
  const selection = normalizeSelection(value)

  useEffect(() => {
    let live = true
    loadStats().then(data => { if (live) setStats(data?.sources || []) }).catch(err => {
      // The picker still works without the numbers.
      console.error('Failed to load source counts:', err)
      if (live) setStats([])
    })
    return () => { live = false }
  }, [])

  const byId = new Map((stats || []).map(s => [s.id, s]))
  const note = satpCountryNote(selection, countries)

  return (
    <div className={styles.picker} data-testid="source-picker">
      <div className={styles.chips} role="group" aria-label="Sources">
        {ORDER.map(id => {
          const info = byId.get(id)
          const on = id === 'all' ? selection[0] === 'all' : selection.includes(id)
          const unavailable = info && info.available === false
          const title = info
            ? [info.detail, info.latest_date ? `latest ${formatDate(info.latest_date)}` : ''].filter(Boolean).join(' · ')
            : SOURCE_LABELS[id]
          return (
            <button
              key={id}
              type="button"
              className={`${styles.chip} ${on ? styles.chipOn : ''}`}
              aria-pressed={on}
              disabled={disabled}
              title={title}
              data-testid={`source-chip-${id}`}
              onClick={() => onChange(toggleSource(selection, id))}
            >
              <span>{SOURCE_LABELS[id]}</span>
              {info && !unavailable && info.count != null && <b className={styles.count}>{Number(info.count).toLocaleString()}</b>}
              {unavailable && <b className={styles.count} title="Counts unavailable right now">–</b>}
            </button>
          )
        })}
      </div>
      <div className={styles.hint}>
        {selection[0] === 'all'
          ? 'Searching every source: GDELT news, SATP and trusted sources.'
          : `Searching only: ${selection.map(s => SOURCE_LABELS[s]).join(' + ')}.`}
      </div>
      {note && <div className={styles.note} role="note" data-testid="source-satp-note">{note}</div>}
    </div>
  )
}
