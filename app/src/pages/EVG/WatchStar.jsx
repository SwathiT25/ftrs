import styles from './EvgPage.module.css'
import { useWatch } from './watchContext'

/** The pin on an event: ★ = on my watchlist (kept in this browser), ☆ = not. `n` is the event's article count now (for "+N new since you looked"). */
export default function WatchStar({ id, n }) {
  const { isWatched, toggle } = useWatch()
  const on = isWatched(id)
  return (
    <button type="button" className={`${styles.star} ${on ? styles.starOn : ''}`} aria-pressed={on} data-testid="evg-watch-star"
      title={on ? 'On your watchlist: click to remove' : 'Pin to your watchlist (kept in this browser)'}
      onClick={(e) => { e.stopPropagation(); toggle(id, n) }}>{on ? '★' : '☆'}</button>
  )
}
