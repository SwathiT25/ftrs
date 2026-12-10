import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { deleteItem, exportBatches, formatGivenAt, getEmailManagement, listBatches, listModules, listRoster, listStatuses, normalizeBatchPage, sourceLabel, surveyAnswerText, toProperCase, updateItem } from './api'
import ImageViewer from './ImageViewer'
import { HeadCell, ResizeHandle, useColumnWidths } from './columnResize.jsx'
import FeedbackForm from './FeedbackForm'
import MeetingNotes from './MeetingNotes'
import MultiSelectFilter, { excludesAllRows } from './MultiSelectFilter'
import styles from './customer.module.css'
import DateInput from '../../components/DateInput'
import { StatusHistoryButton } from './StatusHistory'

const FALLBACK_STATUSES = [
  'Open',
  'Clarification Required',
  'In Progress',
  'Testing',
  'Released',
  'Closed',
  'On Hold',
  'Not in Scope',
]
const PRIORITIES = ['Critical', 'High', 'Medium', 'Low']

const PAGE_SIZES = [5, 10, 25, 50, 100]
const FALLBACK_CLOSED = new Set(['Released', 'Closed', 'Not in Scope'])

const SORTS = [
  { id: 'serial_no', label: 'ID' },
  { id: 'module', label: 'Module' },
  { id: 'date', label: 'Date & time' },
  { id: 'priority', label: 'Severity' },
]

const SOURCE_FILTERS = [
  { value: '', label: 'All sources' },
  { value: 'feedback', label: 'Feedback' },
  { value: 'app_survey', label: 'App Survey' },
  { value: 'meeting_notes', label: 'Meeting Notes' },
]

const ACTIONS_WIDTH = 72
const EXTRA_TOGGLE_WIDTH = 40
const CHECK_WIDTH = 36

const LEGACY_RADIO = [
  ['ease_of_use', 'Ease of use'],
  ['satisfaction', 'Satisfaction'],
  ['found_information', 'Found information'],
  ['source_diversity', 'Source diversity', 5],
  ['source_attribution', 'Source attribution', 5],
  ['factuality', 'Factuality', 5],
  ['event_actor_accuracy', 'Event / actor accuracy', 5],
  ['timeliness', 'Timeliness', 5],
  ['consistency', 'Consistency', 4],
  ['bias_flagging', 'Bias flagging', 5],
  ['structure_clarity', 'Structure and clarity', 5],
  ['completeness_depth', 'Completeness and depth', 5],
  ['confidence_calibration', 'Confidence calibration', 5],
]

const LEGACY_TEXT = [
  ['improvements', 'Improvements'],
  ['good_features', 'Good thing'],
  ['shortcomings', 'Shortcomings'],
]

const EXTRA_COLUMNS = [
  { id: 'raised_by', label: 'Raised by' },
  { id: 'description', label: 'Description' },
  { id: 'images', label: 'Images' },
  { id: 'action_owner', label: 'Action owner' },
  { id: 'development_status', label: 'Development status' },
  { id: 'developer_remarks', label: 'Resolution remarks' },
  { id: 'meeting_date', label: 'Meeting date' },
  { id: 'deadline_date', label: 'Deadline date' },
  { id: 'meeting_remarks', label: 'Meeting remarks' },
  { id: 'save', label: 'Save' },
]
const MANAGE_COLUMNS = [...SORTS, ...EXTRA_COLUMNS]
const MANAGE_WIDTHS = [96, 180, 168, 108, 140, 300, 160, 240, 180, 210, 150, 150, 210, 100]

function leadersFromRoutes(routes) {
  const byName = new Map()
  ;(routes || []).forEach((route) => {
    const name = (route.lead_name || '').trim()
    if (!name) return
    const key = name.toLowerCase()
    if (byName.has(key)) return
    byName.set(key, {
      name,
      to_emails: route.to_emails || [],
      cc_emails: route.cc_emails || [],
    })
  })
  return [...byName.values()].sort((a, b) => a.name.localeCompare(b.name))
}

function leaderFor(leaders, name) {
  const key = (name || '').trim().toLowerCase()
  if (!key) return null
  return leaders.find((leader) => leader.name.toLowerCase() === key) || null
}

function TrashIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 7h16" />
      <path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
      <path d="M7 7l1 13h8l1-13" />
      <path d="M10 11v6M14 11v6" />
    </svg>
  )
}

function MoreFiltersIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor">
      <circle cx="12" cy="5" r="1.6" />
      <circle cx="12" cy="12" r="1.6" />
      <circle cx="12" cy="19" r="1.6" />
    </svg>
  )
}

function ExtraInfoIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor">
      <circle cx="5" cy="12" r="1.6" />
      <circle cx="12" cy="12" r="1.6" />
      <circle cx="19" cy="12" r="1.6" />
    </svg>
  )
}

function ExtraToggleButton({ open, onClick }) {
  return (
    <button
      type="button"
      className={`${styles.iconBtn} ${styles.iconBtnQuiet} ${open ? styles.extraToggleOn : ''}`}
      aria-expanded={open}
      aria-label={open ? 'Hide additional information' : 'Show additional information'}
      title={open ? 'Hide additional information' : 'Show additional information'}
      onClick={onClick}
    >
      <ExtraInfoIcon />
    </button>
  )
}

function SurveyIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="8" y="2" width="8" height="4" rx="1" />
      <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" />
      <path d="M9 12h6M9 16h4" />
    </svg>
  )
}

function optionLabel(option) {
  if (option && typeof option === 'object') return option.label || String(option.value ?? '')
  return String(option ?? '')
}

function isRadioAnswer(answer) {
  return answer?.question_type === 'choice' || answer?.question_type === 'rating'
}

function sectionsFromAnswers(answers) {
  const groups = []
  const byName = new Map()
  ;(answers || []).forEach((answer) => {
    if (!isRadioAnswer(answer)) return
    const value = surveyAnswerText(answer)
    if (!value) return
    const name = toProperCase(answer.group || 'App Survey')
    if (!byName.has(name)) {
      const section = { name, items: [] }
      byName.set(name, section)
      groups.push(section)
    }
    byName.get(name).items.push({
      key: `q-${answer.question_id}`,
      label: answer.title || answer.prompt || 'Question',
      detail: answer.title && answer.prompt && answer.title !== answer.prompt ? answer.prompt : '',
      value,
      answer: String(answer.answer ?? '').trim(),
      options: Array.isArray(answer.options) ? answer.options : [],
    })
  })
  return groups
}

function radioSections(item, remoteAnswers) {
  const fromRemote = sectionsFromAnswers(remoteAnswers)
  if (fromRemote.length) return fromRemote
  const fromItem = sectionsFromAnswers(item.custom_answers)
  if (fromItem.length) return fromItem

  const legacy = []
  LEGACY_RADIO.forEach(([key, label, max]) => {
    const raw = item[key]
    if (raw == null || String(raw).trim() === '') return
    legacy.push({
      key,
      label,
      detail: '',
      value: max ? `${raw} / ${max}` : String(raw),
      answer: String(raw),
      options: [],
    })
  })
  return legacy.length ? [{ name: 'App Survey', items: legacy }] : []
}

function textColumnsFor(rows) {
  const found = []
  const seen = new Set()
  ;(rows || []).forEach((item) => {
    ;(item.custom_answers || []).forEach((answer) => {
      if (answer.question_type !== 'text') return
      const id = `q-${answer.question_id}`
      if (seen.has(id)) return
      const label = (answer.title || answer.prompt || 'Additional information').trim()
      found.push({ id, label: label || 'Additional information', questionId: answer.question_id })
      seen.add(id)
    })
    LEGACY_TEXT.forEach(([key, label]) => {
      if (seen.has(key)) return
      const raw = item[key]
      if (raw == null || String(raw).trim() === '') return
      found.push({ id: key, label, legacy: key })
      seen.add(key)
    })
  })
  return found
}

function extraColumnsFor(rows) {
  const found = textColumnsFor(rows)
  const extras = []
  const used = new Set()
  LEGACY_TEXT.forEach(([key, label]) => {
    const existing = found.find((column) => column.legacy === key || column.id === key)
    if (existing) {
      extras.push(existing)
      used.add(existing.id)
      return
    }
    extras.push({ id: key, label, legacy: key })
    used.add(key)
  })
  found.forEach((column) => {
    if (used.has(column.id)) return
    extras.push(column)
    used.add(column.id)
  })
  return extras
}

function textColumnValue(item, column) {
  if (column.legacy) {
    const raw = item[column.legacy]
    return raw == null || String(raw).trim() === '' ? '—' : String(raw)
  }
  const answer = (item.custom_answers || []).find((entry) => entry.question_id === column.questionId)
  const text = answer ? surveyAnswerText(answer) : ''
  return text || '—'
}

function optionSelected(entry, option) {
  const label = optionLabel(option)
  const raw = String(entry.answer || '').trim()
  if (raw && raw === label) return true
  if (option && typeof option === 'object' && raw === String(option.value)) return true
  return false
}

function hasRelatedSurvey(item) {
  return radioSections(item).length > 0 || textColumnsFor([item]).length > 0
}

function givenBy(item) {
  return (item.given_by || item.entered_by || '').trim()
}

