import { Routes, Route, useParams } from 'react-router-dom'
import { Navigate } from './nav'
import { useEffect, useState } from 'react'
import { Sidebar } from './components/Sidebar'
import Dashboard from './pages/Dashboard'
import SourceOverview from './pages/SourceOverview'
import Pipelines from './pages/Pipelines'
import PipelineDetail from './pages/PipelineDetail'
import Logs from './pages/Logs'
import Statistics from './pages/Statistics'
import GdeltContent from './pages/GdeltContent'
import SatpContent from './pages/SatpContent'
import SourceWorkspace from './pages/workspace/SourceWorkspace'
import { WorkspaceToday, WorkspaceRuns, WorkspaceRunDetail } from './pages/workspace/WorkspaceTabs'
import { WorkspacePipelines, WorkspacePipelineDetail, WorkspaceTrends } from './pages/workspace/WorkspaceTabs2'
import TrustedWorkspace from './pages/trusted/TrustedWorkspace'
import TodayTab from './pages/trusted/TodayTab'
import RunsTab from './pages/trusted/RunsTab'
import RunDetailTab from './pages/trusted/RunDetailTab'
import ContentTab from './pages/trusted/ContentTab'
import SourcesTab from './pages/trusted/SourcesTab'
import { api } from './api'

/** News Monitoring (the classic monitoring-ui screens). Mounted by ../NewsMonitor.jsx under /monitoring/news/*; every path below is
 * rebased onto that mount point by ./nav.jsx, so the route definitions and links keep their original shape. */
export default function App() {
  const [sourceStatuses, setSourceStatuses] = useState({})

  useEffect(() => {
    let cancelled = false
    async function load() {
      try {
        const d = await api.dashboard()
        if (cancelled) return
        const map = {}
        d.sources.forEach((s) => {
          const key = s.key === 'website_scraper' ? 'website-scraper' : s.key
          map[key] = s.status
        })
        setSourceStatuses(map)
      } catch (e) {
        // sidebar status is best-effort; ignore failures here
      }
    }
    load()
    const interval = setInterval(load, 30000)
    return () => { cancelled = true; clearInterval(interval) }
  }, [])

  const overallHealthy = Object.values(sourceStatuses).every(
    (s) => s === 'HEALTHY' || s === 'HEALTHY_PARTIAL' || s === 'RUNNING' || s === 'NOT_INTEGRATED'
  )

  return (
    <div className="flex h-full min-h-0">
      <Sidebar sourceStatuses={sourceStatuses} overallHealthy={overallHealthy} />
      <div className="flex-1 flex flex-col min-w-0 min-h-0">
        <div className="flex-1 min-h-0 overflow-y-auto">
        <main className="px-6 py-6 w-full">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/acled" element={<Navigate to="/" replace />} />
            <Route path="/website-scraper" element={<TrustedWorkspace />}>
              <Route index element={<Navigate to="/website-scraper/today" replace />} />
              <Route path="today" element={<TodayTab />} />
              <Route path="runs" element={<RunsTab />} />
              <Route path="runs/:runId" element={<RunDetailTab />} />
              <Route path="content" element={<ContentTab />} />
              <Route path="sources" element={<SourcesTab />} />
              {/* the old Trusted Source pages now live in the tabs above */}
              <Route path="manage" element={<Navigate to="/website-scraper/sources" replace />} />
              <Route path="pipelines" element={<Navigate to="/website-scraper/runs" replace />} />
              <Route path="pipelines/trusted_scraping" element={<Navigate to="/website-scraper/today" replace />} />
              <Route path="pipelines/trusted_articles" element={<Navigate to="/website-scraper/today" replace />} />
              <Route path="pipelines/*" element={<Navigate to="/website-scraper/runs" replace />} />
              <Route path="logs" element={<Navigate to="/website-scraper/runs" replace />} />
              <Route path="statistics" element={<Navigate to="/website-scraper/today" replace />} />
            </Route>
            {['gdelt', 'satp'].map((key) => (
              <Route key={key} path={`/${key}`} element={<SourceWorkspace sourceKey={key} />}>
                <Route index element={<Navigate to={`/${key}/today`} replace />} />
                <Route path="today" element={<WorkspaceToday />} />
                <Route path="runs" element={<WorkspaceRuns />} />
                <Route path="runs/:runId" element={<WorkspaceRunDetail />} />
                <Route path="content" element={key === 'gdelt' ? <GdeltContent /> : <SatpContent />} />
                <Route path="pipelines" element={<WorkspacePipelines />} />
                <Route path="pipelines/trusted_scraping" element={<Navigate to="/website-scraper/today" replace />} />
                <Route path="pipelines/:pipelineKey" element={<WorkspacePipelineDetail />} />
                <Route path="statistics" element={<WorkspaceTrends />} />
                <Route path="logs" element={<Navigate to={`/${key}/today`} replace />} />
              </Route>
            ))}
            <Route path="/:sourceKey" element={<SourceOverviewWrapper />} />
            <Route path="/:sourceKey/pipelines" element={<Pipelines />} />
            <Route path="/:sourceKey/pipelines/:pipelineKey" element={<PipelineDetail />} />
            <Route path="/:sourceKey/logs" element={<Logs />} />
            <Route path="/:sourceKey/statistics" element={<Statistics />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
        </div>
      </div>
    </div>
  )
}

function SourceOverviewWrapper() {
  const { sourceKey } = useParams()
  return <SourceOverview key={sourceKey} />
}
