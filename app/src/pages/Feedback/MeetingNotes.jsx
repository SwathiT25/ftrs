import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useAuth } from '../../auth/AuthContext'
import DateInput from '../../components/DateInput'
import {
  createMeetingNote,
  formatDate,
  formatGivenAt,
  getEmailManagement,
  indiaToday,
  listMeetingNames,
  listMeetingNotes,
  listModules,
  listRoster,
  normalizeBatchPage,
  pushMeetingNotes,
  updateMeetingNote,
} from './api'
import ImageViewer from './ImageViewer'
import styles from './customer.module.css'

const PAGE_SIZES = [5, 10, 25, 50]
const STATUS_OPTIONS = [
  { value: 'pending', label: 'Pending' },
  { value: 'pushed', label: 'Pushed to feedback' },
  { value: 'all', label: 'All' },
]
const MAX_IMAGES = 20
let draftRowSeq = 0

function nextDraftRowId() {
  draftRowSeq += 1
  return `draft-${Date.now()}-${draftRowSeq}`
}

function displayName(user) {
  return (user?.full_name || user?.username || '').trim()
}

function leadersFromRoutes(routes) {
  const byName = new Map()
  ;(routes || []).forEach((route) => {
    const name = (route.lead_name || '').trim()
    if (!name) return
    const key = name.toLowerCase()
    if (byName.has(key)) return
    byName.set(key, { name })
  })
  return [...byName.values()].sort((a, b) => a.name.localeCompare(b.name))
}

function emptyDraft(loginName = '') {
  return {
    note_date: indiaToday(),
    description: '',
    given_by: loginName,
    meeting_name: '',
    deadline_date: '',
    action_by_owner: '',
    module_id: '',
    images: [],
  }
}

function formFromNote(note) {
  return {
    note_date: note.note_date || '',
    description: note.description || '',
    given_by: note.given_by || '',
    meeting_name: note.meeting_name || '',
    deadline_date: note.deadline_date || '',
    action_by_owner: note.action_by_owner || '',
    module_id: note.module_id ? String(note.module_id) : '',
  }
}

function rosterLabel(person) {
  return (person?.name || person?.username || '').trim()
}

function fileKey(file) {
  return `${file.name}:${file.size}:${file.lastModified}`
}

function mergeImages(current, incoming) {
  const next = [...(current || [])]
  const seen = new Set(next.map(fileKey))
  for (const file of incoming || []) {
    if (!file || seen.has(fileKey(file))) continue
    if (next.length >= MAX_IMAGES) break
    seen.add(fileKey(file))
    next.push(file)
  }
  return next
}

