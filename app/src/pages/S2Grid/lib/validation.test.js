import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  bandFor, buildStepPayload, buildSubmitPayload, draftFromSaved, initialStep, isFinished, metricsChanged,
  goldFromFraction, goldsteinContext, goldsteinOptions, metricsFromEvent, parseMetrics, reviewProblems, severityBreakdown, stepsStatus, validateStep, visibleSteps,
  snapGoldstein, stepGoldstein, weightedSeverity,
} from './validation.js'

const close = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) < eps, `${a} !~ ${b}`)

test('weightedSeverity without casualty readings rescales the first two terms', () => {
  // goldstein -10 -> 0.3 * 1 ; quad 4 -> 0.2 ; (0.3 + 0.2) / 0.5 = 1
  close(weightedSeverity({ goldsteinscale: -10, quadclass: 4 }), 1)
  // goldstein -5, quad 3 -> (0.3*0.5 + 0.2*0.6) / 0.5 = 0.54
  close(weightedSeverity({ goldsteinscale: -5, quadclass: 3 }), 0.54)
  // cooperative events contribute nothing
  close(weightedSeverity({ goldsteinscale: 6, quadclass: 1 }), 0)
})

test('weightedSeverity with casualties adds the log-scaled term, capped at gamma', () => {
  const none = weightedSeverity({ goldsteinscale: -5, quadclass: 3, cas_kill: 0 })
  close(none, 0.3 * 0.5 + 0.2 * 0.6)
  const some = weightedSeverity({ goldsteinscale: -5, quadclass: 3, cas_kill: 10 })
  close(some, 0.3 * 0.5 + 0.2 * 0.6 + 0.5 * (Math.log(11) / Math.log(1001)))
  const huge = weightedSeverity({ goldsteinscale: -10, quadclass: 4, cas_kill: 1e9 })
  close(huge, 1)
})

test('empty strings count as missing readings, not zero casualties', () => {
  assert.equal(weightedSeverity({ goldsteinscale: '-5', quadclass: '3', cas_kill: '' }), weightedSeverity({ goldsteinscale: -5, quadclass: 3 }))
})

test('bandFor uses the cuts, inclusive at the lower edge', () => {
  assert.equal(bandFor(0.67), 'red')
  assert.equal(bandFor(0.34), 'yellow')
  assert.equal(bandFor(0.339), 'green')
  assert.equal(bandFor(0.12, { yellow: 0.12, red: 0.67 }), 'yellow')
  assert.equal(bandFor(null), '')
})

test('parseMetrics validates ranges and turns blanks into null', () => {
  const ok = parseMetrics({ goldsteinscale: '-3.5', quadclass: '4', cas_kill: '', actor1code: ' IND ' })
  assert.deepEqual(ok.errors, {})
  assert.equal(ok.value.goldsteinscale, -3.5)
  assert.equal(ok.value.cas_kill, null)
  assert.equal(ok.value.actor1code, 'IND')
  const bad = parseMetrics({ goldsteinscale: '11', quadclass: '7', cas_wound: '-1', tone_mean: 'x' })
  assert.deepEqual(Object.keys(bad.errors).sort(), ['cas_wound', 'goldsteinscale', 'quadclass', 'tone_mean'])
})

test('metricsChanged ignores whitespace only', () => {
  const ev = { goldsteinscale: -2, actor1code: 'IND' }
  const m = metricsFromEvent(ev)
  assert.equal(metricsChanged(m, { ...m, actor1code: ' IND ' }), false)
  assert.equal(metricsChanged(m, { ...m, goldsteinscale: '-3' }), true)
})

test('severityBreakdown parts add up to weightedSeverity, with and without casualties', () => {
  const cases = [
    { goldsteinscale: -5, quadclass: 3 },
    { goldsteinscale: -5, quadclass: 3, cas_kill: 10, cas_wound: 4 },
    { goldsteinscale: 3, quadclass: 1, cas_affect: 500 },
    { goldsteinscale: -10, quadclass: 4, cas_kill: 1e9 },
    {},
  ]
  for (const m of cases) {
    const b = severityBreakdown(m)
    close(b.parts.reduce((s, p) => s + p.contribution, 0), weightedSeverity(m))
    close(b.total, weightedSeverity(m))
  }
})

