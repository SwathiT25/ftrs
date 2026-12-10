import { useCallback, useEffect, useRef, useState } from 'react'
import { authFetch } from '../../auth/api'
import { useAuth } from '../../auth/AuthContext'

const qs = (params) => {
  const u = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== null && v !== undefined && v !== '') u.set(k, v)
  }
  return u.toString()
}

// Each selection change is one ranking request, and a new filter can take 3-40 s on the server the first time
// (summaries + ranking; repeats are cached). Picker clicks wait a moment so ticking three countries is one request,
// and the keyword is searched when typing pauses (or on Enter), never per keystroke: "f", "fl", "flo" were each a search.
const PICK_DEBOUNCE_MS = 450
const KEYWORD_IDLE_MS = 900
const KEYWORD_MIN_CHARS = 2
const SLOW_AFTER_MS = 5000
const DEFAULT_COUNTRY = 'IN'
const storeKey = (uid) => `trending_filters:${uid ?? 'anonymous'}`

function readSaved(uid) {
  try { return JSON.parse(localStorage.getItem(storeKey(uid)) || 'null') } catch { return null }
}
function writeSaved(uid, value) {
  try { localStorage.setItem(storeKey(uid), JSON.stringify(value)) } catch { /* private window: not remembered */ }
}

/** Owns filter state, trending_meta, and the debounced bell fetch. The page opens on the viewer's last selection
 * (per account, this browser), or India on a first visit, so it never opens empty. */
