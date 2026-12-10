import { authDownload, authFetch, getToken } from '../../auth/api'
const ROOT = '/api/feedback'

function messageFrom(body, fallback) {
  if (!body || typeof body !== 'object') return fallback
  const detail = body.detail !== undefined ? body.detail : body
  if (typeof detail === 'string') return detail
  if (detail && typeof detail === 'object' && typeof detail.detail === 'string') return detail.detail
  return fallback
}

async function authForm(path, formData, method = 'POST') {
  const token = getToken()
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const response = await fetch(path, { method, body: formData, headers })
  const text = await response.text()
  let body = null
  if (text) {
    try { body = JSON.parse(text) } catch { body = null }
  }
  if (!response.ok) {
    if (response.status === 401) {
      window.location.assign('/login')
    }
    throw new Error(messageFrom(body, `Request failed (HTTP ${response.status})`))
  }
  return body
}

const SOURCE_LABELS = {
  feedback: 'Feedback',
  app_survey: 'App Survey',
  meeting_notes: 'Meeting Notes',
  // Legacy labels still map cleanly if an old client/cache sends them.
  improvement: 'App Survey',
  shortcomings: 'App Survey',
  app_survy: 'App Survey',
}

export function sourceLabel(value) {
  return SOURCE_LABELS[value] || 'Feedback'
}

/** Sentence case for a survey subgroup: first letter capital, the rest lowercase. */
export function toProperCase(value) {
  const text = String(value || '').trim().toLowerCase()
  if (!text) return ''
  return text.charAt(0).toUpperCase() + text.slice(1)
}

export function surveyAnswerText(answer) {
  const text = String(answer?.answer ?? '').trim()
  const hasScore = answer?.score != null && answer?.score !== ''
  const score = hasScore
    ? (answer.score_max ? `${answer.score} / ${answer.score_max}` : String(answer.score))
    : ''
  if (score && text && score !== text) return `${score} — ${text}`
  return text || score
}

function pad2(n) {
  return String(n).padStart(2, '0')
}

/** Calendar date as dd/mm/YYYY. A missing value stays a dash. */
export function formatDate(value) {
  if (!value) return '—'
  const text = String(value).trim()
  const iso = text.match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (iso) return `${iso[3]}/${iso[2]}/${iso[1]}`
  const date = new Date(text)
  if (Number.isNaN(date.getTime())) return text
  return `${pad2(date.getDate())}/${pad2(date.getMonth() + 1)}/${date.getFullYear()}`
}

const INDIA_TIME_ZONE = 'Asia/Kolkata'

function indiaParts(date) {
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: INDIA_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date)
}

function indiaPart(parts, type) {
  return parts.find((part) => part.type === type)?.value || ''
}

/** Wall-clock date and time in India (GMT+5:30), as `YYYY-MM-DDTHH:mm`. */
export function formatIndiaDateTimeLocal(value) {
  const date = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const parts = indiaParts(date)
  return `${indiaPart(parts, 'year')}-${indiaPart(parts, 'month')}-${indiaPart(parts, 'day')}T${indiaPart(parts, 'hour')}:${indiaPart(parts, 'minute')}`
}

/** Today's calendar date in India, as `YYYY-MM-DD`. */
export function indiaToday() {
  return formatIndiaDateTimeLocal(new Date()).slice(0, 10)
}

