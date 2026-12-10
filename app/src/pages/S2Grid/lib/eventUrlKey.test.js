import test from 'node:test'
import assert from 'node:assert/strict'
import { urlKey } from '../eventUrl.js'

test('the same article compares equal however its link is written', () => {
  const k = urlKey('https://www.OilPrice.com/Energy/news-1/')
  assert.equal(k, urlKey('http://oilprice.com/Energy/news-1#comments'))
  assert.notEqual(k, urlKey('https://oilprice.com/Energy/news-2'))
  assert.equal(urlKey('https://a.com/x?id=1'), 'a.com/x?id=1')
  assert.notEqual(urlKey('https://a.com/x?id=1'), urlKey('https://a.com/x?id=2'))
})

test('no link, no key', () => {
  assert.equal(urlKey(''), null)
  assert.equal(urlKey(null), null)
  assert.equal(urlKey(undefined), null)
})
