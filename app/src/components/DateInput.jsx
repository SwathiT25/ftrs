// Drop-in replacement for <input type="date" | "datetime-local" | "time">. Native pickers render in
// the browser's locale (mm/dd/yyyy and 12-hour clocks on many machines) and no attribute changes
// that, while the platform rule is dd/mm/yyyy and 24-hour everywhere. This shows and accepts
// dd/mm/yyyy [HH:mm] / HH:mm text, keeps the browser's calendar behind a button, and speaks the
// native value format to callers: onChange gets e.target.value as 'YYYY-MM-DD',
// 'YYYY-MM-DDTHH:mm' or 'HH:mm', exactly as before.
import { useEffect, useRef, useState } from 'react'
import styles from './DateInput.module.css'

const pad = (n) => String(n).padStart(2, '0')

function toDisplay(type, value) {
  const v = String(value || '')
  if (!v) return ''
  if (type === 'time') return v.slice(0, 5)
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(v)
  if (!m) return v
  const date = `${m[3]}/${m[2]}/${m[1]}`
  return type === 'datetime-local' ? `${date} ${m[4] ?? '00'}:${m[5] ?? '00'}` : date
}

function parseTime(text) {
  const m = /^(\d{1,2})[:.]?(\d{2})$/.exec(text.trim())
  if (!m) return null
  const h = Number(m[1]); const min = Number(m[2])
  return h < 24 && min < 60 ? `${pad(h)}:${pad(min)}` : null
}

function parseDate(text) {
  const t = text.trim()
  let m = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(t)
  let y, mo, d
  if (m) { [, y, mo, d] = m.map(Number) } else {
    m = /^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$/.exec(t)
    if (!m) return null
    ;[, d, mo, y] = m.map(Number)
  }
  const check = new Date(Date.UTC(y, mo - 1, d))
  if (check.getUTCFullYear() !== y || check.getUTCMonth() !== mo - 1 || check.getUTCDate() !== d) return null
  return `${y}-${pad(mo)}-${pad(d)}`
}

function parse(type, text) {
  if (!text.trim()) return ''
  if (type === 'time') return parseTime(text)
  if (type === 'datetime-local') {
    const [datePart, timePart = '00:00'] = text.trim().split(/[ T]+/)
    const date = parseDate(datePart || '')
    const time = parseTime(timePart)
    return date && time ? `${date}T${time}` : null
  }
  return parseDate(text)
}

const PLACEHOLDER = { date: 'dd/mm/yyyy', 'datetime-local': 'dd/mm/yyyy hh:mm', time: 'hh:mm' }
// Character width of the text box: without it an <input> defaults to 20 characters (~170px),
// far wider than the native picker it replaces, and squeezes tight toolbars.
const SIZE = { date: 10, 'datetime-local': 16, time: 5 }

export default function DateInput({
  type = 'date', value, onChange, min, max, className = '', style, disabled, title,
  required, id, name, 'aria-label': ariaLabel, placeholder,
}) {
  const [text, setText] = useState(() => toDisplay(type, value))
  const nativeRef = useRef(null)

  useEffect(() => { setText(toDisplay(type, value)) }, [type, value])

  const emit = (next) => {
    if (next === (value || '')) return
    onChange?.({ target: { value: next, name }, currentTarget: { value: next, name } })
  }

  const commit = () => {
    const parsed = parse(type, text)
    const inRange = parsed === '' || parsed === null
      || ((!min || parsed >= min) && (!max || parsed <= max))
    if (parsed === null || !inRange) {
      setText(toDisplay(type, value)) // invalid or out of range: keep the last good value
      return
    }
    if (parsed === '' && required) {
      setText(toDisplay(type, value))
      return
    }
    setText(toDisplay(type, parsed))
    emit(parsed)
  }

  const openCalendar = () => {
    const el = nativeRef.current
    if (!el || disabled) return
    try { el.showPicker() } catch { el.focus() }
  }

  return (
    <span className={`date-input ${styles.root} ${disabled ? styles.disabled : ''} ${className}`} style={style} title={title}>
      <input
        id={id}
        name={name}
        type="text"
        data-date-text=""
        className={styles.text}
        value={text}
        placeholder={placeholder || PLACEHOLDER[type] || PLACEHOLDER.date}
        size={SIZE[type] || SIZE.date}
        inputMode="numeric"
        autoComplete="off"
        disabled={disabled}
        required={required}
        aria-label={ariaLabel || PLACEHOLDER[type]}
        onChange={e => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); commit() } }}
      />
      {type !== 'time' && (
        <button type="button" className={styles.calendar} onClick={openCalendar} disabled={disabled}
                tabIndex={-1} aria-label="Open calendar">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <rect x="3" y="5" width="18" height="16" rx="2" /><path d="M16 3v4M8 3v4M3 10h18" />
          </svg>
        </button>
      )}
      {type !== 'time' && (
        <input
          ref={nativeRef}
          type={type}
          className={styles.native}
          value={value || ''}
          min={min}
          max={max}
          tabIndex={-1}
          aria-hidden="true"
          disabled={disabled}
          onChange={e => emit(e.target.value)}
        />
      )}
    </span>
  )
}
