import { useState } from 'react'
import { createPortal } from 'react-dom'
import { useAuth } from '../../auth/AuthContext'
import AnalystSurvey from './AnalystSurvey'
import CustomerReview from './CustomerReview'
import EmailManagement from './EmailManagement'
import FeedbackForm from './FeedbackForm'
import FeedbackAuditLog from './FeedbackAuditLog'
import FeedbackReports from './FeedbackReports'
import HelpGuide from './HelpGuide'
import ManageFeedback from './ManageFeedback'
import MeetingNotes from './MeetingNotes'
import Modules from './Modules'
import RtmManagement from './RtmManagement'
import Statuses from './Statuses'
import SurveyQuestions from './SurveyQuestions'
import styles from './Feedback.module.css'

function Icon({ children }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {children}
    </svg>
  )
}

const USER_TABS = [
  {
    id: 'form',
    label: 'Feedback Form',
    Component: FeedbackForm,
    icon: (
      <Icon>
        <path d="M12 20h9" />
        <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
      </Icon>
    ),
  },
  {
    id: 'mine',
    label: 'Feedback List',
    Component: CustomerReview,
    icon: (
      <Icon>
        <line x1="8" y1="6" x2="21" y2="6" />
        <line x1="8" y1="12" x2="21" y2="12" />
        <line x1="8" y1="18" x2="21" y2="18" />
        <line x1="3" y1="6" x2="3.01" y2="6" />
        <line x1="3" y1="12" x2="3.01" y2="12" />
        <line x1="3" y1="18" x2="3.01" y2="18" />
      </Icon>
    ),
  },
  {
    id: 'review',
    label: 'Feedback List-SPOC',
    Component: CustomerReview,
    icon: (
      <Icon>
        <line x1="8" y1="6" x2="21" y2="6" />
        <line x1="8" y1="12" x2="21" y2="12" />
        <line x1="8" y1="18" x2="21" y2="18" />
        <line x1="3" y1="6" x2="3.01" y2="6" />
        <line x1="3" y1="12" x2="3.01" y2="12" />
        <line x1="3" y1="18" x2="3.01" y2="18" />
      </Icon>
    ),
  },
  {
    id: 'survey',
    label: 'App Survey',
    Component: AnalystSurvey,
    icon: (
      <Icon>
        <path d="M9 11l3 3L22 4" />
        <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
      </Icon>
    ),
  },
  {
    id: 'help',
    label: 'Help',
    Component: HelpGuide,
    icon: (
      <Icon>
        <circle cx="12" cy="12" r="10" />
        <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
        <line x1="12" y1="17" x2="12.01" y2="17" />
      </Icon>
    ),
  },
]

const ADMIN_TABS = [
  {
    id: 'manage',
    label: 'Manage Feedback',
    Component: ManageFeedback,
    icon: (
      <Icon>
        <circle cx="12" cy="12" r="3" />
        <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
      </Icon>
    ),
  },
  {
    id: 'meeting-notes',
    label: 'Meeting Notes',
    Component: MeetingNotes,
    icon: (
      <Icon>
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14 2 14 8 20 8" />
        <line x1="16" y1="13" x2="8" y2="13" />
        <line x1="16" y1="17" x2="8" y2="17" />
        <line x1="10" y1="9" x2="8" y2="9" />
      </Icon>
    ),
  },
  {
    id: 'reports',
    label: 'Feedback Reports',
    Component: FeedbackReports,
    icon: (
      <Icon>
        <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
      </Icon>
    ),
  },
  {
    id: 'survey-questions',
    label: 'Survey Questions',
    Component: SurveyQuestions,
    icon: (
      <Icon>
        <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" />
        <rect x="8" y="2" width="8" height="4" rx="1" />
        <line x1="9" y1="12" x2="15" y2="12" />
        <line x1="9" y1="16" x2="15" y2="16" />
      </Icon>
    ),
  },
  {
    id: 'modules',
    label: 'Modules',
    Component: Modules,
    icon: (
      <Icon>
        <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
      </Icon>
    ),
  },
  {
    id: 'statuses',
    label: 'Statuses',
    Component: Statuses,
    icon: (
      <Icon>
        <circle cx="12" cy="12" r="10" />
        <path d="M12 6v6l4 2" />
      </Icon>
    ),
  },
  {
    id: 'email-management',
    label: 'Email Management',
    Component: EmailManagement,
    icon: (
      <Icon>
        <rect x="3" y="5" width="18" height="14" rx="2" />
        <path d="m3 7 9 6 9-6" />
      </Icon>
    ),
  },
  {
    id: 'audit-log',
    label: 'Audit Log',
    Component: FeedbackAuditLog,
    icon: (
      <Icon>
        <path d="M9 11l3 3L22 4" />
        <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
      </Icon>
    ),
  },
  {
    id: 'rtm',
    label: 'RTM Management',
    Component: RtmManagement,
    icon: (
      <Icon>
        <rect x="3" y="3" width="7" height="7" />
        <rect x="14" y="3" width="7" height="7" />
        <rect x="3" y="14" width="7" height="7" />
        <rect x="14" y="14" width="7" height="7" />
      </Icon>
    ),
  },
]

