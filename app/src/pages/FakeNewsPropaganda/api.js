// The Fake News & Propaganda module's client for its own backend (the Evidence Desk service).
//
// Same-origin and same session as the rest of the platform: every call goes to /api/factcheck/..., which the dev server
// (vite.config.js) and nginx (nginx.conf) forward to the Evidence Desk service with the prefix removed, and every call
// carries the platform's own bearer token. The service checks that token with the platform's /api/auth/me, so there is no
// second login.
//
// Kept SEPARATE from the platform session (05/12): a 401 here does not sign anyone out by itself. The service is a separate
// deployment that may be missing or tied to another Fortress (it then rejects every token), and its pages poll (heartbeat
// every minute), so treating its 401 as "session gone" signed people out of the whole platform. On a 401 the platform's own
// /api/auth/me is asked: if the platform session is really gone, authFetch signs out as everywhere else; if not, the error
// is marked `unavailable` and the module shows that its service is not connected. 502/503/504 are `unavailable` too.
import { authFetch, getToken } from '../../auth/api'

const PREFIX = '/api/factcheck'

export class FactcheckUnavailable extends Error {
  constructor(status) {
    super(`The Fake News & Propaganda service is not connected on this server (HTTP ${status}).`)
    this.unavailable = true
    this.status = status
  }
}

async function call(path, { method = 'GET', body, signal } = {}) {
  const token = getToken()
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`
  const response = await fetch(PREFIX + path, { method, headers, signal, body: body !== undefined ? JSON.stringify(body) : undefined })
  const text = await response.text()
  let data = null
  if (text) { try { data = JSON.parse(text) } catch { data = null } }
  if (response.ok) return data
  if (response.status === 401) {
    await authFetch('/api/auth/me')           // signs out (and throws) only when the platform session itself is gone
    throw new FactcheckUnavailable(401)
  }
  if ([502, 503, 504].includes(response.status) || (response.status >= 500 && data === null)) throw new FactcheckUnavailable(response.status)
  const detail = data && (typeof data.detail === 'string' ? data.detail : typeof data.error === 'string' ? data.error : null)
  throw new Error(detail || `Request failed (HTTP ${response.status})`)
}

export const qs = (o) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(o || {})) {
    if (v !== undefined && v !== null && v !== '' && !(Array.isArray(v) && !v.length)) p.set(k, Array.isArray(v) ? v.join(',') : v)
  }
  const s = p.toString()
  return s ? '?' + s : ''
}

export const api = {
  me: () => call('/auth/me'),
  heartbeat: (page) => call('/auth/heartbeat', { method: 'POST', body: { page } }),
  adminReviewers: () => call('/admin/reviewers'),
  adminLabels: (params) => call('/admin/labels' + qs(params)),
  overview: () => call('/overview'),
  check: (text, postedAt, claimDate, signal) => call('/check', { method: 'POST', body: { text, postedAt, claimDate }, signal }),
  checkBrief: (text, question, signal) => call('/check/brief', { method: 'POST', body: { text, question }, signal }),   // chat "Apply fact-check"
  // the chat's fact-check, claim by claim: split the answer, check each claim, then the overall summary; lookup restores finished ones
  chatCheckClaims: (question, text, signal) => call('/chat-check/claims', { method: 'POST', body: { question, text }, signal }),
  chatCheckClaim: (key, index, sourceDates, signal) => call('/chat-check/claim', { method: 'POST', body: { key, index, sourceDates }, signal }),
  chatCheckSummary: (key, signal) => call('/chat-check/summary', { method: 'POST', body: { key }, signal }),
  factchecks: (params, signal) => call('/factchecks' + qs(params), { signal }),
  factcheck: (id) => call('/factchecks/' + encodeURIComponent(id)),
  facets: () => call('/factchecks/facets'),
  feed: (params, signal) => call('/feed' + qs(params), { signal }),
  feedSummary: (hours, platform) => call('/feed/summary' + qs({ hours, platform })),
  post: (id) => call('/feed/' + encodeURIComponent(id)),
  taxonomy: () => call('/review/taxonomy'),
  reviewOpen: (ref, text) => call('/review/open', { method: 'POST', body: { ref, text } }),
  reviewSave: (payload) => call('/review', { method: 'POST', body: payload }),
  reviewQueue: (params) => call('/review/queue' + qs(params)),
  reviewStats: () => call('/review/stats'),
  features: () => call('/features'),
  patterns: (params) => call('/patterns' + qs(params)),
  reviewSuggestions: (ref, text) => call('/review/suggestions', { method: 'POST', body: { ref, text } }),
  insights: (text, postedAt, selfId) => call('/insights', { method: 'POST', body: { text, postedAt, selfId } }),
  news: (params, signal) => call('/news' + qs(params), { signal }),
  newsOutlets: (hours) => call('/news/outlets' + qs({ hours })),
  newsItem: (id) => call('/news/' + encodeURIComponent(id)),
}
