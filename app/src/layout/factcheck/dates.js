export const dateOf = value => {
  const d = value ? new Date(value) : null
  return d && !Number.isNaN(d.getTime()) ? d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : ''
}
export const timeOf = value => {
  const t = value ? Date.parse(value) : NaN
  return Number.isFinite(t) ? t : null
}
