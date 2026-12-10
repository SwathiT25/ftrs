export function isDigestFilterPayload(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return false
  const { countries, roots, events } = payload
  if (!Array.isArray(countries) || !Array.isArray(roots) || !Array.isArray(events)) return false
  // A blank event list is not a valid taxonomy: it would make every saved
  // event code look stale and cause destructive pruning.
  if (!roots.length || !events.length) return false
  if (!countries.every(item => typeof item?.code === 'string' && typeof item?.name === 'string')) return false
  if (!roots.every(item => typeof item?.code === 'string' && typeof item?.label === 'string')) return false
  const rootCodes = new Set(roots.map(item => item.code))
  return events.every(item => typeof item?.code === 'string'
    && typeof item?.root_code === 'string'
    && typeof item?.label === 'string'
    && rootCodes.has(item.root_code))
}
