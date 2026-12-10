import assert from 'node:assert/strict'
import { test } from 'node:test'
import { FAR_FROM_PICKED_KM, chosenHow, coordinateNote, distanceKm, kindLabel, parseCoordinate, placeContext, placeFill, splitPastedPair } from './placeSearch.js'

const patna = { id: 'kb:gn:1260086', name: 'Patna', display: 'Patna, Bihar, India', kind: 'city', detail: 'PPLA', iso2: 'IN', country: 'India', admin1: 'Bihar', lat: 25.59408, lon: 85.13563 }

test('picking a suggestion fills place, country and coordinates', () => {
  assert.deepEqual(placeFill(patna), { place: 'Patna, Bihar', country: 'India', iso2: 'IN', lat: '25.59408', lon: '85.13563', placeId: 'kb:gn:1260086' })
  assert.equal(placeFill({ ...patna, admin1: null }).place, 'Patna')
  assert.equal(placeFill({ ...patna, admin1: 'Patna' }).place, 'Patna')                       // no "Patna, Patna"
  const india = placeFill({ id: 'kb:country:IN', name: 'India', kind: 'country', iso2: 'IN', country: 'India', lat: 21.1205, lon: 82.7528 })
  assert.equal(india.place, 'India'); assert.equal(india.country, 'India')
  assert.equal(placeFill(null), null)
})

test('suggestions say what they are and where', () => {
  assert.equal(kindLabel(patna), 'city')
  assert.equal(kindLabel({ kind: 'site', detail: 'military_base' }), 'military base')
  assert.equal(kindLabel({ kind: 'feature', detail: 'island' }), 'island')
  assert.equal(kindLabel({ kind: 'place', detail: 'PPLX' }), 'neighbourhood')
  assert.equal(kindLabel({ kind: 'place', detail: 'PPL' }), 'town / village')
  assert.equal(kindLabel({ kind: 'area', detail: 'LCTY' }), 'locality')
  assert.equal(placeContext(patna), 'Bihar, India')
  assert.equal(placeContext({ name: 'India', kind: 'country', country: 'India' }), '')
})

test('hand-typed coordinates are read leniently and never guessed', () => {
  assert.equal(parseCoordinate('25.6', 'lat'), 25.6)
  assert.equal(parseCoordinate('-85,117', 'lon'), -85.117)             // decimal comma
  assert.equal(parseCoordinate(' 25.6° N ', 'lat'), 25.6)
  assert.equal(parseCoordinate('85.1 W', 'lon'), -85.1)
  assert.equal(parseCoordinate('12.5 S', 'lat'), -12.5)
  assert.equal(parseCoordinate('85.1 E', 'lat'), null)                  // an E is not a latitude
  for (const bad of ['', 'abc', '12..3', '1,2,3', null, undefined]) assert.equal(parseCoordinate(bad, 'lat'), null, String(bad))
})

test('a pasted "lat, lon" pair is split over both boxes', () => {
  assert.deepEqual(splitPastedPair('25.600, 85.117'), ['25.600', '85.117'])
  assert.deepEqual(splitPastedPair('25.6 85.1'), ['25.6', '85.1'])
  assert.deepEqual(splitPastedPair('-33.9;151.2'), ['-33.9', '151.2'])
  assert.equal(splitPastedPair('25.6'), null)
  assert.equal(splitPastedPair('Patna, 85'), null)
})

test('distance between two places', () => {
  assert.ok(Math.abs(distanceKm(28.6139, 77.209, 19.076, 72.8777) - 1148) < 12)
  assert.equal(distanceKm(10, 10, 10, 10), 0)
})

test('the coordinate note warns when far from the picked place, else names the nearest known place', () => {
  const picked = { display: 'Patna, Bihar, India', lat: 25.59408, lon: 85.13563 }
  assert.equal(coordinateNote({ lat: null, lon: 1, picked }), null)
  assert.equal(coordinateNote({ lat: 25.6, lon: 85.12, picked, nearest: { display: 'Patna', distance_km: 2 } }).level, 'info')
  const far = coordinateNote({ lat: 28.6, lon: 77.2, picked, nearest: { display: 'Delhi', distance_km: 1 } })
  assert.equal(far.level, 'warn'); assert.match(far.text, /km from Patna, Bihar, India/)
  assert.ok(FAR_FROM_PICKED_KM >= 10)
  assert.match(coordinateNote({ lat: 25.6, lon: 85.1, nearest: { display: 'Patna, Bihar, India', distance_km: 0.4 } }).text, /Patna, Bihar, India \(less than 1 km away\)/)
  assert.match(coordinateNote({ lat: 0, lon: -140, nearest: null }).text, /No known place/)
})

test('how the place was given is recorded: search, manual, or nothing', () => {
  assert.equal(chosenHow({ placeId: 'kb:gn:1', place: 'Patna' }), 'search')
  assert.equal(chosenHow({ placeId: '', place: 'Hazratbal' }), 'manual')
  assert.equal(chosenHow({ placeId: '', place: '', country: 'India' }), 'manual')
  assert.equal(chosenHow({ placeId: '', place: ' ', country: '' }), '')
})
