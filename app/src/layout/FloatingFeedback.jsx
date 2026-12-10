import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import FeedbackForm from '../pages/Feedback/FeedbackForm'
import useDraggableBubble from './useDraggableBubble'
import styles from './FloatingFeedback.module.css'

/** Tab shell for the floating Customer Support panel. Only Feedback is shown. */
const TABS = [
  // Hidden until these sections are ready. Set hidden to false to show the tab again.
  { id: 'helpdesk', label: 'Helpdesk', enabled: false, hidden: true },
  { id: 'module-support', label: 'Module support', enabled: false, hidden: true },
  { id: 'feedback', label: 'Feedback', enabled: true },
]
const VISIBLE_TABS = TABS.filter((item) => !item.hidden)
const SHOW_CHROME = VISIBLE_TABS.length > 1
// Bottom-right, stacked just above the slot the dashboard's chat bubble uses (56px + 20px margin), so the two
// never overlap and the launcher is in the same place on every page. It sat bottom-left beside the nav rail,
// over the start of every page's content (worst at phone width).
const LAUNCHER_SIZE = 44
const LAUNCHER_ABOVE_CHAT = 56 + 14

const DEFAULT_TAB = 'feedback'
const PANEL_WIDTH = 920

/**
 * Global Customer Support shortcut: FAB on every signed-in page opens the
 * feedback form. Helpdesk and Module support stay in TABS but hidden, and the
 * title bar and tab strip stay hidden while only one tab is visible.
 */
