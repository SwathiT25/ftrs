import React, { useState } from 'react'

// Generic grouped-checkbox multi-select, used for BOTH "which URLs should
// this keyword search" (Keywords page) and "which keywords should this
// schedule run" (Scheduler page) -- the item shape only needs {id, group}
// plus a label field (label|url|keyword, checked in that order).
// `allSelected` renders the dedicated "select all" state (AD-5's "empty
// target_source_ids means all" convention) rather than a fully-checked list.
export default function SourceSelector({ items = [], groups = {}, selectedIds = [], allSelected = false, onChange, onAllChange, allLabel }) {
  const [filter, setFilter] = useState('')
  const selectedSet = new Set(selectedIds)
  const filtered = items.filter((i) => {
    const text = (i.label || i.url || i.keyword || '').toLowerCase()
    return text.includes(filter.toLowerCase())
  })
  const byGroup = {}
  filtered.forEach((i) => {
    const g = i.group || 'ungrouped'
    ;(byGroup[g] = byGroup[g] || []).push(i)
  })

  const toggleOne = (id) => {
    const next = new Set(selectedSet)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    onChange(Array.from(next))
  }

  const toggleGroup = (groupItems, checked) => {
    const next = new Set(selectedSet)
    groupItems.forEach((i) => (checked ? next.add(i.id) : next.delete(i.id)))
    onChange(Array.from(next))
  }

  return (
    <div>
      <label className="toggle-control" style={{ marginBottom: '0.5rem', display: 'flex' }}>
        <input type="checkbox" checked={allSelected} onChange={(e) => onAllChange(e.target.checked)} />
        <span className="toggle-slider"></span>
        <span className="toggle-label">{allLabel || `Select all ${items.length} item(s)`}</span>
      </label>
      <input
        className="form-control"
        placeholder="Filter..."
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        disabled={allSelected}
        style={{ marginBottom: '0.5rem' }}
      />
      <div className="ts-source-selector" style={allSelected ? { opacity: 0.5, pointerEvents: 'none' } : undefined}>
        {Object.keys(byGroup).length === 0 && <div className="text-muted" style={{ fontSize: '0.85rem' }}>No items match.</div>}
        {Object.entries(byGroup).map(([g, groupItems]) => {
          const allChecked = groupItems.every((i) => selectedSet.has(i.id))
          return (
            <div className="ts-source-selector-group" key={g}>
              <div className="ts-source-selector-group-header">
                <span>{groups[g] || g}</span>
                <label style={{ display: 'flex', alignItems: 'center', gap: '4px', cursor: 'pointer', fontWeight: 400 }}>
                  <input type="checkbox" checked={allChecked} onChange={(e) => toggleGroup(groupItems, e.target.checked)} /> All
                </label>
              </div>
              {groupItems.map((i) => (
                <div className="ts-source-selector-row" key={i.id}>
                  <input type="checkbox" checked={selectedSet.has(i.id)} onChange={() => toggleOne(i.id)} />
                  <span>{i.label || i.url || i.keyword}</span>
                </div>
              ))}
            </div>
          )
        })}
      </div>
    </div>
  )
}
