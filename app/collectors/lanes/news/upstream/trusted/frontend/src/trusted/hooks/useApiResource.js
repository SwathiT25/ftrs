import { useCallback, useEffect, useRef, useState } from 'react'

// Small, familiar {data, loading, error, refetch} hook (app.md AD-7) --
// used for EVERY server read in the Trusted Sources section instead of
// raw useEffect fetches, and instead of adding React Query as a second
// state-management model on top of the existing Zustand store.
//
// Requests are COALESCED: at most one is in flight per resource at a time.
// Six pages poll this hook with setInterval(refetch, 4000) while a pipeline
// run is RUNNING, and setInterval fires on its own schedule regardless of
// whether the previous response has come back. Without this guard, any
// server slowness compounds without bound -- a 30s response time means ~7
// stacked requests per call site, and with a Dashboard + Scheduler tab open
// that is enough to consume every slot in the backend's 40-thread request
// pool, at which point the API stops answering ANY request (including
// /api/health) and never recovers on its own, because the polling never
// stops while the run is still RUNNING. Coalescing keeps a slow backend slow
// instead of letting it become an unresponsive one.
//
// A refetch that arrives while one is in flight is not dropped, it is
// remembered and re-run once the current one settles -- so manual refetches
// after a mutation (Run Now, save, delete) still always end up showing
// fresh data.
export function useApiResource(fetcher, deps = [], options = {}) {
  const { pollInterval } = options || {}
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const seq = useRef(0)
  const inFlight = useRef(false)
  const queued = useRef(false)
  const refetchRef = useRef(null)
  const hasLoadedRef = useRef(false)
  const [isFetching, setIsFetching] = useState(false)

  const refetch = useCallback(() => {
    if (inFlight.current) {
      queued.current = true
      return
    }
    inFlight.current = true
    setIsFetching(true)
    const mySeq = ++seq.current
    if (!hasLoadedRef.current) {
      setLoading(true)
    }
    setError(null)
    const settle = () => {
      inFlight.current = false
      setIsFetching(false)
      if (queued.current) {
        queued.current = false
        if (refetchRef.current) refetchRef.current()
      }
    }
    fetcher()
      .then((result) => {
        if (mySeq === seq.current) {
          setData(result)
          hasLoadedRef.current = true
          setLoading(false)
        }
      })
      .catch((err) => {
        if (mySeq === seq.current) {
          setError(err)
          setLoading(false)
        }
      })
      .then(settle, settle)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  refetchRef.current = refetch

  useEffect(() => {
    refetch()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  // Background polling support with interval cleanup on unmount
  useEffect(() => {
    if (!pollInterval || pollInterval <= 0) return
    const timer = setInterval(() => {
      if (refetchRef.current) {
        refetchRef.current()
      }
    }, pollInterval)
    return () => clearInterval(timer)
  }, [pollInterval])

  return { data, loading, error, refetch, isFetching }
}
