import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { archiveStatus, createStatus, listStatuses, updateStatus } from './api'
import styles from './customer.module.css'
import { formatDate } from '../../lib/dateFormat'

const EMPTY = {
  name: '',
  description: '',
  status: 'active',
  is_closed: false,
  counts_toward_aging: false,
  deadline_mandatory: false,
  resolution_remarks_required: false,
  auto_after_hours: '',
  auto_next_status_id: '',
  auto_developer_remarks: '',
  sort_order: 0,
  applies_to_feedback: true,
  applies_to_rtm: false,
}

function autoPayload(form) {
  const hoursRaw = String(form.auto_after_hours ?? '').trim()
  const nextRaw = String(form.auto_next_status_id ?? '').trim()
  return {
    auto_after_hours: hoursRaw === '' ? null : Number(hoursRaw),
    auto_next_status_id: nextRaw === '' ? null : Number(nextRaw),
    auto_developer_remarks: form.auto_developer_remarks || '',
  }
}

function autoLabel(row, byId) {
  if (!row.auto_after_hours || !row.auto_next_status_id) return '—'
  const next = byId.get(row.auto_next_status_id)
  const nextName = next?.name || `#${row.auto_next_status_id}`
  return `→ ${nextName} @ ${row.auto_after_hours}h`
}

