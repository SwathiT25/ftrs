import { authFetch, getToken } from '../../../../auth/api'

// News Monitoring's API is mounted by unified_api at /api/newsmon with the prefix stripped, so its own /api/... routes keep their
// shape: /api/newsmon/api/dashboard (same doubled segment as socialmon and adsb). Every call carries the platform bearer token
// (authFetch), and a 401 signs the platform session out like everywhere else.
const BASE = '/api/newsmon/api'

function qsOf(params = {}) {
  return new URLSearchParams(
    Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')
  ).toString()
}

function send(method, path, body) {
  return authFetch(`${BASE}${path}`, { method, body: body === undefined ? undefined : JSON.stringify(body) })
}

function get(path, params = {}) {
  const qs = qsOf(params)
  return authFetch(`${BASE}${path}${qs ? `?${qs}` : ''}`)
}

export const api = {
  dashboard: () => get('/dashboard'),
  healthBoard: () => get('/health-board'),
  today: () => get('/today'),
  runs: (params = {}) => get('/runs', params),
  run: (source, id) => get(`/runs/${source}/${encodeURIComponent(id)}`),
  issues: (state = 'all') => get('/issues', { state }),
  issue: (id) => get(`/issues/${id}`),
  healthIssues: (limit = 25) => get('/health-issues', { limit }),

  satpOverview: () => get('/satp/overview'),
  satpPipelines: () => get('/satp/pipelines'),
  satpPipelineDetail: (key) => get(`/satp/pipelines/${key}`),
  satpPipelineRuns: (key, limit) => get(`/satp/pipelines/${key}/runs`, { limit }),
  satpLogs: (params) => get('/satp/logs', params),
  satpTrends: () => get('/satp/trends'),

  gdeltOverview: () => get('/gdelt/overview'),
  gdeltPipelines: () => get('/gdelt/pipelines'),
  gdeltPipelineDetail: (key) => get(`/gdelt/pipelines/${key}`),
  gdeltPipelineRuns: (key, limit) => get(`/gdelt/pipelines/${key}/runs`, { limit }),
  gdeltLogs: (params) => get('/gdelt/logs', params),
  gdeltTrends: () => get('/gdelt/trends'),
  gdeltMonitoring: () => get('/gdelt/monitoring'),
  gdeltArticleTrace: (query) => get('/gdelt/article-trace', { query }),
  gdeltRunSteps: (runId) => get(`/gdelt/runs/${encodeURIComponent(runId)}/steps`),
  gdeltScheduler: () => get('/gdelt/scheduler'),
  gdeltAnalytics: () => get('/gdelt/analytics'),
  workspaceDay: (source, date) => get(`/workspace/${source}/day`, { date }),
  workspaceMonth: (source, month) => get(`/workspace/${source}/month`, { month }),
  workspaceDayLog: (source, date, params = {}) => get(`/workspace/${source}/day-log`, { date, ...params }),
  satpContent: (params = {}) => get('/satp/content', params),
  satpContentItem: (kind, id) => get(`/satp/content/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`),
  satpContentFacets: (kind) => get('/satp/content-facets', { kind }),
  gdeltArticles: (params = {}) => get('/gdelt/articles', params),
  gdeltArticle: (id) => get(`/gdelt/articles/${encodeURIComponent(id)}`),

  


  websiteScraperOverview: () => get('/website-scraper/overview'),
  websiteScraperPipelines: () => get('/website-scraper/pipelines'),
  websiteScraperPipelineDetail: (key) => get(`/website-scraper/pipelines/${encodeURIComponent(key)}`),
  websiteScraperPipelineRuns: (key, limit) => get(`/website-scraper/pipelines/${encodeURIComponent(key)}/runs`, { limit }),
  websiteScraperLogs: (params = {}) => get('/website-scraper/logs', params),
  websiteScraperTrends: () => get('/website-scraper/trends'),
  websiteScraperSites: () => get('/website-scraper/sites'),
  websiteScraperRunSites: (runId) => get(`/website-scraper/runs/${encodeURIComponent(runId)}/sites`),
  websiteScraperAnalytics: () => get('/website-scraper/analytics'),
  websiteScraperChronicSites: (params = {}) => get('/website-scraper/chronic-sites', params),
  websiteScraperSources: () => get('/website-scraper/sources'),
  websiteScraperKeywords: () => get('/website-scraper/keywords'),
  websiteScraperAddSource: (data) => send('POST', '/website-scraper/sources', data),
  websiteScraperUpdateSource: (id, data) => send('PATCH', `/website-scraper/sources/${encodeURIComponent(id)}`, data),
  websiteScraperDeleteSource: (id) => send('DELETE', `/website-scraper/sources/${encodeURIComponent(id)}`),
  websiteScraperAddKeyword: (data) => send('POST', '/website-scraper/keywords', data),
  websiteScraperUpdateKeyword: (id, data) => send('PATCH', `/website-scraper/keywords/${encodeURIComponent(id)}`, data),
  websiteScraperDeleteKeyword: (id) => send('DELETE', `/website-scraper/keywords/${encodeURIComponent(id)}`),
  websiteScraperCrawl: (urls) => send('POST', '/website-scraper/crawl', { urls }),
  websiteScraperDiagnostics: () => get('/website-scraper/diagnostics'),

  // Trusted Source workspace: by day, content explorer
  websiteScraperDay: (date) => get('/website-scraper/day', { date }),
  websiteScraperMonth: (month) => get('/website-scraper/month', { month }),
  websiteScraperRunLog: (runId, params = {}) => get(`/website-scraper/runs/${encodeURIComponent(runId)}/log`, params),
  websiteScraperArticles: (params = {}) => get('/website-scraper/articles', params),
  websiteScraperArticle: (id) => get(`/website-scraper/articles/${encodeURIComponent(id)}`),
  websiteScraperContentSources: () => get('/website-scraper/content-sources'),

  // Website list stored in the database (when the backend runs with TS_SITES_STORE=db)
  websiteScraperDayLog: (date, params = {}) => get('/website-scraper/day-log', { date, ...params }),
  websiteScraperStore: () => get('/website-scraper/store'),
  websiteScraperGroups: () => get('/website-scraper/groups'),
  websiteScraperValidateUrl: (url, probe = false) => send('POST', `/website-scraper/validate-url${probe ? '?probe=true' : ''}`, { url }),
  websiteScraperSourceDetails: (id) => get(`/website-scraper/sources/${encodeURIComponent(id)}/details`),
  websiteScraperCrawlOne: (id) => send('POST', `/website-scraper/sources/${encodeURIComponent(id)}/crawl`),
}

/**
 * Download the CSV for the same filters the Content tab is showing. A plain <a href> cannot carry the bearer token, so this
 * fetches it and hands the browser a blob. Throws with the server's message when the export is refused.
 */
export async function downloadArticlesCsv(params = {}, path = '/website-scraper/articles.csv') {
  const qs = qsOf(params)
  const token = getToken()
  const res = await fetch(`${BASE}${path}${qs ? `?${qs}` : ''}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  if (!res.ok) {
    let detail = ''
    try { const b = await res.json(); detail = typeof b.detail === 'string' ? b.detail : (b.detail?.detail || '') } catch { /* not JSON */ }
    throw new Error(detail || `Download failed (HTTP ${res.status})`)
  }
  const cd = res.headers.get('content-disposition') || ''
  const name = (/filename="?([^";]+)"?/i.exec(cd) || [])[1] || 'articles.csv'
  const url = URL.createObjectURL(await res.blob())
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
