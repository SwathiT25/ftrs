import assert from 'node:assert/strict'
import { test } from 'node:test'
import { DELIVERY_INSTANT_TEXT, SEVERITY_CHOICES, deliveryText, intervalMinutes, listToSev, severitiesOf, sevToList, V41_ALERT_WHEN, V41_ALERT_TYPES, domainChip, articlesOf, buildRulePayload, contextLine, domainText, eventTitle, harmLine, whatLine, canSaveV41, colourFromFilters, normalisedText, regionText, describeRun, emailText, describeTest, digestView, emptyDraft, evidenceLine, parseEmails, ruleName, ruleToDraft, entryCountries, matchesColourCountries, colourCountryItems } from './alertsV41.js'

const baseDraft = { recipient: 'u:7', extraEmailsText: 'x@y.org', taxa: ['D01', 'D02.T01'], countries: ['IN', 'PK'], name: '', sev: { red: true, yellow: false, green: false } }

test('parseEmails splits, trims and de-duplicates case-insensitively', () => {
  assert.deepEqual(parseEmails('a@x.org, B@x.org; a@X.org ,, '), ['a@x.org', 'B@x.org'])
  assert.deepEqual(parseEmails(''), [])
  assert.deepEqual(parseEmails(undefined), [])
})

test('ruleName describes the scope', () => {
  assert.equal(ruleName({ taxa: [], countries: [], nCells: 1, band: 'red' }), 'any category · 1 cell · red')
  assert.equal(ruleName({ taxa: ['D01'], countries: ['IN'], nCells: 5, band: 'yellow' }), 'D01 · 1 country + 5 cells · yellow')
  assert.equal(ruleName({ taxa: ['D01'], countries: ['IN'], nCells: 0, band: 'red' }), 'D01 · 1 country · red')       // a country alone is a region
  assert.match(ruleName({ taxa: ['D01', 'D02', 'D03', 'D04'], countries: ['IN', 'PK'], nCells: 2 }), /^4 taxonomy nodes · 2 countries \+ 2 cells/)
  assert.equal(ruleName({ countries: ['IN'], nCells: 0, alertType: 'tier' }), 'Grid instability · 1 country')
})

test('the form starts empty and owns its scope (taxonomy + countries are chosen inside it)', () => {
  const d = emptyDraft()
  assert.deepEqual([d.alertType, d.taxa, d.countries, d.recipient, d.sev, d.name, d.colour, d.deliveryMode, d.dailyCap], ['event', [], [], '', { red: true, yellow: false, green: false }, '', null, 'instant', 50])
  assert.notEqual(emptyDraft().taxa, emptyDraft().taxa)
})

test('payload takes the scope from the FORM, never CAMEO roots/codes, and defaults to red', () => {
  const body = buildRulePayload({ draft: baseDraft, selectedTokens: ['89c25', '89c27'], level: 4, bbox: { n: 1, s: 0, e: 1, w: 0 } })
  assert.deepEqual(body.taxa, ['D01', 'D02.T01'])
  assert.deepEqual(body.countries, ['IN', 'PK'])
  assert.equal(body.min_band, 'red')
  assert.deepEqual(body.severities, ['red'])
  assert.equal(body.recipient_user_id, 7)
  assert.deepEqual(body.extra_emails, ['x@y.org'])
  assert.equal(body.cell_level, 4)
  assert.equal(body.alert_type, 'event')
  assert.ok(!('id' in body) && !('root_codes' in body) && !('event_codes' in body) && !('user_id' in body) && !('hybrid_yellow' in body))
  const y = buildRulePayload({ draft: { ...baseDraft, recipient: '', sev: { red: true, yellow: true, green: false } }, selectedTokens: ['1'], level: 3, bbox: null })
  assert.equal(y.min_band, 'yellow')
  assert.deepEqual(y.severities, ['red', 'yellow'])
  assert.equal(y.recipient_user_id, null)
  assert.equal(buildRulePayload({ draft: { ...baseDraft, sev: undefined }, selectedTokens: ['1'], level: 3, bbox: null }).min_band, 'red')      // no ticks given: Critical only
})

