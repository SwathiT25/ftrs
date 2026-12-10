import assert from 'node:assert/strict'
import { remarkCitations } from './remarkCitations.js'

const tree = {
  type: 'root',
  children: [
    { type: 'paragraph', children: [
      { type: 'text', value: 'See #3, #2024Elections and https://x.test/#5; then ' },
      { type: 'link', url: '#3', children: [{ type: 'text', value: '#3' }] },
      { type: 'text', value: ' and ' },
      { type: 'inlineCode', value: '#8' },
      { type: 'text', value: '.' },
    ] },
    { type: 'code', value: '#9' },
  ],
}

remarkCitations()(tree)
const paragraph = tree.children[0].children
assert.equal(paragraph[1].type, 'link')
assert.equal(paragraph[1].url, '#source-3')
assert.equal(paragraph[3].type, 'link')
assert.equal(paragraph[3].url, '#3', 'an existing fragment link is unchanged')
assert.equal(paragraph[5].type, 'inlineCode')
assert.equal(tree.children[1].type, 'code')
assert.equal(paragraph[0].value, 'See ')
assert.equal(paragraph[4].value, ' and ')
assert.equal(paragraph.at(-1).value, '.')
assert.match(paragraph[2].value, /https:\/\/x\.test\/#5/)
console.log('Report citation AST helper: 7 checks passed')
