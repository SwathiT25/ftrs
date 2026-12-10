/**
 * LegacyViewBridge
 *
 * Bridges legacy store-based view changes (appStore.setActiveView) with React Router.
 * No backend or API changes.
 */
import React, { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import useAppStore from '../../store/appStore'

const LEGACY_VIEW_ROUTES = {
  'dashboard':      '/ts/dashboard',
  'new-crawl':      '/ts/sources/new-crawl',
  'results':        '/ts/sources/results',
  'history':        '/ts/sources/history',
  'schedules':      '/ts/sources/scheduler',
}

export default function LegacyViewBridge({ ownViewId, children }) {
  const navigate = useNavigate()
  const activeView = useAppStore((s) => s.activeView)
  const setActiveView = useAppStore((s) => s.setActiveView)
  const isFirstMount = useRef(true)

  // Sync store with this page's view id on mount
  useEffect(() => {
    setActiveView(ownViewId)
  }, [ownViewId, setActiveView])

  // Intercept navigation triggers from legacy views (e.g. clicking Monitor in HistoryView)
  useEffect(() => {
    if (isFirstMount.current) {
      isFirstMount.current = false
      return
    }
    if (activeView === ownViewId) return
    const target = LEGACY_VIEW_ROUTES[activeView]
    if (target) {
      navigate(target, { replace: false })
    }
  }, [activeView, ownViewId, navigate])

  return <>{children}</>
}