test('a typed name wins over the generated one; an edit carries the rule id', () => {
  assert.equal(buildRulePayload({ draft: { ...baseDraft, name: '  Delhi watch ' }, selectedTokens: ['1'], level: 3, bbox: null }).name, 'Delhi watch')
  assert.match(buildRulePayload({ draft: baseDraft, selectedTokens: ['1'], level: 3, bbox: null }).name, /^D01, D02\.T01 · 2 countries \+ 1 cell · red$/)
  assert.equal(buildRulePayload({ draft: baseDraft, selectedTokens: ['1'], level: 3, bbox: null, id: 12 }).id, 12)
})

test('ruleToDraft loads a rule into the form and round-trips through the payload', () => {
  const rule = { id: 4, name: 'n', recipient_user_id: 9, min_band: 'yellow', extra_emails: ['a@b.org', 'c@d.org'], taxa: ['D03'], countries: ['IN'], cell_level: 4, cell_tokens: ['a'] }
  const d = ruleToDraft(rule)
  assert.deepEqual(d, { alertType: 'event', recipient: 'u:9', sev: { red: true, yellow: true, green: false }, deliveryMode: 'instant', hours: 1, minutes: 0, dailyCap: 50, extraEmailsText: 'a@b.org, c@d.org', taxa: ['D03'], countries: ['IN'], name: 'n', colour: null })
  const body = buildRulePayload({ draft: d, selectedTokens: rule.cell_tokens, level: rule.cell_level, bbox: null, id: rule.id })
  assert.deepEqual([body.recipient_user_id, body.min_band, body.extra_emails, body.taxa, body.countries, body.id], [9, 'yellow', ['a@b.org', 'c@d.org'], ['D03'], ['IN'], 4])
  assert.equal(ruleToDraft({ ...rule, recipient_user_id: null }).recipient, '')
  assert.notEqual(ruleToDraft(rule).taxa, rule.taxa)
})

test('canSaveV41 needs a recipient or address, a cell and a level', () => {
  const ok = { draft: { recipient: 'u:1' }, selectedTokens: ['a'], level: 4 }
  assert.equal(canSaveV41(ok), true)
  assert.equal(canSaveV41({ ...ok, draft: { recipient: '', extraEmailsText: 'a@b.org' } }), true)
  assert.equal(canSaveV41({ ...ok, draft: { recipient: '' } }), false)
  assert.equal(canSaveV41({ ...ok, selectedTokens: [] }), false)
  assert.equal(canSaveV41({ ...ok, level: undefined }), false)
})

test('describeTest says it is a preview and handles stale feeds and errors', () => {
  assert.match(describeTest({ rules: { 3: { included: 4, suppressed: { cooldown: 1, cap: 2 } } } }, 3), /Preview: 4 event\(s\).*3 more held back.*Nothing was sent or stored/)
  assert.match(describeTest({ skipped: 'stale feed' }, 3), /more than 6 h old.*Run now.*Nothing was sent/)
  assert.match(describeTest({ error: 'rule not found' }, 3), /^Error: rule not found/)
  assert.match(describeTest({ rules: {}, errors: { 3: 'boom' } }, 3), /boom/)
  assert.match(describeTest({ skipped: 'no active rules' }, 3), /Skipped: no active rules/)
})

test('describeRun: real digest, nothing new, already reported, stale data, errors', () => {
  assert.match(describeRun({ included: 5, matched: 5, suppressed: { cap: 2, cooldown: 0 }, window_hours: 24 }), /latest 24 h.*Sent one digest with 5 events.*\+2 held back.*notifications/)
  assert.match(describeRun({ included: 1, window_hours: 24 }), /digest with 1 event;/)
  assert.match(describeRun({ included: 0, matched: 0, window_hours: 24 }), /Nothing new to report\./)
  assert.match(describeRun({ included: 0, matched: 3, window_hours: 24 }), /already reported/)
  assert.match(describeRun({ included: 0, matched: 0, stale: true, data_age_hours: 23.4 }), /data is 23.4 h old/)
  assert.match(describeRun({ error: 'this alert belongs to another user' }), /^Error: this alert belongs/)
})

