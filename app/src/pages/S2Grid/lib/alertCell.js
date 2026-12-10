import { resolveEventUrl, urlKey } from '../eventUrl.js'

/** The link an alert item opens: its own article, else the first listed one. */
export function alertItemLink(it) {
  return it?.url || (it?.articles || []).find(x => x?.url)?.url || null
}

/** An event row built from an alert item, for an article the popup's own event list does not hold (the list is capped,
 * or still loading). Same field names api_events rows use, so the row and the validation drawer read it unchanged. */
export function eventFromAlertItem(it) {
  return {
    globaleventid: it.globaleventid,
    url: alertItemLink(it),
    title: it.title || null,
    description: it.event_type || null,
    fullname: it.place || null,
    lat: it.lat,
    lon: it.lon,
    tier: it.band,
    hybrid_band: it.band,
    sev: it.w,
    dateadded_ts: it.event_time || null,
    n_mentions: it.n_mentions,
    tone_mean: it.tone,
  }
}

/**
 * The popup of an alert's cell used to list the alert's articles twice: once in the "Triggered this alert" box (built
 * from the alert's own items, with no Validate button) and again, highlighted, in the cell's event list. This pairs each
 * alert article with the cell's own event row (by event id, then by URL) so the box can show the real row with its
 * Validate button, and drops those rows from the list below, so every article appears once.
 *
 * `boxRows`: one per distinct article of the alert, `{ key, item, ev, link }` (`ev` is the cell's event row, or one built
 * from the item when the list does not hold it). `rest`: the cell's events that are not in the box.
 */
export function splitAlertRows(items, events) {
  const list = Array.isArray(events) ? events : []
  if (!Array.isArray(items) || items.length === 0) return { boxRows: [], rest: list }

  const byGid = new Map()
  const byUrl = new Map()
  for (const ev of list) {
    if (ev.globaleventid != null && !byGid.has(String(ev.globaleventid))) byGid.set(String(ev.globaleventid), ev)
    const k = urlKey(resolveEventUrl(ev))
    if (k && !byUrl.has(k)) byUrl.set(k, ev)
  }

  const boxRows = []
  const seen = new Set()
  const usedGids = new Set()
  const usedUrls = new Set()
  items.forEach((it, i) => {
    const link = alertItemLink(it)
    const linkKey = urlKey(link)
    let ev = (it.globaleventid != null && byGid.get(String(it.globaleventid))) || (linkKey && byUrl.get(linkKey)) || null
    if (!ev) {   // the item's other listed articles can be the one the list holds
      for (const a of it.articles || []) {
        const k = urlKey(a?.url)
        if (k && byUrl.has(k)) { ev = byUrl.get(k); break }
      }
    }
    // One row per article: two events of an alert can point at the same URL.
    const identity = linkKey || (ev && urlKey(resolveEventUrl(ev))) || `event:${it.globaleventid ?? i}`
    if (seen.has(identity)) {
      if (ev?.globaleventid != null) usedGids.add(String(ev.globaleventid))
      return
    }
    seen.add(identity)
    if (ev?.globaleventid != null) usedGids.add(String(ev.globaleventid))
    if (linkKey) usedUrls.add(linkKey)
    const evUrl = ev && urlKey(resolveEventUrl(ev))
    if (evUrl) usedUrls.add(evUrl)
    boxRows.push({ key: `${it.globaleventid ?? 'i'}-${i}`, item: it, ev: ev || eventFromAlertItem(it), link: link || (ev && resolveEventUrl(ev)) || null, inList: Boolean(ev) })
  })

  const rest = list.filter(ev => {
    if (ev.globaleventid != null && usedGids.has(String(ev.globaleventid))) return false
    const k = urlKey(resolveEventUrl(ev))
    return !(k && usedUrls.has(k))
  })
  return { boxRows, rest }
}
