export function pruneSavedEventCodes(previous, events, selectedRoots, taxonomyLoaded) {
  if (!taxonomyLoaded) return previous
  const visibleCodes = new Set((events || [])
    .filter(event => selectedRoots.has(event.root_code))
    .map(event => event.code))
  const next = new Set([...previous].filter(code => visibleCodes.has(code)))
  return next.size === previous.size ? previous : next
}
