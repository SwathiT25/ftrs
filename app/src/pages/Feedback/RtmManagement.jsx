import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import DateInput from '../../components/DateInput'
import {
  archiveRtmPhase,
  createRtmItem,
  createRtmPhase,
  exportRtmItems,
  formatDate,
  getRtmHistory,
  getRtmReport,
  indiaToday,
  listRtmItems,
  listRtmPhases,
  listStatuses,
  updateRtmItem,
  updateRtmPhase,
} from './api'
import { ResizeHandle, useColumnWidths } from './columnResize'
import MultiSelectFilter, { excludesAllRows } from './MultiSelectFilter'
import { StatusHistoryButton } from './StatusHistory'
import styles from './customer.module.css'

const PAGE_SIZES = [10, 25, 50, 100]
const VISIBLE_KEY = 'rtm-visible-columns'
const ORDER_KEY = 'rtm-column-order'
const WIDTH_KEY = 'rtm-column-widths'

const COLUMNS = [
  { id: 'rtm_no', label: 'RTM #', width: 88, sort: 'rtm_no' },
  { id: 'rsqr_ref', label: 'RSQR ref', width: 120 },
  { id: 'feature', label: 'Feature / capability', width: 240, sort: 'feature' },
  { id: 'category', label: 'Category', width: 100, sort: 'category' },
  { id: 'requirement_text', label: 'Requirement', width: 280 },
  { id: 'delivery_notes', label: 'Delivery notes', width: 280 },
  { id: 'phase', label: 'Phase', width: 120, sort: 'phase' },
  { id: 'development_status', label: 'Status', width: 160, sort: 'status' },
  { id: 'status_started_on', label: 'Status start', width: 150, sort: 'started' },
  { id: 'deadline_date', label: 'Deadline', width: 150, sort: 'deadline' },
  { id: 'developer_remarks', label: 'Developer remarks', width: 240 },
  { id: 'general_remarks', label: 'General remarks', width: 240 },
  { id: 'test_cases', label: 'Test cases', width: 200 },
  { id: 'history', label: 'History', width: 80 },
]

const EMPTY_ITEM = {
  rtm_no: '',
  rsqr_ref: '',
  feature: '',
  category: '',
  requirement_text: '',
  delivery_notes: '',
  phase_id: '',
  development_status: 'Open',
  status_started_on: '',
  deadline_date: '',
  developer_remarks: '',
  general_remarks: '',
  test_cases: '',
}

const EMPTY_PHASE = { code: '', name: '', description: '', status: 'active', sort_order: 0 }

function readOrder() {
  const known = COLUMNS.map((column) => column.id)
  try {
    const saved = JSON.parse(localStorage.getItem(ORDER_KEY) || 'null')
    if (Array.isArray(saved)) {
      const picked = saved
        .map((id) => (id === 'days_to_complete' ? 'test_cases' : id))
        .filter((id) => known.includes(id))
      const seen = new Set()
      const unique = picked.filter((id) => (seen.has(id) ? false : seen.add(id)))
      const missing = known.filter((id) => !unique.includes(id))
      for (const id of missing) {
        const at = id === 'test_cases' ? unique.indexOf('history') : -1
        if (at >= 0) unique.splice(at, 0, id)
        else unique.push(id)
      }
      if (unique.length) return unique
    }
  } catch {
    /* keep the default order */
  }
  return known
}

function moveColumn(order, fromId, toId) {
  if (!fromId || !toId || fromId === toId) return order
  const next = order.filter((id) => id !== fromId)
  const index = next.indexOf(toId)
  if (index < 0) return order
  next.splice(index, 0, fromId)
  return next
}

function readVisible() {
  try {
    const saved = JSON.parse(localStorage.getItem(VISIBLE_KEY) || 'null')
    const seen = localStorage.getItem('rtm-test-cases-seen') === '1'
    if (Array.isArray(saved) && saved.length) {
      const known = new Set(COLUMNS.map((column) => column.id))
      const picked = saved
        .map((id) => (id === 'days_to_complete' ? 'test_cases' : id))
        .filter((id) => known.has(id))
      if (!seen && !picked.includes('test_cases')) picked.push('test_cases')
      if (!seen) localStorage.setItem('rtm-test-cases-seen', '1')
      if (picked.length) return new Set(picked.includes('rtm_no') ? picked : ['rtm_no', ...picked])
    } else if (!seen) {
      localStorage.setItem('rtm-test-cases-seen', '1')
    }
  } catch {
    /* keep the full set */
  }
  return new Set(COLUMNS.map((column) => column.id))
}

function toForm(item) {
  return {
    rtm_no: item.rtm_no ?? '',
    rsqr_ref: item.rsqr_ref || '',
    feature: item.feature || '',
    category: item.category || '',
    requirement_text: item.requirement_text || '',
    delivery_notes: item.delivery_notes || '',
    phase_id: item.phase_id != null ? String(item.phase_id) : '',
    development_status: item.development_status || 'Open',
    status_started_on: item.status_started_on || '',
    deadline_date: item.deadline_date || '',
    developer_remarks: item.developer_remarks || '',
    general_remarks: item.general_remarks || '',
    test_cases: item.test_cases || '',
  }
}

