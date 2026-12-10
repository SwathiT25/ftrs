import assert from 'node:assert/strict'
import { test } from 'node:test'
import { eventClass, eventClassForSelection } from './eventClass.js'

test('v41 row uses class_*', () => {
  assert.deepEqual(eventClass({ class_code: 'D01.T02.C01', class_name: 'Bombing', class_path: 'A › B › Bombing', eventcode: '183', description: 'x' }),
    { code: 'D01.T02.C01', name: 'Bombing', path: 'A › B › Bombing' })
})
test('legacy row falls back to eventcode/description', () => {
  assert.deepEqual(eventClass({ eventcode: '138', description: 'Threaten' }), { code: '138', name: 'Threaten', path: 'Threaten' })
})

const ROW = { class_code: 'D09.T05.C01', class_name: 'Drug Production & Trafficking',
  class_path: 'Terrorism, Insurgency & Internal Security > Organised Crime > Drug Production & Trafficking' }

test('event list label: domain by default, whatever the row category', () => {
  assert.deepEqual(eventClassForSelection(ROW, []), { code: 'D09', name: 'Terrorism, Insurgency & Internal Security', path: ROW.class_path })
  assert.equal(eventClassForSelection(ROW).code, 'D09')
})
test('event list label: a ticked domain stays at domain level', () => {
  assert.equal(eventClassForSelection(ROW, ['D09']).name, 'Terrorism, Insurgency & Internal Security')
})
test('event list label: a ticked topic shows the topic', () => {
  assert.deepEqual(eventClassForSelection(ROW, ['D09.T05']), { code: 'D09.T05', name: 'Organised Crime', path: ROW.class_path })
})
test('event list label: a ticked category shows the category', () => {
  assert.deepEqual(eventClassForSelection(ROW, ['D09.T05.C01']), { code: 'D09.T05.C01', name: 'Drug Production & Trafficking', path: ROW.class_path })
})
test('event list label: only the ticked node that covers the row counts', () => {
  assert.equal(eventClassForSelection(ROW, ['D02.T03.C02', 'D09.T05']).code, 'D09.T05')
  assert.equal(eventClassForSelection(ROW, ['D09.T05.C02']).code, 'D09')           // sibling category: row falls back to domain
  assert.equal(eventClassForSelection(ROW, ['D09.T0']).code, 'D09')                // prefix must end on a dot boundary
})
test('event list label: tolerates the › separator and a missing path', () => {
  assert.equal(eventClassForSelection({ ...ROW, class_path: 'A › B › C' }, ['D09.T05']).name, 'B')
  assert.equal(eventClassForSelection({ class_code: 'D09.T05.C01', class_name: 'Drugs' }, ['D09.T05.C01']).name, 'Drugs')
  assert.equal(eventClassForSelection({ eventcode: '138', description: 'Threaten' }, ['D09']).code, '138')
})
