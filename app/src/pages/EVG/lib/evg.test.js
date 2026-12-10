import test from 'node:test'
import assert from 'node:assert/strict'
import { buildQuery, filtersToParams, isNewSince, laneShares, tierOfLevel, stalledBanner, locationCaption, hoursSince, activityTrend, countryName, withEnglish, casualtyBadges, casualtyLine, deathWord, pastLabel, selectionLabel, phaseText, cohesion, trimDaily, dailySummary, ganttRows, growthSeries, dayOf, trackState, sparkPoints, changedSince, delayText, cumulativeSeries, periodSeries, trendAdjustedSeries, trendAdjustedStory, TREND_MAX_POINTS, TRACK_STATES, autoBucket, bucketNote, bucketStart, nextBucketStart, rollup, bucketRows, WINDOWS, lifeText, TRACK_SORTS, runNewsTime, runDataTime, passageInCodes, highlightPassages, toggleBand, ALL_BANDS, sevText, sevDelta, sevScale, highlightSegments, paragraphRanges, translationHits, rollingSub, rollingMeta } from './evg.js'

test('buildQuery drops empties, joins arrays, flags booleans', () => {
  assert.equal(buildQuery({ hours: 24, domain: ['D01', 'D02'], q: '', x: undefined, hide: true, off: false }), '?hours=24&domain=D01%2CD02&hide=1')
  assert.equal(buildQuery({}), '')
})

test('filtersToParams sends no lane filter when all lanes are on', () => {
  const p = filtersToParams({ hours: 72, lanes: ['gdelt', 'trusted', 'satp'], domains: [], minLevel: 0 })
  assert.deepEqual(p.lane, [])
  assert.equal(p.min_level, undefined)
  const q = filtersToParams({ hours: 24, lanes: ['satp'], taxa: ['D01', 'D02.T04'], minLevel: 3, pointsOnly: true })
  assert.deepEqual(q.taxa, ['D01', 'D02.T04'])
  assert.deepEqual(q.lane, ['satp'])
  assert.equal(q.min_level, 3)
  assert.equal(q.approx, '0')
})

test('isNewSince compares timestamps and tolerates missing values', () => {
  assert.equal(isNewSince('2026-11-24T10:00:00Z', '2026-11-24T09:00:00Z'), true)
  assert.equal(isNewSince('2026-11-24T08:00:00Z', '2026-11-24T09:00:00Z'), false)
  assert.equal(isNewSince(null, '2026-11-24T09:00:00Z'), false)
  assert.equal(isNewSince('2026-11-24T10:00:00Z', null), false)
})

test('laneShares sorts and normalises', () => {
  const s = laneShares({ trusted: 1, gdelt: 3, satp: 0 })
  assert.deepEqual(s.map(x => x.lane), ['gdelt', 'trusted'])
  assert.equal(s[0].share, 0.75)
  assert.deepEqual(laneShares(null), [])
})

test('tierOfLevel follows the severity tiers', () => {
  assert.equal(tierOfLevel('5'), 'red')
  assert.equal(tierOfLevel(3), 'yellow')
  assert.equal(tierOfLevel('1'), 'green')
  assert.equal(tierOfLevel(null), 'none')
})

test('stalledBanner only when ingestion has stopped', () => {
  assert.equal(stalledBanner({ ingestion_stalled: false }), null)
  assert.match(stalledBanner({ ingestion_stalled: true, newest_ingested: { gdelt: '2026-11-24T18:10:00+00:00' } }, v => `[${v}] IST`), /since \[2026-11-24T18:10:00\+00:00\] IST\./)
  assert.match(stalledBanner({ ingestion_stalled: true, newest_ingested: { gdelt: '2026-11-24T18:10:00' } }), /2026-11-24 18:10 UTC/)
  assert.match(stalledBanner({ ingestion_stalled: true }), /No new articles/)
})

test('locationCaption marks approximate positions', () => {
  assert.match(locationCaption({ loc_level: 'country', loc_name: 'Taiwan' }), /approximate/)
  assert.doesNotMatch(locationCaption({ loc_level: 'point', loc_name: 'Srinagar' }), /approximate/)
  assert.match(locationCaption({ loc_level: 'none' }), /No location/)
})

test('hoursSince', () => {
  assert.equal(hoursSince('2026-11-24T10:00:00Z', Date.parse('2026-11-24T12:00:00Z')), 2)
  assert.equal(hoursSince('nope'), null)
})

import { labelOnly, polyBox, selectionParams, wrapPoly, cellFillOpacity, placePopup, tierBreakdown } from './evg.js'

test('count labels only at levels 3..8', () => {
  assert.equal(labelOnly(2), false); assert.equal(labelOnly(3), true); assert.equal(labelOnly(8), true); assert.equal(labelOnly(9), false)
})

test('cell selection sends ctoken/clevel and the exact box, never cell/level', () => {
  const sel = { kind: 'cell', level: 6, cell: { token: '3754', poly: [[22.6, 90], [22.0, 92.4], [24.0, 92.5], [24.1, 90.1]] } }
  const p = selectionParams(sel)
  assert.equal(p.ctoken, '3754'); assert.equal(p.clevel, 6)
  assert.deepEqual([p.cn, p.cs, p.ce, p.cw], [24.1, 22.0, 92.5, 90])
  assert.equal('cell' in p, false); assert.equal('level' in p, false)
  assert.deepEqual(selectionParams({ kind: 'location', point: { lat: 1, lon: 2 } }), { lat: 1, lon: 2 })
  assert.deepEqual(selectionParams(null), {})
  assert.deepEqual(polyBox([[1, 2], [3, 4]]), { n: 3, s: 1, e: 4, w: 2 })
})

test('antimeridian polygon is lifted onto one copy', () => {
  const out = wrapPoly([[10, 179], [10, -179], [11, -179], [11, 179]])
  assert.deepEqual(out.map(p => p[1]), [179, 181, 181, 179])
  assert.deepEqual(wrapPoly([[0, 10], [0, 11]]), [[0, 10], [0, 11]])
})

