// Pure helpers for the taxonomy (v4.1) alert UI. The server owns every rule (scope, quality bar, cooldown, cap, dedup,
// ownership); this file only builds the request, names a rule, and turns responses into text. Tested in alertsV41.test.js.

// The severity an event alert reports, in the map's own words: Normal (green), Elevated (yellow), Critical (red). The lowest one chosen and everything above it.
export const V41_ALERT_BANDS = [
  { id: 'red', label: 'Critical only', hint: 'recommended' },
  { id: 'yellow', label: 'Elevated and critical', hint: 'more alerts' },
  { id: 'green', label: 'Normal, elevated and critical', hint: 'every event: the most alerts' },
]
// A grid-instability alert tells you when a cell turns a worse colour; this is the lowest colour it reports (a cell cannot "turn" Normal).
export const V41_TIER_FLOORS = [
  { id: 'yellow', label: 'Elevated or critical', hint: 'every worsening' },
  { id: 'red', label: 'Critical only', hint: 'fewer alerts' },
]
export const DEFAULT_V41_TIER_FLOOR = 'yellow'
export const SEVERITY_CHOICES = [['red', 'Critical'], ['yellow', 'Elevated'], ['green', 'Normal']]
/** The ticked severities of a stored rule: its own ticks, or (an older rule) everything from its lowest severity up. */
export function severitiesOf(rule) {
  if ((rule?.severities || []).length) return [...rule.severities]
  if (rule?.alert_type === 'tier') return rule?.min_tier === 'red' ? ['red'] : ['red', 'yellow']
  return rule?.min_band === 'green' ? ['red', 'yellow', 'green'] : rule?.min_band === 'yellow' ? ['red', 'yellow'] : ['red']
}
export const sevToList = (sev, tier = false) => SEVERITY_CHOICES.map(([k]) => k).filter(k => sev?.[k] && !(tier && k === 'green'))
export const listToSev = (list) => ({ red: list.includes('red'), yellow: list.includes('yellow'), green: list.includes('green') })
/** "How often": minutes from the hours and minutes boxes (null when it is not a valid gap: 1 minute to 24 hours). */
export function intervalMinutes(hours, minutes) {
  const m = (Number(hours) || 0) * 60 + (Number(minutes) || 0)
  return m >= 1 && m <= 1440 ? m : null
}
export const DELIVERY_INSTANT_TEXT = 'Instant: as soon as news arrives'
export function deliveryText(rule) {
  const m = rule?.interval_minutes || 0
  return rule?.delivery_mode === 'interval' && m ? `every ${m >= 60 ? `${Math.floor(m / 60)} h ` : ''}${m % 60 ? `${m % 60} min` : ''}`.trim() : 'instant'
}
export const SEVERITY_LEGEND = 'Normal → Elevated → Critical (green → yellow → red, as on the map)'
export const DEFAULT_V41_BAND = 'red'

// The two alert types. 'event' = taxonomy alert (new events of the chosen categories in the region); 'tier' = colour
// change (a grid cell of the region turning a worse colour). Both watch the same REGION: the whole countries you tick
// UNION the grid cells you pick on the map. A picked cell inside a ticked country is covered by it (the server drops it).
export const V41_ALERT_TYPES = [
  { id: 'event', label: 'Taxonomy alert', hint: 'new events in the region, for the categories you choose' },
  { id: 'tier', label: 'Grid instability alert', hint: 'a grid cell of the region turns a worse colour: Normal → Elevated → Critical' },
]

/** When alerts are created: once each time new data is published on the map, not on a timer. */
export const V41_ALERT_WHEN = 'Checked each time new data is published on the map (about hourly), not on a fixed timer; one digest per alert per check.'

/** The region as words: whole countries plus picked cells ("2 countries (whole) + 3 grid cells"). `names` {code: name}. */
export function regionText({ countries = [], nCells = 0, names = {} } = {}) {
  const parts = []
  if (countries.length) {
    const label = countries.length <= 2 ? countries.map(c => names[c] || c).join(' + ') : `${countries.length} countries`
    parts.push(`${label} (whole ${countries.length === 1 ? 'country' : 'countries'})`)
  }
  if (nCells > 0) parts.push(`${nCells} grid cell${nCells === 1 ? '' : 's'}${countries.length ? ' outside' : ''}`)
  return parts.length ? parts.join(' + ') : 'no region yet'
}

