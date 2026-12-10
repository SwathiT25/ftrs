import { useCallback, useEffect, useRef, useState } from 'react'
import { formatGivenAt, listFeedbackAuditLogs, listFeedbackEmailLogs, listModules, restoreItem } from './api'
import styles from './customer.module.css'
import DateInput from '../../components/DateInput'

const PAGE_SIZES = [5, 10, 25, 50, 100]

const FIELD_LABELS = {
  development_status: 'Development status',
  action_by_owner: 'Action owner',
  developer_remarks: 'Resolution remarks',
  deadline_date: 'Deadline',
  module_id: 'Module',
  description: 'Description',
  priority: 'Severity',
  meeting: 'Meeting',
  applies_to_feedback: 'Applicable to feedback',
  applies_to_rtm: 'Applicable to RTM',
  phase: 'Phase',
  status_started_on: 'Status start',
  general_remarks: 'General remarks',
  test_cases: 'Test cases',
  rtm_no: 'RTM number',
  feature: 'Feature',
  category: 'Category',
  requirement_text: 'Requirement',
  delivery_notes: 'Delivery notes',
  rsqr_ref: 'RSQR ref',
}

function formatDate(value) {
  return formatGivenAt(value)
}

function formatEvent(value) {
  return typeof value === 'string' && value
    ? value.replaceAll('_', ' ')
    : '—'
}

