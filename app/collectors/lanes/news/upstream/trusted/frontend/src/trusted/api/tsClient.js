// Thin wrapper around the EXISTING request() from ../../api/client.js --
// inherits the Bearer-attach + 401-refresh-and-retry logic for free
// (app.md 8.3). Never write a second fetch wrapper.
import { request, BASE } from '../../api/client'

const TS_BASE = `${BASE}/api/ts`

function qs(params) {
  const clean = Object.fromEntries(Object.entries(params || {}).filter(([, v]) => v !== undefined && v !== null && v !== ''))
  const s = new URLSearchParams(clean).toString()
  return s ? `?${s}` : ''
}

function json(url, options) {
  return request(url, options).then(r => r.json())
}

const jsonBody = (obj) => ({ headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(obj) })

export const tsApi = {
  // Pipelines
  listRuns: (params) => json(`${TS_BASE}/pipelines/runs${qs(params)}`),
  dailyRunsMonitor: (targetDate) => json(`${TS_BASE}/pipelines/daily-monitor${qs({ target_date: targetDate })}`),
  getRun: (runId) => json(`${TS_BASE}/pipelines/runs/${runId}`),
  getRunLog: (runId, params) => json(`${TS_BASE}/pipelines/runs/${runId}/log${qs(params)}`),
  getLogs: (params) => json(`${TS_BASE}/logs${qs(params)}`),
  pipelineSummary: () => json(`${TS_BASE}/pipelines/summary`),
  pipelineHealth: () => json(`${TS_BASE}/pipelines/health`),
  pipelineHealthSites: () => json(`${TS_BASE}/pipelines/health/sites`),
  retryFailedRun: (runId) => json(`${TS_BASE}/pipelines/runs/${runId}/retry-failed`, { method: 'POST' }),
  stopRun: (runId) => json(`${TS_BASE}/pipelines/runs/${runId}/stop`, { method: 'POST' }),
  stopCurrentRun: () => json(`${TS_BASE}/pipelines/current-run/stop`, { method: 'POST' }),

  // Sources
  listSources: () => json(`${TS_BASE}/sources`),
  createSource: (body) => json(`${TS_BASE}/sources`, { method: 'POST', ...jsonBody(body) }),
  updateSource: (id, body) => json(`${TS_BASE}/sources/${id}`, { method: 'PUT', ...jsonBody(body) }),
  deleteSource: (id) => json(`${TS_BASE}/sources/${id}`, { method: 'DELETE' }),
  toggleSource: (id) => json(`${TS_BASE}/sources/${id}/toggle`, { method: 'PATCH' }),
  bulkCreateSources: (urls) => json(`${TS_BASE}/sources/bulk`, { method: 'POST', ...jsonBody({ urls }) }),
  sourceHealth: (id) => json(`${TS_BASE}/sources/${id}/health`),

  // Keywords
  listKeywords: () => json(`${TS_BASE}/keywords`),
  createKeyword: (body) => json(`${TS_BASE}/keywords`, { method: 'POST', ...jsonBody(body) }),
  updateKeyword: (id, body) => json(`${TS_BASE}/keywords/${id}`, { method: 'PUT', ...jsonBody(body) }),
  deleteKeyword: (id) => json(`${TS_BASE}/keywords/${id}`, { method: 'DELETE' }),
  toggleKeyword: (id) => json(`${TS_BASE}/keywords/${id}/toggle`, { method: 'PATCH' }),
  setKeywordTargets: (id, body) => json(`${TS_BASE}/keywords/${id}/targets`, { method: 'PUT', ...jsonBody(body) }),
  keywordEfficacy: () => json(`${TS_BASE}/keywords/efficacy`),

  // Scheduler
  listSchedules: () => json(`${TS_BASE}/schedules`),
  createSchedule: (body) => json(`${TS_BASE}/schedules`, { method: 'POST', ...jsonBody(body) }),
  updateSchedule: (id, body) => json(`${TS_BASE}/schedules/${id}`, { method: 'PUT', ...jsonBody(body) }),
  deleteSchedule: (id) => json(`${TS_BASE}/schedules/${id}`, { method: 'DELETE' }),
  toggleSchedule: (id) => json(`${TS_BASE}/schedules/${id}/toggle`, { method: 'PATCH' }),
  runScheduleNow: (id) => json(`${TS_BASE}/schedules/${id}/run-now`, { method: 'POST' }),
  scheduleRuns: (id) => json(`${TS_BASE}/schedules/${id}/runs`),
  previewSchedule: (keywordIds, sourceIds, mode) => json(`${TS_BASE}/schedules/preview${qs({
    keyword_ids: (keywordIds || []).join(','),
    source_ids: (sourceIds || []).join(','),
    mode,
  })}`),

  // Statistics
  statsOverview: () => json(`${TS_BASE}/stats/overview`),
  statsTimeseries: (params) => json(`${TS_BASE}/stats/timeseries${qs(params)}`),
  statsSources: (limit) => json(`${TS_BASE}/stats/sources${qs({ limit })}`),
  statsKeywords: (limit) => json(`${TS_BASE}/stats/keywords${qs({ limit })}`),
  statsContent: () => json(`${TS_BASE}/stats/content`),

  // Notifications
  listNotifications: (params) => json(`${TS_BASE}/notifications${qs(params)}`),
  notificationsCount: () => json(`${TS_BASE}/notifications/count`),
  markNotificationRead: (id) => json(`${TS_BASE}/notifications/${id}/read`, { method: 'PATCH' }),
  markAllNotificationsRead: () => json(`${TS_BASE}/notifications/read-all`, { method: 'POST' }),
  // Single-Article Fetch
  fetchSingleArticle: (body) => json(`${BASE}/api/article/fetch`, { method: 'POST', ...jsonBody(body) }),
  // Multi-Article Collection
  collectMultiArticles: (body) => json(`${BASE}/api/multi-article/collect`, { method: 'POST', ...jsonBody(body) }),
  saveMultiArticleSource: (body) => json(`${BASE}/api/multi-article/save-source`, { method: 'POST', ...jsonBody(body) }),
  getDateRanges: () => json(`${BASE}/api/multi-article/date-ranges`),
  // New Website Setup & Custom Selectors
  validateWebsite: (body) => json(`${BASE}/api/website-setup/validate`, { method: 'POST', ...jsonBody(body) }),
  registerWebsite: (body) => json(`${BASE}/api/website-setup/register`, { method: 'POST', ...jsonBody(body) }),
  toggleWebsite: (body) => json(`${BASE}/api/website-setup/toggle`, { method: 'POST', ...jsonBody(body) }),
  getWebsiteGroups: () => json(`${BASE}/api/website-setup/groups`),
  testCustomSelectors: (body) => json(`${BASE}/api/website-setup/selectors/test`, { method: 'POST', ...jsonBody(body) }),
  saveCustomSelectors: (body) => json(`${BASE}/api/website-setup/selectors/save`, { method: 'POST', ...jsonBody(body) }),
  getCustomSelectors: (domain) => json(`${BASE}/api/website-setup/selectors/${encodeURIComponent(domain)}`),

  // Validations Telemetry & Quality Monitoring
  validateKeyword: (body) => json(`${TS_BASE}/keywords/validate`, { method: 'POST', ...jsonBody(body) }),
  validationSummary: () => json(`${TS_BASE}/validations/summary`),
  listValidations: (params) => json(`${TS_BASE}/validations/list${qs(params)}`),
  getValidation: (id) => json(`${TS_BASE}/validations/${id}`),

  // Stage 1-5 Failure Recovery & Excel Reports
  recoverySummary: () => json(`${TS_BASE}/recovery/summary`),
  listRecoveryReports: () => json(`${TS_BASE}/recovery/reports`),
  regenerateRecoveryReports: () => json(`${TS_BASE}/recovery/reports/generate`, { method: 'POST' }),
  downloadRecoveryReport: async (reportKey, filename) => {
    const res = await request(`${TS_BASE}/recovery/reports/${encodeURIComponent(reportKey)}`)
    const blob = await res.blob()
    const url = window.URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename || `${reportKey}.xlsx`
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.URL.revokeObjectURL(url)
  },
}

