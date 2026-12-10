// Pure logic for the article-validation drawer (no React): step gating, the weighted-severity preview, and
// the request payloads. The server enforces the same gating (backend/validation_backend/store.py).
import { GOLDSTEIN_BY_CODE } from './goldsteinMap.js'
import { chosenHow, parseCoordinate } from './placeSearch.js'

export const STEPS = [
  { id: 'relevance', n: 1, label: 'Relevance' },
  { id: 'location', n: 2, label: 'Location' },
  { id: 'taxonomy', n: 3, label: 'Taxonomy' },
  { id: 'severity', n: 4, label: 'Entities' },
  { id: 'review', n: 5, label: 'Review' },
]

export const METRIC_NUMBERS = [
  'goldsteinscale', 'quadclass', 'cas_kill', 'cas_wound', 'cas_arrest', 'cas_affect', 'n_mentions', 'tone_mean',
]
export const METRIC_TEXTS = ['actor1code', 'actor2code', 'actor1_name', 'actor2_name', 'eventcode']

// Weighted-mode severity, mirroring SEV_EXPR in backend/s2grid_backend/service.py (alpha/beta/gamma and the
// casualty ceiling). This is an ESTIMATE: the production score (hybrid w, tmc v1.3) is computed by a pipeline
// that is not part of this app, so the drawer never presents this as the stored value.
export const ALPHA = 0.3
export const BETA = 0.2
export const GAMMA = 0.5
export const CAS_LOG_DENOM = Math.log(1001)
export const WEIGHTED_CUTS = { yellow: 0.34, red: 0.67 }

const QUAD_WEIGHT = { 4: 1.0, 3: 0.6, 2: 0.1 }

const num = v => (v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? null : Number(v))

/**
 * The weighted score broken into the parts the formula adds up, so the drawer can show the calculation:
 *   score = ALPHA * max(0, -goldstein)/10  +  BETA * quadWeight  +  GAMMA * min(1, casLog / ln(1001))
 *   casLog = ln(1+killed) + 0.5 ln(1+wounded) + 0.25 ln(1+arrested) + 0.1 ln(1+affected)
 * With no casualty reading at all, the first two terms are divided by (ALPHA + BETA) instead.
 */
export const CASUALTY_COEF = [
  ['cas_kill', 'Killed', 1],
  ['cas_wound', 'Wounded', 0.5],
  ['cas_arrest', 'Arrested', 0.25],
  ['cas_affect', 'Affected', 0.1],
]

export function severityBreakdown(m = {}) {
  const goldstein = num(m.goldsteinscale)
  const quad = num(m.quadclass)
  const goldTerm = Math.max(0, -(goldstein ?? 0)) / 10
  const quadTerm = QUAD_WEIGHT[quad] ?? 0
  const casualties = CASUALTY_COEF.map(([key, label, coef]) => {
    const n = num(m[key])
    return { key, label, coef, n, term: n === null ? 0 : coef * Math.log(1 + n) }
  })
  const hasCasualty = casualties.some(c => c.n !== null)
  const casLog = casualties.reduce((sum, c) => sum + c.term, 0)
  const casTerm = Math.min(1, casLog / CAS_LOG_DENOM)
  const rescale = !hasCasualty
  const parts = [
    { key: 'goldstein', label: 'Goldstein scale', weight: ALPHA, raw: goldTerm, how: 'max(0, −Goldstein) ÷ 10', input: goldstein },
    { key: 'quad', label: 'Quad class', weight: BETA, raw: quadTerm, how: '4 → 1.0 · 3 → 0.6 · 2 → 0.1 · else 0', input: quad },
    { key: 'casualties', label: 'Casualties', weight: GAMMA, raw: casTerm, how: 'min(1, casualty log ÷ ln 1001)', input: null, skipped: rescale },
  ].map(part => ({
    ...part,
    // Without casualty readings the two remaining terms are rescaled to fill [0, 1].
    contribution: part.skipped ? 0 : (part.weight * part.raw) / (rescale ? ALPHA + BETA : 1),
  }))
  const total = clamp01(parts.reduce((sum, p) => sum + p.contribution, 0))
  return { parts, casualties, casLog, hasCasualty, rescale, total }
}

export const weightedSeverity = m => severityBreakdown(m).total

function clamp01(x) {
  return Math.min(1, Math.max(0, x))
}

