import { useCallback, useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { useAuth } from '../../auth/AuthContext'
import { exportBatches, formatDate, formatGivenAt, listBatches, listModules, listRoster, listStatusHistory, listStatuses, normalizeBatchPage } from './api'
import { RemarkTrail } from './StatusHistory'
import { HeadCell, ResizeHandle, useColumnWidths } from './columnResize.jsx'
import HelpGuide from './HelpGuide'
import SurveyCharts from './SurveyCharts'
import MultiSelectFilter, { excludesAllRows, isNoneFilter } from './MultiSelectFilter'
import styles from './customer.module.css'
import DateInput from '../../components/DateInput'

const PAGE_SIZES = [10, 25, 50, 100]
const PRIORITIES = ['Critical', 'High', 'Medium', 'Low']
const FALLBACK_STATUSES = ['Open', 'Clarification Required', 'In Progress', 'Testing', 'Released', 'Closed', 'On Hold', 'Not in Scope']
const LIST_WIDTHS = [88, 180, 168, 150, 110, 320, 150]
const REMARKS_WIDTH = 260
const LIST_HEADERS = [
  { label: 'Sl No', sort: 'serial_no' },
  { label: 'Module', sort: 'module' },
  { label: 'Date & time', sort: 'date' },
  { label: 'Raised by', sort: 'raised_by' },
  { label: 'Priority', sort: 'priority' },
  { label: 'Description' },
  { label: 'Status', sort: 'status' },
]
const SURVEY_TEXT_COLUMNS = [
  { code: 'improvements', field: 'improvements', label: 'Improvement' },
  { code: 'good_features', field: 'good_features', label: 'Good thing' },
  { code: 'shortcomings', field: 'shortcomings', label: 'Shortcomings' },
]
const SURVEY_TEXT_WIDTHS = [240, 240, 260]

function surveyText(row, column) {
  const answer = (row.custom_answers || []).find((entry) => entry.code === column.code)
  const fromAnswer = String(answer?.answer || '').trim()
  if (fromAnswer) return fromAnswer
  const legacy = String(row[column.field] || '').trim()
  return legacy || '—'
}

function entryDate(row) {
  return formatGivenAt(row.feedback_date || row.entry_date || row.submitted_at)
}

function SortableHead({ column, width, sort, order, onSort, onResize }) {
  if (!column.sort) {
    return <HeadCell width={width} onResize={onResize}>{column.label}</HeadCell>
  }
  const active = sort === column.sort
  return (
    <th style={{ width }}>
      <button type="button" className={styles.sortBtn} onClick={() => onSort(column.sort)}>
        {column.label}
        {active && <span className={styles.sortMark}>{order === 'asc' ? '↑' : '↓'}</span>}
      </button>
      <ResizeHandle onPointerDown={onResize} />
    </th>
  )
}

function ToolbarPager({ page, pages, total, pageSize, onPage, onPageSize, loading }) {
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = Math.min(page * pageSize, total)
  return (
    <div className={styles.toolbarPager}>
      <span>{total === 0 ? 'No rows' : `Showing ${from}–${to} of ${total}`}</span>
      <label>
        Rows
        <select
          className={styles.control}
          value={pageSize}
          disabled={loading}
          onChange={(e) => onPageSize(Number(e.target.value))}
        >
          {PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
        </select>
      </label>
      <div className={styles.pagerNav}>
        <button type="button" className={styles.btn} disabled={loading || page <= 1} onClick={() => onPage(page - 1)}>
          Previous
        </button>
        <span>Page {page} / {pages}</span>
        <button type="button" className={styles.btn} disabled={loading || page >= pages} onClick={() => onPage(page + 1)}>
          Next
        </button>
      </div>
    </div>
  )
}

function HelpIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="10" />
      <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
      <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  )
}

