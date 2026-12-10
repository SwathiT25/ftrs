// The one place dates and times are formatted for display. Platform rule (Keshav, 2026-10-09):
// dates are always dd/mm/yyyy, times are 24-hour, and every time carries its zone label. The zone
// is the user's choice per module (see timezone.jsx), UTC by default except the Report Generator (summarizer) and the
// Instability Analysis / S2 Grid page, which default to IST (see defaultTzFor). Values sent to the API are not display
// and stay ISO.

export const DEFAULT_TZ = 'UTC'
export const IST_TZ = 'Asia/Kolkata'

// Modules whose default zone is IST. Their server side already works in IST days (SUMMARIZER_DAY_TZ, S2_DAY_TZ), so a
// UTC default would show times and "today" on a different day than the data means. Trending News (news_engine) is the
// same: its API returns every timestamp in IST already (see trending_backend/news_api.py's `clean()`).
const IST_MODULES = new Set(['summarizer', 'instability', 'trending-news', 'evg'])

/** The zone a module shows times in until the user picks another one. */
export function defaultTzFor(moduleKey) {
  return IST_MODULES.has(moduleKey) ? IST_TZ : DEFAULT_TZ
}

// The zone of the module on screen, kept in step by TimezoneProvider. Formatters default to it so
// plain helper functions need no plumbing; React re-renders come from AppLayout subscribing.
let displayTz = DEFAULT_TZ
export function setDisplayTz(tz) { displayTz = tz || DEFAULT_TZ }
export function getDisplayTz() { return displayTz }

const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/
const cache = new Map()

function fmt(tz, withSeconds) {
  const key = `${tz}|${withSeconds}`
  if (!cache.has(key)) {
    cache.set(key, new Intl.DateTimeFormat('en-GB', {
      timeZone: tz, hourCycle: 'h23',
      day: '2-digit', month: '2-digit', year: 'numeric',
      hour: '2-digit', minute: '2-digit', ...(withSeconds ? { second: '2-digit' } : {}),
    }))
  }
  return cache.get(key)
}

function toDate(value) {
  if (value == null || value === '') return null
  const date = value instanceof Date ? value : new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

function parts(date, tz, withSeconds) {
  const out = {}
  for (const p of fmt(tz, withSeconds).formatToParts(date)) out[p.type] = p.value
  return out
}

/** Short label for a zone: IST and UTC by name, otherwise the browser's abbreviation or offset. */
export function tzLabel(tz = getDisplayTz(), at = new Date()) {
  if (tz === 'Asia/Kolkata') return 'IST'
  if (tz === 'UTC' || tz === 'Etc/UTC') return 'UTC'
  try {
    const name = new Intl.DateTimeFormat('en-GB', { timeZone: tz, timeZoneName: 'short' })
      .formatToParts(at).find(p => p.type === 'timeZoneName')?.value
    return name || tz
  } catch {
    return tz
  }
}

/**
 * dd/mm/yyyy. A bare 'YYYY-MM-DD' is a calendar day, not an instant: it is reformatted as-is so a
 * zone can never move it to the previous or next day.
 */
export function formatDate(value, tz = getDisplayTz(), fallback = '—') {
  tz = tz || getDisplayTz()
  if (typeof value === 'string') {
    const m = DATE_ONLY.exec(value.trim())
    if (m) return `${m[3]}/${m[2]}/${m[1]}`
  }
  const date = toDate(value)
  if (!date) return value ? String(value) : fallback
  const p = parts(date, tz, false)
  return `${p.day}/${p.month}/${p.year}`
}

/** dd/mm/yyyy HH:mm[:ss] <zone>. */
export function formatDateTime(value, tz = getDisplayTz(), { seconds = false, fallback = '—', label = true } = {}) {
  tz = tz || getDisplayTz()
  const date = toDate(value)
  if (!date) return value ? String(value) : fallback
  const p = parts(date, tz, seconds)
  const time = `${p.hour}:${p.minute}${seconds ? `:${p.second}` : ''}`
  return `${p.day}/${p.month}/${p.year} ${time}${label ? ` ${tzLabel(tz, date)}` : ''}`
}

/** HH:mm[:ss] <zone>. */
export function formatTime(value, tz = getDisplayTz(), { seconds = false, fallback = '—', label = true } = {}) {
  tz = tz || getDisplayTz()
  const date = toDate(value)
  if (!date) return value ? String(value) : fallback
  const p = parts(date, tz, seconds)
  return `${p.hour}:${p.minute}${seconds ? `:${p.second}` : ''}${label ? ` ${tzLabel(tz, date)}` : ''}`
}

/** 'YYYY-MM-DD' of an instant as seen in ``tz`` (for "today" defaults in pickers). */
export function isoDayIn(value, tz = getDisplayTz()) {
  const date = toDate(value) || new Date()
  const p = parts(date, tz, false)
  return `${p.year}-${p.month}-${p.day}`
}

/**
 * Convert a wall-clock 'HH:mm' set in ``fromTz`` on ``day`` (default today) to the same instant's
 * 'HH:mm' in ``toTz``. Used to show an alert's own schedule in the viewer's chosen zone.
 */
export function convertWallTime(hhmm, fromTz, toTz, day = new Date()) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(hhmm || '').trim())
  if (!m || fromTz === toTz) return hhmm
  const [y, mo, d] = isoDayIn(day, fromTz).split('-').map(Number)
  // Find the UTC instant whose wall time in fromTz is y-mo-d hh:mm (two passes absorb DST shifts).
  let guess = Date.UTC(y, mo - 1, d, Number(m[1]), Number(m[2]))
  for (let i = 0; i < 2; i++) {
    const p = parts(new Date(guess), fromTz, false)
    const seen = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour), Number(p.minute))
    guess += Date.UTC(y, mo - 1, d, Number(m[1]), Number(m[2])) - seen
  }
  const p = parts(new Date(guess), toTz, false)
  return `${p.hour}:${p.minute}`
}

