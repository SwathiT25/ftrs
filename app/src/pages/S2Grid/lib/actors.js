// CAMEO actor codes (EDU, USAGOV, ...) with their full names, for the event panel and the events popup.
// The backend sends actor1_name / actor2_name when it could decode the code; a code it could not decode stays a code.

/** The actors of one event as {value, note}: names first (the readable part), the raw codes second. */
export function actorsView(ev) {
  const slots = [[ev?.actor1code, ev?.actor1_name], [ev?.actor2code, ev?.actor2_name]].filter(([code]) => code)
  if (!slots.length) return { value: '–', note: '' }
  const names = slots.map(([code, name]) => name || code)
  const codes = slots.map(([code]) => code)
  const anyName = slots.some(([, name]) => name)
  return { value: names.join(' → '), note: anyName ? codes.join(' → ') : '' }
}

/** One short line for lists: "Education → Government" (falls back to the codes). */
export function actorsLine(ev) {
  const { value } = actorsView(ev)
  return value === '–' ? '' : value
}
