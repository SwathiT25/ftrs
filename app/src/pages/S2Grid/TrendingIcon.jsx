import { useNavigate } from 'react-router-dom'
import styles from './S2Grid.module.css'

/** Top-bar icon, next to the alert bell: opens the Trending News dashboard. */
export default function TrendingIcon() {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      className={styles.topBell}
      onClick={() => navigate('/trending-news')}
      title="Trending news"
      aria-label="Trending news"
      data-testid="trending-news-icon"
    >
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <rect x="0.5" y="17" width="5.5" height="7" rx="1.3" />
        <rect x="9" y="12" width="5.5" height="12" rx="1.3" />
        <rect x="17.5" y="7" width="5.5" height="17" rx="1.3" />
        <path d="M1 12.5C6 9 11 5.5 15.5 2" />
        <path d="M11 2.5L15.5 2L15 6.3" />
      </svg>
    </button>
  )
}
