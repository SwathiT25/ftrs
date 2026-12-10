import React, { useState, useEffect, useRef, useMemo } from 'react'

export default function GroupFilterDropdown({
  value = '',
  onChange,
  groups = {},
  urls = [],
  id = 'ts-group-filter-dropdown',
}) {
  const [isOpen, setIsOpen] = useState(false)
  const [highlightedIndex, setHighlightedIndex] = useState(-1)
  const containerRef = useRef(null)
  const triggerRef = useRef(null)
  const listRef = useRef(null)

  // Count URLs per group
  const groupCounts = useMemo(() => {
    const counts = {}
    urls.forEach((u) => {
      const g = u.group || 'ungrouped'
      counts[g] = (counts[g] || 0) + 1
    })
    return counts
  }, [urls])

  // Build full options list preserving known groups + any dynamic groups in URLs
  const options = useMemo(() => {
    const opts = [
      { key: '', label: 'All groups', count: urls.length }
    ]
    const seen = new Set()

    // Add configured groups
    Object.entries(groups).forEach(([key, label]) => {
      seen.add(key)
      opts.push({
        key,
        label: label || key,
        count: groupCounts[key] || 0
      })
    })

    // Add any orphan groups found in URLs not in config
    urls.forEach((u) => {
      if (u.group && !seen.has(u.group)) {
        seen.add(u.group)
        opts.push({
          key: u.group,
          label: u.group,
          count: groupCounts[u.group] || 0
        })
      }
    })

    return opts
  }, [groups, urls, groupCounts])

  // Find currently selected option
  const selectedOption = useMemo(() => {
    return options.find((o) => o.key === value) || options[0]
  }, [options, value])

  // Close when clicking outside
  useEffect(() => {
    if (!isOpen) return
    const handleClickOutside = (e) => {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setIsOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [isOpen])

  // Ensure highlighted index stays in bounds
  useEffect(() => {
    if (isOpen) {
      const idx = options.findIndex((o) => o.key === value)
      setHighlightedIndex(idx >= 0 ? idx : 0)
    } else {
      setHighlightedIndex(-1)
    }
  }, [isOpen, value, options])

  // Auto-scroll highlighted option into view
  useEffect(() => {
    if (isOpen && highlightedIndex >= 0 && listRef.current) {
      const el = listRef.current.children[highlightedIndex]
      if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ block: 'nearest' })
      }
    }
  }, [isOpen, highlightedIndex])

  const selectOption = (key) => {
    if (onChange) {
      onChange(key)
    }
    setIsOpen(false)
    triggerRef.current?.focus()
  }

  const handleKeyDown = (e) => {
    if (!isOpen) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        setIsOpen(true)
      }
      return
    }

    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setHighlightedIndex((prev) => (prev + 1) % options.length)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setHighlightedIndex((prev) => (prev - 1 + options.length) % options.length)
    } else if (e.key === 'Home') {
      e.preventDefault()
      setHighlightedIndex(0)
    } else if (e.key === 'End') {
      e.preventDefault()
      setHighlightedIndex(options.length - 1)
    } else if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      if (highlightedIndex >= 0 && highlightedIndex < options.length) {
        selectOption(options[highlightedIndex].key)
      }
    } else if (e.key === 'Escape') {
      e.preventDefault()
      setIsOpen(false)
      triggerRef.current?.focus()
    } else if (e.key === 'Tab') {
      setIsOpen(false)
    }
  }

  const activeDescendantId = highlightedIndex >= 0
    ? `${id}-opt-${options[highlightedIndex]?.key || 'all'}`
    : undefined

  return (
    <div className="ts-group-dropdown" ref={containerRef}>
      <button
        type="button"
        id={id}
        ref={triggerRef}
        className={`form-control ts-group-dropdown-trigger ${isOpen ? 'open' : ''}`}
        onClick={() => setIsOpen((prev) => !prev)}
        onKeyDown={handleKeyDown}
        aria-haspopup="listbox"
        aria-expanded={isOpen}
        aria-controls={`${id}-menu`}
        aria-activedescendant={activeDescendantId}
        title={`Filter by group: ${selectedOption.label}`}
      >
        <span className="ts-group-dropdown-trigger-icon-left">
          <i className="fa-solid fa-layer-group" />
        </span>
        <span className="ts-group-dropdown-trigger-text" title={selectedOption.label}>
          {selectedOption.label}
        </span>
        <span className="ts-group-dropdown-trigger-count">
          {selectedOption.count}
        </span>
        <span className="ts-group-dropdown-trigger-icon">
          <i className="fa-solid fa-chevron-down" />
        </span>
      </button>

      {isOpen && (
        <ul
          id={`${id}-menu`}
          ref={listRef}
          className="ts-group-dropdown-menu"
          role="listbox"
          aria-label="Filter by group"
          tabIndex={-1}
        >
          {options.map((opt, idx) => {
            const isSelected = opt.key === value
            const isHighlighted = idx === highlightedIndex
            return (
              <li
                key={opt.key || '__all__'}
                id={`${id}-opt-${opt.key || 'all'}`}
                role="option"
                aria-selected={isSelected}
                className={`ts-group-dropdown-item ${isSelected ? 'selected' : ''} ${isHighlighted ? 'highlighted' : ''}`}
                onClick={() => selectOption(opt.key)}
                onMouseEnter={() => setHighlightedIndex(idx)}
              >
                <div className="ts-group-dropdown-item-left">
                  {isSelected && (
                    <i className="fa-solid fa-check ts-group-dropdown-check" />
                  )}
                  <span className="ts-group-dropdown-item-label">{opt.label}</span>
                </div>
                <span className="ts-group-dropdown-item-count">
                  {opt.count}
                </span>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
