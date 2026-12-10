// Pure helpers for the Country picker's two list modes: "With events" (countries that have mappable articles in scope, the
// default) and "All countries" (every country GDELT placed an event in; `n_events` is 0 where nothing is mappable and
// `n_unmapped` counts the articles whose place is country level only, which the map never draws).

/** Query params for the countries list: only "all" is sent, so the default URL is exactly what it was before. */
export function countryListParams(filters) {
  return filters?.countryList === 'all' ? { country_list: 'all' } : {}
}

/** The countries that have mappable articles: what alert rules and the default list offer. */
export function countriesWithEvents(items = []) {
  return items.filter(c => Number(c.n_events) > 0)
}

/**
 * Ticked countries that have no mappable article in the current scope, so the analyst is told why the map is empty for
 * them instead of silently showing nothing. Needs the list the ticked code came from; unknown codes are skipped.
 */
export function tickedWithoutEvents(items = [], value = []) {
  const byCode = new Map(items.map(c => [c.code, c]))
  return value
    .map(code => byCode.get(code))
    .filter(c => c && !(Number(c.n_events) > 0))
    .map(c => ({ code: c.code, name: c.description || c.code, unmapped: Number(c.n_unmapped) || 0 }))
}

/**
 * The countries an alert rule may watch. v4.1: every country by name (a rule watches future events, so it must not depend on
 * the selected day or on which countries have events today); until that list has loaded, or if it failed, the countries with
 * mappable events. Legacy (non-v4.1) mode keeps its own list unchanged. -> { items, ready }
 */
export function alertCountryList({ isV41, names = [], countries = [] }) {
  if (!isV41) return { items: countries, ready: true }
  if (names.length) return { items: names, ready: true }
  return { items: countriesWithEvents(countries), ready: false }
}
