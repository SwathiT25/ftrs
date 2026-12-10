import { useEffect, useMemo, useRef, useState } from 'react'
import { buildIndex, filterTree, labelFor, minimise, toggle, triState } from './lib/taxonomyTree'
import styles from './S2TaxonomyFilter.module.css'

const CHILD_KEY = { domain: 'topics', topic: 'categories' }
const NEXT = { domain: 'topic', topic: 'category' }

function TriBox({ state, onChange, label }) {
  const ref = useRef(null)
  useEffect(() => { if (ref.current) ref.current.indeterminate = state === 'some' }, [state])
  return <input ref={ref} type="checkbox" checked={state === 'all'} onChange={onChange} aria-label={label} />
}

/**
 * Collapsible tri-state taxonomy tree (domain > topic > category) for the v4.1
 * backend. `value` is the minimal selected code set; `onChange(next)` returns
 * the new minimal set. Counts come from /api/s2/taxa (date + countries scoped).
 */
export default function S2TaxonomyFilter({ tree, loading, error, value, onChange, inputId = 's2-taxa-search' }) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(() => new Set())
  const index = useMemo(() => (tree ? buildIndex(tree) : null), [tree])
  const selected = useMemo(() => (index ? minimise(value || [], index) : []), [index, value])
  const q = query.trim()
  const shown = useMemo(() => (tree ? filterTree(tree, q) : null), [tree, q])

  const flip = code => setOpen(prev => {
    const next = new Set(prev)
    if (next.has(code)) next.delete(code); else next.add(code)
    return next
  })

  const renderNode = (node, level) => {
    const kids = node[CHILD_KEY[level]] || []
    const expandable = kids.length > 0 && level !== 'category'
    const isOpen = Boolean(q) || open.has(node.code)
    const state = triState(node.code, selected, index)
    return (
      <li key={node.code}>
        <div className={`${styles.row} ${styles[level]}`}>
          {expandable
            ? <button type="button" className={styles.caret} onClick={() => flip(node.code)} aria-expanded={isOpen} aria-label={`${isOpen ? 'Collapse' : 'Expand'} ${node.name}`}>{isOpen ? '▾' : '▸'}</button>
            : <span className={styles.caretSpacer} />}
          <label className={styles.label} title={`${node.code} · ${node.name}`}>
            <TriBox state={state} label={node.name} onChange={() => onChange(toggle(selected, node.code, index))} />
            <span className={styles.code}>{node.code}</span>
            <span className={styles.name}>{node.name}</span>
            <span className={styles.count}>{Number(node.n_events || 0).toLocaleString()}</span>
          </label>
        </div>
        {expandable && isOpen && <ul className={styles.children}>{kids.map(k => renderNode(k, NEXT[level]))}</ul>}
      </li>
    )
  }

  return (
    <div className={styles.wrap}>
      <div className={styles.head}>
        <label htmlFor={inputId}>Taxonomy v4.1</label>
        <button type="button" className={styles.clear} onClick={() => onChange([])} disabled={!selected.length}>clear</button>
      </div>
      <input
        id={inputId}
        type="search"
        className={styles.search}
        placeholder="search domain, topic or category…"
        value={query}
        onChange={e => setQuery(e.target.value)}
      />
      {selected.length > 0 && (
        <div className={styles.chips}>
          {selected.map(code => (
            <span key={code} className={styles.chip} title={`${code} · ${labelFor(code, index)}`}>
              <span className={styles.chipCode}>{code}</span>
              <span className={styles.chipName}>{labelFor(code, index)}</span>
              <button type="button" aria-label={`Remove ${code}`} onClick={() => onChange(toggle(selected, code, index))}>×</button>
            </span>
          ))}
        </div>
      )}
      <div className={styles.tree}>
        {error && <p className={styles.hint} role="alert">Taxonomy: {error}</p>}
        {loading && !tree && <p className={styles.hint}>loading taxonomy…</p>}
        {shown && !shown.domains.length && <p className={styles.hint}>no match.</p>}
        {shown && shown.domains.length > 0 && <ul className={styles.root}>{shown.domains.map(d => renderNode(d, 'domain'))}</ul>}
      </div>
      <p className={styles.hint}>Nothing ticked means every category. Counts follow the date range and countries.</p>
    </div>
  )
}
