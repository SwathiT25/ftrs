// The only words and colours the Run Tracker screens use. Server sentences are already plain; this file
// just maps the small fixed sets (states, results, step states) to a label and a colour.

export const STATE = {
  WORKING: { label: 'Working', color: 'var(--status-healthy)', bg: 'var(--status-healthy-bg)', icon: 'check' },
  RUNNING: { label: 'Running now', color: 'var(--status-running)', bg: 'var(--status-running-bg)', icon: 'run' },
  ATTENTION: { label: 'Needs attention', color: 'var(--status-warning)', bg: 'var(--status-warning-bg)', icon: 'alert' },
  DOWN: { label: 'Down', color: 'var(--status-critical)', bg: 'var(--status-critical-bg)', icon: 'x' },
  NOT_REPORTING: { label: 'Not reporting', color: 'var(--status-not-reporting)', bg: 'var(--status-not-reporting-bg)', icon: 'off' },
}

export const RESULT = {
  COMPLETE: { label: 'Complete', color: 'var(--status-healthy)', bg: 'var(--status-healthy-bg)', icon: 'check' },
  COMPLETE_WITH_ISSUES: { label: 'Complete with issues', color: 'var(--status-warning)', bg: 'var(--status-warning-bg)', icon: 'alert' },
  STOPPED_EARLY: { label: 'Stopped early', color: 'var(--status-stopped)', bg: 'var(--status-stopped-bg)', icon: 'stop' },
  FAILED: { label: 'Failed', color: 'var(--status-critical)', bg: 'var(--status-critical-bg)', icon: 'x' },
  RUNNING: { label: 'Running', color: 'var(--status-running)', bg: 'var(--status-running-bg)', icon: 'run' },
}

export const STEP = {
  DONE: { label: 'Done', color: 'var(--status-healthy)', icon: 'check' },
  ACTIVE: { label: 'In progress', color: 'var(--status-running)', icon: 'run' },
  FAILED: { label: 'Failed', color: 'var(--status-critical)', icon: 'x' },
  STOPPED: { label: 'Stopped', color: 'var(--status-stopped)', icon: 'stop' },
  PENDING: { label: 'Waiting', color: 'var(--status-remaining)', icon: 'wait' },
  SKIPPED: { label: 'Did not run', color: 'var(--status-remaining)', icon: 'wait' },
}

export const SOURCES = { trusted: 'Trusted Source', gdelt: 'GDELT', satp: 'SATP' }
export const SEVERITY = { down: { label: 'Data is not flowing', color: 'var(--status-critical)' }, attention: { label: 'Needs a look', color: 'var(--status-warning)' } }

export function duration(seconds) {
  if (seconds == null) return '—'
  const s = Math.round(seconds)
  if (s < 90) return `${s} s`
  if (s < 5400) return `${Math.round(s / 60)} min`
  return `${(s / 3600).toFixed(1)} h`
}

export const FAILURE_TYPES = { http_error: 'Website returned an error', empty_content: 'Page had no usable text', other_failure: 'Other failure', timeout: 'Website too slow', paywall: 'Behind a paywall', blocked_domains: 'Website blocks us' }
