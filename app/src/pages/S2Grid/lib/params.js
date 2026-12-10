// Shared query params for every S2 data endpoint. In non-v41 mode the returned
// object must be key-for-key what S2Grid.jsx built inline before taxonomy mode
// existed (see params.test.js); in v41 mode `taxa` replaces roots/codes.
/**
 * Source (publisher) filter params, taxonomy v4.1 only. Nothing is sent while no source is ticked, so every URL without
 * the filter is byte-for-byte what it was before. `source_mode` is 'out' for "everything except these".
 */
export function sourceParams(filters) {
  const sources = filters?.sources || []
  if (!sources.length) return {}
  return { sources, source_mode: filters.sourceMode === 'out' ? 'out' : 'in' }
}

/**
 * The filters after the selected day changes. The Source picker lists the sources that have articles on the selected day,
 * so ticked sources are reset (and the mode returns to "only these") in the same state update as the date: no request
 * ever carries a new day with the previous day's sources. "Reset" means the account's priority sources while that switch
 * is on (`filters.prioritySources`, see lib/sourcePriority.js) and none otherwise. Same day -> same object (no re-render).
 */
export function withDay(filters, date) {
  if (filters.date === date && (filters.dateFrom || date) === date) return filters
  return { ...filters, date, dateFrom: date, sources: filters.prioritySources || [], sourceMode: 'in' }
}

/**
 * The filters after the From-To range changes (taxonomy v4.1). `date` stays the range's last day -- the day everything
 * else in the page already reads -- and `dateFrom` is its first. Same rule as withDay: ticked sources are cleared in the
 * same update, and an unchanged range returns the same object.
 */
export function withRange(filters, from, to) {
  if (filters.date === to && (filters.dateFrom || to) === from) return filters
  return { ...filters, date: to, dateFrom: from, sources: filters.prioritySources || [], sourceMode: 'in' }
}

/**
 * The date part of every data URL. Taxonomy v4.1 sends the From-To range as date_from/date_to (the backend then ignores
 * `span`, so none is sent); the thematic backend keeps its single `date` and is untouched.
 */
export function dateScopeParams(filters, isV41) {
  if (filters.allDates) return { all: true }
  if (!filters.date) return {}
  return isV41 ? { date_from: filters.dateFrom || filters.date, date_to: filters.date } : { date: filters.date }
}

export function buildCodeParams(filters, isV41, dateParams = {}) {
  const tail = {
    countries: filters.countries,
    color_mode: filters.colorMode,
    goldstein_red: filters.goldsteinRed,
    goldstein_green: filters.goldsteinGreen,
    weighted_yellow: filters.weightedYellow,
    weighted_red: filters.weightedRed,
  }
  const agg = {
    agg_mode: filters.aggMode,
    agg_critical_min: filters.aggCriticalMin,
    agg_elevated_min: filters.aggElevatedMin,
  }
  if (!isV41) {
    return { ...dateParams, roots: filters.roots, codes: filters.codes, ...tail, ...agg }
  }
  return {
    ...dateParams,
    taxa: filters.taxa || [],
    quality: filters.quality || 'default',
    ...tail,
    ...sourceParams(filters),
    hybrid_yellow: filters.hybridYellow,
    hybrid_red: filters.hybridRed,
    ...agg,
  }
}
