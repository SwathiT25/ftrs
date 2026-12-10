import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { S2_ENDPOINTS, S2_VALIDATION, isAbort, s2Get, s2Query, validationRequest } from './api'
import { TIER_COLOR } from './tierColor'
import { resolveEventUrl } from './eventUrl'
import { actorsLine } from './lib/actors'
import { eventClass } from './lib/eventClass'
import { buildIndex, pathFor } from './lib/taxonomyTree'
import {
  METRIC_NUMBERS, METRIC_TEXTS, WEIGHTED_CUTS, bandFor, buildSubmitPayload, draftFromSaved, goldFromFraction, goldsteinContext, goldsteinOptions, initialStep,
  isFinished, metricsFromEvent, reviewProblems, severityBreakdown, snapGoldstein, stepGoldstein, stepsStatus, validateStep, parseMetrics,
} from './lib/validation'
import { formatDateTime } from '../../lib/dateFormat'
import TaxonomyLeafPicker from './TaxonomyLeafPicker'
import PlaceSearch from './PlaceSearch'
import ArticleReader from './ArticleReader'
import { coordinateNote, parseCoordinate, placeFill, splitPastedPair } from './lib/placeSearch'
import styles from './ValidationDrawer.module.css'

const hostOf = url => {
  try { return new URL(url).hostname.replace(/^www\./, '') } catch { return url }
}
const PATH_SPLIT = /\s+[>›]\s+/
const RELEVANCE_REASONS = ['Off topic', 'Not a security / conflict event', 'Duplicate or aggregator page', 'Opinion or analysis, not an event', 'Other']

