// A time-of-day picker for schedule forms (alert-session times, the daily digest's send time): an hour list (1-12),
// a minute list (00-59) and an AM / PM toggle. Nothing is typed, so there is no invalid value to reject, and the
// 12/24-hour trap (is "12:30" noon or half past midnight?) cannot happen -- the toggle says which.
//
// Same contract as <DateInput type="time">: `value` is a 24-hour 'HH:mm' string (or '' for none) and onChange
// receives { target: { value, name } } with a 24-hour 'HH:mm' string, so callers, the API and the stored schedules
// are unchanged. Only how the time is picked and shown differs.
import { from12h, to12h } from '../lib/dateFormat'
import styles from './TimeOfDayPicker.module.css'

const HOURS = Array.from({ length: 12 }, (_, i) => i + 1)
const MINUTES = Array.from({ length: 60 }, (_, i) => i)
const pad = (n) => String(n).padStart(2, '0')

export default function TimeOfDayPicker({
  value, onChange, disabled, id, name, className = '', 'aria-label': ariaLabel = 'Time',
}) {
  // An empty value shows 12:00 AM but stays empty until the user picks something.
  const parts = to12h(value) || { hour: 12, minute: 0, period: 'AM' }

  const emit = (hour, minute, period) => {
    const next = from12h(hour, minute, period)
    if (next === value) return
    onChange?.({ target: { value: next, name }, currentTarget: { value: next, name } })
  }

  return (
    <span className={`${styles.root} ${disabled ? styles.disabled : ''} ${className}`} role="group" aria-label={ariaLabel}>
      <select
        id={id}
        className={styles.select}
        aria-label={`${ariaLabel}: hour`}
        value={parts.hour}
        disabled={disabled}
        onChange={e => emit(Number(e.target.value), parts.minute, parts.period)}
      >
        {HOURS.map(h => <option key={h} value={h}>{h}</option>)}
      </select>
      <span className={styles.colon} aria-hidden="true">:</span>
      <select
        className={styles.select}
        aria-label={`${ariaLabel}: minute`}
        value={parts.minute}
        disabled={disabled}
        onChange={e => emit(parts.hour, Number(e.target.value), parts.period)}
      >
        {MINUTES.map(m => <option key={m} value={m}>{pad(m)}</option>)}
      </select>
      <span className={styles.period} role="group" aria-label={`${ariaLabel}: AM or PM`}>
        {['AM', 'PM'].map(p => (
          <button
            key={p}
            type="button"
            className={`${styles.periodBtn} ${parts.period === p ? styles.periodActive : ''}`}
            aria-pressed={parts.period === p}
            disabled={disabled}
            onClick={() => emit(parts.hour, parts.minute, p)}
          >
            {p}
          </button>
        ))}
      </span>
    </span>
  )
}
