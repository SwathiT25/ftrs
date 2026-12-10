// Every backend endpoint the Social Report Generator + Social Daily Digest + Social Alert
// Sessions pages call -- the social_summarizer_backend sibling of apiConfig.js's ENDPOINTS,
// ported from the standalone "Social Media Insights" app (sm_summarizer).
//
// Reached same-origin through Vite's proxy in dev / nginx in production, exactly like apiConfig.js.

const BASE = '/api/social-summarizer'

export const ENDPOINTS = {
  // Report Generator (SocialReportGenerator.jsx)
  platforms: `${BASE}/platforms`, // GET -- the 14 known platform keys
  generateReport: `${BASE}/generate-report`, // POST
  sendReport: `${BASE}/send-report`, // POST -- emails an already-generated report

  // Handle library (PlatformHandlePicker.jsx, shared by all three pages)
  handles: `${BASE}/handles`, // GET -- every platform's saved handles
  handlesForPlatform: (platform) => `${BASE}/handles/${encodeURIComponent(platform)}`, // GET
  addCustomHandle: `${BASE}/handles/custom`, // POST
  deleteCustomHandle: (id) => `${BASE}/handles/custom/${encodeURIComponent(id)}`, // DELETE

  // Daily Digest (SocialDailyDigest.jsx) -- settings/history are scoped to the signed-in caller
  // (no user_id in the URL, unlike the standalone app's {user_id}-keyed paths).
  digestSettings: `${BASE}/digest/settings`, // GET, PUT
  digestEnabled: `${BASE}/digest/enabled`, // POST {enabled} -- pause/resume without saving the form
  digestRunNow: `${BASE}/digest/run-now`, // POST -- "Send Test Now"
  digestHistory: `${BASE}/digest/history`, // GET
  digestHistoryEntry: (id) => `${BASE}/digest/history/${encodeURIComponent(id)}`, // DELETE

  // Alert Sessions (SocialAlertSessions.jsx) -- persistent, multi-session alternative to the
  // single-config Daily Digest above; additive, not a replacement.
  alertSessions: `${BASE}/alert-sessions`, // GET (list), POST (create)
  alertSession: (id) => `${BASE}/alert-sessions/${encodeURIComponent(id)}`, // GET, PUT, DELETE
  alertSessionRunNow: (id) => `${BASE}/alert-sessions/${encodeURIComponent(id)}/run-now`, // POST
  alertSessionHistory: (id) => `${BASE}/alert-sessions/${encodeURIComponent(id)}/history`, // GET

  // The platform's one shared name+email roster (s2grid_backend) -- reused here exactly like the
  // News Report Generator/Digest/Alert Sessions do, instead of the standalone app's own hardcoded
  // DEFAULT_ANALYSTS list. See apiConfig.js's own alertUsers entry for the same reasoning.
  alertUsers: '/api/s2/alerts/users', // GET

  // Admin-only account roster, for Alert Sessions' admin "viewing: <user>" filter -- same
  // endpoint apiConfig.js's usersList points at.
  usersList: '/api/users', // GET, admin only
}
