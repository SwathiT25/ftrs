import { useEffect, useRef, useState } from 'react'
import { saveCustomTarget } from '../api'
import styles from './PostsFeed.module.css'

/**
 * Multi-select autocomplete chip input. `fetchSuggestions(query)` resolves to
 * an array of `{ [valueKey]: string }` items; picking one or pressing Enter
 * on free text adds a chip. Free text also best-effort persists upstream via
 * `storeKey` (type for POST /custom-targets) so it shows up as a suggestion
 * for other analysts next time.
 */
export default function ComboInput({ fetchSuggestions, valueKey, storeKey, placeholder, selected, onChange }) {
  const [query, setQuery] = useState('')
  const [options, setOptions] = useState([])
  const [open, setOpen] = useState(false)
  const inputRef = useRef(null)
  const dropRef = useRef(null)
  const timerRef = useRef(null)
  const selectedRef = useRef(selected)
  selectedRef.current = selected

  useEffect(() => () => clearTimeout(timerRef.current), [])

  useEffect(() => {
    const handler = (e) => {
      if (!dropRef.current?.contains(e.target) && !inputRef.current?.contains(e.target)) setOpen(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  const doFetch = (q) => {
    clearTimeout(timerRef.current)
    timerRef.current = setTimeout(async () => {
      try {
        const items = await fetchSuggestions(q)
        const sel = selectedRef.current.map((s) => s.toLowerCase())
        setOptions((items || []).filter((it) => !sel.includes(String(it[valueKey]).toLowerCase())))
        setOpen(true)
      } catch {
        // Suggestions are a convenience; a failed fetch just shows no dropdown.
      }
    }, 200)
  }

  const addValue = (val) => {
    const trimmed = val.trim()
    if (!trimmed) return
    if (selected.map((s) => s.toLowerCase()).includes(trimmed.toLowerCase())) return
    onChange([...selected, trimmed])
    setQuery('')
    setOptions([])
    setOpen(false)
    inputRef.current?.focus()
  }

  const addCustom = (val) => {
    saveCustomTarget(storeKey, val)
    addValue(val)
  }

  const removeChip = (val) => onChange(selected.filter((s) => s !== val))

  const selectedLower = selected.map((s) => s.toLowerCase())
  const exactMatch = options.some((it) => String(it[valueKey]).toLowerCase() === query.toLowerCase())
  const alreadySelected = selectedLower.includes(query.toLowerCase())
  const showAddRow = query.trim() && !exactMatch && !alreadySelected

  return (
    <div>
      <div className={styles.comboWrap}>
        <input
          ref={inputRef}
          className={styles.control}
          placeholder={placeholder}
          value={query}
          onChange={(e) => { setQuery(e.target.value); doFetch(e.target.value) }}
          onFocus={() => doFetch(query)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              if (query.trim()) addCustom(query.trim())
            }
            if (e.key === 'Escape') setOpen(false)
          }}
        />
        {open && (showAddRow || options.length > 0) && (
          <div className={styles.comboDropdown} ref={dropRef}>
            {showAddRow && (
              <div
                className={`${styles.comboOption} ${styles.comboOptionAdd}`}
                onMouseDown={(e) => { e.preventDefault(); addCustom(query.trim()) }}
              >
                + Add &ldquo;{query}&rdquo;
              </div>
            )}
            {options.map((it) => (
              <div
                key={it[valueKey]}
                className={styles.comboOption}
                onMouseDown={(e) => { e.preventDefault(); addValue(String(it[valueKey])) }}
              >
                {it[valueKey]}
              </div>
            ))}
          </div>
        )}
      </div>
      {selected.length > 0 && (
        <div className={styles.chipsRow}>
          {selected.map((s) => (
            <span key={s} className={styles.chip}>
              {s}
              <button type="button" className={styles.chipRemove} onClick={() => removeChip(s)}>×</button>
            </span>
          ))}
        </div>
      )}
    </div>
  )
}
