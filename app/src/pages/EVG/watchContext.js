import { createContext, useContext } from 'react'
import { emptyWatch } from './lib/watchlist'

/** The viewer's watchlist (pinned events), shared by everything on the page: the stars, the board, the tracker. See WatchProvider. */
export const WatchContext = createContext({ watch: emptyWatch(), isWatched: () => false, toggle: () => {}, remove: () => {}, markSeen: () => {} })
export const useWatch = () => useContext(WatchContext)
