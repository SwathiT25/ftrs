import { useState } from 'react'
import TopBar from './TopBar'
import LeftSubMenu from './LeftSubMenu'
import RightMenu from './RightMenu'
import ChatbotPanel from './ChatbotPanel'
import NewsMediaNotifications from './NewsMediaNotifications'
import SystemAlerts from './SystemAlerts'
import { MODULES } from '../data/modules'

/**
 * `children` may be a render function instead of an element. Static pages show
 * only their overview; unavailable subfeatures are disabled. A page whose sub-menu
 * genuinely switches views (Summarizer's Report Generator / Daily Digest tabs)
 * passes a function and receives the active id, so the existing LeftSubMenu
 * drives it rather than the page growing a second tab bar of its own.
 */
export default function AppShell({ moduleId, pageTitle, children }) {
  const module = MODULES.find(m => m.id === moduleId)
  const [activeSubMenu, setActiveSubMenu] = useState(module?.subMenu?.[0]?.id || null)
  const hasSelectableViews = typeof children === 'function'
  const content = hasSelectableViews ? children(activeSubMenu) : children
  const menuItems = (module?.subMenu || []).map((item, index) => ({
    ...item,
    disabled: Boolean(item.disabled) || (!hasSelectableViews && index > 0),
  }))

  return (
    <div className="shell">
      {/* `pageTitle` is for pages that are not modules -- Feedback is a section
          about the platform itself, so it has no entry in modules.js and would
          otherwise fall back to the generic "Dashboard". */}
      <TopBar pageTitle={pageTitle || module?.name || 'Dashboard'} moduleId={moduleId} module={module} />
      <div className="shell-body">
        <LeftSubMenu
          items={menuItems}
          activeId={hasSelectableViews ? activeSubMenu : menuItems[0]?.id}
          onSelect={hasSelectableViews ? setActiveSubMenu : undefined}
          module={module}
        />
        <ChatbotPanel module={module}>{content}</ChatbotPanel>
        <RightMenu currentModuleId={moduleId} />
      </div>
      <div className="shell-bottom">
        <NewsMediaNotifications />
        <SystemAlerts />
      </div>
      {/* FloatingChatBox used to be rendered here. It moved up to AppLayout in
          router.jsx so the bubble is on every protected page, including the
          ones that compose their own layout instead of using this shell
          (S2Grid, Home). */}
    </div>
  )
}
