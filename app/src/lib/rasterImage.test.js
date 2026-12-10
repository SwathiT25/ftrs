import assert from 'node:assert/strict'
import { test } from 'node:test'
import { isSupportedRasterDataUrl, isSupportedRasterFile } from './rasterImage.js'

const onePixelPng = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aW1sAAAAASUVORK5CYII='

test('raster data URL allows PNG signature and blocks SVG, script URLs, and MIME mismatch', () => {
  assert.equal(isSupportedRasterDataUrl(onePixelPng), true)
  assert.equal(isSupportedRasterDataUrl('data:image/svg+xml;base64,PHN2Zz48L3N2Zz4='), false)
  assert.equal(isSupportedRasterDataUrl('javascript:alert(1)'), false)
  assert.equal(isSupportedRasterDataUrl('data:image/jpeg;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB'), false)
  assert.equal(isSupportedRasterDataUrl('data:image/png;base64,not_base64!'), false)
})

test('file chooser validation requires an allowed MIME and matching raster bytes', () => {
  const png = Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 0, 0x49, 0x48, 0x44, 0x52, 0, 0, 0, 1, 0, 0, 0, 1])
  assert.equal(isSupportedRasterFile({ type: 'image/png' }, png), true)
  assert.equal(isSupportedRasterFile({ type: 'image/png' }, new Uint8Array([1, 2, 3, 4])), false)
  assert.equal(isSupportedRasterFile({ type: 'image/svg+xml' }, png), false)
})
