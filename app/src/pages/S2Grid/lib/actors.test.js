import assert from 'node:assert/strict'
import { test } from 'node:test'
import { actorsLine, actorsView } from './actors.js'

test('one decoded actor: the name is the value, the code the note', () => {
  assert.deepEqual(actorsView({ actor1code: 'EDU', actor1_name: 'Education' }), { value: 'Education', note: 'EDU' })
})

test('a pair reads "name → name" with the codes underneath', () => {
  assert.deepEqual(actorsView({ actor1code: 'USAGOV', actor1_name: 'United States · Government', actor2code: 'COP', actor2_name: 'Police forces' }),
    { value: 'United States · Government → Police forces', note: 'USAGOV → COP' })
})

test('an undecodable code stays a code; mixed pairs keep the name where there is one', () => {
  assert.deepEqual(actorsView({ actor1code: 'ZZZ' }), { value: 'ZZZ', note: '' })
  assert.deepEqual(actorsView({ actor1code: 'ZZZ', actor2code: 'GOV', actor2_name: 'Government' }), { value: 'ZZZ → Government', note: 'ZZZ → GOV' })
})

test('no actors, or only a second actor', () => {
  assert.deepEqual(actorsView({}), { value: '–', note: '' })
  assert.deepEqual(actorsView(null), { value: '–', note: '' })
  assert.deepEqual(actorsView({ actor2code: 'GOV', actor2_name: 'Government' }), { value: 'Government', note: 'GOV' })
  assert.equal(actorsLine({}), '')
  assert.equal(actorsLine({ actor1code: 'EDU', actor1_name: 'Education' }), 'Education')
})