export default function FloatingFeedback() {
  const [open, setOpen] = useState(false)
  const [tab, setTab] = useState(DEFAULT_TAB)
  const [maximized, setMaximized] = useState(false)
  const [panelPos, setPanelPos] = useState({ x: null, y: 64 })
  const [panelDragging, setPanelDragging] = useState(false)
  const dragRef = useRef(null)
  const panelRef = useRef(null)

  const openPanel = useCallback(() => {
    setOpen(true)
    setTab(DEFAULT_TAB)
    setMaximized(false)
  }, [])

  const closePanel = useCallback(() => {
    setOpen(false)
    setMaximized(false)
  }, [])

  const bubble = useDraggableBubble(openPanel, {
    storageKey: 'fortress_feedback_bubble_pos_br',   // new key: positions saved at the old left spot are not reused
    size: LAUNCHER_SIZE,
    offsetRight: (56 - LAUNCHER_SIZE) / 2,              // centred over the chat bubble's slot
    offsetBottom: LAUNCHER_ABOVE_CHAT,
  })

  useEffect(() => {
    if (!open) return undefined
    const width = Math.min(PANEL_WIDTH, window.innerWidth - 32)
    setPanelPos({
      x: Math.max(16, Math.round((window.innerWidth - width) / 2)),
      y: 64,
    })
    const onKey = (event) => {
      if (event.key === 'Escape') closePanel()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, closePanel])

  const onPanelDragStart = (event) => {
    if (maximized || event.button !== 0) return
    if (event.target.closest('button, input, select, textarea, a, label')) return
    event.preventDefault()
    const rect = panelRef.current?.getBoundingClientRect()
    const startX = event.clientX
    const startY = event.clientY
    const origin = {
      x: rect ? rect.left : (panelPos.x == null ? 16 : panelPos.x),
      y: rect ? rect.top : (panelPos.y == null ? 64 : panelPos.y),
    }
    const width = rect?.width || 320
    dragRef.current = { startX, startY, origin }
    setPanelDragging(true)
    const onMove = (moveEvent) => {
      const drag = dragRef.current
      if (!drag) return
      const nextX = drag.origin.x + (moveEvent.clientX - drag.startX)
      const nextY = drag.origin.y + (moveEvent.clientY - drag.startY)
      // Keep a slice of the drag bar on screen so the panel can travel the
      // viewport and still be grabbed back.
      const minX = Math.min(8, 96 - width)
      const maxX = Math.max(8, window.innerWidth - 96)
      const maxY = Math.max(8, window.innerHeight - 48)
      setPanelPos({
        x: Math.min(Math.max(minX, nextX), maxX),
        y: Math.min(Math.max(8, nextY), maxY),
      })
    }
    const onUp = () => {
      dragRef.current = null
      setPanelDragging(false)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  const panelStyle = maximized
    ? undefined
    : {
        left: panelPos.x == null ? '50%' : `${panelPos.x}px`,
        top: `${panelPos.y == null ? 64 : panelPos.y}px`,
        transform: panelPos.x == null ? 'translateX(-50%)' : 'none',
      }

  const windowButtons = (
    <>
      <button
        type="button"
        className={styles.iconBtn}
        onClick={() => setMaximized((value) => !value)}
        aria-label={maximized ? 'Restore panel size' : 'Maximize panel'}
        title={maximized ? 'Restore' : 'Maximize'}
      >
        {maximized ? (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <path d="M8 3v3H5M16 3v3h3M8 21v-3H5M16 21v-3h3" />
          </svg>
        ) : (
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" />
          </svg>
        )}
      </button>
      <button
        type="button"
        className={styles.iconBtn}
        onClick={closePanel}
        aria-label="Close Customer Support"
        title="Close"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <path d="M18 6 6 18M6 6l12 12" />
        </svg>
      </button>
    </>
  )

  return createPortal(
    <>
      {!open ? (
        <button
          type="button"
          data-feedback-launcher="true"
          className={`${styles.launcher}${bubble.dragging ? ` ${styles.dragging}` : ''}`}
          style={bubble.pos ? { left: bubble.pos.left, top: bubble.pos.top, right: 'auto', bottom: 'auto' } : undefined}
          onPointerDown={bubble.onPointerDown}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault()
              openPanel()
            }
          }}
          aria-label="Open Customer Support (drag to move)"
          title="Customer Support — drag to move"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M12 20h9" />
            <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
          </svg>
        </button>
      ) : null}

      {open ? (
        <div
          ref={panelRef}
          className={`${styles.panel}${maximized ? ` ${styles.panelMax}` : ''}${panelDragging ? ` ${styles.panelDragging}` : ''}`}
          role="dialog"
          aria-modal="false"
          aria-label="Feedback"
          style={panelStyle}
        >
          {SHOW_CHROME ? (
            <div className={styles.panelHead} onPointerDown={onPanelDragStart}>
              <div>
                <div className={styles.brand}>FORTRESS</div>
                <h2 id="floating-support-title">Customer Support</h2>
                <p>Drag this bar to move the panel.</p>
              </div>
              <div className={styles.headActions}>
                {windowButtons}
              </div>
            </div>
          ) : (
            <div
              className={`${styles.dragBar}${maximized ? ` ${styles.dragBarLocked}` : ''}`}
              onPointerDown={onPanelDragStart}
            >
              <button
                type="button"
                className={styles.iconBtn}
                onClick={() => setMaximized((value) => !value)}
                aria-label={maximized ? 'Restore panel size' : 'Maximize panel'}
                title={maximized ? 'Restore' : 'Maximize'}
              >
                {maximized ? (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                    <path d="M8 3v3H5M16 3v3h3M8 21v-3H5M16 21v-3h3" />
                  </svg>
                ) : (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                    <path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" />
                  </svg>
                )}
              </button>
              <span className={styles.dragHint} aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="currentColor">
                  <circle cx="9" cy="6" r="1.4" />
                  <circle cx="15" cy="6" r="1.4" />
                  <circle cx="9" cy="12" r="1.4" />
                  <circle cx="15" cy="12" r="1.4" />
                  <circle cx="9" cy="18" r="1.4" />
                  <circle cx="15" cy="18" r="1.4" />
                </svg>
              </span>
              <button
                type="button"
                className={styles.iconBtn}
                onClick={closePanel}
                aria-label="Close Customer Support"
                title="Close"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                  <path d="M18 6 6 18M6 6l12 12" />
                </svg>
              </button>
            </div>
          )}

          {SHOW_CHROME ? (
            <div className={styles.tabs} role="tablist" aria-label="Customer Support sections">
              {VISIBLE_TABS.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  id={`support-tab-${item.id}`}
                  aria-selected={tab === item.id}
                  aria-controls={`support-panel-${item.id}`}
                  className={`${styles.tab}${tab === item.id ? ` ${styles.tabActive}` : ''}${!item.enabled ? ` ${styles.tabSoon}` : ''}`}
                  onClick={() => setTab(item.id)}
                >
                  {item.label}
                  {!item.enabled ? <span className={styles.soon}>Soon</span> : null}
                </button>
              ))}
            </div>
          ) : null}

          <div
            className={styles.panelBody}
            role="tabpanel"
            id={`support-panel-${tab}`}
            aria-label={SHOW_CHROME ? undefined : 'Feedback'}
            aria-labelledby={SHOW_CHROME ? `support-tab-${tab}` : undefined}
          >
            {tab === 'feedback' ? (
              <FeedbackForm embedded onSubmitted={closePanel} />
            ) : (
              <div className={styles.placeholder}>
                <p>{TABS.find((item) => item.id === tab)?.label || 'This section'} is coming soon.</p>
                <p className={styles.placeholderHint}>Use the Feedback tab for now.</p>
              </div>
            )}
          </div>
        </div>
      ) : null}
    </>,
    document.body,
  )
}
