import { useCallback, useEffect, useState } from 'react'
import { S2_PREFS, isAbort, s2Get, s2Post } from './api'
import { useAuth } from '../../auth/AuthContext'

/**
 * The signed-in account's own priority sources (taxonomy v4.1). Loaded once per account: the result is stored with the
 * account it belongs to and ignored for anyone else, so signing in as another user in the same tab can never show or
 * apply the previous user's list.
 *
 * `loaded` is true once the list (possibly empty) is known for THIS account; `error` is set instead when it could not be
 * read, so the page can carry on unfiltered rather than wait forever.
 */
export function useSourcePriority(enabled) {
  const { user } = useAuth()
  const userKey = user?.id ?? user?.username ?? null
  const active = Boolean(enabled && userKey !== null)
  const [state, setState] = useState({ key: null, sources: [], error: null })
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState(null)

  useEffect(() => {
    if (!active) return undefined
    const controller = new AbortController()
    s2Get(S2_PREFS.sourcePriority, { signal: controller.signal })
      .then(data => setState({ key: userKey, sources: Array.isArray(data?.sources) ? data.sources : [], error: null }))
      .catch(err => { if (!isAbort(err)) setState({ key: userKey, sources: [], error: err.message || String(err) }) })
    return () => controller.abort()
  }, [active, userKey])

  const mine = active && state.key === userKey
  const write = useCallback(async list => {
    setSaving(true)
    setSaveError(null)
    try {
      const data = await s2Post(S2_PREFS.sourcePriority, { sources: list })
      const sources = Array.isArray(data?.sources) ? data.sources : []
      setState({ key: userKey, sources, error: null })
      return sources
    } catch (err) {
      setSaveError(err.message || String(err))
      return null
    } finally {
      setSaving(false)
    }
  }, [userKey])

  return {
    userKey: active ? userKey : null,
    loaded: mine && state.error === null,
    failed: mine && state.error !== null,
    error: mine ? state.error : null,
    sources: mine ? state.sources : [],
    saving,
    saveError,
    save: write,
    clear: useCallback(() => write([]), [write]),
  }
}