test('severityBreakdown exposes each casualty input with its coefficient', () => {
  const b = severityBreakdown({ goldsteinscale: -4, quadclass: 4, cas_kill: 3, cas_wound: 2 })
  assert.deepEqual(b.casualties.map(c => [c.key, c.coef, c.n]), [['cas_kill', 1, 3], ['cas_wound', 0.5, 2], ['cas_arrest', 0.25, null], ['cas_affect', 0.1, null]])
  close(b.casLog, Math.log(4) + 0.5 * Math.log(3))
  assert.equal(b.hasCasualty, true)
  assert.equal(b.rescale, false)
  const [gold, quad, cas] = b.parts
  close(gold.contribution, 0.3 * 0.4)
  close(quad.contribution, 0.2)
  close(cas.contribution, 0.5 * Math.min(1, (Math.log(4) + 0.5 * Math.log(3)) / Math.log(1001)))
})

test('with no casualty reading the casualty part is skipped and the others are rescaled', () => {
  const b = severityBreakdown({ goldsteinscale: -10, quadclass: 4 })
  assert.equal(b.hasCasualty, false)
  assert.equal(b.rescale, true)
  assert.equal(b.parts[2].skipped, true)
  assert.equal(b.parts[2].contribution, 0)
  close(b.total, 1)
})

test('isFinished: submitted in full, or rejected as not relevant', () => {
  assert.equal(isFinished(null), false)
  assert.equal(isFinished({ relevance: 'relevant', completed_step: 4 }), false)
  assert.equal(isFinished({ relevance: 'relevant', completed_step: 5 }), true)
  assert.equal(isFinished({ relevance: 'not_relevant', completed_step: 1 }), true)
})

test('a not-relevant draft only has relevance and review', () => {
  const d = draftFromSaved(null, {})
  assert.deepEqual(visibleSteps(d).map(s => s.id), ['relevance', 'location', 'taxonomy', 'severity', 'review'])
  assert.deepEqual(visibleSteps({ ...d, relevance: 'not_relevant' }).map(s => s.id), ['relevance', 'review'])
})

test('stepsStatus opens a step only once every earlier step is valid', () => {
  const d = draftFromSaved(null, {})
  assert.deepEqual(stepsStatus(d).map(s => s.unlocked), [true, false, false, false, false])
  const rel = { ...d, relevance: 'relevant' }
  assert.deepEqual(stepsStatus(rel).map(s => s.unlocked), [true, true, false, false, false])
  const upToTax = { ...rel, locationOk: true, taxIsCorrect: true }
  assert.deepEqual(stepsStatus(upToTax).map(s => s.unlocked), [true, true, true, true, false])
  assert.deepEqual(stepsStatus({ ...upToTax, expectedColour: 'red' }).map(s => s.unlocked), [true, true, true, true, false])
  assert.deepEqual(stepsStatus({ ...upToTax, expectedColour: 'red', expectedEventColour: 'red' }).map(s => s.unlocked), [true, true, true, true, true])
  // going back and breaking an earlier answer closes the later steps again
  assert.deepEqual(stepsStatus({ ...upToTax, expectedColour: 'red', expectedEventColour: 'red', locationOk: false }).map(s => s.unlocked), [true, true, false, false, false])
})

test('not relevant opens review straight away', () => {
  const s = stepsStatus({ ...draftFromSaved(null, {}), relevance: 'not_relevant' })
  assert.deepEqual(s.map(x => [x.id, x.unlocked]), [['relevance', true], ['review', true]])
})

test('reviewProblems lists the steps that still block the final save', () => {
  const d = { ...draftFromSaved(null, {}), relevance: 'relevant', locationOk: true }
  assert.deepEqual(reviewProblems(d).map(p => p.id), ['taxonomy', 'severity'])
  assert.deepEqual(reviewProblems({ ...d, taxIsCorrect: true, expectedColour: 'green' }).map(p => p.id), ['severity'])
  assert.deepEqual(reviewProblems({ ...d, taxIsCorrect: true, expectedColour: 'green', expectedEventColour: 'yellow' }), [])
  assert.deepEqual(reviewProblems({ ...draftFromSaved(null, {}), relevance: 'not_relevant' }), [])
})