// [field, label, hint] -- the casualty counts the weighted score uses (editable). Goldstein is chosen from the values
// the event types carry (lib/goldsteinMap.js); quad class, mentions and tone are not asked about.
const CASUALTY_FIELDS = [
  ['cas_kill', 'Killed', '× 1'],
  ['cas_wound', 'Wounded', '× 0.5'],
  ['cas_arrest', 'Arrested', '× 0.25'],
  ['cas_affect', 'Affected', '× 0.1'],
]
const ACTOR_FIELDS = [
  ['actor1_name', 'Actor 1'],
  ['actor2_name', 'Actor 2'],
]
const FIELD_LABEL = { goldsteinscale: 'Goldstein scale', ...Object.fromEntries([...CASUALTY_FIELDS, ...ACTOR_FIELDS].map(([k, label]) => [k, label])) }
// The map's yellow tier is shown to analysts as Amber (stored and sent as 'yellow').
const BAND_NAME = { green: 'green', yellow: 'amber', red: 'red' }
const COLOUR_OPTIONS = [
  { value: 'green', label: 'Green', tone: 'green' },
  { value: 'yellow', label: 'Amber', tone: 'yellow' },
  { value: 'red', label: 'Red', tone: 'red' },
]
const signed = v => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(1)}`

const show = v => (v === null || v === undefined || v === '' ? '—' : String(v))

function ColourChip({ band, label }) {
  return (
    <span className={styles.colourChip} data-band={band || 'none'}>
      <i style={{ background: TIER_COLOR[band] || 'transparent' }} />
      {label || (band ? BAND_NAME[band] || band : 'unknown')}
    </span>
  )
}

/** Goldstein value picker: the chosen value, its band and bar, and the event types that carry it (names only). */
function GoldsteinPicker({ value, recorded, eventcode, eventName, onChange }) {
  const gold = goldsteinContext(parseMetrics({ goldsteinscale: value }).value.goldsteinscale, eventcode, eventName)
  const rec = goldsteinContext(parseMetrics({ goldsteinscale: recorded }).value.goldsteinscale, eventcode, eventName)
  const options = useMemo(() => goldsteinOptions(rec?.value), [rec?.value])
  const changed = (gold?.value ?? null) !== (rec?.value ?? null)
  const own = gold?.thisEvent.name || eventName
  const track = useRef(null)
  const [dragging, setDragging] = useState(false)

  // Drag the marker (or click the bar): the value snaps to the nearest value an event type really carries, and
  // everything below (band, sentence, the event types listed) follows as you move.
  const pickAt = e => {
    const r = track.current?.getBoundingClientRect()
    if (!r || !r.width) return
    const v = snapGoldstein(goldFromFraction((e.clientX - r.left) / r.width), options)
    if (v !== null && v !== gold?.value) onChange(String(v))
  }
  const onPointerDown = e => {
    if (e.button !== undefined && e.button !== 0) return
    e.currentTarget.setPointerCapture?.(e.pointerId)
    setDragging(true)
    pickAt(e)
  }
  const onKeyDown = e => {
    const dir = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, Home: 'first', End: 'last' }[e.key]
    if (dir === undefined) return
    e.preventDefault()
    const v = stepGoldstein(options, gold?.value ?? null, dir)
    if (v !== null) onChange(String(v))
  }
  return (
    <div className={styles.gold} data-testid="val-goldstein">
      <div className={styles.goldHead}>
        <strong>{gold ? signed(gold.value) : '—'}</strong>
        {gold && <span className={styles.goldBand} data-band={gold.band.id}>{gold.band.label}</span>}
        {gold && <span className={styles.hint}>{gold.band.range}</span>}
      </div>
      <p className={styles.hint} style={{ margin: '8px 0 0' }}>
        Goldstein value<em style={{ fontStyle: 'normal' }}> drag the marker (or press ← →) to the value that fits this event</em>
      </p>
      <div
        ref={track}
        className={`${styles.goldTrack} ${dragging ? styles.goldTrackDrag : ''}`}
        role="slider"
        tabIndex={0}
        aria-label="Goldstein value"
        aria-valuemin={-10}
        aria-valuemax={10}
        aria-valuenow={gold?.value}
        aria-valuetext={gold ? `${signed(gold.value)}, ${gold.band.label}` : 'not set'}
        data-testid="val-goldstein-slider"
        onPointerDown={onPointerDown}
        onPointerMove={e => { if (dragging) pickAt(e) }}
        onPointerUp={() => setDragging(false)}
        onPointerCancel={() => setDragging(false)}
        onKeyDown={onKeyDown}
      >
        <div className={styles.goldBar} />
        <div className={styles.goldTicks} aria-hidden="true">
          {options.map(o => <b key={o.value} style={{ left: `${((o.value + 10) / 20) * 100}%` }} />)}
        </div>
        {gold && <i className={styles.goldThumb} style={{ left: `${gold.position * 100}%` }} />}
      </div>
      <div className={styles.goldAxis}><span>−10 conflictual</span><span>0</span><span>+10 cooperative</span></div>
      <p className={styles.goldThis}>
        {own ? <>This event is <b>{own}</b>{rec ? <>, recorded Goldstein {signed(rec.value)}.</> : '.'}</> : rec ? <>Recorded Goldstein for this event: {signed(rec.value)}.</> : 'No Goldstein value is recorded for this event.'}
        {changed && (
          <>{' '}You chose {gold ? signed(gold.value) : 'no value'}.{' '}
            <button type="button" className={styles.linkBtn} onClick={() => onChange(recorded ?? '')}>Reset to recorded</button>
          </>
        )}
      </p>
      {gold && (gold.same.length > 0 ? (
        <details className={styles.goldSame} open>
          <summary>{gold.same.length} event type{gold.same.length === 1 ? '' : 's'} carry {signed(gold.value)}</summary>
          <ul data-testid="val-goldstein-types">
            {gold.same.map(e => <li key={e.code} data-this={e.code === gold.thisEvent.code ? 'true' : undefined}>{e.name}</li>)}
          </ul>
        </details>
      ) : <p className={styles.hint}>No event type in the reference table carries {signed(gold.value)}.</p>)}
    </div>
  )
}

const placeUrl = params => `${S2_VALIDATION.places}${s2Query(params)}`

/**
 * The "the location is wrong" form. The place and country fields search a world gazetteer as you type; a pick fills the
 * place, country and coordinates. Anything not in the list is used as typed. Latitude and longitude can always be edited
 * (a pasted "lat, lon" pair is split), and are checked against the nearest known place so a wrong number is noticed.
 */
function LocationFix({ loc, ev, errors, onChange }) {
  const [nearest, setNearest] = useState(undefined)         // undefined = not asked, null = nothing near, object = nearest place
  const lat = parseCoordinate(loc.lat, 'lat')
  const lon = parseCoordinate(loc.lon, 'lon')
  const valid = lat !== null && lon !== null && Math.abs(lat) <= 90 && Math.abs(lon) <= 180
  useEffect(() => {
    if (!valid) { setNearest(undefined); return undefined }
    const ctl = new AbortController()
    const t = window.setTimeout(() => {
      validationRequest(`${S2_VALIDATION.nearest}${s2Query({ lat, lon })}`, { signal: ctl.signal })
        .then(r => setNearest(r.place || null))
        .catch(err => { if (!isAbort(err)) setNearest(undefined) })
    }, 450)
    return () => { window.clearTimeout(t); ctl.abort() }
  }, [valid, lat, lon])

  const near = ev?.lat != null && ev?.lon != null ? `${Number(ev.lat).toFixed(3)},${Number(ev.lon).toFixed(3)}` : ''
  const searchPlace = (q, signal) => validationRequest(placeUrl({ q, limit: 8, iso2: loc.iso2, near }), { signal }).then(r => r.places)
  const searchCountry = (q, signal) => validationRequest(placeUrl({ q, kind: 'country', limit: 6 }), { signal }).then(r => r.places)

  const onPlaceText = text => {
    const patch = { place: text }
    if (loc.placeId && text !== loc.pickedText) {          // edited after a pick: now it is the analyst's own text
      Object.assign(patch, { placeId: '', pickedText: '', pickedDisplay: '', pickedLat: null, pickedLon: null })
      if (loc.auto) Object.assign(patch, { lat: '', lon: '', auto: false })   // the coordinates were the old pick's
    }
    onChange(patch)
  }
  const onPlacePick = p => {
    const f = placeFill(p)
    onChange({ place: f.place, country: f.country, iso2: f.iso2, lat: f.lat, lon: f.lon, placeId: f.placeId, auto: true,
      pickedText: f.place, pickedDisplay: p.display, pickedLat: Number(p.lat), pickedLon: Number(p.lon) })
  }
  const onCoord = (key, value) => {
    const pair = splitPastedPair(value)
    onChange(pair ? { lat: pair[0], lon: pair[1], auto: false } : { [key]: value, auto: false })
  }
  const note = coordinateNote({
    lat: valid ? lat : null, lon: valid ? lon : null,
    picked: loc.placeId && loc.pickedLat != null ? { display: loc.pickedDisplay, lat: loc.pickedLat, lon: loc.pickedLon } : null,
    nearest: nearest === undefined ? undefined : nearest,
  })
  return (
    <div className={styles.grid2} data-testid="val-loc-fix">
      <PlaceSearch
        label="Correct place" value={loc.place} onText={onPlaceText} onPick={onPlacePick} search={searchPlace}
        placeholder="Start typing: city, town, village, port, site ..." testId="val-place"
      />
      <PlaceSearch
        label="Country" value={loc.country} search={searchCountry} placeholder="Country" testId="val-country"
        onText={text => onChange({ country: text, iso2: '' })}
        onPick={p => onChange({ country: p.name, iso2: p.iso2 || '' })}
      />
      <p className={styles.coordNote} style={{ margin: 0 }}>
        Search covers places worldwide. If yours is not listed, keep what you typed and enter its latitude and longitude.
      </p>
      <span />
      <label className={styles.field}><span>Latitude <em>optional</em></span>
        <input
          inputMode="decimal" placeholder="e.g. 25.600" value={loc.lat}
          onChange={e => onCoord('lat', e.target.value)}
          aria-invalid={Boolean(errors.lat)}
        />
        {errors.lat && <small className={styles.errorText}>{errors.lat}</small>}</label>
      <label className={styles.field}><span>Longitude <em>optional</em></span>
        <input
          inputMode="decimal" placeholder="e.g. 85.117" value={loc.lon}
          onChange={e => onCoord('lon', e.target.value)}
          aria-invalid={Boolean(errors.lon)}
        />
        {errors.lon && <small className={styles.errorText}>{errors.lon}</small>}</label>
      {note && <p className={styles.coordNote} data-level={note.level} data-testid="val-coord-note">{note.text}</p>}
      {errors.loc && <p className={styles.errorText} role="alert">{errors.loc}</p>}
    </div>
  )
}

function Choice({ name, options, value, onChange, label }) {
  return (
    <div className={styles.choice} role="radiogroup" aria-label={label}>
      {options.map(o => (
        <label key={String(o.value)} className={value === o.value ? styles.choiceOn : ''} data-tone={o.tone}>
          <input type="radio" name={name} checked={value === o.value} onChange={() => onChange(o.value)} />
          {o.label}
        </label>
      ))}
    </div>
  )
}

/**
 * Right-hand drawer that walks an analyst through validating ONE article from the S2 popup:
 * relevance -> location -> taxonomy -> severity -> review. Back / Next move between steps and keep the answers in
 * the drawer; nothing is stored until "Save validation" on the review step, which sends the whole review in one
 * request to /api/validation/submit, keyed by the article URL. The row is the analyst's opinion and never changes
 * the map.
 */
/** True while the viewport is too narrow to show the article reader beside the drawer (the reader then covers it on demand). */
function useNarrowScreen(maxWidth = 999) {
  const query = `(max-width: ${maxWidth}px)`
  const [narrow, setNarrow] = useState(() => typeof window !== 'undefined' && window.matchMedia?.(query).matches === true)
  useEffect(() => {
    const mq = window.matchMedia?.(query)
    if (!mq) return undefined
    const onChange = () => setNarrow(mq.matches)
    onChange()
    mq.addEventListener?.('change', onChange)
    return () => mq.removeEventListener?.('change', onChange)
  }, [query])
  return narrow
}

export default function ValidationDrawer({ ev, grid, taxaTree, taxaLoading, taxaError, cuts = WEIGHTED_CUTS, onClose, onSaved }) {
  const url = resolveEventUrl(ev)
  const cls = eventClass(ev)
  // The popup refetches its events (new object identities) while the drawer is open; the drawer must not
  // reload and wipe the analyst's draft for that, so the effect keys on the article, not on the object.
  const evRef = useRef(ev)
  useEffect(() => { evRef.current = ev }, [ev])
  const gid = ev?.globaleventid
  const headingRef = useRef(null)
  const formRef = useRef(null)
  // The article's text opens beside the drawer so it can be read while the form is answered. On a narrow screen there is
  // no room for both, so it starts hidden and is opened from the header button.
  const narrow = useNarrowScreen()
  const [readerOpen, setReaderOpen] = useState(() => !(typeof window !== 'undefined' && window.matchMedia?.('(max-width: 999px)').matches))
  const [saved, setSaved] = useState(null)
  const [loaded, setLoaded] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [detail, setDetail] = useState(null)
  const [draft, setDraft] = useState(() => draftFromSaved(null, ev))
  const [baseline, setBaseline] = useState(() => JSON.stringify(draftFromSaved(null, ev)))
  const [step, setStep] = useState('relevance')
  const [errors, setErrors] = useState({})
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [saveError, setSaveError] = useState('')

  // The caller's earlier answers for this article, and the full event (country, label agreement) for context.
  useEffect(() => {
    const controller = new AbortController()
    validationRequest(`${S2_VALIDATION.article}?url=${encodeURIComponent(url)}`, { signal: controller.signal })
      .then(data => {
        const row = data.validation || null
        const d = draftFromSaved(row, evRef.current)
        setSaved(row)
        setDraft(d)
        setBaseline(JSON.stringify(d))
        setStep(initialStep(row))
        setLoaded(true)
      })
      .catch(e => { if (!isAbort(e)) { setLoadError(e.message || 'Could not load your earlier answers.'); setLoaded(true) } })
    if (gid) {
      s2Get(`${S2_ENDPOINTS.event}${s2Query({ gid })}`, { signal: controller.signal })
        .then(setDetail)
        .catch(() => {})   // context only: the wizard works without it
    }
    return () => controller.abort()
  }, [url, gid])

  const dirty = loaded && JSON.stringify(draft) !== baseline
  const requestClose = () => {
    if (dirty && !saving && !window.confirm('You have unsaved answers. Close without saving?')) return
    onClose?.()
  }
  const closeRef = useRef(requestClose)
  useEffect(() => { closeRef.current = requestClose })

  useEffect(() => { headingRef.current?.focus() }, [])
  // A step change unmounts the control the analyst was on; without this, keyboard focus falls back to <body>
  // and Enter-to-continue stops working until they tab back in.
  useEffect(() => {
    const f = formRef.current
    if (!loaded || !f) return
    const target = f.querySelector('input[type=radio]:checked') || f.querySelector('input:not([type=radio]), textarea')
      || f.querySelector('input[type=radio]')
    target?.focus()
  }, [step, loaded])
  useEffect(() => {
    const onKey = e => { if (e.key === 'Escape') closeRef.current() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  const status = useMemo(() => stepsStatus(draft), [draft])
  const curIdx = Math.max(0, status.findIndex(s => s.id === step))
  const current = status[curIdx] || status[0]
  const savedClean = loaded && !dirty && isFinished(saved)

  const touch = () => { setErrors({}); setNotice(''); setSaveError('') }
  const set = patch => { setDraft(d => ({ ...d, ...patch })); touch() }
  const setMetric = (k, v) => set({ metrics: { ...draft.metrics, [k]: v } })

  const original = useMemo(() => metricsFromEvent(ev), [ev])
  const parsed = useMemo(() => parseMetrics(draft.metrics), [draft.metrics])
  const calc = useMemo(() => severityBreakdown(parsed.value), [parsed])
  const taxIndex = useMemo(() => (taxaTree ? buildIndex(taxaTree) : null), [taxaTree])

  const goto = id => {
    const target = status.find(s => s.id === id)
    if (target?.unlocked) { setStep(id); touch() }
  }
  const next = () => {
    const check = validateStep(step, draft)
    setErrors(check.errors)
    if (!check.ok) return
    const to = status[curIdx + 1]
    if (to) { setStep(to.id); setNotice(''); setSaveError('') }
  }
  const back = () => {
    const to = status[curIdx - 1]
    if (to) { setStep(to.id); touch() }
  }

  const save = async () => {
    if (saving) return
    const problems = reviewProblems(draft)
    if (problems.length) {
      setSaveError(`Finish ${problems.map(p => p.label).join(', ')} before saving.`)
      setStep(problems[0].id)
      setErrors(problems[0].errors)
      return
    }
    setSaving(true)
    setSaveError('')
    try {
      const body = buildSubmitPayload(draft, { ev, url, cuts, grid })
      const data = await validationRequest(S2_VALIDATION.submit, { method: 'POST', body })
      setSaved(data.validation)
      setBaseline(JSON.stringify(draft))
      onSaved?.(url, data.validation)
      setNotice(`Saved ✓ ${formatDateTime(data.validation.updated_at)}`)
    } catch (e) {
      setSaveError(e.message || 'Could not save. Try again.')
    } finally {
      setSaving(false)
    }
  }

  const onKeyDown = e => {
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return
    const tag = e.target.tagName
    if (tag === 'TEXTAREA' || tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY') return
    e.preventDefault()
    if (step !== 'review') next()   // Enter continues; only the Save button on the review step saves
  }

  const pathParts = (ev.class_path || cls.path || '').split(PATH_SPLIT).filter(Boolean)
  const storedBand = ev.tier || ev.hybrid_band || ''
  const isReview = step === 'review'

  const field = (k, label, hint) => (
    <label key={k} className={styles.field}>
      <span>{label}{hint ? <em> {hint}</em> : null}</span>
      <input
        type="text"
        inputMode={METRIC_NUMBERS.includes(k) ? 'decimal' : undefined}
        value={draft.metrics[k]}
        onChange={e => setMetric(k, e.target.value)}
        aria-invalid={Boolean(errors[k])}
        aria-describedby={errors[k] ? `val-err-${k}` : undefined}
      />
      {errors[k] && <small id={`val-err-${k}`} className={styles.errorText}>{errors[k]}</small>}
    </label>
  )
  const casualtyField = ([k, label, coef]) => field(k, label, `${coef} · recorded ${show(original[k])}`)

  const editedList = [...METRIC_NUMBERS, ...METRIC_TEXTS]
    .filter(k => String(original[k] ?? '').trim() !== String(draft.metrics[k] ?? '').trim())
    .map(k => `${FIELD_LABEL[k] || k}: ${show(original[k])} → ${show(draft.metrics[k])}`)

  const summaryRow = (stepId, label, value) => {
    const target = status.find(s => s.id === stepId)
    return (
      <div className={styles.sumRow} key={`${stepId}-${label}`}>
        <dt>{label}</dt>
        <dd>{value}</dd>
        {target?.unlocked && <button type="button" className={styles.editLink} onClick={() => goto(stepId)}>Edit</button>}
      </div>
    )
  }

  const body = (() => {
    if (step === 'relevance') {
      return (
        <>
          <h3 className={styles.stepTitle}>Is this article relevant?</h3>
          <p className={styles.hint}>Relevant means it reports a real event this map should show. If not, you only need to review and save: nothing more is asked.</p>
          <Choice
            name="val-relevance"
            label="Relevance"
            value={draft.relevance}
            onChange={v => set({ relevance: v })}
            options={[{ value: 'relevant', label: 'Relevant', tone: 'ok' }, { value: 'not_relevant', label: 'Not relevant', tone: 'bad' }]}
          />
          {errors.relevance && <p className={styles.errorText} role="alert">{errors.relevance}</p>}
          {draft.relevance === 'not_relevant' && (
            <div className={styles.reasons}>
              <span className={styles.hint}>Why? (optional)</span>
              <div className={styles.chipRow}>
                {RELEVANCE_REASONS.map(r => (
                  <button
                    key={r}
                    type="button"
                    className={draft.relevanceReason === r ? styles.pillOn : styles.pill}
                    onClick={() => set({ relevanceReason: draft.relevanceReason === r ? '' : r })}
                  >{r}</button>
                ))}
              </div>
            </div>
          )}
        </>
      )
    }
    if (step === 'location') {
      return (
        <>
          <h3 className={styles.stepTitle}>Is the location right?</h3>
          <dl className={styles.facts}>
            <dt>Place</dt><dd>{ev.fullname || '—'}</dd>
            <dt>Country</dt><dd>{detail?.countrycode || '—'}</dd>
            <dt>Coordinates</dt><dd>{ev.lat != null ? `${Number(ev.lat).toFixed(3)}, ${Number(ev.lon).toFixed(3)}` : '—'}</dd>
          </dl>
          <Choice
            name="val-loc"
            label="Location is right"
            value={draft.locationOk}
            onChange={v => set({ locationOk: v })}
            options={[{ value: true, label: 'Correct', tone: 'ok' }, { value: false, label: 'Wrong', tone: 'bad' }]}
          />
          {errors.locationOk && <p className={styles.errorText} role="alert">{errors.locationOk}</p>}
          {draft.locationOk === false && (
            <LocationFix loc={draft.loc} ev={ev} errors={errors} onChange={patch => set({ loc: { ...draft.loc, ...patch } })} />
          )}
        </>
      )
    }
    if (step === 'taxonomy') {
      return (
        <>
          <h3 className={styles.stepTitle}>Is the classification right?</h3>
          <div className={styles.crumbs} aria-label="Current classification">
            {pathParts.length
              ? pathParts.map((p, i) => <span key={i}>{i > 0 && <b aria-hidden="true"> › </b>}{p}</span>)
              : <span>{cls.code || 'No classification'}</span>}
          </div>
          <p className={styles.hint}>
            {ev.class_code || cls.code}
            {detail?.label_agreement != null ? ` · label agreement ${Number(detail.label_agreement).toFixed(2)}` : ''}
            {ev.classification_method ? ` · ${ev.classification_method}` : ''}
          </p>
          <Choice
            name="val-tax-ok"
            label="Classification is right"
            value={draft.taxIsCorrect}
            onChange={v => set({ taxIsCorrect: v })}
            options={[{ value: true, label: 'Correct', tone: 'ok' }, { value: false, label: 'Change it', tone: 'bad' }]}
          />
          {errors.taxIsCorrect && <p className={styles.errorText} role="alert">{errors.taxIsCorrect}</p>}
          {draft.taxIsCorrect === false && (
            <>
              <TaxonomyLeafPicker tree={taxaTree} loading={taxaLoading} error={taxaError} value={draft.taxSuggested} onChange={v => set({ taxSuggested: v })} />
              {errors.taxSuggested && <p className={styles.errorText} role="alert">{errors.taxSuggested}</p>}
            </>
          )}
        </>
      )
    }
    if (step === 'severity') {
      return (
        <>
          <h3 className={styles.stepTitle}>Entities</h3>
          <p className={styles.hint}>
            Correct the casualty counts, actor names and Goldstein value recorded for this event, then give the expected colours.
          </p>

          <h4 className={styles.subTitle}>Casualties <span className={styles.tag}>used in the score</span></h4>
          <div className={styles.grid2}>{CASUALTY_FIELDS.map(casualtyField)}</div>

          <h4 className={styles.subTitle}>Actors <span className={styles.tag}>not in the score</span></h4>
          {actorsLine(ev) ? <p className={styles.hint}>As linked: {actorsLine(ev)}</p> : null}
          <div className={styles.grid2}>{ACTOR_FIELDS.map(([k, label]) => field(k, label, ''))}</div>

          <h4 className={styles.subTitle}>Goldstein scale <span className={styles.tag}>used in the score</span></h4>
          <GoldsteinPicker
            value={draft.metrics.goldsteinscale}
            recorded={original.goldsteinscale}
            eventcode={ev.eventcode}
            eventName={ev.cameo_event_name}
            onChange={v => setMetric('goldsteinscale', v)}
          />

          <h4 className={styles.subTitle}>Expected grid colour</h4>
          <Choice name="val-colour" label="Expected grid colour" value={draft.expectedColour} onChange={v => set({ expectedColour: v })} options={COLOUR_OPTIONS} />
          {errors.expectedColour && <p className={styles.errorText} role="alert">{errors.expectedColour}</p>}

          <h4 className={styles.subTitle}>Expected event colour</h4>
          <Choice name="val-event-colour" label="Expected event colour" value={draft.expectedEventColour} onChange={v => set({ expectedEventColour: v })} options={COLOUR_OPTIONS} />
          {errors.expectedEventColour && <p className={styles.errorText} role="alert">{errors.expectedEventColour}</p>}
        </>
      )
    }
    const relevant = draft.relevance === 'relevant'
    return (
      <>
        <h3 className={styles.stepTitle}>Review and save</h3>
        <p className={styles.hint}>Nothing is stored until you press Save validation. Use Edit or Back to change an answer.</p>
        <dl className={styles.summary} data-testid="val-summary">
          {summaryRow('relevance', 'Relevance', draft.relevance === 'relevant' ? 'Relevant' : `Not relevant${draft.relevanceReason ? ` · ${draft.relevanceReason}` : ''}`)}
          {relevant && summaryRow('location', 'Location', draft.locationOk
            ? 'Correct'
            : `Wrong → ${[draft.loc.place, draft.loc.country].filter(s => s.trim()).join(', ') || 'coordinates given'}`)}
          {relevant && summaryRow('taxonomy', 'Taxonomy', draft.taxIsCorrect
            ? 'Correct'
            : `Change to ${draft.taxSuggested === 'D00' ? 'D00 · out of scope' : (taxIndex ? pathFor(draft.taxSuggested, taxIndex) : draft.taxSuggested)}`)}
          {relevant && summaryRow('severity', 'Expected grid colour', <ColourChip band={draft.expectedColour} />)}
          {relevant && summaryRow('severity', 'Expected event colour', <ColourChip band={draft.expectedEventColour} />)}
          {relevant && (
            <div className={styles.sumRow}>
              <dt>Entities</dt>
              <dd>
                {editedList.length
                  ? <ul className={styles.editedList}>{editedList.map(t => <li key={t}>{t}</li>)}</ul>
                  : 'As recorded'}
                <span className={styles.hint}>Estimate {calc.total.toFixed(2)} ({BAND_NAME[bandFor(calc.total, cuts)]}) · stored event colour {BAND_NAME[storedBand] || 'unknown'}</span>
              </dd>
            </div>
          )}
        </dl>
        <label className={styles.field}>
          <span>Notes <em>optional</em></span>
          <textarea rows={4} maxLength={2000} value={draft.notes} onChange={e => set({ notes: e.target.value })} />
        </label>
      </>
    )
  })()

  return createPortal(
    <>
      {readerOpen && url && (
        <ArticleReader
          url={url}
          title={ev.title || cls.name || ev.description || ''}
          place={ev.fullname || ''}
          narrow={narrow}
          onClose={() => setReaderOpen(false)}
        />
      )}
    <aside className={styles.drawer} role="dialog" aria-label="Validate article" data-testid="validation-drawer">
      <header className={styles.head}>
        <h2 ref={headingRef} tabIndex={-1}>Validate article</h2>
        <div className={styles.headActions}>
          {url && (
            <button
              type="button"
              className={`${styles.readerBtn} ${readerOpen ? styles.readerBtnOn : ''}`}
              onClick={() => setReaderOpen(o => !o)}
              aria-pressed={readerOpen}
              title={readerOpen ? 'Hide the article text' : 'Show the article text beside this form'}
              data-testid="val-reader-toggle"
            >{readerOpen ? 'Hide article' : 'Read article'}</button>
          )}
          <button type="button" className={styles.close} onClick={requestClose} aria-label="Close validation">✕</button>
        </div>
      </header>

      <section className={styles.article} aria-label="Article">
        <div className={styles.articleTop}>
          <i className={styles.dot} style={{ background: TIER_COLOR[ev.tier] }} />
          <strong>{ev.title || cls.name || ev.description || 'Event'}</strong>
        </div>
        <p className={styles.hint}>
          {[ev.fullname, ev.dateadded_ts ? formatDateTime(ev.dateadded_ts) : null].filter(Boolean).join(' · ')}
        </p>
        {url
          ? <a className={styles.link} href={url} target="_blank" rel="noopener noreferrer" title={url}>↗ {hostOf(url)}</a>
          : <p className={styles.errorText}>This event has no source URL, so it cannot be validated.</p>}
      </section>

      <nav className={styles.steps} aria-label="Validation steps">
        {status.map(s => (
          <button
            key={s.id}
            type="button"
            disabled={!s.unlocked}
            aria-current={step === s.id ? 'step' : undefined}
            className={`${styles.stepBtn} ${step === s.id ? styles.stepOn : ''} ${s.valid && (s.index < curIdx || savedClean) && step !== s.id ? styles.stepDone : ''}`}
            onClick={() => goto(s.id)}
            title={s.unlocked ? s.label : 'Complete the earlier steps first'}
          >
            <span>{s.valid && (s.index < curIdx || savedClean) && step !== s.id ? '✓' : s.index + 1}</span>{s.label}
          </button>
        ))}
      </nav>

      <form ref={formRef} className={styles.body} onSubmit={e => { e.preventDefault(); if (step !== 'review') next() }} onKeyDown={onKeyDown} noValidate>
        <div className={styles.scroll}>
          {!loaded && <p className={styles.hint}>loading your earlier answers…</p>}
          {loadError && <p className={styles.errorText} role="alert">{loadError}</p>}
          {loaded && url && body}
          {saveError && <p className={styles.errorText} role="alert" data-testid="val-error">{saveError}</p>}
          {notice && <p className={styles.notice} role="status" data-testid="val-notice">{notice}</p>}
          {dirty && isReview && !notice && <p className={styles.hint} data-testid="val-unsaved">Unsaved changes.</p>}
        </div>
        <div className={styles.footer}>
          <button type="button" className={styles.secondary} onClick={back} disabled={curIdx === 0 || saving} data-testid="val-back">← Back</button>
          <span className={styles.stepCount}>Step {curIdx + 1} of {status.length}</span>
          {isReview ? (
            <button type="button" className={styles.primary} onClick={save} disabled={!loaded || saving || !url || (!dirty && isFinished(saved))} data-testid="val-save">
              {saving ? 'Saving…' : (!dirty && isFinished(saved)) ? 'Saved ✓' : 'Save validation'}
            </button>
          ) : (
            <button type="submit" className={styles.primary} disabled={!loaded || !url || !current?.unlocked} data-testid="val-next">Next →</button>
          )}
        </div>
      </form>
    </aside>
    </>,
    document.body,
  )
}
