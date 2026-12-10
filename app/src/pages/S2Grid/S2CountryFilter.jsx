import { useMemo, useState } from 'react'
import styles from './S2CountryFilter.module.css'

/**
 * Searchable multi-select picker (taxonomy v4.1 mode). Type a name or code, click a match (or press Enter for
 * the first) to tick it; clicking a ticked one unticks it. Ticked entries stay as chips with an ×.
 * `items` is {code, description, n_events} rows (/api/s2/countries, /api/s2/sources), `value` the ticked codes.
 * It renders the Country picker by default; the Source picker passes `label`, `placeholder`, `listLabel`, `showCode={false}`
 * (a source's code IS its name) and `mode` / `onModeChange` for "only these" versus "all except these".
 * The Country picker passes `listMode` / `onListModeChange` ('events' = countries with mappable articles, 'all' = every
 * country, empty ones shown with 0), `showCounts={false}` for a names-only list (the alert builder), and `emptyTicks` (ticked countries that have nothing mappable in scope, explained below).
 */
export default function S2CountryFilter({
  items, loading, value, onChange, inputId = 's2-country-search',
  label = 'Country', placeholder = 'search country or code…', listLabel = 'Countries', showCode = true,
  mode, onModeChange, scopeNote,
  listMode, onListModeChange, emptyTicks = [], showCounts = true,
}) {
  const [query, setQuery] = useState('')
  const [focused, setFocused] = useState(false)
  const selected = useMemo(() => new Set(value), [value])
  const byCode = useMemo(() => new Map(items.map(i => [i.code, i])), [items])

  const q = query.trim().toLowerCase()
  const matches = useMemo(() => {
    if (!q) return items
    const starts = [], contains = []
    for (const i of items) {
      const name = String(i.description || '').toLowerCase()
      const code = String(i.code).toLowerCase()
      if (name.startsWith(q) || code === q) starts.push(i)
      else if (name.includes(q) || code.includes(q)) contains.push(i)
    }
    return [...starts, ...contains]
  }, [items, q])

  const toggle = code => onChange(selected.has(code) ? value.filter(c => c !== code) : [...value, code])
  const open = focused || Boolean(q)

  return (
    <div className={styles.wrap}>
      <div className={styles.head}>
        <label htmlFor={inputId}>{label}</label>
        <button type="button" className={styles.clear} onClick={() => onChange([])} disabled={!value.length}>clear</button>
      </div>
      <input
        id={inputId}
        type="search"
        className={styles.search}
        placeholder={placeholder}
        autoComplete="off"
        value={query}
        onChange={e => setQuery(e.target.value)}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        onKeyDown={e => {
          if (e.key === 'Enter' && matches.length) { e.preventDefault(); toggle(matches[0].code) }
          if (e.key === 'Escape') { setQuery(''); e.currentTarget.blur() }
        }}
      />
      {onListModeChange && (
        <div className={styles.modeRow} role="group" aria-label={`${label} list`}>
          <button type="button" className={listMode === 'all' ? styles.modeBtn : `${styles.modeBtn} ${styles.modeOn}`}
            aria-pressed={listMode !== 'all'} onClick={() => onListModeChange('events')}>With events</button>
          <button type="button" className={listMode === 'all' ? `${styles.modeBtn} ${styles.modeOn}` : styles.modeBtn}
            aria-pressed={listMode === 'all'} onClick={() => onListModeChange('all')}>All countries</button>
        </div>
      )}
      {onModeChange && (
        <div className={styles.modeRow} role="group" aria-label={`${label} filter mode`}>
          <button type="button" className={mode === 'out' ? styles.modeBtn : `${styles.modeBtn} ${styles.modeOn}`}
            aria-pressed={mode !== 'out'} onClick={() => onModeChange('in')}>Only these</button>
          <button type="button" className={mode === 'out' ? `${styles.modeBtn} ${styles.modeOn}` : styles.modeBtn}
            aria-pressed={mode === 'out'} onClick={() => onModeChange('out')}>All except these</button>
        </div>
      )}
      {scopeNote ? <p className={styles.scopeNote}>{scopeNote}</p> : null}
      {value.length > 0 && (
        <div className={styles.chips}>
          {value.map(code => (
            <span key={code} className={styles.chip} title={showCode ? `${code} · ${byCode.get(code)?.description || code}` : code}>
              {showCode ? <span className={styles.chipCode}>{code}</span> : null}
              <span className={styles.chipName}>{showCode ? (byCode.get(code)?.description || '') : code}</span>
              <button type="button" aria-label={`Remove ${code}`} onClick={() => toggle(code)}>×</button>
            </span>
          ))}
        </div>
      )}
      {emptyTicks.length > 0 && (
        <p className={styles.hint} data-testid="empty-country-note">
          {emptyTicks.map(c => `${c.name}: nothing mappable`
            + (c.unmapped ? ` (${c.unmapped} article${c.unmapped === 1 ? '' : 's'} with a country-level place only)` : '')).join(' · ')}
          {' '}for this scope, so the map shows nothing for {emptyTicks.length === 1 ? 'it' : 'them'}.
        </p>
      )}
      {mode === 'out' && value.length === 0 && (
        <p className={styles.hint}>Tick the sources to hide.</p>
      )}
      {open && (
        <ul className={styles.list} role="listbox" aria-label={listLabel}>
          {loading && !items.length && <li className={styles.hint}>loading…</li>}
          {!loading && !matches.length && <li className={styles.hint}>no match.</li>}
          {matches.slice(0, 80).map(i => (
            <li
              key={i.code}
              role="option"
              aria-selected={selected.has(i.code)}
              className={`${styles.item} ${selected.has(i.code) ? styles.on : ''} ${!showCounts || Number(i.n_events) > 0 ? '' : styles.zero}`}
              // mouse-down, not click: the input must keep focus or the list closes before the click lands
              onMouseDown={e => { e.preventDefault(); toggle(i.code) }}
            >
              <span className={styles.mark}>{selected.has(i.code) ? '✓' : ''}</span>
              {showCode ? <span className={styles.code}>{i.code}</span> : null}
              <span className={styles.name} title={i.description}>{i.description}</span>
              {showCounts && <span className={styles.count} title={Number(i.n_unmapped) > 0 ? `${i.n_unmapped} article(s) with a country-level place only (not drawn on the map)` : undefined}>
                {Number(i.n_events || 0).toLocaleString()}{Number(i.n_events) > 0 || !Number(i.n_unmapped) ? '' : ` · ${Number(i.n_unmapped).toLocaleString()} country-level`}
              </span>}
            </li>
          ))}
          {matches.length > 80 && <li className={styles.hint}>{matches.length - 80} more — keep typing to narrow.</li>}
        </ul>
      )}
    </div>
  )
}
