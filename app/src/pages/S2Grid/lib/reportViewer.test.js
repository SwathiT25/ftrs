import assert from 'node:assert/strict'
import { test } from 'node:test'
import { configRows, countLabel, linkCitations, refMeta, sourceLabel } from './reportViewer.js'

test('citations in a summary become links to the numbered reference', () => {
  assert.equal(linkCitations('Strikes hit the port #3 and the road #12.'), 'Strikes hit the port [#3](#ref-3) and the road [#12](#ref-12).')
  assert.equal(linkCitations('See [4] and [5].'), 'See [4](#ref-4) and [5](#ref-5).')
  assert.equal(linkCitations('#2 starts the line'), '[#2](#ref-2) starts the line')
  assert.equal(linkCitations('a [real link](https://x.org/a#3) stays'), 'a [real link](https://x.org/a#3) stays')   // not inside an existing link
  assert.equal(linkCitations('colour #ff0000 and C#'), 'colour #ff0000 and C#')                                          // not a citation
  assert.equal(linkCitations('[3](#ref-3) already'), '[3](#ref-3) already')
  assert.equal(linkCitations(null), '')
})

test('labels say what kind of alert it is and what it counts', () => {
  assert.equal(sourceLabel('news'), 'News'); assert.equal(sourceLabel('social'), 'Social media')
  assert.equal(countLabel('news', 1), '1 article'); assert.equal(countLabel('news', 12), '12 articles'); assert.equal(countLabel('social', 9), '9 posts'); assert.equal(countLabel('social', 0), '0 posts')
  assert.equal(refMeta({ source: 'www.rediff.com', topic: 'D09.T01' }), 'rediff.com · topic D09.T01'); assert.equal(refMeta({}), '')
})

test('what the alert watches is shown as readable rows, empty ones left out', () => {
  assert.deepEqual(configRows({ keywords: 'Pakistan, India', mode: 'taxonomy', topic_codes: ['T1', 'T2'], domain_codes: [], timezone: 'Asia/Kolkata', junk: 'x' }),
    [{ label: 'Keywords', value: 'Pakistan, India' }, { label: 'Mode', value: 'taxonomy' }, { label: 'Topics', value: 'T1, T2' }, { label: 'Time zone', value: 'Asia/Kolkata' }])
  assert.deepEqual(configRows({}), []); assert.deepEqual(configRows(null), [])
})
