import { lazy, Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import TopBar from '../../layout/TopBar'
import { MODULES } from '../../data/modules'
import styles from './Monitoring.module.css'

const NewsMonitor = lazy(() => import('./News/NewsMonitor'))

// Same module entry as Social Monitoring (key 'social-monitor', the "MON" badge): News Monitoring is not a rail module of its own, it is opened
// from the Instability Analysis top bar (src/pages/S2Grid/NewsMonitoringIcon.jsx), so it has no allowed_modules key to orphan or add.
const MODULE = MODULES.find(m => m.key === 'social-monitor')

/**
 * News Monitoring: pipeline health of SATP / GDELT / Trusted Source (src/pages/Monitoring/News), at /monitoring/news/*.
 * Social Monitoring is its own rail entry again (/social-monitor); /monitoring/social redirects there.
 */
export default function Monitoring() {
  return (
    <div className="shell">
      <TopBar pageTitle="News Monitoring" module={MODULE} />
      <div className={styles.body}>
        <Routes>
          <Route index element={<Navigate to="news" replace />} />
          <Route
            path="news/*"
            element={(
              <div className={styles.pane}>
                <Suspense fallback={<div className={styles.loading} role="status">Loading News Monitoring…</div>}>
                  <NewsMonitor />
                </Suspense>
              </div>
            )}
          />
          <Route path="social" element={<Navigate to="/social-monitor" replace />} />
          <Route path="*" element={<Navigate to="/monitoring/news" replace />} />
        </Routes>
      </div>
    </div>
  )
}
