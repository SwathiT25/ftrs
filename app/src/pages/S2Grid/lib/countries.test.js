import assert from 'node:assert/strict'
import { test } from 'node:test'
import { alertCountryList, countriesWithEvents, countryListParams, tickedWithoutEvents } from './countries.js'

const items = [
  { code: 'IN', description: 'India', n_events: 5, n_unmapped: 2 },
  { code: 'MV', description: 'Maldives', n_events: 0, n_unmapped: 3 },
  { code: 'NR', description: 'Nauru', n_events: 0, n_unmapped: 0 },
]

test('only the "all" list mode adds a param, so the default URL is unchanged', () => {
  assert.deepEqual(countryListParams({}), {})
  assert.deepEqual(countryListParams({ countryList: 'events' }), {})
  assert.deepEqual(countryListParams({ countryList: 'all' }), { country_list: 'all' })
  assert.deepEqual(countryListParams(undefined), {})
})

test('countriesWithEvents keeps only countries with mappable articles', () => {
  assert.deepEqual(countriesWithEvents(items).map(c => c.code), ['IN'])
  assert.deepEqual(countriesWithEvents([]), [])
  assert.deepEqual(countriesWithEvents(undefined), [])
})

test('tickedWithoutEvents explains empty countries and skips unknown or populated ones', () => {
  assert.deepEqual(tickedWithoutEvents(items, ['IN', 'MV', 'NR', 'ZZ']), [
    { code: 'MV', name: 'Maldives', unmapped: 3 },
    { code: 'NR', name: 'Nauru', unmapped: 0 },
  ])
  assert.deepEqual(tickedWithoutEvents(items, ['IN']), [])
  assert.deepEqual(tickedWithoutEvents([], ['MV']), [])
})

test('alert rules are offered every country by name, whatever day or list the map shows', () => {
  const names = [{ code: 'IN', description: 'India' }, { code: 'MV', description: 'Maldives' }, { code: 'NR', description: 'Nauru' }]
  assert.deepEqual(alertCountryList({ isV41: true, names, countries: items.slice(0, 1) }), { items: names, ready: true })
  // the picker's own list (events or all) never shrinks or grows the alert list
  assert.deepEqual(alertCountryList({ isV41: true, names, countries: items }).items, names)
})

test('alert country list falls back to the countries with events until the names load, and keeps legacy mode as is', () => {
  assert.deepEqual(alertCountryList({ isV41: true, names: [], countries: items }), { items: [items[0]], ready: false })
  assert.deepEqual(alertCountryList({ isV41: true }), { items: [], ready: false })
  assert.deepEqual(alertCountryList({ isV41: false, names: [{ code: 'X' }], countries: items }), { items, ready: true })
})