/** The sentence about picked cells the server dropped because a selected country already covers them ('' when none). */
export function normalisedText(norm) {
  const n = Number(norm?.dropped_cells) || 0
  if (!n) return ''
  return ` ${n} picked cell${n === 1 ? ' lies' : 's lie'} entirely inside a selected country, which already covers ${n === 1 ? 'it' : 'them'}, so ${n === 1 ? 'it was' : 'they were'} not stored separately.`
}

/** A blank builder form. Taxonomy and countries are chosen INSIDE the form (no dependence on the page filters). */
export function emptyDraft() {
  return { alertType: 'event', recipient: '', sev: { red: true, yellow: false, green: false }, deliveryMode: 'instant', hours: 1, minutes: 0, dailyCap: 50, extraEmailsText: '', taxa: [], countries: [], name: '', colour: null }
}

/** Comma/semicolon separated addresses -> trimmed, de-duplicated (case-insensitive), empties dropped. */
export function parseEmails(value) {
  const seen = new Set()
  const out = []
  for (const raw of String(value || '').split(/[,;]+/)) {
    const email = raw.trim()
    if (!email) continue
    const key = email.toLowerCase()
    if (!seen.has(key)) {
      seen.add(key)
      out.push(email)
    }
  }
  return out
}

/** A rule's default name is its scope, computed at save time; a name the user typed wins. */
export function ruleName({ taxa = [], countries = [], nCells = 0, band = DEFAULT_V41_BAND, alertType = 'event' }) {
  const where = [
    countries.length ? `${countries.length} countr${countries.length === 1 ? 'y' : 'ies'}` : '',
    nCells > 0 ? `${nCells} cell${nCells === 1 ? '' : 's'}` : '',
  ].filter(Boolean).join(' + ') || 'no region'
  if (alertType === 'tier') return `Grid instability · ${where}`
  const what = taxa.length ? (taxa.length <= 3 ? taxa.join(', ') : `${taxa.length} taxonomy nodes`) : 'any category'
  return `${what} · ${where} · ${band}`
}

/** The colour settings a colour-change rule is frozen with: the page's own (what the user sees on the map). */
export function colourFromFilters(f) {
  return { hybridYellow: f?.hybridYellow, hybridRed: f?.hybridRed, aggMode: f?.aggMode, aggCriticalMin: f?.aggCriticalMin, aggElevatedMin: f?.aggElevatedMin }
}

/** The POST body for /alerts41/rules (create) or /alerts41/rules/update (pass `id`). Both types carry the region (the
 * ticked countries + the picked cells; the server drops cells a country covers and computes the area box itself); a
 * taxonomy alert adds its categories and severity, a colour-change alert the map's colour settings. */
export function buildRulePayload({ draft, selectedTokens, level, id, colour }) {
  const recipient = String(draft.recipient || '')
  const [kind, rid] = recipient.split(':')
  const alertType = draft.alertType === 'tier' ? 'tier' : 'event'
  const severities = sevToList(draft.sev || listToSev(['red']), alertType === 'tier')
  const band = severities.includes('green') ? 'green' : severities.includes('yellow') ? 'yellow' : DEFAULT_V41_BAND
  const interval = draft.deliveryMode === 'interval' ? intervalMinutes(draft.hours, draft.minutes) : null
  const taxa = alertType === 'event' ? (draft.taxa || []) : []
  const countries = draft.countries || []
  const typed = String(draft.name || '').trim()
  const common = {
    ...(id ? { id } : {}),
    alert_type: alertType,
    name: typed || ruleName({ taxa, countries, nCells: selectedTokens.length, band, alertType }),
    cell_level: level,
    cell_tokens: selectedTokens,
    countries,
    recipient_user_id: kind === 'u' && Number.isInteger(Number(rid)) ? Number(rid) : null,
    extra_emails: parseEmails(draft.extraEmailsText),
    severities,
    delivery_mode: draft.deliveryMode === 'interval' ? 'interval' : 'instant',
    ...(interval ? { interval_minutes: interval } : {}),
    daily_cap: Math.max(1, Math.min(500, Math.round(Number(draft.dailyCap)) || 50)),
    cooldown_minutes: 0,            // no per-cell wait: an event is reported once, and a time interval spaces the alerts
  }
  if (alertType === 'tier') {
    const c = draft.colour || colour || {}
    return {
      ...common,
      ...(c.hybridYellow != null ? { hybrid_yellow: c.hybridYellow } : {}),
      ...(c.hybridRed != null ? { hybrid_red: c.hybridRed } : {}),
      ...(c.aggMode ? { agg_mode: c.aggMode } : {}),
      ...(c.aggCriticalMin != null ? { agg_critical_min: c.aggCriticalMin } : {}),
      ...(c.aggElevatedMin != null ? { agg_elevated_min: c.aggElevatedMin } : {}),
    }
  }
  return { ...common, taxa, min_band: band }
}

