import { useEffect, useMemo, useRef, useState } from 'react'
import styles from './CountryPicker.module.css'
import { ENDPOINTS } from './apiConfig'
import { authFetch } from '../../../auth/api'

/*
 * Type-to-search country selector, shared by the Report Generator, Daily Digest and Alert
 * Sessions. `value`/`onChange` carry country codes. The selected countries are folded into every
 * search query (keyword + country for BM25, "<topic> in <country>" for dense search and the
 * relevance check); no country selected = no country focus.
 */

let countriesPromise = null
function loadCountries() {
  if (!countriesPromise) {
    countriesPromise = authFetch(ENDPOINTS.countries).catch(err => {
      countriesPromise = null
      throw err
    })
  }
  return countriesPromise
}

const MAX_SUGGESTIONS = 8

export default function CountryPicker({ value, onChange, disabled = false }) {
  const [countries, setCountries] = useState(null)
  const [error, setError] = useState(null)
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [highlight, setHighlight] = useState(0)
  const inputRef = useRef(null)

  useEffect(() => {
    loadCountries().then(setCountries).catch(err => {
      console.error('Failed to load countries:', err)
      setError('Country list unavailable right now.')
    })
  }, [])

  const byCode = useMemo(() => new Map((countries || []).map(c => [c.code, c])), [countries])
  const selected = useMemo(() => value || [], [value])

  const suggestions = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q || !countries) return []
    const taken = new Set(selected)
    const starts = []
    const contains = []
    for (const c of countries) {
      if (taken.has(c.code)) continue
      const name = c.name.toLowerCase()
      if (name.startsWith(q) || c.code.toLowerCase() === q) starts.push(c)
      else if (name.includes(q)) contains.push(c)
    }
    return [...starts, ...contains].slice(0, MAX_SUGGESTIONS)
  }, [query, countries, selected])

  const add = code => {
    if (disabled || selected.includes(code)) return
    onChange([...selected, code])
    setQuery('')
    setHighlight(0)
    inputRef.current?.focus()
  }
  const remove = code => { if (!disabled) onChange(selected.filter(c => c !== code)) }

  const onKeyDown = e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setHighlight(h => Math.min(h + 1, suggestions.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHighlight(h => Math.max(h - 1, 0)) }
    else if (e.key === 'Enter') {
      if (suggestions[highlight]) { e.preventDefault(); add(suggestions[highlight].code) }
    } else if (e.key === 'Escape') setOpen(false)
    else if (e.key === 'Backspace' && !query && selected.length) remove(selected[selected.length - 1])
  }

  if (error) return <div className={styles.error}>{error}</div>

  return (
    <div className={styles.picker}>
      <div className={styles.box} onClick={() => inputRef.current?.focus()}>
        {selected.map(code => (
          <span key={code} className={styles.chip}>
            {byCode.get(code)?.name || code}
            <button type="button" className={styles.chipRemove} disabled={disabled}
                    onClick={e => { e.stopPropagation(); remove(code) }}
                    aria-label={`Remove ${byCode.get(code)?.name || code}`}>×</button>
          </span>
        ))}
        <input
          ref={inputRef}
          className={styles.input}
          type="text"
          value={query}
          disabled={disabled || !countries}
          placeholder={!countries ? 'Loading countries…' : selected.length ? 'Add another country…' : 'Type a country (e.g. Pakistan)…'}
          onChange={e => { setQuery(e.target.value); setOpen(true); setHighlight(0) }}
          onFocus={() => setOpen(true)}
          onBlur={() => window.setTimeout(() => setOpen(false), 150)}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-expanded={open && suggestions.length > 0}
          aria-autocomplete="list"
        />
      </div>
      {open && suggestions.length > 0 && (
        <ul className={styles.suggestions} role="listbox">
          {suggestions.map((c, i) => (
            <li key={c.code} role="option" aria-selected={i === highlight}
                className={`${styles.suggestion} ${i === highlight ? styles.suggestionActive : ''}`}
                onMouseDown={e => { e.preventDefault(); add(c.code) }}
                onMouseEnter={() => setHighlight(i)}>
              <span>{c.name}</span>
              <span className={styles.code}>{c.code}</span>
            </li>
          ))}
        </ul>
      )}
      {open && query.trim() && suggestions.length === 0 && countries && (
        <div className={styles.none}>No matching country.</div>
      )}
      <div className={styles.hint}>
        {selected.length
          ? 'News about the selected keywords/taxonomy in these countries.'
          : 'No country selected — searches cover all countries.'}
      </div>
    </div>
  )
}
