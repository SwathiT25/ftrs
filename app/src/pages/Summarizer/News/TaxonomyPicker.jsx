import { useEffect, useMemo, useRef, useState } from 'react'
import styles from './TaxonomyPicker.module.css'
import { ENDPOINTS } from './apiConfig'
import { authFetch } from '../../../auth/api'

/*
 * BERT v4 event taxonomy picker (Domain → Topic → Category → Sub-Topic), shared by the Report
 * Generator, Daily Digest and Alert Sessions.
 *
 * Ticking any node ticks every sub-topic beneath it; a parent shows ✓ when all of its
 * sub-topics are ticked and – when only some are. `value`/`onChange` carry the minimal code set
 * (a fully ticked parent is sent as the parent's code); the backend expands codes to sub-topics
 * and searches each one by BM25 over its keywords and dense/ANN over its sentence.
 */

let treePromise = null
function loadTree() {
  if (!treePromise) {
    treePromise = authFetch(ENDPOINTS.taxonomy).catch(err => {
      treePromise = null
      throw err
    })
  }
  return treePromise
}

const LEVEL_CHILDREN = { domain: 'topics', topic: 'categories', category: 'subtopics' }
const NEXT_LEVEL = { domain: 'topic', topic: 'category', category: 'subtopic' }

function buildIndex(tree) {
  const nodes = new Map() // code -> { node, level, leaves: [code], children: [code] }
  const walk = (node, level) => {
    const childKey = LEVEL_CHILDREN[level]
    const children = childKey ? node[childKey] : []
    const leaves = []
    for (const child of children) {
      walk(child, NEXT_LEVEL[level])
      leaves.push(...nodes.get(child.code).leaves)
    }
    nodes.set(node.code, {
      node, level, children: children.map(c => c.code),
      leaves: level === 'subtopic' ? [node.code] : leaves,
    })
  }
  for (const domain of tree.domains) walk(domain, 'domain')
  return nodes
}

// Minimal codes for a set of selected sub-topics: a parent whose every sub-topic is selected is
// represented by the parent alone.
function minimise(index, domains, selected) {
  const out = []
  const visit = code => {
    const entry = index.get(code)
    const count = entry.leaves.filter(l => selected.has(l)).length
    if (count === 0) return
    if (count === entry.leaves.length) { out.push(code); return }
    entry.children.forEach(visit)
  }
  domains.forEach(d => visit(d.code))
  return out
}

function matches(entry, q) {
  const n = entry.node
  return n.code.toLowerCase().includes(q) || n.name.toLowerCase().includes(q)
    || (n.keywords || []).some(k => k.includes(q))
}

function Checkbox({ state, onChange, label }) {
  const ref = useRef(null)
  useEffect(() => { if (ref.current) ref.current.indeterminate = state === 'some' }, [state])
  return (
    <input ref={ref} type="checkbox" checked={state === 'all'} onChange={onChange}
           aria-label={label} onClick={e => e.stopPropagation()} />
  )
}