test('digestView: one digest per row, instant tag, owner shown for other users, navigation target, stall notice', () => {
  const d = digestView({ kind: 'digest', rule_name: 'r', n_events: 30, n_suppressed: 2, top_band: 'red', run_kind: 'manual', mine: false, owner_name: 'Asha',
    items: [{ lat: 28.6, lon: 77.2, cell_token: 'abc', url: 'u' }] })
  assert.equal(d.title, 'r')
  assert.equal(d.line, '30 new events · +2 held back · top red')
  assert.equal(d.more, 29)
  assert.equal(d.instant, true)
  assert.equal(d.owner, 'Asha')
  assert.deepEqual(d.navigate, { lat: 28.6, lon: 77.2, cell_token: 'abc' })
  assert.equal(digestView({ kind: 'digest', rule_name: 'r', n_events: 1, items: [], mine: true, owner_name: 'Me' }).owner, null)
  assert.equal(digestView({ kind: 'digest', rule_name: 'r', n_events: 1, items: [] }).line, '1 new event')
  assert.equal(digestView({ kind: 'digest', n_events: 1, items: [{}] }).navigate, null)
  assert.equal(digestView({ kind: 'feed_stalled' }).kind, 'stalled')
})

test('evidenceLine lists severity, agreement and the article / source / mention counts', () => {
  assert.equal(evidenceLine({ band: 'red', w: 0.91, agreement: 0.93, n_articles: 3, n_sources: 1, n_mentions: 11 }),
    'severity red (0.91) · agreement 0.93 · 3 articles · 1 source · 11 mentions')
  assert.equal(evidenceLine({ band: 'red', w: 0.9, agreement: 1 }), 'severity red (0.9) · agreement 1')
})

const pageColour = { hybridYellow: 0.12, hybridRed: 0.67, aggMode: 'mean', aggCriticalMin: 1, aggElevatedMin: 1 }

test('colour-change payload: type tier, no taxonomy/country/severity, carries the page colour settings', () => {
  const body = buildRulePayload({ draft: { ...baseDraft, alertType: 'tier', countries: [] }, selectedTokens: ['a', 'b'], level: 4, colour: pageColour })
  assert.equal(body.alert_type, 'tier')
  assert.equal(body.name, 'Grid instability · 2 cells')
  assert.deepEqual([body.hybrid_yellow, body.hybrid_red, body.agg_mode, body.agg_critical_min, body.agg_elevated_min], [0.12, 0.67, 'mean', 1, 1])
  assert.ok(!('taxa' in body) && !('min_band' in body))
  assert.deepEqual(body.countries, [])
  assert.ok(!('bbox' in body), 'the server computes the area box from the kept cells')
  assert.equal(body.recipient_user_id, 7)
  assert.equal(buildRulePayload({ draft: { ...baseDraft, alertType: 'tier', name: 'Delhi colours' }, selectedTokens: ['a'], level: 4, bbox: null, colour: pageColour }).name, 'Delhi colours')
  assert.deepEqual(colourFromFilters({ hybridYellow: 0.2, hybridRed: 0.7, aggMode: 'count', aggCriticalMin: 2, aggElevatedMin: 3, x: 1 }),
    { hybridYellow: 0.2, hybridRed: 0.7, aggMode: 'count', aggCriticalMin: 2, aggElevatedMin: 3 })
})

