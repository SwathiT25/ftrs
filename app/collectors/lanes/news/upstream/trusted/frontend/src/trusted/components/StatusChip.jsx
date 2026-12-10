import React from 'react'
import Badge from '../../components/ui/Badge'

// Maps pipeline_runs/pipeline_run_sites status strings onto the EXISTING
// badge-* CSS classes (components.css) instead of adding new ones --
// app.md AD-8. Label always shows the real status text.
const STATUS_BADGE_CLASS = {
  SUCCESS: 'completed',
  COMPLETED: 'completed',
  'PASS — ARTICLES COLLECTED': 'completed',
  PASS_ARTICLES_COLLECTED: 'completed',
  RUNNING: 'processing',
  NO_NEW_ARTICLES: 'stopped',
  PAUSED: 'stopped',
  TIMEOUT: 'failed',
  DNS_FAILURE: 'failed',
  CONNECTION_FAILURE: 'failed',
  ACCESS_RESTRICTED: 'failed',
  VPN_ROUTE_UNAVAILABLE: 'failed',
  VPN_ROUTE_UNVERIFIED: 'stopped',
  EXTRACTION_FAILED: 'failed',
  PERSISTENCE_FAILED: 'failed',
  PARTIAL_SUCCESS: 'stopped',
  SKIPPED: 'stopped',
  PENDING: 'pending',
  'NOT YET EXECUTED': 'pending',
  NOT_YET_EXECUTED: 'pending',
  'NOT VERIFIED': 'pending',
  NOT_VERIFIED: 'pending',
  FAILED: 'failed',
  ABORTED: 'aborted',
  EMPTY: 'stopped',
  STALE: 'stopped',
}

export default function StatusChip({ status }) {
  const cleanStatus = status || 'NOT VERIFIED'
  const mapped = STATUS_BADGE_CLASS[cleanStatus] || STATUS_BADGE_CLASS[cleanStatus.toUpperCase()] || 'pending'
  const label = cleanStatus.replace(/_/g, ' ')
  return <Badge status={mapped} label={label} />
}

