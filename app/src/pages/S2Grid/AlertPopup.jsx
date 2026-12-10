import { useEffect } from 'react'
import AlertIcon from './AlertIcon'
import styles from './S2Grid.module.css'

/** Top-right notice of new alerts: at sign-in, and when new ones arrive while signed in. */
export default function AlertPopup({ popup, onDismiss, onView }) {
  const autoHideMs = popup?.autoHideMs || 0
  useEffect(() => {
    if (!popup || !autoHideMs) return undefined
    const t = window.setTimeout(onDismiss, autoHideMs)
    return () => window.clearTimeout(t)
  }, [popup, autoHideMs, onDismiss])
  if (!popup) return null
  return (
    <div className={styles.alertPopup} data-tone={popup.tone} role="status" aria-live="polite" data-testid="alert-popup">
      <div className={styles.alertPopupHead}>
        <span className={styles.alertPopupIcon}><AlertIcon size={14} /></span>
        <div className={styles.alertPopupTitles}>
          <strong>{popup.title}</strong>
          <span>{popup.subtitle}</span>
        </div>
        <button type="button" className={styles.alertPopupClose} onClick={onDismiss} aria-label="Dismiss alert notice">×</button>
      </div>
      {popup.items.length > 0 && (
        <ul className={styles.alertPopupList}>
          {popup.items.map(it => (
            <li key={it.id}>
              <span className={styles.alertPopupRule}>{it.title}</span>
              {it.line && <span className={styles.alertPopupLine}>{it.line}</span>}
            </li>
          ))}
          {popup.more > 0 && <li className={styles.alertPopupMore}>+ {popup.more} more</li>}
        </ul>
      )}
      {popup.canView && (
        <button type="button" className={styles.alertPopupView} onClick={onView}>View alerts</button>
      )}
    </div>
  )
}
