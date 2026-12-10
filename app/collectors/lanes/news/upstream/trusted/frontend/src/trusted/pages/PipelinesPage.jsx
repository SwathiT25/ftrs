import React, { useEffect, useState } from 'react'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import SectionHeader from '../components/SectionHeader'
import RunsTable from '../components/RunsTable'
import Pagination from '../../components/ui/Pagination'

export default function PipelinesPage() {
  const [filters, setFilters] = useState({ status: '', pipeline_name: '', trigger: '', page: 1, limit: 20 })

  const runs = useApiResource(
    () => tsApi.listRuns(filters),
    [filters.status, filters.pipeline_name, filters.trigger, filters.page, filters.limit]
  )

  // Auto-refresh while any visible run is still in progress, so live
  // discovery progress (see RunsTable's "Sites" column) actually moves
  // without the user having to hit Refresh by hand.
  const hasRunningRow = (runs.data?.items || []).some((r) => r.status === 'RUNNING')
  useEffect(() => {
    if (!hasRunningRow) return
    const id = setInterval(runs.refetch, 4000)
    return () => clearInterval(id)
  }, [hasRunningRow])

  // Discover any additional pipeline names or triggers present in the returned data
  const extraPipelines = Array.from(
    new Set(
      (runs.data?.items || [])
        .map((r) => r.pipeline_name)
        .filter((p) => p && p !== 'crawl' && p !== 'verify_site')
    )
  )
  const extraTriggers = Array.from(
    new Set(
      (runs.data?.items || [])
        .map((r) => r.trigger)
        .filter((t) => t && !['manual', 'schedule', 'cli', 'retry'].includes(t))
    )
  )

  const patch = (p) => setFilters((f) => ({ ...f, ...p, page: 1 }))

  return (
    <section className="view-section active">
      <div className="content-card">
        <SectionHeader
          title="Pipeline Runs"
          subtitle="Every crawl execution -- live app and CLI verification alike."
          actions={
            <button className="btn btn-sm btn-outline" onClick={runs.refetch} disabled={runs.loading}>
              <i className={`fa-solid fa-arrows-rotate ${runs.loading ? 'fa-spin' : ''}`}></i> Refresh
            </button>
          }
        />
        <div className="card-body ts-filters-bar" style={{ paddingBottom: '0.5rem' }}>
          <div className="ts-filter-field">
            <select
              id="pipeline-filter-status"
              className="form-control select-sm ts-dropdown-select"
              value={filters.status}
              onChange={(e) => patch({ status: e.target.value })}
              title="Filter by status"
            >
              <option value="">All statuses</option>
              <option value="RUNNING">Running</option>
              <option value="SUCCESS">Success</option>
              <option value="PARTIAL_SUCCESS">Partial Success</option>
              <option value="FAILED">Failed</option>
              <option value="ABORTED">Aborted</option>
            </select>
          </div>
          <div className="ts-filter-field">
            <select
              id="pipeline-filter-pipeline"
              className="form-control select-sm ts-dropdown-select"
              value={filters.pipeline_name}
              onChange={(e) => patch({ pipeline_name: e.target.value })}
              title="Filter by pipeline"
            >
              <option value="">All pipelines</option>
              <option value="crawl">crawl</option>
              <option value="verify_site">verify_site</option>
              {extraPipelines.map((p) => (
                <option key={p} value={p}>{p}</option>
              ))}
            </select>
          </div>
          <div className="ts-filter-field">
            <select
              id="pipeline-filter-trigger"
              className="form-control select-sm ts-dropdown-select"
              value={filters.trigger}
              onChange={(e) => patch({ trigger: e.target.value })}
              title="Filter by trigger"
            >
              <option value="">All triggers</option>
              <option value="manual">manual</option>
              <option value="schedule">schedule</option>
              <option value="cli">cli</option>
              <option value="retry">retry</option>
              {extraTriggers.map((t) => (
                <option key={t} value={t}>{t}</option>
              ))}
            </select>
          </div>
        </div>
        <div className="card-body p-0" style={{ marginTop: '0.5rem' }}>
          {runs.error ? (
            <div className="text-center py-5 text-muted">Failed to load pipeline runs.</div>
          ) : (
            <RunsTable runs={runs.data?.items} />
          )}
        </div>
        {runs.data && runs.data.total > 0 && (
          <Pagination
            page={runs.data.page}
            total={runs.data.total}
            limit={runs.data.limit}
            onPageChange={(p) => setFilters((f) => ({ ...f, page: p }))}
          />
        )}
      </div>
    </section>
  )
}