function formatValue(value) {
  if (value == null || value === '') return '—'
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return String(value)
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

function rowSerial(row) {
  const value = row?.serial_no ?? row?.details?.serial_no ?? row?.details?.record?.serial_no
  const serial = Number(value)
  return Number.isInteger(serial) && serial > 0 ? serial : null
}

function summarizeAudit(row) {
  const details = row.details || {}
  const changes = details.changes
  if (changes && typeof changes === 'object' && !Array.isArray(changes)) {
    const lines = Object.entries(changes).flatMap(([key, val]) => {
      const label = row.entity_type === 'rtm_item' && key === 'developer_remarks'
        ? 'Developer remarks'
        : (FIELD_LABELS[key] || key.replaceAll('_', ' '))
      if (key === 'meeting' && val && typeof val === 'object') {
        const bits = [val.date, val.clarification].filter(Boolean)
        return bits.length ? [`${label}: ${bits.join(' — ')}`] : []
      }
      if (val && typeof val === 'object' && ('from' in val || 'to' in val)) {
        if (formatValue(val.from) === formatValue(val.to)) return []
        return [`${label}: ${formatValue(val.from)} → ${formatValue(val.to)}`]
      }
      return [`${label}: ${formatValue(val)}`]
    })
    if (lines.length) {
      if (row.entity_type === 'rtm_item' && details.rtm_no) lines.unshift(`RTM #${details.rtm_no}`)
      if (row.entity_type === 'rtm_phase' && details.code) lines.unshift(`Phase ${details.code}`)
      return lines
    }
  }
  if (row.action === 'feedback.created') {
    const bits = [details.module, details.priority, details.description].filter(Boolean)
    return bits.length ? [`Created — ${bits.join(' · ')}`] : ['Created']
  }
  if (row.action === 'feedback.deleted') return ['Row deleted']
  if (row.action === 'feedback.restored') return ['Row restored']
  if (row.action === 'feedback.viewed') return ['Opened the feedback record']
  if (row.action === 'clarification.replied' && details.response) return [`Reply: ${details.response}`]
  if (row.action === 'feedback.entry_updated') return ['Original form values updated']
  if (row.action === 'rtm.created') {
    const bits = [`RTM #${details.rtm_no}`, details.feature, details.phase].filter(Boolean)
    return [bits.join(' — ')]
  }
  if (row.action === 'rtm.imported') return [`Imported ${details.count ?? ''} RTM rows`.trim()]
  if (row.action === 'rtm_phase.created') return [`Phase ${details.code || ''} created`]
  if (row.action === 'status.created' && details.name) return [`Created status ${details.name}`]
  return []
}

export default function FeedbackAuditLog() {
  const topScrollRef = useRef(null)
  const tableScrollRef = useRef(null)
  const [tab, setTab] = useState('audit')
  const [modules, setModules] = useState([])
  const [rows, setRows] = useState([])
  const [moduleId, setModuleId] = useState('')
  const [kind, setKind] = useState('')
  const [search, setSearch] = useState('')
  const [searchApplied, setSearchApplied] = useState('')
  const [itemIds, setItemIds] = useState('')
  const [itemIdsApplied, setItemIdsApplied] = useState('')
  const [selectedSerials, setSelectedSerials] = useState(() => new Set())
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(5)
  const [tableWidth, setTableWidth] = useState(0)
  const [total, setTotal] = useState(0)
  const [pages, setPages] = useState(1)
  const [loading, setLoading] = useState(false)
  const [restoring, setRestoring] = useState(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

  useEffect(() => {
    listModules().then(setModules).catch(() => setModules([]))
  }, [])

  useEffect(() => {
    const timer = setTimeout(() => {
      setSearchApplied(search.trim())
      setPage(1)
    }, 300)
    return () => clearTimeout(timer)
  }, [search])

  useEffect(() => {
    const timer = setTimeout(() => {
      setItemIdsApplied(itemIds.trim())
      setPage(1)
    }, 400)
    return () => clearTimeout(timer)
  }, [itemIds])

  useEffect(() => {
    setPage(1)
    setKind('')
    setSelectedSerials(new Set())
  }, [tab])

  useEffect(() => { setPage(1) }, [moduleId, kind, dateFrom, dateTo, pageSize])

  const load = useCallback(async () => {
    if (dateFrom && dateTo && dateFrom > dateTo) {
      setError('From date must be on or before the to date.')
      return
    }
    setLoading(true)
    setError('')
    try {
      const common = {
        module_id: moduleId || undefined,
        search: searchApplied || undefined,
        item_ids: itemIdsApplied || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        page,
        page_size: pageSize,
      }
      const data = tab === 'audit'
        ? await listFeedbackAuditLogs({ ...common, action: kind || undefined })
        : await listFeedbackEmailLogs({
          ...common,
          status: kind.startsWith('status:') ? kind.slice(7) : undefined,
          trigger_type: kind.startsWith('trigger:') ? kind.slice(8) : undefined,
        })
      setRows(data.items || [])
      setTotal(Number(data.total) || 0)
      setPages(Number(data.pages) || 1)
      if (Number(data.page) !== page) setPage(Number(data.page) || 1)
    } catch (err) {
      setError(err.message || 'Failed to load logs')
    } finally {
      setLoading(false)
    }
  }, [tab, moduleId, kind, searchApplied, itemIdsApplied, dateFrom, dateTo, page, pageSize])

  useEffect(() => { load() }, [load])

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
  }, [tab, rows])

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

  const pageSerials = [...new Set(rows.map(rowSerial).filter(Boolean))]
  const selectedOnPage = pageSerials.filter((id) => selectedSerials.has(id))
  const allPageSelected = pageSerials.length > 0 && selectedOnPage.length === pageSerials.length
  const somePageSelected = selectedOnPage.length > 0 && !allPageSelected
  const hasFilters = Boolean(search || itemIds || moduleId || kind || dateFrom || dateTo)

  const toggleSelected = (serial) => {
    if (!serial) return
    setSelectedSerials((current) => {
      const next = new Set(current)
      if (next.has(serial)) next.delete(serial)
      else next.add(serial)
      return next
    })
  }

  const togglePageSelected = () => {
    setSelectedSerials((current) => {
      const next = new Set(current)
      if (allPageSelected) pageSerials.forEach((id) => next.delete(id))
      else pageSerials.forEach((id) => next.add(id))
      return next
    })
  }

  const traceSelected = () => {
    if (!selectedSerials.size) return
    setItemIds([...selectedSerials].sort((a, b) => a - b).join(', '))
    setSelectedSerials(new Set())
    setPage(1)
  }

  const traceId = (serial) => {
    if (!serial) return
    setItemIds(String(serial))
    setSelectedSerials(new Set())
    setPage(1)
  }

  const clearFilters = () => {
    setSearch('')
    setSearchApplied('')
    setItemIds('')
    setItemIdsApplied('')
    setModuleId('')
    setKind('')
    setDateFrom('')
    setDateTo('')
    setSelectedSerials(new Set())
    setPage(1)
  }

  const handleRestore = async (row) => {
    if (!window.confirm(`Restore feedback item #${row.details?.record?.serial_no || row.serial_no || row.entity_id}?`)) return
    setRestoring(row.entity_id)
    setError('')
    setMessage('')
    try {
      await restoreItem(row.entity_id)
      setMessage('Feedback row restored.')
      await load()
    } catch (err) {
      setError(err.message || 'Failed to restore feedback row')
    } finally {
      setRestoring(null)
    }
  }

  const renderIdCell = (row) => {
    if (row.entity_type === 'rtm_item' && row.details?.rtm_no) return `RTM ${row.details.rtm_no}`
    if (row.entity_type === 'rtm_phase' && row.details?.code) return row.details.code
    const serial = rowSerial(row)
    if (!serial) return '—'
    return (
      <button type="button" className={styles.idLink} onClick={() => traceId(serial)}>
        {serial}
      </button>
    )
  }

  const auditColumns = 8
  const emailColumns = 10

  return (
    <div className={styles.page}>
      <div className={`${styles.head} ${styles.stickyPageHead}`}>
        <h1>Audit Log</h1>
        <p>Review feedback activity, recover deleted rows, and inspect every email delivery attempt. Filter by one or more observation IDs to see who changed what and when.</p>
      </div>
      <div className={styles.subtabs}>
        <button type="button" className={`${styles.subtab} ${tab === 'audit' ? styles.subtabOn : ''}`} onClick={() => setTab('audit')}>Audit Log</button>
        <button type="button" className={`${styles.subtab} ${tab === 'email' ? styles.subtabOn : ''}`} onClick={() => setTab('email')}>Email Log</button>
      </div>
      {error && <div className={styles.err}>{error}</div>}
      {message && <div className={styles.ok}>{message}</div>}

      <section className={styles.panel}>
        <div className={styles.toolbar}>
          <label className={styles.dateField}>
            IDs
            <input
              className={`${styles.control} ${styles.idFilter}`}
              placeholder="e.g. 77, 76"
              value={itemIds}
              onChange={(e) => setItemIds(e.target.value)}
              aria-label="Filter by observation IDs"
            />
          </label>
          <select className={styles.control} value={moduleId} onChange={(e) => setModuleId(e.target.value)}>
            <option value="">All modules</option>
            {modules.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
          <select className={styles.control} value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">All {tab === 'audit' ? 'actions' : 'email events'}</option>
            {tab === 'audit' ? (
              <>
                <option value="feedback.created">Feedback created</option>
                <option value="feedback.viewed">Feedback viewed</option>
                <option value="feedback.updated">Feedback updated</option>
                <option value="feedback.entry_updated">Feedback form updated</option>
                <option value="feedback.deleted">Feedback deleted</option>
                <option value="feedback.restored">Feedback restored</option>
                <option value="clarification.replied">Clarification replied</option>
                <option value="module.created">Module created</option>
                <option value="module.updated">Module updated</option>
                <option value="status.created">Status created</option>
                <option value="status.updated">Status updated</option>
                <option value="question_group.created">Subgroup created</option>
                <option value="question_group.updated">Subgroup updated</option>
                <option value="question_group.deleted">Subgroup deleted</option>
                <option value="question.created">Question created</option>
                <option value="question.updated">Question updated</option>
                <option value="question.deleted">Question deleted</option>
                <option value="email_route.updated">Email route updated</option>
                <option value="email_settings.updated">Email settings updated</option>
                <option value="rtm.created">RTM created</option>
                <option value="rtm.updated">RTM updated</option>
                <option value="rtm.imported">RTM imported</option>
                <option value="rtm_phase.created">Phase created</option>
                <option value="rtm_phase.updated">Phase updated</option>
              </>
            ) : (
              <>
                <option value="trigger:feedback_received">Feedback received</option>
                <option value="trigger:survey_received">App Survey received</option>
                <option value="trigger:status_changed">Status changed</option>
                <option value="status:sent">Sent</option>
                <option value="status:failed">Failed</option>
                <option value="status:skipped">Skipped</option>
              </>
            )}
          </select>
          <input className={`${styles.control} ${styles.search}`} placeholder="Search logs…" value={search} onChange={(e) => setSearch(e.target.value)} />
          <label className={styles.dateField}>From<DateInput className={styles.control} type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} /></label>
          <label className={styles.dateField}>To<DateInput className={styles.control} type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} /></label>
          <button type="button" className={styles.btn} disabled={!hasFilters} onClick={clearFilters}>Clear filters</button>
          <button
            type="button"
            className={styles.btnPrimary}
            disabled={!selectedSerials.size}
            onClick={traceSelected}
          >
            {selectedSerials.size ? `Trace selected (${selectedSerials.size})` : 'Trace selected'}
          </button>
          <button type="button" className={styles.btn} onClick={load}>Refresh</button>
        </div>
        <div
          ref={topScrollRef}
          className={styles.topScrollbar}
          onScroll={syncFromTop}
          aria-label="Horizontal table scrollbar"
        >
          <div style={{ width: tableWidth }} />
        </div>
        <div ref={tableScrollRef} className={`${styles.tableWrap} ${styles.logTableWrap}`} onScroll={syncFromTable}>
          {tab === 'audit' ? (
            <table className={`${styles.table} ${styles.logTable}`}>
              <thead>
                <tr>
                  <th className={styles.checkHead}>
                    <input
                      type="checkbox"
                      checked={allPageSelected}
                      ref={(node) => { if (node) node.indeterminate = somePageSelected }}
                      disabled={!pageSerials.length}
                      onChange={togglePageSelected}
                      aria-label="Select all IDs on this page"
                    />
                  </th>
                  <th>ID</th>
                  <th>Time</th>
                  <th>User</th>
                  <th>Action</th>
                  <th>Module</th>
                  <th>What changed</th>
                  <th>Details / Recovery</th>
                </tr>
              </thead>
              <tbody>
                {loading ? <tr><td colSpan={auditColumns} className={styles.empty}>Loading…</td></tr>
                  : rows.length === 0 ? <tr><td colSpan={auditColumns} className={styles.empty}>No audit entries match these filters.</td></tr>
                    : rows.map((row) => {
                      const serial = rowSerial(row)
                      const summary = summarizeAudit(row)
                      return (
                        <tr key={row.id}>
                          <td className={styles.checkCell}>
                            <input
                              type="checkbox"
                              checked={serial ? selectedSerials.has(serial) : false}
                              disabled={!serial}
                              onChange={() => toggleSelected(serial)}
                              aria-label={serial ? `Select ID ${serial}` : 'No observation ID'}
                            />
                          </td>
                          <td className={styles.slCell}>{renderIdCell(row)}</td>
                          <td>{formatDate(row.created_at)}</td>
                          <td>{row.actor_username || 'System'}</td>
                          <td><span className={styles.badge}>{row.action}</span></td>
                          <td>{row.module_name || '—'}</td>
                          <td>
                            {summary.length ? (
                              <ul className={styles.changeList}>
                                {summary.map((line) => <li key={line}>{line}</li>)}
                              </ul>
                            ) : '—'}
                          </td>
                          <td>
                            <details className={styles.jsonDetails}>
                              <summary>View JSON</summary>
                              <pre>{JSON.stringify(row.details || {}, null, 2)}</pre>
                            </details>
                            {row.action === 'feedback.deleted' && row.is_deleted && (
                              <button type="button" className={styles.btnPrimary} disabled={restoring === row.entity_id} onClick={() => handleRestore(row)}>
                                {restoring === row.entity_id ? 'Restoring…' : 'Restore row'}
                              </button>
                            )}
                          </td>
                        </tr>
                      )
                    })}
              </tbody>
            </table>
          ) : (
            <table className={`${styles.table} ${styles.logTable}`}>
              <thead>
                <tr>
                  <th className={styles.checkHead}>
                    <input
                      type="checkbox"
                      checked={allPageSelected}
                      ref={(node) => { if (node) node.indeterminate = somePageSelected }}
                      disabled={!pageSerials.length}
                      onChange={togglePageSelected}
                      aria-label="Select all IDs on this page"
                    />
                  </th>
                  <th>ID</th>
                  <th>Time</th>
                  <th>Event</th>
                  <th>Module</th>
                  <th>Subject</th>
                  <th>To</th>
                  <th>CC</th>
                  <th>Status</th>
                  <th>Error</th>
                </tr>
              </thead>
              <tbody>
                {loading ? <tr><td colSpan={emailColumns} className={styles.empty}>Loading…</td></tr>
                  : rows.length === 0 ? <tr><td colSpan={emailColumns} className={styles.empty}>No email entries match these filters.</td></tr>
                    : rows.map((row) => {
                      const serial = rowSerial(row)
                      return (
                        <tr key={row.id}>
                          <td className={styles.checkCell}>
                            <input
                              type="checkbox"
                              checked={serial ? selectedSerials.has(serial) : false}
                              disabled={!serial}
                              onChange={() => toggleSelected(serial)}
                              aria-label={serial ? `Select ID ${serial}` : 'No observation ID'}
                            />
                          </td>
                          <td className={styles.slCell}>{renderIdCell(row)}</td>
                          <td>{formatDate(row.created_at)}</td>
                          <td>{formatEvent(row.trigger_type)}</td>
                          <td>{row.module_name || '—'}</td>
                          <td>{row.subject}</td>
                          <td>{(row.to_emails || []).join(', ') || '—'}</td>
                          <td>{(row.cc_emails || []).join(', ') || '—'}</td>
                          <td><span className={styles.badge}>{row.delivery_status}</span></td>
                          <td>{row.error_message || '—'}</td>
                        </tr>
                      )
                    })}
              </tbody>
            </table>
          )}
        </div>
        <div className={styles.logPager}>
          <span>{total} entries</span>
          <label>Rows<select className={styles.control} value={pageSize} onChange={(e) => setPageSize(Number(e.target.value))}>{PAGE_SIZES.map((size) => <option key={size}>{size}</option>)}</select></label>
          <button type="button" className={styles.btn} disabled={page <= 1} onClick={() => setPage((value) => value - 1)}>Previous</button>
          <span>Page {page} of {pages}</span>
          <button type="button" className={styles.btn} disabled={page >= pages} onClick={() => setPage((value) => value + 1)}>Next</button>
        </div>
      </section>
    </div>
  )
}