test('cell opacity grows with count and critical share, capped at 1', () => {
  assert.ok(cellFillOpacity({ n: 50, critical_count: 25 }) > cellFillOpacity({ n: 1, critical_count: 0 }))
  assert.ok(cellFillOpacity({ n: 1e9, critical_count: 1e9 }) <= 1)
})

test('popup stays inside the map box and flips near the edges', () => {
  const box = { w: 800, h: 600 }, size = { w: 300, h: 200 }
  assert.deepEqual(placePopup({ x: 100, y: 100 }, size, box), { x: 112, y: 112 })
  const r = placePopup({ x: 790, y: 590 }, size, box)
  assert.ok(r.x + size.w <= 796 && r.y + size.h <= 596 && r.x >= 4 && r.y >= 4)
})

test('tier breakdown text', () => {
  assert.equal(tierBreakdown({ n: 1, critical_count: 0, elevated_count: 0 }), '1 event')
  assert.equal(tierBreakdown({ n: 11, critical_count: 2, elevated_count: 3 }), '2 critical · 3 elevated · 11 events')
})

import { actorName, actorsLine } from './evg.js'

test('actor ids become readable names', () => {
  assert.equal(actorName({ id: 'ent:meikles_limited' }), 'Meikles Limited')
  assert.equal(actorName({ id: 'country:ZA' }), 'South Africa')
  assert.equal(actorsLine({ initiators: [{ id: 'ent:dirco' }, { id: 'country:ZA' }], targets: [{ id: 'ent:icj' }] }), 'Dirco, South Africa → Icj')
  assert.equal(actorsLine({ initiators: [], targets: [] }), '')
})

import { DOMAIN_NAMES, domainLabel, domainName } from './evg.js'

test('domain codes carry their taxonomy names', () => {
  assert.equal(Object.keys(DOMAIN_NAMES).length, 10)
  assert.equal(domainLabel('D09'), 'D09 · Terrorism, Insurgency & Internal Security')
  assert.equal(domainName('D02'), 'Political, Diplomatic & Governance')
  assert.equal(domainLabel('D99'), 'D99'); assert.equal(domainLabel(null), '')
})

import { SEVERITY_FACTORS, factorInfo } from './severityFactors.js'

test('every severity factor stored by the pipeline has a description', () => {
  const stored = ['access_constraints', 'action_value', 'actor_salience', 'area', 'attack_type', 'baseline_novelty', 'casualties', 'chokepoint', 'civilian_targeting', 'clash_ladder',
    'commodity_criticality', 'contested_proximity', 'contract_value', 'critical_sector', 'cross_border', 'crowd_size', 'deaths', 'disruption_duration', 'duration', 'force_size',
    'functional_impact', 'gti_index', 'hazard_type', 'incident_type', 'intensity', 'ipc_phase', 'location_sensitivity', 'major_group', 'militarisation', 'n_states', 'navy_vs_coast_guard',
    'novelty', 'pop_affected', 'ransomware', 'rupture', 'sanction_breadth', 'scale_records', 'shipping_disruption', 'state_attribution', 'state_vs_state', 'strategic_weight',
    'target_criticality', 'target_type', 'tariff', 'treaty_suspension', 'type_ladder', 'usd_abs', 'usd_vs_gdp', 'vessel_type', 'weapon_class']
  for (const k of stored) { assert.ok(SEVERITY_FACTORS[k]?.why && SEVERITY_FACTORS[k]?.scale, k) }
  assert.equal(Object.keys(SEVERITY_FACTORS).length, stored.length)
  assert.match(factorInfo('nope').why, /No description/)
})

const hours = (ns) => ns.map((n, i) => ({ t: `2026-11-24T${String(i % 24).padStart(2, '0')}:00:00+00:00`, n }))

test('activityTrend (3-hour window): rising and still speeding up', () => {
  const r = activityTrend(hours([2, 2, 2, 2, 2, 2, 3, 5, 9, 14, 20, 8]), 3)        // the last (partial) hour is ignored
  assert.equal(r.partial, true)
  assert.equal(r.status.key, 'hot_faster')
  assert.ok(r.trend > 0 && r.accel > 0)
  assert.equal(r.trendSeries.length, 12)
  assert.equal(r.trendSeries[11], null)
})

test('activityTrend (3-hour window): rising but easing, cooling and steady', () => {
  assert.equal(activityTrend(hours([1, 1, 1, 1, 1, 1, 6, 12, 16, 18, 19, 20, 20]), 3).status.key, 'hot_easing')
  assert.equal(activityTrend(hours([20, 20, 20, 20, 20, 20, 14, 8, 5, 4, 3, 3, 3]), 3).status.key, 'cool_easing')
  assert.equal(activityTrend(hours([20, 20, 20, 20, 16, 12, 8, 4, 2, 1, 1, 1, 1]), 3).status.tone, 'cool')
  const flat = activityTrend(hours([4, 5, 4, 5, 4, 5, 4, 5, 4, 5, 4, 5, 4]), 3)
  assert.equal(flat.status.key, 'steady')
  assert.match(flat.status.sentence, /about the same as/)
})

test('activityTrend (3-hour window): too few hours', () => {
  const r = activityTrend(hours([1, 2, 3, 4]), 3)
  assert.equal(r.status.key, 'none')
  assert.equal(r.trend, null)
  assert.equal(activityTrend([]).status.key, 'none')
})

test('activityTrend: hourly buckets by default, every figure sits at the hour it describes', () => {
  // the real series of one map cell: 1 item at 11:00, 2 at 14:00, 1 at 15:00, then nothing (the last hour is still filling and is left out)
  const r = activityTrend(hours([1, 0, 0, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0]))
  assert.equal(r.k, 1)
  assert.equal(r.partial, true)
  assert.deepEqual(r.smooth.slice(0, 5), [1, 0, 0, 2, 1])                       // no smoothing: the line is the bars
  assert.deepEqual(r.trendSeries.slice(0, 8), [null, -1, 0, 2, -1, -1, 0, 0])   // velocity = this hour minus the hour before
  assert.deepEqual(r.accelSeries.slice(0, 8), [null, null, 1, 2, -3, 0, 1, 0])  // acceleration = velocity minus the velocity before
  assert.equal(r.trendSeries.length, 14)
  assert.equal(r.trendSeries[13], null)
  // the burst hour (index 3) is the hour velocity jumps: no lag
  assert.equal(r.trendSeries.indexOf(Math.max(...r.trendSeries.filter(v => v != null))), 3)
})

