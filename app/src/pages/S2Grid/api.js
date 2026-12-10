// Every S2 grid endpoint the page calls, plus the fetch helper they share.
//
// The backend is backend/s2grid_backend/, reached through the same /api proxy
// as everything else (vite.config.js in dev, nginx.conf in production). Paths
// carry the /api/s2 prefix the standalone app did not need -- see
// backend/s2grid_backend/main.py for why.
import { getToken } from '../../auth/api'

const BASE = '/api/s2'

export const S2_ENDPOINTS = {
  meta: `${BASE}/meta`,             // data window + severity cutoffs
  roots: `${BASE}/roots`,           // thematic root codes with counts
  codes: `${BASE}/codes`,           // event codes inside the ticked roots
  pipeline: `${BASE}/pipeline`,     // hourly pipeline status + data freshness (v41 backend only)
  taxa: `${BASE}/taxa`,             // taxonomy v4.1 tree with counts (v41 backend only)
  countries: `${BASE}/countries`,   // FIPS country codes with counts
  sources: `${BASE}/sources`,       // site hosts of the day's articles with counts (v41 backend only)
  grid: `${BASE}/grid`,             // S2 cells for the viewport
  map: `${BASE}/map`,               // location dots for the viewport
  events: `${BASE}/events`,         // events behind one location or cell
  event: `${BASE}/event`,           // one event's own fields + decay curve
  location: `${BASE}/location`,     // metrics for one location
  series: `${BASE}/series`,         // time series for the metrics panel
  news: `${BASE}/news`,             // headlines for a list of event ids
  alertUsers: `${BASE}/alerts/users`,
  alertTempRecipients: `${BASE}/alerts/temp_recipients`,
  alertTempRecipientDelete: `${BASE}/alerts/temp_recipients/delete`,
  alertRules: `${BASE}/alerts/rules`,
  alertLog: `${BASE}/alerts/log`,
  alertUnreadCount: `${BASE}/alerts/unread-count`,
  alertRuleDelete: `${BASE}/alerts/rules/delete`,
  alertTest: `${BASE}/alerts/test`,
}

// Per-account preferences (taxonomy v4.1 backend only). The account is always the signed-in one, taken from the token.
export const S2_PREFS = {
  sourcePriority: `${BASE}/prefs/source-priority`,   // GET -> {sources}; POST {sources:[...]} replaces, [] clears
}

// Taxonomy (v4.1) alerts: their own routes and their own server-side state (alerts_v41 schema). Served only when the
// backend runs with S2_ALERTS_V41=true; the page uses them only when meta.alerts_v41 says so.
export const S2_ALERTS_V41 = {
  users: `${BASE}/alerts41/users`,
  rules: `${BASE}/alerts41/rules`,
  ruleUpdate: `${BASE}/alerts41/rules/update`,
  ruleDelete: `${BASE}/alerts41/rules/delete`,
  run: `${BASE}/alerts41/run`,
  resend: `${BASE}/alerts41/resend`,
  log: `${BASE}/alerts41/log`,
  unread: `${BASE}/alerts41/unread-count`,
  logDays: `${BASE}/alerts41/log/days`,   // per day: how many notifications and how many unseen
  seen: `${BASE}/alerts41/seen`,          // POST {ids:[...]} or {all:true}: mark the account's notifications as seen
  test: `${BASE}/alerts41/test`,
}

// Report Generator alerts (the News and Social alert-session runs) as notifications: backend/report_alerts_backend/.
export const S2_REPORT_ALERTS = {
  feed: '/api/report-alerts/feed',       // GET ?status=&date= -> the caller's alerts, each with `seen`
  days: '/api/report-alerts/days',       // GET ?days= -> per day: total and unseen
  unread: '/api/report-alerts/unread',   // GET -> {count, today}
  seen: '/api/report-alerts/seen',       // POST {keys:[...]} or {all:true, date?}
  run: '/api/report-alerts/run',         // GET ?source=&id= -> the whole alert: summary and references
}

/**
 * Build a query string, dropping empty values and expanding arrays into
 * repeated keys -- `{roots: ['13','14']}` becomes `roots=13&roots=14`, which is
 * the shape the backend's `_multi()` parser expects.
 */
export function s2Query(params) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params || {})) {
    if (value === undefined || value === null || value === '') continue
    if (Array.isArray(value)) {
      if (!value.length) continue
      // The backend joins repeated keys with commas before splitting, so one
      // comma-joined value and N repeated keys are equivalent. Repeated keys
      // keep the URL readable in devtools.
      value.forEach(v => search.append(key, v))
    } else if (typeof value === 'boolean') {
      if (value) search.append(key, '1')
    } else {
      search.append(key, String(value))
    }
  }
  const qs = search.toString()
  return qs ? `?${qs}` : ''
}

class S2Error extends Error {}

/**
 * GET one endpoint. `signal` is required in practice, not optional: the map
 * re-queries on every pan, zoom and filter change, and without aborting the
 * previous request a slow response can land after a newer one and paint stale
 * cells. AbortError is re-thrown so callers can ignore it by name.
 */
export async function s2Get(url, { signal } = {}) {
  const token = getToken()
  const response = await fetch(url, {
    signal,
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  let data
  try {
    data = await response.json()
  } catch {
    throw new S2Error(`Malformed response from ${url} (HTTP ${response.status})`)
  }
  // The backend answers a failed query with 500 + {"error": "..."} rather than
  // an exception page, so both shapes have to be checked.
  if (!response.ok || (data && data.error)) {
    throw new S2Error(data?.error || `HTTP ${response.status} from ${url}`)
  }
  return data
}

export async function s2Post(url, body) {
  const token = getToken()
  const response = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body ?? {}),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok || data?.error) {
    throw new S2Error(data?.error || `HTTP ${response.status} from ${url}`)
  }
  return data
}

// Analyst article validation (backend/validation_backend/, mounted at /api/validation). Not part of the S2 backend:
// it stores in the news database next to app_users and always needs a signed-in account.
export const S2_VALIDATION = {
  article: '/api/validation/article',   // GET ?url= -> my saved row; PUT -> save one wizard step
  submit: '/api/validation/submit',     // POST the whole review at once (the drawer's final Save)
  articleText: '/api/validation/article-text', // GET ?url= -> the article's stored text, for the drawer's reader panel
  mine: '/api/validation/mine',         // POST {urls} -> which of them I have validated
  places: '/api/validation/places',     // GET ?q=&kind=&iso2=&near= -> place suggestions (typeahead)
  nearest: '/api/validation/places/nearest', // GET ?lat=&lon= -> the closest known place
}

/** One validation call. Unlike s2Get/s2Post it surfaces the server's `detail` sentence (409 step locks, 503). */
export async function validationRequest(url, { method = 'GET', body, signal } = {}) {
  const token = getToken()
  const response = await fetch(url, {
    method,
    signal,
    headers: {
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok || data?.error) {
    const detail = typeof data?.detail === 'string' ? data.detail
      : data?.error === 'validation_error' ? 'Some fields are not valid. Check the highlighted ones.'
        : null
    throw new S2Error(detail || data?.error || `HTTP ${response.status} from ${url}`)
  }
  return data
}

export function isAbort(error) {
  return error?.name === 'AbortError'
}
