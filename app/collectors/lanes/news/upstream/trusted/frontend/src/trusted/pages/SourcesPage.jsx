import React, { useState } from 'react'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import SectionHeader from '../components/SectionHeader'
import FormDialog from '../components/FormDialog'
import ConfirmDialog from '../components/ConfirmDialog'
import Toast from '../components/Toast'
import Toggle from '../../components/ui/Toggle'
import GroupFilterDropdown from '../components/GroupFilterDropdown'

const EMPTY_FORM = { url: '', label: '', group: '', type: 'news', language: 'en', notes: '' }

const FIELDS = [
  { name: 'url', label: 'URL', full: true },
  { name: 'label', label: 'Label' },
  { name: 'group', label: 'Group' },
  { name: 'type', label: 'Type' },
  { name: 'language', label: 'Language' },
  { name: 'notes', label: 'Notes', type: 'textarea', full: true },
]

export default function SourcesPage() {
  const sources = useApiResource(() => tsApi.listSources(), [])
  const [groupFilter, setGroupFilter] = useState('')
  const [search, setSearch] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [editingId, setEditingId] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState(null)
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [toast, setToast] = useState(null)

  const urls = sources.data?.urls || []
  const groups = sources.data?.groups || {}

  const filtered = urls.filter((u) => {
    if (groupFilter && u.group !== groupFilter) return false
    if (search) {
      const text = `${u.url} ${u.label}`.toLowerCase()
      if (!text.includes(search.toLowerCase())) return false
    }
    return true
  })

  const notify = (message, isError) => {
    setToast({ message, isError })
    setTimeout(() => setToast(null), 6000)
  }

  const openAdd = () => { setEditingId(null); setForm(EMPTY_FORM); setFormError(null); setFormOpen(true) }
  const openEdit = (s) => { setEditingId(s.id); setForm({ ...EMPTY_FORM, ...s }); setFormError(null); setFormOpen(true) }

  const submitForm = async () => {
    if (!form.url.trim()) { setFormError('URL is required.'); return }
    setSubmitting(true)
    setFormError(null)
    try {
      if (editingId) {
        await tsApi.updateSource(editingId, form)
        notify('Source updated.')
      } else {
        await tsApi.createSource(form)
        notify('Source added.')
      }
      setFormOpen(false)
      sources.refetch()
    } catch (err) {
      setFormError(err.message || 'Failed to save source.')
    } finally {
      setSubmitting(false)
    }
  }

  const confirmDelete = async () => {
    setDeleting(true)
    try {
      await tsApi.deleteSource(deleteTarget.id)
      notify('Source deleted.')
      setDeleteTarget(null)
      sources.refetch()
    } catch (err) {
      notify(err.message || 'Failed to delete source.', true)
    } finally {
      setDeleting(false)
    }
  }

  const toggleEnabled = async (s) => {
    try {
      await tsApi.toggleSource(s.id)
      sources.refetch()
    } catch (err) {
      notify(err.message || 'Failed to toggle source.', true)
    }
  }

  return (
    <section className="view-section active">
      <Toast toast={toast} onClose={() => setToast(null)} />
      <div className="content-card" style={{ overflow: 'visible' }}>
        <SectionHeader
          title="Trusted Source URLs"
          subtitle={`${urls.length} configured source(s)`}
          actions={
            <>
              <button className="btn btn-sm btn-outline" onClick={sources.refetch} disabled={sources.loading}>
                <i className={`fa-solid fa-arrows-rotate ${sources.loading ? 'fa-spin' : ''}`}></i> Refresh
              </button>
              <button className="btn btn-sm btn-primary" onClick={openAdd}>
                <i className="fa-solid fa-plus"></i> Add URL
              </button>
            </>
          }
        />
        <div className="card-body" style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center', paddingBottom: 0, position: 'relative', zIndex: 40 }}>
          <GroupFilterDropdown
            value={groupFilter}
            onChange={(key) => setGroupFilter(key)}
            groups={groups}
            urls={urls}
          />
          <input
            className="form-control"
            style={{ maxWidth: '280px' }}
            placeholder="Search URL or label..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <div className="card-body p-0 scroll-table-container">
          <table className="data-table">
            <thead>
              <tr>
                <th>URL</th><th>Label</th><th>Group</th><th>Type</th><th>Language</th><th>Enabled</th><th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {sources.loading && (
                <tr><td colSpan={7} className="text-center py-5 text-muted"><i className="fa-solid fa-spinner fa-spin"></i> Loading sources...</td></tr>
              )}
              {sources.error && (
                <tr><td colSpan={7} className="text-center py-5 text-muted">Failed to load sources.</td></tr>
              )}
              {!sources.loading && filtered.length === 0 && (
                <tr><td colSpan={7} className="text-center py-5 text-muted">No sources match.</td></tr>
              )}
              {filtered.map((s) => (
                <tr key={s.id}>
                  <td style={{ maxWidth: '260px', overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.url}</td>
                  <td>{s.label}</td>
                  <td>{s.group}</td>
                  <td>{s.type}</td>
                  <td>{s.language}</td>
                  <td><Toggle id={`src-${s.id}`} checked={s.enabled !== false} onChange={() => toggleEnabled(s)} /></td>
                  <td style={{ display: 'flex', gap: '6px' }}>
                    <button className="btn btn-xs btn-outline" title="Edit source" onClick={() => openEdit(s)}><i className="fa-solid fa-pen"></i></button>
                    <button className="btn btn-xs btn-outline" title="Delete source" style={{ color: 'var(--accent-red)' }} onClick={() => setDeleteTarget(s)}>
                      <i className="fa-solid fa-trash"></i>
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <FormDialog
        isOpen={formOpen}
        onClose={() => setFormOpen(false)}
        title={editingId ? 'Edit Source' : 'Add Source'}
        fields={FIELDS}
        values={form}
        onChange={(name, value) => setForm((f) => ({ ...f, [name]: value }))}
        onSubmit={submitForm}
        submitting={submitting}
        error={formError}
      />

      <ConfirmDialog
        isOpen={!!deleteTarget}
        onClose={() => setDeleteTarget(null)}
        onConfirm={confirmDelete}
        confirming={deleting}
        title="Delete Source"
        message={deleteTarget ? `Delete "${deleteTarget.label || deleteTarget.url}"? This cannot be undone.` : ''}
      />
    </section>
  )
}
