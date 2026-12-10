// Where the News Monitoring app is mounted. Same idea as src/pages/AdsBData/app/routes.js: the ported screens were written for an
// app that owned "/" ("/satp/today", "/website-scraper/runs/…"), so every in-app link goes through newsPath() / nav.jsx and is
// rebased onto the mount point. Route *definitions* in App.jsx stay relative.
export const NEWS_BASE = '/monitoring/news'

/** "/satp/today" -> "/monitoring/news/satp/today". Relative paths, already-rebased paths and external URLs pass through. */
export function newsPath(p) {
  if (typeof p !== 'string') return p
  if (!p.startsWith('/') || p.startsWith('//')) return p
  if (p === NEWS_BASE || p.startsWith(`${NEWS_BASE}/`) || p.startsWith(`${NEWS_BASE}?`)) return p
  return p === '/' ? NEWS_BASE : `${NEWS_BASE}${p}`
}

/** The inverse, for code that reads location.pathname: "/monitoring/news/satp/today" -> "/satp/today". */
export function stripNewsBase(pathname) {
  if (pathname === NEWS_BASE) return '/'
  return pathname.startsWith(`${NEWS_BASE}/`) ? pathname.slice(NEWS_BASE.length) : pathname
}
