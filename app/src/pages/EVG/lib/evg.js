// Pure helpers for the EVG page (no React, no DOM): query building, labels, "new since" logic, honest-signal captions.

export const LANES = [
  { code: 'gdelt', label: 'GDELT' },
  { code: 'trusted', label: 'Trusted' },
  { code: 'satp', label: 'SATP' },
]

export const WINDOWS = [
  { hours: 6, label: '6 h' },
  { hours: 24, label: '24 h' },
  { hours: 72, label: '3 d' },
  { hours: 168, label: '7 d' },
  { hours: 720, label: '30 d' },
  { hours: 2160, label: '90 d' },
]

// How an item's time was resolved; the weaker ones are flagged in the UI instead of being hidden.
export const TIME_BASIS = {
  published_date: { label: 'Published date', weak: false },
  mention_time: { label: 'GDELT mention time', weak: false },
  event_dateadded: { label: 'GDELT event time', weak: false },
  dateline: { label: 'Dateline in text', weak: false },
  satp_date: { label: 'SATP record date (day only)', weak: false },
  ingest_fallback: { label: 'Arrival time only', weak: true },
}

export const LOC_LEVEL = {
  point: { label: 'Place', approx: false },
  admin1: { label: 'State/province centroid', approx: true },
  country: { label: 'Country centroid', approx: true },
  none: { label: 'No location', approx: true },
}

export const TIME_CONF = {
  good: 'Event times are real timestamps',
  mixed: 'Some item times are arrival times only',
  low: 'Mostly arrival times only',
}

export function laneLabel(code) {
  return LANES.find(l => l.code === code)?.label || code
}

/** Build the query for /api/evg/* from the page filters. Empty values are dropped; arrays become comma lists. */
export function buildQuery(params) {
  const search = new URLSearchParams()
  for (const [k, v] of Object.entries(params || {})) {
    if (v === undefined || v === null || v === '' || v === false) continue
    if (Array.isArray(v)) {
      if (!v.length) continue
      search.append(k, v.join(','))
    } else if (v === true) {
      search.append(k, '1')
    } else {
      search.append(k, String(v))
    }
  }
  const qs = search.toString()
  return qs ? `?${qs}` : ''
}

/** Severity as the UI shows it: the pipeline's 0-100 score scaled to 0-1.0 (two decimals). `sevText(46.9)` -> "0.47". */
export const sevScale = (s) => (s == null || s === '' || Number.isNaN(Number(s)) ? null : Number(s) / 100)
export const sevText = (s, digits = 2) => (sevScale(s) == null ? '–' : sevScale(s).toFixed(digits))
/** A change in severity on the same scale, with its sign: `sevDelta(17)` -> "+0.17". */
export const sevDelta = (d) => (sevScale(d) == null ? '–' : `${sevScale(d) > 0 ? '+' : sevScale(d) < 0 ? '−' : ''}${Math.abs(sevScale(d)).toFixed(2)}`)
/** The sub-line of the "Rolling severity (3-day)" tile: how many news days it averages and its change since the previous news day. */
export function rollingSub(e) {
  if (e?.sev_rolling == null) return 'no scored news day yet'
  const n = e.sev_rolling_days || 0
  if (n <= 1) return 'one news day: the score itself'
  return `${n} news days · ${sevDelta(e.sev_rolling_delta || 0)} vs the day before`
}
/** "rolling 0.36 (+0.05)" for an event reported on 2+ news days, '' otherwise (a single-day event's rolling value is its own score). */
export function rollingMeta(e) {
  if (e?.sev_rolling == null || (e.sev_rolling_days || 0) < 2) return ''
  return `rolling ${sevText(e.sev_rolling)}${e.sev_rolling_delta ? ` (${sevDelta(e.sev_rolling_delta)})` : ''}`
}

/** The severities the filter can show, in order: Normal (levels 1-2), Elevated (3), Critical (4-5). */
export const ALL_BANDS = ['green', 'yellow', 'red']
export const BAND_LABEL = { green: 'Normal', yellow: 'Elevated', red: 'Critical' }
/** A tick on a severity row: added or removed, kept in Normal, Elevated, Critical order. Unticking the last one leaves none ticked, which shows nothing. */
export function toggleBand(cur, key) {
  const on = ALL_BANDS.filter(b => (cur || []).includes(b))
  return ALL_BANDS.filter(b => (on.includes(b) ? b !== key : b === key))
}

/** Nothing can have this severity level, so a filter built on it matches no event (the API has no "none" for the severity ticks). */
const NO_LEVEL = 99
/** The source lane the API is given when no lane is ticked: no event belongs to it, so nothing is shown (an empty list would mean "no filter"). */
const NO_LANE = 'none'

/** Filters -> API params. "all lanes" is sent as no filter. */
export function filtersToParams(f) {
  const noLane = Array.isArray(f.lanes) && f.lanes.length === 0                 // nothing ticked shows nothing, not everything
  const noBand = Array.isArray(f.bands) && f.bands.length === 0
  const lanes = noLane ? [NO_LANE] : (f.lanes || []).length === LANES.length ? [] : f.lanes
  return {
    hours: f.dateFrom || f.dateTo ? undefined : f.hours,            // a From-To range replaces the window
    date_from: f.dateFrom || undefined,
    date_to: f.dateTo || undefined,
    taxa: f.taxa,                                   // ticks of the taxonomy tree (domains / topics / categories)
    lane: lanes,
    min_level: noBand ? NO_LEVEL : f.minLevel || undefined,
    bands: (f.bands || []).length && f.bands.length < ALL_BANDS.length ? f.bands : undefined,      // exactly these severities (all three = no filter; none ticked = no event, via min_level)
    country: f.countries,
    hide_low_time: f.hideLowTime,
    approx: f.pointsOnly ? '0' : undefined,
    past: f.pastMode === 'include' ? '1' : f.pastMode === 'only' ? 'only' : undefined,
    stories: f.storiesOnly,                       // only events that belong to a storyline
    q: f.q,
  }
}

