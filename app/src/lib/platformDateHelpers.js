/** Current calendar date in the platform's display timezone (India). */
export function todayIST(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now).reduce((acc, p) => (acc[p.type] = p.value, acc), {})
  return `${parts.year}-${parts.month}-${parts.day}`
}

/** Calendar-day offset, avoiding UTC conversion of a local date-only value. */
export function dateDaysAgoIST(days, now = new Date()) {
  const parts = new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now).reduce((acc, p) => (acc[p.type] = p.value, acc), {})
  const date = new Date(Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day) - days))
  return date.toISOString().slice(0, 10)
}


