/**
 * Shared formatting utilities for Trusted Sources UI.
 * Ensures consistent date/time parsing, timezone handling, and source/domain display across:
 * - Trusted Sources Pipelines (RunsTable)
 * - Pipeline Run Detail (PipelineRunDetailPage)
 * - Crawl History (HistoryView)
 */

/**
 * Format timestamp consistently.
 * SQLite timestamps from backend without a timezone suffix (e.g. "2026-10-06T08:36:14")
 * are stored in UTC. If the offset is missing, we ensure it is treated as UTC so that
 * toLocaleString() correctly converts it to the user's local timezone.
 */
export function fmtDate(v) {
  if (!v) return '--'
  try {
    let str = String(v)
    // If ISO string without timezone indicator (e.g. "2026-10-06T08:36:14"), treat as UTC
    if (
      typeof str === 'string' &&
      /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/.test(str) &&
      !str.endsWith('Z') &&
      !/[+-]\d{2}:?\d{2}$/.test(str)
    ) {
      str = str + 'Z'
    }
    const d = new Date(str)
    if (isNaN(d.getTime())) return String(v)
    return d.toLocaleString()
  } catch {
    return String(v)
  }
}

/**
 * Format run duration in human-readable seconds / minutes.
 */
export function fmtDuration(s) {
  if (s === null || s === undefined) return '--'
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const rem = s % 60
  return `${m}m ${rem}s`
}

/**
 * Resolves the source/website/domain(s) associated with a crawl run or history item.
 * Never displays "(No Keyword)" or generic "crawl" when actual domain/website information is available.
 * Supports multiple websites with clear formatting and full hover tooltip.
 */
export function formatSourceDisplay(itemOrRun) {
  if (!itemOrRun) return { text: '--', title: '', isMulti: false }

  let domains = []

  // 1. Array of strings in domains
  if (Array.isArray(itemOrRun.domains) && itemOrRun.domains.length > 0) {
    domains = itemOrRun.domains.filter(Boolean)
  }
  // 2. Array of objects or strings in sites
  else if (Array.isArray(itemOrRun.sites) && itemOrRun.sites.length > 0) {
    domains = itemOrRun.sites
      .map((s) => (typeof s === 'string' ? s : s?.domain))
      .filter(Boolean)
  }

  // 3. Fallback to direct_urls (e.g. multiline string of seed URLs / sitemaps)
  if (domains.length === 0 && itemOrRun.direct_urls) {
    const lines = itemOrRun.direct_urls.split('\n').map((l) => l.trim()).filter(Boolean)
    for (const line of lines) {
      try {
        const urlStr = line.includes('://') ? line : `http://${line}`
        let host = new URL(urlStr).hostname.toLowerCase()
        if (host.startsWith('www.')) host = host.slice(4)
        if (host && !domains.includes(host)) domains.push(host)
      } catch {
        // ignore malformed URLs
      }
    }
  }

  // 4. Fallback to domains_filter
  if (domains.length === 0 && itemOrRun.domains_filter) {
    try {
      const parsed = JSON.parse(itemOrRun.domains_filter)
      if (Array.isArray(parsed)) {
        domains = parsed.filter(Boolean)
      } else if (parsed && Array.isArray(parsed.include)) {
        domains = parsed.include.filter(Boolean)
      }
    } catch {
      // ignore JSON parse error
    }
  }

  // 5. Fallback to live_progress current_site
  if (domains.length === 0 && itemOrRun.live_progress?.current_site) {
    domains = [itemOrRun.live_progress.current_site]
  }

  if (domains.length > 0) {
    const text =
      domains.length <= 2
        ? domains.join(', ')
        : `${domains.slice(0, 2).join(', ')} (+${domains.length - 2} more)`
    return {
      text,
      title: domains.join(', '),
      isMulti: domains.length > 1,
    }
  }

  // 6. Fallback to keyword if non-empty (for legacy search queries that were keyword-driven)
  if (itemOrRun.keyword && itemOrRun.keyword.trim()) {
    const list = itemOrRun.keyword.split(',').map((s) => s.trim()).filter(Boolean)
    const text = list.length <= 2 ? itemOrRun.keyword : `${list.slice(0, 2).join(', ')} (+${list.length - 2} more)`
    return {
      text,
      title: itemOrRun.keyword,
      isMulti: list.length > 1,
    }
  }

  // 7. Fallback to pipeline_name if available (e.g. verify_site)
  if (itemOrRun.pipeline_name) {
    return {
      text: itemOrRun.pipeline_name,
      title: itemOrRun.pipeline_name,
      isMulti: false,
    }
  }

  return {
    text: 'Direct Crawl',
    title: 'Direct Crawl',
    isMulti: false,
  }
}