/** An event is "new" if its updated_at is later than the time the viewer last looked. */
export function isNewSince(updatedAt, since) {
  if (!updatedAt || !since) return false
  return new Date(updatedAt).getTime() > new Date(since).getTime()
}

/** Share of the lane mix as sorted [{lane, n, share}] for the stacked bar. */
export function laneShares(mix) {
  const entries = Object.entries(mix || {}).filter(([, n]) => n > 0)
  const total = entries.reduce((a, [, n]) => a + n, 0)
  return entries.map(([lane, n]) => ({ lane, n, share: total ? n / total : 0 })).sort((a, b) => b.n - a.n)
}

export function tierOfLevel(level) {
  const n = Number(level)
  if (!Number.isFinite(n) || n <= 0) return 'none'
  return n >= 4 ? 'red' : n === 3 ? 'yellow' : 'green'
}

/** Hours since an ISO time (UTC or offset), or null. */
export function hoursSince(iso, now = Date.now()) {
  if (!iso) return null
  const t = new Date(iso).getTime()
  return Number.isNaN(t) ? null : (now - t) / 3.6e6
}

/** Banner text when ingestion has stopped, or null. */
export function stalledBanner(meta, format) {
  if (!meta?.ingestion_stalled) return null
  const newest = Object.values(meta.newest_ingested || {}).filter(Boolean).sort().pop()
  return newest
    ? `No new articles have arrived since ${format ? format(newest) : `${String(newest).replace('T', ' ').slice(0, 16)} UTC`}. The map shows the last data received.`
    : 'No new articles have arrived recently. The map shows the last data received.'
}

/** Caption for an event's location so approximate positions are never mistaken for exact ones. */
export function locationCaption(ev) {
  const info = LOC_LEVEL[ev?.loc_level] || LOC_LEVEL.none
  if (ev?.loc_level === 'none' || !ev?.loc_level) return 'No location found in the articles'
  const name = ev.loc_name ? `${ev.loc_name}: ` : ''
  return `${name}${info.label}${info.approx ? ' (approximate position)' : ''}`
}

/** Velocity/acceleration are signals, not accuracy: short caption used under the charts. */
export const SIGNAL_NOTE = 'Counts are articles processed by the EVG pipeline, not GDELT mentions. SATP is excluded from hourly series (date only).'

// ---------------------------------------------------------------------------------------------------- map scope (same behaviour as the S2 grid)
// Counts are drawn on the cells at S2 levels 3..8; from level 9 the cells are only tinted and the places are drawn as dots.
export const LABEL_MIN_LEVEL = 3
export const LABEL_MAX_LEVEL = 8

export const POPUP_SIZE = { w: 372, h: 360 }

export const labelOnly = (level) => level >= LABEL_MIN_LEVEL && level <= LABEL_MAX_LEVEL

/** Exact box of a cell polygon [[lat, lon] x4]. */
export function polyBox(poly) {
  const la = poly.map(p => p[0]), lo = poly.map(p => p[1])
  return { n: Math.max(...la), s: Math.min(...la), e: Math.max(...lo), w: Math.min(...lo) }
}

/**
 * Query params that scope the events/series/actors requests to the selection. The cell is sent with its exact box, as the S2 grid does
 * (its map/grid routes call the same things `cell`/`level`, which here would silently mean "no scope" -- hence ctoken/clevel).
 */
export function selectionParams(sel) {
  if (!sel) return {}
  if (sel.kind === 'cell') {
    const b = polyBox(sel.cell.poly)
    return { ctoken: sel.cell.token, clevel: sel.level, cn: b.n, cs: b.s, ce: b.e, cw: b.w }
  }
  if (sel.kind === 'location') return { lat: sel.point.lat, lon: sel.point.lon }
  if (sel.kind === 'event') return { event: sel.event_id }           // one followed event (the backend pauses the window and the rail filters)
  if (sel.kind === 'tracked') return { tracked: 1, ids: sel.ids.join(',') }   // the Tracking board's events (the backend pauses the window and the rail filters)
  if (sel.kind === 'story') return { story: sel.story_id }          // exactly the storyline's tracked events (the backend pauses the window and the rail filters)
  return {}
}

export function selectionLabel(sel) {
  if (!sel) return 'whole window'
  if (sel.kind === 'cell') return `S2 cell ${sel.cell.token}`
  if (sel.kind === 'tracked') return `tracking board · ${sel.ids.length} event${sel.ids.length === 1 ? '' : 's'}`
  if (sel.kind === 'event') return `event · ${(sel.headline || sel.event_id || '').slice(0, 80)}`
  if (sel.kind === 'story') return `storyline · ${(sel.title || sel.story_id || '').slice(0, 80)}`
  return sel.point.place ? `${sel.point.place}${sel.point.approx ? ' (approximate position)' : ''}` : `${sel.point.lat.toFixed(2)}, ${sel.point.lon.toFixed(2)}`
}

/** A cell that straddles the antimeridian has corners at about +180 and -180: lift the western ones by 360 so the polygon stays one piece. */
export function wrapPoly(poly) {
  const lons = poly.map(p => p[1])
  if (Math.max(...lons) - Math.min(...lons) <= 180) return poly
  return poly.map(([la, lo]) => [la, lo < 0 ? lo + 360 : lo])
}

/** Fill opacity of a cell: grows with the event count (log scale) and the share of critical events, as the S2 grid does. */
export function cellFillOpacity(cell) {
  const n = cell.n || 0
  const share = n ? (cell.critical_count || 0) / n : 0
  return Math.min(1, 0.3 + 0.35 * Math.min(1, Math.log10(n + 1) / 2.5) + 0.25 * share)
}

export const dotRadius = (n) => Math.max(4, Math.min(16, 4 + 2.6 * Math.log10((n || 0) + 1)))

