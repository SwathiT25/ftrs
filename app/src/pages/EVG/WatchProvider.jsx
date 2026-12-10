import { useCallback, useMemo, useState } from 'react'
import { useAuth } from '../../auth/AuthContext'
import { WatchContext } from './watchContext'
import { isWatched, loadWatch, markSeen, removeWatch, saveWatch, toggleWatch } from './lib/watchlist'

const store = () => { try { return window.localStorage } catch { return null } }

/** Keeps the watchlist of the signed-in account in this browser's localStorage (a different account sees its own list). */
export function WatchProvider({ children }) {
  const { user } = useAuth()
  const account = String(user?.id ?? 'anonymous')
  const [state, setState] = useState(() => ({ account, watch: loadWatch(store(), account) }))
  const watch = state.account === account ? state.watch : loadWatch(store(), account)
  if (state.account !== account) setState({ account, watch })
  const commit = useCallback((fn) => setState(prev => {
    const next = fn(prev.account === account ? prev.watch : loadWatch(store(), account))
    saveWatch(store(), account, next)
    return { account, watch: next }
  }), [account])
  const value = useMemo(() => ({
    watch,
    isWatched: (id) => isWatched(watch, id),
    // pinning also records how many articles the event has now, so "+N new since you looked" counts from this moment
    toggle: (id, nArticles) => commit(w => { const t = toggleWatch(w, id); return t.ids.includes(id) && nArticles != null ? markSeen(t, id, nArticles) : t }),
    remove: (id) => commit(w => removeWatch(w, id)),
    markSeen: (id, nArticles) => commit(w => markSeen(w, id, nArticles)),
  }), [watch, commit])
  return <WatchContext.Provider value={value}>{children}</WatchContext.Provider>
}
