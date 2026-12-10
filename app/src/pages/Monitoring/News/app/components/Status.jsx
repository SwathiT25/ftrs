const STATUS_META = {
  HEALTHY: { label: 'Healthy', color: 'var(--status-healthy)', bg: 'var(--status-healthy-bg)' },
  HEALTHY_PARTIAL: { label: 'Healthy', color: 'var(--status-healthy)', bg: 'var(--status-healthy-bg)' },
  WARNING: { label: 'Warning', color: 'var(--status-warning)', bg: 'var(--status-warning-bg)' },
  STOPPED: { label: 'Stopped', color: 'var(--status-critical)', bg: 'var(--status-critical-bg)' },
  RUNNING: { label: 'Running', color: 'var(--status-running)', bg: 'var(--status-running-bg)' },
  IN_PROGRESS: { label: 'In progress', color: 'var(--status-running)', bg: 'var(--status-running-bg)' },
  INTERRUPTED: { label: 'Interrupted', color: 'var(--status-interrupted)', bg: 'var(--status-interrupted-bg)' },
  STALLED: { label: 'Stalled', color: 'var(--status-stalled)', bg: 'var(--status-stalled-bg)' },
  EMPTY: { label: 'No new content', color: 'var(--status-empty)', bg: 'var(--status-empty-bg)' },
  REMAINING: { label: 'Remaining', color: 'var(--status-remaining)', bg: 'var(--status-remaining-bg)' },
  SKIPPED_NO_WINDOW: { label: 'Skipped', color: 'var(--status-not-reporting)', bg: 'var(--status-not-reporting-bg)' },
  UNKNOWN: { label: 'Unknown', color: 'var(--status-not-reporting)', bg: 'var(--status-not-reporting-bg)' },
  SUCCEEDED: { label: 'Succeeded', color: 'var(--status-healthy)', bg: 'var(--status-healthy-bg)' },
  CRITICAL: { label: 'Critical', color: 'var(--status-critical)', bg: 'var(--status-critical-bg)' },
  NOT_REPORTING: { label: 'Not reporting', color: 'var(--status-not-reporting)', bg: 'var(--status-not-reporting-bg)' },
  NOT_INTEGRATED: { label: 'Not integrated', color: 'var(--status-not-integrated)', bg: 'var(--status-not-integrated-bg)' },
  SUCCESS: { label: 'Success', color: 'var(--status-healthy)', bg: 'var(--status-healthy-bg)' },
  PARTIAL: { label: 'Partial', color: 'var(--status-warning)', bg: 'var(--status-warning-bg)' },
  FAILED: { label: 'Failed', color: 'var(--status-critical)', bg: 'var(--status-critical-bg)' },
  ERROR: { label: 'Error', color: 'var(--status-critical)', bg: 'var(--status-critical-bg)' },
  INFO: { label: 'Info', color: 'var(--text-secondary)', bg: 'transparent' },
}

export function statusMeta(status) {
  return STATUS_META[status] || { label: status, color: 'var(--text-secondary)', bg: 'transparent' }
}

export function StatusDot({ status, size = 8 }) {
  const meta = statusMeta(status)
  return (
    <span
      className="inline-block rounded-full shrink-0"
      style={{ width: size, height: size, background: meta.color }}
    />
  )
}

export function StatusBadge({ status, subtle = false, label }) {
  const meta = statusMeta(status)
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-[12px] font-medium"
      style={{
        color: meta.color,
        background: subtle ? 'transparent' : meta.bg,
        border: subtle ? `1px solid color-mix(in srgb, ${meta.color} 33%, transparent)` : 'none',
      }}
    >
      <StatusDot status={status} size={6} />
      {label || meta.label}
    </span>
  )
}
