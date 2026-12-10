import React from 'react'
import { useNavigate } from 'react-router-dom'
import DataTable from '../../components/ui/DataTable'
import StatusChip from './StatusChip'
import { fmtDate, fmtDuration, formatSourceDisplay } from '../utils/formatters'

const HEADERS = [
  { label: 'Pipeline' },
  { label: 'Status' },
  { label: 'Started' },
  { label: 'Duration' },
  { label: 'Sites (ok/total)' },
  { label: 'URLs Matched' },
  { label: 'Errors' },
]

export default function RunsTable({ runs, compact }) {
  const navigate = useNavigate()

  if (!runs || runs.length === 0) {
    return (
      <DataTable headers={compact ? null : HEADERS}>
        <tr><td colSpan={HEADERS.length} className="text-center py-5 text-muted">No runs yet.</td></tr>
      </DataTable>
    )
  }

  return (
    <DataTable headers={compact ? null : HEADERS}>
      {runs.map((run) => {
        const srcInfo = formatSourceDisplay(run)
        return (
          <tr
            key={run.run_id}
            onClick={() => navigate(`/ts/sources/pipelines/${run.run_id}`)}
            style={{ cursor: 'pointer' }}
          >
            <td title={srcInfo.title}>
              <strong>{srcInfo.text}</strong>
            </td>
            <td><StatusChip status={run.status} /></td>
            <td>{fmtDate(run.started_at)}</td>
            <td>{fmtDuration(run.duration_seconds)}</td>
            <td>
              {run.status === 'RUNNING' && run.live_progress
                ? (() => {
                    const outcomes = run.live_site_outcomes || []
                    const succeeded = outcomes.filter((s) => ['SUCCESS', 'EMPTY', 'STALE', 'COMPLETED'].includes(s.status)).length
                    const { sites_attempted, sites_total, current_site } = run.live_progress
                    return `${succeeded} / ${sites_total ?? 0} succeeded (${sites_attempted ?? 0} attempted${current_site ? `, on ${current_site}` : '...'})`
                  })()
                : `${run.sites_succeeded ?? 0} / ${run.sites_total ?? 0} succeeded`}
            </td>
            <td>{run.urls_matched ?? 0}</td>
            <td>{run.errors ?? 0}</td>
          </tr>
        )
      })}
    </DataTable>
  )
}