test('activityTrend: hourly wording and the minimum history', () => {
  const r = activityTrend(hours([0, 0, 2, 5, 1]))
  assert.match(r.status.sentence, /last full hour/)
  assert.match(r.status.sentence, /the hour before/)
  assert.doesNotMatch(r.status.sentence, /3 hours/)
  const few = activityTrend(hours([1]))
  assert.equal(few.status.key, 'none')
  assert.match(few.status.sentence, /At least 3 hours/)
})

test('casualty badges: deaths for humanitarian events, killed otherwise, injuries get their own badge', () => {
  assert.deepEqual(casualtyBadges({ primary_domain: 'D08', killed: 1352 }).map(b => b.text), ['1,352 deaths'])
  assert.deepEqual(casualtyBadges({ primary_domain: 'D01', killed: 3, injured: 30 }).map(b => b.text), ['3 killed', '30 injured'])
  assert.deepEqual(casualtyBadges({ primary_domain: 'D01', killed: null, injured: 30 }).map(b => b.text), ['30 injured'])   // injured only: no "killed" badge
  assert.deepEqual(casualtyBadges({ primary_domain: 'D01' }), [])
  assert.equal(casualtyLine({ primary_domain: 'D08', killed: 1352 }), 'deaths 1,352 · injured –')
  assert.equal(casualtyLine({ primary_domain: 'D01', killed: null, injured: 30 }), 'killed – · injured 30')
  assert.equal(casualtyLine({ primary_domain: 'D01' }), 'none stated')
  assert.equal(deathWord('D09'), 'killed')
  // a running total is labelled as one
  assert.deepEqual(casualtyBadges({ primary_domain: 'D08', killed: 1352, killed_total: true }).map(b => b.text), ['1,352 deaths (total)'])
  assert.ok(casualtyBadges({ primary_domain: 'D08', killed: 1352, killed_total: true })[0].title)
  assert.equal(casualtyLine({ primary_domain: 'D08', killed: 1352, killed_total: true }), 'deaths 1,352 (total) · injured –')
  assert.equal(casualtyBadges({ primary_domain: 'D01', killed: 12, killed_total: false })[0].title, undefined)
})

test('past events: labelled with the date they refer to, and the list option is sent only when on', () => {
  assert.equal(pastLabel({ past: true, ref_date: '2026-02-26' }), 'past event · refers to 26/02/2026')
  assert.equal(pastLabel({ past: true }), 'past event')
  assert.equal(pastLabel({ past: false, ref_date: '2026-02-26' }), null)
  const f = { hours: 72, lanes: [], domains: [], minLevel: 0, countries: [] }
  assert.equal(buildQuery(filtersToParams({ ...f, pastMode: 'include' })).includes('past=1'), true)
  assert.equal(buildQuery(filtersToParams({ ...f, pastMode: 'only' })).includes('past=only'), true)
  assert.equal(buildQuery(filtersToParams({ ...f, pastMode: 'hide' })).includes('past'), false)
})

test('actor names drop the id prefix and show countries by name', () => {
  assert.equal(actorName('ent:jensen_huang'), 'Jensen Huang')
  assert.equal(actorName({ id: 'ent:house_ethics_committee' }), 'House Ethics Committee')
  assert.equal(actorName('ent:four_of_the_world_s_biggest_automakers'), "Four of the World's Biggest Automakers")
  assert.equal(actorName('country:IN'), 'India')
  assert.equal(actorName('country:NP'), 'Nepal')
  assert.equal(actorName('পুলিশ'), 'পুলিশ')            // an id without a prefix (another script) is shown as it is
  assert.equal(actorName(null), '')
  assert.equal(countryName('ZZ'.toLowerCase()), 'Unknown Region')
  assert.doesNotMatch(actorName('country:CN'), /^[A-Z]{2}$|:/)
})

test('the actors line never shows plumbing', () => {
  const line = actorsLine({ initiators: [{ id: 'country:CN' }, { id: 'ent:nvidia' }], targets: [{ id: 'ent:jensen_huang' }] })
  assert.equal(line, 'China, Nvidia → Jensen Huang')
})

test('actors in another script carry their English translation', () => {
  assert.equal(actorsLine({ initiators: [{ id: 'পুলিশ' }], targets: [{ id: 'ent:nvidia' }], actors_en: { 'পুলিশ': 'Police' } }), 'পুলিশ (Police) → Nvidia')
  assert.equal(actorsLine({ initiators: [{ id: 'পুলিশ' }], targets: [] }), 'পুলিশ')                    // no translation yet: the original only
  assert.equal(withEnglish('Nvidia', 'nvidia'), 'Nvidia')                                         // identical text is not repeated
})


test('the storylines-only filter is sent only when it is on', () => {
  const f = { hours: 72, lanes: [], domains: [], minLevel: 0, countries: [] }
  assert.equal(buildQuery(filtersToParams({ ...f, storiesOnly: true })).includes('stories=1'), true)
  assert.equal(buildQuery(filtersToParams({ ...f, storiesOnly: false })).includes('stories'), false)
})

test('a storyline selection scopes by its id, and says so', () => {
  const sel = { kind: 'story', story_id: 'ST-1', title: 'Hasina return' }
  assert.deepEqual(selectionParams(sel), { story: 'ST-1' })
  assert.equal(selectionLabel(sel), 'storyline · Hasina return')
  assert.deepEqual(selectionParams(null), {})
})

test('phase and cohesion are explained in words', () => {
  assert.match(phaseText('escalation').note, /well above the earlier/)
  assert.equal(phaseText('escalation').short, 'rising')
  assert.match(phaseText('dormant').note, /5 days/)
  assert.equal(phaseText(null).label, 'no phase yet')
  assert.equal(cohesion(0.2).key, 'loose')
  assert.equal(cohesion(0.4).key, 'medium')
  assert.equal(cohesion(0.62).key, 'tight')
  assert.equal(cohesion(null).key, 'unknown')
})

