import { useEffect, useRef, useState, useCallback } from 'react'
import { evgGet, isAbort } from './api'

/** Fetch one EVG URL; aborts the previous request when the URL changes. `pollMs` re-fetches on an interval (live monitor). */
export function useEvgResource(url, { enabled = true, pollMs = 0 } = {}) {
  const [state, setState] = useState({ url: null, data: null, error: null, loading: false })
  const [tick, setTick] = useState(0)
  const abortRef = useRef(null)
  const reload = useCallback(() => setTick(t => t + 1), [])

  useEffect(() => {
    if (!enabled || !url) {
      setState({ url: null, data: null, error: null, loading: false })
      return undefined
    }
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    setState(prev => ({ url, data: prev.url === url ? prev.data : null, error: null, loading: true }))
    evgGet(url, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setState({ url, data, error: null, loading: false }) })
      .catch(e => { if (!isAbort(e)) setState(prev => ({ url, data: prev.url === url ? prev.data : null, error: e.message || String(e), loading: false })) })
    return () => controller.abort()
  }, [url, enabled, tick])

  useEffect(() => {
    if (!pollMs || !enabled) return undefined
    const id = setInterval(() => setTick(t => t + 1), pollMs)
    return () => clearInterval(id)
  }, [pollMs, enabled])

  return { data: state.url === url ? state.data : null, error: state.error, loading: state.loading, reload }
}
