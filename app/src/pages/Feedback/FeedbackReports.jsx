import { useEffect, useMemo, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { formatDate, listModules, listStatuses, reportSummary } from './api'
import styles from './customer.module.css'
import DateInput from '../../components/DateInput'

const COLORS = ['#2563eb', '#ef4444', '#f59e0b', '#10b981', '#8b5cf6', '#06b6d4']
const FALLBACK_CLOSED = new Set(['Released', 'Closed', 'Not in Scope'])
const FALLBACK_AGING = new Set(['Open', 'In Progress', 'Testing'])
const FALLBACK_STATUS_ORDER = ['Open', 'Clarification Required', 'In Progress', 'Testing', 'Released', 'Closed', 'On Hold', 'Not in Scope']
const PRIORITY_ORDER = ['Critical', 'High', 'Medium', 'Low']
const AGING_ORDER = ['0-7 days', '8-14 days', '15-30 days', '31+ days']
const PAGE_SIZES = [5, 10, 25, 50]

function MiniChart({ data, title, onSelect, selectedLabel, subtitle }) {
  if (!data?.length) {
    return (
      <div>
        <h3>{title}</h3>
        {subtitle ? <p className={styles.hint}>{subtitle}</p> : null}
        <p className={styles.empty}>No data</p>
      </div>
    )
  }
  return (
    <div>
      <h3>{title}</h3>
      {subtitle ? <p className={styles.hint}>{subtitle}</p> : null}
      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="label" tick={{ fontSize: 11 }} interval={0} angle={-20} height={50} />
          <YAxis allowDecimals={false} tick={{ fontSize: 11 }} width={32} />
          <Tooltip />
          <Bar dataKey="count" radius={[4, 4, 0, 0]} maxBarSize={48}>
            {data.map((entry, index) => (
              <Cell
                key={entry.label || index}
                fill={COLORS[index % COLORS.length]}
                opacity={entry.count === 0 || (selectedLabel && selectedLabel !== entry.label) ? 0.45 : 1}
                cursor={entry.count ? 'pointer' : 'default'}
                onClick={() => entry.count && onSelect?.(entry)}
              />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

function agingBucket(days) {
  if (days == null) return null
  if (days <= 7) return '0-7 days'
  if (days <= 14) return '8-14 days'
  if (days <= 30) return '15-30 days'
  return '31+ days'
}

function todayIso() {
  const now = new Date()
  const pad = (value) => String(value).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

function isOverdue(deadline, status, closedStatuses = FALLBACK_CLOSED) {
  if (!deadline) return false
  if (closedStatuses.has(status || 'Open')) return false
  return String(deadline).slice(0, 10) < todayIso()
}

function buildDimensions(agingStatuses) {
  return {
    status: (row) => row.development_status || 'Open',
    priority: (row) => row.priority || 'Medium',
    aging: (row) => agingStatuses.has(row.development_status || 'Open') ? agingBucket(row.aging_days) : null,
    customer: (row) => row.given_by || 'Unknown',
    module: (row) => row.module_name || 'Unknown',
  }
}

function matchingRows(rows, selections, excludedType, dimensions) {
  return rows.filter((row) => Object.entries(selections).every(([type, label]) => (
    type === excludedType || dimensions[type]?.(row) === label
  )))
}

function chartData(rows, type, statusOrder, dimensions) {
  const counts = new Map()
  rows.forEach((row) => {
    const label = dimensions[type](row)
    if (label) counts.set(label, (counts.get(label) || 0) + 1)
  })
  const fixedOrder = type === 'status' ? statusOrder : type === 'priority' ? PRIORITY_ORDER : type === 'aging' ? AGING_ORDER : null
  if (fixedOrder) return fixedOrder.map((label) => ({ label, count: counts.get(label) || 0 }))
  return [...counts].map(([label, count]) => ({ label, count })).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
}

export default function FeedbackReports() {
  const [moduleId, setModuleId] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [deadlineFrom, setDeadlineFrom] = useState('')
  const [deadlineTo, setDeadlineTo] = useState('')
  const [modules, setModules] = useState([])
  const [statusRows, setStatusRows] = useState([])
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [selections, setSelections] = useState({})
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(5)
  const [textPage, setTextPage] = useState(1)
  const [textPageSize, setTextPageSize] = useState(5)
  const [expandedDesc, setExpandedDesc] = useState(() => new Set())
  const [expandedText, setExpandedText] = useState(() => new Set())

  const statusOrder = useMemo(
    () => (statusRows.length ? statusRows.map((row) => row.name) : FALLBACK_STATUS_ORDER),
    [statusRows],
  )
  const closedStatuses = useMemo(
    () => (statusRows.length
      ? new Set(statusRows.filter((row) => row.is_closed).map((row) => row.name))
      : FALLBACK_CLOSED),
    [statusRows],
  )
  const agingStatuses = useMemo(
    () => (statusRows.length
      ? new Set(statusRows.filter((row) => row.counts_toward_aging).map((row) => row.name))
      : FALLBACK_AGING),
    [statusRows],
  )
  const dimensions = useMemo(() => buildDimensions(agingStatuses), [agingStatuses])

  useEffect(() => {
    listModules().then(setModules).catch(() => setModules([]))
    listStatuses().then(setStatusRows).catch(() => setStatusRows([]))
  }, [])

  useEffect(() => {
    const entryInvalid = Boolean(dateFrom && dateTo && dateFrom > dateTo)
    const deadlineInvalid = Boolean(deadlineFrom && deadlineTo && deadlineFrom > deadlineTo)
    if (entryInvalid || deadlineInvalid) {
      setLoading(false)
      setData(null)
      setError(entryInvalid
        ? 'From date must be on or before the to date.'
        : 'Deadline from date must be on or before the to date.')
      return undefined
    }
    setLoading(true)
    setError('')
    let cancelled = false
    reportSummary({
      moduleId: moduleId || undefined,
      dateFrom: dateFrom || undefined,
      dateTo: dateTo || undefined,
      deadlineFrom: deadlineFrom || undefined,
      deadlineTo: deadlineTo || undefined,
    })
      .then((result) => {
        if (cancelled) return
        setData(result)
        setSelections({})
        setPage(1)
        setTextPage(1)
        setExpandedDesc(new Set())
        setExpandedText(new Set())
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || 'Failed to load report')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => { cancelled = true }
  }, [moduleId, dateFrom, dateTo, deadlineFrom, deadlineTo])

  const rows = useMemo(() => data?.details || [], [data])
  const selectedRows = useMemo(() => (
    Object.keys(selections).length ? matchingRows(rows, selections, undefined, dimensions) : (data?.aging || [])
  ), [data, rows, selections, dimensions])
  const detailTotal = selectedRows.length
  const detailPages = Math.max(1, Math.ceil(detailTotal / pageSize) || 1)
  const detailPage = Math.min(page, detailPages)
  const pagedRows = useMemo(() => {
    const start = (detailPage - 1) * pageSize
    return selectedRows.slice(start, start + pageSize)
  }, [selectedRows, detailPage, pageSize])
  const detailFrom = detailTotal === 0 ? 0 : (detailPage - 1) * pageSize + 1
  const detailTo = Math.min(detailPage * pageSize, detailTotal)

  useEffect(() => {
    setPage(1)
    setExpandedDesc(new Set())
  }, [selections, pageSize])

  useEffect(() => {
    if (page > detailPages) setPage(detailPages)
  }, [page, detailPages])

  const survey = data?.survey
  const overall = survey?.overall
  const textAnswers = survey?.text_answers || []
  const textTotal = textAnswers.length
  const textPages = Math.max(1, Math.ceil(textTotal / textPageSize) || 1)
  const textPageSafe = Math.min(textPage, textPages)
  const pagedTextAnswers = useMemo(() => {
    const start = (textPageSafe - 1) * textPageSize
    return textAnswers.slice(start, start + textPageSize)
  }, [textAnswers, textPageSafe, textPageSize])
  const textFrom = textTotal === 0 ? 0 : (textPageSafe - 1) * textPageSize + 1
  const textTo = Math.min(textPageSafe * textPageSize, textTotal)

  useEffect(() => {
    setTextPage(1)
    setExpandedText(new Set())
  }, [textPageSize, moduleId, dateFrom, dateTo, deadlineFrom, deadlineTo])

  useEffect(() => {
    if (textPage > textPages) setTextPage(textPages)
  }, [textPage, textPages])

  const filteredForTotals = useMemo(
    () => matchingRows(rows, selections, undefined, dimensions),
    [rows, selections, dimensions],
  )
  const totals = {
    sent_by_customer: filteredForTotals.length,
    received: filteredForTotals.filter((row) => row.received_date).length,
    resolved: filteredForTotals.filter((row) => closedStatuses.has(row.development_status)).length,
    open: filteredForTotals.filter((row) => !closedStatuses.has(row.development_status)).length,
    overdue: filteredForTotals.filter((row) => isOverdue(row.deadline_date, row.development_status, closedStatuses)).length,
  }
  const charts = useMemo(() => (
    [
      ['status', 'By status'],
      ['priority', 'By priority'],
      ['aging', 'Aging of active feedback'],
      ['customer', 'Raised by'],
      ['module', 'By module'],
    ].map(([type, title]) => ({
      type,
      title,
      data: chartData(matchingRows(rows, selections, type, dimensions), type, statusOrder, dimensions),
    }))
  ), [rows, selections, dimensions, statusOrder])
  const selectChart = (type) => (entry) => {
    setSelections((current) => {
      const next = { ...current }
      if (next[type] === entry.label) delete next[type]
      else next[type] = entry.label
      return next
    })
  }
  const toggleDescription = (id) => {
    setExpandedDesc((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }
  const toggleTextAnswer = (key) => {
    setExpandedText((current) => {
      const next = new Set(current)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  return (
    <div className={styles.page}>
      <div className={styles.head}>
        <h1>Feedback Reports</h1>
        <p>Received, sent by customer, resolved, aging, and deadline of open items.</p>
      </div>
      <div className={styles.actions} style={{ flexWrap: 'wrap', gap: 12 }}>
        <label className={styles.field} style={{ maxWidth: 280, margin: 0 }}>
          <span className={styles.label}>Module</span>
          <select className={styles.control} value={moduleId} onChange={(e) => setModuleId(e.target.value)}>
            <option value="">All modules</option>
            {modules.map((module) => <option key={module.id} value={module.id}>{module.name}</option>)}
          </select>
        </label>
        <label className={styles.field} style={{ maxWidth: 180, margin: 0 }}>
          <span className={styles.label}>From date</span>
          <DateInput className={styles.control} type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
        </label>
        <label className={styles.field} style={{ maxWidth: 180, margin: 0 }}>
          <span className={styles.label}>To date</span>
          <DateInput className={styles.control} type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
        </label>
        <label className={styles.field} style={{ maxWidth: 180, margin: 0 }}>
          <span className={styles.label}>Deadline from</span>
          <DateInput className={styles.control} type="date" value={deadlineFrom} onChange={(e) => setDeadlineFrom(e.target.value)} />
        </label>
        <label className={styles.field} style={{ maxWidth: 180, margin: 0 }}>
          <span className={styles.label}>Deadline to</span>
          <DateInput className={styles.control} type="date" value={deadlineTo} onChange={(e) => setDeadlineTo(e.target.value)} />
        </label>
      </div>
      {error && <div className={styles.err}>{error}</div>}
      <div className={styles.stats}>
        {[
          ['Sent by customer', totals.sent_by_customer],
          ['Received', totals.received],
          ['Resolved', totals.resolved],
          ['Still open', totals.open],
          ['Overdue', totals.overdue],
        ].map(([label, value]) => (
          <div key={label} className={styles.stat}>
            <span>{label}</span>
            <strong>{loading ? '…' : (value || 0)}</strong>
          </div>
        ))}
      </div>
      <div className={styles.charts}>
        {charts.map((chart) => (
          <div className={styles.chart} key={chart.type}>
            <MiniChart data={chart.data} title={chart.title} onSelect={selectChart(chart.type)} selectedLabel={selections[chart.type]} />
          </div>
        ))}
      </div>
      {Object.keys(selections).length > 0 && (
        <div className={styles.activeFilters}>
          <span>Active chart filters:</span>
          {Object.entries(selections).map(([type, label]) => (
            <button type="button" className={styles.filterChip} key={type} onClick={() => setSelections((current) => {
              const next = { ...current }
              delete next[type]
              return next
            })}>
              {label} ×
            </button>
          ))}
          <button type="button" className={styles.btn} onClick={() => setSelections({})}>Clear all</button>
        </div>
      )}
      <h3 style={{ margin: '8px 0 0', fontSize: 14 }}>
        {Object.keys(selections).length ? 'Filtered chart details' : 'Aging detail — Open, In Progress, and Testing'}
      </h3>
      <section className={styles.panel}>
        <div className={styles.toolbarPager} style={{ margin: '0 0 10px', width: '100%' }}>
          <span>{detailTotal === 0 ? 'No rows' : `Showing ${detailFrom}–${detailTo} of ${detailTotal}`}</span>
          <label>
            Rows
            <select
              className={styles.control}
              value={pageSize}
              disabled={loading}
              onChange={(e) => setPageSize(Number(e.target.value))}
            >
              {PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
            </select>
          </label>
          <div className={styles.pagerNav}>
            <button type="button" className={styles.btn} disabled={loading || detailPage <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>
              Previous
            </button>
            <span>Page {detailPage} / {detailPages}</span>
            <button type="button" className={styles.btn} disabled={loading || detailPage >= detailPages} onClick={() => setPage((p) => p + 1)}>
              Next
            </button>
          </div>
        </div>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Serial</th>
                <th>Module</th>
                <th>Raised by</th>
                <th>Priority</th>
                <th>Description</th>
                <th>Status</th>
                <th>Deadline date</th>
                <th>Age (days)</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td className={styles.empty} colSpan={8}>Loading…</td></tr>
              ) : pagedRows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={8}>No feedback for this chart selection</td></tr>
              ) : pagedRows.map((row) => {
                const open = expandedDesc.has(row.id)
                const text = row.description || ''
                return (
                  <tr key={row.id} className={styles.slimRow}>
                    <td>{row.serial_no}</td>
                    <td>{row.module_name}</td>
                    <td>{row.given_by}</td>
                    <td><span className={styles.badge}>{row.priority}</span></td>
                    <td className={styles.descCell}>
                      {text ? (
                        <button
                          type="button"
                          className={`${styles.descToggle} ${open ? styles.descToggleOpen : ''}`}
                          onClick={() => toggleDescription(row.id)}
                          title={open ? 'Collapse description' : 'Show full description'}
                          aria-expanded={open}
                        >
                          {text}
                        </button>
                      ) : '—'}
                    </td>
                    <td><span className={styles.badge}>{row.development_status || 'Open'}</span></td>
                    <td className={isOverdue(row.deadline_date, row.development_status, closedStatuses) ? styles.deadlineOverdue : ''}>
                      {formatDate(row.deadline_date)}
                    </td>
                    <td>{row.aging_days ?? '—'}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>

      <div className={styles.head} style={{ marginTop: 24 }}>
        <h1>Survey ratings</h1>
        <p>From catalogue answers on Feedback Form and App Survey submissions.</p>
      </div>
      <div className={styles.stats}>
        <div className={styles.stat}>
          <span>Overall rating</span>
          <strong>
            {loading ? '…' : (
              overall?.average_percent != null
                ? `${overall.average_percent}%`
                : '—'
            )}
          </strong>
          <span className={styles.hint} style={{ margin: 0 }}>
            {loading ? '' : `${overall?.answer_count || 0} rating answer${(overall?.answer_count || 0) === 1 ? '' : 's'}`}
          </span>
        </div>
      </div>
      <div className={styles.charts}>
        {(survey?.rating_questions || []).map((question) => (
          <div className={styles.chart} key={`rating-${question.question_id}`}>
            <MiniChart
              data={question.chart}
              title={question.title}
              subtitle={
                question.average_percent != null
                  ? `Average ${question.average_percent}% · ${question.answer_count} answer${question.answer_count === 1 ? '' : 's'}`
                  : `${question.answer_count || 0} answers`
              }
            />
          </div>
        ))}
        {(survey?.choice_questions || []).map((question) => (
          <div className={styles.chart} key={`choice-${question.question_id}`}>
            <MiniChart
              data={question.chart}
              title={question.title}
              subtitle={`${question.answer_count || 0} answer${question.answer_count === 1 ? '' : 's'}`}
            />
          </div>
        ))}
      </div>
      {!loading && !(survey?.rating_questions || []).length && !(survey?.choice_questions || []).length && (
        <p className={styles.empty}>No survey answers for this filter.</p>
      )}

      <h3 style={{ margin: '16px 0 0', fontSize: 14 }}>Written answers</h3>
      <section className={styles.panel}>
        <div className={styles.toolbarPager} style={{ margin: '0 0 10px', width: '100%' }}>
          <span>{textTotal === 0 ? 'No rows' : `Showing ${textFrom}–${textTo} of ${textTotal}`}</span>
          <label>
            Rows
            <select
              className={styles.control}
              value={textPageSize}
              disabled={loading}
              onChange={(e) => setTextPageSize(Number(e.target.value))}
            >
              {PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
            </select>
          </label>
          <div className={styles.pagerNav}>
            <button type="button" className={styles.btn} disabled={loading || textPageSafe <= 1} onClick={() => setTextPage((p) => Math.max(1, p - 1))}>
              Previous
            </button>
            <span>Page {textPageSafe} / {textPages}</span>
            <button type="button" className={styles.btn} disabled={loading || textPageSafe >= textPages} onClick={() => setTextPage((p) => p + 1)}>
              Next
            </button>
          </div>
        </div>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Prompt</th>
                <th>Answer</th>
                <th>Date</th>
                <th>Module</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td className={styles.empty} colSpan={4}>Loading…</td></tr>
              ) : pagedTextAnswers.length === 0 ? (
                <tr><td className={styles.empty} colSpan={4}>No written answers for this filter</td></tr>
              ) : pagedTextAnswers.map((row, index) => {
                const key = `${row.date}-${row.module}-${row.prompt}-${index}`
                const open = expandedText.has(key)
                const text = row.answer || ''
                return (
                  <tr key={key} className={styles.slimRow}>
                    <td>{row.prompt}</td>
                    <td className={styles.descCell}>
                      {text ? (
                        <button
                          type="button"
                          className={`${styles.descToggle} ${open ? styles.descToggleOpen : ''}`}
                          onClick={() => toggleTextAnswer(key)}
                          title={open ? 'Collapse answer' : 'Show full answer'}
                          aria-expanded={open}
                        >
                          {text}
                        </button>
                      ) : '—'}
                    </td>
                    <td>{formatDate(row.date)}</td>
                    <td>{row.module || '—'}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}
