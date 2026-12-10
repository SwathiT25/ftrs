import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { defaultTzFor, timezoneOptions, tzLabel } from '../lib/dateFormat'
import { MODULE_LABELS, useTimezone } from '../lib/timezone'
import styles from './TimezonePicker.module.css'

const COMMON_COUNT = 10

/** Nav-rail control: shows the current module's display zone and lets the user change it. */
export default function TimezonePicker({ itemClassName, onHover, onLeave }) {
  const { tz, moduleKey, setModuleTz } = useTimezone()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [anchor, setAnchor] = useState(null)
  const panelRef = useRef(null)
  const buttonRef = useRef(null)
  const options = useMemo(() => timezoneOptions(), [])
  const moduleLabel = MODULE_LABELS[moduleKey] || 'this module'
  const label = tzLabel(tz)

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return options
    return options.filter(z => z.toLowerCase().includes(q) || tzLabel(z).toLowerCase().includes(q))
  }, [query, options])

  useEffect(() => {
    if (!open) return undefined
    let frame = 0
    const positionPanel = () => {
      const button = buttonRef.current
      const panel = panelRef.current
      if (!button || !panel) return

      const buttonRect = button.getBoundingClientRect()
      const panelRect = panel.getBoundingClientRect()
      const margin = 8
      const maxLeft = Math.max(margin, window.innerWidth - panelRect.width - margin)
      const maxBottom = Math.max(margin, window.innerHeight - panelRect.height - margin)
      setAnchor({
        left: Math.min(maxLeft, Math.max(margin, buttonRect.right + 8)),
        bottom: Math.min(maxBottom, Math.max(margin, window.innerHeight - buttonRect.bottom)),
      })
    }
    const schedulePosition = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(positionPanel)
    }
    schedulePosition()
    window.addEventListener('resize', schedulePosition)
    const close = (event) => {
      if (panelRef.current?.contains(event.target) || buttonRef.current?.contains(event.target)) return
      setOpen(false)
    }
    const onKey = (event) => { if (event.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', onKey)
    return () => {
      cancelAnimationFrame(frame)
      window.removeEventListener('resize', schedulePosition)
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const toggle = (event) => {
    const rect = event.currentTarget.getBoundingClientRect()
    setAnchor({ left: rect.right + 8, bottom: Math.max(8, window.innerHeight - rect.bottom) })
    setQuery('')
    setOpen(v => !v)
  }

  const pick = (zone) => {
    setModuleTz(moduleKey, zone)
    setOpen(false)
  }

  const tip = `Time zone for ${moduleLabel}: ${tz} (${label})`
  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        className={`${itemClassName} ${styles.trigger}`}
        aria-label={tip}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={toggle}
        onMouseEnter={(e) => onHover?.(e, tip)}
        onMouseLeave={onLeave}
        onFocus={(e) => onHover?.(e, tip)}
        onBlur={onLeave}
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="9" />
          <path d="M12 7v5l3 2" />
        </svg>
        <span className={styles.badge}>{label}</span>
      </button>
      {open && anchor && createPortal(
        <div ref={panelRef} className={styles.panel} role="dialog" aria-label={`Time zone for ${moduleLabel}`}
             style={{ left: anchor.left, bottom: anchor.bottom }}>
          <div className={styles.title}>Time zone · {moduleLabel}</div>
          <div className={styles.hint}>Changes how times are shown in this module only. Alerts keep the zone they were set in.</div>
          <input
            autoFocus
            className={styles.search}
            placeholder="Search zones (e.g. London, UTC)"
            value={query}
            onChange={e => setQuery(e.target.value)}
          />
          <ul className={styles.list}>
            {shown.map((zone, i) => (
              <li key={zone}>
                {!query.trim() && i === COMMON_COUNT && (
                  <div className={styles.group}>All time zones ({options.length - COMMON_COUNT})</div>
                )}
                <button type="button" className={`${styles.option} ${zone === tz ? styles.selected : ''}`} onClick={() => pick(zone)}>
                  <span>{zone === 'Asia/Kolkata' ? 'India (Asia/Kolkata)' : zone}</span>
                  <span className={styles.abbr}>{tzLabel(zone)}</span>
                </button>
              </li>
            ))}
            {!shown.length && <li className={styles.empty}>No matching zone</li>}
          </ul>
          {tz !== defaultTzFor(moduleKey) && (
            <button type="button" className={styles.reset} onClick={() => pick(defaultTzFor(moduleKey))}>Reset to {tzLabel(defaultTzFor(moduleKey))}</button>
          )}
        </div>,
        document.body,
      )}
    </>
  )
}
