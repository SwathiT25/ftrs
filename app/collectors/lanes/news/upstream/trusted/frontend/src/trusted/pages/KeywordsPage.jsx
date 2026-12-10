import React, { useState } from 'react'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import SectionHeader from '../components/SectionHeader'
import FormDialog from '../components/FormDialog'
import ConfirmDialog from '../components/ConfirmDialog'
import SourceSelector from '../components/SourceSelector'
import Toast from '../components/Toast'
import Modal from '../../components/ui/Modal'
import Toggle from '../../components/ui/Toggle'

const EMPTY_FORM = { keyword: '', group: '', match_type: 'phrase', notes: '' }

const FIELDS = [
  { name: 'keyword', label: 'Keyword / Phrase', full: true },
  { name: 'group', label: 'Group' },
  { name: 'match_type', label: 'Match Type', type: 'select', options: [{ value: 'phrase', label: 'Phrase' }, { value: 'boolean', label: 'Boolean' }] },
  { name: 'notes', label: 'Notes', type: 'textarea', full: true },
]

export default function KeywordsPage() {
  const keywords = useApiResource(() => tsApi.listKeywords(), [])
  const sources = useApiResource(() => tsApi.listSources(), [])
  const efficacy = useApiResource(() => tsApi.keywordEfficacy(), [])

  const [search, setSearch] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [editingId, setEditingId] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState(null)
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [targetsFor, setTargetsFor] = useState(null) // keyword entry being edited
  const [targetIds, setTargetIds] = useState([])
  const [targetAll, setTargetAll] = useState(true)
  const [savingTargets, setSavingTargets] = useState(false)
  const [toast, setToast] = useState(null)

  const list = keywords.data?.keywords || []
  const groups = keywords.data?.groups || {}
  const sourceUrls = sources.data?.urls || []
  const sourceGroups = sources.data?.groups || {}
  const efficacyByKeyword = {}
  ;(efficacy.data?.keywords || []).forEach((e) => { efficacyByKeyword[e.keyword] = e })

  const filtered = list.filter((k) => !search || k.keyword.toLowerCase().includes(search.toLowerCase()))

  const notify = (message, isError) => {
    setToast({ message, isError })
    setTimeout(() => setToast(null), 6000)
  }

  const openAdd = () => { setEditingId(null); setForm(EMPTY_FORM); setFormError(null); setFormOpen(true) }
  const openEdit = (k) => { setEditingId(k.id); setForm({ ...EMPTY_FORM, ...k }); setFormError(null); setFormOpen(true) }

  const submitForm = async () => {
    if (!form.keyword.trim()) { setFormError('Keyword must not be empty.'); return }
    setSubmitting(true)
    setFormError(null)
    try {
      if (editingId) {
        await tsApi.updateKeyword(editingId, form)
        notify('Keyword updated.')
      } else {
        await tsApi.createKeyword(form)
        notify('Keyword added.')
      }
      setFormOpen(false)
      keywords.refetch()
    } catch (err) {
      setFormError(err.message || 'Failed to save keyword.')
    } finally {
      setSubmitting(false)
    }
  }

  const confirmDelete = async () => {
    setDeleting(true)
    try {
      await tsApi.deleteKeyword(deleteTarget.id)
      notify('Keyword deleted.')
      setDeleteTarget(null)
      keywords.refetch()
    } catch (err) {
      notify(err.message || 'Failed to delete keyword.', true)
    } finally {
      setDeleting(false)
    }
  }

  const toggleEnabled = async (k) => {
    try {
      await tsApi.toggleKeyword(k.id)
      keywords.refetch()
    } catch (err) {
      notify(err.message || 'Failed to toggle keyword.', true)
    }
  }

  const openTargets = (k) => {
    setTargetsFor(k)
    const ids = k.target_source_ids || []
    setTargetIds(ids)
    setTargetAll(ids.length === 0)
  }

  const saveTargets = async () => {
    setSavingTargets(true)
    try {
      await tsApi.setKeywordTargets(targetsFor.id, targetAll ? { all: true } : { source_ids: targetIds })
      notify('Targets updated.')
      setTargetsFor(null)
      keywords.refetch()
    } catch (err) {
      notify(err.message || 'Failed to update targets.', true)
    } finally {
      setSavingTargets(false)
    }
  }

  return (
    <section className="view-section active">
      <Toast toast={toast} onClose={() => setToast(null)} />
      <div className="content-card">
        <SectionHeader
          title="Search Keywords"
          subtitle={`${list.length} configured keyword(s)`}
          actions={
            <>
              <button className="btn btn-sm btn-outline" onClick={() => { keywords.refetch(); efficacy.refetch() }} disabled={keywords.loading}>
                <i className={`fa-solid fa-arrows-rotate ${keywords.loading ? 'fa-spin' : ''}`}></i> Refresh
              </button>
              <button className="btn btn-sm btn-primary" onClick={openAdd}>
                <i className="fa-solid fa-plus"></i> Add Keyword
              </button>
            </>
          }
        />
        <div className="card-body" style={{ paddingBottom: 0 }}>
          <input
            className="form-control"
            style={{ maxWidth: '280px' }}
            placeholder="Search keywords..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <div className="card-body p-0 scroll-table-container">
          <table className="data-table">
            <thead>
              <tr>
                <th>Keyword</th><th>Group</th><th>Match Type</th><th>Targets</th><th>Efficacy</th><th>Enabled</th><th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {keywords.loading && (
                <tr><td colSpan={7} className="text-center py-5 text-muted"><i className="fa-solid fa-spinner fa-spin"></i> Loading keywords...</td></tr>
              )}
              {keywords.error && (
                <tr><td colSpan={7} className="text-center py-5 text-muted">Failed to load keywords.</td></tr>
              )}
              {!keywords.loading && filtered.length === 0 && (
                <tr><td colSpan={7} className="text-center py-5 text-muted">No keywords match.</td></tr>
              )}
              {filtered.map((k) => {
                const eff = efficacyByKeyword[k.keyword]
                const targetCount = (k.target_source_ids || []).length
                return (
                  <tr key={k.id}>
                    <td>{k.keyword}</td>
                    <td>{k.group}</td>
                    <td>{k.match_type}</td>
                    <td>
                      <button className="btn btn-xs btn-outline" title="Choose which sources this keyword searches" onClick={() => openTargets(k)}>
                        {targetCount === 0 ? 'All sources' : `${targetCount} selected`}
                      </button>
                    </td>
                    <td>
                      {eff ? (
                        <span style={eff.zero_hits ? { color: 'var(--accent-red)' } : undefined}>
                          {eff.total_matches}
                          {eff.zero_hits && <i className="fa-solid fa-triangle-exclamation" title="Zero matches across recent runs" style={{ marginLeft: '6px' }}></i>}
                        </span>
                      ) : <span className="text-muted">--</span>}
                    </td>
                    <td><Toggle id={`kw-${k.id}`} checked={k.enabled !== false} onChange={() => toggleEnabled(k)} /></td>
                    <td style={{ display: 'flex', gap: '6px' }}>
                      <button className="btn btn-xs btn-outline" title="Edit keyword" onClick={() => openEdit(k)}><i className="fa-solid fa-pen"></i></button>
                      <button className="btn btn-xs btn-outline" title="Delete keyword" style={{ color: 'var(--accent-red)' }} onClick={() => setDeleteTarget(k)}>
                        <i className="fa-solid fa-trash"></i>
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      <FormDialog
        isOpen={formOpen}
        onClose={() => setFormOpen(false)}
        title={editingId ? 'Edit Keyword' : 'Add Keyword'}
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
        title="Delete Keyword"
        message={deleteTarget ? `Delete "${deleteTarget.keyword}"? This cannot be undone.` : ''}
      />

      <Modal
        isOpen={!!targetsFor}
        onClose={() => setTargetsFor(null)}
        title={targetsFor ? `Targets for "${targetsFor.keyword}"` : ''}
        footer={
          <>
            <button className="btn btn-outline" onClick={() => setTargetsFor(null)} disabled={savingTargets}>Cancel</button>
            <button className="btn btn-primary" onClick={saveTargets} disabled={savingTargets}>
              {savingTargets ? 'Saving...' : 'Save'}
            </button>
          </>
        }
      >
        <SourceSelector
          items={sourceUrls}
          groups={sourceGroups}
          selectedIds={targetIds}
          allSelected={targetAll}
          onChange={setTargetIds}
          onAllChange={setTargetAll}
          allLabel={`Select all ${sourceUrls.length} source(s)`}
        />
      </Modal>
    </section>
  )
}