/** "3 critical · 2 elevated · 11 events" for a cell/dot tooltip. */
export function tierBreakdown(c) {
  const parts = []
  if (c.critical_count) parts.push(`${c.critical_count} critical`)
  if (c.elevated_count) parts.push(`${c.elevated_count} elevated`)
  parts.push(`${c.n} event${c.n === 1 ? '' : 's'}`)
  return parts.join(' · ')
}

/** Keep a popup of `size` anchored near `anchor` inside `box` (all in container pixels): prefer right/below, flip when it does not fit, then clamp. */
export function placePopup(anchor, size, box, gap = 12) {
  let x = anchor.x + gap, y = anchor.y + gap
  if (x + size.w > box.w - 4) x = anchor.x - gap - size.w
  if (y + size.h > box.h - 4) y = anchor.y - gap - size.h
  return { x: Math.max(4, Math.min(x, box.w - size.w - 4)), y: Math.max(4, Math.min(y, box.h - size.h - 4)) }
}

export const LOC_SOURCE = {
  gazetteer: 'place named in the article text',
  admin1_centroid: 'state/province named in the text (centroid)',
  country_centroid: 'country named in the text (centroid)',
  gdelt_event: 'place GDELT gave the same article (mentions → events)',
  gkg_text: 'place found in the article by GDELT GKG',
  satp_hint: 'SATP record place',
  text_frame: 'place the extractor tied to an actor, cleaned (district/province)',
  text_entity: 'place tagged in the article text by the entity model',
  text_scan: 'place named in the headline or text',
}

/** 'ent:meikles_limited' -> 'Meikles limited', 'country:ZA' -> 'ZA'. */
/** 'IN' -> 'India' (the browser's own region names; the code itself when it is not a region). */
export function countryName(code) {
  try {
    return new Intl.DisplayNames(['en'], { type: 'region' }).of(String(code).toUpperCase()) || code
  } catch {
    return code
  }
}

const SMALL = new Set(['of', 'the', 'and', 'in', 'for', 'to', 'on', 'at', 'a', 'an', 'de', 'la', 'al', 'bin'])

/**
 * The name of an actor as people read it. Canonical ids carry a kind prefix ('ent:jensen_huang', 'country:IN'); the prefix and the underscores are
 * plumbing and never shown: 'Jensen Huang', 'India'. Ids without a prefix (names in another script) are shown as they are.
 */
export function actorName(a) {
  const id = typeof a === 'string' ? a : a?.id
  if (!id) return ''
  const rest = id.includes(':') ? id.slice(id.indexOf(':') + 1) : id
  if (id.startsWith('country:')) return countryName(rest)
  const words = rest.replace(/_s(?=_|$)/g, "'s").split('_').filter(Boolean)
  return words.map((w, i) => (i > 0 && SMALL.has(w) ? w : w.charAt(0).toUpperCase() + w.slice(1))).join(' ').replace(/ 's\b/g, "'s")
}

/** "A, B → C" (top two initiators, top two targets), or '' when nothing is known. */
/** An actor with its English translation when the name is in another script: 'পুলিশ (Police)'. */
export const withEnglish = (name, en) => (en && en.trim() && en.trim().toLowerCase() !== String(name).trim().toLowerCase() ? `${name} (${en})` : name)

export function actorsLine(ev) {
  const top = (list) => (list || []).slice(0, 2).map(a => withEnglish(actorName(a), ev?.actors_en?.[a?.id])).filter(Boolean).join(', ')
  const i = top(ev?.initiators), t = top(ev?.targets)
  if (i && t) return `${i} → ${t}`
  return i || (t ? `→ ${t}` : '')
}

// Domain names of the TME taxonomy (taxonomy_v41.json, tier "domain"); the codes alone (D02) say nothing to an analyst.
export const DOMAIN_NAMES = {
  D00: 'Non-relevant / Other',
  D01: 'Conflict, Coercion & Security',
  D02: 'Political, Diplomatic & Governance',
  D03: 'Economic, Trade & Infrastructure',
  D04: 'Maritime Security & Operations',
  D05: 'Military & Defence',
  D06: 'Borders, Territory & Transboundary Resources',
  D07: 'Technology, Cyber & Hybrid Security',
  D08: 'Humanitarian & Civilian Security',
  D09: 'Terrorism, Insurgency & Internal Security',
}

export const domainName = (code) => DOMAIN_NAMES[code] || ''

/** "D02 · Political, Diplomatic & Governance" (just the code when the name is unknown). */
export function domainLabel(code) {
  if (!code) return ''
  return DOMAIN_NAMES[code] ? `${code} · ${DOMAIN_NAMES[code]}` : code
}

// ---- storylines ----------------------------------------------------------------------------------------------------
// A selected storyline scopes the whole page to its tracked events. These are the pure helpers of the tracker (no React, no DOM).
const PHASE_TEXT = {
  onset: ['just started', 'only a few days of reports so far'],
  escalation: ['rising', 'the latest days are well above the earlier ones'],
  peak: ['at its busiest', 'staying near the highest level so far'],
  'de-escalation': ['cooling down', 'the latest days are well below the peak'],
  dormant: ['quiet', 'no reports for 5 days or more'],
}
export const phaseText = (phase) => {
  const t = PHASE_TEXT[phase]
  return t ? { label: phase, short: t[0], note: `${phase}: ${t[1]}` } : { label: phase || 'no phase yet', short: '', note: 'No phase has been worked out for this storyline yet.' }
}

/** How tightly the storyline's events belong together (mean link 0-1 from the grouping). A loose, large storyline is a topic cluster rather than one story. */
export function cohesion(meanLink) {
  if (meanLink == null || Number.isNaN(Number(meanLink))) return { key: 'unknown', label: 'unknown', note: 'No link strength was recorded.' }
  const v = Number(meanLink)
  if (v < 0.35) return { key: 'loose', label: 'loose', note: 'The events are only loosely related: read this as a topic cluster, not one story.' }
  if (v < 0.5) return { key: 'medium', label: 'medium', note: 'The events share actors or places, but not all of them are the same story.' }
  return { key: 'tight', label: 'tight', note: 'The events are closely related.' }
}

/** Daily rows (metrics_daily) of the storyline from its first day on, with the `t` the shared day charts expect (an IST midnight, named by its IST day). */
export function trimDaily(daily, firstDate) {
  const rows = (daily || []).map(r => ({ ...r, day: String(r.day).slice(0, 10) }))
  const from = firstDate ? String(firstDate).slice(0, 10) : (rows.find(r => (r.items || 0) > 0) || {}).day
  return rows.filter(r => !from || r.day >= from).map(r => ({ ...r, t: `${r.day}T00:00:00+05:30`, burst: Number(r.burst_state) || 0 }))
}

/** What the daily rows say now: the busiest day, the latest full day (velocity, acceleration, burst), the days in a burst, and whether the burst measure has history yet. */
export function dailySummary(rows) {
  const list = rows || []
  const full = list.filter(r => !r.partial_day)
  const latest = full.length ? full[full.length - 1] : null
  const peak = list.reduce((b, r) => ((r.items || 0) > (b?.items ?? -1) ? r : b), null)
  return {
    peak: peak && (peak.items || 0) > 0 ? { day: peak.day, items: peak.items } : null,
    latest: latest && { day: latest.day, items: latest.items || 0, velocity: latest.velocity, acceleration: latest.acceleration, burst: Number(latest.burst_state) || 0 },
    burstDays: list.filter(r => (Number(r.burst_state) || 0) >= 1).length,
    enough: list.some(r => r.insufficient_history === false),          // burst needs 5 prior days
    maxSeverity: list.reduce((m, r) => (r.severity != null && r.severity > m ? r.severity : m), 0) || null,
  }
}

/** Rows of the event timeline: each tracked event as a bar from its first to its last report, positions as 0-1 of the storyline's span. */
export function ganttRows(events) {
  const ev = (events || []).filter(e => e.first_seen)
  if (!ev.length) return { start: null, end: null, rows: [] }
  const ms = (x) => new Date(x).getTime()
  const start = Math.min(...ev.map(e => ms(e.first_seen))), end = Math.max(...ev.map(e => ms(e.last_seen || e.first_seen)))
  const span = Math.max(end - start, 1)
  return {
    start: new Date(start).toISOString(), end: new Date(end).toISOString(),
    rows: ev.map(e => {
      const a = (ms(e.first_seen) - start) / span, b = (ms(e.last_seen || e.first_seen) - start) / span
      const ed = e.event_date ? (new Date(`${e.event_date}T12:00:00+05:30`).getTime() - start) / span : null          // the event date as a tick, when it falls inside the span
      return { event_id: e.event_id, headline: e.headline, headline_en: e.headline_en, tier: e.tier, n_articles: e.n_articles || e.n_items || 1, sev_s: e.sev_s, past: !!e.past,
               x0: a, x1: Math.max(b, a), xe: ed != null && ed >= 0 && ed <= 1 ? ed : null, event_date: e.event_date, loc_name: e.loc_name, url: e.url || null, article_id: e.article_id || null }
    }),
  }
}

/** Day (YYYY-MM-DD) of an instant in a zone. */
export const dayOf = (iso, tz = 'Asia/Kolkata') => new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(iso))