function payloadOf(form) {
  const number = Number(form.rtm_no)
  return {
    rtm_no: Number.isFinite(number) ? number : 0,
    rsqr_ref: form.rsqr_ref || '',
    feature: form.feature || '',
    category: form.category || '',
    requirement_text: form.requirement_text || '',
    delivery_notes: form.delivery_notes || '',
    phase_id: form.phase_id ? Number(form.phase_id) : null,
    development_status: form.development_status || 'Open',
    status_started_on: form.status_started_on || null,
    deadline_date: form.deadline_date || null,
    developer_remarks: form.developer_remarks || '',
    general_remarks: form.general_remarks || '',
    test_cases: form.test_cases || '',
  }
}

function Clamp({ text }) {
  const value = String(text || '').trim()
  if (!value) return '—'
  return <div className={styles.rtmClamp} title={value}>{value}</div>
}

function RtmHead({ width, onResize, columnId, dropActive, onDragColumn, onDropColumn, children }) {
  return (
    <th
      style={{ width }}
      className={dropActive ? styles.colDrop : undefined}
      onDragOver={(event) => {
        event.preventDefault()
        event.dataTransfer.dropEffect = 'move'
        onDragColumn(columnId)
      }}
      onDrop={(event) => {
        event.preventDefault()
        onDropColumn(event.dataTransfer.getData('text/plain'), columnId)
      }}
    >
      <span
        className={styles.colDrag}
        draggable
        title="Drag to move this column"
        aria-label={`Move ${columnId} column`}
        onDragStart={(event) => {
          event.dataTransfer.setData('text/plain', columnId)
          event.dataTransfer.effectAllowed = 'move'
        }}
        onDragEnd={() => onDragColumn('')}
      >
        ⋮⋮
      </span>
      {children}
      <ResizeHandle onPointerDown={onResize} />
    </th>
  )
}

export default function RtmManagement() {
  const [section, setSection] = useState('requirements')
  return (
    <div className={styles.page}>
      <div className={`${styles.head} ${styles.stickyPageHead}`}>
        <h1>RTM Management</h1>
        <p>Requirements from the compliance matrix. Track phase, status, dates and remarks without changing feedback rows.</p>
      </div>
      <div className={styles.subtabs} style={{ marginBottom: 12 }}>
        <button type="button" className={`${styles.subtab} ${section === 'requirements' ? styles.subtabOn : ''}`} onClick={() => setSection('requirements')}>Requirements</button>
        <button type="button" className={`${styles.subtab} ${section === 'phases' ? styles.subtabOn : ''}`} onClick={() => setSection('phases')}>Phases</button>
        <button type="button" className={`${styles.subtab} ${section === 'reports' ? styles.subtabOn : ''}`} onClick={() => setSection('reports')}>Reports</button>
      </div>
      {section === 'requirements' ? <Requirements /> : null}
      {section === 'phases' ? <Phases /> : null}
      {section === 'reports' ? <Reports /> : null}
    </div>
  )
}

