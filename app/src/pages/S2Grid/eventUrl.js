/** Return only a source URL actually supplied by the data; absence is unknown, not a search source. */
export function resolveEventUrl(ev) {
  return ev.url || null
}

/** A URL as a comparison key: the same article with a trailing slash, a #fragment or other host/scheme case compares equal. */
export function urlKey(url) {
  if (typeof url !== 'string' || !url.trim()) return null
  try {
    const u = new URL(url.trim())
    return `${u.hostname.toLowerCase().replace(/^www\./, '')}${u.pathname.replace(/\/+$/, '')}${u.search}`
  } catch { return url.trim().replace(/#.*$/, '').replace(/\/+$/, '').toLowerCase() }
}

/** Collapses events that resolve to the same URL, keeping the first occurrence -- api_events
 * already orders rows by severity/mentions, so that's the most notable event behind each URL.
 * The events api_events returns are deduped at the GDELT-event grain (reciprocal actor pairs
 * collapsed server-side), not at the URL grain: one article often covers several of those
 * distinct events, and a synthetic search-fallback URL is built from the same place+description
 * for every event missing a real mention link, so both cases can legitimately repeat a URL
 * across multiple rows. This is what makes the click-through list's URLs actually distinct. */
export function dedupeEventsByUrl(events) {
  const seen = new Set()
  const out = []
  for (const ev of events) {
    const url = resolveEventUrl(ev)
    const key = url || `event:${ev.globaleventid ?? out.length}`
    if (seen.has(key)) continue
    seen.add(key)
    out.push(ev)
  }
  return out
}
