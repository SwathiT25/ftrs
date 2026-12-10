import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react'
import { api } from '../../api/client'
import { tsApi } from '../../trusted/api/tsClient'

/**
 * ConfiguredWebsiteDropdown
 *
 * Searchable, dark-themed dropdown containing ALL currently configured and enabled
 * Trusted Sources websites (~135 sources).
 *
 * - Dynamically loads from tsApi.listSources() (fallback: api.getConfigUrls())
 * - Automatically refreshes on component load and whenever reopened
 * - Supports instant search filtering by domain, name, or group
 * - Keyboard navigation (ArrowDown, ArrowUp, Enter, Escape, Tab)
 * - Clear selected state, full readability of long domains, scrollable without clipping
 */
export default function ConfiguredWebsiteDropdown({
  value = '',
  onChange,
  disabled = false,
  id = 'sa-domain-input',
  onSourcesLoaded
}) {
  const [sources, setSources] = useState([])
  const [groups, setGroups] = useState({})
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState(null)
  const [isOpen, setIsOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [highlightedIndex, setHighlightedIndex] = useState(-1)

  const containerRef = useRef(null)
  const inputRef = useRef(null)
  const listRef = useRef(null)

  // Fetch sources from backend
  const fetchSources = useCallback(async (isQuiet = false) => {
    if (isQuiet) {
      setRefreshing(true)
    } else {
      setLoading(true)
    }
    setError(null)

    try {
      let urlsData = []
      let groupsMap = {}

      // 1. Authoritative Trusted Sources API
      try {
        const res = await tsApi.listSources()
        if (Array.isArray(res)) {
          urlsData = res
        } else if (res && Array.isArray(res.urls)) {
          urlsData = res.urls
          groupsMap = res.groups || {}
        } else if (res && Array.isArray(res.sources)) {
          urlsData = res.sources
        }
      } catch (tsErr) {
        // 2. Fallback to standard config urls endpoint
        const res = await api.getConfigUrls()
        if (res && Array.isArray(res.urls)) {
          urlsData = res.urls
          groupsMap = res.groups || {}
        }
      }

      if (urlsData.length > 0) {
        // Exclude disabled entries (enabled !== false)
        const enabledUrls = urlsData.filter((u) => u && u.enabled !== false)

        const domainMap = new Map()
        enabledUrls.forEach((s) => {
          const raw = s.url || s.domain || ''
          if (!raw) return
          let domain = ''
          try {
            const u = raw.includes('://') ? new URL(raw) : new URL(`https://${raw}`)
            let host = u.hostname.toLowerCase()
            if (host.startsWith('www.')) host = host.slice(4)
            domain = host
          } catch (_) {
            domain = raw.replace(/^https?:\/\//, '').split('/')[0].replace(/^www\./, '').toLowerCase().trim()
          }
          if (!domain) return

          if (!domainMap.has(domain)) {
            domainMap.set(domain, {
              id: s.id,
              domain: domain,
              label: s.label || '',
              group: s.group || '',
              url: s.url || raw
            })
          } else {
            const existing = domainMap.get(domain)
            if (!existing.label && s.label) existing.label = s.label
            if (!existing.group && s.group) existing.group = s.group
          }
        })

        const sorted = Array.from(domainMap.values()).sort((a, b) => a.domain.localeCompare(b.domain))
        setSources(sorted)
        setGroups(groupsMap)
        if (onSourcesLoaded) onSourcesLoaded(sorted.length, sorted)
      } else {
        setSources([])
        if (onSourcesLoaded) onSourcesLoaded(0, [])
      }
    } catch (err) {
      console.error('Failed to load configured sources:', err)
      setError('Failed to load configured sources from backend.')
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [onSourcesLoaded])

  // Initial load on mount
  useEffect(() => {
    fetchSources(false)
  }, [fetchSources])

  // Close dropdown on click outside
  useEffect(() => {
    if (!isOpen) return
    const handleClickOutside = (e) => {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setIsOpen(false)
        setSearchQuery('')
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [isOpen])

  // Auto-scroll highlighted item into view
  useEffect(() => {
    if (isOpen && highlightedIndex >= 0 && listRef.current) {
      const el = listRef.current.children[highlightedIndex]
      if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ block: 'nearest' })
      }
    }
  }, [isOpen, highlightedIndex])

  // Filter sources by search query
  const filteredSources = useMemo(() => {
    if (!searchQuery.trim()) return sources
    const q = searchQuery.toLowerCase().trim()
    return sources.filter((s) => {
      const matchDomain = s.domain.toLowerCase().includes(q)
      const matchLabel = s.label && s.label.toLowerCase().includes(q)
      const matchGroup = s.group && s.group.toLowerCase().includes(q)
      return matchDomain || matchLabel || matchGroup
    })
  }, [sources, searchQuery])

  // Get active source matching current value
  const selectedSource = useMemo(() => {
    if (!value) return null
    const clean = value.toLowerCase().trim()
    return sources.find((s) => s.domain === clean) || null
  }, [sources, value])

  // Open dropdown and refresh sources list automatically
  const handleOpenDropdown = () => {
    if (disabled) return
    if (!isOpen) {
      setIsOpen(true)
      setSearchQuery('')
      // Set initial highlighted index to currently selected item if in view
      const idx = filteredSources.findIndex((s) => s.domain === (value || '').toLowerCase().trim())
      setHighlightedIndex(idx >= 0 ? idx : 0)
      // Refresh list quietly when reopened to capture any newly added sources
      fetchSources(true)
    } else {
      setIsOpen(false)
      setSearchQuery('')
    }
  }

  // Handle item selection
  const handleSelect = (domainToSelect) => {
    if (onChange) {
      onChange(domainToSelect)
    }
    setIsOpen(false)
    setSearchQuery('')
    if (inputRef.current) {
      inputRef.current.focus()
    }
  }

  // Clear selection
  const handleClear = (e) => {
    if (e) e.stopPropagation()
    if (onChange) {
      onChange('')
    }
    setSearchQuery('')
    setHighlightedIndex(-1)
    if (inputRef.current) {
      inputRef.current.focus()
    }
  }

  // Manual refresh trigger
  const handleManualRefresh = (e) => {
    if (e) e.stopPropagation()
    fetchSources(true)
  }

  // Keyboard navigation
  const handleKeyDown = (e) => {
    if (disabled) return

    if (!isOpen) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter') {
        e.preventDefault()
        handleOpenDropdown()
      }
      return
    }

    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault()
        setHighlightedIndex((prev) => {
          if (filteredSources.length === 0) return -1
          return prev < filteredSources.length - 1 ? prev + 1 : 0
        })
        break

      case 'ArrowUp':
        e.preventDefault()
        setHighlightedIndex((prev) => {
          if (filteredSources.length === 0) return -1
          return prev > 0 ? prev - 1 : filteredSources.length - 1
        })
        break

      case 'Enter':
        e.preventDefault()
        if (highlightedIndex >= 0 && highlightedIndex < filteredSources.length) {
          handleSelect(filteredSources[highlightedIndex].domain)
        }
        break

      case 'Escape':
        e.preventDefault()
        setIsOpen(false)
        setSearchQuery('')
        break

      case 'Tab':
        setIsOpen(false)
        setSearchQuery('')
        break

      default:
        break
    }
  }

  // Handle typing in the combobox input
  const handleInputChange = (e) => {
    const val = e.target.value
    setSearchQuery(val)
    if (!isOpen) {
      setIsOpen(true)
      fetchSources(true)
    }
    setHighlightedIndex(0)
    // If user types an exact domain match, select it immediately
    const cleanVal = val.trim().toLowerCase()
    const exactMatch = sources.find((s) => s.domain === cleanVal)
    if (exactMatch && onChange) {
      onChange(exactMatch.domain)
    } else if (!val && value) {
      if (onChange) onChange('')
    }
  }

  // Display text in input
  const displayValue = isOpen ? searchQuery : (value || '')
  const listId = `${id}-list`

  return (
    <div className="sa-combobox-container" ref={containerRef}>
      {/* Combobox Input with Left Icon & Action Buttons */}
      <div className="sa-combobox-input-wrapper">
        <i className="fa-solid fa-shield-halved sa-combobox-icon-left" />

        <input
          ref={inputRef}
          type="text"
          id={id}
          name="domain"
          className={`sa-combobox-input ${isOpen ? 'open' : ''} ${value ? 'has-value' : ''}`}
          placeholder={loading ? 'Loading configured websites...' : 'Search or select configured website (e.g. chinadaily.com.cn)...'}
          value={displayValue}
          onChange={handleInputChange}
          onClick={() => { if (!isOpen) handleOpenDropdown() }}
          onKeyDown={handleKeyDown}
          disabled={disabled}
          autoComplete="off"
          role="combobox"
          aria-expanded={isOpen}
          aria-haspopup="listbox"
          aria-autocomplete="list"
          aria-controls={listId}
          required
        />

        <div className="sa-combobox-actions-right">
          {/* Clear button if domain is selected or query entered */}
          {(value || searchQuery) && !disabled && (
            <button
              type="button"
              className="sa-combobox-btn"
              onClick={handleClear}
              title="Clear selection"
              aria-label="Clear selection"
            >
              <i className="fa-solid fa-xmark" />
            </button>
          )}

          {/* Toggle dropdown button */}
          <button
            type="button"
            className="sa-combobox-btn"
            onClick={handleOpenDropdown}
            disabled={disabled}
            title={isOpen ? 'Close sources list' : 'Browse configured sources'}
            aria-label="Toggle sources list"
            tabIndex={-1}
          >
            <i className={`fa-solid fa-chevron-down sa-combobox-chevron ${isOpen ? 'open' : ''}`} />
          </button>
        </div>
      </div>

      {/* Selected Source Indicator Pill */}
      {selectedSource && !isOpen && (
        <div className="sa-selected-pill" title={`Source: ${selectedSource.label || selectedSource.domain}`}>
          <i className="fa-solid fa-circle-check" style={{ color: 'var(--accent-cyan)' }} />
          <span className="sa-selected-pill-domain">{selectedSource.domain}</span>
          {selectedSource.label && (
            <span className="sa-selected-pill-label">({selectedSource.label})</span>
          )}
          {selectedSource.group && (
            <span className="sa-dropdown-badge">
              {groups[selectedSource.group] || selectedSource.group}
            </span>
          )}
        </div>
      )}

      {/* Dropdown Menu */}
      {isOpen && (
        <div className="sa-dropdown-menu" role="listbox" id={listId}>
          {/* Header Bar with Count and Refresh button */}
          <div className="sa-dropdown-header">
            <span>
              {filteredSources.length === sources.length ? (
                <>All <strong>{sources.length}</strong> configured websites</>
              ) : (
                <>Showing <strong>{filteredSources.length}</strong> of {sources.length} websites</>
              )}
            </span>
            <button
              type="button"
              className="sa-dropdown-refresh-btn"
              onClick={handleManualRefresh}
              disabled={refreshing}
              title="Refresh list from backend"
            >
              <i className={`fa-solid fa-arrows-rotate ${refreshing ? 'fa-spin' : ''}`} />
              <span>{refreshing ? 'Refreshing...' : 'Refresh'}</span>
            </button>
          </div>

          {/* Loading state */}
          {loading && sources.length === 0 ? (
            <div className="sa-dropdown-loading">
              <i className="fa-solid fa-circle-notch fa-spin" style={{ color: 'var(--accent-cyan)' }} />
              <span>Loading configured sources...</span>
            </div>
          ) : error && sources.length === 0 ? (
            /* Error state */
            <div className="sa-dropdown-empty">
              <i className="fa-solid fa-triangle-exclamation" style={{ color: '#ef4444' }} />
              <span>{error}</span>
              <button
                type="button"
                className="sa-dropdown-refresh-btn"
                onClick={() => fetchSources(false)}
                style={{ marginTop: '6px' }}
              >
                Retry
              </button>
            </div>
          ) : filteredSources.length === 0 ? (
            /* Empty search results */
            <div className="sa-dropdown-empty" id={`${id}-no-results`}>
              <i className="fa-solid fa-magnifying-glass" />
              <span>No configured websites found.</span>
              {searchQuery && (
                <span className="small text-muted">
                  No matches for &quot;{searchQuery}&quot;
                </span>
              )}
            </div>
          ) : (
            /* Scrollable list of sources */
            <ul className="sa-dropdown-list" ref={listRef}>
              {filteredSources.map((item, idx) => {
                const isSelected = item.domain === (value || '').toLowerCase().trim()
                const isHighlighted = idx === highlightedIndex

                return (
                  <li
                    key={item.id || item.domain}
                    className={`sa-dropdown-item ${isSelected ? 'selected' : ''} ${isHighlighted ? 'highlighted' : ''}`}
                    onClick={() => handleSelect(item.domain)}
                    onMouseEnter={() => setHighlightedIndex(idx)}
                    role="option"
                    aria-selected={isSelected}
                  >
                    <div className="sa-dropdown-item-main">
                      <div className="sa-dropdown-domain" title={item.domain}>
                        {item.domain}
                      </div>
                      {item.label && (
                        <div className="sa-dropdown-label" title={item.label}>
                          {item.label}
                        </div>
                      )}
                    </div>

                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexShrink: 0 }}>
                      {item.group && (
                        <span
                          className="sa-dropdown-badge"
                          title={`Group: ${groups[item.group] || item.group}`}
                        >
                          {groups[item.group] || item.group}
                        </span>
                      )}
                      {isSelected && (
                        <i className="fa-solid fa-check sa-dropdown-check" />
                      )}
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}