function Requirements() {
  const columnPickerRef = useRef(null)
  const topScrollRef = useRef(null)
  const tableScrollRef = useRef(null)
  const [rows, setRows] = useState([])
  const [forms, setForms] = useState({})
  const [phases, setPhases] = useState([])
  const [statusRows, setStatusRows] = useState([])
  const [categories, setCategories] = useState([])
  const [usedStatuses, setUsedStatuses] = useState([])
  const [search, setSearch] = useState('')
  const [searchApplied, setSearchApplied] = useState('')
  const [categoryFilters, setCategoryFilters] = useState([])
  const [phaseFilters, setPhaseFilters] = useState([])
  const [statusFilters, setStatusFilters] = useState([])
  const [deadlineFrom, setDeadlineFrom] = useState('')
  const [deadlineTo, setDeadlineTo] = useState('')
  const [sort, setSort] = useState('rtm_no')
  const [order, setOrder] = useState('asc')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)
  const [total, setTotal] = useState(0)
  const [pages, setPages] = useState(1)
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [savingId, setSavingId] = useState(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [columnPickerOpen, setColumnPickerOpen] = useState(false)
  const [visibleColumns, setVisibleColumns] = useState(readVisible)
  const [columnOrder, setColumnOrder] = useState(readOrder)
  const [dragOverId, setDragOverId] = useState('')
  const [scrollWidth, setScrollWidth] = useState(0)
  const [editor, setEditor] = useState(null)
  const widths = useColumnWidths(WIDTH_KEY, COLUMNS.map((column) => column.width))

  useEffect(() => {
    const timer = setTimeout(() => {
      setSearchApplied(search.trim())
      setPage(1)
    }, 300)
    return () => clearTimeout(timer)
  }, [search])

  useEffect(() => {
    listRtmPhases('all').then(setPhases).catch(() => setPhases([]))
    listStatuses('active').then(setStatusRows).catch(() => setStatusRows([]))
  }, [])

  const load = useCallback(async () => {
    if (excludesAllRows(categoryFilters, phaseFilters, statusFilters)) {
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
      const data = await listRtmItems({
        search: searchApplied || undefined,
        category: categoryFilters,
        phase: phaseFilters,
        status: statusFilters,
        deadline_from: deadlineFrom || undefined,
        deadline_to: deadlineTo || undefined,
        sort,
        order,
        page,
        page_size: pageSize,
      })
      const items = data?.items || []
      setRows(items)
      setForms(Object.fromEntries(items.map((item) => [item.id, toForm(item)])))
      setTotal(data?.total || 0)
      setPages(data?.pages || 1)
      setCategories(data?.categories || [])
      setUsedStatuses(data?.statuses || [])
    } catch (err) {
      setError(err.message || 'Failed to load RTM rows')
    } finally {
      setLoading(false)
    }
  }, [searchApplied, categoryFilters, phaseFilters, statusFilters, deadlineFrom, deadlineTo, sort, order, page, pageSize])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    if (!columnPickerOpen) return undefined
    const onPointerDown = (event) => {
      if (columnPickerRef.current && !columnPickerRef.current.contains(event.target)) setColumnPickerOpen(false)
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

  const rtmStatuses = useMemo(
    () => statusRows.filter((row) => row.applies_to_rtm),
    [statusRows],
  )
  const statusOptions = useMemo(() => {
    const names = new Set(rtmStatuses.map((row) => row.name))
    usedStatuses.forEach((name) => names.add(name))
    return [...names]
  }, [rtmStatuses, usedStatuses])
  const isVisible = (id) => visibleColumns.has(id)
  const orderedColumns = columnOrder
    .map((id) => COLUMNS.find((column) => column.id === id))
    .filter(Boolean)
  const shownColumns = orderedColumns.filter((column) => isVisible(column.id))
  const visibleCount = shownColumns.length
  const widthIndex = (id) => COLUMNS.findIndex((column) => column.id === id)
  const tableWidth = shownColumns.reduce((sum, column) => sum + (widths.widths[widthIndex(column.id)] || column.width), 0) + 168

  useEffect(() => {
    const viewport = tableScrollRef.current
    const table = viewport?.querySelector('table')
    if (!viewport || !table) return undefined
    const updateWidth = () => setScrollWidth(table.scrollWidth)
    updateWidth()
    const observer = new ResizeObserver(updateWidth)
    observer.observe(table)
    observer.observe(viewport)
    return () => observer.disconnect()
  }, [rows, tableWidth, visibleCount, columnOrder])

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

  const dropColumn = (fromId, toId) => {
    setDragOverId('')
    setColumnOrder((current) => {
      const next = moveColumn(current, fromId, toId)
      try { localStorage.setItem(ORDER_KEY, JSON.stringify(next)) } catch { /* ignore */ }
      return next
    })
  }

  const toggleColumn = (id) => {
    if (id === 'rtm_no') return
    setVisibleColumns((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      if (!next.size) next.add('rtm_no')
      try { localStorage.setItem(VISIBLE_KEY, JSON.stringify([...next])) } catch { /* ignore */ }
      return next
    })
  }

  const toggleSort = (id) => {
    if (sort === id) setOrder((current) => (current === 'asc' ? 'desc' : 'asc'))
    else {
      setSort(id)
      setOrder('asc')
    }
    setPage(1)
  }

  const setField = (itemId, field, value) => {
    setForms((prev) => ({ ...prev, [itemId]: { ...(prev[itemId] || {}), [field]: value } }))
  }

  const setStatus = (item, value) => {
    setForms((prev) => {
      const form = prev[item.id] || toForm(item)
      const started = value === item.development_status ? (item.status_started_on || '') : indiaToday()
      return { ...prev, [item.id]: { ...form, development_status: value, status_started_on: started } }
    })
  }

  const saveForm = async (form, itemId) => {
    const payload = payloadOf(form)
    if (!payload.rtm_no) {
      setError('RTM number is required')
      return null
    }
    if (!payload.feature.trim()) {
      setError('Feature / capability is required')
      return null
    }
    setSavingId(itemId || 'new')
    setError('')
    setMessage('')
    try {
      const saved = itemId ? await updateRtmItem(itemId, payload) : await createRtmItem(payload)
      setMessage(`Saved RTM #${saved.rtm_no}`)
      return saved
    } catch (err) {
      setError(err.message || 'Failed to save RTM')
      return null
    } finally {
      setSavingId(null)
    }
  }

  const placeSaved = (saved, isNew) => {
    setRows((prev) => {
      const exists = prev.some((row) => row.id === saved.id)
      if (exists) return prev.map((row) => (row.id === saved.id ? saved : row))
      return [saved, ...prev].slice(0, pageSize)
    })
    setForms((prev) => ({ ...prev, [saved.id]: toForm(saved) }))
    if (isNew) setTotal((count) => count + 1)
    if (saved.category) {
      setCategories((prev) => (prev.includes(saved.category) ? prev : [...prev, saved.category].sort()))
    }
    if (saved.development_status) {
      setUsedStatuses((prev) => (
        prev.includes(saved.development_status) ? prev : [...prev, saved.development_status].sort()
      ))
    }
  }

  const saveRow = async (item) => {
    const saved = await saveForm(forms[item.id] || toForm(item), item.id)
    if (!saved) return
    placeSaved(saved, false)
  }

  const phaseChoices = (selected) => phases.filter((phase) => phase.status === 'active' || String(phase.id) === String(selected))
  const statusChoices = (selected) => {
    const names = rtmStatuses.map((row) => row.name)
    if (selected && !names.includes(selected)) return [...names, selected]
    return names.length ? names : (selected ? [selected] : ['Open'])
  }

  const renderCell = (columnId, item, form) => {
    if (columnId === 'rtm_no') return item.rtm_no
    if (columnId === 'rsqr_ref') return item.rsqr_ref || '—'
    if (columnId === 'feature') return <Clamp text={item.feature} />
    if (columnId === 'category') return item.category || '—'
    if (columnId === 'requirement_text') return <Clamp text={item.requirement_text} />
    if (columnId === 'delivery_notes') return <Clamp text={item.delivery_notes} />
    if (columnId === 'phase') {
      return (
        <select className={styles.control} value={form.phase_id} onChange={(e) => setField(item.id, 'phase_id', e.target.value)}>
          <option value="">—</option>
          {phaseChoices(form.phase_id).map((phase) => (
            <option key={phase.id} value={String(phase.id)}>{phase.code}</option>
          ))}
        </select>
      )
    }
    if (columnId === 'development_status') {
      return (
        <select className={styles.control} value={form.development_status} onChange={(e) => setStatus(item, e.target.value)}>
          {statusChoices(form.development_status).map((name) => <option key={name} value={name}>{name}</option>)}
        </select>
      )
    }
    if (columnId === 'status_started_on') {
      return <DateInput className={styles.control} type="date" value={form.status_started_on || ''} onChange={(e) => setField(item.id, 'status_started_on', e.target.value)} />
    }
    if (columnId === 'deadline_date') {
      return (
        <DateInput
          className={`${styles.control} ${item.is_overdue && form.deadline_date === (item.deadline_date || '') ? styles.deadlineOverdue : ''}`}
          type="date"
          value={form.deadline_date || ''}
          title={item.is_overdue ? 'Past the deadline' : 'Deadline date'}
          onChange={(e) => setField(item.id, 'deadline_date', e.target.value)}
        />
      )
    }
    if (columnId === 'developer_remarks') {
      return <textarea className={styles.area} value={form.developer_remarks} onChange={(e) => setField(item.id, 'developer_remarks', e.target.value)} />
    }
    if (columnId === 'general_remarks') {
      return <textarea className={styles.area} value={form.general_remarks} onChange={(e) => setField(item.id, 'general_remarks', e.target.value)} />
    }
    if (columnId === 'test_cases') {
      return (
        <input
          className={styles.control}
          value={form.test_cases}
          placeholder="59, 60, 61"
          title="Comma-separated test case numbers"
          onChange={(e) => setField(item.id, 'test_cases', e.target.value)}
        />
      )
    }
    if (columnId === 'history') return <StatusHistoryButton itemId={item.id} fetchHistory={getRtmHistory} />
    return null
  }

  const handleExport = async () => {
    if (excludesAllRows(categoryFilters, phaseFilters, statusFilters)) {
      setError('No rows match these filters.')
      return
    }
    setExporting(true)
    setError('')
    try {
      await exportRtmItems({
        search: searchApplied || undefined,
        category: categoryFilters,
        phase: phaseFilters,
        status: statusFilters,
        deadline_from: deadlineFrom || undefined,
        deadline_to: deadlineTo || undefined,
        sort,
        order,
      })
    } catch (err) {
      setError(err.message || 'Failed to export')
    } finally {
      setExporting(false)
    }
  }

  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = Math.min(page * pageSize, total)
  const hasFilters = Boolean(search || categoryFilters.length || phaseFilters.length || statusFilters.length || deadlineFrom || deadlineTo)
  const deadlineInvalid = Boolean(deadlineFrom && deadlineTo && deadlineFrom > deadlineTo)

  return (
    <>
      {message && <div className={styles.ok}>{message}</div>}
      {error && <div className={styles.err}>{error}</div>}
      {deadlineInvalid && <div className={styles.err}>Deadline “from” is after “to”.</div>}
      <section className={styles.panel}>
        <div className={`${styles.toolbar} ${styles.manageToolbar}`}>
          <div className={styles.toolbarRow}>
            <input className={`${styles.control} ${styles.search}`} type="search" value={search} placeholder="Search RTM number, feature, requirement…" onChange={(e) => setSearch(e.target.value)} />
            <MultiSelectFilter
              label="Categories"
              options={categories.map((name) => ({ value: name, label: name }))}
              values={categoryFilters}
              onChange={(values) => { setCategoryFilters(values); setPage(1) }}
            />
            <MultiSelectFilter
              label="Phases"
              options={[...phases.filter((phase) => phase.status === 'active').map((phase) => ({ value: String(phase.id), label: phase.code })), { value: 'none', label: 'No phase' }]}
              values={phaseFilters}
              onChange={(values) => { setPhaseFilters(values); setPage(1) }}
            />
            <MultiSelectFilter
              label="Statuses"
              options={statusOptions.map((name) => ({ value: name, label: name }))}
              values={statusFilters}
              onChange={(values) => { setStatusFilters(values); setPage(1) }}
            />
            <div ref={columnPickerRef} className={styles.columnPicker}>
              <button type="button" className={styles.btn} aria-expanded={columnPickerOpen} onClick={() => setColumnPickerOpen((open) => !open)}>
                Column filter ({visibleCount}/{COLUMNS.length})
              </button>
              {columnPickerOpen ? (
                <div className={styles.columnPickerMenu} role="listbox" aria-label="Visible columns">
                  <div className={styles.columnPickerHead}>
                    <strong>Visible columns</strong>
                    <button
                      type="button"
                      className={styles.linkish}
                      onClick={() => {
                        const all = new Set(COLUMNS.map((column) => column.id))
                        setVisibleColumns(all)
                        try { localStorage.setItem(VISIBLE_KEY, JSON.stringify([...all])) } catch { /* ignore */ }
                      }}
                    >
                      Show all
                    </button>
                  </div>
                  {orderedColumns.map((column) => (
                    <label key={column.id}>
                      <input
                        type="checkbox"
                        checked={isVisible(column.id)}
                        disabled={column.id === 'rtm_no'}
                        onChange={() => toggleColumn(column.id)}
                      />
                      <span>{column.label}</span>
                    </label>
                  ))}
                </div>
              ) : null}
            </div>
            <button
              type="button"
              className={styles.btn}
              disabled={!hasFilters}
              onClick={() => {
                setSearch('')
                setCategoryFilters([])
                setPhaseFilters([])
                setStatusFilters([])
                setDeadlineFrom('')
                setDeadlineTo('')
                setPage(1)
              }}
            >
              Clear filters
            </button>
            <button
              type="button"
              className={styles.btnPrimary}
              onClick={() => setEditor({
                ...EMPTY_ITEM,
                status_started_on: indiaToday(),
                development_status: rtmStatuses.some((row) => row.name === 'Open') ? 'Open' : (rtmStatuses[0]?.name || 'Open'),
              })}
            >
              Add RTM
            </button>
            <button type="button" className={styles.btn} disabled={exporting} onClick={handleExport}>
              {exporting ? 'Exporting…' : 'Export Excel'}
            </button>
            <div className={styles.toolbarPager}>
              <span>{total === 0 ? 'No rows' : `Showing ${from}–${to} of ${total}`}</span>
              <label>
                Rows
                <select className={styles.control} value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1) }}>
                  {PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
                </select>
              </label>
              <div className={styles.pagerNav}>
                <button type="button" className={styles.btn} disabled={loading || page <= 1} onClick={() => setPage((current) => Math.max(1, current - 1))}>Previous</button>
                <span>Page {page} / {pages}</span>
                <button type="button" className={styles.btn} disabled={loading || page >= pages} onClick={() => setPage((current) => current + 1)}>Next</button>
              </div>
            </div>
          </div>
          <div className={styles.toolbarRow}>
            <div className={styles.dateBox}>
              <label className={styles.dateField}>
                Deadline from
                <DateInput className={styles.control} type="date" value={deadlineFrom} onChange={(e) => { setDeadlineFrom(e.target.value); setPage(1) }} />
              </label>
              <label className={styles.dateField}>
                Deadline to
                <DateInput className={styles.control} type="date" value={deadlineTo} onChange={(e) => { setDeadlineTo(e.target.value); setPage(1) }} />
              </label>
            </div>
          </div>
        </div>
        <div
          ref={topScrollRef}
          className={`${styles.topScrollbar} ${styles.manageScroll}`}
          onScroll={syncFromTop}
          aria-label="Horizontal table scrollbar"
        >
          <div style={{ width: scrollWidth || tableWidth }} />
        </div>
        <div
          ref={tableScrollRef}
          className={`${styles.tableWrap} ${styles.sheetTableWrap} ${styles.manageScroll}`}
          onScroll={syncFromTable}
        >
          <table className={`${styles.table} ${styles.tableFixed}`} style={{ width: tableWidth }}>
            <colgroup>
              {shownColumns.map((column) => (
                <col key={column.id} style={{ width: widths.widths[widthIndex(column.id)] }} />
              ))}
              <col style={{ width: 168 }} />
            </colgroup>
            <thead>
              <tr>
                {shownColumns.map((column) => (
                  <RtmHead
                    key={column.id}
                    width={widths.widths[widthIndex(column.id)]}
                    onResize={(event) => widths.startResize(widthIndex(column.id), event)}
                    columnId={column.id}
                    dropActive={dragOverId === column.id}
                    onDragColumn={setDragOverId}
                    onDropColumn={dropColumn}
                  >
                    {column.sort ? (
                      <button type="button" className={styles.linkish} onClick={() => toggleSort(column.sort)}>
                        {column.label}{sort === column.sort ? (order === 'asc' ? ' ↑' : ' ↓') : ''}
                      </button>
                    ) : column.label}
                  </RtmHead>
                ))}
                <th style={{ width: 168 }} />
              </tr>
            </thead>
            <tbody>
              {loading && rows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={visibleCount + 1}>Loading…</td></tr>
              ) : rows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={visibleCount + 1}>No RTM rows match these filters.</td></tr>
              ) : rows.map((item) => {
                const form = forms[item.id] || toForm(item)
                return (
                  <tr key={item.id}>
                    {shownColumns.map((column) => (
                      <td key={column.id} className={column.id === 'rtm_no' ? styles.slCell : undefined}>
                        {renderCell(column.id, item, form)}
                      </td>
                    ))}
                    <td className={styles.actions}>
                      <button type="button" className={styles.btnPrimary} disabled={savingId === item.id} onClick={() => saveRow(item)}>
                        {savingId === item.id ? 'Saving…' : 'Save'}
                      </button>
                      <button type="button" className={styles.btn} onClick={() => setEditor({ ...(forms[item.id] || toForm(item)), id: item.id })}>Edit</button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>
      {editor ? (
        <ItemEditor
          form={editor}
          phases={phases}
          statuses={rtmStatuses}
          saving={savingId === 'new' || (editor.id && savingId === editor.id)}
          onClose={() => setEditor(null)}
          onSubmit={async (form) => {
            const saved = await saveForm(form, form.id || null)
            if (!saved) return
            setEditor(null)
            placeSaved(saved, !form.id)
          }}
        />
      ) : null}
    </>
  )
}

function ItemEditor({ form: initial, phases, statuses, saving, onClose, onSubmit }) {
  const [form, setForm] = useState(initial)
  const set = (field, value) => setForm((prev) => ({ ...prev, [field]: value }))
  const choices = phases.filter((phase) => phase.status === 'active' || String(phase.id) === String(form.phase_id))
  const names = statuses.map((row) => row.name)
  const statusNames = form.development_status && !names.includes(form.development_status)
    ? [...names, form.development_status]
    : (names.length ? names : ['Open'])
  return createPortal(
    <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} onClick={onClose}>
      <form
        className={`${styles.modal} ${styles.modalForm}`}
        onClick={(event) => event.stopPropagation()}
        onSubmit={(event) => {
          event.preventDefault()
          onSubmit(form)
        }}
      >
        <div className={styles.head}>
          <h1>{form.id ? `Edit RTM #${form.rtm_no}` : 'Add RTM'}</h1>
        </div>
        <div className={styles.modalStatusGrid}>
          <label className={styles.field}>
            <span className={styles.label}>RTM number</span>
            <input className={styles.control} required type="number" min={1} value={form.rtm_no} onChange={(e) => set('rtm_no', e.target.value)} />
          </label>
          <label className={styles.field}>
            <span className={styles.label}>RSQR ref</span>
            <input className={styles.control} value={form.rsqr_ref} onChange={(e) => set('rsqr_ref', e.target.value)} />
          </label>
          <label className={styles.field}>
            <span className={styles.label}>Category</span>
            <input className={styles.control} value={form.category} onChange={(e) => set('category', e.target.value)} />
          </label>
          <label className={styles.field}>
            <span className={styles.label}>Phase</span>
            <select className={styles.control} value={form.phase_id} onChange={(e) => set('phase_id', e.target.value)}>
              <option value="">—</option>
              {choices.map((phase) => <option key={phase.id} value={String(phase.id)}>{phase.code}</option>)}
            </select>
          </label>
          <label className={`${styles.field} ${styles.modalStatusSpan}`}>
            <span className={styles.label}>Feature / capability</span>
            <input className={styles.control} required value={form.feature} onChange={(e) => set('feature', e.target.value)} />
          </label>
          <label className={`${styles.field} ${styles.modalStatusSpan}`}>
            <span className={styles.label}>Requirement</span>
            <textarea className={styles.area} value={form.requirement_text} onChange={(e) => set('requirement_text', e.target.value)} />
          </label>
          <label className={`${styles.field} ${styles.modalStatusSpan}`}>
            <span className={styles.label}>Delivery notes</span>
            <textarea className={styles.area} value={form.delivery_notes} onChange={(e) => set('delivery_notes', e.target.value)} />
          </label>
          <label className={styles.field}>
            <span className={styles.label}>Status</span>
            <select
              className={styles.control}
              value={form.development_status}
              onChange={(e) => {
                const value = e.target.value
                setForm((prev) => ({
                  ...prev,
                  development_status: value,
                  status_started_on: value === initial.development_status ? (initial.status_started_on || '') : indiaToday(),
                }))
              }}
            >
              {statusNames.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </label>
          <label className={styles.field}>
            <span className={styles.label}>Status start</span>
            <DateInput className={styles.control} type="date" value={form.status_started_on || ''} onChange={(e) => set('status_started_on', e.target.value)} />
          </label>
          <label className={styles.field}>
            <span className={styles.label}>Deadline</span>
            <DateInput className={styles.control} type="date" value={form.deadline_date || ''} onChange={(e) => set('deadline_date', e.target.value)} />
          </label>
          <label className={`${styles.field} ${styles.modalStatusSpan}`}>
            <span className={styles.label}>Developer remarks</span>
            <textarea className={styles.area} value={form.developer_remarks} onChange={(e) => set('developer_remarks', e.target.value)} />
          </label>
          <label className={`${styles.field} ${styles.modalStatusSpan}`}>
            <span className={styles.label}>General remarks</span>
            <textarea className={styles.area} value={form.general_remarks} onChange={(e) => set('general_remarks', e.target.value)} />
          </label>
          <label className={`${styles.field} ${styles.modalStatusSpan}`}>
            <span className={styles.label}>Test cases</span>
            <input className={styles.control} value={form.test_cases || ''} placeholder="59, 60, 61" onChange={(e) => set('test_cases', e.target.value)} />
          </label>
        </div>
        <div className={styles.actions} style={{ marginTop: 14, justifyContent: 'flex-end' }}>
          <button type="button" className={styles.btn} onClick={onClose}>Cancel</button>
          <button type="submit" className={styles.btnPrimary} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
        </div>
      </form>
    </div>,
    document.body,
  )
}

function Phases() {
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [editor, setEditor] = useState(null)
  const [saving, setSaving] = useState(false)

  const load = async () => {
    setLoading(true)
    setError('')
    try {
      setRows(await listRtmPhases('all') || [])
    } catch (err) {
      setError(err.message || 'Failed to load phases')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const save = async (event) => {
    event.preventDefault()
    setSaving(true)
    setError('')
    try {
      const payload = {
        ...editor,
        sort_order: Number(editor.sort_order) || 0,
      }
      if (editor.id) await updateRtmPhase(editor.id, payload)
      else await createRtmPhase(payload)
      setEditor(null)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to save phase')
    } finally {
      setSaving(false)
    }
  }

  const archive = async (row) => {
    if (!window.confirm(`Archive phase "${row.code}"? Rows already on it keep the phase.`)) return
    setError('')
    try {
      await archiveRtmPhase(row.id)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to archive phase')
    }
  }

  return (
    <>
      {error && <div className={styles.err}>{error}</div>}
      <div className={styles.actions}>
        <button type="button" className={styles.btnPrimary} onClick={() => setEditor({ ...EMPTY_PHASE })}>Create phase</button>
      </div>
      <section className={styles.panel}>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Code</th>
                <th>Name</th>
                <th>Description</th>
                <th>Order</th>
                <th>Status</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {loading ? <tr><td className={styles.empty} colSpan={6}>Loading…</td></tr>
                : rows.length === 0 ? <tr><td className={styles.empty} colSpan={6}>No phases yet.</td></tr>
                  : rows.map((row) => (
                    <tr key={row.id}>
                      <td>{row.code}</td>
                      <td>{row.name || '—'}</td>
                      <td>{row.description || '—'}</td>
                      <td>{row.sort_order}</td>
                      <td><span className={styles.badge}>{row.status}</span></td>
                      <td className={styles.actions}>
                        <button type="button" className={styles.btn} onClick={() => setEditor({ ...row })}>Edit</button>
                        {row.status === 'active' && (
                          <button type="button" className={styles.btnDanger} onClick={() => archive(row)}>Archive</button>
                        )}
                      </td>
                    </tr>
                  ))}
            </tbody>
          </table>
        </div>
      </section>
      {editor ? createPortal(
        <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} onClick={() => setEditor(null)}>
          <form className={`${styles.modal} ${styles.modalNarrow}`} onClick={(event) => event.stopPropagation()} onSubmit={save}>
            <div className={styles.head}><h1>{editor.id ? 'Edit phase' : 'Create phase'}</h1></div>
            <label className={styles.field}>
              <span className={styles.label}>Code</span>
              <input className={styles.control} required value={editor.code} onChange={(e) => setEditor((prev) => ({ ...prev, code: e.target.value }))} />
            </label>
            <label className={styles.field}>
              <span className={styles.label}>Name</span>
              <input className={styles.control} value={editor.name || ''} onChange={(e) => setEditor((prev) => ({ ...prev, name: e.target.value }))} />
            </label>
            <label className={styles.field}>
              <span className={styles.label}>Description</span>
              <input className={styles.control} value={editor.description || ''} onChange={(e) => setEditor((prev) => ({ ...prev, description: e.target.value }))} />
            </label>
            <div className={styles.modalStatusRow}>
              <label className={styles.field}>
                <span className={styles.label}>Sort order</span>
                <input className={styles.control} type="number" min={0} value={editor.sort_order} onChange={(e) => setEditor((prev) => ({ ...prev, sort_order: e.target.value }))} />
              </label>
              <label className={styles.field}>
                <span className={styles.label}>Status</span>
                <select className={styles.control} value={editor.status} onChange={(e) => setEditor((prev) => ({ ...prev, status: e.target.value }))}>
                  <option value="active">active</option>
                  <option value="archived">archived</option>
                </select>
              </label>
            </div>
            <div className={styles.actions} style={{ marginTop: 14, justifyContent: 'flex-end' }}>
              <button type="button" className={styles.btn} onClick={() => setEditor(null)}>Cancel</button>
              <button type="submit" className={styles.btnPrimary} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
            </div>
          </form>
        </div>,
        document.body,
      ) : null}
    </>
  )
}

function Reports() {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    getRtmReport()
      .then((body) => { if (!cancelled) setData(body) })
      .catch((err) => { if (!cancelled) setError(err.message || 'Failed to load the report') })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [])

  if (loading) return <p>Loading report…</p>
  if (error) return <div className={styles.err}>{error}</div>
  if (!data) return null
  const open = (data.total || 0) - (data.closed || 0)
  return (
    <>
      <div className={styles.reportCards}>
        <div className={styles.reportCard}><span>Requirements</span><strong>{data.total}</strong></div>
        <div className={styles.reportCard}><span>Still open</span><strong>{open}</strong></div>
        <div className={styles.reportCard}><span>Closed</span><strong>{data.closed}</strong></div>
        <div className={styles.reportCard}><span>Past deadline</span><strong>{data.overdue}</strong></div>
        <div className={styles.reportCard}><span>Average days to complete</span><strong>{data.avg_days_to_complete ?? '—'}</strong></div>
        <div className={styles.reportCard}><span>Median days to complete</span><strong>{data.median_days_to_complete ?? '—'}</strong></div>
      </div>
      <p>Days to complete is the calendar span from the first status start to the day the row moved to a closed status.</p>
      <section className={styles.panel}>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Phase</th>
                <th>Total</th>
                <th>Open</th>
                <th>Closed</th>
                <th>Avg days to complete</th>
              </tr>
            </thead>
            <tbody>
              {(data.by_phase || []).map((row) => (
                <tr key={row.code || 'none'}>
                  <td>{row.code ? `${row.code}${row.name && row.name !== row.code ? ` — ${row.name}` : ''}` : row.name}</td>
                  <td>{row.total}</td>
                  <td>{row.open}</td>
                  <td>{row.closed}</td>
                  <td>{row.avg_days ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section className={styles.panel}>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr><th>Status</th><th>Rows</th><th>Category</th><th>Rows</th></tr>
            </thead>
            <tbody>
              {Array.from({ length: Math.max(data.by_status?.length || 0, data.by_category?.length || 0) }).map((_, index) => (
                <tr key={index}>
                  <td>{data.by_status[index]?.status || ''}</td>
                  <td>{data.by_status[index] ? data.by_status[index].count : ''}</td>
                  <td>{data.by_category[index]?.category || ''}</td>
                  <td>{data.by_category[index] ? data.by_category[index].count : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section className={styles.panel}>
        <div className={styles.head}><h2 style={{ fontSize: 16, margin: '8px 0' }}>Completed</h2></div>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>RTM #</th>
                <th>Feature</th>
                <th>Phase</th>
                <th>Opened</th>
                <th>Closed</th>
                <th>Days</th>
              </tr>
            </thead>
            <tbody>
              {(data.completed || []).length === 0 ? (
                <tr><td className={styles.empty} colSpan={6}>Nothing has been closed yet.</td></tr>
              ) : data.completed.map((row) => (
                <tr key={row.rtm_no}>
                  <td>{row.rtm_no}</td>
                  <td>{row.feature}</td>
                  <td>{row.phase || '—'}</td>
                  <td>{formatDate(row.opened_on)}</td>
                  <td>{formatDate(row.closed_on)}</td>
                  <td>{row.days_to_complete}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  )
}
