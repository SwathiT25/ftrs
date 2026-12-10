// Calendar-day arithmetic on "YYYY-MM-DD" and "YYYY-MM" strings. Everything is done in UTC so the
// browser's own time zone can never shift a day.

const parse = (key) => { const [y, m, d] = key.split('-').map(Number); return Date.UTC(y, m - 1, d) }
const fmt = (ms) => new Date(ms).toISOString().slice(0, 10)

export const addDays = (key, n) => fmt(parse(key) + n * 86400000)
export const monthOf = (key) => key.slice(0, 7)

export function addMonths(month, n) {
  const [y, m] = month.split('-').map(Number)
  const t = new Date(Date.UTC(y, m - 1 + n, 1))
  return `${t.getUTCFullYear()}-${String(t.getUTCMonth() + 1).padStart(2, '0')}`
}

/** Monday = 0 … Sunday = 6 for the first day of a month, so the calendar starts on Monday. */
export function firstWeekdayOffset(month) {
  return (new Date(`${month}-01T00:00:00Z`).getUTCDay() + 6) % 7
}

const LONG = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

export const monthTitle = (month) => `${LONG[Number(month.slice(5, 7)) - 1]} ${month.slice(0, 4)}`
/** "29/11/2026" */
export const dayTitle = (key) => `${key.slice(8, 10)}/${key.slice(5, 7)}/${key.slice(0, 4)}`
/** "29/11" */
export const dayShort = (key) => `${key.slice(8, 10)}/${key.slice(5, 7)}`