const DAILY = [
  { day: '2026-11-17', items: 0, insufficient_history: true, burst_state: '0' },
  { day: '2026-11-20', items: 1, velocity: 0.5, acceleration: 0.5, burst_state: '0', insufficient_history: true, severity: 10 },
  { day: '2026-11-23', items: 10, velocity: 4.7, acceleration: 4.3, burst_state: '1', insufficient_history: false, severity: 17 },
  { day: '2026-11-24', items: 43, velocity: 18.8, acceleration: 14.2, burst_state: '2', insufficient_history: false, severity: 12 },
  { day: '2026-11-25', items: 5, velocity: -2, acceleration: -9, burst_state: '0', insufficient_history: false, partial_day: true },
]

test('daily rows start at the storyline first day and carry an IST midnight for the day charts', () => {
  const r = trimDaily(DAILY, '2026-11-20')
  assert.deepEqual(r.map(x => x.day), ['2026-11-20', '2026-11-23', '2026-11-24', '2026-11-25'])
  assert.equal(r[0].t, '2026-11-20T00:00:00+05:30')
  assert.equal(trimDaily(DAILY, null)[0].day, '2026-11-20')            // no first date: the first day with items
  assert.deepEqual(trimDaily(null, null), [])
})

test('daily summary: peak day, latest full day, burst days, and whether burst has history', () => {
  const s = dailySummary(trimDaily(DAILY, '2026-11-20'))
  assert.deepEqual(s.peak, { day: '2026-11-24', items: 43 })
  assert.equal(s.latest.day, '2026-11-24')                              // the partial 25th is not "now"
  assert.equal(s.latest.burst, 2)
  assert.equal(s.latest.velocity, 18.8)
  assert.equal(s.burstDays, 2)
  assert.equal(s.enough, true)
  assert.equal(s.maxSeverity, 17)
  assert.equal(dailySummary([{ day: '2026-11-20', items: 1, insufficient_history: true }]).enough, false)
  assert.deepEqual(dailySummary([]), { peak: null, latest: null, burstDays: 0, enough: false, maxSeverity: null })
})

test('the event timeline places each tracked event as a bar over the storyline span', () => {
  const g = ganttRows([
    { event_id: 'A', first_seen: '2026-11-20T00:00:00Z', last_seen: '2026-11-22T00:00:00Z', tier: 'red', n_articles: 3 },
    { event_id: 'B', first_seen: '2026-11-21T00:00:00Z', last_seen: '2026-11-21T00:00:00Z', tier: 'green', n_items: 1 },
    { event_id: 'C', first_seen: '2026-11-22T00:00:00Z', last_seen: '2026-11-24T00:00:00Z', tier: 'yellow' },
    { event_id: 'D', headline: 'no times' },
  ])
  assert.equal(g.rows.length, 3)                                        // an event with no time is left out
  assert.equal(g.start, '2026-11-20T00:00:00.000Z')
  assert.equal(g.end, '2026-11-24T00:00:00.000Z')
  assert.deepEqual([g.rows[0].x0, g.rows[0].x1], [0, 0.5])
  assert.deepEqual([g.rows[1].x0, g.rows[1].x1], [0.25, 0.25])          // a one-moment event is a point
  assert.deepEqual([g.rows[2].x0, g.rows[2].x1], [0.5, 1])
  assert.equal(g.rows[2].n_articles, 1)
  const t = ganttRows([{ event_id: 'A', first_seen: '2026-11-20T00:00:00Z', last_seen: '2026-11-22T00:00:00Z', event_date: '2026-11-21' }, { event_id: 'B', first_seen: '2026-11-22T00:00:00Z', last_seen: '2026-11-22T00:00:00Z', event_date: '2026-01-05' }])
  assert.ok(t.rows[0].xe > 0 && t.rows[0].xe < 1)                        // the event date is a tick inside the span
  assert.equal(t.rows[1].xe, null)                                       // an old date outside the span is not drawn
  assert.deepEqual(ganttRows([]), { start: null, end: null, rows: [] })
})

test('growth: cumulative articles and events per day', () => {
  const g = growthSeries(trimDaily(DAILY, '2026-11-20').slice(0, 3), [
    { first_seen: '2026-11-20T05:00:00Z' }, { first_seen: '2026-11-23T05:00:00Z' }, { first_seen: '2026-11-23T08:00:00Z' }])
  assert.deepEqual(g.map(r => r.cum_items), [1, 11, 54])
  assert.deepEqual(g.map(r => r.cum_events), [1, 3, 3])
  assert.deepEqual(g.map(r => r.new_events), [1, 2, 0])                          // events that first reported in each day: they add up to the running total
  assert.equal(dayOf('2026-11-23T20:00:00Z', 'Asia/Kolkata'), '2026-11-24')   // 20:00 UTC is already the 24th in IST
})


test('a followed event scopes by its id, and says so', () => {
  const sel = { kind: 'event', event_id: 'EV-1', headline: 'Hasina can only return' }
  assert.deepEqual(selectionParams(sel), { event: 'EV-1' })
  assert.equal(selectionLabel(sel), 'event · Hasina can only return')
})

test('tracking states are explained and cover every state the backend sends', () => {
  for (const st of [...TRACK_STATES, 'single']) assert.ok(trackState(st).note.length > 10, st)
  assert.equal(trackState('growing').label, 'growing')
  assert.equal(trackState('zzz').label, 'zzz')
  assert.equal(trackState(null).label, '–')
})

test('sparkline points: tallest value at the top, one point per value', () => {
  assert.equal(sparkPoints([]), '')
  assert.equal(sparkPoints(null), '')
  const pts = sparkPoints([0, 2, 1, 4], 84, 20, 2).split(' ')
  assert.equal(pts.length, 4)
  assert.equal(pts[0].split(',')[0], '2.0')                        // starts at the left padding
  assert.equal(pts[3].split(',')[0], '82.0')                       // ends at the right padding
  assert.equal(pts[3].split(',')[1], '2.0')                        // the maximum sits at the top padding
  assert.equal(pts[0].split(',')[1], '18.0')                       // zero sits at the bottom
  assert.equal(sparkPoints([3], 84, 20).split(',')[0], '42.0')     // a single value is centred
})

