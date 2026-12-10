// Per-account priority sources (taxonomy v4.1). The saved list is the account's own and lives on the server
// (/api/s2/prefs/source-priority); `filters.prioritySources` holds the list while the "priority" switch is ON and []
// while it is off, so a date change (lib/params.js withDay / withRange) falls back to exactly what the switch says.
// All helpers are pure.

/** Same hosts, whatever the order. */
export function sameSources(a = [], b = []) {
  if (a.length !== b.length) return false
  const set = new Set(a)
  return b.every(h => set.has(h))
}

/**
 * Where the Source filter stands against the account's saved list:
 *  'none'   nothing saved,
 *  'on'     the ticks are exactly the saved list, "only these",
 *  'custom' something else is ticked (or the mode is "all except these"),
 *  'off'    nothing ticked: every source.
 */
export function priorityState(filters, saved = []) {
  if (!saved.length) return 'none'
  const ticked = filters?.sources || []
  const inMode = (filters?.sourceMode || 'in') === 'in'
  if (inMode && ticked.length && sameSources(ticked, saved)) return 'on'
  if (!ticked.length) return 'off'
  return 'custom'
}

/** Save needs an "only these" selection with at least one source, and one that differs from what is saved. */
export function canSave(filters, saved = []) {
  const ticked = filters?.sources || []
  return (filters?.sourceMode || 'in') === 'in' && ticked.length > 0 && !sameSources(ticked, saved)
}

/** Switch priority ON: the filter becomes the saved list, "only these", and date changes keep it. */
export function withPriorityOn(filters, saved = []) {
  return { ...filters, sources: [...saved], sourceMode: 'in', prioritySources: [...saved] }
}

/** Switch priority OFF: every source, and date changes keep showing every source. The saved list is not touched. */
export function withPriorityOff(filters) {
  return { ...filters, sources: [], sourceMode: 'in', prioritySources: [] }
}

/** Saved hosts that the current scope's source list does not contain (no article from them in this range). */
export function savedWithoutArticles(saved = [], items = []) {
  const present = new Set(items.map(i => i.code))
  return saved.filter(h => !present.has(h))
}
