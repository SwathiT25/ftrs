import { useEffect, useRef, useState } from 'react'
import styles from './customer.module.css'

/** Empty `values` means every option. This marker means none, so it is not sent as a real filter. */
export const NONE_FILTER = ['\u0000']

export function isNoneFilter(values) {
  return Array.isArray(values) && values.length === 1 && values[0] === '\u0000'
}

export function excludesAllRows(...groups) {
  return groups.some(isNoneFilter)
}

function optionValue(option) {
  return option?.value ?? option
}

export default function MultiSelectFilter({ label, options, values, onChange }) {
  const [open, setOpen] = useState(false)
  const rootRef = useRef(null)
  const allRef = useRef(null)
  const none = isNoneFilter(values)
  const selected = new Set((none ? [] : values).map(String))
  const optionKeys = options.map((option) => String(optionValue(option)))
  const allSelected = !none && (
    values.length === 0
    || (optionKeys.length > 0 && optionKeys.every((key) => selected.has(key)))
  )
  const summary = none
    ? `No ${label.toLowerCase()}`
    : allSelected
      ? `All ${label.toLowerCase()}`
      : `${label} (${selected.size})`

  useEffect(() => {
    if (allRef.current) allRef.current.indeterminate = !none && !allSelected && selected.size > 0
  }, [none, allSelected, selected.size, open])

  useEffect(() => {
    if (!open) return undefined
    const onPointerDown = (event) => {
      if (rootRef.current && !rootRef.current.contains(event.target)) {
        setOpen(false)
      }
    }
    const onKey = (event) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const commit = (next) => {
    const known = new Set(optionKeys)
    const cleaned = next.filter((item) => known.has(String(item)))
    if (cleaned.length === 0) onChange(NONE_FILTER)
    else if (optionKeys.length > 0 && cleaned.length === optionKeys.length) onChange([])
    else onChange(cleaned)
  }

  const toggleAll = () => {
    onChange(allSelected ? NONE_FILTER : [])
  }

  const toggle = (value) => {
    const key = String(value)
    if (allSelected) {
      commit(options.map(optionValue).filter((item) => String(item) !== key))
      return
    }
    if (selected.has(key)) commit(values.filter((item) => String(item) !== key))
    else commit([...values.filter((item) => String(item) !== '\u0000'), value])
  }

  return (
    <div
      ref={rootRef}
      className={`${styles.multiFilter} ${allSelected ? '' : styles.multiFilterActive}`}
    >
      <button
        type="button"
        className={`${styles.control} ${styles.multiFilterTrigger}`}
        aria-expanded={open}
        aria-haspopup="listbox"
        onClick={() => setOpen((current) => !current)}
      >
        {summary}
      </button>
      {open ? (
        <div className={styles.multiFilterMenu} role="listbox" aria-label={label} aria-multiselectable="true">
          <label className={styles.multiFilterAll}>
            <input
              ref={allRef}
              type="checkbox"
              checked={allSelected}
              onChange={toggleAll}
            />
            <span>Select all</span>
          </label>
          {options.map((option) => {
            const value = optionValue(option)
            const optionLabel = option.label ?? option
            const checked = allSelected || selected.has(String(value))
            return (
              <label key={String(value)}>
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => toggle(value)}
                />
                <span>{optionLabel}</span>
              </label>
            )
          })}
        </div>
      ) : null}
    </div>
  )
}