function givenAt(item) {
  return formatGivenAt(item.feedback_date || item.entry_date || item.submitted_at)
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

function SurveyPopup({ item, onClose }) {
  const sections = radioSections(item)
  const who = givenBy(item) || '—'
  const when = givenAt(item)
  const meta = [
    `Feedback ${item.serial_no || item.id}`,
    item.module_name,
  ].filter(Boolean).join(' · ')
  return createPortal(
    <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} role="presentation" onClick={onClose}>
      <div
        className={`${styles.modal} ${styles.modalSurvey}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="survey-popup-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className={styles.modalHead}>
          <div>
            <h2 id="survey-popup-title">App Survey</h2>
            <p>{meta}</p>
            <p className={styles.surveyWho}>Given by {who}</p>
            <p className={styles.surveyWhen}>{when}</p>
          </div>
          <button type="button" className={styles.btn} onClick={onClose}>Close</button>
        </div>
        {sections.length === 0 ? (
          <p className={styles.empty}>No radio answers on this survey.</p>
        ) : (
          <div className={styles.surveyList}>
            {sections.map((section) => (
              <section key={section.name}>
                <h3 className={styles.surveyGroup}>{section.name}</h3>
                {section.items.map((entry) => (
                  <div key={entry.key} className={styles.surveyItem}>
                    <div className={styles.surveyQ}>{entry.label}</div>
                    {entry.detail ? <div className={styles.surveyDetail}>{entry.detail}</div> : null}
                    {entry.options?.length ? (
                      <div className={styles.surveyRadios}>
                        {entry.options.map((option) => {
                          const label = optionLabel(option)
                          const prefix = option && typeof option === 'object' && option.value != null ? `${option.value} – ` : ''
                          return (
                            <label key={`${entry.key}-${label}`} className={styles.surveyRadio}>
                              <input type="radio" checked={optionSelected(entry, option)} readOnly disabled />
                              <span>{prefix}{label}</span>
                            </label>
                          )
                        })}
                      </div>
                    ) : (
                      <div className={styles.surveyA}>{entry.value}</div>
                    )}
                  </div>
                ))}
              </section>
            ))}
          </div>
        )}
      </div>
    </div>,
    document.body,
  )
}

function SortHeader({ id, label, sort, order, onSort, width, onResize }) {
  const active = sort === id
  const mark = !active ? '' : order === 'asc' ? '↑' : '↓'
  return (
    <th style={{ width }}>
      <button type="button" className={styles.sortBtn} onClick={() => onSort(id)} aria-sort={active ? (order === 'asc' ? 'ascending' : 'descending') : 'none'}>
        {label}
        {mark ? <span className={styles.sortMark}>{mark}</span> : null}
      </button>
      <ResizeHandle onPointerDown={onResize} />
    </th>
  )
}

function itemFormFrom(item) {
  return {
    development_status: item.development_status || 'Open',
    action_by_owner: item.action_by_owner || '',
    developer_remarks: item.developer_remarks || '',
    meeting_date: item.meeting_date || '',
    meeting_remarks: item.meeting_clarification || '',
    deadline_date: item.deadline_date || '',
  }
}

export default function ManageFeedback() {
  const [moduleIds, setModuleIds] = useState([])
  const [modules, setModules] = useState([])
  const [statusRows, setStatusRows] = useState([])
  const [rows, setRows] = useState([])
  const [forms, setForms] = useState({})
  const [leaders, setLeaders] = useState([])
  const [loading, setLoading] = useState(false)
  const [savingId, setSavingId] = useState(null)
  const [search, setSearch] = useState('')
  const [searchApplied, setSearchApplied] = useState('')
  const [givenByFilters, setGivenByFilters] = useState([])
  const [roster, setRoster] = useState([])
  const [statusFilters, setStatusFilters] = useState([])
  const [priorityFilters, setPriorityFilters] = useState([])
  const [sourceFilter, setSourceFilter] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [deadlineFrom, setDeadlineFrom] = useState('')
  const [deadlineTo, setDeadlineTo] = useState('')
  const [showDeadline, setShowDeadline] = useState(false)
  const [showExtraInfo, setShowExtraInfo] = useState(false)
  const [hiddenExtras, setHiddenExtras] = useState(() => new Set())
  const [sort, setSort] = useState('serial_no')
  const [surveyRow, setSurveyRow] = useState(null)
  const [imagePreview, setImagePreview] = useState(null)
  const [editRow, setEditRow] = useState(null)
  const [selectedIds, setSelectedIds] = useState(() => new Set())
  const [order, setOrder] = useState('desc')
  const [exporting, setExporting] = useState(false)
  const [meetingNotesOpen, setMeetingNotesOpen] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(5)
  const [total, setTotal] = useState(0)
  const [pages, setPages] = useState(1)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [visibleColumns, setVisibleColumns] = useState(
    () => new Set(MANAGE_COLUMNS.map((column) => column.id)),
  )
  const [columnPickerOpen, setColumnPickerOpen] = useState(false)
  const [tableWidth, setTableWidth] = useState(0)
  const topScrollRef = useRef(null)
  const tableScrollRef = useRef(null)
  const columnPickerRef = useRef(null)
  const columns = useColumnWidths('feedback-manage-cols-when', MANAGE_WIDTHS)

  useEffect(() => {
    const timer = setTimeout(() => {
      setSearchApplied(search.trim())
      setPage(1)
    }, 300)
    return () => clearTimeout(timer)
  }, [search])

  useEffect(() => {
    setPage(1)
  }, [moduleIds, givenByFilters, statusFilters, priorityFilters, sourceFilter, dateFrom, dateTo, deadlineFrom, deadlineTo])

  const entryRangeInvalid = Boolean(dateFrom && dateTo && dateFrom > dateTo)
  const deadlineRangeInvalid = Boolean(deadlineFrom && deadlineTo && deadlineFrom > deadlineTo)
  const rangeInvalid = entryRangeInvalid || deadlineRangeInvalid
  const rangeError = entryRangeInvalid
    ? 'Entry from date must be on or before the to date.'
    : deadlineRangeInvalid
      ? 'Deadline from date must be on or before the to date.'
      : ''
  const extraColumns = extraColumnsFor(rows)
  const hasExtraColumns = extraColumns.length > 0
  const isColumnVisible = (id) => visibleColumns.has(id)
  const isExtraVisible = (id) => showExtraInfo && !hiddenExtras.has(id)
  const visibleExtraCount = extraColumns.filter((column) => isExtraVisible(column.id)).length
  const visibleColumnCount = MANAGE_COLUMNS.filter((column) => isColumnVisible(column.id)).length + visibleExtraCount
  const pickerTotal = MANAGE_COLUMNS.length + extraColumns.length
  const tableColumnCount = visibleColumnCount + 2 + (hasExtraColumns ? 1 : 0)
  const visibleTableWidth = MANAGE_COLUMNS.reduce(
    (totalWidth, column, index) => totalWidth + (isColumnVisible(column.id) ? columns.widths[index] : 0),
    ACTIONS_WIDTH + CHECK_WIDTH + visibleExtraCount * 220 + (hasExtraColumns ? EXTRA_TOGGLE_WIDTH : 0),
  )
  const pageIds = rows.map((item) => item.id)
  const selectedOnPage = pageIds.filter((id) => selectedIds.has(id))
  const allPageSelected = pageIds.length > 0 && selectedOnPage.length === pageIds.length
  const somePageSelected = selectedOnPage.length > 0 && !allPageSelected
  const hasFilters = Boolean(
    search || moduleIds.length || givenByFilters.length || statusFilters.length || priorityFilters.length || sourceFilter || dateFrom || dateTo || deadlineFrom || deadlineTo,
  )
  const toggleExtraInfo = () => setShowExtraInfo((open) => !open)

  const toggleSelected = (id) => {
    setSelectedIds((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const togglePageSelected = () => {
    setSelectedIds((current) => {
      const next = new Set(current)
      if (allPageSelected) pageIds.forEach((id) => next.delete(id))
      else pageIds.forEach((id) => next.add(id))
      return next
    })
  }

  const clearFilters = () => {
    setSearch('')
    setSearchApplied('')
    setModuleIds([])
    setGivenByFilters([])
    setStatusFilters([])
    setPriorityFilters([])
    setSourceFilter('')
    setDateFrom('')
    setDateTo('')
    setDeadlineFrom('')
    setDeadlineTo('')
    setShowDeadline(false)
    setPage(1)
  }
  const pickerColumns = []
  MANAGE_COLUMNS.forEach((column) => {
    pickerColumns.push(column)
    if (column.id === 'description') extraColumns.forEach((extra) => pickerColumns.push(extra))
  })
  const pickerChecked = (column) => {
    const extra = Boolean(column.questionId || column.legacy)
    return extra ? !hiddenExtras.has(column.id) : isColumnVisible(column.id)
  }
  const allColumnsChecked = pickerColumns.length > 0 && pickerColumns.every(pickerChecked)
  const someColumnsChecked = pickerColumns.some(pickerChecked)
  const selectAllColumns = () => {
    setVisibleColumns(new Set(MANAGE_COLUMNS.map((column) => column.id)))
    setHiddenExtras(new Set())
    setShowExtraInfo(true)
  }

  const toggleColumn = (id) => {
    setVisibleColumns((current) => {
      const next = new Set(current)
      if (next.has(id)) {
        if (next.size === 1) return current
        next.delete(id)
      } else {
        next.add(id)
      }
      return next
    })
  }

  const filters = {
    view: 'vendor',
    module_ids: moduleIds,
    given_by_values: givenByFilters,
    priorities: priorityFilters,
    source: sourceFilter || undefined,
    search: searchApplied || undefined,
    development_statuses: statusFilters,
    date_from: dateFrom || undefined,
    date_to: dateTo || undefined,
    deadline_from: deadlineFrom || undefined,
    deadline_to: deadlineTo || undefined,
    sort,
    order,
  }

  const load = useCallback(async () => {
    if (rangeError) {
      setError(rangeError)
      setRows([])
      setTotal(0)
      setPages(1)
      return
    }
    if (excludesAllRows(moduleIds, givenByFilters, statusFilters, priorityFilters)) {
      setRows([])
      setForms({})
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
        view: 'vendor',
        module_ids: moduleIds,
        given_by_values: givenByFilters,
        priorities: priorityFilters,
        source: sourceFilter || undefined,
        search: searchApplied || undefined,
        development_statuses: statusFilters,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        deadline_from: deadlineFrom || undefined,
        deadline_to: deadlineTo || undefined,
        sort,
        order,
        page,
        page_size: pageSize,
      })
      const normalized = normalizeBatchPage(data, pageSize)
      const items = normalized.items
      setRows(items)
      setTotal(normalized.total)
      setPages(normalized.pages)
      if (normalized.page !== page) setPage(normalized.page)
      const next = {}
      items.forEach((item) => { next[item.id] = itemFormFrom(item) })
      setForms(next)
    } catch (err) {
      setError(err.message || 'Failed to load feedback')
    } finally {
      setLoading(false)
    }
  }, [moduleIds, givenByFilters, priorityFilters, sourceFilter, searchApplied, statusFilters, dateFrom, dateTo, deadlineFrom, deadlineTo, rangeError, sort, order, page, pageSize])

  useEffect(() => {
    const viewport = tableScrollRef.current
    const table = viewport?.querySelector('table')
    if (!viewport || !table) return undefined
    const updateWidth = () => setTableWidth(table.scrollWidth)
    updateWidth()
    const observer = new ResizeObserver(updateWidth)
    observer.observe(table)
    observer.observe(viewport)
    return () => observer.disconnect()
  }, [rows, columns.tableWidth, visibleColumns, visibleExtraCount, hasExtraColumns])

  const syncFromTop = () => {
    if (topScrollRef.current && tableScrollRef.current) {
      tableScrollRef.current.scrollLeft = topScrollRef.current.scrollLeft
    }
  }

  const syncFromTable = () => {
    if (topScrollRef.current && tableScrollRef.current) {
      topScrollRef.current.scrollLeft = tableScrollRef.current.scrollLeft
    }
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

  const handleExport = async () => {
    const selected = [...selectedIds]
    if (!selected.length && rangeInvalid) {
      setError(rangeError)
      return
    }
    if (!selected.length && excludesAllRows(moduleIds, givenByFilters, statusFilters, priorityFilters)) {
      setError('No rows match these filters.')
      return
    }
    setExporting(true)
    setError('')
    try {
      if (selected.length) {
        await exportBatches({ item_ids: selected.join(','), sort, order })
      } else {
        await exportBatches(filters)
      }
    } catch (err) {
      setError(err.message || 'Failed to export')
    } finally {
      setExporting(false)
    }
  }

  const feedbackStatusRows = statusRows.filter((row) => row.applies_to_feedback !== false)
  const statusNames = statusRows.length
    ? feedbackStatusRows.map((row) => row.name)
    : FALLBACK_STATUSES
  const closedStatuses = statusRows.length
    ? new Set(statusRows.filter((row) => row.is_closed).map((row) => row.name))
    : FALLBACK_CLOSED

  useEffect(() => { load() }, [load])
  useEffect(() => {
    listModules().then(setModules).catch(() => setModules([]))
    listStatuses().then(setStatusRows).catch(() => setStatusRows([]))
    listRoster().then(setRoster).catch(() => setRoster([]))
    getEmailManagement()
      .then((data) => setLeaders(leadersFromRoutes(data.routes)))
      .catch(() => setLeaders([]))
  }, [])
  useEffect(() => {
    if (!columnPickerOpen) return undefined
    const onPointerDown = (event) => {
      if (columnPickerRef.current && !columnPickerRef.current.contains(event.target)) {
        setColumnPickerOpen(false)
      }
    }
    const onKey = (event) => {
      if (event.key === 'Escape') setColumnPickerOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [columnPickerOpen])

  const setField = (itemId, field, value) => {
    setForms((prev) => ({ ...prev, [itemId]: { ...(prev[itemId] || {}), [field]: value } }))
  }

  const saveItem = async (item) => {
    const form = forms[item.id]
    if (!form) return
    const statusMeta = statusRows.find((row) => row.name === form.development_status)
    if (statusMeta?.deadline_mandatory && !String(form.deadline_date || '').trim()) {
      setError(`Deadline date is required for status "${form.development_status}"`)
      setMessage('')
      return
    }
    if (statusMeta?.resolution_remarks_required && !String(form.developer_remarks || '').trim()) {
      setError(`Resolution remarks are required for status "${form.development_status}"`)
      setMessage('')
      return
    }
    setSavingId(item.id)
    setError('')
    setMessage('')
    const payload = {
      developer_remarks: form.developer_remarks || null,
      action_by_owner: form.action_by_owner || null,
      development_status: form.development_status,
      meeting_date: form.meeting_date || null,
      meeting_clarification: form.meeting_remarks || '',
      deadline_date: form.deadline_date || null,
    }
    try {
      await updateItem(item.batch_id || item.id, item.id, payload)
      // Patch the saved row in place — do not call load(), which replaces the
      // table with "Loading…" and drops focus/cursor from the fields being edited.
      setRows((prev) => prev.map((row) => (
        row.id === item.id
          ? {
              ...row,
              developer_remarks: payload.developer_remarks,
              action_by_owner: payload.action_by_owner,
              development_status: payload.development_status,
              meeting_date: payload.meeting_date,
              meeting_clarification: payload.meeting_clarification,
              deadline_date: payload.deadline_date,
            }
          : row
      )))
      setMessage('Row saved.')
    } catch (err) {
      setError(err.message || 'Failed to save row')
    } finally {
      setSavingId(null)
    }
  }

  useEffect(() => {
    if (!surveyRow && !editRow) return undefined
    const onKey = (event) => {
      if (event.key !== 'Escape') return
      if (editRow) setEditRow(null)
      else setSurveyRow(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [surveyRow, editRow])

  const handleDelete = async (row) => {
    if (!window.confirm(`Delete observation #${row.serial_no || row.id}?`)) return
    try {
      await deleteItem(row.batch_id || row.id, row.id)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to delete')
    }
  }

  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = Math.min(page * pageSize, total)

  return (
    <div className={styles.page}>
      <div className={`${styles.head} ${styles.stickyPageHead}`}>
        <h1>Manage Feedback</h1>
        <p>Update each observation’s owner, development status, deadline, remarks, and meeting details.</p>
      </div>
      {message && <div className={styles.ok}>{message}</div>}
      {error && <div className={styles.err}>{error}</div>}
      <section className={styles.panel}>
        <div className={`${styles.toolbar} ${styles.manageToolbar}`}>
          <div className={styles.toolbarRow}>
          <input className={`${styles.control} ${styles.search}`} type="search" value={search} placeholder="Search observations…" onChange={(e) => setSearch(e.target.value)} />
          <MultiSelectFilter
            label="Modules"
            options={modules.map((module) => ({ value: module.id, label: module.name }))}
            values={moduleIds}
            onChange={setModuleIds}
          />
          <MultiSelectFilter
            label="Raised by"
            options={roster.map((person) => ({ value: person.name, label: person.name }))}
            values={givenByFilters}
            onChange={setGivenByFilters}
          />
          <MultiSelectFilter
            label="Statuses"
            options={statusNames}
            values={statusFilters}
            onChange={setStatusFilters}
          />
          <MultiSelectFilter
            label="Severities"
            options={PRIORITIES}
            values={priorityFilters}
            onChange={setPriorityFilters}
          />
          <label className={styles.dateField}>
            Source
            <select
              className={styles.control}
              value={sourceFilter}
              onChange={(e) => setSourceFilter(e.target.value)}
            >
              {SOURCE_FILTERS.map((option) => (
                <option key={option.value || 'all'} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <div ref={columnPickerRef} className={styles.columnPicker}>
            <button
              type="button"
              className={styles.btn}
              aria-expanded={columnPickerOpen}
              aria-haspopup="listbox"
              onClick={() => setColumnPickerOpen((open) => !open)}
            >
              Column filter ({visibleColumnCount}/{pickerTotal})
            </button>
            {columnPickerOpen ? (
              <div className={styles.columnPickerMenu} role="listbox" aria-label="Visible columns" aria-multiselectable="true">
                <label className={styles.columnPickerAll}>
                  <input
                    type="checkbox"
                    checked={allColumnsChecked}
                    ref={(node) => {
                      if (node) node.indeterminate = !allColumnsChecked && someColumnsChecked
                    }}
                    onChange={() => {
                      if (!allColumnsChecked) selectAllColumns()
                    }}
                  />
                  <span>Select all</span>
                </label>
                {pickerColumns.map((column) => {
                  const extra = Boolean(column.questionId || column.legacy)
                  const checked = extra ? !hiddenExtras.has(column.id) : isColumnVisible(column.id)
                  return (
                    <label key={column.id}>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!extra && visibleColumnCount === 1 && checked}
                        onChange={() => {
                          if (!extra) {
                            toggleColumn(column.id)
                            return
                          }
                          setHiddenExtras((current) => {
                            const next = new Set(current)
                            if (next.has(column.id)) {
                              next.delete(column.id)
                              setShowExtraInfo(true)
                            } else {
                              next.add(column.id)
                            }
                            return next
                          })
                        }}
                      />
                      <span>{column.label}</span>
                    </label>
                  )
                })}
              </div>
            ) : null}
          </div>
          <button
            type="button"
            className={styles.btn}
            disabled={!hasFilters}
            onClick={clearFilters}
          >
            Clear filters
          </button>
          <button type="button" className={styles.btnPrimary} disabled={exporting || (!selectedIds.size && rangeInvalid)} onClick={handleExport}>
            {exporting ? 'Exporting…' : selectedIds.size ? `Export Excel (${selectedIds.size})` : 'Export Excel'}
          </button>
          <button
            type="button"
            className={styles.btn}
            onClick={() => setMeetingNotesOpen(true)}
          >
            Meeting Notes
          </button>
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
              <button type="button" className={styles.btn} disabled={loading || page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>
                Previous
              </button>
              <span>Page {page} / {pages}</span>
              <button type="button" className={styles.btn} disabled={loading || page >= pages} onClick={() => setPage((p) => p + 1)}>
                Next
              </button>
            </div>
          </div>
          </div>
          <div className={styles.toolbarRow}>
            <div className={styles.dateBox}>
              <label className={styles.dateField}>
                Entry from
                <DateInput className={styles.control} type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
              </label>
              <label className={styles.dateField}>
                Entry to
                <DateInput className={styles.control} type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
              </label>
            </div>
            <button
              type="button"
              className={`${styles.moreBtn} ${(showDeadline || deadlineFrom || deadlineTo) ? styles.moreBtnOn : ''}`}
              aria-expanded={showDeadline}
              aria-label={showDeadline ? 'Hide deadline filters' : 'Show deadline filters'}
              title={showDeadline ? 'Hide deadline filters' : 'Show deadline filters'}
              onClick={() => setShowDeadline((open) => !open)}
            >
              <MoreFiltersIcon />
            </button>
            {showDeadline && (
              <div className={styles.dateBox}>
                <label className={styles.dateField}>
                  Deadline from
                  <DateInput className={styles.control} type="date" value={deadlineFrom} onChange={(e) => setDeadlineFrom(e.target.value)} />
                </label>
                <label className={styles.dateField}>
                  Deadline to
                  <DateInput className={styles.control} type="date" value={deadlineTo} onChange={(e) => setDeadlineTo(e.target.value)} />
                </label>
              </div>
            )}
          </div>
        </div>
        <div
          ref={topScrollRef}
          className={`${styles.topScrollbar} ${styles.manageScroll}`}
          onScroll={syncFromTop}
          aria-label="Horizontal table scrollbar"
        >
          <div style={{ width: tableWidth }} />
        </div>
        <div
          ref={tableScrollRef}
          className={`${styles.tableWrap} ${styles.sheetTableWrap} ${styles.manageScroll}`}
          onScroll={syncFromTable}
        >
          <table className={`${styles.table} ${styles.tableFixed}`} style={{ width: visibleTableWidth }}>
            <colgroup>
              <col style={{ width: CHECK_WIDTH }} />
              {MANAGE_COLUMNS.map((column, index) => (
                <Fragment key={column.id}>
                  {isColumnVisible(column.id) ? <col style={{ width: columns.widths[index] }} /> : null}
                  {column.id === 'description' && hasExtraColumns ? <col style={{ width: EXTRA_TOGGLE_WIDTH }} /> : null}
                  {column.id === 'description' && extraColumns.filter((extra) => isExtraVisible(extra.id)).map((extra) => (
                    <col key={extra.id} style={{ width: 220 }} />
                  ))}
                </Fragment>
              ))}
              <col style={{ width: ACTIONS_WIDTH }} />
            </colgroup>
            <thead>
              <tr>
                <th className={styles.checkHead} style={{ width: CHECK_WIDTH }}>
                  <input
                    type="checkbox"
                    checked={allPageSelected}
                    ref={(node) => {
                      if (node) node.indeterminate = somePageSelected
                    }}
                    aria-label="Select all on this page"
                    onChange={togglePageSelected}
                    disabled={loading || rows.length === 0}
                  />
                </th>
                {SORTS.map((column, index) => isColumnVisible(column.id) ? (
                  <SortHeader
                    key={column.id}
                    id={column.id}
                    label={column.label}
                    sort={sort}
                    order={order}
                    onSort={toggleSort}
                    width={columns.widths[index]}
                    onResize={(event) => columns.startResize(index, event)}
                  />
                ) : null)}
                {EXTRA_COLUMNS.map((column, offset) => (
                  <Fragment key={column.id}>
                    {isColumnVisible(column.id) ? (
                      column.id === 'deadline_date' ? (
                        <SortHeader
                          id="deadline"
                          label={column.label}
                          sort={sort}
                          order={order}
                          onSort={toggleSort}
                          width={columns.widths[SORTS.length + offset]}
                          onResize={(event) => columns.startResize(SORTS.length + offset, event)}
                        />
                      ) : (
                        <HeadCell
                          width={columns.widths[SORTS.length + offset]}
                          onResize={(event) => columns.startResize(SORTS.length + offset, event)}
                        >
                          {column.label}
                        </HeadCell>
                      )
                    ) : null}
                    {column.id === 'description' && hasExtraColumns ? (
                      <th className={styles.extraToggleHead} style={{ width: EXTRA_TOGGLE_WIDTH }}>
                        <ExtraToggleButton open={showExtraInfo} onClick={toggleExtraInfo} />
                      </th>
                    ) : null}
                    {column.id === 'description' && extraColumns.filter((extra) => isExtraVisible(extra.id)).map((extra) => (
                      <th key={extra.id} style={{ width: 220 }}>{extra.label}</th>
                    ))}
                  </Fragment>
                ))}
                <th className={styles.actionsHead} style={{ width: ACTIONS_WIDTH }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td className={styles.empty} colSpan={tableColumnCount}>Loading…</td></tr>
              ) : rows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={tableColumnCount}>No observations match.</td></tr>
              ) : rows.map((item) => {
                const form = forms[item.id] || itemFormFrom(item)
                const leader = leaderFor(leaders, form.action_by_owner)
                return (
                  <tr key={item.id}>
                    <td className={styles.checkCell}>
                      <input
                        type="checkbox"
                        checked={selectedIds.has(item.id)}
                        aria-label={`Select observation ${item.serial_no || item.id}`}
                        onChange={() => toggleSelected(item.id)}
                      />
                    </td>
                    {isColumnVisible('serial_no') && <td className={styles.slCell}>
                      <button
                        type="button"
                        className={styles.idLink}
                        onClick={() => setEditRow(item)}
                      >
                        {item.serial_no || item.id}
                      </button>
                      {item.source && item.source !== 'feedback' ? (
                        <span className={styles.badge} title={item.meeting_note_id ? `From meeting note #${item.meeting_note_id}` : undefined}>
                          {sourceLabel(item.source)}
                        </span>
                      ) : null}
                      {hasRelatedSurvey(item) && (
                        <button
                          type="button"
                          className={`${styles.iconBtn} ${styles.iconBtnQuiet}`}
                          aria-label={`View app survey for feedback ${item.serial_no || item.id}`}
                          title="App Survey"
                          onClick={() => setSurveyRow(item)}
                        >
                          <SurveyIcon />
                        </button>
                      )}
                    </td>}
                    {isColumnVisible('module') && <td>{item.module_name || '—'}</td>}
                    {isColumnVisible('date') && <td className={styles.whenCell}>{givenAt(item)}</td>}
                    {isColumnVisible('priority') && <td><span className={styles.badge}>{item.priority}</span></td>}
                    {isColumnVisible('raised_by') && <td>{item.given_by || '—'}</td>}
                    {isColumnVisible('description') && <td>{item.description}</td>}
                    {hasExtraColumns ? (
                      <td className={styles.extraToggleCell}>
                        <ExtraToggleButton open={showExtraInfo} onClick={toggleExtraInfo} />
                      </td>
                    ) : null}
                    {extraColumns.filter((extra) => isExtraVisible(extra.id)).map((extra) => (
                      <td key={extra.id}>{textColumnValue(item, extra)}</td>
                    ))}
                    {isColumnVisible('images') && <td>
                      {(item.images || []).length ? item.images.map((img) => (
                        <button key={img.id} type="button" className={styles.linkish} onClick={() => setImagePreview(img)}>{img.original_filename}</button>
                      )) : '—'}
                    </td>}
                    {isColumnVisible('action_owner') && <td>
                      <select className={styles.control} value={form.action_by_owner} onChange={(e) => setField(item.id, 'action_by_owner', e.target.value)}>
                        <option value="">Select leader</option>
                        {leaders.map((leader) => <option key={leader.name} value={leader.name}>{leader.name}</option>)}
                        {form.action_by_owner && !leaderFor(leaders, form.action_by_owner) ? (
                          <option value={form.action_by_owner}>{form.action_by_owner}</option>
                        ) : null}
                      </select>
                      {leader ? (
                        <div className={styles.ownerMap}>
                          To: {leader.to_emails.join(', ') || '—'}
                          <br />
                          CC: {leader.cc_emails.join(', ') || '—'}
                        </div>
                      ) : null}
                    </td>}
                    {isColumnVisible('development_status') && <td>
                      <select className={styles.control} value={form.development_status} onChange={(e) => setField(item.id, 'development_status', e.target.value)}>
                        {(statusNames.includes(form.development_status)
                          ? statusNames
                          : [...statusNames, form.development_status].filter(Boolean)
                        ).map((status) => <option key={status} value={status}>{status}</option>)}
                      </select>
                    </td>}
                    {isColumnVisible('developer_remarks') && (
                      <td>
                        <div className={styles.remarksField}>
                          <StatusHistoryButton itemId={item.id} />
                          <textarea className={styles.area} value={form.developer_remarks} onChange={(e) => setField(item.id, 'developer_remarks', e.target.value)} />
                        </div>
                      </td>
                    )}
                    {isColumnVisible('meeting_date') && <td><DateInput className={styles.control} type="date" value={form.meeting_date || ''} onChange={(e) => setField(item.id, 'meeting_date', e.target.value)} /></td>}
                    {isColumnVisible('deadline_date') && <td>
                      <DateInput
                        className={`${styles.control} ${isOverdue(form.deadline_date, form.development_status, closedStatuses) ? styles.deadlineOverdue : ''}`}
                        type="date"
                        lang="en-GB"
                        value={form.deadline_date || ''}
                        title={isOverdue(form.deadline_date, form.development_status, closedStatuses) ? 'Past the deadline' : 'Deadline date'}
                        onChange={(e) => setField(item.id, 'deadline_date', e.target.value)}
                      />
                    </td>}
                    {isColumnVisible('meeting_remarks') && <td><textarea className={styles.area} value={form.meeting_remarks} onChange={(e) => setField(item.id, 'meeting_remarks', e.target.value)} /></td>}
                    {isColumnVisible('save') && <td>
                      <button type="button" className={styles.btnPrimary} disabled={savingId === item.id} onClick={() => saveItem(item)}>
                        {savingId === item.id ? 'Saving…' : 'Save'}
                      </button>
                    </td>}
                    <td className={styles.actionsCell}>
                      <div className={styles.rowActions}>
                        <button
                          type="button"
                          className={styles.iconBtn}
                          aria-label={`Delete observation ${item.serial_no || item.id}`}
                          title="Delete"
                          onClick={() => handleDelete(item)}
                        >
                          <TrashIcon />
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>
      {surveyRow ? <SurveyPopup item={surveyRow} onClose={() => setSurveyRow(null)} /> : null}
      {imagePreview ? (
        <ImageViewer
          url={imagePreview.url}
          name={imagePreview.original_filename}
          onClose={() => setImagePreview(null)}
        />
      ) : null}
      {editRow ? (
        <FeedbackForm
          editItem={editRow}
          onClose={() => setEditRow(null)}
          onSubmitted={() => {
            setEditRow(null)
            load()
          }}
        />
      ) : null}
      {meetingNotesOpen ? (
        <MeetingNotes asPopup onClose={() => setMeetingNotesOpen(false)} />
      ) : null}
    </div>
  )
}