test('editing a colour rule keeps the colour settings it was made with, not the page\'s current ones', () => {
  const rule = { id: 8, alert_type: 'tier', name: 'c', recipient_user_id: 2, extra_emails: [], cell_level: 4, cell_tokens: ['a'], hybrid_yellow: 0.3, hybrid_red: 0.8, agg_mode: 'count', agg_critical_min: 2, agg_elevated_min: 4 }
  const d = ruleToDraft(rule)
  assert.equal(d.alertType, 'tier')
  const body = buildRulePayload({ draft: d, selectedTokens: ['a'], level: 4, bbox: null, id: 8, colour: pageColour })
  assert.deepEqual([body.hybrid_yellow, body.hybrid_red, body.agg_mode, body.agg_critical_min, body.agg_elevated_min, body.id], [0.3, 0.8, 'count', 2, 4, 8])
  assert.equal(ruleToDraft({ ...rule, alert_type: 'event' }).colour, null)
})

test('colour-change texts: preview, instant run (baseline / worsened / nothing), digest line', () => {
  const colours = { red: 2, yellow: 5, green: 1 }
  assert.match(describeTest({ rules: { 3: { alert_type: 'tier', included: 2, colours, suppressed: { cooldown: 1, cap: 0 } } } }, 3), /Preview: 2 cell\(s\).*2 red, 5 yellow, 1 green.*1 more held back.*Nothing was sent/)
  assert.match(describeRun({ alert_type: 'tier', included: 0, seeded: 8, colours }), /starting point.*alerted when a cell gets worse/)
  assert.match(describeRun({ alert_type: 'tier', included: 0, seeded: 0, colours }), /No cell got worse/)
  assert.match(describeRun({ alert_type: 'tier', included: 2, seeded: 0, colours, suppressed: { cap: 1 } }), /2 cells got worse.*\+1 held back.*notifications/)
  const d = digestView({ kind: 'digest', alert_type: 'tier', rule_name: 'c', n_events: 3, top_band: 'red',
    items: [{ kind: 'cell', cell_token: 'abc', tier_from: 'green', tier_to: 'red', lat: 1, lon: 2, events: [] }] })
  assert.equal(d.tier, true)
  assert.equal(d.line, '3 cells got worse · now red')
  assert.deepEqual(d.navigate, { lat: 1, lon: 2, cell_token: 'abc' })
  assert.equal(digestView({ kind: 'digest', alert_type: 'tier', n_events: 1, items: [] }).title, 'grid instability alert')
  assert.equal(digestView({ kind: 'digest', n_events: 1, items: [] }).tier, false)
})

test('emailText says what happened to the e-mail, in plain words', () => {
  assert.equal(emailText({ status: 'sent', recipients: 2 }), 'E-mail sent to 2 recipients.')
  assert.equal(emailText({ status: 'sent', recipients: 1 }), 'E-mail sent to 1 recipient.')
  assert.match(emailText({ status: 'disabled' }), /switched off on this server/)
  assert.match(emailText({ status: 'failed', error: '535 auth' }), /could not be sent \(535 auth\)/)
  assert.match(emailText({ status: 'no_recipient' }), /no e-mail address/)
  assert.match(emailText({ status: 'no_smtp' }), /not configured/)
  assert.equal(emailText(null), '')
})

test('an instant run reports the e-mail outcome after the digest', () => {
  assert.match(describeRun({ included: 3, matched: 3, window_hours: 24, email: { status: 'disabled', recipients: 2 } }), /Sent one digest with 3 events.*notifications\. No e-mail was sent: e-mail alerts are switched off/)
  assert.match(describeRun({ included: 3, matched: 3, window_hours: 24, email: { status: 'sent', recipients: 2 } }), /E-mail sent to 2 recipients\./)
  assert.match(describeRun({ alert_type: 'tier', included: 2, colours: { red: 1 }, email: { status: 'failed', error: 'x' } }), /2 cells got worse.*could not be sent \(x\)/)
  assert.doesNotMatch(describeRun({ included: 0, matched: 0, window_hours: 24, email: { status: 'disabled' } }), /e-mail/i)
  assert.equal(digestView({ kind: 'digest', n_events: 1, items: [], email_status: 'failed', email_error: 'boom' }).emailStatus, 'failed')
})

