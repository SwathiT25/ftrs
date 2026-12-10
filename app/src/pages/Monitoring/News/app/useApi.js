import { useEffect, useRef, useState } from 'react'

// Stale-while-revalidate: what a screen showed last time is shown again at once while fresh data loads in the background,
// so going back to a tab never starts from a blank "Loading…". Identical requests made at the same moment share one fetch.
const CACHE = new Map()       // key -> { data, at }
const INFLIGHT = new Map()    // key -> promise
const MAX_AGE_MS = 10 * 60 * 1000
const MAX_ENTRIES = 200

function keyOf(fetcher, deps) {
  let d = ''
  try { d = JSON.stringify(deps) } catch { d = String(deps) }
  return `${fetcher.toString()}|${d}`
}

function fresh(key) {
  const hit = CACHE.get(key)
  return hit && Date.now() - hit.at < MAX_AGE_MS ? hit : null
}

function load(key, fetcher) {
  if (INFLIGHT.has(key)) return INFLIGHT.get(key)
  const p = Promise.resolve(fetcher()).then((result) => {
    CACHE.set(key, { data: result, at: Date.now() })
    if (CACHE.size > MAX_ENTRIES) CACHE.delete(CACHE.keys().next().value)
    return result
  }).finally(() => INFLIGHT.delete(key))
  INFLIGHT.set(key, p)
  return p
}

/** Fetch on mount and whenever deps change, optionally every pollMs. Returns { data, error, loading }; loading is false once there is anything to show. */
export function useApi(fetcher, deps = [], { pollMs = 0 } = {}) {
  const key = keyOf(fetcher, deps)
  const fetcherRef = useRef(fetcher)
  fetcherRef.current = fetcher
  const [state, setState] = useState(() => {
    const hit = fresh(key)
    return { key, data: hit ? hit.data : null, error: null, loading: !hit }
  })

  // The screen changed what it asks for: show what we already know about the new request at once, or keep what is on screen until the new answer arrives.
  if (state.key !== key) {
    const hit = fresh(key)
    setState({ key, data: hit ? hit.data : state.data, error: null, loading: !hit })
  }

  useEffect(() => {
    let cancelled = false
    async function run() {
      try {
        const result = await load(key, () => fetcherRef.current())
        if (!cancelled) setState((s) => (s.key === key ? { key, data: result, error: null, loading: false } : s))
      } catch (e) {
        if (!cancelled) setState((s) => (s.key === key ? { key, data: s.data, error: e, loading: false } : s))
      }
    }
    run()
    const interval = pollMs > 0 ? setInterval(run, pollMs) : null
    return () => { cancelled = true; if (interval) clearInterval(interval) }
  }, [key, pollMs])

  return { data: state.data, error: state.error, loading: state.key === key ? state.loading : true }
}

/** Ask for something before it is needed (for example when the pointer rests on a tab), so it is already there on arrival. */
export function prefetch(fetcher, deps = []) {
  const key = keyOf(fetcher, deps)
  if (fresh(key)) return
  load(key, fetcher).catch(() => {})
}
