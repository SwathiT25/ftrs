import test from 'node:test'
import assert from 'node:assert/strict'
import { splitParagraphs, placeTerms, markParts, countHits, sourceLabel } from './articleText.js'

test('paragraphs split on blank lines, else on single lines, and empty text gives none', () => {
  assert.deepEqual(splitParagraphs('One.\n\nTwo.\n\n\nThree.'), ['One.', 'Two.', 'Three.'])
  assert.deepEqual(splitParagraphs('One.\nTwo.\r\nThree.'), ['One.', 'Two.', 'Three.'])
  assert.deepEqual(splitParagraphs('   '), [])
  assert.deepEqual(splitParagraphs(null), [])
})

test('a wall of text is cut at sentence ends and nothing is lost', () => {
  const sentence = 'The court heard the matter on Tuesday and reserved its order.'
  const wall = Array(40).fill(sentence).join(' ')
  const parts = splitParagraphs(wall)
  assert.ok(parts.length > 2)
  assert.ok(parts.every(p => p.length < 800))
  assert.equal(parts.join(' '), wall)
})

test('a short paragraph is left whole', () => {
  assert.deepEqual(splitParagraphs('Short one. Two sentences.'), ['Short one. Two sentences.'])
})

test('place terms take the first part of the label and skip short ones', () => {
  assert.deepEqual(placeTerms('Mumbai, Maharashtra, India'), ['Mumbai'])
  assert.deepEqual(placeTerms('Kalkaji (locality), Delhi'), ['Kalkaji'])
  assert.deepEqual(placeTerms('NY, USA'), [])
  assert.deepEqual(placeTerms(null), [])
})

test('markParts marks every case-insensitive occurrence and keeps the text intact', () => {
  const parts = markParts('Delhi police said delhi was calm; DELHI again.', ['Delhi'])
  assert.equal(parts.filter(p => p.hit).length, 3)
  assert.equal(parts.map(p => p.text).join(''), 'Delhi police said delhi was calm; DELHI again.')
})

test('regex characters in a place name are literal', () => {
  const parts = markParts('Visit St. John (old) today', ['St. John (old)'])
  assert.deepEqual(parts.filter(p => p.hit).map(p => p.text), ['St. John (old)'])
  assert.deepEqual(markParts('a.b', ['a.b']).filter(p => p.hit).length, 1)
  assert.equal(markParts('axb', ['a.b']).filter(p => p.hit).length, 0)
})

test('no terms, or no text, is one plain part', () => {
  assert.deepEqual(markParts('text', []), [{ text: 'text', hit: false }])
  assert.deepEqual(markParts('', ['Delhi']), [{ text: '', hit: false }])
})

test('countHits totals across paragraphs; sourceLabel names the source', () => {
  assert.equal(countHits(['Delhi here', 'and delhi there', 'none'], ['Delhi']), 2)
  assert.equal(sourceLabel({ found: true, source: 'gdelt' }), 'GDELT article')
  assert.equal(sourceLabel({ found: true, source: 'trusted', outlet: 'thehindu.com' }), 'Trusted source · thehindu.com')
  assert.equal(sourceLabel({ found: false }), '')
})