export default function useTrendingNews() {
  const { user } = useAuth()
  const uid = user?.id
  const [meta, setMeta] = useState(null)
  const [metaError, setMetaError] = useState(null)
  const [countries, setCountries] = useState([])
  const [taxCodes, setTaxCodes] = useState([])
  const [keyword, setKeyword] = useState('')            // the keyword searched
  const [keywordDraft, setKeywordDraft] = useState('')  // what is in the box
  const [window_, setWindow] = useState(null)
  const [dateFrom, setDateFrom] = useState(null)
  const [dateTo, setDateTo] = useState(null)
  const [restored, setRestored] = useState(false)

  const [bell, setBell] = useState(null)
  const [bellError, setBellError] = useState(null)
  const [loading, setLoading] = useState(false)
  const [slow, setSlow] = useState(false)
  const [votes, setVotes] = useState({})

  useEffect(() => {
    // The ranking dataset is warmed in the background on the backend (news_backend/routers/trending.py), but a cold
    // cache can take a couple of minutes after a restart; this timeout turns that wait into a clear message.
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 60_000)
    authFetch('/api/news/trending_meta', { signal: controller.signal })
      .then(m => {
        setMeta(m)
        const windows = (m?.windows || []).map(w => w.key)
        const saved = readSaved(uid)
        const knownC = new Set((m?.countries || []).map(c => c.iso2))
        const knownT = new Set((m?.taxonomy || []).map(t => t.code))
        const c = (saved?.countries || []).filter(x => knownC.has(x))
        const t = (saved?.taxCodes || []).filter(x => knownT.has(x))
        const k = typeof saved?.keyword === 'string' ? saved.keyword : ''
        if (saved && (c.length || t.length || k)) {
          setCountries(c); setTaxCodes(t); setKeyword(k); setKeywordDraft(k)
        } else if (knownC.has(DEFAULT_COUNTRY)) {
          setCountries([DEFAULT_COUNTRY])
        }
        setWindow(windows.includes(saved?.window) ? saved.window : (m?.bell?.window || windows[0] || '3d'))
        setRestored(true)
      })
      .catch(e => setMetaError(e.name === 'AbortError'
        ? 'The trending dataset is still warming up after a restart. Try again in a minute.'
        : e.message))
      .finally(() => clearTimeout(timeout))
    return () => { clearTimeout(timeout); controller.abort() }
  }, [uid])

  // remember the selection (custom dates are not kept: they go stale)
  useEffect(() => {
    if (restored) writeSaved(uid, { countries, taxCodes, keyword, window: window_ })
  }, [restored, uid, countries, taxCodes, keyword, window_])

  // keyword: searched when typing pauses; an emptied box applies at once
  useEffect(() => {
    const draft = keywordDraft.trim()
    if (draft === keyword.trim()) return undefined
    if (!draft) { setKeyword(''); return undefined }
    if (draft.length < KEYWORD_MIN_CHARS) return undefined
    const t = setTimeout(() => setKeyword(draft), KEYWORD_IDLE_MS)
    return () => clearTimeout(t)
  }, [keywordDraft, keyword])
  const applyKeyword = useCallback(() => setKeyword(keywordDraft.trim()), [keywordDraft])

  const filterParams = {
    country: countries.join(','),
    tax: taxCodes.join(','),
    keyword: keyword.trim(),
    ...(dateFrom && dateTo ? { date_from: dateFrom, date_to: dateTo } : { window: window_ }),
  }
  const hasSelection = countries.length > 0 || taxCodes.length > 0 || keyword.trim().length > 0

  const fetchSeq = useRef(0)
  const inFlight = useRef(null)
  const fetchBell = useCallback(async ({ quiet = false } = {}) => {
    if (!restored) return
    if (!hasSelection) { inFlight.current?.abort(); setBell(null); setBellError(null); setLoading(false); return }
    const seq = ++fetchSeq.current
    inFlight.current?.abort()                       // a newer selection replaces the older request
    const controller = new AbortController()
    inFlight.current = controller
    if (!quiet) { setLoading(true); setSlow(false) }
    const slowTimer = setTimeout(() => { if (seq === fetchSeq.current) setSlow(true) }, SLOW_AFTER_MS)
    const timeout = setTimeout(() => controller.abort('timeout'), 90_000)
    try {
      const res = await authFetch(`/api/news/bell?${qs({ ...filterParams, n: 10 })}`, { signal: controller.signal })
      if (seq !== fetchSeq.current) return
      setBell(res)
      setBellError(null)
      const ids = (res.items || []).map(i => i.story_id)
      if (ids.length) {
        authFetch(`/api/news/bell_votes?${qs({ ids: ids.join(',') })}`)
          .then(v => setVotes(prev => ({ ...prev, ...v.votes })))
          .catch(() => {})
      }
    } catch (e) {
      if (seq !== fetchSeq.current) return
      if (e.name === 'AbortError' || controller.signal.aborted) {
        setBellError('This selection is taking unusually long. Try again in a minute, or narrow it to fewer countries or topics.')
        return
      }
      if (!quiet) setBellError(e.message)
    } finally {
      clearTimeout(timeout)
      clearTimeout(slowTimer)
      if (seq === fetchSeq.current) { setLoading(false); setSlow(false) }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [restored, countries.join(','), taxCodes.join(','), keyword, window_, dateFrom, dateTo])

  useEffect(() => {
    const t = setTimeout(fetchBell, PICK_DEBOUNCE_MS)
    return () => clearTimeout(t)
  }, [fetchBell])
  useEffect(() => () => inFlight.current?.abort(), [])

  // While a story's AI summary is still generating (summary_pending), refresh quietly a few times.
  useEffect(() => {
    if (!bell?.summary_pending) return undefined
    let tries = 0
    const id = setInterval(() => {
      tries += 1
      fetchBell({ quiet: true })
      if (tries >= 5) clearInterval(id)
    }, 4000)
    return () => clearInterval(id)
  }, [bell?.summary_pending, fetchBell])

  const vote = useCallback(async (story, value, { reasons = [], comment = null } = {}) => {
    setVotes(prev => ({ ...prev, [story.story_id]: value }))
    try {
      await authFetch('/api/news/bell_feedback', {
        method: 'POST',
        body: JSON.stringify({
          story_id: story.story_id, vote: value, reasons, comment, title: story.title,
          ...filterParams,
        }),
      })
    } catch {
      setVotes(prev => ({ ...prev, [story.story_id]: 0 }))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [countries.join(','), taxCodes.join(','), keyword, window_, dateFrom, dateTo])

  const clear = useCallback(() => {
    setCountries([]); setTaxCodes([]); setKeyword(''); setKeywordDraft(''); setDateFrom(null); setDateTo(null)
    setWindow(meta?.bell?.window || meta?.windows?.[0]?.key || '3d')
  }, [meta])

  return {
    meta, metaError, bell, bellError, loading, slow, votes, vote, retry: fetchBell,
    countries, setCountries, taxCodes, setTaxCodes, keyword, keywordDraft, setKeywordDraft, applyKeyword,
    window: window_, setWindow, dateFrom, setDateFrom, dateTo, setDateTo, clear, hasSelection,
  }
}