test('"new since you looked" counts only growth, and says nothing before the first look', () => {
  assert.equal(changedSince({ n_articles: 7 }, { n_articles: 4 }), 3)
  assert.equal(changedSince({ n_articles: 4 }, { n_articles: 4 }), 0)
  assert.equal(changedSince({ n_articles: 3 }, { n_articles: 4 }), 0)       // never negative
  assert.equal(changedSince({ n_articles: 7 }, undefined), null)
  assert.equal(changedSince({ n_articles: 7 }, {}), null)
})

test('delay after the first report reads naturally', () => {
  assert.equal(delayText(0), 'same time')
  assert.equal(delayText(45), 'same time')
  assert.equal(delayText(600), '+10 min')
  assert.equal(delayText(7800), '+2 h 10 min')
  assert.equal(delayText(7200), '+2 h')
  assert.equal(delayText(3 * 86400), '+3 days')
  assert.equal(delayText(null), '')
})

test('cumulative articles and outlets per hour', () => {
  const buckets = [{ t: '2026-11-24T05:00:00Z', articles: 1 }, { t: '2026-11-24T06:00:00Z', articles: 0 }, { t: '2026-11-24T07:00:00Z', articles: 2 }]
  const outlets = [{ first_at: '2026-11-24T05:20:00Z' }, { first_at: '2026-11-24T07:30:00Z' }, { first_at: null }]
  const c = cumulativeSeries(buckets, outlets)
  assert.deepEqual(c.map(r => r.cum_articles), [1, 1, 3])
  assert.deepEqual(c.map(r => r.cum_outlets), [1, 1, 2])          // the second outlet joins in the 07:00 hour
  assert.deepEqual(cumulativeSeries([], []), [])
})


test('the bucket follows the life span', () => {
  assert.equal(autoBucket(0.2), 'hour')
  assert.equal(autoBucket(2), 'hour')
  assert.equal(autoBucket(3), 'day')
  assert.equal(autoBucket(45), 'day')
  assert.equal(autoBucket(46), 'week')
  assert.equal(autoBucket(200), 'week')
  assert.equal(autoBucket(201), 'month')
  assert.equal(autoBucket(null), 'hour')
  assert.deepEqual(WINDOWS.map(w => w.label).slice(-2), ['30 d', '90 d'])
})

test('a thin view says why', () => {
  assert.match(bucketNote('week', 3), /two weeks.*3 days/)
  assert.match(bucketNote('month', 20), /two months/)
  assert.match(bucketNote('week', 0.4), /under a day/)
  assert.match(bucketNote('day', 0.5), /single bar/)
  assert.equal(bucketNote('week', 30), null)
  assert.equal(bucketNote('hour', 0.1), null)
})

test('week and month starts follow the Monday and the first of the month, across years', () => {
  assert.equal(bucketStart('2026-11-25', 'week'), '2026-11-23')          // a Wednesday -> its Monday
  assert.equal(bucketStart('2026-11-23', 'week'), '2026-11-23')
  assert.equal(bucketStart('2026-11-29', 'week'), '2026-11-23')          // Sunday belongs to the week that began on Monday
  assert.equal(bucketStart('2026-01-01', 'week'), '2025-12-29')          // across the year
  assert.equal(bucketStart('2026-11-25', 'month'), '2026-11-01')
  assert.equal(nextBucketStart('2026-11-23', 'week'), '2026-11-30')
  assert.equal(nextBucketStart('2026-12-01', 'month'), '2027-01-01')
  assert.equal(nextBucketStart('2026-11-30', 'day'), '2026-12-01')
})

const D2 = [
  { day: '2026-11-17', items: 2, unique_sources: 2, severity: 10, burst_state: '0', insufficient_history: true },
  { day: '2026-11-18', items: 3, unique_sources: 3, severity: 20, burst_state: '1', insufficient_history: true },
  { day: '2026-11-25', items: 10, unique_sources: 6, severity: 15, burst_state: '2', insufficient_history: false, partial_day: true },
]

test('daily rows roll up into weeks: sums, maxima, every week present, velocity from the totals', () => {
  const w = rollup(D2, 'week')
  assert.deepEqual(w.map(r => r.day), ['2026-11-16', '2026-11-23'])
  assert.equal(w[0].items, 5)                                             // 2 + 3 in the week of the 16th
  assert.equal(w[0].unique_sources, 3)
  assert.equal(w[0].severity, 20)
  assert.equal(w[0].burst, 1)
  assert.equal(w[1].items, 10)
  assert.equal(w[1].partial_day, true)
  assert.equal(w[1].velocity, 5)                                          // 10 - 5
  assert.equal(w[0].velocity, null)
  assert.equal(w[0].t, '2026-11-16T00:00:00+05:30')
})

test('an empty week in between is present with zero, and acceleration needs three buckets', () => {
  const rows = [{ day: '2026-11-02', items: 4, burst_state: '0' }, { day: '2026-11-16', items: 6, burst_state: '0' }, { day: '2026-11-23', items: 1, burst_state: '0' }]
  const w = rollup(rows, 'week')
  assert.deepEqual(w.map(r => r.items), [4, 0, 6, 1])                     // the week of the 9th has no article
  assert.deepEqual(w.map(r => r.velocity), [null, -4, 6, -5])
  assert.deepEqual(w.map(r => r.acceleration), [null, null, 10, -11])
  const m = rollup([{ day: '2026-09-30', items: 1 }, { day: '2026-11-03', items: 2 }], 'month')
  assert.deepEqual(m.map(r => [r.day, r.items]), [['2026-09-01', 1], ['2026-10-01', 0], ['2026-11-01', 2]])
  assert.deepEqual(rollup(D2, 'day'), D2)                                  // days come back unchanged
  assert.deepEqual(rollup([], 'week'), [])
})

test('series buckets become chart rows: articles per bucket, burst from the z-score', () => {
  const r = bucketRows([{ t: '2026-11-24T00:00:00+05:30', n: 9, articles: 7, burst_z: 2.4, vel: 3, acc: -1 }, { t: '2026-11-25T00:00:00+05:30', n: 0, articles: 0, burst_z: 0.1, vel: -7, acc: -10 }])
  assert.deepEqual(r.map(x => x.items), [7, 0])
  assert.deepEqual(r.map(x => x.burst), [1, 0])
  assert.equal(r[0].velocity, 3)
  assert.equal(r[1].acceleration, -10)
  assert.equal(r[0].unique_sources, null)
  assert.deepEqual(bucketRows(null), [])
})

