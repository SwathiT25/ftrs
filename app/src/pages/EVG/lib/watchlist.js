// The viewer's watchlist of tracked events: pinned event ids and, per event, how many articles it had when the viewer last looked (to say "+3 new").
// It lives in this browser only (localStorage), like the display-zone preference: not shared between people or PCs. Pure functions; the storage is passed in
// so they can be tested, and every read / write is guarded (storage can be missing, full or blocked: the page must still work without it).
export const MAX_WATCH = 200
const key = (account) => `evg_watch:${account ?? 'anon'}`
export const emptyWatch = () => ({ ids: [], seen: {} })

export function loadWatch(storage, account) {
  try {
    const raw = storage?.getItem(key(account))
    const v = raw ? JSON.parse(raw) : null
    if (!v || !Array.isArray(v.ids)) return emptyWatch()
    return { ids: v.ids.filter(x => typeof x === 'string').slice(0, MAX_WATCH), seen: v.seen && typeof v.seen === 'object' && !Array.isArray(v.seen) ? v.seen : {} }
  } catch {
    return emptyWatch()
  }
}

export function saveWatch(storage, account, watch) {
  try {
    storage.setItem(key(account), JSON.stringify(watch))
    return true
  } catch {
    return false
  }
}

export const isWatched = (watch, id) => watch.ids.includes(id)
export const toggleWatch = (watch, id) => (watch.ids.includes(id) ? { ...watch, ids: watch.ids.filter(x => x !== id) } : { ...watch, ids: [id, ...watch.ids].slice(0, MAX_WATCH) })
export const removeWatch = (watch, id) => ({ ids: watch.ids.filter(x => x !== id), seen: Object.fromEntries(Object.entries(watch.seen).filter(([k]) => k !== id)) })
export const markSeen = (watch, id, nArticles, at = new Date().toISOString()) => ({ ...watch, seen: { ...watch.seen, [id]: { n_articles: nArticles, at } } })