function stripZoneLabel(text) {
  return text
    .replace(/\s*(UTC|GMT|IST|Asia\/Kolkata)\b/gi, '')
    .replace(/([+-]\d{2}:?\d{2}|Z)$/i, '')
    .replace(/T/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/** Date and time only, as dd/mm/YYYY HH:mm. No timezone name or offset. A date-only value stays a date. */
export function formatGivenAt(value) {
  if (!value) return '—'
  const text = String(value).trim()
  const plain = text.match(/^(\d{2})\/(\d{2})\/(\d{4})(?:\s+(\d{2}):(\d{2}))?$/)
  if (plain) return plain[4] ? `${plain[1]}/${plain[2]}/${plain[3]} ${plain[4]}:${plain[5]}` : `${plain[1]}/${plain[2]}/${plain[3]}`
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return formatDate(text)
  const date = new Date(text)
  if (Number.isNaN(date.getTime())) {
    const stripped = stripZoneLabel(text)
    return stripped || '—'
  }
  const parts = indiaParts(date)
  return `${indiaPart(parts, 'day')}/${indiaPart(parts, 'month')}/${indiaPart(parts, 'year')} ${indiaPart(parts, 'hour')}:${indiaPart(parts, 'minute')}`
}

export function listModules() {
  return authFetch(`${ROOT}/modules`)
}

export function createModule(data) {
  return authFetch(`${ROOT}/modules`, { method: 'POST', body: JSON.stringify(data) })
}

export function updateModule(id, data) {
  return authFetch(`${ROOT}/modules/${id}`, { method: 'PUT', body: JSON.stringify(data) })
}

export function archiveModule(id) {
  return authFetch(`${ROOT}/modules/${id}`, { method: 'DELETE' })
}

export function listStatuses(status = 'active') {
  const qs = `?status=${encodeURIComponent(status)}`
  return authFetch(`${ROOT}/statuses${qs}`)
}

export function createStatus(data) {
  return authFetch(`${ROOT}/statuses`, { method: 'POST', body: JSON.stringify(data) })
}

export function updateStatus(id, data) {
  return authFetch(`${ROOT}/statuses/${id}`, { method: 'PUT', body: JSON.stringify(data) })
}

export function archiveStatus(id) {
  return authFetch(`${ROOT}/statuses/${id}`, { method: 'DELETE' })
}

export function listQuestionGroups(status) {
  const qs = status ? `?status=${encodeURIComponent(status)}` : ''
  return authFetch(`${ROOT}/question-groups${qs}`)
}

export function createQuestionGroup(data) {
  return authFetch(`${ROOT}/question-groups`, { method: 'POST', body: JSON.stringify(data) })
}

export function updateQuestionGroup(id, data) {
  return authFetch(`${ROOT}/question-groups/${id}`, { method: 'PUT', body: JSON.stringify(data) })
}

export function archiveQuestionGroup(id) {
  return authFetch(`${ROOT}/question-groups/${id}`, { method: 'DELETE' })
}

export function createQuestion(data) {
  return authFetch(`${ROOT}/questions`, { method: 'POST', body: JSON.stringify(data) })
}

export function updateQuestion(id, data) {
  return authFetch(`${ROOT}/questions/${id}`, { method: 'PUT', body: JSON.stringify(data) })
}

export function archiveQuestion(id) {
  return authFetch(`${ROOT}/questions/${id}`, { method: 'DELETE' })
}

export function listRoster() {
  return authFetch(`${ROOT}/roster`)
}

export function listSurveys(params = {}) {
  return authFetch(withQuery(`${ROOT}/surveys`, params))
}

export function getSurvey(id) {
  return authFetch(`${ROOT}/surveys/${id}`)
}

export function listBatches(params = {}) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (Array.isArray(value)) {
      value.forEach((item) => query.append(key, String(item)))
    } else if (value !== undefined && value !== null && value !== '') {
      query.set(key, String(value))
    }
  })
  const qs = query.toString()
  return authFetch(`${ROOT}/batches${qs ? `?${qs}` : ''}`)
}

/** Normalize listBatches: paginated `{items,total,...}` or a bare array. */
export function normalizeBatchPage(data, fallbackSize = 10) {
  if (Array.isArray(data)) {
    return {
      items: data,
      total: data.length,
      page: 1,
      page_size: fallbackSize,
      pages: 1,
    }
  }
  return {
    items: data?.items || [],
    total: Number(data?.total) || 0,
    page: Number(data?.page) || 1,
    page_size: Number(data?.page_size) || fallbackSize,
    pages: Number(data?.pages) || 1,
  }
}

export function getBatch(id) {
  return authFetch(`${ROOT}/batches/${id}`)
}

export function submitBatch(formData) {
  return authForm(`${ROOT}/batches`, formData)
}

export function updateItem(batchId, itemId, data) {
  return authFetch(`${ROOT}/batches/${batchId}/items/${itemId}`, {
    method: 'PUT',
    body: JSON.stringify(data),
  })
}

export function updateEntry(batchId, itemId, formData) {
  return authForm(`${ROOT}/batches/${batchId}/items/${itemId}/entry`, formData, 'PUT')
}

export function deleteItem(batchId, itemId) {
  return authFetch(`${ROOT}/batches/${batchId}/items/${itemId}`, { method: 'DELETE' })
}

export function restoreItem(itemId) {
  return authFetch(`${ROOT}/items/${itemId}/restore`, { method: 'POST' })
}

export function getEmailManagement() {
  return authFetch(`${ROOT}/admin/email-management`)
}

export function saveEmailSettings(data) {
  return authFetch(`${ROOT}/admin/email-settings`, { method: 'PUT', body: JSON.stringify(data) })
}

export function saveEmailRoute(moduleId, data) {
  return authFetch(`${ROOT}/admin/email-routes/${moduleId}`, { method: 'PUT', body: JSON.stringify(data) })
}

export function deleteEmailRoute(moduleId) {
  return authFetch(`${ROOT}/admin/email-routes/${moduleId}`, { method: 'DELETE' })
}