test('cumulative totals follow the bucket size: an outlet joins in the day it first reports', () => {
  const buckets = [{ t: '2026-11-24T00:00:00+05:30', articles: 2 }, { t: '2026-11-25T00:00:00+05:30', articles: 1 }]
  const outlets = [{ first_at: '2026-11-24T09:00:00+05:30' }, { first_at: '2026-11-25T10:00:00+05:30' }]
  assert.deepEqual(cumulativeSeries(buckets, outlets, 24).map(r => r.cum_outlets), [1, 2])
  assert.deepEqual(cumulativeSeries(buckets, outlets, 1).map(r => r.cum_outlets), [0, 1])    // with hourly buckets the same dates would not fit
})


test('how long an event has been running reads naturally', () => {
  assert.equal(lifeText(0.1), '2 h')
  assert.equal(lifeText(0), '1 h')
  assert.equal(lifeText(3), '3 days')
  assert.equal(lifeText(12.5), '12.5 days')
  assert.equal(lifeText(21), '3 weeks')
  assert.equal(lifeText(90), '3 months')
  assert.ok(TRACK_SORTS.some(([k]) => k === 'longest'))
})

test('the Tracking board scopes the map to the events it lists', () => {
  const sel = { kind: 'tracked', ids: ['EV-1', 'EV-2'] }
  assert.deepEqual(selectionParams(sel), { tracked: 1, ids: 'EV-1,EV-2' })
  assert.equal(selectionLabel(sel), 'tracking board · 2 events')
  assert.equal(selectionLabel({ kind: 'tracked', ids: ['EV-1'] }), 'tracking board · 1 event')
})


test('a From-To date range is sent as date_from / date_to and replaces the window hours', () => {
  const f = { hours: 72, lanes: ['gdelt', 'trusted', 'satp'], domains: [], minLevel: 0 }
  const p = filtersToParams({ ...f, dateFrom: '2026-11-02', dateTo: '2026-11-05' })
  assert.equal(p.date_from, '2026-11-02'); assert.equal(p.date_to, '2026-11-05'); assert.equal(p.hours, undefined)
  const q = buildQuery(filtersToParams({ ...f, dateFrom: '', dateTo: '' }))
  assert.equal(q.includes('date_'), false); assert.equal(q.includes('hours=72'), true)
  assert.equal(filtersToParams({ ...f, dateTo: '2026-11-05' }).date_to, '2026-11-05')
})

test('a run is timed by its news, not by when the worker processed it', () => {
  // a backfill: run 25 processed on 27 Nov, but its articles were published on 30 Oct
  const t = { ts: '2026-11-27T06:28:00Z', data_to: '2026-10-30T19:00:00Z', news_from: '2026-10-30T14:10:00Z', news_to: '2026-10-30T17:45:00Z' }
  const w = runNewsTime(t)
  assert.equal(w.from, '2026-10-30T14:10:00Z')
  assert.equal(w.to, '2026-10-30T17:45:00Z')
  assert.equal(w.processed, t.ts)                                  // shown separately as "processed ..."
  assert.equal(runDataTime(t), '2026-10-30T19:00:00Z')             // charts draw the run at the end of the data it read
  // a live run: the news and the run are minutes apart, so no second "processed" time
  const live = { ts: '2026-11-25T05:20:00Z', data_to: '2026-11-25T05:00:00Z', news_from: '2026-11-25T04:31:00Z', news_to: '2026-11-25T04:50:00Z' }
  assert.equal(runNewsTime(live).processed, null)
  // a run that added no articles falls back to the end of its data, then to its own time
  assert.equal(runNewsTime({ ts: '2026-11-27T06:28:00Z', data_to: '2026-10-30T19:00:00Z' }).to, '2026-10-30T19:00:00Z')
  assert.equal(runNewsTime({ ts: '2026-11-27T06:28:00Z' }).to, '2026-11-27T06:28:00Z')
  assert.equal(runDataTime({ ts: '2026-11-27T06:28:00Z' }), '2026-11-27T06:28:00Z')
})


test('a passage falls under a ticked domain, topic or category code', () => {
  const p = { domain: 'D04', topic_id: 'D04.T05', category_id: 'D04.T05.C01' }
  assert.ok(passageInCodes(p, ['D04']) && passageInCodes(p, ['D04.T05']) && passageInCodes(p, ['D04.T05.C01']))
  assert.ok(!passageInCodes(p, ['D04.T0']) && !passageInCodes(p, ['D02']) && !passageInCodes(p, []) && !passageInCodes(null, ['D04']))
})

test('the text is cut along the located passages and only the matching ones are marked', () => {
  const text = 'Intro. Tanker hit near Hormuz. Then politics. End.'
  const ps = [{ start: 7, end: 30, domain: 'D04' }, { start: 31, end: 45, domain: 'D02' }]
  const segs = highlightSegments(text, ps, p => p.domain === 'D04')
  assert.deepEqual(segs.map(s => [s.text, s.hit]), [['Intro. ', false], ['Tanker hit near Hormuz.', true], [' ', false], ['Then politics.', false], [' End.', false]])
  assert.equal(segs.map(s => s.text).join(''), text)                      // nothing is lost or repeated
  assert.deepEqual(highlightSegments(text, [{ start: 0, end: 20 }, { start: 10, end: 30 }], () => true).map(s => s.text).join(''), text.slice(0, 30) + text.slice(30))
  assert.deepEqual(highlightSegments('abc', [], () => true), [{ text: 'abc', passage: null, hit: false }])
})

test('translation paragraphs are matched to the original only when the counts agree', () => {
  const orig = 'one\n\ntwo\n\nthree'
  assert.deepEqual(paragraphRanges(orig), [[0, 3], [5, 8], [10, 15]])
  const ps = [{ start: 5, end: 8, domain: 'D04' }]
  const r = translationHits(orig, 'uno\n\ndos\n\ntres', ps, p => p.domain === 'D04')
  assert.deepEqual([...r.hit], [1])
  assert.equal(translationHits(orig, 'uno\n\ndos', ps, () => true), null)
  assert.equal(translationHits(orig, '', ps, () => true), null)
})