export default function TaxonomyPicker({ value, onChange, disabled = false }) {
  const [tree, setTree] = useState(null)
  const [error, setError] = useState(null)
  const [expanded, setExpanded] = useState(() => new Set())
  const [filter, setFilter] = useState('')
  const [showTerms, setShowTerms] = useState(false)

  useEffect(() => {
    loadTree().then(setTree).catch(err => {
      console.error('Failed to load taxonomy:', err)
      setError('Taxonomy could not be loaded.')
    })
  }, [])

  const index = useMemo(() => (tree ? buildIndex(tree) : null), [tree])

  // Selected sub-topics, expanded from the (possibly parent-level) codes in `value`.
  const selected = useMemo(() => {
    const set = new Set()
    if (!index) return set
    for (const code of value || []) {
      const entry = index.get(code)
      if (entry) entry.leaves.forEach(l => set.add(l))
    }
    return set
  }, [index, value])

  const q = filter.trim().toLowerCase()
  // Codes visible under the filter: a node is shown if it or anything beneath it matches.
  const visible = useMemo(() => {
    if (!index || !q) return null
    const show = new Set()
    const addSubtree = code => { show.add(code); index.get(code).children.forEach(addSubtree) }
    const visit = (code, ancestors) => {
      const entry = index.get(code)
      if (matches(entry, q)) {
        // a match shows its path from the top and its whole subtree
        ancestors.forEach(a => show.add(a))
        addSubtree(code)
        return
      }
      entry.children.forEach(c => visit(c, [...ancestors, code]))
    }
    tree.domains.forEach(d => visit(d.code, []))
    return show
  }, [index, q, tree])

  if (error) return <div className={styles.error}>{error}</div>
  if (!tree || !index) return <div className={styles.hint}>Loading taxonomy…</div>

  const stateOf = code => {
    const leaves = index.get(code).leaves
    const n = leaves.filter(l => selected.has(l)).length
    return n === 0 ? 'none' : n === leaves.length ? 'all' : 'some'
  }

  const toggle = code => {
    if (disabled) return
    const leaves = index.get(code).leaves
    const next = new Set(selected)
    if (leaves.every(l => next.has(l))) leaves.forEach(l => next.delete(l))
    else leaves.forEach(l => next.add(l))
    onChange(minimise(index, tree.domains, next))
  }

  const toggleExpand = code => setExpanded(prev => {
    const next = new Set(prev)
    if (next.has(code)) next.delete(code)
    else next.add(code)
    return next
  })

  const isOpen = code => (q ? true : expanded.has(code))

  const renderNode = code => {
    if (visible && !visible.has(code)) return null
    const entry = index.get(code)
    const { node, level, children, leaves } = entry
    const state = stateOf(code)
    const count = leaves.filter(l => selected.has(l)).length
    const isLeaf = level === 'subtopic'
    return (
      <div key={code} className={styles[`level_${level}`]}>
        <div className={`${styles.row} ${state !== 'none' ? styles.rowSelected : ''}`}
             onClick={() => toggle(code)} role="checkbox"
             aria-checked={state === 'all' ? 'true' : state === 'some' ? 'mixed' : 'false'}>
          {!isLeaf ? (
            <button type="button" className={styles.expander}
                    onClick={e => { e.stopPropagation(); toggleExpand(code) }}
                    aria-label={isOpen(code) ? 'Collapse' : 'Expand'}>
              {isOpen(code) ? '▾' : '▸'}
            </button>
          ) : <span className={styles.expanderSpacer} />}
          <Checkbox state={state} onChange={() => toggle(code)} label={node.name} />
          <span className={styles.code}>{code}</span>
          <span className={isLeaf ? styles.leafName : styles.name}>{node.name}</span>
          {!isLeaf && (
            <span className={styles.count}>{count > 0 ? `${count}/` : ''}{leaves.length}</span>
          )}
        </div>
        {!isLeaf && isOpen(code) && (
          <div className={styles.children}>{children.map(renderNode)}</div>
        )}
      </div>
    )
  }

  const minimal = value || []
  const keywords = []
  const seenKw = new Set()
  for (const leaf of selected) {
    for (const kw of index.get(leaf).node.keywords || []) {
      if (!seenKw.has(kw)) { seenKw.add(kw); keywords.push(kw) }
    }
  }
  const overCap = tree.max_leaves && selected.size > tree.max_leaves

  return (
    <div className={styles.picker}>
      <div className={styles.toolbar}>
        <input className={styles.filter} type="text" placeholder="Filter taxonomy (name, code or keyword)…"
               value={filter} onChange={e => setFilter(e.target.value)} />
        <span className={styles.counter}>{selected.size} sub-topic{selected.size === 1 ? '' : 's'} selected</span>
        <button type="button" className={styles.linkBtn} onClick={() => setExpanded(new Set())}>collapse all</button>
        {minimal.length > 0 && (
          <button type="button" className={styles.linkBtn} onClick={() => onChange([])} disabled={disabled}>clear</button>
        )}
      </div>

      <div className={styles.tree}>{tree.domains.map(d => renderNode(d.code))}</div>

      {minimal.length > 0 && (
        <div className={styles.summary}>
          <div className={styles.chips}>
            {minimal.map(code => {
              const entry = index.get(code)
              if (!entry) return null
              return (
                <span key={code} className={styles.chip} title={entry.node.name}>
                  <span className={styles.chipCode}>{code}</span> {entry.node.name}
                  {entry.level !== 'subtopic' && <span className={styles.chipCount}> · {entry.leaves.length}</span>}
                  <button type="button" className={styles.chipRemove} onClick={() => toggle(code)}
                          aria-label={`Remove ${entry.node.name}`} disabled={disabled}>×</button>
                </span>
              )
            })}
          </div>
          <button type="button" className={styles.linkBtn} onClick={() => setShowTerms(v => !v)}>
            {showTerms ? '▾' : '▸'} Search terms added ({keywords.length} keywords + {selected.size} topic description{selected.size === 1 ? '' : 's'})
          </button>
          {showTerms && (
            <div className={styles.terms}>
              Each selected sub-topic is searched two ways: <b>keywords</b> (BM25) and its
              <b> description</b> (semantic / dense), then relevance-checked against the description.
              <div className={styles.termList}>{keywords.join(' · ')}</div>
            </div>
          )}
          {overCap && (
            <div className={styles.warn}>
              {selected.size} sub-topics selected — only the first {tree.max_leaves} are searched per run.
            </div>
          )}
        </div>
      )}
    </div>
  )
}
