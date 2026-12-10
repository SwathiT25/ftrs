// Pure helpers behind the Daily Digest status card and run history (DailyDigest.jsx): what each state means, why a
// run failed in plain words, how the history is filtered and counted. No React, no fetching, so it is unit-tested
// (digestStatus.test.js).

// state values come from the backend's scheduler.build_status.
export const STATE_META = {
  not_configured: { label: 'Not set up', tone: 'muted', text: 'No digest is saved yet.' },
  paused: { label: 'Paused', tone: 'muted', text: 'Paused: nothing will be sent until you resume.' },
  scheduled: { label: 'Scheduled', tone: 'info', text: "Waiting for today's send time." },
  due: { label: 'Running soon', tone: 'info', text: 'The send time has passed; the digest starts within a minute.' },
  retrying: { label: 'Retrying', tone: 'warn', text: 'An attempt failed; the next one is waiting out the retry gap.' },
  sent: { label: 'Done for today', tone: 'good', text: "Today's digest is finished." },
  gave_up: { label: 'Gave up', tone: 'bad', text: "Every attempt for today's send time failed; it tries again at the next one." },
  missed: { label: 'Missed', tone: 'bad', text: "Today's send time passed with nothing sent; it tries again at the next one." },
}

export const stateMeta = (state) => STATE_META[state] || { label: state || 'Unknown', tone: 'muted', text: '' }

// Why a run failed, in words an analyst can act on. `kind` is scheduler.classify_error's category.
const FAILURES = {
  smtp_quota: {
    title: 'Email limit reached',
    hint: 'The sending Gmail account hit its daily limit. It clears by itself; the digest keeps retrying and tries again at the next send time.',
  },
  smtp_auth: {
    title: 'Email login rejected',
    hint: 'The mail server refused the sender password. An admin needs to update the SMTP app password.',
  },
  smtp_transient: {
    title: 'Email server unreachable',
    hint: 'A temporary connection problem with the mail server. It retries automatically.',
  },
  smtp_config: {
    title: 'Email is not configured',
    hint: 'The server has no SMTP settings, so nothing can be sent. An admin needs to set them.',
  },
  smtp_rejected: {
    title: 'Email was rejected',
    hint: 'The mail server refused the message or an address. Check the recipient addresses.',
  },
  llm_unavailable: {
    title: 'Summary service unavailable',
    hint: 'The language model did not answer, so no report was written or sent. It retries automatically.',
  },
  search_unavailable: {
    title: 'Article search unavailable',
    hint: 'The article index could not be searched. It retries automatically.',
  },
  database: {
    title: 'Database unreachable',
    hint: 'The server could not reach its database. It retries automatically.',
  },
  other: {
    title: 'Unexpected error',
    hint: 'Something unexpected stopped the run. The technical detail below can be passed to an admin.',
  },
}

// Rows written before runs recorded a category carry only the raw text; read it the same way the server would.
export function inferFailureKind(error) {
  const t = String(error || '').toLowerCase()
  if (!t) return 'other'
  if (/daily user sending limit|5\.4\.5|quota/.test(t)) return 'smtp_quota'
  if (/\b535\b|authentication|username and password not accepted/.test(t)) return 'smtp_auth'
  if (/llm|summarization/.test(t)) return 'llm_unavailable'
  if (/search failed|opensearch|elasticsearch/.test(t)) return 'search_unavailable'
  if (/timed out|connection (refused|reset|aborted)|temporar/.test(t)) return 'smtp_transient'
  return 'other'
}

/** { title, hint, detail } for a history entry, or null when the run did not fail. */
export function describeFailure(entry) {
  if (!entry || entry.status !== 'failed') return null
  const kind = entry.error_kind && FAILURES[entry.error_kind] ? entry.error_kind : inferFailureKind(entry.error)
  return { kind, ...FAILURES[kind], detail: entry.error || '' }
}

/** One line saying what a finished run did. */
export function describeOutcome(entry) {
  if (!entry) return ''
  if (entry.status === 'sent') return `Sent ${entry.count} article${entry.count === 1 ? '' : 's'}`
  if (entry.status === 'no_results') return 'No matching articles in the 24 hours, so nothing was emailed'
  if (entry.status === 'failed') return describeFailure(entry).title
  return entry.status || ''
}

export const isTest = (entry) => entry?.run_type === 'test'

export const FILTERS = [
  { key: 'all', label: 'All' },
  { key: 'sent', label: 'Sent' },
  { key: 'failed', label: 'Failed' },
  { key: 'no_results', label: 'No matches' },
  { key: 'test', label: 'Tests' },
]

/** How many runs each filter would show. 'sent' / 'failed' / 'no_results' count scheduled runs only; a test send has its own. */
export function historyCounts(history) {
  const out = { all: 0, sent: 0, failed: 0, no_results: 0, test: 0 }
  for (const e of history || []) {
    out.all += 1
    if (isTest(e)) out.test += 1
    else if (e.status in out) out[e.status] += 1
  }
  return out
}

export function filterHistory(history, filter) {
  const list = history || []
  if (!filter || filter === 'all') return list
  if (filter === 'test') return list.filter(isTest)
  return list.filter(e => !isTest(e) && e.status === filter)
}

/** 'a@x.com' or 'a@x.com +2'; '' for a row written before recipients were recorded. */
export function recipientsLabel(entry) {
  const list = entry?.recipients || []
  if (!list.length) return ''
  return list.length === 1 ? list[0] : `${list[0]} +${list.length - 1}`
}

/** 'Test send' for a manual run, 'Attempt 2 of 3' for a scheduled one that recorded its attempt, else ''. */
export function attemptLabel(entry, maxAttempts = 3) {
  if (isTest(entry)) return 'Test send'
  if (entry?.attempt) return `Attempt ${entry.attempt} of ${maxAttempts}`
  return ''
}

/** The "Next run" line of the status card. `fmt(iso)` formats an instant in the page's time zone. */
export function nextRunText(status, fmt) {
  if (!status || !status.configured) return '—'
  switch (status.state) {
    case 'paused': return 'Paused'
    case 'due': return 'Within a minute'
    case 'retrying': return `Retry at ${fmt(status.next_retry_at)} (attempt ${status.attempts_in_slot + 1} of ${status.max_attempts})`
    default: return status.next_run ? fmt(status.next_run) : '—'
  }
}

/** A short plain-English summary of what the digest watches, from the saved settings. */
export function watchingText(settings) {
  if (!settings) return ''
  const parts = []
  const keyword = String(settings.keyword || '').trim()
  if (keyword) parts.push(keyword)
  const topics = (settings.taxonomy_codes || []).length
  if (topics) parts.push(`${topics} taxonomy topic${topics === 1 ? '' : 's'}`)
  const countries = (settings.countries || []).length
  parts.push(countries ? `${countries} countr${countries === 1 ? 'y' : 'ies'}` : 'all countries')
  return parts.join(' · ')
}