/** The form state that edits an existing rule (cells come from the rule; the user may re-pick them). */
export function ruleToDraft(rule) {
  const tier = rule.alert_type === 'tier'
  return {
    alertType: tier ? 'tier' : 'event',
    recipient: rule.recipient_user_id != null ? `u:${rule.recipient_user_id}` : '',
    sev: listToSev(severitiesOf(rule)),
    deliveryMode: rule.delivery_mode === 'interval' ? 'interval' : 'instant',
    hours: rule.delivery_mode === 'interval' && rule.interval_minutes ? Math.floor(rule.interval_minutes / 60) : 1,
    minutes: rule.delivery_mode === 'interval' && rule.interval_minutes ? rule.interval_minutes % 60 : 0,
    dailyCap: rule.daily_cap ?? 50,
    extraEmailsText: (rule.extra_emails || []).join(', '),
    taxa: [...(rule.taxa || [])],
    countries: [...(rule.countries || [])],
    name: rule.name || '',
    // a colour rule keeps the colour settings it was made with (editing must not silently change what "worse" means)
    colour: tier ? { hybridYellow: rule.hybrid_yellow, hybridRed: rule.hybrid_red, aggMode: rule.agg_mode, aggCriticalMin: rule.agg_critical_min, aggElevatedMin: rule.agg_elevated_min } : null,
  }
}

/** True when a v4.1 rule can be saved: a recipient (account or typed address), a region (a country or a cell), a level. */
export function canSaveV41({ draft, selectedTokens, level }) {
  const hasRecipient = Boolean(draft.recipient) || parseEmails(draft.extraEmailsText).length > 0
  const hasRegion = selectedTokens.length > 0 || (draft.countries || []).length > 0
  const hasSeverity = !draft.sev || sevToList(draft.sev, draft.alertType === 'tier').length > 0
  const intervalOk = draft.deliveryMode !== 'interval' || intervalMinutes(draft.hours, draft.minutes) != null
  return hasRecipient && hasRegion && hasSeverity && intervalOk && Number.isInteger(level)
}

function coloursText(c) {
  if (!c) return 'unknown'
  return `${c.red || 0} red, ${c.yellow || 0} yellow, ${c.green || 0} green`
}

/** Text for the preview (dry run). Nothing is stored or sent by it, and the message says so. */
export function describeTest(result, ruleId) {
  if (!result || result.error) return `Error: ${result?.error || 'no response'}`
  if (result.skipped === 'stale feed') {
    return 'The taxonomy data is more than 6 h old, so scheduled checks produce no alerts right now. Use "Run now" to check the latest available data. Nothing was sent or stored.'
  }
  if (result.skipped) return `Skipped: ${result.skipped}. Nothing was sent or stored.`
  const r = (result.rules || {})[ruleId]
  if (!r) return (result.errors || {})[ruleId] ? `Error: ${(result.errors || {})[ruleId]}` : 'Rule not evaluated.'
  const held = (r.suppressed?.cooldown || 0) + (r.suppressed?.cap || 0)
  if (r.alert_type === 'tier') {
    const base = `Preview: ${r.included} cell(s) would alert on the next check; colours now: ${coloursText(r.colours)}`
    return `${base}${held ? ` (${held} more held back by the cooldown / daily cap)` : ''}. Nothing was sent or stored.`
  }
  const base = `Preview: ${r.included} event(s) would alert on the next check`
  const extra = held ? ` (${held} more held back by the cooldown / daily cap)` : ''
  return `${base}${extra}. Nothing was sent or stored.`
}

