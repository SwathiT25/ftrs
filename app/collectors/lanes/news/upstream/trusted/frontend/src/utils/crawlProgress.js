// ────────────────────────────────────────────────────────────────────────
// Crawl progress / phase helpers.
//
// These are presentation-only helpers. They never touch crawler, discovery,
// extraction, PostgreSQL, cache, or search logic — they only interpret the
// fields already returned by GET /api/results/{id} (search_meta + items) to
// produce a friendlier UI. If the backend ever starts populating
// `status_message` with a specific step description (e.g. "Reading
// sitemap…"), it is used verbatim and takes priority over the inferred
// phase text below.
// ────────────────────────────────────────────────────────────────────────

export const PHASES = ['discovery', 'crawling', 'syncing', 'completed']

/**
 * Infers which pipeline stage a running crawl is most likely in, based only
 * on the aggregate counters the backend already exposes. This is a best
 * effort estimate for UI purposes, not a literal readout of backend state.
 */
export function computePhase(meta) {
  const status = meta?.status || 'pending'
  const found = meta?.total_urls_found || 0
  const crawled = meta?.total_urls_crawled || 0

  if (status === 'completed') return 'completed'
  if (status === 'failed') return 'failed'
  if (status === 'stopped') return 'stopped'

  if (status === 'pending') return 'discovery'

  // status === 'processing'
  if (found === 0) return 'discovery'
  if (crawled < found) return 'crawling'
  return 'syncing' // caught up to discovery — finishing extraction/dedup/sync before completion
}

const PHASE_META = {
  discovery: {
    label: 'Discovery',
    icon: 'fa-solid fa-magnifying-glass-location',
    fallbackMessage: (m) =>
      (m?.total_urls_found || 0) > 0
        ? `Discovering additional source URLs… ${m.total_urls_found} found so far.`
        : 'Discovering source URLs (sitemaps, feeds, site search, or search engine fallback)…'
  },
  crawling: {
    label: 'Crawling',
    icon: 'fa-solid fa-spider',
    fallbackMessage: (m) =>
      `Crawling discovered pages — ${m?.total_urls_crawled || 0} of ${m?.total_urls_found || 0} processed…`
  },
  syncing: {
    label: 'Extraction & Sync',
    icon: 'fa-solid fa-database',
    fallbackMessage: () => 'Finishing up — deduplicating content and syncing matches to PostgreSQL…'
  },
  completed: {
    label: 'Completed',
    icon: 'fa-solid fa-circle-check',
    fallbackMessage: (m) => `Crawl completed — ${m?.total_urls_matched || 0} matches from ${m?.total_urls_crawled || 0} pages crawled.`
  },
  failed: {
    label: 'Failed',
    icon: 'fa-solid fa-triangle-exclamation',
    fallbackMessage: (m) => m?.error_message || 'Crawl run failed. See error details below.'
  },
  stopped: {
    label: 'Stopped',
    icon: 'fa-solid fa-ban',
    fallbackMessage: () => 'Crawl run was stopped before completion.'
  }
}

export function getPhaseMeta(phase) {
  return PHASE_META[phase] || PHASE_META.discovery
}

/** Prefers a real backend status_message when present; otherwise infers a readable one. */
export function getStatusMessage(meta) {
  if (meta?.status_message && meta.status_message.trim()) {
    return meta.status_message.trim()
  }
  const phase = computePhase(meta)
  return getPhaseMeta(phase).fallbackMessage(meta)
}

/** Friendlier phrasing for common raw error strings surfaced from the backend. */
export function getFriendlyErrorMessage(rawError) {
  if (!rawError) return null
  const e = rawError.toLowerCase()

  if (e.includes('cloudflare') || e.includes('403') || e.includes('forbidden')) {
    return 'Cloudflare or bot protection detected on this site.'
  }
  if (e.includes('robots.txt') || e.includes('disallowed')) {
    return 'Blocked by robots.txt rules.'
  }
  if (e.includes('sitemap')) {
    return 'No usable sitemap found — falling back to crawler discovery.'
  }
  if (e.includes('timeout') || e.includes('timed out')) {
    return 'The site took too long to respond (timeout).'
  }
  if (e.includes('dns') || e.includes('name resolution') || e.includes('getaddrinfo')) {
    return 'Domain could not be resolved (DNS error).'
  }
  if (e.includes('connection') || e.includes('econnrefused') || e.includes('connection reset')) {
    return 'Connection to the website failed.'
  }
  if (e.includes('ssl') || e.includes('certificate')) {
    return 'SSL/certificate error while connecting.'
  }
  if (e.includes('proxy') || e.includes('tor') || e.includes('socks')) {
    return 'Proxy/Tor routing error.'
  }
  if (e.includes('vpn') || e.includes('expressvpn')) {
    return 'VPN routing error while connecting to a geo-restricted source.'
  }

  // Fall back to the raw message, trimmed for display.
  return rawError.length > 160 ? `${rawError.slice(0, 160)}…` : rawError
}

/**
 * Computes a best-effort status breakdown (skipped / failed / duplicates /
 * new vs. already-in-db) from the crawled-URL rows currently loaded in the
 * UI. The authoritative found/crawled/matched totals always come straight
 * from search_meta; this breakdown is a supplementary view of whatever rows
 * have been fetched, and is flagged as partial if fewer rows are loaded
 * than the backend reports as crawled.
 */
export function computeStatusBreakdown(items, meta) {
  const counts = {
    matched: 0,
    skipped: 0,
    failed: 0,
    pending: 0,
    crawling: 0,
    duplicates: 0,
    newlyScraped: 0,
    alreadyInDb: 0
  }

  ;(items || []).forEach((item) => {
    const s = (item.status || '').toLowerCase()
    if (counts[s] !== undefined) counts[s] += 1
    if (item.is_duplicate) counts.duplicates += 1
    if (item.result_source === 'ALREADY_IN_DB') counts.alreadyInDb += 1
    else counts.newlyScraped += 1
  })

  const totalCrawled = meta?.total_urls_crawled || 0
  const isPartial = (items || []).length < totalCrawled

  return { ...counts, isPartial, loadedCount: (items || []).length }
}

/** mm:ss / h:mm:ss style duration formatting from a millisecond delta. */
export function formatDuration(ms) {
  if (ms == null || ms < 0 || Number.isNaN(ms)) return '—'
  const totalSeconds = Math.floor(ms / 1000)
  const h = Math.floor(totalSeconds / 3600)
  const m = Math.floor((totalSeconds % 3600) / 60)
  const s = totalSeconds % 60
  if (h > 0) return `${h}h ${m}m ${s}s`
  if (m > 0) return `${m}m ${s}s`
  return `${s}s`
}

export function formatRuntime(createdAt, updatedAt) {
  if (!createdAt || !updatedAt) return '—'
  const start = new Date(createdAt).getTime()
  const end = new Date(updatedAt).getTime()
  if (Number.isNaN(start) || Number.isNaN(end)) return '—'
  return formatDuration(end - start)
}