test('a colour-change alert carries the ticked countries too (the region is countries UNION cells)', () => {
  const body = buildRulePayload({ draft: { ...baseDraft, alertType: 'tier', countries: ['IN', 'PK'] }, selectedTokens: ['a'], level: 4, colour: pageColour })
  assert.deepEqual(body.countries, ['IN', 'PK'])
  assert.deepEqual(body.cell_tokens, ['a'])
  assert.equal(body.name, 'Grid instability · 2 countries + 1 cell')
  const ev = buildRulePayload({ draft: { ...baseDraft, countries: ['IN'] }, selectedTokens: [], level: 4 })
  assert.deepEqual([ev.countries, ev.cell_tokens, ev.alert_type], [['IN'], [], 'event'])
})

test('canSaveV41: a country alone is a region, a cell alone is a region, neither is not', () => {
  const draft = { recipient: 'u:1', extraEmailsText: '', countries: [] }
  assert.equal(canSaveV41({ draft, selectedTokens: [], level: 4 }), false)
  assert.equal(canSaveV41({ draft: { ...draft, countries: ['IN'] }, selectedTokens: [], level: 4 }), true)
  assert.equal(canSaveV41({ draft, selectedTokens: ['a'], level: 4 }), true)
  assert.equal(canSaveV41({ draft: { ...draft, countries: ['IN'] }, selectedTokens: [], level: undefined }), false)
})

test('regionText says whole countries plus the cells outside them', () => {
  assert.equal(regionText({}), 'no region yet')
  assert.equal(regionText({ countries: ['IN'], names: { IN: 'India' } }), 'India (whole country)')
  assert.equal(regionText({ countries: ['IN', 'PK'], nCells: 3, names: { IN: 'India', PK: 'Pakistan' } }), 'India + Pakistan (whole countries) + 3 grid cells outside')
  assert.equal(regionText({ countries: ['IN', 'PK', 'CH'], nCells: 1 }), '3 countries (whole countries) + 1 grid cell outside')
  assert.equal(regionText({ nCells: 2 }), '2 grid cells')
})

test('the dropped-cells sentence appears only when the server dropped some', () => {
  assert.equal(normalisedText(undefined), '')
  assert.equal(normalisedText({ dropped_cells: 0 }), '')
  assert.match(normalisedText({ dropped_cells: 1 }), /1 picked cell lies entirely inside a selected country.*already covers it/)
  assert.match(normalisedText({ dropped_cells: 3 }), /3 picked cells lie entirely inside a selected country.*already covers them/)
})

test('the form tells people alerts follow published data, not a timer', () => {
  assert.match(V41_ALERT_WHEN, /new data is published/)
  assert.doesNotMatch(V41_ALERT_WHEN, /5 min|30 min/)
})

test('a notified event shows its domain only, never topic / sub-topic / category', () => {
  assert.equal(domainText({ domain_id: 'D09', domain: 'Terrorism, Insurgency & Internal Security' }), 'D09 · Terrorism, Insurgency & Internal Security')
  // a notification saved before the change only has a category id: its domain prefix, named through the taxonomy when possible
  assert.equal(domainText({ category_id: 'D09.T01.C02', category_path: 'A > B > C' }), 'D09')
  assert.equal(domainText({ category_id: 'D09.T01.C02' }, id => (id === 'D09' ? 'Terrorism' : '')), 'D09 · Terrorism')
  assert.equal(domainText({}), 'unknown')
  const text = domainText({ category_id: 'D09.T01.C02', category: 'Bombing', category_path: 'Terrorism > Attacks > Bombing' })
  assert.doesNotMatch(text, /T01|C02|Attacks|Bombing/)
})

