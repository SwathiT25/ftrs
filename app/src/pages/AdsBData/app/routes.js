// Where this app is mounted inside the platform.
//
// Upstream it owned its origin root, so its nav linked to '/', '/chat',
// '/statistics' and compared location.pathname against those literals. Mounted
// under /adsb-data those links would navigate out of the page and into the
// platform's own routes, and every active-tab check would silently read false.
//
// Route *definitions* in App.jsx stay relative — a nested <Routes> matches the
// pathname remaining after the parent's /adsb-data/* — so only the outbound
// links, redirects and pathname comparisons go through here.
export const ADSB_BASE = '/adsb-data'

/** Absolute in-platform path for one of this app's routes. */
export const adsbPath = (p = '/') =>
  !p || p === '/' ? ADSB_BASE : `${ADSB_BASE}${p.startsWith('/') ? p : `/${p}`}`
