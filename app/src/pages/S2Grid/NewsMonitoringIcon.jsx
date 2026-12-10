import { useNavigate } from 'react-router-dom'
import styles from './S2Grid.module.css'

/** Top-bar icon, next to Trending News: opens News Monitoring (pipeline health of SATP / GDELT / Trusted Source). */
export default function NewsMonitoringIcon() {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      className={styles.topBell}
      onClick={() => navigate('/monitoring/news')}
      title="News monitoring"
      aria-label="News monitoring"
      data-testid="news-monitoring-icon"
    >
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <path d="M22 12h-4l-3 9L9 3l-3 9H2" />
      </svg>
    </button>
  )
}