/** Zones offered in the picker: the common ones first, then everything the browser knows. */
export function timezoneOptions() {
  const common = ['UTC', 'Asia/Kolkata', 'Asia/Dubai', 'Asia/Singapore', 'Asia/Tokyo', 'Europe/London',
    'Europe/Paris', 'America/New_York', 'America/Los_Angeles', 'Australia/Sydney']
  let all = []
  try { all = Intl.supportedValuesOf('timeZone') } catch { /* older browsers: common list only */ }
  return [...common, ...all.filter(z => !common.includes(z))]
}

/** Offset of ``tz`` from UTC at ``at``, in ms (IST = +19,800,000). For aligning axis ticks. */
export function tzOffsetMs(tz = getDisplayTz(), at = new Date()) {
  const p = parts(at, tz, true)
  const wall = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour), Number(p.minute), Number(p.second))
  return wall - Math.floor(at.getTime() / 1000) * 1000
}

/**
 * A schedule set in its own zone, shown in the viewer's: '09:00, 15:00 IST', or when the zones
 * differ '03:30, 09:30 UTC (set as 09:00, 15:00 IST)'. The schedule itself never changes.
 */
export function describeSchedule(times, scheduleTz, viewTz = getDisplayTz(), { hour12 = false } = {}) {
  const list = (times || []).filter(Boolean)
  if (!list.length) return '—'
  // hour12: the schedule forms pick times with an AM/PM control, so they read back the same way. Everywhere else
  // keeps the platform's 24-hour rule.
  const show = hour12 ? formatClock12 : (t) => t
  const own = `${list.map(show).join(', ')} ${tzLabel(scheduleTz)}`
  if (!scheduleTz || scheduleTz === viewTz) return own
  const shown = list.map(t => show(convertWallTime(t, scheduleTz, viewTz))).join(', ')
  return `${shown} ${tzLabel(viewTz)} (set as ${own})`
}

const HHMM = /^(\d{1,2}):(\d{2})$/

/** '13:05' -> { hour: 1, minute: 5, period: 'PM' } (12-hour clock, 12 = noon/midnight); null when not a valid HH:mm. */
export function to12h(hhmm) {
  const m = HHMM.exec(String(hhmm || '').trim())
  if (!m) return null
  const h = Number(m[1]); const minute = Number(m[2])
  if (h > 23 || minute > 59) return null
  return { hour: h % 12 === 0 ? 12 : h % 12, minute, period: h < 12 ? 'AM' : 'PM' }
}

/** (1, 5, 'PM') -> '13:05'. 12 AM is 00:xx and 12 PM is 12:xx. The value every API and stored schedule uses. */
export function from12h(hour, minute, period) {
  const h24 = (Number(hour) % 12) + (period === 'PM' ? 12 : 0)
  return `${String(h24).padStart(2, '0')}:${String(Number(minute)).padStart(2, '0')}`
}

/** '13:05' -> '1:05 PM', '00:00' -> '12:00 AM'. Anything that is not HH:mm comes back unchanged. */
export function formatClock12(hhmm) {
  const p = to12h(hhmm)
  return p ? `${p.hour}:${String(p.minute).padStart(2, '0')} ${p.period}` : hhmm
}