/** One sentence on what happened to the e-mail of a digest ({status, error, recipients}). */
export function emailText(email) {
  if (!email) return ''
  const n = email.recipients || 0
  switch (email.status) {
    case 'sent': return `E-mail sent to ${n} recipient${n === 1 ? '' : 's'}.`
    case 'disabled': return 'No e-mail was sent: e-mail alerts are switched off on this server.'
    case 'failed': return `The e-mail could not be sent${email.error ? ` (${email.error})` : ''}.`
    case 'no_recipient': return 'No e-mail was sent: this alert has no e-mail address.'
    case 'no_smtp': return 'No e-mail was sent: the mail server is not configured.'
    case 'pending': return 'E-mail is being sent.'
    default: return ''
  }
}

/** Text for an instant run. Unlike the preview this is real: a notification (and e-mail when enabled) was produced. */
export function describeRun(result) {
  if (!result || result.error) return `Error: ${result?.error || 'no response'}`
  const age = Number(result.data_age_hours)
  const stale = result.stale ? ` Note: the data is ${Number.isFinite(age) ? `${age} h` : 'more than 6 h'} old.` : ''
  const window = `Checked the latest ${result.window_hours || 24} h of available data.`
  if (!result.included && result.alert_type !== 'tier') {
    return `${window} Nothing new to report${result.matched === 0 ? '' : ' (what matched was already reported)'}.${stale}`
  }
  const held = (result.suppressed?.cap || 0) + (result.suppressed?.cooldown || 0)
  if (result.alert_type === 'tier') {
    return `Checked the cells' colours now (${coloursText(result.colours)}). `
      + (result.included
        ? `${result.included} cell${result.included === 1 ? '' : 's'} got worse since the last check${held ? ` (+${held} held back)` : ''}; the digest is in your notifications.`
        : (result.seeded ? 'This is the starting point: from now on you are alerted when a cell gets worse.' : 'No cell got worse since the last check.'))
      + stale + (result.included && result.email ? ` ${emailText(result.email)}` : '')
  }
  return `${window} Sent one digest with ${result.included} event${result.included === 1 ? '' : 's'}`
    + `${held ? ` (+${held} held back by the daily cap)` : ''}; it is in your notifications.${stale}${result.email ? ` ${emailText(result.email)}` : ''}`
}

/** One notification row. A digest is one rule's run; a feed_stalled row is the single notice for a stall. */
export function digestView(entry) {
  if (entry.kind === 'feed_stalled') {
    return { kind: 'stalled', title: 'Taxonomy feed stalled', line: 'No alerts are produced until fresh data arrives.', items: [], navigate: null }
  }
  const items = Array.isArray(entry.items) ? entry.items : []
  const tier = entry.alert_type === 'tier'
  const n = Number(entry.n_events) || 0
  const held = Number(entry.n_suppressed) || 0
  const first = items[0]
  return {
    kind: 'digest',
    tier,
    title: entry.rule_name || (tier ? 'grid instability alert' : 'taxonomy alert'),
    line: tier
      ? `${n} cell${n === 1 ? '' : 's'} got worse${held ? ` · +${held} held back` : ''}${entry.top_band ? ` · now ${entry.top_band}` : ''}`
      : `${n} new event${n === 1 ? '' : 's'}${held ? ` · +${held} held back` : ''}${entry.top_band ? ` · top ${entry.top_band}` : ''}`,
    band: entry.top_band || null,
    instant: entry.run_kind === 'manual',
    emailStatus: entry.email_status || null,
    emailError: entry.email_error || null,
    owner: entry.mine === false && entry.owner_name ? entry.owner_name : null,
    items,
    shown: items.length,
    more: Math.max(0, n - items.length),
    navigate: first && Number.isFinite(Number(first.lat)) && Number.isFinite(Number(first.lon))
      ? { lat: first.lat, lon: first.lon, cell_token: first.cell_token }
      : null,
  }
}

/** The domain of a notified event, and nothing finer (never topic / sub-topic / category). Rows saved before the change
 * only carry a category id: its first part is the domain, named through `nameOf(id)` when given. */
export function domainText(it, nameOf) {
  const id = it?.domain_id || (it?.category_id ? String(it.category_id).split('.')[0] : '')
  const name = it?.domain || (id && nameOf ? nameOf(id) : '')
  return [id, name && name !== id ? name : ''].filter(Boolean).join(' · ') || 'unknown'
}

