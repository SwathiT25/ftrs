import styles from './DailyDigest.module.css'

// Scrollable checkbox list with "all"/"none" shortcuts -- shared by the
// Country / Thematic root code / Thematic event code pickers. `items` is
// [{code, label}], `selected` is a Set<code>.
export default function FilterCheckboxList({ title, items, selected, onChange, emptyHint }) {
  const toggle = (code) => {
    const next = new Set(selected)
    if (next.has(code)) next.delete(code)
    else next.add(code)
    onChange(next)
  }

  const selectAll = () => onChange(new Set(items.map(item => item.code)))
  const selectNone = () => onChange(new Set())

  return (
    <div className={styles.filterGroup}>
      <div className={styles.filterHeader}>
        <span className={styles.filterTitle}>{title}</span>
        <span className={styles.filterShortcuts}>
          <button type="button" className={styles.filterShortcutBtn} onClick={selectAll}>all</button>
          <span className={styles.filterShortcutSep}>/</span>
          <button type="button" className={styles.filterShortcutBtn} onClick={selectNone}>none</button>
        </span>
      </div>
      <div className={styles.filterList}>
        {items.length === 0 && (
          <div className={styles.filterEmpty}>{emptyHint || 'Nothing to show.'}</div>
        )}
        {items.map(item => (
          <label key={item.code} className={styles.filterItem}>
            <input
              type="checkbox"
              checked={selected.has(item.code)}
              onChange={() => toggle(item.code)}
            />
            <span className={styles.filterItemCode}>{item.code}</span>
            <span className={styles.filterItemLabel}>{item.label}</span>
          </label>
        ))}
      </div>
      {selected.size > 0 && (
        <div className={styles.filterCount}>{selected.size} selected</div>
      )}
    </div>
  )
}
