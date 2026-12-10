import { useEffect, useState } from 'react'
import { archiveModule, createModule, listModules, updateModule } from './api'
import styles from './customer.module.css'
import { formatDate } from '../../lib/dateFormat'

const EMPTY = { name: '', description: '', status: 'active' }

export default function Modules() {
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY)
  const [saving, setSaving] = useState(false)

  const load = async () => {
    setLoading(true)
    setError('')
    try {
      setRows(await listModules() || [])
    } catch (err) {
      setError(err.message || 'Failed to load modules')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const openCreate = () => {
    setEditing(null)
    setForm(EMPTY)
    setOpen(true)
  }

  const openEdit = (row) => {
    setEditing(row)
    setForm({ name: row.name || '', description: row.description || '', status: row.status || 'active' })
    setOpen(true)
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    setSaving(true)
    setError('')
    try {
      if (editing) await updateModule(editing.id, form)
      else await createModule(form)
      setOpen(false)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to save module')
    } finally {
      setSaving(false)
    }
  }

  const handleArchive = async (row) => {
    if (!window.confirm(`Archive module "${row.name}"?`)) return
    try {
      await archiveModule(row.id)
      await load()
    } catch (err) {
      setError(err.message || 'Failed to archive module')
    }
  }

  return (
    <div className={styles.page}>
      <div className={styles.head}>
        <h1>Modules</h1>
        <p>Create and list the modules customers can attach feedback to.</p>
      </div>
      {error && <div className={styles.err}>{error}</div>}
      <div className={styles.actions}>
        <button type="button" className={styles.btnPrimary} onClick={openCreate}>Create module</button>
      </div>
      <section className={styles.panel}>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Name</th>
                <th>Description</th>
                <th>Status</th>
                <th>Created</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td className={styles.empty} colSpan={5}>Loading…</td></tr>
              ) : rows.length === 0 ? (
                <tr><td className={styles.empty} colSpan={5}>No modules yet.</td></tr>
              ) : rows.map((row) => (
                <tr key={row.id}>
                  <td>{row.name}</td>
                  <td>{row.description || '—'}</td>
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

      {open && (
        <div className={styles.backdrop} onClick={() => setOpen(false)}>
          <form className={`${styles.modal} ${styles.modalNarrow}`} onClick={(e) => e.stopPropagation()} onSubmit={handleSubmit}>
            <div className={styles.head}>
              <h1>{editing ? 'Edit module' : 'Create module'}</h1>
            </div>
            <label className={styles.field}>
              <span className={styles.label}>Name</span>
              <input className={styles.control} required value={form.name} onChange={(e) => setForm((prev) => ({ ...prev, name: e.target.value }))} />
            </label>
            <label className={styles.field} style={{ marginTop: 10 }}>
              <span className={styles.label}>Description</span>
              <textarea className={styles.area} value={form.description} onChange={(e) => setForm((prev) => ({ ...prev, description: e.target.value }))} />
            </label>
            <label className={styles.field} style={{ marginTop: 10 }}>
              <span className={styles.label}>Status</span>
              <select className={styles.control} value={form.status} onChange={(e) => setForm((prev) => ({ ...prev, status: e.target.value }))}>
                <option value="active">active</option>
                <option value="archived">archived</option>
              </select>
            </label>
            <div className={styles.actions} style={{ marginTop: 14, justifyContent: 'flex-end' }}>
              <button type="button" className={styles.btn} onClick={() => setOpen(false)}>Cancel</button>
              <button type="submit" className={styles.btnPrimary} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
