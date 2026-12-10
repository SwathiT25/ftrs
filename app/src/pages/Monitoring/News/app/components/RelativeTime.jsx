import { formatDate as platformDate, formatDateTime as platformDateTime, formatTime as platformTime, IST_TZ } from '../../../../../lib/dateFormat'

export function relativeTime(iso) {
  if (!iso) return 'Never'
  const then = new Date(iso).getTime()
  const now = Date.now()
  const diffMs = now - then
  const diffMin = Math.round(diffMs / 60000)
  if (diffMin <= -1) {
    const ahead = -diffMin
    if (ahead < 60) return `in ${ahead} min`
    const h = Math.round(ahead / 60)
    return h < 24 ? `in ${h} hour${h === 1 ? '' : 's'}` : `in ${Math.round(h / 24)} day(s)`
  }
  if (diffMin < 1) return 'just now'
  if (diffMin < 60) return `${diffMin} min ago`
  const diffHr = Math.round(diffMin / 60)
  if (diffHr < 24) return `${diffHr} hour${diffHr === 1 ? '' : 's'} ago`
  const diffDay = Math.round(diffHr / 24)
  return `${diffDay} day${diffDay === 1 ? '' : 's'} ago`
}

/** "01/12/2026 15:13 UTC": dd/mm/yyyy, 24-hour, in the zone picked for this module (src/lib/dateFormat.js, the platform rule). */
export function formatDateTime(iso) {
  if (!iso) return '—'
  return platformDateTime(iso)
}

/** "01/12/2026" from a calendar day or the start of a timestamp ("2026-12-01", "2026-12-01T08:25:00Z"); never shifted by a zone. */
export function formatDay(value) {
  if (!value) return '—'
  const m = /^\d{4}-\d{2}-\d{2}/.exec(String(value))
  return platformDate(m ? m[0] : value)
}

export function RelativeTime({ iso, className = '' }) {
  return <span className={className} title={iso || ''}>{relativeTime(iso)}</span>
}

// Trusted Source data is reported in India Standard Time, whatever the browser's own time zone is.
const IST = IST_TZ

/** "29/11/2026 10:16 IST" */
export function formatIST(iso) {
  if (!iso) return '—'
  return platformDateTime(iso, IST)
}

/** "10:16" (24-hour, India time) */
export function formatISTTime(iso) {
  if (!iso) return '—'
  return platformTime(iso, IST, { label: false })
}

/** The calendar day of a moment in India, as "2026-11-29". */
export function istDateKey(isoOrDate) {
  const d = isoOrDate instanceof Date ? isoOrDate : new Date(isoOrDate)
  return new Intl.DateTimeFormat('en-CA', { timeZone: IST, year: 'numeric', month: '2-digit', day: '2-digit' }).format(d)
}

export const todayIST = () => istDateKey(new Date())
