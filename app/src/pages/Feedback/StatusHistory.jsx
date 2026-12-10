import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { formatDate, formatGivenAt, listStatusHistory } from './api'
import styles from './customer.module.css'

function HistoryIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <polyline points="12 7 12 12 15.5 14" />
    </svg>
  )
}

function placePopover(button) {
  const rect = button.getBoundingClientRect()
  const width = 340
  const left = Math.min(Math.max(8, rect.left), window.innerWidth - width - 8)
  const below = window.innerHeight - rect.bottom
  const openUp = below < 180 && rect.top > below
  if (openUp) {
    return { bottom: window.innerHeight - rect.top + 6, left, width }
  }
  return { top: rect.bottom + 6, left, width }
}

function statusLabel(current, previous) {
  const status = String(current || '').trim()
  const prior = String(previous || '').trim()
  if (status && prior && status !== prior) return { from: prior, to: status }
  return status ? { to: status } : null
}

export function RemarkTrail({ entries, fallback, fallbackStatus }) {
  if (!Array.isArray(entries)) {
    const text = String(fallback || '').trim()
    const status = String(fallbackStatus || '').trim()
    if (!text && !status) return '—'
    return (
      <ol className={styles.remarkTrail}>
        <li>
          {status ? <span className={styles.remarkStatus}>{status}</span> : null}
          {text ? <p>{text}</p> : null}
        </li>
      </ol>
    )
  }
  const rows = entries.filter((row) => String(row?.status || '').trim() || String(row?.remarks || '').trim())
  if (!rows.length) return '—'
  return (
    <ol className={styles.remarkTrail}>
      {rows.map((row, index) => {
        const older = rows[index + 1]
        const change = statusLabel(row.status, older?.status)
        const remarks = String(row.remarks || '').trim()
        return (
          <li key={`${row.at || 'undated'}-${index}`}>
            <div className={styles.remarkMeta}>
              <time>{formatGivenAt(row.at)}</time>
              {change ? (
                <span className={styles.remarkStatus}>
                  {change.from ? <span className={styles.remarkStatusFrom}>{change.from}</span> : null}
                  {change.from ? <span className={styles.remarkArrow} aria-hidden="true">→</span> : null}
                  {change.to}
                </span>
              ) : null}
            </div>
            {remarks ? <p>{remarks}</p> : null}
          </li>
        )
      })}
    </ol>
  )
}

export function StatusHistoryButton({ itemId, fetchHistory }) {
  const buttonRef = useRef(null)
  const popRef = useRef(null)
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [rows, setRows] = useState([])
  const [pos, setPos] = useState(null)

  useEffect(() => {
    if (!open) return undefined
    const place = () => {
      if (buttonRef.current) setPos(placePopover(buttonRef.current))
    }
    place()
    const onDoc = (event) => {
      if (buttonRef.current?.contains(event.target) || popRef.current?.contains(event.target)) return
      setOpen(false)
    }
    const onKey = (event) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place, true)
    }
  }, [open])

  const toggle = async () => {
    if (open) {
      setOpen(false)
      return
    }
    setOpen(true)
    setLoading(true)
    setError('')
    try {
      const data = fetchHistory
        ? await fetchHistory(itemId)
        : await listStatusHistory([itemId])
      const entry = data?.items?.[itemId] || data?.items?.[String(itemId)] || data || {}
      setRows(Array.isArray(entry.history) ? entry.history : [])
    } catch (err) {
      setRows([])
      setError(err.message || 'Failed to load status history')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        className={`${styles.iconBtn} ${styles.iconBtnQuiet} ${styles.historyBtn}`}
        aria-label="Status history"
        aria-expanded={open}
        title="Status history"
        onClick={toggle}
      >
        <HistoryIcon />
      </button>
      {open && pos && createPortal(
        <div
          ref={popRef}
          className={styles.historyPop}
          style={pos}
          role="dialog"
          aria-label="Status history"
        >
          <p className={styles.historyPopHead}>Status history</p>
          {loading ? <p className={styles.historyEmpty}>Loading…</p> : null}
          {!loading && error ? <p className={styles.historyEmpty}>{error}</p> : null}
          {!loading && !error && rows.length === 0 ? (
            <p className={styles.historyEmpty}>No status or remarks yet.</p>
          ) : null}
          {!loading && !error && rows.length > 0 ? (
            <ol className={styles.historyList}>
              {rows.map((row, index) => (
                <li key={`${row.at || 'undated'}-${index}`}>
                  <time>{formatGivenAt(row.at)}</time>
                  <strong>
                    {row.status || '—'}
                    {row.started_on ? ` · ${formatDate(row.started_on)}` : ''}
                  </strong>
                  <span>{row.remarks || '—'}</span>
                </li>
              ))}
            </ol>
          ) : null}
        </div>,
        document.body,
      )}
    </>
  )
}