export default function Statuses() {
  const [rows, setRows] = useState([])
  const [activeRows, setActiveRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [formError, setFormError] = useState('')
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY)
  const [saving, setSaving] = useState(false)
  // Default active — archived rows (and seed re-inserts after a rename) stay out of the way.
  const [statusFilter, setStatusFilter] = useState('active')

  const load = async (filter = statusFilter) => {
    setLoading(true)
    setError('')
    try {
      const [listed, active] = await Promise.all([
        listStatuses(filter),
        listStatuses('active'),
      ])
      setRows(listed || [])
      setActiveRows(active || [])
    } catch (err) {
      setError(err.message || 'Failed to load statuses')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load(statusFilter) }, [statusFilter])

  const closeModal = () => {
    setOpen(false)
    setFormError('')
  }

  const openCreate = () => {
    setEditing(null)
    setForm(EMPTY)
    setFormError('')
    setOpen(true)
  }

  const openEdit = (row) => {
    setEditing(row)
    setForm({
      name: row.name || '',
      description: row.description || '',
      status: row.status || 'active',
      is_closed: Boolean(row.is_closed),
      counts_toward_aging: Boolean(row.counts_toward_aging),
      deadline_mandatory: Boolean(row.deadline_mandatory),
      resolution_remarks_required: Boolean(row.resolution_remarks_required),
      auto_after_hours: row.auto_after_hours != null ? String(row.auto_after_hours) : '',
      auto_next_status_id: row.auto_next_status_id != null ? String(row.auto_next_status_id) : '',
      auto_developer_remarks: row.auto_developer_remarks || '',
      sort_order: Number(row.sort_order) || 0,
      applies_to_feedback: row.applies_to_feedback !== false,
      applies_to_rtm: Boolean(row.applies_to_rtm),
    })
    setFormError('')
    setOpen(true)
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    setSaving(true)
    setFormError('')
    setError('')
    try {
      const auto = autoPayload(form)
      if ((auto.auto_after_hours == null) !== (auto.auto_next_status_id == null)) {
        setFormError('Auto-update needs both hours and a next status, or leave both empty')
        setSaving(false)
        return
      }
      if (auto.auto_after_hours != null && Number.isNaN(auto.auto_after_hours)) {
        setFormError('Auto-update hours must be a number')
        setSaving(false)
        return
      }
      if (
        editing
        && auto.auto_next_status_id != null
        && Number(auto.auto_next_status_id) === Number(editing.id)
      ) {
        setFormError('Auto-update next status cannot be the same status')
        setSaving(false)
        return
      }
      const payload = {
        ...form,
        ...auto,
        sort_order: Number(form.sort_order) || 0,
      }
      if (editing) await updateStatus(editing.id, payload)
      else await createStatus(payload)
      closeModal()
      await load()
    } catch (err) {
      setFormError(err.message || 'Failed to save status')
    } finally {
      setSaving(false)
    }
  }

  const handleArchive = async (row) => {
    if (!window.confirm(`Archive status "${row.name}"? It leaves the active list (switch the Status filter to see archived).`)) return
    setError('')
    try {
      await archiveStatus(row.id)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to archive status')
    }
  }

  const byId = new Map(activeRows.map((row) => [row.id, row]))
  const nextOptions = activeRows.filter((row) => !editing || row.id !== editing.id)

  const modal = open ? createPortal(
    <div className={`${styles.backdrop} ${styles.surveyBackdrop}`} onClick={closeModal}>
      <form className={`${styles.modal} ${styles.modalStatus}`} onClick={(e) => e.stopPropagation()} onSubmit={handleSubmit}>
        <div className={styles.head}>
          <h1>{editing ? 'Edit status' : 'Create status'}</h1>
        </div>
        {formError && <div className={styles.err}>{formError}</div>}

        <div className={styles.modalStatusRow}>
          <label className={`${styles.field} ${styles.modalStatusName}`}>
            <span className={styles.label}>Name</span>
            <input className={styles.control} required value={form.name} onChange={(e) => setForm((prev) => ({ ...prev, name: e.target.value }))} />
          </label>
          <label className={`${styles.field} ${styles.modalStatusSort}`}>
            <span className={styles.label}>Sort order</span>
            <input
              className={styles.control}
              type="number"
              min={0}
              max={9999}
              value={form.sort_order}
              onChange={(e) => setForm((prev) => ({ ...prev, sort_order: e.target.value }))}
            />
          </label>
          <label className={`${styles.field} ${styles.modalStatusRecord}`}>
            <span className={styles.label}>Record status</span>
            <select className={styles.control} value={form.status} onChange={(e) => setForm((prev) => ({ ...prev, status: e.target.value }))}>
              <option value="active">active</option>
              <option value="archived">archived</option>
            </select>
          </label>
        </div>
        <label className={styles.field} style={{ marginTop: 10 }}>
          <span className={styles.label}>Description</span>
          <input
            className={styles.control}
            value={form.description}
            onChange={(e) => setForm((prev) => ({ ...prev, description: e.target.value }))}
          />
        </label>

        <div className={styles.modalStatusChecks}>
          <label className={styles.field}>
            <input
              type="checkbox"
              checked={form.is_closed}
              onChange={(e) => setForm((prev) => ({ ...prev, is_closed: e.target.checked }))}
            />
            <span className={styles.label}>Counts as closed / resolved</span>
          </label>
          <label className={styles.field}>
            <input
              type="checkbox"
              checked={form.counts_toward_aging}
              onChange={(e) => setForm((prev) => ({ ...prev, counts_toward_aging: e.target.checked }))}
            />
            <span className={styles.label}>Counts toward aging reports</span>
          </label>
          <label className={styles.field}>
            <input
              type="checkbox"
              checked={form.deadline_mandatory}
              onChange={(e) => setForm((prev) => ({ ...prev, deadline_mandatory: e.target.checked }))}
            />
            <span className={styles.label}>Deadline mandatory</span>
          </label>
          <label className={styles.field}>
            <input
              type="checkbox"
              checked={form.resolution_remarks_required}
              onChange={(e) => setForm((prev) => ({ ...prev, resolution_remarks_required: e.target.checked }))}
            />
            <span className={styles.label}>Resolution remarks required</span>
          </label>
          <label className={styles.field}>
            <input
              type="checkbox"
              checked={form.applies_to_feedback}
              onChange={(e) => setForm((prev) => ({ ...prev, applies_to_feedback: e.target.checked }))}
            />
            <span className={styles.label}>Applicable to feedback management</span>
          </label>
          <label className={styles.field}>
            <input
              type="checkbox"
              checked={form.applies_to_rtm}
              onChange={(e) => setForm((prev) => ({ ...prev, applies_to_rtm: e.target.checked }))}
            />
            <span className={styles.label}>Applicable to RTM management</span>
          </label>
        </div>

        <div className={styles.head} style={{ marginTop: 16 }}>
          <h2 style={{ fontSize: 15, margin: 0 }}>Auto-update status</h2>
          <p style={{ margin: '4px 0 0', opacity: 0.8, fontSize: 13 }}>
            Leave hours and next status empty to disable. A background job applies due moves every few minutes.
          </p>
        </div>
        <div className={styles.modalStatusGrid}>
          <label className={styles.field}>
            <span className={styles.label}>After (hours)</span>
            <input
              className={styles.control}
              type="number"
              min={1}
              max={8760}
              placeholder="e.g. 72"
              value={form.auto_after_hours}
              onChange={(e) => setForm((prev) => ({ ...prev, auto_after_hours: e.target.value }))}
            />
          </label>
          <label className={styles.field}>
            <span className={styles.label}>Next status</span>
            <select
              className={styles.control}
              value={form.auto_next_status_id}
              onChange={(e) => setForm((prev) => ({ ...prev, auto_next_status_id: e.target.value }))}
            >
              <option value="">— none —</option>
              {nextOptions.map((row) => (
                <option key={row.id} value={row.id}>{row.name}</option>
              ))}
            </select>
          </label>
          <label className={`${styles.field} ${styles.modalStatusSpan}`}>
            <span className={styles.label}>Developer remarks on auto-update</span>
            <input
              className={styles.control}
              placeholder="e.g. automatically closed after 72 hours"
              value={form.auto_developer_remarks}
              onChange={(e) => setForm((prev) => ({ ...prev, auto_developer_remarks: e.target.value }))}
            />
          </label>
        </div>

        <div className={styles.actions} style={{ marginTop: 14, justifyContent: 'flex-end' }}>
          <button type="button" className={styles.btn} onClick={closeModal}>Cancel</button>
          <button type="submit" className={styles.btnPrimary} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
        </div>
      </form>
    </div>,
    document.body,
  ) : null

  return (
    <div className={styles.page}>
      <div className={styles.head}>
        <h1>Statuses</h1>
        <p>Create and list development statuses. Tick which screen each status applies to. Existing statuses stay on feedback; Open, In Progress and Closed also apply to RTM.</p>
      </div>
      {error && <div className={styles.err}>{error}</div>}
      <div className={styles.actions}>
        <label className={styles.field} style={{ margin: 0, minWidth: 160 }}>
          <span className={styles.label}>Status</span>
          <select
            className={styles.control}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="active">active</option>
            <option value="archived">archived</option>
            <option value="all">all</option>
          </select>
        </label>
        <button type="button" className={styles.btnPrimary} onClick={openCreate}>Create status</button>
      </div>
      <section className={styles.panel}>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Name</th>
                <th>Description</th>
                <th>Closed</th>
                <th>Aging</th>
                <th>Deadline</th>
                <th>Remarks</th>
                <th>Feedback</th>
                <th>RTM</th>
                <th>Auto-update</th>
                <th>Order</th>
                <th>Status</th>
                <th>Created</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td className={styles.empty} colSpan={13}>Loading…</td></tr>
              ) : rows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={13}>No statuses yet.</td></tr>
              ) : rows.map((row) => (
                <tr key={row.id}>
                  <td>{row.name}</td>
                  <td>{row.description || '—'}</td>
                  <td>{row.is_closed ? 'Yes' : 'No'}</td>
                  <td>{row.counts_toward_aging ? 'Yes' : 'No'}</td>
                  <td>{row.deadline_mandatory ? 'Yes' : 'No'}</td>
                  <td>{row.resolution_remarks_required ? 'Yes' : 'No'}</td>
                  <td>{row.applies_to_feedback !== false ? 'Yes' : 'No'}</td>
                  <td>{row.applies_to_rtm ? 'Yes' : 'No'}</td>
                  <td>{autoLabel(row, byId)}</td>
                  <td>{row.sort_order}</td>
                  <td><span className={styles.badge}>{row.status}</span></td>
                  <td>{row.created_at ? formatDate(row.created_at) : '—'}</td>
                  <td className={styles.actions}>
                    <button type="button" className={styles.btn} onClick={() => openEdit(row)}>Edit</button>
                    {row.status === 'active' && (
                      <button type="button" className={styles.btnDanger} onClick={() => handleArchive(row)}>Archive</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      {modal}
    </div>
  )
}