export default function CustomerReview({ mineOnly = false } = {}) {
  const { user, isAdmin } = useAuth()
  const showSurveyColumns = !mineOnly && (
    isAdmin || (user?.username || '').trim().toLowerCase() === 'developer_testing'
  )
  const [helpOpen, setHelpOpen] = useState(false)
  const [moduleIds, setModuleIds] = useState([])
  const [modules, setModules] = useState([])
  const [statusNames, setStatusNames] = useState(FALLBACK_STATUSES)
  const [roster, setRoster] = useState([])
  const [rows, setRows] = useState([])
  const [search, setSearch] = useState('')
  const [searchApplied, setSearchApplied] = useState('')
  const [priorityFilters, setPriorityFilters] = useState([])
  const [statusFilters, setStatusFilters] = useState([])
  const [givenByFilters, setGivenByFilters] = useState([])
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [sort, setSort] = useState('serial_no')
  const [order, setOrder] = useState('desc')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [total, setTotal] = useState(0)
  const [pages, setPages] = useState(1)
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState('')
  const [chartsOpen, setChartsOpen] = useState(false)
  const [history, setHistory] = useState({})
  const [historyReady, setHistoryReady] = useState(false)
  const showAdmin = !mineOnly
  const [openNotes, setOpenNotes] = useState(() => new Set())
  const headers = [
    ...LIST_HEADERS.map((column) => (
      !mineOnly && column.label === 'Priority' ? { ...column, label: 'Severity' } : column
    )),
    ...(showAdmin ? [{ label: 'Deadline date', sort: 'deadline' }] : []),
    { label: 'Resolution remarks' },
    ...(showSurveyColumns ? SURVEY_TEXT_COLUMNS.map((column) => ({ label: column.label })) : []),
  ]
  const columns = useColumnWidths(
    showSurveyColumns
      ? 'feedback-list-cols-spoc-notes-end'
      : (showAdmin ? 'feedback-list-cols-spoc-admin' : 'feedback-list-cols-remarks'),
    [
      ...LIST_WIDTHS,
      ...(showAdmin ? [150] : []),
      REMARKS_WIDTH,
      ...(showSurveyColumns ? SURVEY_TEXT_WIDTHS : []),
    ],
  )

  useEffect(() => {
    listModules().then(setModules).catch(() => setModules([]))
    listStatuses()
      .then((rows) => {
        const names = (rows || []).map((row) => row.name)
        setStatusNames(names.length ? names : FALLBACK_STATUSES)
      })
      .catch(() => setStatusNames(FALLBACK_STATUSES))
    listRoster().then(setRoster).catch(() => setRoster([]))
  }, [])

  useEffect(() => {
    const timer = setTimeout(() => {
      setSearchApplied(search.trim())
      setPage(1)
    }, 300)
    return () => clearTimeout(timer)
  }, [search])

  useEffect(() => {
    setPage(1)
  }, [moduleIds, priorityFilters, statusFilters, givenByFilters, dateFrom, dateTo])

  const rangeInvalid = Boolean(dateFrom && dateTo && dateFrom > dateTo)

  const load = useCallback(async () => {
    if (rangeInvalid) {
      setError('Entry from date must be on or before the to date.')
      setRows([])
      setTotal(0)
      setPages(1)
      return
    }
    if (excludesAllRows(moduleIds, priorityFilters, statusFilters, givenByFilters)) {
      setRows([])
      setTotal(0)
      setPages(1)
      setError('')
      setLoading(false)
      return
    }
    setLoading(true)
    setError('')
    try {
      const data = await listBatches({
        module_ids: moduleIds,
        priorities: priorityFilters,
        search: searchApplied || undefined,
        development_statuses: statusFilters,
        given_by_values: givenByFilters,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        source: 'feedback',
        sort,
        order,
        view: 'customer_status',
        page,
        page_size: pageSize,
      })
      const normalized = normalizeBatchPage(data, pageSize)
      setRows(normalized.items)
      setTotal(normalized.total)
      setPages(normalized.pages)
      if (normalized.page !== page) setPage(normalized.page)
    } catch (err) {
      setError(err.message || 'Failed to load feedback')
    } finally {
      setLoading(false)
    }
  }, [moduleIds, priorityFilters, searchApplied, statusFilters, givenByFilters, dateFrom, dateTo, sort, order, page, pageSize, rangeInvalid])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    const ids = rows.map((row) => row.id).filter(Boolean)
    if (!ids.length) {
      setHistory({})
      setHistoryReady(true)
      return undefined
    }
    let cancelled = false
    setHistoryReady(false)
    listStatusHistory(ids)
      .then((data) => {
        if (!cancelled) setHistory(data?.items || {})
      })
      .catch(() => {
        if (!cancelled) setHistory({})
      })
      .finally(() => {
        if (!cancelled) setHistoryReady(true)
      })
    return () => { cancelled = true }
  }, [rows])

  const handleExport = async () => {
    if (rangeInvalid) return
    if (excludesAllRows(moduleIds, priorityFilters, statusFilters, givenByFilters)) {
      setError('No rows match these filters.')
      return
    }
    setExporting(true)
    setError('')
    try {
      await exportBatches({
        source: 'feedback',
        module_ids: moduleIds,
        priorities: priorityFilters,
        search: searchApplied || undefined,
        development_statuses: statusFilters,
        given_by_values: givenByFilters,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        sort,
        order,
      })
    } catch (err) {
      setError(err.message || 'Failed to export feedback')
    } finally {
      setExporting(false)
    }
  }

  const chartFilters = useMemo(() => {
    if (isNoneFilter(moduleIds) || isNoneFilter(givenByFilters)) return { match: 'none' }
    return {
      modules: modules
        .filter((item) => moduleIds.some((id) => String(id) === String(item.id)))
        .map((item) => item.name),
      usernames: givenByFilters,
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
    }
  }, [modules, moduleIds, givenByFilters, dateFrom, dateTo])

  const toggleNote = (key) => {
    setOpenNotes((current) => {
      const next = new Set(current)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const toggleSort = (key) => {
    setPage(1)
    if (sort === key) {
      setOrder((current) => (current === 'asc' ? 'desc' : 'asc'))
      return
    }
    setSort(key)
    setOrder(key === 'serial_no' ? 'desc' : 'asc')
  }

  useEffect(() => {
    if (!helpOpen) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') setHelpOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [helpOpen])

  return (
    <div className={styles.page}>
      <div className={styles.headRow}>
        <div className={styles.head}>
          <h1>{mineOnly ? 'Feedback List' : 'Feedback List-SPOC'}</h1>
          <p>
            {mineOnly
              ? 'Only the feedback you submitted.'
              : 'Feedback entries. Survey charts use the module, raised-by, and entry dates selected below.'}
          </p>
        </div>
        {!mineOnly && (
          <div className={styles.headActions}>
            <button type="button" className={styles.btnPrimary} onClick={() => setChartsOpen(true)}>
              Survey charts
            </button>
            <button type="button" className={styles.btnPrimary} disabled={exporting || rangeInvalid} onClick={handleExport}>
              {exporting ? 'Exporting…' : 'Export Excel'}
            </button>
            <button type="button" className={styles.helpBtn} onClick={() => setHelpOpen(true)} aria-label="Open help">
              <HelpIcon />
              Help
            </button>
          </div>
        )}
      </div>
      {helpOpen && createPortal(
        <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} role="presentation" onClick={() => setHelpOpen(false)}>
          <div
            className={`${styles.modal} ${styles.modalHelp}`}
            role="dialog"
            aria-modal="true"
            aria-labelledby="spoc-help-title"
            onClick={(event) => event.stopPropagation()}
          >
            <div className={styles.modalHead}>
              <div>
                <h2 id="spoc-help-title">Help</h2>
                <p>Short guide for Feedback List-SPOC.</p>
              </div>
              <button type="button" className={styles.btn} onClick={() => setHelpOpen(false)}>Close</button>
            </div>
            <HelpGuide topic="spoc" popup />
          </div>
        </div>,
        document.body,
      )}
      {chartsOpen && <SurveyCharts filters={chartFilters} onClose={() => setChartsOpen(false)} />}
      {error && <div className={styles.err}>{error}</div>}
      <section className={styles.panel}>
        <div className={styles.toolbar}>
          <input className={`${styles.control} ${styles.search}`} type="search" value={search} placeholder="Search observations…" onChange={(e) => setSearch(e.target.value)} />
          <MultiSelectFilter
            label="Modules"
            options={modules.map((module) => ({ value: module.id, label: module.name }))}
            values={moduleIds}
            onChange={setModuleIds}
          />
          {!mineOnly && (
            <MultiSelectFilter
              label="Raised by"
              options={roster.map((person) => ({ value: person.name, label: person.name }))}
              values={givenByFilters}
              onChange={setGivenByFilters}
            />
          )}
          <MultiSelectFilter
            label={mineOnly ? 'Priorities' : 'Severities'}
            options={PRIORITIES}
            values={priorityFilters}
            onChange={setPriorityFilters}
          />
          <MultiSelectFilter
            label="Statuses"
            options={statusNames}
            values={statusFilters}
            onChange={setStatusFilters}
          />
          <label className={styles.dateField}>
            Entry from
            <DateInput className={styles.control} type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
          </label>
          <label className={styles.dateField}>
            Entry to
            <DateInput className={styles.control} type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
          </label>
          <ToolbarPager
            page={page}
            pages={pages}
            total={total}
            pageSize={pageSize}
            loading={loading}
            onPage={setPage}
            onPageSize={(size) => { setPageSize(size); setPage(1) }}
          />
        </div>
        <div className={mineOnly ? styles.tableWrap : `${styles.tableWrap} ${styles.sheetTableWrap} ${styles.manageScroll} ${styles.spocScroll}`}>
          <table className={`${styles.table} ${styles.tableFixed}`} style={{ width: columns.tableWidth }}>
            <colgroup>
              {columns.widths.map((width, index) => <col key={index} style={{ width }} />)}
            </colgroup>
            <thead>
              <tr>
                {headers.map((column, index) => (
                  <SortableHead
                    key={column.label}
                    column={column}
                    width={columns.widths[index]}
                    sort={sort}
                    order={order}
                    onSort={toggleSort}
                    onResize={(event) => columns.startResize(index, event)}
                  />
                ))}
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td className={styles.empty} colSpan={headers.length}>Loading…</td></tr>
              ) : rows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={headers.length}>{mineOnly ? 'You have not submitted any feedback yet.' : 'No feedback submitted yet.'}</td></tr>
              ) : rows.map((row) => (
                <tr key={row.id}>
                  <td>{row.serial_no}</td>
                  <td>{row.module_name || '—'}</td>
                  <td>{entryDate(row)}</td>
                  <td>{row.given_by || row.entered_by || '—'}</td>
                  <td><span className={styles.badge}>{row.priority || '—'}</span></td>
                  <td>{row.description || '—'}</td>
                  <td><span className={styles.badge}>{row.development_status || 'Open'}</span></td>
                  {showAdmin && <td>{formatDate(row.deadline_date)}</td>}
                  <td>
                    <RemarkTrail
                      entries={historyReady && Object.prototype.hasOwnProperty.call(history, String(row.id))
                        ? history[row.id]?.history
                        : undefined}
                      fallback={row.developer_remarks}
                      fallbackStatus={row.development_status}
                    />
                  </td>
                  {showSurveyColumns && SURVEY_TEXT_COLUMNS.map((column) => {
                    const text = surveyText(row, column)
                    const key = `${row.id}:${column.code}`
                    const open = openNotes.has(key)
                    if (text === '—') return <td key={column.code}>—</td>
                    return (
                      <td key={column.code}>
                        <button
                          type="button"
                          className={`${styles.noteToggle} ${open ? styles.noteToggleOpen : ''}`}
                          aria-expanded={open}
                          title={open ? 'Collapse' : 'Show full text'}
                          onClick={() => toggleNote(key)}
                        >
                          {text}
                        </button>
                      </td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}
