import assert from 'node:assert/strict'
import { isDigestFilterPayload } from './digestFilterPayload.js'
import { pruneSavedEventCodes } from './savedEventCodes.js'

const good = {
  countries: [{ code: 'IN', name: 'India' }],
  roots: [{ code: '14', label: 'Protest' }],
  events: [{ code: '140', root_code: '14', label: 'Demonstrate' }],
}
assert.equal(isDigestFilterPayload(good), true)
assert.equal(isDigestFilterPayload({ ...good, events: [] }), false,
  'an empty/malformed event taxonomy cannot authorize pruning')
assert.equal(isDigestFilterPayload({ ...good, events: undefined }), false)
assert.equal(isDigestFilterPayload({ ...good, events: [{ code: '140', root_code: '99', label: 'bad root' }] }), false)

const saved = new Set(['140', '141'])
assert.equal(pruneSavedEventCodes(saved, [], new Set(), isDigestFilterPayload({ ...good, events: [] })), saved,
  'malformed taxonomy leaves saved event codes untouched')
console.log('Digest filter payload validation: 5 checks passed')