test('initialStep opens a finished review on its summary', () => {
  assert.equal(initialStep(null), 'relevance')
  assert.equal(initialStep({ relevance: 'relevant', completed_step: 3 }), 'relevance')
  assert.equal(initialStep({ relevance: 'relevant', completed_step: 5 }), 'review')
  assert.equal(initialStep({ relevance: 'not_relevant', completed_step: 1 }), 'review')
})

test('buildSubmitPayload merges every visible step into one body without a step field', () => {
  const ev = { globaleventid: 9, class_code: 'D01.T01.C01', hybrid_w: 0.7, hybrid_band: 'red', goldsteinscale: -4, quadclass: 4, cas_kill: 1 }
  const ctx = { ev, url: 'https://x.test/a' }
  const d = { ...draftFromSaved(null, ev), relevance: 'relevant', locationOk: true, taxIsCorrect: false, taxSuggested: 'D02.T01.C01', expectedColour: 'yellow', notes: ' ok ' }
  const body = buildSubmitPayload(d, ctx)
  assert.equal('step' in body, false)
  assert.equal(body.article_url, 'https://x.test/a')
  assert.equal(body.relevance, 'relevant')
  assert.equal(body.location_ok, true)
  assert.equal(body.taxonomy_suggested, 'D02.T01.C01')
  assert.equal(body.expected_colour, 'yellow')
  assert.equal(body.notes, 'ok')
  assert.equal(body.metrics_edited.cas_kill, 1)
})

test('buildSubmitPayload for a not-relevant article carries no later-step answers', () => {
  const d = { ...draftFromSaved(null, {}), relevance: 'not_relevant', relevanceReason: 'Off topic', locationOk: true, expectedColour: 'red' }
  const body = buildSubmitPayload(d, { ev: {}, url: 'u' })
  assert.equal(body.relevance, 'not_relevant')
  assert.equal(body.relevance_reason, 'Off topic')
  for (const k of ['location_ok', 'taxonomy_is_correct', 'expected_colour', 'metrics_edited']) assert.equal(k in body, false)
})

test('validateStep asks for what the server will require', () => {
  const draft = draftFromSaved(null, {})
  assert.equal(validateStep('relevance', draft).ok, false)
  assert.equal(validateStep('relevance', { ...draft, relevance: 'relevant' }).ok, true)
  assert.equal(validateStep('location', { ...draft, locationOk: false }).errors.loc !== undefined, true)
  assert.equal(validateStep('location', { ...draft, locationOk: true }).ok, true)
  assert.equal(validateStep('taxonomy', { ...draft, taxIsCorrect: false }).errors.taxSuggested !== undefined, true)
  assert.equal(validateStep('taxonomy', { ...draft, taxIsCorrect: false, taxSuggested: 'D02.T01.C01' }).ok, true)
  assert.equal(validateStep('severity', draft).errors.expectedColour !== undefined, true)
  assert.equal(validateStep('review', draft).ok, true)
})

