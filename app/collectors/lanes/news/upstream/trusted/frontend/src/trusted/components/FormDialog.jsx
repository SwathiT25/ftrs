import React from 'react'
import Modal from '../../components/ui/Modal'

// Generic add/edit form modal driven by a field-spec array, reused by
// Sources, Keywords, and the Scheduler create/edit forms instead of each
// page rolling its own modal + form markup.
// field: { name, label, type: 'text'|'number'|'select'|'textarea', options?: [{value,label}], full?: bool }
export default function FormDialog({ isOpen, onClose, title, fields, values, onChange, onSubmit, submitLabel = 'Save', submitting, error }) {
  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={title}
      footer={
        <>
          <button className="btn btn-outline" onClick={onClose} disabled={submitting}>Cancel</button>
          <button className="btn btn-primary" onClick={onSubmit} disabled={submitting}>
            {submitting ? 'Saving...' : submitLabel}
          </button>
        </>
      }
    >
      {error && <div style={{ color: 'var(--accent-red)', marginBottom: '0.75rem', fontSize: '0.85rem' }}>{error}</div>}
      <div className="form-grid-2">
        {fields.map((f) => (
          <div className="form-group" key={f.name} style={f.full ? { gridColumn: '1 / -1' } : undefined}>
            <label className="form-label">{f.label}</label>
            {f.type === 'select' ? (
              <select
                className="form-control"
                value={values[f.name] ?? ''}
                onChange={(e) => onChange(f.name, e.target.value)}
              >
                {(f.options || []).map((o) => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
              </select>
            ) : f.type === 'textarea' ? (
              <textarea
                className="form-control"
                value={values[f.name] ?? ''}
                onChange={(e) => onChange(f.name, e.target.value)}
              />
            ) : (
              <input
                type={f.type === 'number' ? 'number' : 'text'}
                className="form-control"
                value={values[f.name] ?? ''}
                onChange={(e) => onChange(f.name, f.type === 'number' ? Number(e.target.value) : e.target.value)}
              />
            )}
          </div>
        ))}
      </div>
    </Modal>
  )
}