/** Cumulative articles (the daily items) and cumulative events (by the day of their first report) per day: how fast the storyline built up. */
export function growthSeries(rows, events, tz = 'Asia/Kolkata', unit = 'day') {
  const firsts = (events || []).filter(e => e.first_seen).map(e => dayOf(e.first_seen, tz))
  let items = 0
  let prevEvents = 0
  return (rows || []).map(r => {
    items += r.items || 0
    const end = nextBucketStart(String(r.day).slice(0, 10), unit)                 // the events that first reported before the next bucket began
    const cumEvents = firsts.filter(d => d < end).length
    const out = { ...r, cum_items: items, cum_events: cumEvents, new_events: cumEvents - prevEvents }      // new_events: the events that first reported in this day / week / month
    prevEvents = cumEvents
    return out
  })
}

// ---- event tracking ------------------------------------------------------------------------------------------------
// States are measured from the END OF THE DATA (a stalled feed must not make everything quiet); they are heuristics with no accuracy figure.
export const TRACK_STATE = {
  new: { label: 'new', note: 'first reported within the last 24 hours of data' },
  growing: { label: 'growing', note: 'more articles in the last 24 hours than in the 24 hours before' },
  steady: { label: 'steady', note: 'as many articles in the last 24 hours as in the 24 hours before' },
  cooling: { label: 'cooling', note: 'fewer articles in the last 24 hours than in the 24 hours before' },
  quiet: { label: 'quiet', note: 'no new article in the last 24 hours of data' },
  single: { label: 'single article', note: 'one article so far: there is nothing to track yet' },
}
export const trackState = (s) => TRACK_STATE[s] || { label: s || '–', note: '' }
export const TRACK_STATES = ['new', 'growing', 'steady', 'cooling', 'quiet']
export const TRACK_SORTS = [['growth', 'fastest growing'], ['articles', 'most articles'], ['outlets', 'most outlets'], ['severity', 'severity rising (3-day)'], ['recent', 'newest article'], ['longest', 'longest-running']]
export const TRACK_SPANS = [['all', 'all time'], ['1', 'last 24 h'], ['7', 'last 7 days'], ['30', 'last 30 days'], ['90', 'last 90 days']]
/** '12 days' / '5 h': how long an event has been running (first to last article). */
export const lifeText = (days) => { const d = Number(days) || 0; return d < 1 ? `${Math.max(1, Math.round(d * 24))} h` : d < 14 ? `${Math.round(d * 10) / 10} days` : d < 70 ? `${Math.round(d / 7)} weeks` : `${Math.round(d / 30)} months` }

