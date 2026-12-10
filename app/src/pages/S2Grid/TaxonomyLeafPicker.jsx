import { useMemo, useState } from 'react'
import { buildIndex, filterTree, pathFor } from './lib/taxonomyTree'
import styles from './ValidationDrawer.module.css'

/**
 * Single-choice picker over the v4.1 taxonomy (domain > topic > category) for the validation drawer's
 * "change classification" action. Only categories (the leaves) are choosable, plus D00 "out of scope".
 * S2TaxonomyFilter is a multi-select filter, so it is not reused here.
 */
export default function TaxonomyLeafPicker({ tree, loading, error, value, onChange, inputId = 'val-tax-search' }) {
  const [query, setQuery] = useState('')
  const index = useMemo(() => (tree ? buildIndex(tree) : null), [tree])
  const shown = useMemo(() => (tree ? filterTree(tree, query) : null), [tree, query])
  const searching = query.trim() !== ''

  if (loading && !tree) return <p className={styles.hint}>loading taxonomy…</p>
  if (error && !tree) return <p className={styles.errorText} role="alert">Taxonomy unavailable: {error}</p>
  if (!shown) return <p className={styles.hint}>No taxonomy loaded.</p>

  return (
    <div className={styles.taxPicker} data-testid="val-tax-picker">
      <input
        id={inputId}
        type="search"
        placeholder="search domain, topic or category…"
        value={query}
        onChange={e => setQuery(e.target.value)}
        aria-label="Search the taxonomy"
      />
      <div className={styles.taxList} role="radiogroup" aria-label="Correct category">
        <label className={`${styles.taxLeaf} ${value === 'D00' ? styles.taxLeafOn : ''}`}>
          <input type="radio" name="val-tax" checked={value === 'D00'} onChange={() => onChange('D00')} />
          <span className={styles.taxCode}>D00</span> Out of scope / not a security event
        </label>
        {(shown.domains || []).map(d => (
          <details key={d.code} open={searching || String(value || '').startsWith(`${d.code}.`)} className={styles.taxDomain}>
            <summary><span className={styles.taxCode}>{d.code}</span> {d.name}</summary>
            {(d.topics || []).map(t => (
              <div key={t.code} className={styles.taxTopic}>
                <div className={styles.taxTopicName}>{t.name}</div>
                {(t.categories || []).map(c => (
                  <label key={c.code} className={`${styles.taxLeaf} ${value === c.code ? styles.taxLeafOn : ''}`}>
                    <input type="radio" name="val-tax" checked={value === c.code} onChange={() => onChange(c.code)} />
                    <span className={styles.taxCode}>{c.code.split('.').pop()}</span> {c.name}
                  </label>
                ))}
              </div>
            ))}
          </details>
        ))}
        {!(shown.domains || []).length && <p className={styles.hint}>No match.</p>}
      </div>
      {value && value !== 'D00' && index && <p className={styles.hint}>Selected: {pathFor(value, index)}</p>}
    </div>
  )
}
