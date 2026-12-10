import { useCallback, useEffect, useMemo, useState } from 'react'
import { useAuth } from '../../auth/AuthContext'
import { formatGivenAt, listModules, listRoster, listSurveys, surveyAnswerText, toProperCase } from './api'
import SurveyCharts from './SurveyCharts'
import styles from './customer.module.css'
import DateInput from '../../components/DateInput'

const PAGE_SIZES = [10, 25, 50]

function groupAnswers(answers) {
  const groups = []
  const byName = new Map()
  ;(answers || []).forEach((answer) => {
    const text = surveyAnswerText(answer)
    if (!text) return
    const name = toProperCase(answer.group || 'App Survey')
    if (!byName.has(name)) {
      const section = { name, items: [] }
      byName.set(name, section)
      groups.push(section)
    }
    byName.get(name).items.push({
      key: answer.question_id,
      label: answer.title || answer.prompt || 'Question',
      detail: answer.title && answer.prompt && answer.title !== answer.prompt ? answer.prompt : '',
      value: text,
    })
  })
  return groups
}

export default function AppSurveyList() {
  const { isAdmin, user } = useAuth()
  const fullAccess = (user?.username || '').trim().toLowerCase() === 'developer_testing'
  const canFilterUsers = isAdmin || fullAccess
  const [modules, setModules] = useState([])
  const [roster, setRoster] = useState([])
  const [rows, setRows] = useState([])
  const [search, setSearch] = useState('')
  const [searchApplied, setSearchApplied] = useState('')
  const [moduleName, setModuleName] = useState('')
  const [raisedBy, setRaisedBy] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [total, setTotal] = useState(0)
  const [pages, setPages] = useState(1)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [chartsOpen, setChartsOpen] = useState(false)

  useEffect(() => {
    listModules().then(setModules).catch(() => setModules([]))
    if (canFilterUsers) listRoster().then(setRoster).catch(() => setRoster([]))
  }, [canFilterUsers])

  useEffect(() => {
    const timer = setTimeout(() => {
      setSearchApplied(search.trim())
      setPage(1)
    }, 300)
    return () => clearTimeout(timer)
  }, [search])

  useEffect(() => {
    setPage(1)
  }, [moduleName, raisedBy, dateFrom, dateTo])

  const rangeInvalid = Boolean(dateFrom && dateTo && dateFrom > dateTo)

  const load = useCallback(async () => {
    if (rangeInvalid) {
      setError('From date must be on or before the to date.')
      setRows([])
      setTotal(0)
      setPages(1)
      return
    }
    setLoading(true)
    setError('')
    try {
      const data = await listSurveys({
        search: searchApplied || undefined,
        module: moduleName || undefined,
        username: raisedBy || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        page,
        page_size: pageSize,
      })
      setRows(data?.items || [])
      setTotal(Number(data?.total) || 0)
      setPages(Number(data?.pages) || 1)
      if (data?.page && data.page !== page) setPage(data.page)
    } catch (err) {
      setError(err.message || 'Failed to load the survey list')
    } finally {
      setLoading(false)
    }
  }, [searchApplied, moduleName, raisedBy, dateFrom, dateTo, page, pageSize, rangeInvalid])

  useEffect(() => { load() }, [load])

  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = Math.min(page * pageSize, total)
  const chartFilters = useMemo(() => ({
    search: searchApplied || undefined,
    module: moduleName || undefined,
    username: raisedBy || undefined,
    date_from: dateFrom || undefined,
    date_to: dateTo || undefined,
  }), [searchApplied, moduleName, raisedBy, dateFrom, dateTo])

  return (
    <div className={styles.page}>
      <div className={styles.head}>
        <div className={styles.headRow}>
          <div>
            <h1>Survey List</h1>
            <p>
              {canFilterUsers
                ? 'Every survey has its own ID. A survey is listed here whether or not it has a feedback entry.'
                : 'Your surveys. Each one keeps its own ID, separate from feedback.'}
            </p>
          </div>
          <button type="button" className={styles.btnPrimary} onClick={() => setChartsOpen(true)}>
            Survey charts
          </button>
        </div>
      </div>
      {chartsOpen && <SurveyCharts filters={chartFilters} onClose={() => setChartsOpen(false)} />}
      {error && <div className={styles.err}>{error}</div>}
      <section className={styles.panel}>
        <div className={styles.toolbar}>
          <input
            className={`${styles.control} ${styles.search}`}
            type="search"
            value={search}
            placeholder="Search ID, user, or answer…"
            onChange={(e) => setSearch(e.target.value)}
          />
          <select className={styles.control} value={moduleName} onChange={(e) => setModuleName(e.target.value)}>
            <option value="">All modules</option>
            {modules.map((module) => <option key={module.id} value={module.name}>{module.name}</option>)}
          </select>
          {canFilterUsers && (
            <select className={styles.control} value={raisedBy} onChange={(e) => setRaisedBy(e.target.value)}>
              <option value="">Raised by</option>
              {roster.map((person) => <option key={person.id} value={person.name}>{person.name}</option>)}
            </select>
          )}
          <label className={styles.dateField}>
            From
            <DateInput className={styles.control} type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
          </label>
          <label className={styles.dateField}>
            To
            <DateInput className={styles.control} type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
          </label>
          <div className={styles.toolbarPager}>
            <span>{total === 0 ? 'No rows' : `Showing ${from}–${to} of ${total}`}</span>
            <label>
              Rows
              <select
                className={styles.control}
                value={pageSize}
                disabled={loading}
                onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1) }}
              >
                {PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
              </select>
            </label>
            <div className={styles.pagerNav}>
              <button type="button" className={styles.btn} disabled={loading || page <= 1} onClick={() => setPage((current) => Math.max(1, current - 1))}>
                Previous
              </button>
              <span>Page {page} / {pages}</span>
              <button type="button" className={styles.btn} disabled={loading || page >= pages} onClick={() => setPage((current) => current + 1)}>
                Next
              </button>
            </div>
          </div>
        </div>
        <div className={styles.surveyColumns}>
          <span>ID</span>
          <span>User</span>
          <span>Date & time</span>
          <span>Module</span>
          <span>Feedback</span>
        </div>
        <div className={styles.panelBody}>
          {loading ? (
            <p className={styles.empty}>Loading…</p>
          ) : rows.length === 0 ? (
            <p className={styles.empty}>No surveys match.</p>
          ) : (
            <div className={styles.surveyStack}>
              {rows.map((row) => {
                const sections = groupAnswers(row.answers)
                return (
                  <details key={row.id} className={styles.surveyCard}>
                    <summary className={styles.surveyCardHead}>
                      <span className={styles.surveyCardId}>ID {row.id}</span>
                      <span className={styles.surveyCardMeta}>{row.username || row.name || '—'}</span>
                      <span className={styles.surveyCardMeta}>{formatGivenAt(row.created_at)}</span>
                      <span className={styles.surveyCardMeta}>{row.page || '—'}</span>
                      <span className={styles.surveyCardMeta}>
                        {row.feedback_serial ? `Feedback ${row.feedback_serial}` : '—'}
                      </span>
                    </summary>
                    {sections.length === 0 ? (
                      <p className={styles.empty}>No answers on this survey.</p>
                    ) : (
                      <div className={styles.surveyBoxGrid}>
                        {sections.map((section) => (
                          <section key={section.name} style={{ display: 'contents' }}>
                            <h3 className={styles.surveyBoxGroup}>{section.name}</h3>
                            {section.items.map((entry) => (
                              <div key={entry.key} className={styles.surveyBox}>
                                <div className={styles.surveyQ}>{entry.label}</div>
                                {entry.detail ? <div className={styles.surveyDetail}>{entry.detail}</div> : null}
                                <div className={styles.surveyA}>{entry.value}</div>
                              </div>
                            ))}
                          </section>
                        ))}
                      </div>
                    )}
                  </details>
                )
              })}
            </div>
          )}
        </div>
      </section>
    </div>
  )
}