test('what / harm / context / articles lines carry everything that contributed', () => {
  const it = { event_type: 'Use tactics of violent repression', actor1: 'Government', actor2: 'Political Opposition',
    harm: { killed: 3, wounded: 5 }, goldstein: -9, tone: -4.2, url: 'https://a.org/1', source: 'a.org', title: 'T',
    articles: [{ url: 'https://a.org/1', source: 'a.org' }, { url: 'https://b.org/2', source: 'b.org', title: 'Second' }] }
  assert.equal(whatLine(it), 'Use tactics of violent repression · Government → Political Opposition')
  assert.equal(harmLine(it), 'killed 3 · wounded 5')
  assert.equal(contextLine(it), 'Goldstein -9 · tone -4.2')
  assert.equal(articlesOf(it).length, 2)
  assert.deepEqual(articlesOf({ url: 'https://a.org/1', source: 'a.org', title: 'T' }), [{ url: 'https://a.org/1', source: 'a.org', title: 'T', mentioned_at: null }])
  assert.deepEqual(articlesOf({}), [])
  assert.equal(whatLine({}), '') ; assert.equal(harmLine({}), '') ; assert.equal(contextLine({}), '')
  assert.equal(eventTitle({ title: 'Headline', event_type: 'X' }), 'Headline')
  assert.equal(eventTitle({ event_type: 'Clash' }), 'Clash')
  assert.equal(eventTitle({ domain_id: 'D01', domain: 'Conflict' }), 'D01 · Conflict')
})

test('the domain chip of a notified event is the domain only, from the stored fields or the category path', () => {
  assert.deepEqual(domainChip({ domain_id: 'D09', domain: 'Terrorism, Insurgency & Internal Security' }), { code: 'D09', name: 'Terrorism, Insurgency & Internal Security' })
  assert.deepEqual(domainChip({ category_id: 'D01.T06.C02', category_path: 'Conflict, Coercion & Security > Political Violence > Targeted' }), { code: 'D01', name: 'Conflict, Coercion & Security' })
  assert.deepEqual(domainChip({ category_id: 'D03.T01.C01' }), { code: 'D03', name: '' })
  assert.equal(domainChip({}), null)
})

const colour = (id, countries) => ({ id, alert_type: 'tier', items: countries.map((c, i) => ({ kind: 'cell', cell_token: `t${i}`, events: [{ globaleventid: i, country: c }] })) })
const taxonomy = (id, country) => ({ id, alert_type: 'event', items: [{ globaleventid: id, country }] })

test('entryCountries reads the events behind each changed cell of a colour alert and the events of a taxonomy alert', () => {
  assert.deepEqual(entryCountries(colour(1, ['IN', 'PK', 'IN'])).sort(), ['IN', 'PK'])
  assert.deepEqual(entryCountries(taxonomy(2, 'BG')), ['BG'])
  assert.deepEqual(entryCountries({ alert_type: 'tier', items: [{ events: [] }] }), [])
  assert.deepEqual(entryCountries(null), [])
})

test('the colour-change country filter passes everything while nothing is ticked', () => {
  assert.equal(matchesColourCountries(colour(1, ['IN']), []), true)
  assert.equal(matchesColourCountries(colour(1, ['IN']), undefined), true)
})

test('a ticked country keeps only colour-change alerts that have an event there, and never narrows taxonomy alerts', () => {
  assert.equal(matchesColourCountries(colour(1, ['IN', 'PK']), ['PK']), true)
  assert.equal(matchesColourCountries(colour(2, ['IN']), ['PK']), false)
  assert.equal(matchesColourCountries(colour(3, []), ['PK']), false)
  assert.equal(matchesColourCountries(taxonomy(4, 'IN'), ['PK']), true)
})

test('colourCountryItems lists countries of colour-change alerts only, named, with alert counts', () => {
  const items = colourCountryItems([colour(1, ['IN', 'PK']), colour(2, ['IN']), taxonomy(3, 'BG')], { IN: 'India', PK: 'Pakistan' })
  assert.deepEqual(items, [{ code: 'IN', description: 'India', n_events: 2 }, { code: 'PK', description: 'Pakistan', n_events: 1 }])
  assert.deepEqual(colourCountryItems([colour(1, ['ZZ'])]), [{ code: 'ZZ', description: 'ZZ', n_events: 1 }])
  assert.deepEqual(colourCountryItems([taxonomy(3, 'BG')]), [])
  assert.deepEqual(colourCountryItems([colour(1, ['PK'])], { IN: 'India', PK: 'Pakistan', BG: 'Bulgaria' }, { all: true }),
    [{ code: 'PK', description: 'Pakistan', n_events: 1 }, { code: 'BG', description: 'Bulgaria', n_events: 0 }, { code: 'IN', description: 'India', n_events: 0 }])
})