/** The points of a tiny trend line ("x,y x,y ..."): values left to right in a w x h box, the tallest value at the top. '' when there is nothing to draw. */
export function sparkPoints(values, w = 84, h = 20, pad = 2) {
  const v = (values || []).map(x => Number(x) || 0)
  if (!v.length) return ''
  const max = Math.max(...v, 1)
  return v.map((x, i) => `${(v.length > 1 ? pad + (w - 2 * pad) * (i / (v.length - 1)) : w / 2).toFixed(1)},${(h - pad - (h - 2 * pad) * (x / max)).toFixed(1)}`).join(' ')
}

/** How many articles an event gained since the viewer last looked at it (null: never looked). */
export function changedSince(ev, seen) {
  if (!seen || seen.n_articles == null) return null
  return Math.max(0, (ev?.n_articles || 0) - seen.n_articles)
}

/** '+2 h 10 min' after the first report; 'same time' for under a minute. */
export function delayText(seconds) {
  if (seconds == null) return ''
  if (seconds < 60) return 'same time'
  const m = Math.round(seconds / 60)
  if (m < 60) return `+${m} min`
  const h = Math.floor(m / 60), r = m % 60
  if (h < 48) return `+${h} h${r ? ` ${r} min` : ''}`
  return `+${Math.round(h / 24)} days`
}

/** Running totals per hour of the event's life: articles (from the hourly series) and outlets (each counted from the hour it first reported). */
export function cumulativeSeries(buckets, outlets, bucketHours = 1) {
  const firsts = (outlets || []).map(o => (o.first_at ? new Date(o.first_at).getTime() : null)).filter(t => t != null)
  let arts = 0
  return (buckets || []).map(b => {
    arts += b.articles || 0
    const end = new Date(b.t).getTime() + bucketHours * 3600e3
    return { t: b.t, cum_articles: arts, cum_outlets: firsts.filter(t => t < end).length }
  })
}

// ---- trend-adjusted severity (display only) ---------------------------------------------------------------------------------------------------------------
/** The most the trend can move the score, in points (0-100 scale). */
export const TREND_MAX_POINTS = 15
const dayAdd = (key, n) => { const [y, m, d] = String(key).slice(0, 10).split('-').map(Number); return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10) }
const clip = (v, lo, hi) => Math.max(lo, Math.min(hi, v))
// how much faster (+) or slower (-) the last 2 days run than the 3 days before them, -1..+1 (a quiet day is 0; +0.5 keeps the first days from exploding)
const paceChange = (perDay, day) => {
  const sum = (from, to) => { let s = 0; for (let k = from; k <= to; k++) s += perDay[dayAdd(day, -k)] || 0; return s }
  const now = sum(0, 1) / 2, before = sum(2, 4) / 3
  return clip(Math.log2((now + 0.5) / (before + 0.5)) / 2, -1, 1)
}

/**
 * The severity of an event along its news days with the trend taken into account: it rises when the event is gaining days, articles and outlets and its
 * latest severity is above its recent (3-day rolling) average, and falls when it is cooling. NOT the rolling mean itself (a mean lags a rising event and would
 * lower it): the adjustment is momentum (latest severity minus the rolling mean) plus the pace of articles and outlets, scaled by how much evidence there is, at most
 * +-TREND_MAX_POINTS. Needs 2 news days, 3 articles and 2 outlets, otherwise the value is the raw severity (weight 0): a thin event is never boosted.
 * Display only (the stored severity is not changed). Computed per IST news day from data up to that day, so it does not depend on when it is viewed.
 *   daily: [{day, sev, at, rolling}] (`severity_daily`), byDay: [{day, articles, outlets}] (`by_day`), outletTimeline: [{first_at}] (`outlet_timeline`).
 * Returns [{day, at, sev, adjusted, adj, w, ms, mv, days, articles, outlets}] (sev / adjusted on the 0-100 scale).
 */
export function trendAdjustedSeries(daily, byDay, outletTimeline) {
  const art = {}, out = {}
  for (const r of byDay || []) { art[r.day] = r.articles || 0; out[r.day] = r.outlets || 0 }
  const firsts = (outletTimeline || []).map(o => (o.first_at ? new Date(o.first_at).getTime() : null)).filter(t => t != null)
  return (daily || []).map((r, i) => {
    const articles = Object.entries(art).reduce((a, [day, n]) => a + (day <= r.day ? n : 0), 0)
    const endMs = new Date(`${dayAdd(r.day, 1)}T00:00:00+05:30`).getTime()
    const outlets = firsts.filter(t => t < endMs).length
    return trendStep({ day: r.day, at: r.at, sev: Number(r.sev), roll: r.rolling == null ? null : Number(r.rolling), days: i + 1, articles, outlets, art, out })
  })
}

/** The shared step: one news day's plain severity -> its trend-adjusted one (see trendAdjustedSeries for the rule). `art` / `out` = articles / outlets per calendar day. */
function trendStep({ day, at, sev, roll, days, articles, outlets, art, out }) {
  const r0 = roll == null ? sev : roll
  const enough = days >= 2 && articles >= 3 && outlets >= 2
  const w = enough ? Math.min(1, days / 5) * Math.min(1, articles / 6) * Math.min(1, outlets / 3) : 0
  const ms = sev - r0
  const mv = (paceChange(art, day) + paceChange(out, day)) / 2
  const adj = w ? clip(w * (0.5 * ms + 0.5 * TREND_MAX_POINTS * mv), -TREND_MAX_POINTS, TREND_MAX_POINTS) : 0
  return { day, at, sev, adjusted: clip(sev + adj, 0, 100), adj, w, ms, mv, days, articles, outlets }
}