export default function MeetingNotes({ asPopup = false, onClose } = {}) {
  const { user } = useAuth()
  const loginName = displayName(user)
  const [draft, setDraft] = useState(() => emptyDraft(loginName))
  const [draftRows, setDraftRows] = useState([])
  const [expandedDraftIds, setExpandedDraftIds] = useState(() => new Set())
  const [modules, setModules] = useState([])
  const [roster, setRoster] = useState([])
  const [meetingNames, setMeetingNames] = useState([])
  const [leaders, setLeaders] = useState([])
  const [statusFilter, setStatusFilter] = useState('pending')
  const [loadStatus, setLoadStatus] = useState('pending')
  const [meetingNameFilter, setMeetingNameFilter] = useState('')
  const [loadMeetingNameId, setLoadMeetingNameId] = useState('')
  const [search, setSearch] = useState('')
  const [searchApplied, setSearchApplied] = useState('')
  const [rows, setRows] = useState([])
  const [forms, setForms] = useState({})
  const [selectedIds, setSelectedIds] = useState(() => new Set())
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pages, setPages] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [savingId, setSavingId] = useState(null)
  const [pushing, setPushing] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [imagePreview, setImagePreview] = useState(null)
  const [floatPos, setFloatPos] = useState({ x: null, y: 72 })
  const dragRef = useRef(null)
  const imageInputRef = useRef(null)
  const tableScrollRef = useRef(null)
  const meetingNameListId = asPopup ? 'meeting-notes-names-popup' : 'meeting-notes-names'

  useEffect(() => {
    setDraft((prev) => ({ ...prev, given_by: prev.given_by || loginName }))
  }, [loginName])

  const refreshMeetingNames = useCallback(() => {
    listMeetingNames()
      .then((data) => setMeetingNames(Array.isArray(data) ? data : data?.items || []))
      .catch(() => setMeetingNames([]))
  }, [])

  useEffect(() => {
    listModules()
      .then((data) => setModules(Array.isArray(data) ? data : data?.items || []))
      .catch(() => setModules([]))
    listRoster()
      .then((data) => setRoster(Array.isArray(data) ? data : []))
      .catch(() => setRoster([]))
    refreshMeetingNames()
    getEmailManagement()
      .then((data) => setLeaders(leadersFromRoutes(data?.routes)))
      .catch(() => setLeaders([]))
  }, [refreshMeetingNames])

  useEffect(() => {
    if (asPopup) return undefined
    const timer = setTimeout(() => setSearchApplied(search.trim()), 300)
    return () => clearTimeout(timer)
  }, [search, asPopup])

  useEffect(() => {
    if (!asPopup) setPage(1)
  }, [loadStatus, loadMeetingNameId, searchApplied, pageSize, asPopup])

  useEffect(() => {
    if (!asPopup || !onClose) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [asPopup, onClose])

  useEffect(() => {
    if (!asPopup) return undefined
    const width = Math.min(840, window.innerWidth - 32)
    setFloatPos({
      x: Math.max(16, Math.round((window.innerWidth - width) / 2)),
      y: 72,
    })
  }, [asPopup])

  const onFloatDragStart = (event) => {
    if (!asPopup || event.button !== 0) return
    if (event.target.closest('button, input, select, textarea, a, label')) return
    event.preventDefault()
    const startX = event.clientX
    const startY = event.clientY
    const origin = {
      x: floatPos.x == null ? 16 : floatPos.x,
      y: floatPos.y == null ? 72 : floatPos.y,
    }
    dragRef.current = { startX, startY, origin }
    const onMove = (moveEvent) => {
      const drag = dragRef.current
      if (!drag) return
      const nextX = drag.origin.x + (moveEvent.clientX - drag.startX)
      const nextY = drag.origin.y + (moveEvent.clientY - drag.startY)
      const maxX = Math.max(16, window.innerWidth - 320)
      const maxY = Math.max(16, window.innerHeight - 120)
      setFloatPos({
        x: Math.min(Math.max(8, nextX), maxX),
        y: Math.min(Math.max(8, nextY), maxY),
      })
    }
    const onUp = () => {
      dragRef.current = null
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }

  const load = useCallback(async () => {
    if (asPopup) return
    setLoading(true)
    setError('')
    try {
      const data = await listMeetingNotes({
        status: loadStatus,
        search: searchApplied || undefined,
        meeting_name_id: loadMeetingNameId || undefined,
        page,
        page_size: pageSize,
      })
      const normalized = normalizeBatchPage(data, pageSize)
      setRows(normalized.items)
      setForms(Object.fromEntries(normalized.items.map((row) => [row.id, formFromNote(row)])))
      setTotal(normalized.total)
      setPages(normalized.pages)
      if (normalized.page !== page) setPage(normalized.page)
      setSelectedIds(new Set())
    } catch (err) {
      setError(err.message || 'Failed to load meeting notes')
      setRows([])
      setTotal(0)
      setPages(1)
    } finally {
      setLoading(false)
    }
  }, [asPopup, loadStatus, loadMeetingNameId, searchApplied, page, pageSize])

  useEffect(() => { load() }, [load])

  const setDraftField = (key, value) => {
    setDraft((prev) => ({ ...prev, [key]: value }))
  }

  const setField = (id, key, value) => {
    setForms((prev) => ({
      ...prev,
      [id]: { ...(prev[id] || {}), [key]: value },
    }))
  }

  const todayMax = indiaToday()

  const buildStagedRow = (source) => ({
    localId: nextDraftRowId(),
    note_date: source.note_date || todayMax,
    given_by: source.given_by || '',
    meeting_name: (source.meeting_name || '').trim(),
    description: (source.description || '').trim(),
    deadline_date: source.deadline_date || '',
    action_by_owner: source.action_by_owner || '',
    module_id: source.module_id || '',
    images: [...(source.images || [])],
  })

  const handleAddRow = () => {
    const description = (draft.description || '').trim()
    if (!description) {
      setError('Description is required before adding a row.')
      return
    }
    if (draft.note_date && draft.note_date > todayMax) {
      setError('Meeting date cannot be in the future.')
      return
    }
    setError('')
    setMessage('')
    setDraftRows((prev) => [...prev, buildStagedRow(draft)])
    setDraft((prev) => ({
      ...prev,
      description: '',
      images: [],
    }))
    if (imageInputRef.current) imageInputRef.current.value = ''
  }

  const setDraftRowField = (localId, key, value) => {
    setDraftRows((prev) => prev.map((row) => (
      row.localId === localId ? { ...row, [key]: value } : row
    )))
  }

  const removeDraftRow = (localId) => {
    setDraftRows((prev) => prev.filter((row) => row.localId !== localId))
    setExpandedDraftIds((prev) => {
      if (!prev.has(localId)) return prev
      const next = new Set(prev)
      next.delete(localId)
      return next
    })
  }

  const toggleDraftExpanded = (localId) => {
    setExpandedDraftIds((prev) => {
      const next = new Set(prev)
      if (next.has(localId)) next.delete(localId)
      else next.add(localId)
      return next
    })
  }

  const handleSaveAll = async () => {
    let pending = [...draftRows]
    const liveDescription = (draft.description || '').trim()
    if (liveDescription) {
      if (draft.note_date && draft.note_date > todayMax) {
        setError('Meeting date cannot be in the future.')
        return
      }
      pending = [...pending, buildStagedRow(draft)]
    }
    if (!pending.length) {
      setError('Add at least one description row before saving.')
      return
    }
    for (let i = 0; i < pending.length; i += 1) {
      const row = pending[i]
      if (!(row.description || '').trim()) {
        setError(`Row ${i + 1}: description is required.`)
        return
      }
      if (row.note_date && row.note_date > todayMax) {
        setError(`Row ${i + 1}: meeting date cannot be in the future.`)
        return
      }
    }

    setSaving(true)
    setError('')
    setMessage('')
    try {
      for (const row of pending) {
        const form = new FormData()
        form.append('description', (row.description || '').trim())
        if (row.note_date) form.append('note_date', row.note_date)
        if (row.given_by) form.append('given_by', row.given_by)
        form.append('meeting_name', (row.meeting_name || '').trim())
        if (row.deadline_date) form.append('deadline_date', row.deadline_date)
        if (row.action_by_owner) form.append('action_by_owner', row.action_by_owner)
        if (row.module_id) form.append('module_id', row.module_id)
        ;(row.images || []).forEach((file) => form.append('images', file))
        await createMeetingNote(form)
      }
      setMessage(`Saved ${pending.length} meeting note${pending.length === 1 ? '' : 's'}.`)
      setDraftRows([])
      setExpandedDraftIds(new Set())
      setDraft((prev) => ({
        ...emptyDraft(loginName),
        meeting_name: prev.meeting_name,
        given_by: prev.given_by || loginName,
        note_date: prev.note_date || indiaToday(),
        module_id: prev.module_id,
        action_by_owner: prev.action_by_owner,
        deadline_date: prev.deadline_date,
      }))
      if (imageInputRef.current) imageInputRef.current.value = ''
      refreshMeetingNames()
      if (!asPopup) {
        if (loadStatus !== 'pending' && loadStatus !== 'all') setLoadStatus('pending')
        else await load()
      }
    } catch (err) {
      setError(err.message || 'Failed to save meeting notes')
    } finally {
      setSaving(false)
    }
  }

  const handleUpdate = async (row) => {
    if (row.status === 'pushed') return
    const formState = forms[row.id] || formFromNote(row)
    const description = (formState.description || '').trim()
    if (!description) {
      setError(`Note #${row.id}: description is required.`)
      return
    }
    if (formState.note_date && formState.note_date > todayMax) {
      setError(`Note #${row.id}: meeting date cannot be in the future.`)
      return
    }
    setSavingId(row.id)
    setError('')
    setMessage('')
    try {
      const form = new FormData()
      form.append('description', description)
      form.append('note_date', formState.note_date || '')
      form.append('given_by', formState.given_by || '')
      form.append('meeting_name', (formState.meeting_name || '').trim())
      form.append('deadline_date', formState.deadline_date || '')
      form.append('action_by_owner', formState.action_by_owner || '')
      form.append('module_id', formState.module_id || '')
      await updateMeetingNote(row.id, form)
      setMessage(`Updated meeting note #${row.id}.`)
      refreshMeetingNames()
      await load()
    } catch (err) {
      setError(err.message || 'Failed to update meeting note')
    } finally {
      setSavingId(null)
    }
  }

  const handlePush = async () => {
    const ids = [...selectedIds]
    if (!ids.length) {
      setError('Select at least one pending note to push.')
      return
    }
    const pending = rows.filter((row) => selectedIds.has(row.id) && row.status === 'pending')
    if (!pending.length) {
      setError('Only pending notes can be pushed to feedback.')
      return
    }
    if (!window.confirm(
      `Push ${pending.length} meeting note(s) into Feedback? They will take the next shared serial number(s).`,
    )) return
    setPushing(true)
    setError('')
    setMessage('')
    try {
      const result = await pushMeetingNotes(pending.map((row) => row.id), { dryRun: false })
      setMessage(result.message || `Pushed ${result.count} note(s) to feedback.`)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to push to feedback')
    } finally {
      setPushing(false)
    }
  }

  const toggleSelected = (id, checked) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (checked) next.add(id)
      else next.delete(id)
      return next
    })
  }

  const pendingOnPage = rows.filter((row) => row.status === 'pending')
  const allPendingSelected = pendingOnPage.length > 0 && pendingOnPage.every((row) => selectedIds.has(row.id))
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = Math.min(page * pageSize, total)
  const rosterNames = roster.map(rosterLabel).filter(Boolean)
  const raisedByOptions = [...rosterNames]
  if (draft.given_by && !raisedByOptions.includes(draft.given_by)) {
    raisedByOptions.unshift(draft.given_by)
  }

  const entryForm = (
    <section className={`${styles.panel} ${styles.entryPanel}`}>
      <div className={styles.panelHead}>
        <span className={styles.panelTitle}>NEW MEETING NOTE</span>
        <div className={styles.panelHeadMeta}>
          <label className={styles.panelHeadField}>
            <span>Date</span>
            <DateInput
              className={`${styles.control} ${styles.panelHeadDate}`}
              type="date"
              value={draft.note_date}
              max={todayMax}
              onChange={(e) => setDraftField('note_date', e.target.value)}
            />
          </label>
        </div>
      </div>
      <div className={styles.panelBody}>
        <div className={styles.meetingNameRow}>
          <label className={`${styles.field} ${styles.meetingNameField}`}>
            <span className={styles.label}>Meeting name</span>
            <input
              className={`${styles.control} ${styles.meetingNameControl}`}
              value={draft.meeting_name}
              list={meetingNameListId}
              onChange={(e) => setDraftField('meeting_name', e.target.value)}
              placeholder="Select or type new"
              autoComplete="off"
              maxLength={500}
            />
          </label>
          <label className={`${styles.field} ${styles.raisedByField}`}>
            <span className={styles.label}>Raised by</span>
            <select
              className={styles.control}
              value={draft.given_by}
              onChange={(e) => setDraftField('given_by', e.target.value)}
            >
              <option value="">Select user</option>
              {raisedByOptions.map((name) => (
                <option key={name} value={name}>{name}</option>
              ))}
            </select>
          </label>
        </div>
        <div className={styles.meetingDescRow}>
          <label className={`${styles.field} ${styles.issueField}`}>
            <span className={styles.label}>
              Description <abbr className={styles.req} title="Required">*</abbr>
            </span>
            <textarea
              className={`${styles.area} ${styles.issueArea}`}
              rows={3}
              value={draft.description}
              onChange={(e) => setDraftField('description', e.target.value)}
              placeholder="What was discussed / decided"
            />
          </label>
          <div className={styles.meetingAddSlot}>
            <button type="button" className={styles.btnPrimary} disabled={saving} onClick={handleAddRow}>
              Add
            </button>
          </div>
        </div>
        <div className={`${styles.entryMetaRow} ${styles.meetingMetaRow}`}>
          <label className={`${styles.field} ${styles.meetingModuleField}`}>
            <span className={styles.label}>Module</span>
            <select
              className={styles.control}
              value={draft.module_id}
              onChange={(e) => setDraftField('module_id', e.target.value)}
            >
              <option value="">Optional</option>
              {modules.map((module) => (
                <option key={module.id} value={module.id}>{module.name}</option>
              ))}
            </select>
          </label>
          <label className={`${styles.field} ${styles.meetingOwnerField}`}>
            <span className={styles.label}>Owner</span>
            <select
              className={styles.control}
              value={draft.action_by_owner}
              onChange={(e) => setDraftField('action_by_owner', e.target.value)}
            >
              <option value="">Optional</option>
              {leaders.map((leader) => (
                <option key={leader.name} value={leader.name}>{leader.name}</option>
              ))}
              {draft.action_by_owner && !leaders.some((l) => l.name === draft.action_by_owner) ? (
                <option value={draft.action_by_owner}>{draft.action_by_owner}</option>
              ) : null}
            </select>
          </label>
          <label className={`${styles.field} ${styles.meetingDeadlineField}`}>
            <span className={styles.label}>Deadline</span>
            <DateInput
              className={styles.control}
              type="date"
              value={draft.deadline_date}
              onChange={(e) => setDraftField('deadline_date', e.target.value)}
            />
          </label>
          <div className={`${styles.field} ${styles.imagesField} ${styles.meetingImagesField}`}>
            <span className={styles.label}>Images</span>
            <div className={styles.imageRow}>
              <div className={styles.filePick}>
                <span className={`${styles.control} ${styles.fileBtn}`}>
                  {(draft.images || []).length
                    ? `${draft.images.length}/${MAX_IMAGES} attached`
                    : 'Attach images'}
                </span>
                <input
                  ref={imageInputRef}
                  className={styles.fileOverlay}
                  type="file"
                  accept="image/*"
                  multiple
                  onChange={(e) => {
                    const picked = Array.from(e.target.files || [])
                    if (picked.length) {
                      setDraft((prev) => ({
                        ...prev,
                        images: mergeImages(prev.images, picked),
                      }))
                    }
                    e.target.value = ''
                  }}
                />
              </div>
            </div>
          </div>
          <div className={`${styles.submitSlot} ${styles.meetingSubmitSlot}`}>
            <button
              type="button"
              className={styles.btnPrimary}
              disabled={saving || (!draftRows.length && !(draft.description || '').trim())}
              onClick={handleSaveAll}
            >
              {saving
                ? 'Saving…'
                : `Save all${draftRows.length || (draft.description || '').trim() ? ` (${draftRows.length + ((draft.description || '').trim() ? 1 : 0)})` : ''}`}
            </button>
          </div>
        </div>

        {draftRows.length ? (
          <div className={styles.meetingDraftWrap}>
            <div className={styles.meetingDraftHead}>
              <span>Pending rows ({draftRows.length}) — edit date / raised by per row if needed, then Save all</span>
            </div>
            <div className={`${styles.tableWrap} ${styles.sheetTableWrap}`}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th>Meeting name</th>
                    <th>Description</th>
                    <th>Date</th>
                    <th>Raised by</th>
                    <th>Remove</th>
                  </tr>
                </thead>
                <tbody>
                  {draftRows.map((row, index) => {
                    const rowRaised = [...rosterNames]
                    if (row.given_by && !rowRaised.includes(row.given_by)) {
                      rowRaised.unshift(row.given_by)
                    }
                    const expanded = expandedDraftIds.has(row.localId)
                    return (
                      <tr key={row.localId} className={styles.meetingDraftRow}>
                        <td>
                          <input
                            className={`${styles.control} ${styles.meetingDraftCompact}`}
                            value={row.meeting_name}
                            list={meetingNameListId}
                            onChange={(e) => setDraftRowField(row.localId, 'meeting_name', e.target.value)}
                            placeholder="Meeting name"
                            autoComplete="off"
                            maxLength={500}
                          />
                        </td>
                        <td className={styles.meetingDraftDescCell}>
                          {expanded ? (
                            <div className={styles.meetingDraftExpand}>
                              <textarea
                                className={`${styles.area} ${styles.meetingDraftArea}`}
                                rows={3}
                                value={row.description}
                                onChange={(e) => setDraftRowField(row.localId, 'description', e.target.value)}
                              />
                              <button
                                type="button"
                                className={styles.meetingDotsBtn}
                                onClick={() => toggleDraftExpanded(row.localId)}
                                aria-label="Collapse description"
                                title="Collapse"
                              >
                                …
                              </button>
                            </div>
                          ) : (
                            <div className={styles.meetingDraftCollapsed}>
                              <span className={styles.meetingDraftEllipsis} title={row.description}>
                                {row.description || '—'}
                              </span>
                              <button
                                type="button"
                                className={styles.meetingDotsBtn}
                                onClick={() => toggleDraftExpanded(row.localId)}
                                aria-label="Expand description"
                                title="Expand"
                              >
                                …
                              </button>
                            </div>
                          )}
                        </td>
                        <td>
                          <DateInput
                            className={`${styles.control} ${styles.meetingDraftCompact}`}
                            type="date"
                            value={row.note_date || ''}
                            max={todayMax}
                            onChange={(e) => setDraftRowField(row.localId, 'note_date', e.target.value)}
                          />
                        </td>
                        <td>
                          <select
                            className={`${styles.control} ${styles.meetingDraftCompact}`}
                            value={row.given_by}
                            onChange={(e) => setDraftRowField(row.localId, 'given_by', e.target.value)}
                          >
                            <option value="">—</option>
                            {rowRaised.map((name) => (
                              <option key={`${row.localId}-${name}`} value={name}>{name}</option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <button
                            type="button"
                            className={styles.btn}
                            onClick={() => removeDraftRow(row.localId)}
                            aria-label={`Remove pending row ${index + 1}`}
                          >
                            Remove
                          </button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </div>
    </section>
  )

  const meetingNameList = (
    <datalist id={meetingNameListId}>
      {meetingNames.map((item) => (
        <option key={item.id || item.name} value={item.name} />
      ))}
    </datalist>
  )

  if (asPopup) {
    const floatStyle = {
      left: floatPos.x == null ? '50%' : `${floatPos.x}px`,
      top: `${floatPos.y == null ? 72 : floatPos.y}px`,
      transform: floatPos.x == null ? 'translateX(-50%)' : 'none',
    }
    return createPortal(
      <div
        className={`${styles.modal} ${styles.modalForm} ${styles.meetingFloat}`}
        role="dialog"
        aria-modal="false"
        aria-labelledby="meeting-notes-popup-title"
        style={floatStyle}
      >
        <div
          className={`${styles.modalHead} ${styles.meetingFloatHead}`}
          onPointerDown={onFloatDragStart}
        >
          <div>
            <h2 id="meeting-notes-popup-title">Meeting Notes</h2>
            <p>Add multiple descriptions under one meeting name, then Save all. Drag the header to move. Push from the Meeting Notes tab when ready.</p>
          </div>
          <button type="button" className={styles.btn} onClick={onClose}>Close</button>
        </div>
        {message && <div className={styles.ok}>{message}</div>}
        {error && <div className={styles.err}>{error}</div>}
        {entryForm}
        {meetingNameList}
      </div>,
      document.body,
    )
  }

  return (
    <div className={styles.page}>
      <div className={`${styles.head} ${styles.stickyPageHead}`}>
        <h1>Meeting Notes</h1>
        <p>Add multiple description rows under the same meeting name, edit date / raised by per row if needed, then Save all. Each row becomes its own note. Push selected notes into Feedback when ready.</p>
      </div>
      {message && <div className={styles.ok}>{message}</div>}
      {error && <div className={styles.err}>{error}</div>}

      {entryForm}
      {meetingNameList}

      <section className={styles.panel}>
        <div className={`${styles.toolbar} ${styles.manageToolbar}`}>
          <div className={styles.toolbarRow}>
            <label className={styles.dateField}>
              Show
              <select
                className={styles.control}
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                {STATUS_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </label>
            <label className={styles.dateField}>
              Meeting name
              <select
                className={styles.control}
                value={meetingNameFilter}
                onChange={(e) => setMeetingNameFilter(e.target.value)}
              >
                <option value="">All meetings</option>
                {meetingNames.map((item) => (
                  <option key={item.id} value={String(item.id)}>{item.name}</option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className={styles.btnPrimary}
              disabled={loading}
              onClick={() => {
                setLoadStatus(statusFilter)
                setLoadMeetingNameId(meetingNameFilter)
              }}
            >
              Load
            </button>
            <input
              className={`${styles.control} ${styles.search}`}
              type="search"
              value={search}
              placeholder="Search notes…"
              onChange={(e) => setSearch(e.target.value)}
            />
            <button
              type="button"
              className={styles.btnPrimary}
              disabled={pushing || !selectedIds.size}
              onClick={handlePush}
            >
              {pushing ? 'Pushing…' : `Push to feedback${selectedIds.size ? ` (${selectedIds.size})` : ''}`}
            </button>
            <div className={styles.toolbarPager}>
              <span>{total === 0 ? 'No rows' : `Showing ${from}–${to} of ${total}`}</span>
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
        </div>

        <div ref={tableScrollRef} className={`${styles.tableWrap} ${styles.sheetTableWrap} ${styles.manageScroll}`}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th className={styles.checkHead}>
                  <input
                    type="checkbox"
                    checked={allPendingSelected}
                    disabled={!pendingOnPage.length}
                    onChange={(e) => {
                      const checked = e.target.checked
                      setSelectedIds((prev) => {
                        const next = new Set(prev)
                        pendingOnPage.forEach((row) => {
                          if (checked) next.add(row.id)
                          else next.delete(row.id)
                        })
                        return next
                      })
                    }}
                    aria-label="Select all pending on this page"
                  />
                </th>
                <th>ID</th>
                <th>Meeting name</th>
                <th>Description</th>
                <th>Date</th>
                <th>Raised by</th>
                <th>Module</th>
                <th>Images</th>
                <th>Owner</th>
                <th>Deadline</th>
                <th>Status</th>
                <th>Feedback #</th>
                <th>Save</th>
                <th>Created by</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td className={styles.empty} colSpan={14}>Loading…</td></tr>
              ) : rows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={14}>No meeting notes for this filter.</td></tr>
              ) : rows.map((row) => {
                const form = forms[row.id] || formFromNote(row)
                const locked = row.status === 'pushed'
                const rowRaisedBy = [...rosterNames]
                if (form.given_by && !rowRaisedBy.includes(form.given_by)) {
                  rowRaisedBy.unshift(form.given_by)
                }
                return (
                  <tr key={row.id}>
                    <td>
                      <input
                        type="checkbox"
                        checked={selectedIds.has(row.id)}
                        disabled={locked}
                        onChange={(e) => toggleSelected(row.id, e.target.checked)}
                        aria-label={`Select note ${row.id}`}
                      />
                    </td>
                    <td>{row.id}</td>
                    <td>
                      {locked ? (row.meeting_name || '—') : (
                        <input
                          className={styles.control}
                          value={form.meeting_name}
                          list={meetingNameListId}
                          onChange={(e) => setField(row.id, 'meeting_name', e.target.value)}
                          placeholder="Select or type"
                          autoComplete="off"
                        />
                      )}
                    </td>
                    <td>
                      {locked ? (
                        <div>{row.description}</div>
                      ) : (
                        <textarea
                          className={styles.area}
                          rows={2}
                          value={form.description}
                          onChange={(e) => setField(row.id, 'description', e.target.value)}
                        />
                      )}
                    </td>
                    <td>
                      {locked ? formatDate(row.note_date) : (
                        <DateInput
                          className={styles.control}
                          type="date"
                          value={form.note_date || ''}
                          max={todayMax}
                          onChange={(e) => setField(row.id, 'note_date', e.target.value)}
                        />
                      )}
                    </td>
                    <td>
                      {locked ? (row.given_by || '—') : (
                        <select
                          className={styles.control}
                          value={form.given_by}
                          onChange={(e) => setField(row.id, 'given_by', e.target.value)}
                        >
                          <option value="">—</option>
                          {rowRaisedBy.map((name) => (
                            <option key={name} value={name}>{name}</option>
                          ))}
                        </select>
                      )}
                    </td>
                    <td>
                      {locked ? (row.module_name || '—') : (
                        <select
                          className={styles.control}
                          value={form.module_id}
                          onChange={(e) => setField(row.id, 'module_id', e.target.value)}
                        >
                          <option value="">—</option>
                          {modules.map((module) => (
                            <option key={module.id} value={module.id}>{module.name}</option>
                          ))}
                        </select>
                      )}
                    </td>
                    <td>
                      {(row.images || []).length ? (
                        <div className={styles.previews}>
                          {row.images.map((img) => (
                            <button
                              key={img.id || img.slot}
                              type="button"
                              className={styles.linkish}
                              onClick={() => setImagePreview({
                                ...img,
                                url: img.url || `/api/feedback/meeting-notes/${row.id}/images/${img.id}`,
                              })}
                            >
                              {img.original_filename || `Image ${img.slot}`}
                            </button>
                          ))}
                        </div>
                      ) : '—'}
                    </td>
                    <td>
                      {locked ? (row.action_by_owner || '—') : (
                        <select
                          className={styles.control}
                          value={form.action_by_owner}
                          onChange={(e) => setField(row.id, 'action_by_owner', e.target.value)}
                        >
                          <option value="">—</option>
                          {leaders.map((leader) => (
                            <option key={leader.name} value={leader.name}>{leader.name}</option>
                          ))}
                          {form.action_by_owner && !leaders.some((l) => l.name === form.action_by_owner) ? (
                            <option value={form.action_by_owner}>{form.action_by_owner}</option>
                          ) : null}
                        </select>
                      )}
                    </td>
                    <td>
                      {locked ? formatDate(row.deadline_date) : (
                        <DateInput
                          className={styles.control}
                          type="date"
                          value={form.deadline_date || ''}
                          onChange={(e) => setField(row.id, 'deadline_date', e.target.value)}
                        />
                      )}
                    </td>
                    <td>{row.status === 'pushed' ? 'Pushed to feedback' : 'Pending'}</td>
                    <td>
                      {row.feedback_serial_no != null ? `#${row.feedback_serial_no}` : '—'}
                    </td>
                    <td>
                      {locked ? (
                        <span className={styles.hint} title={formatGivenAt(row.updated_at)}>Pushed</span>
                      ) : (
                        <button
                          type="button"
                          className={styles.btnPrimary}
                          disabled={savingId === row.id}
                          onClick={() => handleUpdate(row)}
                        >
                          {savingId === row.id ? 'Saving…' : 'Update'}
                        </button>
                      )}
                    </td>
                    <td>{row.entered_by || '—'}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>

      {imagePreview ? (
        <ImageViewer
          url={imagePreview.url}
          name={imagePreview.original_filename}
          onClose={() => setImagePreview(null)}
        />
      ) : null}
    </div>
  )
}