test('severities are ticked: Critical, Elevated, Normal in any combination, and they round-trip', () => {
  assert.deepEqual(SEVERITY_CHOICES.map(x => x[1]), ['Critical', 'Elevated', 'Normal'])
  for (const list of [['red'], ['yellow'], ['red', 'green'], ['red', 'yellow', 'green']]) {
    const body = buildRulePayload({ draft: { ...emptyDraft(), recipient: 'u:1', sev: listToSev(list) }, selectedTokens: ['a'], level: 4 })
    assert.deepEqual(body.severities, list)
    assert.deepEqual(sevToList(ruleToDraft({ severities: list }).sev), list)
  }
  assert.deepEqual(severitiesOf({ min_band: 'yellow' }), ['red', 'yellow'])                  // an older rule: its lowest severity and up
  assert.deepEqual(severitiesOf({ min_band: 'green' }), ['red', 'yellow', 'green'])
  assert.deepEqual(severitiesOf({ alert_type: 'tier', min_tier: 'red' }), ['red'])
  assert.deepEqual(buildRulePayload({ draft: { ...emptyDraft(), alertType: 'tier', recipient: 'u:1', sev: listToSev(['red', 'yellow', 'green']) }, selectedTokens: ['a'], level: 4 }).severities, ['red', 'yellow'])      // a cell cannot turn Normal
})

test('how often: instant, or a time interval in hours and minutes; most per day; no per-cell wait', () => {
  const d = { ...emptyDraft(), recipient: 'u:1' }
  const instant = buildRulePayload({ draft: d, selectedTokens: ['a'], level: 4 })
  assert.deepEqual([instant.delivery_mode, instant.interval_minutes, instant.daily_cap, instant.cooldown_minutes], ['instant', undefined, 50, 0])
  const every = buildRulePayload({ draft: { ...d, deliveryMode: 'interval', hours: 2, minutes: 30, dailyCap: 12 }, selectedTokens: ['a'], level: 4 })
  assert.deepEqual([every.delivery_mode, every.interval_minutes, every.daily_cap], ['interval', 150, 12])
  assert.equal(intervalMinutes(0, 0), null); assert.equal(intervalMinutes(25, 0), null); assert.equal(intervalMinutes(0, 1), 1); assert.equal(intervalMinutes(24, 0), 1440)
  const back = ruleToDraft({ delivery_mode: 'interval', interval_minutes: 150, daily_cap: 12 })
  assert.deepEqual([back.deliveryMode, back.hours, back.minutes, back.dailyCap], ['interval', 2, 30, 12])
  assert.equal(deliveryText({ delivery_mode: 'interval', interval_minutes: 150 }), 'every 2 h 30 min'); assert.equal(deliveryText({}), 'instant')
  const ok = { selectedTokens: ['a'], level: 4 }
  assert.equal(canSaveV41({ ...ok, draft: { ...d, deliveryMode: 'interval', hours: 0, minutes: 0 } }), false)
  assert.equal(canSaveV41({ ...ok, draft: { ...d, deliveryMode: 'interval', hours: 0, minutes: 5 } }), true)
  assert.equal(canSaveV41({ ...ok, draft: { ...d, sev: { red: false, yellow: false, green: false } } }), false)      // at least one severity
})

test('the alert types are named Taxonomy alert and Grid instability alert', () => {
  assert.deepEqual(V41_ALERT_TYPES.map(t => t.label), ['Taxonomy alert', 'Grid instability alert'])
  assert.equal(DELIVERY_INSTANT_TEXT, 'Instant: as soon as news arrives')
})