export function bandFor(w, cuts = WEIGHTED_CUTS) {
  if (w === null || w === undefined || Number.isNaN(Number(w))) return ''
  if (w >= cuts.red) return 'red'
  if (w >= cuts.yellow) return 'yellow'
  return 'green'
}

/**
 * What a Goldstein value means for one event, for display next to the score: where it sits on the -10..+10 scale, the
 * app's own band for it (service.py: below -2 conflictual, above +2 cooperative, in between neutral), this event's
 * CAMEO code and name, and every named event type that carries the same value (from lib/goldsteinMap.js, which is exact:
 * Goldstein is fixed per event code). Returns null when the event has no Goldstein value.
 */
const goldsteinBand = r => (r < -2
  ? { id: 'conflictual', label: 'Conflictual', range: 'below −2' }
  : r > 2
    ? { id: 'cooperative', label: 'Cooperative', range: 'above +2' }
    : { id: 'neutral', label: 'Neutral / mixed', range: '−2 to +2' })

const roundG = v => Math.round(v * 10) / 10

/** The event types (named ones only) that carry one Goldstein value, in code order. */
function eventTypesAt(r) {
  return Object.entries(GOLDSTEIN_BY_CODE)
    .filter(([, [g, name]]) => g === r && name)
    .map(([code, [, name]]) => ({ code, name }))
}

/**
 * The values an analyst can pick: every Goldstein value some event type carries, low to high, each with its band and
 * the number of event types behind it. `extra` (the value recorded on the event) is included when no type carries it.
 */
export function goldsteinOptions(extra = null) {
  const values = new Set(Object.values(GOLDSTEIN_BY_CODE).map(([g]) => g))
  const e = num(extra)
  if (e !== null) values.add(roundG(e))
  return [...values].sort((a, b) => a - b).map(value => ({
    value, band: goldsteinBand(value), count: eventTypesAt(value).length,
  }))
}

export const GOLD_MIN = -10
export const GOLD_MAX = 10

/** A position along the bar (0 = left end, 1 = right end, clamped) as a Goldstein value on the -10..+10 scale. */
export function goldFromFraction(f) {
  const x = Number.isFinite(f) ? Math.min(1, Math.max(0, f)) : 0.5
  return GOLD_MIN + (GOLD_MAX - GOLD_MIN) * x
}

/** The value an event type actually carries that is closest to `raw`: dragging the marker snaps to real values. */
export function snapGoldstein(raw, options) {
  if (!options.length) return null
  return options.reduce((best, o) => (Math.abs(o.value - raw) < Math.abs(best.value - raw) ? o : best), options[0]).value
}

/** The next value to the left (dir -1) or right (+1) of `current`; 'first' / 'last' jump to the ends. Used by the keyboard. */
export function stepGoldstein(options, current, dir) {
  if (!options.length) return null
  if (dir === 'first') return options[0].value
  if (dir === 'last') return options[options.length - 1].value
  const cur = num(current)
  if (cur === null) return snapGoldstein(0, options)
  const i = options.findIndex(o => o.value >= roundG(cur) - 1e-9)
  const at = i === -1 ? options.length - 1 : i
  const next = Math.min(options.length - 1, Math.max(0, at + (dir > 0 ? (options[at].value > roundG(cur) + 1e-9 ? 0 : 1) : -1)))
  return options[next].value
}

export function goldsteinContext(value, eventcode, fallbackName = '') {
  const v = num(value)
  if (v === null) return null
  const r = roundG(v)
  const code = eventcode === null || eventcode === undefined ? '' : String(eventcode)
  const band = goldsteinBand(r)
  const same = eventTypesAt(r)
  return {
    value: r,
    band,
    position: Math.min(1, Math.max(0, (r + 10) / 20)),
    thisEvent: { code, name: GOLDSTEIN_BY_CODE[code]?.[1] || fallbackName || '' },
    same,
  }
}

/** The editable severity inputs of one popup/event row, as strings for form fields. */
export function metricsFromEvent(ev = {}) {
  const out = {}
  for (const k of METRIC_NUMBERS) out[k] = ev[k] === null || ev[k] === undefined ? '' : String(ev[k])
  for (const k of METRIC_TEXTS) out[k] = ev[k] === null || ev[k] === undefined ? '' : String(ev[k])
  return out
}

