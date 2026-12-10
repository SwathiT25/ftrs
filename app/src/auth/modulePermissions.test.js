import test from 'node:test'
import assert from 'node:assert/strict'
import { isModuleAllowed } from './modulePermissions.js'

test('legacy users without module permissions keep access', () => {
  assert.equal(isModuleAllowed({ id: 7, role: 'user' }, 'news-media'), true)
  assert.equal(isModuleAllowed({ id: 7, role: 'user' }, 'social-media'), true)
})

test('present malformed permission fields fail closed', () => {
  for (const allowed_modules of [undefined, null, 'news-media', { 'news-media': true }, 0, true, ['news-media', null]]) {
    const user = { role: 'user', allowed_modules }
    assert.equal(isModuleAllowed(user, 'news-media'), false)
    assert.equal(isModuleAllowed(user, 'social-media'), false)
  }
})

test('an explicit empty permission list denies modules', () => {
  assert.equal(isModuleAllowed({ role: 'user', allowed_modules: [] }, 'news-media'), false)
  assert.equal(isModuleAllowed({ role: 'user', allowed_modules: [] }, 'social-media'), false)
})

test('a one-module allowlist does not grant the other chat corpus', () => {
  for (const moduleKey of ['news-media', 'social-media']) {
    const user = { role: 'user', allowed_modules: [moduleKey] }
    assert.equal(isModuleAllowed(user, moduleKey), true)
    assert.equal(isModuleAllowed(user, moduleKey === 'news-media' ? 'social-media' : 'news-media'), false)
  }
})

test('admins retain access with missing, empty, malformed and single-module permissions', () => {
  const admin = { role: 'admin' }
  assert.equal(isModuleAllowed(admin, 'news-media'), true)
  assert.equal(isModuleAllowed(admin, 'social-media'), true)
  for (const allowed_modules of [[], undefined, null, 'news-media', {}, ['news-media'], ['news-media', null]]) {
    assert.equal(isModuleAllowed({ ...admin, allowed_modules }, 'news-media'), true)
    assert.equal(isModuleAllowed({ ...admin, allowed_modules }, 'social-media'), true)
  }
})

test('an unauthenticated identity is not granted module access', () => {
  assert.equal(isModuleAllowed(null, 'social-media'), false)
})
