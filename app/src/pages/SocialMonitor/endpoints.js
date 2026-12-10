// Where the self-hosted Social Media Monitoring frontend lives, and how this
// page signs into it.
//
// vendor/social-monitoring-frontend is built with base '/social-app/' and copied
// into public/social-app/ (see scripts/build-social-app.mjs) -- served as
// plain static files from this same origin, not proxied to an external
// deployment. Its own /api/* calls are baked in at build time to go to
// /api/socialmon/*, handled by socialmon_backend (mounted in unified_api.py).
//
// It still needs to be same-origin rather than just linked to directly:
// its session is a bearer token kept in localStorage (not a cookie), and
// that only reads back correctly if the app is served from this same origin.

export const SOCIAL_APP_PATH = import.meta.env.VITE_SOCIAL_APP_PATH || '/social-app/social-analytics'

// NOT under SOCIAL_APP_PATH: that path now serves static files only (the
// built frontend bundle). API calls -- both this hook's own login-bypass
// call below and the embedded app's own axios calls (baked in at build time,
// see vendor/social-monitoring-frontend/.env.fortress) -- go through the general
// /api proxy to socialmon_backend's prefix-stripped mount in unified_api.py.
export const SOCIAL_APP_API_PATH = import.meta.env.VITE_SOCIAL_APP_API_PATH || '/api/socialmon/api'

// The key services/tokenStorage.ts reads on boot -- the platform's own session
// token is written here before the iframe loads (see useSocialAppSession).
// Same-origin localStorage is shared between this page and the iframe, so
// there is no postMessage step: writing here is writing there. Platform
// sign-out (src/auth/AuthContext.jsx) already clears this key too.
export const SOCIAL_APP_TOKEN_KEY = 'auth_token'