/**
 * The same trend-adjusted severity for a STORYLINE, from its daily metric rows (`rows`: {day, items = articles, unique_sources = outlets, severity = the highest
 * severity among its events that day, partial_day}). Only completed days count (an unfinished day would look like a cooling storyline). The plain value of a day is that
 * highest severity; the rolling mean is over the last 3 scored days; the storyline's evidence is its running articles and outlets (outlets: the daily distinct outlets
 * added up, never more than `totalOutlets`, the storyline's real distinct total, because the daily rows cannot say which outlets repeat).
 * Returns [{day, at, sev, adjusted, adj, w, ms, mv, days, articles, outlets}] for the days that have a severity.
 */
export function trendAdjustedStory(rows, totalOutlets) {
  const done = (rows || []).filter(r => !r.partial_day && r.day)
  const art = {}, out = {}
  for (const r of done) { art[String(r.day).slice(0, 10)] = r.items || 0; out[String(r.day).slice(0, 10)] = r.unique_sources || 0 }
  let cumA = 0, cumO = 0
  const scored = [], res = []
  for (const r of done) {
    const day = String(r.day).slice(0, 10)
    cumA += r.items || 0
    cumO += r.unique_sources || 0
    if (r.severity == null) continue
    scored.push(Number(r.severity))
    const last = scored.slice(-3)
    res.push(trendStep({ day, at: `${day}T23:59:59+05:30`, sev: Number(r.severity), roll: last.reduce((a, b) => a + b, 0) / last.length, days: scored.length, articles: cumA, outlets: totalOutlets != null ? Math.min(cumO, totalOutlets) : cumO, art, out }))
  }
  return res
}

/**
 * What each bucket (hour, day, week, month) brought on its own, NOT running totals: the distinct articles reported in it and the distinct outlets
 * (sites) those articles came from. Built from the event's items (`event_time`, `url`, `article_id`) so it fits any bucket size; buckets are the
 * series' own (`t` = bucket start), an item belongs to the bucket whose [t, t + bucketHours) holds its time.
 */
export function periodSeries(buckets, items, bucketHours = 1) {
  const span = bucketHours * 3600e3
  const timed = (items || []).map(it => ({ t: it.event_time ? new Date(it.event_time).getTime() : null, art: it.article_id || it.item_uid, host: hostOfUrl(it.url) })).filter(x => x.t != null && !Number.isNaN(x.t))
  return (buckets || []).map(b => {
    const from = new Date(b.t).getTime(), to = from + span
    const inside = timed.filter(x => x.t >= from && x.t < to)
    return { t: b.t, articles: new Set(inside.map(x => x.art)).size, outlets: new Set(inside.map(x => x.host).filter(Boolean)).size }
  })
}
const hostOfUrl = (url) => { try { return new URL(url).hostname.replace(/^www\./, '') } catch { return '' } }

// ---- tracking across days, weeks and months ------------------------------------------------------------------------------
export const BUCKET_CHOICES = [['auto', 'Auto'], ['hour', 'Hour'], ['day', 'Day'], ['week', 'Week'], ['month', 'Month']]
export const BUCKET_HOURS = { hour: 1, day: 24, week: 168, month: 720 }
const UNIT_WORD = { hour: 'hour', day: 'day', week: 'week', month: 'month' }
export const unitWord = (b) => UNIT_WORD[b] || 'hour'

/** The bucket that suits a life span: hours for a short event, days for weeks, weeks for months, months beyond. */
export function autoBucket(spanDays) {
  const d = Number(spanDays) || 0
  return d <= 2 ? 'hour' : d <= 45 ? 'day' : d <= 200 ? 'week' : 'month'
}

/** Why a bucket is thin (or null): a weekly view needs two weeks of life, a monthly one two months. */
export function bucketNote(bucket, spanDays) {
  const d = Number(spanDays) || 0
  if (bucket === 'week' && d < 14) return `a weekly view needs at least two weeks of data; this one spans ${d < 1 ? 'under a day' : `${Math.round(d)} day${Math.round(d) === 1 ? '' : 's'}`}`
  if (bucket === 'month' && d < 60) return `a monthly view needs at least two months of data; this one spans ${d < 1 ? 'under a day' : `${Math.round(d)} day${Math.round(d) === 1 ? '' : 's'}`}`
  if (bucket === 'day' && d < 2) return 'a daily view of a one-day life is a single bar; the hourly view shows more'
  return null
}

const dayMs = 86400e3
const toDay = (ms) => new Date(ms).toISOString().slice(0, 10)
const fromDay = (day) => new Date(`${day}T00:00:00Z`).getTime()
/** The first day of the week (Monday) or month a YYYY-MM-DD day falls in. */
export function bucketStart(day, unit) {
  if (unit === 'month') return `${day.slice(0, 7)}-01`
  if (unit === 'week') { const ms = fromDay(day); return toDay(ms - ((new Date(ms).getUTCDay() + 6) % 7) * dayMs) }
  return day
}
export function nextBucketStart(start, unit) {
  if (unit === 'week') return toDay(fromDay(start) + 7 * dayMs)
  if (unit === 'month') { const [y, m] = start.split('-').map(Number); return m === 12 ? `${y + 1}-01-01` : `${y}-${String(m + 1).padStart(2, '0')}-01` }
  return toDay(fromDay(start) + dayMs)
}

/**
 * Daily rows (metrics_daily, trimmed) rolled up into weeks or months: articles are summed, outlets / severity / burst take the largest of the bucket, a bucket is partial when
 * any of its days is, and velocity and acceleration are the differences of the bucket totals (the daily smoothing does not carry over). Every bucket between the first and
 * the last is present, empty ones with zero. `unit` 'day' returns the rows as they are.
 */
