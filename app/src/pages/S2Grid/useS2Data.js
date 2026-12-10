import { useCallback, useEffect, useRef, useState } from 'react'
import { isAbort, s2Get } from './api'
import { keepWhileLoading } from './lib/staleData'
import { useAuth } from '../../auth/AuthContext'

/**
 * Fetch one S2 endpoint, aborting the previous request whenever `url` changes.
 *
 * Aborting is the point of this hook, not an optimisation. The map re-queries on
 * every pan, zoom and filter change; without it a slow earlier response can land
 * after a newer one and repaint the map with cells the user has already scrolled
 * away from. The backend treats the resulting client disconnect as normal (see
 * s2grid_backend/service.py's note on BrokenPipeError).
 *
 * `enabled: false` aborts the fetch and clears stale data/loading/error, so a
 * disabled filter cannot retain another scope's selectable options.
 */
export function useS2Resource(url, { enabled = true } = {}) {
  const { user } = useAuth()
  const requestKey = enabled && url ? JSON.stringify([url, user?.id ?? user?.username ?? null]) : null
  const currentKeyRef = useRef(requestKey)
  currentKeyRef.current = requestKey
  const [resource, setResource] = useState({ key: null, data: null, error: null, loading: false })
  const [reloadToken, setReloadToken] = useState(0)
  const abortRef = useRef(null)

  const reload = useCallback(() => setReloadToken(t => t + 1), [])

  useEffect(() => {
    if (!requestKey) {
      setResource({ key: null, data: null, error: null, loading: false })
      abortRef.current?.abort()
      return undefined
    }

    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    let cancelled = false
    const isCurrent = () => !cancelled && currentKeyRef.current === requestKey
    setResource(prev => isCurrent() ? { key: requestKey, data: prev.key === requestKey ? prev.data : null, error: null, loading: true } : prev)

    s2Get(url, { signal: controller.signal })
      .then(payload => {
        if (!isCurrent()) return
        setResource(prev => isCurrent() ? { ...prev, data: payload, error: null } : prev)
      })
      .catch(err => {
        // An abort is this hook working as designed, not a failure to report.
        if (!isCurrent() || isAbort(err)) return
        // A failed refresh may keep the last successful result, but only for
        // this exact URL/account. Consumers display the error beside it.
        setResource(prev => isCurrent() ? { ...prev, error: err.message || String(err) } : prev)
      })
      .finally(() => {
        if (isCurrent()) setResource(prev => isCurrent() ? { ...prev, loading: false } : prev)
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [url, requestKey, reloadToken])

  const current = requestKey && resource.key === requestKey
  return { data: current ? resource.data : null, error: current ? resource.error : null, loading: Boolean(requestKey) && (!current || resource.loading), reload }
}

/**
 * Debounce a value. Leaflet fires `moveend` once per gesture, but a filter tick
 * and a pan can land in the same frame, and the viewport query is the expensive
 * one -- so the URL that drives it settles for `delay` ms first.
 */
export function useDebounced(value, delay = 250) {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delay)
    return () => clearTimeout(timer)
  }, [value, delay])
  return settled
}

/**
 * `data` from useS2Resource, but the previous payload stays up while the next one loads, as long as `scope` is unchanged.
 * See lib/staleData.js for why the map needs this.
 */
export function useKeepWhileLoading(data, scope) {
  const heldRef = useRef(null)
  const { held, shown } = keepWhileLoading(heldRef.current, data, scope)
  heldRef.current = held
  return shown
}
