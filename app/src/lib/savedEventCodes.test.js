import assert from 'node:assert/strict'
import { pruneSavedEventCodes } from './savedEventCodes.js'

const saved = new Set(['140', '141'])
assert.equal(pruneSavedEventCodes(saved, [], new Set(), false), saved,
  'unknown/unavailable taxonomy must preserve every saved event code')
assert.deepEqual([...pruneSavedEventCodes(saved, [
  { code: '140', root_code: '14' },
  { code: '141', root_code: '14' },
], new Set(['14']), true)], ['140', '141'])
assert.deepEqual([...pruneSavedEventCodes(saved, [
  { code: '140', root_code: '14' },
], new Set(['14']), true)], ['140'],
  'after successful taxonomy load, codes absent from selected roots may be pruned')
console.log('Saved digest event-code helper: 3 checks passed')
