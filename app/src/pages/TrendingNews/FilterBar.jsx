import { useEffect, useMemo, useRef, useState } from 'react'
import styles from './TrendingNews.module.css'
import DateInput from '../../components/DateInput'

const MAX_COUNTRIES = 15
const MAX_NODES = 30
const TIER_INDENT = { domain: 0, topic: 1, category: 2, subtopic: 3 }
// with nothing typed, the topic picker lists the 9 domains and 37 topics; typing searches every level
const BROWSE_TOP_TIERS = o => o.tier === 'domain' || o.tier === 'topic'
const fmt = (n) => Number(n).toLocaleString('en-IN')

/** Multi-select with search. Ticks are staged while the menu is open and applied when it closes (click outside,
 * Escape, or Done), so choosing three topics is one search, and the results don't reload under the open menu.
 * Taxonomy codes are dot paths ("D01" > "D01.T01"): a node under a ticked ancestor is shown as included. */
function MultiPicker({ label, options, selected, onChange, max, placeholder, browse, hierarchical }) {
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState(selected)
  const [active, setActive] = useState(0)
  const boxRef = useRef(null)
  const inputRef = useRef(null)
  const current = open ? draft : selected

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const pool = needle
      ? options.filter(o => o.label.toLowerCase().includes(needle) || o.code.toLowerCase().includes(needle))
      : (browse ? options.filter(browse) : options)
    return pool.slice(0, 120)
  }, [q, options, browse])
  const byCode = useMemo(() => new Map(options.map(o => [o.code, o])), [options])

  const openMenu = () => { if (!open) { setDraft(selected); setActive(0); setOpen(true) } }
  const close = () => {
    if (!open) return
    setOpen(false)
    setQ('')
    const same = draft.length === selected.length && draft.every(c => selected.includes(c))
    if (!same) onChange(draft)
  }
  // click outside closes (and applies)
  useEffect(() => {
    if (!open) return undefined
    const onDown = (e) => { if (boxRef.current && !boxRef.current.contains(e.target)) close() }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  })

  const includedBy = (code) => hierarchical ? current.find(c => code !== c && code.startsWith(`${c}.`)) : undefined
  const full = draft.length >= max
  const toggle = (code) => {
    if (includedBy(code)) return
    setDraft(d => {
      if (d.includes(code)) return d.filter(c => c !== code)
      if (d.length >= max) return d
      // ticking a parent makes its ticked descendants redundant
      return [...(hierarchical ? d.filter(c => !c.startsWith(`${code}.`)) : d), code]
    })
  }
  const remove = (code) => {
    if (open) setDraft(d => d.filter(c => c !== code))
    else onChange(selected.filter(c => c !== code))
  }

  const onKeyDown = (e) => {
    if (e.key === 'Escape' || e.key === 'Tab') { close(); if (e.key === 'Escape') inputRef.current?.blur(); return }
    if (!open) { if (e.key === 'ArrowDown' || e.key === 'Enter') { e.preventDefault(); openMenu() } return }
    if (filtered.length === 0) return
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive(i => Math.min(i + 1, filtered.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(i => Math.max(i - 1, 0)) }
    else if (e.key === 'Enter') { e.preventDefault(); toggle(filtered[Math.min(active, filtered.length - 1)].code) }
  }

  return (
    <div className={styles.field} ref={boxRef}>
      <span className={styles.label}>{label}</span>
      <div className={styles.pickerBox}>
        <input
          ref={inputRef}
          className={styles.input}
          type="text"
          value={q}
          placeholder={current.length ? `${current.length} selected · search to add` : placeholder}
          onFocus={openMenu}
          onClick={openMenu}
          onChange={e => { setQ(e.target.value); openMenu(); setActive(0) }}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-expanded={open}
          aria-label={label}
        />
        {open && (
          <div className={styles.pickerMenu}>
            <div className={styles.pickerList} role="listbox" aria-multiselectable="true">
              {!q.trim() && browse && <div className={styles.pickerNote}>Showing domains and topics. Type to search every category and subtopic.</div>}
              {filtered.length === 0 && <div className={styles.pickerNote}>No matches</div>}
              {filtered.map((o, i) => {
                const parent = includedBy(o.code)
                const checked = draft.includes(o.code) || Boolean(parent)
                return (
                  <button
                    type="button"
                    key={o.code}
                    role="option"
                    aria-selected={checked}
                    aria-disabled={Boolean(parent) || (!checked && full)}
                    className={[styles.pickerOption, checked && styles.pickerOptionOn, parent && styles.pickerOptionIncluded,
                      i === active && styles.pickerOptionActive, o.count === 0 && styles.pickerOptionEmpty].filter(Boolean).join(' ')}
                    style={o.indent ? { paddingLeft: 8 + o.indent * 16 } : undefined}
                    title={parent ? `Included in ${byCode.get(parent)?.label}` : o.count === 0 ? 'No stories in the available data' : o.label}
                    onMouseEnter={() => setActive(i)}
                    onMouseDown={e => e.preventDefault()}
                    onClick={() => toggle(o.code)}
                  >
                    <span className={styles.pickerOptionLeft}>
                      <span className={`${styles.pickerCheckbox} ${checked ? styles.pickerCheckboxOn : ''}`} aria-hidden="true">{checked ? '✓' : ''}</span>
                      <span className={o.tier === 'domain' ? styles.pickerDomain : undefined}>{o.label}</span>
                    </span>
                    {o.count != null && <span className={styles.pickerCount}>{fmt(o.count)}</span>}
                  </button>
                )
              })}
            </div>
            <div className={styles.pickerFoot}>
              <span>{full ? `Limit reached (${max})` : `${draft.length} selected`}</span>
              <span className={styles.pickerFootActions}>
                {draft.length > 0 && <button type="button" onMouseDown={e => e.preventDefault()} onClick={() => setDraft([])}>Clear</button>}
                <button type="button" className={styles.pickerDone} onMouseDown={e => e.preventDefault()} onClick={() => { close(); inputRef.current?.blur() }}>Done</button>
              </span>
            </div>
          </div>
        )}
      </div>
      {current.length > 0 && (
        <div className={styles.chips}>
          {current.map(code => (
            <span key={code} className={styles.chip} title={byCode.get(code)?.label || code}>
              <span>{byCode.get(code)?.label || code}</span>
              <button type="button" aria-label={`Remove ${byCode.get(code)?.label || code}`} onClick={() => remove(code)}>×</button>
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

export default function FilterBar({ meta, countries, setCountries, taxCodes, setTaxCodes, keywordDraft, setKeywordDraft, applyKeyword, window: win, setWindow, dateFrom, setDateFrom, dateTo, setDateTo, onClear }) {
  const [showCustom, setShowCustom] = useState(Boolean(dateFrom && dateTo))
  const [clearTick, setClearTick] = useState(0)   // remounts the pickers so their search text clears too

  const countryOptions = useMemo(() => (meta?.countries || []).map(c => ({ code: c.iso2, label: c.name, count: c.n_stories })), [meta])
  const taxOptions = useMemo(() => (meta?.taxonomy || [])
    // codes are dot paths, so a lexical sort puts every node right after its parent
    .slice()
    .sort((a, b) => a.code.localeCompare(b.code))
    .map(t => ({ code: t.code, label: t.name, count: t.n_stories, tier: t.tier, indent: TIER_INDENT[t.tier] ?? 0 })),
  [meta])

  const windows = meta?.windows || []
  const anything = countries.length || taxCodes.length || keywordDraft.trim() || showCustom

  return (
    <section className={styles.filterCard}>
      <div className={styles.filterHead}>
        <h2 className={styles.filterTitle}>What do you want to follow?</h2>
        <span className={styles.hint}>Combine any of the three. A country alone shows all its topics; a topic alone, all countries.</span>
      </div>
      <div className={styles.filterGrid}>
        <MultiPicker
          key={`country-${clearTick}`}
          label="Country"
          options={countryOptions}
          selected={countries}
          onChange={setCountries}
          max={MAX_COUNTRIES}
          placeholder="Search country…"
        />
        <MultiPicker
          key={`tax-${clearTick}`}
          label="Domain / topic"
          options={taxOptions}
          selected={taxCodes}
          onChange={setTaxCodes}
          max={MAX_NODES}
          placeholder="Search domain, topic or subtopic…"
          browse={BROWSE_TOP_TIERS}
          hierarchical
        />
        <label className={styles.field}>
          <span className={styles.label}>Keyword</span>
          <input
            className={styles.input}
            type="search"
            maxLength={meta?.keyword?.max_chars || 120}
            value={keywordDraft}
            onChange={e => setKeywordDraft(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); applyKeyword() } }}
            placeholder='e.g. flood, "flash flood"'
            title={meta?.keyword?.help}
            disabled={meta && !meta.keyword?.enabled}
          />
          <span className={styles.fieldHelp}>"exact phrase" · a OR b · -word to exclude</span>
        </label>
      </div>
      <div className={styles.periodRow}>
        <span className={styles.label}>Period</span>
        <div className={styles.segGroup} role="group" aria-label="Period">
          {windows.map(w => (
            <button
              key={w.key}
              type="button"
              aria-pressed={!showCustom && win === w.key}
              className={`${styles.seg} ${!showCustom && win === w.key ? styles.segOn : ''}`}
              onClick={() => { setShowCustom(false); setDateFrom(null); setDateTo(null); setWindow(w.key) }}
            >
              {w.label}
            </button>
          ))}
          <button type="button" aria-pressed={showCustom} className={`${styles.seg} ${showCustom ? styles.segOn : ''}`} onClick={() => setShowCustom(true)}>
            Custom…
          </button>
        </div>
        {showCustom && (
          <div className={styles.customDates}>
            <DateInput aria-label="From" value={dateFrom || ''} min={meta?.date_start} max={meta?.date_end} onChange={e => setDateFrom(e.target.value || null)} />
            <span className={styles.fieldHelp}>to</span>
            <DateInput aria-label="To" value={dateTo || ''} min={dateFrom || meta?.date_start} max={meta?.date_end} onChange={e => setDateTo(e.target.value || null)} />
            {!(dateFrom && dateTo) && <span className={styles.fieldHelp}>pick both dates</span>}
          </div>
        )}
        {anything ? (
          <button type="button" className={styles.clearBtn} onClick={() => { setShowCustom(false); setClearTick(t => t + 1); onClear() }}>Clear all</button>
        ) : null}
      </div>
    </section>
  )
}
