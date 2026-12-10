// Every backend endpoint the summarizer feature (Report Generator + Daily
// Digest) calls. Centralized here instead of inlined per-fetch so the full
// surface a deployed backend must expose is visible in one place.
//
// API_BASE is read from VITE_API_BASE_URL at *build* time (Vite inlines
// import.meta.env.VITE_* into the compiled bundle -- there is no runtime
// env access once this is a static build served by something other than
// `vite dev`). Empty string keeps every call same-origin-relative, which
// works when the backend is reverse-proxied under the same domain as the
// built static files (e.g. nginx forwarding /api/* -- see Fotress_SNSF's
// nginx.conf for the same pattern). Set VITE_API_BASE_URL to the backend's
// full URL instead when frontend and backend are deployed on different
// hosts/ports -- the backend's CORS is already open (allow_origins=["*"]
// in backend/main.py), so cross-origin calls work with no reverse proxy at
// all.
export const API_BASE = import.meta.env.VITE_API_BASE_URL || ''

export const ENDPOINTS = {
  // Report Generator (Summarizer.jsx)
  newsDateBounds: `${API_BASE}/api/news/date-bounds`, // GET
  newsSummarize: `${API_BASE}/api/news/summarize`, // POST

  // Daily Digest (DailyDigest.jsx)
  digestFilters: `${API_BASE}/api/digest/filters`, // GET -- countries/root codes/event codes
  digestSettings: `${API_BASE}/api/digest/settings`, // GET, PUT
  digestRunNow: `${API_BASE}/api/digest/run-now`, // POST
  digestHistory: `${API_BASE}/api/digest/history`, // GET
  digestHistoryEntry: (id) => `${API_BASE}/api/digest/history/${encodeURIComponent(id)}`, // DELETE

  // Liveness/readiness
  health: `${API_BASE}/health`, // GET
}