/** Form strings -> numbers/nulls the API takes. Returns { value, errors: {field: msg} }. */
export function parseMetrics(strings = {}) {
  const value = {}
  const errors = {}
  for (const k of METRIC_NUMBERS) {
    const raw = String(strings[k] ?? '').trim()
    if (raw === '') { value[k] = null; continue }
    const n = Number(raw)
    if (!Number.isFinite(n)) { errors[k] = 'must be a number'; continue }
    if (k.startsWith('cas_') && n < 0) { errors[k] = 'cannot be negative'; continue }
    if (k === 'goldsteinscale' && (n < -10 || n > 10)) { errors[k] = 'between -10 and 10'; continue }
    if (k === 'quadclass' && ![1, 2, 3, 4].includes(n)) { errors[k] = 'must be 1, 2, 3 or 4'; continue }
    value[k] = n
  }
  for (const k of METRIC_TEXTS) value[k] = String(strings[k] ?? '').trim()
  return { value, errors }
}

export function metricsChanged(a, b) {
  const keys = [...METRIC_NUMBERS, ...METRIC_TEXTS]
  return keys.some(k => String(a?.[k] ?? '').trim() !== String(b?.[k] ?? '').trim())
}

/** A saved row counts as a finished review (the popup's ✓): submitted in full, or rejected as not relevant. */
export function isFinished(row) {
  return Boolean(row) && (row.relevance === 'not_relevant' || (row.completed_step ?? 0) >= 5)
}

/** The steps this draft needs: a not-relevant article skips straight from relevance to review. */
export function visibleSteps(draft) {
  return draft?.relevance === 'not_relevant' ? STEPS.filter(s => s.id === 'relevance' || s.id === 'review') : STEPS
}

/** Per visible step: is it valid as drafted, and may it be opened (every earlier step valid). */
export function stepsStatus(draft) {
  let open = true
  return visibleSteps(draft).map((s, i) => {
    const valid = s.id === 'review' ? true : validateStep(s.id, draft).ok
    const row = { ...s, index: i, valid, unlocked: open }
    open = open && valid
    return row
  })
}

/** Steps that stop the final save: every visible step before review that is not valid yet. */
export function reviewProblems(draft) {
  return stepsStatus(draft).filter(s => s.id !== 'review' && !s.valid).map(s => ({ id: s.id, label: s.label, errors: validateStep(s.id, draft).errors }))
}

/** Where the drawer opens: a finished review opens on the summary, anything else at the start. */
export function initialStep(saved) {
  return isFinished(saved) ? 'review' : 'relevance'
}

/** Draft form state from a saved server row + the event it was opened on. */
export function draftFromSaved(saved, ev) {
  const original = metricsFromEvent(ev)
  const edited = saved?.metrics_edited
  const metrics = { ...original }
  if (edited) {
    for (const k of [...METRIC_NUMBERS, ...METRIC_TEXTS]) {
      if (edited[k] !== undefined) metrics[k] = edited[k] === null ? '' : String(edited[k])
    }
  }
  const loc = saved?.location_corrected || {}
  return {
    relevance: saved?.relevance || '',
    relevanceReason: saved?.relevance_reason || '',
    locationOk: saved?.location_ok ?? null,
    loc: {
      place: loc.place || '',
      country: loc.country || '',
      lat: loc.lat === null || loc.lat === undefined ? '' : String(loc.lat),
      lon: loc.lon === null || loc.lon === undefined ? '' : String(loc.lon),
      // a place picked from the search (its gazetteer id) and the coordinates it filled in (cleared again if the text changes)
      placeId: loc.place_id || '',
      iso2: '',
      auto: false,
    },
    taxIsCorrect: saved?.taxonomy_is_correct ?? null,
    taxSuggested: saved?.taxonomy_suggested || '',
    metrics,
    expectedColour: saved?.expected_colour || '',
    expectedEventColour: saved?.expected_event_colour || '',
    notes: saved?.notes || '',
  }
}