/** The domain of a notified event as `{code, name}` for a chip: the stored domain, else its id from the category id and its
 * name from the first step of the category path (the domain is always the path's first level). Never a topic/category. */
export function domainChip(it) {
  const code = it?.domain_id || (it?.category_id ? String(it.category_id).split('.')[0] : '')
  const first = typeof it?.category_path === 'string' ? it.category_path.split(/\s+[>\u203a]\s+/)[0].trim() : ''
  const name = it?.domain || (first && first !== code ? first : '')
  return code || name ? { code, name } : null
}

/** What happened and who did it: the event type with the two actors ("Use tactics of violent repression · Government → Opposition"). */
export function whatLine(it) {
  const who = [it?.actor1, it?.actor2].filter(Boolean).join(' → ')
  return [it?.event_type, who].filter(Boolean).join(' · ')
}

/** The harm figures that contributed to the severity ("killed 3 · wounded 5"), only the ones that were recorded. */
export function harmLine(it) {
  return Object.entries(it?.harm || {}).filter(([, n]) => n != null).map(([k, n]) => `${k} ${n}`).join(' · ')
}

/** Goldstein scale and tone, when recorded. */
export function contextLine(it) {
  const bits = []
  if (it?.goldstein != null) bits.push(`Goldstein ${it.goldstein}`)
  if (it?.tone != null) bits.push(`tone ${it.tone}`)
  return bits.join(' · ')
}

/** Every article linked to the event (publisher, headline, link); the event's own article at least. */
export function articlesOf(it) {
  const list = Array.isArray(it?.articles) ? it.articles : []
  if (list.length) return list
  return it?.url ? [{ url: it.url, source: it.source, title: it.title, mentioned_at: null }] : []
}

/** The headline of a notified event: its own title, else what happened, else its domain. */
export function eventTitle(it, nameOf) {
  return it?.title || it?.event_type || domainText(it, nameOf)
}

/** The evidence line under one listed event: severity, agreement and how many articles / sources / mentions back it. */
export function evidenceLine(it) {
  const bits = []
  if (it.w != null) bits.push(`severity ${it.band} (${it.w})`)
  if (it.agreement != null) bits.push(`agreement ${it.agreement}`)
  const count = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`
  if (it.n_articles != null) bits.push(count(it.n_articles, 'article'))
  if (it.n_sources != null) bits.push(count(it.n_sources, 'source'))
  if (it.n_mentions != null) bits.push(count(it.n_mentions, 'mention'))
  return bits.join(' · ')
}

/** The country codes a fired alert covers: for a colour-change alert the countries of the events behind each changed cell,
 * for a taxonomy alert the countries of its events. ([] when the stored alert carries none.) */
export function entryCountries(entry) {
  const out = new Set()
  const tier = entry?.alert_type === 'tier'
  for (const it of entry?.items || []) {
    for (const e of tier ? it?.events || [] : [it]) if (e?.country) out.add(e.country)
  }
  return [...out]
}

/** The colour-change country filter: with nothing ticked every alert passes; with countries ticked a colour-change alert
 * passes when any of its events is in one of them. Taxonomy alerts are never narrowed by it. */
export function matchesColourCountries(entry, codes) {
  if (!codes?.length || entry?.alert_type !== 'tier') return true
  return entryCountries(entry).some(c => codes.includes(c))
}

/** Picker rows for the colour-change country filter: the countries that appear in a colour-change alert of `entries`, with
 * how many alerts mention each (as n_events, the count column of the shared picker), named from `names` {code: name}.
 * With `all`, every other country in `names` follows with 0, so the filter can be used before the first alert fires. */
export function colourCountryItems(entries, names = {}, { all = false } = {}) {
  const counts = new Map()
  for (const e of entries || []) {
    if (e?.alert_type !== 'tier') continue
    for (const c of entryCountries(e)) counts.set(c, (counts.get(c) || 0) + 1)
  }
  if (all) for (const code of Object.keys(names)) if (!counts.has(code)) counts.set(code, 0)
  return [...counts].map(([code, n]) => ({ code, description: names[code] || code, n_events: n }))
    .sort((a, b) => b.n_events - a.n_events || a.description.localeCompare(b.description))
}