export function rollup(rows, unit) {
  const list = (rows || []).filter(r => r.day)
  if (unit === 'day' || !list.length) return list
  const by = new Map()
  for (const r of list) {
    const k = bucketStart(String(r.day).slice(0, 10), unit)
    const b = by.get(k) || { day: k, items: 0, unique_sources: 0, severity: null, burst: 0, burst_state: '0', partial_day: false, insufficient_history: true, killed_daily: 0 }
    b.items += r.items || 0
    b.unique_sources = Math.max(b.unique_sources, r.unique_sources || 0)
    b.severity = r.severity != null ? Math.max(b.severity ?? 0, r.severity) : b.severity
    b.burst = Math.max(b.burst, Number(r.burst_state) || 0)
    b.partial_day = b.partial_day || !!r.partial_day
    b.insufficient_history = b.insufficient_history && r.insufficient_history !== false
    b.killed_daily += r.killed_daily || 0
    by.set(k, b)
  }
  const keys = [...by.keys()].sort()
  const out = []
  for (let k = keys[0]; k <= keys[keys.length - 1]; k = nextBucketStart(k, unit)) out.push(by.get(k) || { day: k, items: 0, unique_sources: 0, severity: null, burst: 0, partial_day: false, insufficient_history: true, killed_daily: 0 })
  const vel = out.map((b, i) => (i === 0 ? null : b.items - out[i - 1].items))
  return out.map((b, i) => ({ ...b, burst_state: String(b.burst), t: `${b.day}T00:00:00+05:30`, velocity: vel[i], acceleration: i < 2 ? null : vel[i] - vel[i - 1] }))
}

/** Series buckets (`series?bucket=`) in the shape the day charts draw: articles per bucket, burst by z-score, velocity and acceleration as given. */
export function bucketRows(buckets) {
  return (buckets || []).map(b => ({
    ...b, day: String(b.t).slice(0, 10), items: b.articles ?? b.n ?? 0, unique_sources: null, severity: null, burst: (b.burst_z ?? 0) >= 2 ? 1 : 0,
    velocity: b.vel ?? null, acceleration: b.acc ?? null, partial_day: false, insufficient_history: false,
  }))
}

// ---- past events ---------------------------------------------------------------------------------------------------
// An event whose text refers to a day more than 60 days before the reports (a trial about a February killing) is a past event: labelled with that day,
// kept out of the current list, counts and map unless "include past events" is on, and never a colour on the map.
export const dmy = (iso) => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || ''); return m ? `${m[3]}/${m[2]}/${m[1]}` : '' }
/** 'dd/mm/yyyy (from the content | publish date)': the event date and where it came from. */
export const eventDateText = (ev) => (ev?.event_date ? `${dmy(ev.event_date)} (${ev.event_date_basis === 'text' ? 'from the content' : 'publish date'})` : null)
export const pastLabel = (ev) => (ev?.past ? `past event${ev.ref_date ? ` · refers to ${dmy(ev.ref_date)}` : ''}` : null)
export const PAST_NOTE = 'The text refers to a date more than 60 days before it was reported, so it is not current news. It is left out of the map, the counts and the default list.'

// ---- casualty wording ----------------------------------------------------------------------------------------------
// One stored figure per kind: `killed` holds people killed, died or counted in a death toll. In a humanitarian event (D08: outbreaks, floods, hunger) those are
// deaths, not killings, so the label follows the domain; injuries get their own badge.
export const deathWord = (domain) => (domain === 'D08' ? 'deaths' : 'killed')
const thousands = (n) => Number(n).toLocaleString('en-US')
const TOTAL_NOTE = 'A running total given by the article (an outbreak, a year, a whole conflict), not only the deaths of this event.'
export function casualtyBadges(ev) {
  const out = []
  if (ev?.killed) out.push({ key: 'killed', text: `${thousands(ev.killed)} ${deathWord(ev.primary_domain)}${ev.killed_total ? ' (total)' : ''}`, title: ev.killed_total ? TOTAL_NOTE : undefined })
  if (ev?.injured) out.push({ key: 'injured', text: `${thousands(ev.injured)} injured` })
  return out
}
export function casualtyLine(ev) {
  if (ev?.killed == null && ev?.injured == null) return 'none stated'
  return `${deathWord(ev.primary_domain)} ${ev.killed == null ? '–' : thousands(ev.killed) + (ev.killed_total ? ' (total)' : '')} · injured ${ev.injured == null ? '–' : thousands(ev.injured)}`
}

