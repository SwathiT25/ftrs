// Pure helpers for the taxonomy v4.1 tree (domain > topic > category).
// Logic mirrors Summarizer/TaxonomyPicker.jsx's minimal-code-set model, but the
// leaf level is `category` (v4.1 has no sub-topics). No React in here.

const LEVEL_CHILDREN = { domain: 'topics', topic: 'categories' }
const NEXT_LEVEL = { domain: 'topic', topic: 'category' }

/** code -> { node, level, parent, children: [code], leaves: [code], path: [name] } */
export function buildIndex(tree, leafLevel = 'category') {
  const nodes = new Map()
  const walk = (node, level, parent, pathNames) => {
    const childKey = level === leafLevel ? null : LEVEL_CHILDREN[level]
    const kids = childKey ? (node[childKey] || []) : []
    const path = [...pathNames, node.name || node.code]
    const leaves = []
    const entry = { node, level, parent, children: [], leaves: [], path }
    nodes.set(node.code, entry)
    for (const child of kids) {
      walk(child, NEXT_LEVEL[level], node.code, path)
      entry.children.push(child.code)
      leaves.push(...nodes.get(child.code).leaves)
    }
    entry.leaves = level === leafLevel || !kids.length ? [node.code] : leaves
  }
  for (const d of tree?.domains || []) walk(d, 'domain', null, [])
  return nodes
}

function selectedLeaves(selected, index) {
  const set = new Set()
  for (const code of selected || []) {
    const entry = index.get(code)
    if (entry) entry.leaves.forEach(l => set.add(l))
  }
  return set
}

/** Minimal code set: a parent whose every leaf is selected stands for them all.
 * Unknown codes are dropped. Output is in tree order. */
export function minimise(selected, index) {
  const leaves = selectedLeaves(selected, index)
  const out = []
  const visit = code => {
    const entry = index.get(code)
    const n = entry.leaves.filter(l => leaves.has(l)).length
    if (n === 0) return
    if (n === entry.leaves.length) { out.push(code); return }
    entry.children.forEach(visit)
  }
  for (const [code, entry] of index) if (!entry.parent) visit(code)
  return out
}

/** New minimal selection after ticking/unticking `code` (tri-state aware). */
export function toggle(selected, code, index) {
  const entry = index.get(code)
  if (!entry) return minimise(selected, index)
  const leaves = selectedLeaves(selected, index)
  const all = entry.leaves.every(l => leaves.has(l))
  for (const l of entry.leaves) { if (all) leaves.delete(l); else leaves.add(l) }
  return minimise([...leaves], index)
}

/** 'all' | 'some' | 'none' for a node under the current selection. */
export function triState(code, selected, index) {
  const entry = index.get(code)
  if (!entry) return 'none'
  const leaves = selectedLeaves(selected, index)
  const n = entry.leaves.filter(l => leaves.has(l)).length
  return n === 0 ? 'none' : n === entry.leaves.length ? 'all' : 'some'
}

/** code -> n_events, rolling child counts up where a parent has none of its own. */
export function rollupCounts(tree) {
  const out = new Map()
  const walk = (node, level) => {
    const kids = node[LEVEL_CHILDREN[level]] || []
    let sum = 0
    for (const k of kids) sum += walk(k, NEXT_LEVEL[level])
    const own = Number(node.n_events)
    const total = Number.isFinite(own) ? own : sum
    out.set(node.code, total)
    return total
  }
  for (const d of tree?.domains || []) walk(d, 'domain')
  return out
}

/** Events the label-quality bar shows / hides for the current selection (every category when nothing is
 * ticked), summed over the leaf categories so it always agrees with the tree's own counts. */
export function qualityCounts(tree, selected, index) {
  const leaves = selected && selected.length ? [...selectedLeaves(selected, index)] : null
  let shown = 0
  let hidden = 0
  for (const [code, entry] of index) {
    if (entry.level !== 'category') continue
    if (leaves && !leaves.includes(code)) continue
    shown += Number(entry.node.n_events) || 0
    hidden += Number(entry.node.n_hidden) || 0
  }
  return { shown, hidden, eligible: shown + hidden }
}

export function labelFor(code, index) {
  const entry = index.get(code)
  return entry ? (entry.node.name || code) : code
}

export function pathFor(code, index) {
  const entry = index.get(code)
  return entry ? entry.path.join(' › ') : code
}

/** Tree pruned to nodes matching `query` (code or name) or having a matching
 * descendant. A matching parent keeps its whole subtree. Empty query = tree. */
export function filterTree(tree, query) {
  const q = String(query || '').trim().toLowerCase()
  if (!q) return tree
  const hit = n => String(n.code).toLowerCase().includes(q) || String(n.name || '').toLowerCase().includes(q)
  const prune = (node, level) => {
    if (hit(node)) return node
    const key = LEVEL_CHILDREN[level]
    if (!key) return null
    const kids = (node[key] || []).map(c => prune(c, NEXT_LEVEL[level])).filter(Boolean)
    return kids.length ? { ...node, [key]: kids } : null
  }
  return { ...tree, domains: (tree?.domains || []).map(d => prune(d, 'domain')).filter(Boolean) }
}
