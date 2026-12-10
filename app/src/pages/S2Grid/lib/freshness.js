import { formatTime } from '../../../lib/dateFormat.js'

// How fresh is the taxonomy data the page shows? Pure, so it is unit-tested (freshness.test.js).
// Input: the /api/s2/pipeline payload (or null while loading / unavailable) and the current time.
export function describeFreshness(pipeline, now = Date.now()) {
  if (!pipeline || pipeline.error) return { level: 'unknown', text: '' }
  const built = pipeline.data_freshness?.metrics_built_at ? Date.parse(pipeline.data_freshness.metrics_built_at) : null
  const mins = built == null ? null : Math.max(0, Math.round((now - built) / 60000))
  const ago = mins == null ? 'never' : mins < 1 ? 'just now' : mins < 90 ? `${mins} min ago` : `${Math.round(mins / 60)} h ago`
  const next = pipeline.next_run ? formatTime(pipeline.next_run, undefined, { fallback: '' }) : null
  const added = pipeline.last_success?.new_articles
  const parts = [`Data updated ${ago}`]
  if (added != null) parts.push(`+${Number(added).toLocaleString()} articles last cycle`)
  if (next) parts.push(`next run ~${next}`)
  if (pipeline.status === 'halted') return { level: 'halted', text: `Hourly update is HALTED (${parts[0].toLowerCase()})` }
  if (pipeline.status === 'late') return { level: 'late', text: `Hourly update is late · ${parts[0].toLowerCase()}` }
  if (pipeline.status === 'never run') return { level: 'late', text: 'Hourly update has not run yet' }
  return { level: 'ok', text: parts.join(' · ') }
}

// The data build id the page last saw; appended to every data request so a new hourly build refetches all panels at once.
export function buildKey(meta) {
  return meta && meta.source === 'v41' && meta.built_at ? { build: meta.built_at } : {}
}
