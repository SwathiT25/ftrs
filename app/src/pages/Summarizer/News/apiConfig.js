// Every backend endpoint the Report Generator + Daily Digest pages call.
//
// Ported from Summarizer-Dashboard-main/src/apiConfig.js. Two things changed
// when this became a page inside the platform rather than its own app:
//
//   1. No API_BASE. The standalone build read VITE_API_BASE_URL so it could
//      point at a backend on another host. Here the backend is the same unified
//      process as every other page's, reached same-origin through Vite's proxy
//      in dev and nginx in production -- exactly like /api/query.
//   2. The paths moved. Standalone these were /api/news/* and /api/digest/*;
//      /api/news/* already belongs to the news backend in this process, so the
//      whole surface sits under /api/summarizer -- see
//      backend/summarizer_backend/routers/summarizer.py.

const BASE = '/api/summarizer'

export const ENDPOINTS = {
  // Report Generator (ReportGenerator.jsx)
  newsDateBounds: `${BASE}/date-bounds`, // GET
  newsSummarize: `${BASE}/summarize`, // POST
  newsSummarizeCancel: (id) => `${BASE}/summarize/${encodeURIComponent(id)}/cancel`, // POST -- stops a running summarize (best effort)
  taxonomy: `${BASE}/taxonomy`, // GET -- v4 event taxonomy for the pickers
  countries: `${BASE}/countries`, // GET -- [{code, name}] for the country selectors
  sources: `${BASE}/sources`, // GET -- {sources:[{id,label,available,count,latest_date,detail}]} for the Source picker
  sendReport: `${BASE}/send-report`, // POST -- emails an already-generated report to one analyst

  // Daily Digest (DailyDigest.jsx)
  digestFilters: `${BASE}/digest/filters`, // GET -- countries/root codes/event codes
  digestSettings: `${BASE}/digest/settings`, // GET, PUT
  digestRunNow: `${BASE}/digest/run-now`, // POST
  digestStatus: `${BASE}/digest/status`, // GET -- state, next run, retries, last run (scheduler.build_status)
  digestEnabled: `${BASE}/digest/enabled`, // POST {enabled} -- pause / resume without saving the form
  digestHistory: `${BASE}/digest/history`, // GET
  digestHistoryEntry: (id) => `${BASE}/digest/history/${encodeURIComponent(id)}`, // DELETE

  // Alert Sessions (AlertSessions.jsx) -- persistent, multi-session alternative to the single
  // global Daily Digest above; additive, does not replace it. See
  // backend/summarizer_backend/routers/alert_sessions.py.
  alertSessionsTaxonomy: `${BASE}/alert-sessions/taxonomy`, // GET -- Domain -> Category -> Topic tree
  alertSessions: `${BASE}/alert-sessions`, // GET (list), POST (create)
  alertSession: (id) => `${BASE}/alert-sessions/${encodeURIComponent(id)}`, // GET, PUT, DELETE
  alertSessionRunNow: (id) => `${BASE}/alert-sessions/${encodeURIComponent(id)}/run-now`, // POST
  alertSessionRuns: (id) => `${BASE}/alert-sessions/${encodeURIComponent(id)}/runs`, // GET
  alertSessionRun: (id, runId) =>
    `${BASE}/alert-sessions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}`, // GET

  // Liveness/readiness — owned by the social app for the whole process.
  health: '/health', // GET

  // The analyst roster S2 Grid's alert system already maintains (name + real
  // email per person) -- reused here so "send report to" picks a known
  // recipient instead of a free-typed address. Cross-backend on purpose: it's
  // one shared roster, not a second copy.
  alertUsers: '/api/s2/alerts/users', // GET

  // Admin-only account roster (backend/news_backend/routers/users.py) -- reused here (not
  // alertUsers above, which has no `role`) to populate Alert Sessions' admin-only
  // "viewing: <user>" filter dropdown.
  usersList: '/api/users', // GET, admin only
}
