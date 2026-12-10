import styles from './S2Grid.module.css'

/** Top-bar bell: today's unread alert count; pressing it opens the alert popup (top right). */
export default function AlertBell({ count, onClick, open }) {
  const n = count ?? 0
  const label = count == null ? 'Alerts' : `Alerts: ${n} unread today`
  return (
    <button
      type="button"
      className={`${styles.topBell} ${n > 0 ? styles.topBellOn : ''}`}
      onClick={onClick}
      title={`${label}. Press to see them.`}
      aria-label={label}
      aria-expanded={open}
      data-testid="alert-bell"
    >
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
        <path d="M13.73 21a2 2 0 0 1-3.46 0" />
      </svg>
      {n > 0 && <span className={styles.topBellBadge}>{n > 99 ? '99+' : n}</span>}
    </button>
  )
}