// ---- activity trend in plain words ---------------------------------------------------------------------------------
// Hourly buckets (K = 1): every figure belongs to the hour it is drawn at, so an event shows up in the same hour in all three charts.
//   level        = items in the last full hour
//   velocity     = items this hour minus items the hour before (more or fewer than an hour ago)
//   acceleration = velocity this hour minus the velocity the hour before (is the change getting bigger or smaller)
// K can be raised (3 = average of three hours against the three before): smoother, but each bar then lags the hour it describes by K-1 hours.
export const ACTIVITY_K = 1
const mean = (xs) => xs.reduce((a, b) => a + b, 0) / (xs.length || 1)
export const trendNumber = (v) => (v == null ? '–' : (Math.round(v * 10) / 10).toString())
const signed = (v) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${trendNumber(Math.abs(v))}`

export function activityTrend(buckets, k = ACTIVITY_K) {
  const all = (buckets || []).map(b => Number(b.n) || 0)
  const partial = all.length > 3 * k          // the newest hour is normally still filling, so it is left out of the figures
  const ns = partial ? all.slice(0, -1) : all
  const N = ns.length
  const smooth = ns.map((_, i) => (i >= k - 1 ? mean(ns.slice(i - k + 1, i + 1)) : null))
  const trend = ns.map((_, i) => (i >= 2 * k - 1 ? smooth[i] - smooth[i - k] : null))
  const pad = (xs) => (partial ? [...xs, null] : xs)
  const accSeries = trend.map((v, i) => (v != null && i - k >= 0 && trend[i - k] != null ? v - trend[i - k] : null))
  const base = { k, partial, smooth: pad(smooth), trendSeries: pad(trend), accelSeries: pad(accSeries), level: null, trend: null, accel: null }
  const v = N ? trend[N - 1] : null
  if (v == null) return { ...base, status: { key: 'none', tone: 'flat', label: 'Not enough hours yet', sentence: `At least ${2 * k + 1} hours of data are needed to show a trend.` } }
  const level = smooth[N - 1]
  const vPrev = N - 1 - k >= 0 ? trend[N - 1 - k] : null
  const a = vPrev == null ? null : v - vPrev
  const eps = Math.max(0.5, 0.1 * Math.max(level, 1))
  let key, tone, label
  if (Math.abs(v) < eps) { key = 'steady'; tone = 'flat'; label = 'Steady' }
  else if (v > 0) {
    tone = 'hot'
    if (a != null && a >= eps) { key = 'hot_faster'; label = 'Heating up, and gaining speed' }
    else if (a != null && a <= -eps) { key = 'hot_easing'; label = 'Heating up, but the rise is easing' }
    else { key = 'hot_steady'; label = 'Heating up, at a steady pace' }
  } else {
    tone = 'cool'
    if (a != null && a <= -eps) { key = 'cool_faster'; label = 'Cooling down, and dropping faster' }
    else if (a != null && a >= eps) { key = 'cool_easing'; label = 'Cooling down, but levelling off' }
    else { key = 'cool_steady'; label = 'Cooling down, at a steady pace' }
  }
  const back = k === 1 ? 'the hour before' : `the ${k} hours before`
  const span = k === 1 ? 'the last full hour' : `the last ${k} full hours`
  const sentence = `Velocity ${signed(v)}: ${trendNumber(level)} item${Math.abs(level - 1) < 0.05 ? '' : 's'} ${k === 1 ? 'in' : 'per hour over'} ${span}, ${Math.abs(v) < eps ? 'about the same as' : `${trendNumber(Math.abs(v))} ${v > 0 ? 'more' : 'fewer'}${k === 1 ? '' : ' per hour'} than`} ${back}.`
    + (a == null ? '' : ` Acceleration ${signed(a)}: ${Math.abs(a) < eps ? 'velocity is about the same as' : `velocity ${a > 0 ? 'rose' : 'fell'} by ${trendNumber(Math.abs(a))} per hour compared with`} ${k === 1 ? 'the hour before' : `${k} hours ago`}.`)
  return { ...base, level, trend: v, accel: a, status: { key, tone, label, sentence }, signed }
}


/** When a run's news happened, as opposed to when the worker processed it: the times of the articles the run added, else the end of the data the run read, else its own time.
 *  -> {from, to, processed, lag}: `processed` (the run's wall-clock time) is only set when it is more than `lagHours` after the news (a backfill of old news). */
export function runNewsTime(t, lagHours = 2) {
  const news = t?.news_to || t?.data_to || t?.ts || null
  const from = t?.news_from || t?.news_to || t?.data_to || t?.ts || null
  const lag = t?.ts && news ? (new Date(t.ts).getTime() - new Date(news).getTime()) / 3600e3 : 0
  return { from, to: news, processed: lag > lagHours ? t.ts : null, lag }
}

/** The time a run is drawn at on a chart: the end of the data it read (live runs: about the run's own time). */
export const runDataTime = (t) => t?.data_to || t?.news_to || t?.ts || null


// ---- highlighting the part of an article that belongs to a filter or an event ------------------------------------------------------
/** Does a passage (an item of the article with its own domain / topic / category) fall under a ticked taxonomy code (a domain 'D04', a topic 'D04.T05' or a category 'D04.T05.C01')? */
export function passageInCodes(p, codes) {
  if (!p || !(codes || []).length) return false
  return [p.category_id, p.topic_id, p.domain].some(v => v && codes.some(c => v === c || v.startsWith(c + '.')))
}

/** The passages to highlight for ONE event in the validation reader: those tied to the event, or (none is) those of the same domain. D00 (non-relevant / other) is never highlighted,
 *  neither as the event's domain nor as a passage's. -> {passages: all passages that may be drawn (no D00), hits: the ones to highlight} */
export function highlightPassages(passages, eventId, domain) {
  const all = (passages || []).filter(p => p && p.domain && p.domain !== 'D00')
  if (!domain || domain === 'D00') return { passages: all, hits: [] }
  const own = all.filter(p => p.event_id === eventId && p.domain === domain)
  return { passages: all, hits: own.length ? own : all.filter(p => p.domain === domain) }
}

/** The text cut into [{text, passage|null, hit}] along the passages (offsets into the text, in text order). `hitFn(passage)` says which ones to highlight. Overlaps are trimmed. */
export function highlightSegments(text, passages, hitFn) {
  const out = []
  let cur = 0
  for (const p of passages || []) {
    const start = Math.max(p.start, cur)
    const end = Math.min(p.end, text.length)
    if (end <= start) continue
    if (start > cur) out.push({ text: text.slice(cur, start), passage: null, hit: false })
    out.push({ text: text.slice(start, end), passage: p, hit: !!hitFn(p) })
    cur = end
  }
  if (cur < text.length) out.push({ text: text.slice(cur), passage: null, hit: false })
  return out
}

/** [start, end) of each blank-line-separated paragraph. */
export function paragraphRanges(text) {
  const out = []
  let start = 0
  const re = /\n\s*\n/g
  let m
  while ((m = re.exec(text)) !== null) { out.push([start, m.index]); start = m.index + m[0].length }
  out.push([start, text.length])
  return out
}

/** The paragraphs of an English translation that match the highlighted passages of the original: possible only when both have the same number of paragraphs (the translation keeps
 *  them). -> {paragraphs, hit: Set of paragraph indexes} or null when the paragraphs cannot be matched one to one. */
export function translationHits(original, translation, passages, hitFn) {
  const paragraphs = String(translation || '').split(/\n\s*\n/)
  const ranges = paragraphRanges(original || '')
  if (!translation || ranges.length !== paragraphs.length) return null
  const hit = new Set()
  ranges.forEach(([s, e], i) => { if ((passages || []).some(p => hitFn(p) && p.start < e && p.end > s)) hit.add(i) })
  return { paragraphs, hit }
}