test('buildStepPayload sends only the step fields plus the context the analyst saw', () => {
  const ev = { globaleventid: 77, class_code: 'D09.T01.C02', hybrid_w: 0.68, hybrid_band: 'red', goldsteinscale: -6, quadclass: 4, cas_kill: 2 }
  const ctx = { ev, url: 'https://x.test/a' }
  const draft = { ...draftFromSaved(null, ev), relevance: 'relevant', locationOk: false, loc: { place: 'Delhi', country: 'India', lat: '28.6', lon: '' }, taxIsCorrect: false, taxSuggested: 'D02.T01.C01', expectedColour: 'yellow', expectedEventColour: 'red' }
  const rel = buildStepPayload('relevance', draft, ctx)
  assert.deepEqual(rel, { article_url: 'https://x.test/a', step: 'relevance', globaleventid: 77, category_id_at_review: 'D09.T01.C02', hybrid_w_at_review: 0.68, hybrid_band_at_review: 'red', grid_band_at_review: '', relevance: 'relevant', relevance_reason: '' })
  const loc = buildStepPayload('location', draft, ctx)
  assert.deepEqual(loc.location_corrected, { place: 'Delhi', country: 'India', lat: 28.6, lon: null, place_id: '', chosen: 'manual' })
  assert.equal('taxonomy_suggested' in loc, false)
  const tax = buildStepPayload('taxonomy', draft, ctx)
  assert.equal(tax.taxonomy_suggested, 'D02.T01.C01')
  const sev = buildStepPayload('severity', draft, ctx)
  assert.equal(sev.expected_colour, 'yellow')
  assert.equal(sev.expected_event_colour, 'red')
  assert.equal(sev.metrics_edited.cas_kill, 2)
  assert.equal(sev.metrics_original.goldsteinscale, -6)
  assert.equal(sev.preview_band, bandFor(weightedSeverity({ goldsteinscale: -6, quadclass: 4, cas_kill: 2 })))
})

test('a correct location or taxonomy never sends a stale correction', () => {
  const ctx = { ev: {}, url: 'u' }
  const draft = { ...draftFromSaved(null, {}), locationOk: true, loc: { place: 'old', country: '', lat: '', lon: '' }, taxIsCorrect: true, taxSuggested: 'D01' }
  assert.equal('location_corrected' in buildStepPayload('location', draft, ctx), false)
  assert.equal('taxonomy_suggested' in buildStepPayload('taxonomy', draft, ctx), false)
})

test('draftFromSaved prefills edited metrics over the event values', () => {
  const ev = { goldsteinscale: -2, cas_kill: 1 }
  const saved = { relevance: 'relevant', metrics_edited: { goldsteinscale: -8, cas_kill: null }, location_ok: false, location_corrected: { place: 'X', lat: 1.5 } }
  const d = draftFromSaved(saved, ev)
  assert.equal(d.metrics.goldsteinscale, '-8')
  assert.equal(d.metrics.cas_kill, '')
  assert.equal(d.loc.place, 'X')
  assert.equal(d.loc.lat, '1.5')
})

test('the severity step needs both an expected grid colour and an expected event colour', () => {
  const d = draftFromSaved(null, {})
  const e = validateStep('severity', d).errors
  assert.ok(e.expectedColour && e.expectedEventColour)
  assert.deepEqual(Object.keys(validateStep('severity', { ...d, expectedColour: 'red' }).errors), ['expectedEventColour'])
  assert.equal(validateStep('severity', { ...d, expectedColour: 'red', expectedEventColour: 'green' }).ok, true)
})

test('draftFromSaved restores both expected colours', () => {
  const d = draftFromSaved({ expected_colour: 'yellow', expected_event_colour: 'red' }, {})
  assert.equal(d.expectedColour, 'yellow')
  assert.equal(d.expectedEventColour, 'red')
})

test('the grid colour the popup was opened from travels with the submission', () => {
  const draft = { ...draftFromSaved(null, {}), relevance: 'relevant', locationOk: true, taxIsCorrect: true, expectedColour: 'red', expectedEventColour: 'red' }
  assert.equal(buildSubmitPayload(draft, { ev: {}, url: 'u', grid: { band: 'yellow', kind: 'cell' } }).grid_band_at_review, 'yellow')
  assert.equal(buildSubmitPayload(draft, { ev: {}, url: 'u' }).grid_band_at_review, '')
  assert.equal(buildSubmitPayload(draft, { ev: {}, url: 'u', grid: { band: 'purple' } }).grid_band_at_review, '')
})

test('goldsteinContext maps a value to its band, its event and every event type with that value', () => {
  const c = goldsteinContext(-9, '175')
  assert.equal(c.value, -9)
  assert.equal(c.band.id, 'conflictual')
  assert.equal(c.position, 0.05)
  assert.deepEqual(c.thisEvent, { code: '175', name: 'Use tactics of violent repression' })
  assert.ok(c.same.some(e => e.code === '175'))
  assert.ok(c.same.length >= 2, 'several CAMEO codes share -9')
  assert.equal(goldsteinContext(0, '010').band.id, 'neutral')
  assert.equal(goldsteinContext(6, '060').band.id, 'cooperative')
  assert.equal(goldsteinContext(10, '').position, 1)
})