// Usernames are stored lower-case. This one account sees every Feedback screen.
const FULL_FEEDBACK_USERNAME = 'developer_testing'

function isFullFeedbackUser(user) {
  const username = (user?.username || '').trim().toLowerCase()
  return username === FULL_FEEDBACK_USERNAME
}

/**
 * Feedback section. The icon rail is the submenu. Feedback Form is the
 * default. A user sees Feedback Form, their own Feedback List, and Help.
 * An admin sees Feedback List-SPOC instead of that personal list.
 * Only the developer_testing account sees every screen.
 */
export default function Feedback() {
  const { user, isAdmin } = useAuth()
  const fullAccess = isFullFeedbackUser(user)
  // App Survey (`id: 'survey'`) stays defined + AnalystSurvey kept, but is
  // not offered in the rail — hide only; do not delete the tab/component.
  const tabs = fullAccess
    ? [...USER_TABS.filter((tab) => tab.id !== 'mine' && tab.id !== 'survey'), ...ADMIN_TABS]
    : [
      ...USER_TABS.filter((tab) => (
        tab.id === 'form'
        || tab.id === 'help'
        || (!isAdmin && tab.id === 'mine')
        || (isAdmin && tab.id === 'review')
      )),
      // Meeting Notes is an admin capture/push workflow (not limited to developer_testing).
      ...(isAdmin ? ADMIN_TABS.filter((tab) => tab.id === 'meeting-notes') : []),
    ]
  const [activeTab, setActiveTab] = useState('form')
  const active = tabs.find((tab) => tab.id === activeTab) || tabs[0]
  const Active = active.Component

  // .hub has overflow:hidden (keeps the rail + tabContent flex row height-
  // constrained so tabContent scrolls internally instead of the whole page
  // growing). A tooltip positioned relative to .railBtn sits well outside
  // the 64px rail and was getting silently clipped there -- portaled to
  // <body> as position:fixed instead, so it renders above everything
  // regardless of any ancestor's overflow.
  const [hoveredTab, setHoveredTab] = useState(null) // { label, top, left }
  const showTooltip = (event, label) => {
    const rect = event.currentTarget.getBoundingClientRect()
    setHoveredTab({ label, top: rect.top + rect.height / 2, left: rect.right + 10 })
  }
  const hideTooltip = () => setHoveredTab(null)

  return (
    <div className={styles.hub}>
      <nav className={styles.rail} aria-label="Feedback">
        {tabs.map((tab) => (
          <button
            key={tab.id}
            type="button"
            className={`${styles.railBtn} ${active.id === tab.id ? styles.railBtnActive : ''}`}
            aria-label={tab.label}
            aria-current={active.id === tab.id ? 'page' : undefined}
            onClick={() => setActiveTab(tab.id)}
            onMouseEnter={(e) => showTooltip(e, tab.label)}
            onMouseLeave={hideTooltip}
            onFocus={(e) => showTooltip(e, tab.label)}
            onBlur={hideTooltip}
          >
            {tab.icon}
          </button>
        ))}
      </nav>

      {hoveredTab && createPortal(
        <div className={styles.tooltipPortal} style={{ top: hoveredTab.top, left: hoveredTab.left }}>
          {hoveredTab.label}
        </div>,
        document.body,
      )}
      <div className={styles.tabContent}>
        <Active
          showTracking={tabs.some((tab) => tab.id === 'review')}
          mineOnly={active.id === 'mine'}
        />
      </div>
    </div>
  )
}
