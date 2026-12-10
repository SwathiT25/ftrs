import TopBar from '../../layout/TopBar'
import { MODULES } from '../../data/modules'
import { SOCIAL_APP_PATH } from './endpoints'
import useSocialAppSession from './useSocialAppSession'
import styles from './SocialMonitor.module.css'

const MODULE = MODULES.find(m => m.key === 'social-monitor')

/**
 * The standalone Social Media Monitoring app, embedded whole under /social-app/ with the platform's own sign-in (see
 * useSocialAppSession). The embedded app is built in Fortress mode (vendor/social-monitoring-frontend/.env.fortress) so it uses this
 * platform's palette, typography and sidebar style, and follows the TopBar's theme toggle instead of having its own.
 *
 * This is the body only (the iframe plus its signing-in / could-not-open notices); the default export below wraps it in the TopBar
 * and is what /social-monitor renders.
 */
export function SocialMonitorView() {
  const { status, detail, retry } = useSocialAppSession()

  return (
    <>
      {status === 'ready' && (
        <iframe
          src={SOCIAL_APP_PATH}
          className={styles.frame}
          title="Social Media"
        />
      )}

      {status === 'signing-in' && (
        <div className={styles.notice}>
          <span className="pulse-dot" />
          <p>Signing in to Social Media…</p>
        </div>
      )}

      {status === 'down' && (
        <div className={styles.notice}>
          <h2>Could not open Social Media</h2>
          <p className={styles.detail}>{detail}</p>
          <p>
            Social Media uses your platform sign-in. If this says access has not been
            approved, ask an administrator to enable the Social Media module for your account.
          </p>
          <button type="button" className={styles.retry} onClick={retry}>
            Try again
          </button>
        </div>
      )}
    </>
  )
}

/** The page at /social-monitor: TopBar plus the view. */
export default function SocialMonitor() {
  return (
    <div className="shell">
      <TopBar pageTitle={MODULE?.name || 'Social Media'} />
      <div className={styles.body}>
        <SocialMonitorView />
      </div>
    </div>
  )
}