test('goldsteinContext copes with a missing value, float noise and an unknown code', () => {
  assert.equal(goldsteinContext(null, '175'), null)
  assert.equal(goldsteinContext('', '175'), null)
  assert.equal(goldsteinContext(-0.10000000149011612, '011').value, -0.1)
  const unknown = goldsteinContext(-5, '999', 'Some name on the row')
  assert.deepEqual(unknown.thisEvent, { code: '999', name: 'Some name on the row' })
})

test('the Goldstein table is exact: every code has a value on the -10..+10 scale and a name', async () => {
  const { GOLDSTEIN_BY_CODE } = await import('./goldsteinMap.js')
  const entries = Object.entries(GOLDSTEIN_BY_CODE)
  assert.ok(entries.length > 200)
  for (const [code, [g, name]] of entries) {
    assert.match(code, /^\d{3,4}$/)
    assert.ok(g >= -10 && g <= 10, code)
    if (code !== '106') assert.ok(name.length > 0, `${code} has no name`)
  }
  assert.deepEqual(GOLDSTEIN_BY_CODE['173'], [-5, 'Arrest, detain, or charge with legal action'])
  assert.equal(GOLDSTEIN_BY_CODE['190'][0], -10)
})

test('goldsteinOptions lists every carried value once, low to high, and adds an unlisted recorded value', () => {
  const opts = goldsteinOptions()
  const values = opts.map(o => o.value)
  assert.deepEqual(values, [...new Set(values)].sort((a, b) => a - b))
  assert.equal(values[0], -10)
  assert.equal(values.at(-1), 10)
  assert.ok(opts.every(o => o.count >= 1 && o.band.id))
  const withExtra = goldsteinOptions(-6.123).map(o => o.value)
  assert.ok(withExtra.includes(-6.1))
})

test('changing the Goldstein value changes the event types listed with it', () => {
  const a = goldsteinContext(-6.5, '141').same.map(e => e.name)
  const b = goldsteinContext(-9, '141').same.map(e => e.name)
  assert.ok(a.includes('Demonstrate or rally'))
  assert.ok(!b.includes('Demonstrate or rally'))
  assert.ok(b.includes('Use tactics of violent repression'))
  assert.ok(a.every(n => n.length > 0), 'unnamed codes are not listed')
})

test('an edited Goldstein value is carried in the submitted metrics', () => {
  const ev = { goldsteinscale: -6.5, eventcode: '141' }
  const original = metricsFromEvent(ev)
  assert.equal(original.goldsteinscale, '-6.5')
  assert.equal(parseMetrics({ ...original, goldsteinscale: '-3' }).value.goldsteinscale, -3)
})

test('a relevance reason is only sent with a not-relevant answer', () => {
  const ev = { globaleventid: 1 }
  const d = draftFromSaved(null, ev)
  d.relevance = 'not_relevant'; d.relevanceReason = 'Off topic'
  assert.equal(buildStepPayload('relevance', d, { ev, url: 'u' }).relevance_reason, 'Off topic')
  d.relevance = 'relevant' // switched back after picking a reason
  assert.equal(buildStepPayload('relevance', d, { ev, url: 'u' }).relevance_reason, '')
})

test('a corrected location records whether the place was picked from the search or typed', () => {
  const ctx = { ev: {}, url: 'u' }
  const base = { ...draftFromSaved(null, {}), locationOk: false }
  const picked = buildStepPayload('location', { ...base, loc: { place: 'Patna, Bihar', country: 'India', lat: '25.59408', lon: '85.13563', placeId: 'kb:gn:1260086' } }, ctx)
  assert.deepEqual(picked.location_corrected, { place: 'Patna, Bihar', country: 'India', lat: 25.59408, lon: 85.13563, place_id: 'kb:gn:1260086', chosen: 'search' })
  const typed = buildStepPayload('location', { ...base, loc: { place: 'Hazratbal', country: 'India', lat: '34,1288', lon: '74.8368 E', placeId: '' } }, ctx)
  assert.deepEqual(typed.location_corrected, { place: 'Hazratbal', country: 'India', lat: 34.1288, lon: 74.8368, place_id: '', chosen: 'manual' })
  const coordsOnly = buildStepPayload('location', { ...base, loc: { place: '', country: '', lat: '25.6', lon: '85.1', placeId: '' } }, ctx)
  assert.equal(coordsOnly.location_corrected.chosen, '')
})