test('highlightPassages: the event\'s own passages of its domain; the same domain as a fallback; D00 never', () => {
  const ps = [{ event_id: 'E1', domain: 'D05', start: 0, end: 5 }, { event_id: 'E2', domain: 'D05', start: 6, end: 9 }, { event_id: 'E1', domain: 'D00', start: 10, end: 12 }, { event_id: 'E3', domain: 'D02', start: 13, end: 20 }]
  const own = highlightPassages(ps, 'E1', 'D05')
  assert.deepEqual(own.hits.map(p => p.event_id), ['E1'])                              // tied to this event
  assert.equal(own.passages.length, 3)                                                 // the D00 passage is not drawn at all
  const fallback = highlightPassages(ps, 'E9', 'D05')                                  // no passage of this event: the passages of the same domain
  assert.deepEqual(fallback.hits.map(p => p.event_id), ['E1', 'E2'])
  assert.deepEqual(highlightPassages(ps, 'E1', 'D00').hits, [])                        // an event in D00 highlights nothing
  assert.deepEqual(highlightPassages(ps, 'E1', null).hits, [])
  assert.deepEqual(highlightPassages(null, 'E1', 'D05'), { passages: [], hits: [] })
})

test('severity ticks: each tick is added or removed on its own; none ticked is allowed', () => {
  assert.deepEqual(toggleBand(ALL_BANDS, 'red'), ['green', 'yellow'])          // untick one of three
  assert.deepEqual(toggleBand(['red'], 'yellow'), ['yellow', 'red'])           // kept in Normal, Elevated, Critical order
  assert.deepEqual(toggleBand(['yellow', 'red'], 'red'), ['yellow'])
  assert.deepEqual(toggleBand(['yellow'], 'yellow'), [])                        // the last one off: none ticked, nothing shown
  assert.deepEqual(toggleBand([], 'green'), ['green'])
  assert.deepEqual(toggleBand(undefined, 'green'), ['green'])
})

test('filtersToParams sends exactly the chosen severities, and nothing when all three (or none) are chosen', () => {
  const base = { hours: 72, lanes: ['gdelt', 'trusted', 'satp'], taxa: [], countries: [] }
  assert.deepEqual(filtersToParams({ ...base, bands: ['red'] }).bands, ['red'])
  assert.deepEqual(filtersToParams({ ...base, bands: ['yellow', 'red'] }).bands, ['yellow', 'red'])
  assert.equal(filtersToParams({ ...base, bands: ALL_BANDS }).bands, undefined)
  assert.equal(filtersToParams(base).bands, undefined)
  assert.equal(filtersToParams(base).min_level, undefined)
})

test('nothing ticked shows nothing: no severity -> a level no event has; no source lane -> a lane no event has', () => {
  const base = { hours: 72, lanes: ['gdelt', 'trusted', 'satp'], taxa: [], countries: [] }
  const none = filtersToParams({ ...base, bands: [] })
  assert.equal(none.bands, undefined)
  assert.equal(none.min_level, 99)
  assert.deepEqual(filtersToParams({ ...base, lanes: [] }).lane, ['none'])
  assert.deepEqual(filtersToParams({ ...base, lanes: ['satp'] }).lane, ['satp'])
  assert.deepEqual(filtersToParams({ ...base }).lane, [])                      // all three ticked: no lane filter
})

test('severity is shown on a 0-1.0 scale (the 0-100 score divided by 100, two decimals)', () => {
  assert.equal(sevText(46.91), '0.47'); assert.equal(sevText(75.9), '0.76'); assert.equal(sevText(1), '0.01'); assert.equal(sevText(0), '0.00'); assert.equal(sevText(100), '1.00')
  assert.equal(sevText(null), '–'); assert.equal(sevText(undefined), '–'); assert.equal(sevText('x'), '–')
  assert.equal(sevScale(30.5), 0.305)
  assert.equal(sevDelta(17), '+0.17'); assert.equal(sevDelta(-5), '−0.05'); assert.equal(sevDelta(0), '0.00'); assert.equal(sevDelta(null), '–')
})

test('storyline timeline rows carry the event\'s source link (and none when the event has no article link)', () => {
  const g = ganttRows([{ event_id: 'a', headline: 'h', first_seen: '2026-11-05T00:00:00Z', last_seen: '2026-11-06T00:00:00Z', url: 'https://example.com/x' }, { event_id: 'b', headline: 'h2', first_seen: '2026-11-05T12:00:00Z' }])
  assert.deepEqual(g.rows.map(r => r.url), ['https://example.com/x', null])
})

test('storyline timeline rows carry the article id, so the article content opens in the app next to the source link', () => {
  const g = ganttRows([{ event_id: 'a', headline: 'h', first_seen: '2026-11-05T00:00:00Z', url: 'https://example.com/x', article_id: 'art-1' }, { event_id: 'b', headline: 'h2', first_seen: '2026-11-05T12:00:00Z' }])
  assert.deepEqual(g.rows.map(r => r.article_id), ['art-1', null])
})

test('rolling severity: the tracking sort says 3-day, the tile sub-line and the row meta only speak of 2+ news days', () => {
  assert.deepEqual(TRACK_SORTS.find(([k]) => k === 'severity'), ['severity', 'severity rising (3-day)'])
  assert.equal(rollingSub({ sev_rolling: null }), 'no scored news day yet')
  assert.equal(rollingSub({ sev_rolling: 30, sev_rolling_days: 1 }), 'one news day: the score itself')
  assert.equal(rollingSub({ sev_rolling: 40, sev_rolling_days: 3, sev_rolling_delta: 15 }), '3 news days · +0.15 vs the day before')
  assert.equal(rollingMeta({ sev_rolling: 30, sev_rolling_days: 1 }), '')
  assert.equal(rollingMeta({ sev_rolling: null, sev_rolling_days: 0 }), '')
  assert.equal(rollingMeta({ sev_rolling: 36, sev_rolling_days: 2, sev_rolling_delta: -5 }), 'rolling 0.36 (−0.05)')
  assert.equal(rollingMeta({ sev_rolling: 36, sev_rolling_days: 2, sev_rolling_delta: 0 }), 'rolling 0.36')
})