/** Client-side check for one step; returns { ok, errors }. The server validates again. */
export function validateStep(stepId, draft) {
  const errors = {}
  if (stepId === 'relevance' && !draft.relevance) errors.relevance = 'Choose relevant or not relevant.'
  if (stepId === 'location') {
    if (draft.locationOk === null) errors.locationOk = 'Say whether the location is right.'
    if (draft.locationOk === false) {
      const { place, country, lat, lon } = draft.loc
      if (!place.trim() && !country.trim() && lat === '' && lon === '') errors.loc = 'Give the correct place, country or coordinates.'
      const latN = lat === '' ? null : parseCoordinate(lat, 'lat')
      const lonN = lon === '' ? null : parseCoordinate(lon, 'lon')
      if (lat !== '' && (latN === null || Math.abs(latN) > 90)) errors.lat = 'Latitude is -90 to 90 (for example 25.600).'
      if (lon !== '' && (lonN === null || Math.abs(lonN) > 180)) errors.lon = 'Longitude is -180 to 180 (for example 85.117).'
      if (!errors.lat && !errors.lon && (lat === '') !== (lon === '')) errors[lat === '' ? 'lat' : 'lon'] = 'Give both latitude and longitude, or neither.'
    }
  }
  if (stepId === 'taxonomy') {
    if (draft.taxIsCorrect === null) errors.taxIsCorrect = 'Say whether the classification is right.'
    if (draft.taxIsCorrect === false && !draft.taxSuggested) errors.taxSuggested = 'Pick the correct category.'
  }
  if (stepId === 'severity') {
    Object.assign(errors, parseMetrics(draft.metrics).errors)
    if (!draft.expectedColour) errors.expectedColour = 'Pick the colour you expect for this grid.'
    if (!draft.expectedEventColour) errors.expectedEventColour = 'Pick the colour you expect for this event.'
  }
  return { ok: Object.keys(errors).length === 0, errors }
}

const coordOrNull = (v, axis) => (v === '' || v === null || v === undefined ? null : parseCoordinate(v, axis))

/** The PUT body for one step. `ctx` carries what the analyst saw: the event row and the stored severity. */
export function buildStepPayload(stepId, draft, ctx) {
  const ev = ctx?.ev || {}
  const base = {
    article_url: ctx.url,
    step: stepId,
    globaleventid: ev.globaleventid ? Number(ev.globaleventid) : null,
    category_id_at_review: ev.class_code || ev.category_id || '',
    hybrid_w_at_review: ev.hybrid_w === null || ev.hybrid_w === undefined ? null : Number(ev.hybrid_w),
    hybrid_band_at_review: ['green', 'yellow', 'red'].includes(ev.hybrid_band) ? ev.hybrid_band : '',
    // The colour of the grid cell (or location dot) the popup was opened from, as the map drew it.
    grid_band_at_review: ['green', 'yellow', 'red'].includes(ctx?.grid?.band) ? ctx.grid.band : '',
  }
  if (stepId === 'relevance') {
    // The reason pills only exist under Not relevant, so a reason picked before switching to Relevant is not sent.
    return { ...base, relevance: draft.relevance, relevance_reason: draft.relevance === 'not_relevant' ? draft.relevanceReason.trim() : '' }
  }
  if (stepId === 'location') {
    return {
      ...base,
      location_ok: draft.locationOk,
      ...(draft.locationOk === false
        ? {
          location_corrected: {
            place: draft.loc.place.trim(), country: draft.loc.country.trim(),
            lat: coordOrNull(draft.loc.lat, 'lat'), lon: coordOrNull(draft.loc.lon, 'lon'),
            place_id: draft.loc.placeId || '', chosen: chosenHow(draft.loc),
          },
        }
        : {}),
    }
  }
  if (stepId === 'taxonomy') {
    return {
      ...base,
      taxonomy_is_correct: draft.taxIsCorrect,
      ...(draft.taxIsCorrect === false ? { taxonomy_suggested: draft.taxSuggested } : {}),
    }
  }
  if (stepId === 'severity') {
    const edited = parseMetrics(draft.metrics).value
    const w = weightedSeverity(edited)
    return {
      ...base,
      metrics_original: parseMetrics(metricsFromEvent(ev)).value,
      metrics_edited: edited,
      expected_colour: draft.expectedColour,
      expected_event_colour: draft.expectedEventColour,
      preview_w: Number(w.toFixed(4)),
      preview_band: bandFor(w, ctx.cuts || WEIGHTED_CUTS),
    }
  }
  return { ...base, notes: draft.notes.trim() }
}

/** The one request body for the final save: every visible step's fields, merged. */
export function buildSubmitPayload(draft, ctx) {
  const merged = Object.assign({}, ...visibleSteps(draft).map(s => buildStepPayload(s.id, draft, ctx)))
  delete merged.step
  return merged
}