test('a saved correction reopens with its place id; coordinates are read leniently and must come as a pair', () => {
  const d = draftFromSaved({ location_ok: false, location_corrected: { place: 'Patna', country: 'India', lat: 25.6, lon: 85.1, place_id: 'kb:gn:1', chosen: 'search' } }, {})
  assert.equal(d.loc.placeId, 'kb:gn:1')
  const ok = loc => validateStep('location', { ...draftFromSaved(null, {}), locationOk: false, loc: { place: 'X', country: '', lat: '', lon: '', ...loc } })
  assert.equal(ok({ lat: '25,6', lon: '85.1 E' }).ok, true)
  assert.match(ok({ lat: '25.6', lon: '' }).errors.lon, /both/i)
  assert.match(ok({ lat: '', lon: '85.1' }).errors.lat, /both/i)
  assert.match(ok({ lat: '95', lon: '10' }).errors.lat, /-90 to 90/)
  assert.match(ok({ lat: '10', lon: '190' }).errors.lon, /-180 to 180/)
  assert.match(ok({ lat: 'abc', lon: '10' }).errors.lat, /-90 to 90/)
  assert.equal(ok({ place: '', lat: '', lon: '' }).errors.loc, 'Give the correct place, country or coordinates.')
})

test('dragging maps a position on the bar to a value that an event type really carries', () => {
  const options = goldsteinOptions()
  assert.equal(goldFromFraction(0), -10); assert.equal(goldFromFraction(1), 10); assert.equal(goldFromFraction(0.5), 0)
  assert.equal(goldFromFraction(-3), -10); assert.equal(goldFromFraction(7), 10); assert.equal(goldFromFraction(NaN), 0)
  const values = new Set(options.map(o => o.value))
  for (const f of [0, 0.07, 0.19, 0.33, 0.5, 0.61, 0.83, 1]) assert.ok(values.has(snapGoldstein(goldFromFraction(f), options)), `fraction ${f}`)
  assert.equal(snapGoldstein(-10, options), -10); assert.equal(snapGoldstein(10, options), 10)
  assert.equal(snapGoldstein(-6.4, [{ value: -6.5 }, { value: -5 }]), -6.5)
  assert.equal(snapGoldstein(0, []), null)
  // every event type behind the snapped value changes with the marker
  const left = goldsteinContext(snapGoldstein(goldFromFraction(0.1), options), '141').same.map(e => e.name)
  const right = goldsteinContext(snapGoldstein(goldFromFraction(0.9), options), '141').same.map(e => e.name)
  assert.ok(left.length && right.length && !left.some(n => right.includes(n)))
})

test('the keyboard steps through the real values and stops at the ends', () => {
  const opts = [{ value: -10 }, { value: -6.5 }, { value: 0 }, { value: 4 }, { value: 10 }]
  assert.equal(stepGoldstein(opts, -6.5, 1), 0); assert.equal(stepGoldstein(opts, -6.5, -1), -10)
  assert.equal(stepGoldstein(opts, -10, -1), -10); assert.equal(stepGoldstein(opts, 10, 1), 10)
  assert.equal(stepGoldstein(opts, 'x', 1), 0)                      // no value yet: start at the middle
  assert.equal(stepGoldstein(opts, -6.4999, 1), 0)                  // float noise on the recorded value
  assert.equal(stepGoldstein(opts, 1.2, 1), 4); assert.equal(stepGoldstein(opts, 1.2, -1), 0)   // between two values
  assert.equal(stepGoldstein(opts, 3, 'first'), -10); assert.equal(stepGoldstein(opts, 3, 'last'), 10)
  assert.equal(stepGoldstein([], 0, 1), null)
})