function withQuery(path, params = {}) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (Array.isArray(value)) {
      value.forEach((item) => query.append(key, String(item)))
    } else if (value !== undefined && value !== null && value !== '') {
      query.set(key, String(value))
    }
  })
  const qs = query.toString()
  return `${path}${qs ? `?${qs}` : ''}`
}

export function listStatusHistory(itemIds) {
  const ids = [...new Set((itemIds || []).map((id) => String(id).trim()).filter(Boolean))]
  if (!ids.length) return Promise.resolve({ items: {} })
  return authFetch(withQuery(`${ROOT}/items/status-history`, { item_ids: ids.join(',') }))
}

export function listFeedbackAuditLogs(params = {}) {
  return authFetch(withQuery(`${ROOT}/admin/audit-logs`, params))
}

export function listFeedbackEmailLogs(params = {}) {
  return authFetch(withQuery(`${ROOT}/admin/email-logs`, params))
}

export function replyClarification(batchId, itemId, response) {
  return authFetch(`${ROOT}/batches/${batchId}/items/${itemId}/reply-clarification`, {
    method: 'POST',
    body: JSON.stringify({ response }),
  })
}

export function reportSummary({ moduleId, dateFrom, dateTo, deadlineFrom, deadlineTo } = {}) {
  const query = new URLSearchParams()
  if (moduleId) query.set('module_id', String(moduleId))
  if (dateFrom) query.set('date_from', String(dateFrom))
  if (dateTo) query.set('date_to', String(dateTo))
  if (deadlineFrom) query.set('deadline_from', String(deadlineFrom))
  if (deadlineTo) query.set('deadline_to', String(deadlineTo))
  const qs = query.toString()
  return authFetch(`${ROOT}/reports/summary${qs ? `?${qs}` : ''}`)
}

export function downloadTemplate(params = {}) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  })
  const qs = query.toString()
  return authDownload(`${ROOT}/batches/excel-template${qs ? `?${qs}` : ''}`, 'feedback_template.xlsx')
}

export function exportBatches(params = {}) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (Array.isArray(value)) {
      value.forEach((item) => query.append(key, String(item)))
    } else if (value !== undefined && value !== null && value !== '') {
      query.set(key, String(value))
    }
  })
  const qs = query.toString()
  const today = indiaToday()
  return authDownload(`${ROOT}/batches/export${qs ? `?${qs}` : ''}`, `feedback_${today}.xlsx`)
}

export function previewExcel(file) {
  const form = new FormData()
  form.append('file', file)
  return authForm(`${ROOT}/batches/excel-preview`, form)
}

export function listMeetingNames() {
  return authFetch(`${ROOT}/meeting-names`)
}

export function listMeetingNotes(params = {}) {
  return authFetch(withQuery(`${ROOT}/meeting-notes`, params))
}

export function createMeetingNote(formData) {
  return authForm(`${ROOT}/meeting-notes`, formData)
}

export function updateMeetingNote(noteId, formData) {
  return authForm(`${ROOT}/meeting-notes/${noteId}`, formData, 'PUT')
}

export function pushMeetingNotes(noteIds, { dryRun = false } = {}) {
  return authFetch(`${ROOT}/meeting-notes/push`, {
    method: 'POST',
    body: JSON.stringify({ note_ids: noteIds, dry_run: Boolean(dryRun) }),
  })
}

export function listRtmPhases(status = 'active') {
  return authFetch(withQuery(`${ROOT}/rtm/phases`, { status }))
}

export function createRtmPhase(data) {
  return authFetch(`${ROOT}/rtm/phases`, { method: 'POST', body: JSON.stringify(data) })
}

export function updateRtmPhase(id, data) {
  return authFetch(`${ROOT}/rtm/phases/${id}`, { method: 'PUT', body: JSON.stringify(data) })
}

export function archiveRtmPhase(id) {
  return authFetch(`${ROOT}/rtm/phases/${id}`, { method: 'DELETE' })
}

export function listRtmItems(params = {}) {
  return authFetch(withQuery(`${ROOT}/rtm/items`, params))
}

export function exportRtmItems(params = {}) {
  return authDownload(withQuery(`${ROOT}/rtm/export`, params), `rtm_${indiaToday()}.xlsx`)
}

export function createRtmItem(data) {
  return authFetch(`${ROOT}/rtm/items`, { method: 'POST', body: JSON.stringify(data) })
}

export function updateRtmItem(id, data) {
  return authFetch(`${ROOT}/rtm/items/${id}`, { method: 'PUT', body: JSON.stringify(data) })
}

export function getRtmHistory(id) {
  return authFetch(`${ROOT}/rtm/items/${id}/history`)
}

export function getRtmReport() {
  return authFetch(`${ROOT}/rtm/report`)
}
