import { useState } from 'react'
// Two self-contained folders, one per source, so each is easy to work on in isolation (no file
// here imports across the News/Social boundary -- even the one CSS module Social used to share
// with News now has its own copy, Social/SocialReportGenerator.module.css).
import ReportGenerator from './News/ReportGenerator'
// DAILY DIGEST DISABLED (2026-10-18): the tab, its page and the digest scheduler are switched off; only the Report
// Generator and Alert Sessions are live. To bring it back, uncomment this import and the 'digest' tab below, and
// the five marked lines in backend/summarizer_backend/main.py, and remove `_digest_disabled` in backend/summarizer_backend/routers/digest.py.
// import DailyDigest from './News/DailyDigest'
import AlertSessions from './News/AlertSessions'
import SocialReportGenerator from './Social/SocialReportGenerator'
// DAILY DIGEST DISABLED: import SocialDailyDigest from './Social/SocialDailyDigest'
import SocialAlertSessions from './Social/SocialAlertSessions'
import SourceSwitch from './SourceSwitch'
import styles from './Summarizer.module.css'

// Two independent tab sets sharing one page: News (summarizer_backend, GDELT -- Daily Digest
// disabled, see above) and Social (social_summarizer_backend, scraped social media posts --
// ported from the standalone "Social Media Insights" app, all three tabs live). SourceSwitch
// in the tab bar picks which set is shown; switching source resets to the 'report' tab if the
// previously-active tab id doesn't exist in the new set (news has no 'digest' tab).
const TAB_SETS = {
  news: [
    { id: 'report', label: 'Report Generator', Component: ReportGenerator },
    // { id: 'digest', label: 'Daily Digest', Component: DailyDigest },   // DAILY DIGEST DISABLED (2026-10-18)
    { id: 'alerts', label: 'Alert Sessions', Component: AlertSessions },
  ],
  social: [
    { id: 'report', label: 'Report Generator', Component: SocialReportGenerator },
    // { id: 'digest', label: 'Daily Digest', Component: SocialDailyDigest },  // DAILY DIGEST DISABLED
    { id: 'alerts', label: 'Alert Sessions', Component: SocialAlertSessions },
  ],
}

/**
 * Report Generator + Alert Sessions (+ Daily Digest on the Social side only -- see TAB_SETS
 * above), folded in from Summarizer-Dashboard-main and, for the Social source, from the
 * standalone "Social Media Insights" app (C:\Fotress_merge\social-media-integration).
 *
 * Composes its own layout rather than AppShell -- same reasoning as S2Grid,
 * AdsBData and Feedback. This page previously used the platform's LeftSubMenu
 * to switch between the two views (AppShell's TopBar/LeftSubMenu/RightMenu/
 * bottom panels all wrapped around it), which put it looking and behaving
 * unlike the standalone app it was folded in from. Restored to the original:
 * its own top tab bar (App.jsx there), full-bleed, nothing else -- the
 * platform's SideNavBar (rendered by AppLayout in router.jsx, outside every
 * page) is still there for cross-page navigation regardless.
 *
 * modules.js keeps a `subMenu: [{id:'report',...},{id:'digest',...}]` entry
 * for this module. That is no longer live navigation -- TAB_SETS above owns
 * switching now -- it is left as the descriptive metadata RightMenu's "All
 * Modules" list reads, the same way S2Grid's subMenu entry works.
 */
export default function Summarizer() {
  const [source, setSource] = useState('news')
  const [activeTab, setActiveTab] = useState('report')
  const tabs = TAB_SETS[source]

  const handleSourceChange = (next) => {
    if (next === source) return
    setSource(next)
    if (!TAB_SETS[next].some(t => t.id === activeTab)) setActiveTab('report')
  }

  return (
    <div className={styles.shell}>
      <nav className={styles.tabBar}>
        <div className={styles.tabGroup}>
          {tabs.map(tab => (
            <button
              key={tab.id}
              type="button"
              className={`${styles.tabBtn} ${activeTab === tab.id ? styles.tabBtnActive : ''}`}
              onClick={() => setActiveTab(tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </div>
        <SourceSwitch value={source} onChange={handleSourceChange} />
      </nav>
      <div className={styles.tabContent}>
        {/* Keyed by source too: switching source unmounts the other source's tabs entirely
            (their pollers/timers stop), while tabs *within* one source keep the existing
            stay-mounted/`hidden` behaviour so in-progress state survives a tab switch. */}
        {tabs.map(({ id, Component }) => (
          <div key={`${source}-${id}`} className={styles.tabPane} hidden={activeTab !== id} aria-hidden={activeTab !== id}>
            <Component />
          </div>
        ))}
      </div>
    </div>
  )
}
