// Where this ported app's API and static assets live inside the platform.
//
// Upstream, the flight-tracking app was its own deployment: it called a bare
// `/api` on its own origin and loaded `/india_states.geojson` from its own
// public root. Folded in here, both of those would collide with the platform's
// own — `/api` belongs to the unified backend, and the geojson would have to
// sit in Fotress's public root under a name that says nothing about who owns it.
//
// The doubled `/api` is not a typo. The ADS-B backend is mounted at /api/adsb
// and prefix-stripped, exactly like socialmon, because its own routes declare
// /api/auth, /api/chat and /api/statistics — all of which News and Social
// already own. unified_api removes the /api/adsb prefix and the child sees the
// bare /api/... path its 76 routes are written against. See
// backend/adsb_backend/__init__.py for why stripping beat renaming the routes.
export const ADSB_API_BASE = '/api/adsb/api'

// Public assets are namespaced under /adsb/ for the same reason — see
// public/adsb/.
export const ADSB_ASSET_BASE = '/adsb'

/**
 * The platform's bearer token, as a headers object.
 *
 * This app no longer has a login of its own: identity comes from the platform
 * session the analyst already signed into, so every call has to say who is
 * making it. Only the platform token is used; no other application's stored
 * token or shared identity is an authentication fallback.
 *
 * Read per request rather than captured once, so signing out (or signing in as
 * someone else in another tab) takes effect on the next call rather than on a
 * reload. Returns {} rather than throwing when storage is unavailable, which
 * lets the request go out and fail on the server's terms.
 *
 * Keep the key in step with TOKEN_KEY in src/auth/api.js.
 */
export function adsbAuthHeaders() {
  try {
    const token = localStorage.getItem('intel_ops_token');
    return token ? { Authorization: `Bearer ${token}` } : {};
  } catch {
    return {};
  }
}