test('per-period articles and outlets are counts of each bucket on its own, not running totals', () => {
  const buckets = [{ t: '2026-11-24T00:00:00+05:30' }, { t: '2026-11-25T00:00:00+05:30' }, { t: '2026-11-26T00:00:00+05:30' }]
  const items = [
    { article_id: 'a1', url: 'https://www.dawn.com/x', event_time: '2026-11-24T09:00:00+05:30' },
    { article_id: 'a2', url: 'https://dawn.com/y', event_time: '2026-11-24T10:00:00+05:30' },
    { article_id: 'a3', url: 'https://thehindu.com/z', event_time: '2026-11-24T11:00:00+05:30' },
    { article_id: 'a3', url: 'https://thehindu.com/z', event_time: '2026-11-24T11:30:00+05:30' },     // the same article twice (two items) counts once
    { article_id: 'a4', url: 'https://dawn.com/w', event_time: '2026-11-26T01:00:00+05:30' },
    { article_id: 'a5', url: 'https://dawn.com/v', event_time: null },                                    // untimed: in no bucket
  ]
  const p = periodSeries(buckets, items, 24)
  assert.deepEqual(p.map(r => r.articles), [3, 0, 1])
  assert.deepEqual(p.map(r => r.outlets), [2, 0, 1])           // dawn.com (with and without www) and thehindu.com; a quiet day is 0, not the total so far
  assert.deepEqual(periodSeries([], items), [])
})

test('trend-adjusted severity: a growing event rises, a cooling one falls, a thin one is unchanged, and the move is capped', () => {
  const ot = (n) => Array.from({ length: n }, (_, i) => ({ first_at: `2026-11-08T0${i + 1}:00:00+05:30` }))
  const growing = trendAdjustedSeries(
    [{ day: '2026-11-08', sev: 28, at: 'a', rolling: 28 }, { day: '2026-11-09', sev: 30, at: 'b', rolling: 29 }, { day: '2026-11-10', sev: 61, at: 'c', rolling: 39.7 }],
    [{ day: '2026-11-08', articles: 1, outlets: 1 }, { day: '2026-11-09', articles: 2, outlets: 2 }, { day: '2026-11-10', articles: 6, outlets: 4 }], ot(4))
  assert.equal(growing[0].adjusted, 28)                      // one news day: no adjustment
  assert.ok(growing[2].adjusted > 61 && growing[2].adjusted - 61 <= TREND_MAX_POINTS)
  const cooling = trendAdjustedSeries(
    [{ day: '2026-11-08', sev: 55, at: 'a', rolling: 55 }, { day: '2026-11-09', sev: 50, at: 'b', rolling: 52.5 }, { day: '2026-11-12', sev: 40, at: 'c', rolling: 48.3 }],
    [{ day: '2026-11-08', articles: 8, outlets: 5 }, { day: '2026-11-09', articles: 7, outlets: 5 }, { day: '2026-11-12', articles: 1, outlets: 1 }], ot(6))
  assert.ok(cooling[2].adjusted < 40 && 40 - cooling[2].adjusted <= TREND_MAX_POINTS)
  const thin = trendAdjustedSeries([{ day: '2026-11-08', sev: 30, at: 'a', rolling: 30 }, { day: '2026-11-09', sev: 60, at: 'b', rolling: 45 }],
    [{ day: '2026-11-08', articles: 1, outlets: 1 }, { day: '2026-11-09', articles: 1, outlets: 1 }], ot(1))
  assert.deepEqual(thin.map(r => r.adjusted), [30, 60])      // 2 articles / 1 outlet: weight 0
  assert.deepEqual(trendAdjustedSeries([], [], []), [])
  const hi = trendAdjustedSeries([{ day: '2026-11-08', sev: 99, at: 'a', rolling: 99 }, { day: '2026-11-09', sev: 99, at: 'b', rolling: 99 }, { day: '2026-11-10', sev: 99, at: 'c', rolling: 60 }],
    [{ day: '2026-11-08', articles: 5, outlets: 3 }, { day: '2026-11-09', articles: 6, outlets: 3 }, { day: '2026-11-10', articles: 30, outlets: 9 }], ot(9))
  assert.ok(hi.every(r => r.adjusted <= 100 && r.adjusted >= 0))
})

test('storyline trend-adjusted severity: completed days only, rolling mean over the last 3 scored days, thin days unchanged, growing rises and cooling falls', () => {
  const growing = trendAdjustedStory([
    { day: '2026-11-08', items: 2, unique_sources: 2, severity: 30 }, { day: '2026-11-09', items: 3, unique_sources: 3, severity: 34 },
    { day: '2026-11-10', items: 9, unique_sources: 6, severity: 52 }, { day: '2026-11-11', items: 12, unique_sources: 7, severity: 55, partial_day: true },
  ], 9)
  assert.deepEqual(growing.map(r => r.day), ['2026-11-08', '2026-11-09', '2026-11-10'])   // the unfinished day is left out
  assert.equal(growing[0].adjusted, 30)                                                    // one day: unchanged
  assert.ok(growing[2].adjusted > 52 && growing[2].adjusted - 52 <= TREND_MAX_POINTS)
  assert.ok(growing[2].outlets <= 9)                                                       // never more outlets than the storyline has
  const cooling = trendAdjustedStory([
    { day: '2026-11-08', items: 10, unique_sources: 6, severity: 55 }, { day: '2026-11-09', items: 9, unique_sources: 6, severity: 50 },
    { day: '2026-11-12', items: 1, unique_sources: 1, severity: 38 },
  ], 8)
  assert.ok(cooling[2].adjusted < 38 && 38 - cooling[2].adjusted <= TREND_MAX_POINTS)
  assert.deepEqual(trendAdjustedStory([], 0), [])
  assert.deepEqual(trendAdjustedStory([{ day: '2026-11-08', items: 1, unique_sources: 1, severity: null }], 1), [])   // a day without a severity is not plotted
})
