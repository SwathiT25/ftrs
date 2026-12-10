import React, { useEffect } from 'react'
import { Routes, Route } from 'react-router-dom'
import useAppStore from '../store/appStore'
import LoginView from '../views/LoginView'
import SignupView from '../views/SignupView'

// Common Trusted Sources Layout
import TSLayout from './layout/TSLayout'

// Trusted Sources Pages
import DashboardPage from './pages/DashboardPage'
import OverviewPage from './pages/OverviewPage'
import PipelinesPage from './pages/PipelinesPage'
import PipelineRunDetailPage from './pages/PipelineRunDetailPage'
import SourcesPage from './pages/SourcesPage'
import KeywordsPage from './pages/KeywordsPage'
import SchedulerPage from './pages/SchedulerPage'
import StatisticsPage from './pages/StatisticsPage'
import NotificationsPage from './pages/NotificationsPage'
import LogsPage from './pages/LogsPage'

// Legacy views reused inside Trusted Sources layout
import LegacyNewCrawlPage from './pages/LegacyNewCrawlPage'
import LegacyHistoryPage from './pages/LegacyHistoryPage'
import LegacyResultsPage from './pages/LegacyResultsPage'

import '../styles/global.css'
import '../styles/components.css'
import './styles/trusted.css'

export default function TrustedSourcesApp() {
  const isAuthenticated = useAppStore((s) => s.isAuthenticated)
  const authView = useAppStore((s) => s.authView)
  const hydrateFromStorage = useAppStore((s) => s.hydrateFromStorage)

  useEffect(() => {
    hydrateFromStorage()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  if (!isAuthenticated) {
    return authView === 'signup' ? <SignupView /> : <LoginView />
  }

  return (
    <Routes>
      <Route element={<TSLayout />}>
        {/* Default route directly renders Trusted Sources DashboardPage without any redirect */}
        <Route index element={<DashboardPage />} />
        <Route path="dashboard" element={<DashboardPage />} />
        <Route path="ts" element={<DashboardPage />} />
        <Route path="ts/dashboard" element={<DashboardPage />} />

        {/* Trusted Sources */}
        <Route path="sources/overview" element={<OverviewPage />} />
        <Route path="ts/sources/overview" element={<OverviewPage />} />
        <Route path="sources/pipelines" element={<PipelinesPage />} />
        <Route path="ts/sources/pipelines" element={<PipelinesPage />} />
        <Route path="sources/pipelines/:runId" element={<PipelineRunDetailPage />} />
        <Route path="ts/sources/pipelines/:runId" element={<PipelineRunDetailPage />} />
        <Route path="sources/urls" element={<SourcesPage />} />
        <Route path="ts/sources/urls" element={<SourcesPage />} />
        <Route path="sources/keywords" element={<KeywordsPage />} />
        <Route path="ts/sources/keywords" element={<KeywordsPage />} />
        <Route path="sources/scheduler" element={<SchedulerPage />} />
        <Route path="ts/sources/scheduler" element={<SchedulerPage />} />
        <Route path="sources/statistics" element={<StatisticsPage />} />
        <Route path="ts/sources/statistics" element={<StatisticsPage />} />

        {/* New Crawl & Crawl History (reused legacy components inside Trusted Sources layout) */}
        <Route path="sources/new-crawl" element={<LegacyNewCrawlPage />} />
        <Route path="ts/sources/new-crawl" element={<LegacyNewCrawlPage />} />
        <Route path="new-crawl" element={<LegacyNewCrawlPage />} />

        <Route path="sources/history" element={<LegacyHistoryPage />} />
        <Route path="ts/sources/history" element={<LegacyHistoryPage />} />
        <Route path="history" element={<LegacyHistoryPage />} />

        {/* Supporting monitor / preview route */}
        <Route path="sources/results" element={<LegacyResultsPage />} />
        <Route path="ts/sources/results" element={<LegacyResultsPage />} />
        <Route path="results" element={<LegacyResultsPage />} />
        <Route path="preview" element={<LegacyResultsPage />} />
        <Route path="ts/preview" element={<LegacyResultsPage />} />
        <Route path="sources/preview" element={<LegacyResultsPage />} />
        <Route path="ts/sources/preview" element={<LegacyResultsPage />} />
        <Route path="pipeline" element={<PipelinesPage />} />
        <Route path="ts/pipeline" element={<PipelinesPage />} />
        <Route path="schedules" element={<SchedulerPage />} />

        {/* Direct Navigation Aliases */}
        <Route path="websites" element={<SourcesPage />} />
        <Route path="ts/websites" element={<SourcesPage />} />
        <Route path="alerts" element={<NotificationsPage />} />
        <Route path="ts/alerts" element={<NotificationsPage />} />
        <Route path="settings" element={<SchedulerPage />} />
        <Route path="ts/settings" element={<SchedulerPage />} />
        <Route path="run-history" element={<LegacyHistoryPage />} />
        <Route path="ts/run-history" element={<LegacyHistoryPage />} />

        {/* Notifications & Logs */}
        <Route path="notifications" element={<NotificationsPage />} />
        <Route path="ts/notifications" element={<NotificationsPage />} />
        <Route path="logs" element={<LogsPage />} />
        <Route path="ts/logs" element={<LogsPage />} />

        {/* Fallback to DashboardPage */}
        <Route path="*" element={<DashboardPage />} />
      </Route>
    </Routes>
  )
}
