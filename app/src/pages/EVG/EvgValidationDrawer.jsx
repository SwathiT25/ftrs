import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import styles from '../S2Grid/ValidationDrawer.module.css'
import PlaceSearch from '../S2Grid/PlaceSearch'
import { S2_VALIDATION, isAbort, s2Query, validationRequest } from '../S2Grid/api'
import { parseCoordinate, placeFill } from '../S2Grid/lib/placeSearch'
import { TIER_COLOR } from '../S2Grid/tierColor'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import EvgArticleReader from './EvgArticleReader'
import evg from './EvgPage.module.css'
import { DOMAIN_NAMES, LOC_SOURCE, actorName, domainLabel, laneLabel, tierOfLevel } from './lib/evg'
import { useDateFormat } from '../../lib/timezone'

const EVG_VALIDATION = { submit: '/api/validation/evg/submit', event: '/api/validation/evg/event', mine: '/api/validation/evg/mine' }
const STEPS = [['relevance', 'Event'], ['location', 'Location'], ['class', 'Class'], ['entities', 'Entities'], ['review', 'Review']]
const REASONS = ['Not about an event (background, opinion, listing)', 'Several unrelated events merged', 'Old event reported as new', 'Duplicate of another event', 'Other']

const num = (v) => (v === '' || v == null ? null : Number.isFinite(Number(v)) ? Number(v) : null)
const hostOf = (u) => { try { return new URL(u).hostname.replace(/^www\./, '') } catch { return '' } }

/** True while the window is too narrow to show the article beside the drawer (the reader then covers it on demand). */
function useNarrowScreen(maxWidth = 1099) {
  const query = `(max-width: ${maxWidth}px)`
  const [narrow, setNarrow] = useState(() => typeof window !== 'undefined' && window.matchMedia?.(query).matches === true)
  useEffect(() => {
    const mq = window.matchMedia?.(query)
    if (!mq) return undefined
    const on = () => setNarrow(mq.matches)
    mq.addEventListener?.('change', on)
    return () => mq.removeEventListener?.('change', on)
  }, [query])
  return narrow
}

function Choice({ name, options, value, onChange, label }) {
  return (
    <div className={styles.choice} role="radiogroup" aria-label={label}>
      {options.map(o => (
        <label key={String(o.value)} className={value === o.value ? styles.choiceOn : ''}>
          <input type="radio" name={name} checked={value === o.value} onChange={() => onChange(o.value)} />{o.label}
        </label>
      ))}
    </div>
  )
}

const names = (list) => (list || []).map(a => actorName(a)).filter(Boolean).join(', ')
/** The actors and casualties as the pipeline has them for the event: what the Entities step shows and what an edit is compared with. */
function originalEntities(e) {
  return { initiators: names(e?.initiators), targets: names(e?.targets), killed: e?.killed_total ?? e?.killed ?? null, injured: e?.injured ?? null }
}
const countOk = (v) => v === '' || v == null || (/^\d+$/.test(String(v).trim()))
const entityCount = (v) => (v === '' || v == null ? null : Number(String(v).trim()))

/** What the saved row held, as the drawer's draft (`e` = the event as it is now, for the actors and casualties). */
function initialDraft(saved, e) {
  const orig = originalEntities(e)
  const edited = saved?.entities_edited
  return {
    entitiesOk: saved?.entities_original ? (edited ? false : true) : null,
    ent: { initiators: edited?.initiators ?? orig.initiators, targets: edited?.targets ?? orig.targets, killed: edited?.killed ?? orig.killed ?? '', injured: edited?.injured ?? orig.injured ?? '' },
    relevance: saved?.relevance || '', reason: saved?.relevance_reason || '',
    locationOk: saved?.location_ok ?? null,
    loc: { place: saved?.location_corrected?.place || '', country: saved?.location_corrected?.country || '', iso2: '', lat: saved?.location_corrected?.lat ?? '', lon: saved?.location_corrected?.lon ?? '', placeId: saved?.location_corrected?.place_id || '', chosen: saved?.location_corrected?.chosen || 'manual' },
    classOk: saved?.taxonomy_is_correct ?? null, classDomain: (saved?.taxonomy_suggested || '').split(' ')[0] || '', classNote: (saved?.taxonomy_suggested || '').split(' ').slice(1).join(' '),
    notes: saved?.notes || '',
  }
}

function problems(d) {
  const p = {}
  if (!d.relevance) p.relevance = 'Answer whether this is a real event.'
  if (d.relevance === 'not_relevant') return p
  if (d.locationOk === null) p.location = 'Say whether the place is right.'
  else if (d.locationOk === false) {
    if (!d.loc.place.trim() && num(d.loc.lat) == null) p.location = 'Give the correct place, or its coordinates.'
    else if ((d.loc.lat !== '' || d.loc.lon !== '') && (parseCoordinate(d.loc.lat, 'lat') == null || parseCoordinate(d.loc.lon, 'lon') == null)) p.location = 'Latitude and longitude must both be valid numbers.'
  }
  if (d.classOk === null) p.class = 'Say whether the class is right.'
  else if (d.classOk === false && !d.classDomain) p.class = 'Pick the domain it belongs to.'
  if (d.entitiesOk === null) p.entities = 'Say whether the actors and casualties are right.'
  else if (d.entitiesOk === false) {
    if (!countOk(d.ent.killed) || !countOk(d.ent.injured)) p.entities = 'Killed and injured must be whole numbers (0 or more).'
    else if (d.entUnchanged) p.entities = 'Change at least one value, or choose Yes.'
  }
  return p
}

/**
 * Right-hand drawer that walks an analyst through validating ONE EVG event from the map popup: is it a real event -> is the place right -> is the class
 * right -> review. Each step shows what the method used (the articles behind the event, the ranked places and how each was resolved, the class). Nothing is stored until "Save validation", which posts the review and a
 * snapshot of those facts to /api/validation/evg/submit. The row is the analyst's opinion; it never changes the event.
 */
export default function EvgValidationDrawer({ eventId, onClose, onSaved, onOpenTracker }) {
  const fmt = useDateFormat()
  const [readerOpen, setReaderOpen] = useState(() => typeof window === 'undefined' || !window.matchMedia?.('(max-width: 1099px)').matches)        // the article beside the form, like the Classic validation (opened with the drawer)
  const [readerArticle, setReaderArticle] = useState(null)
  const narrow = useNarrowScreen()
  const ev = useEvgResource(evgUrl(`event/${encodeURIComponent(eventId)}`))
  const [saved, setSaved] = useState(undefined)             // undefined = loading, null = none yet, object = my earlier row
  const [loadError, setLoadError] = useState('')
  const [draft, setDraft] = useState(null)
  const [step, setStep] = useState('relevance')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [notice, setNotice] = useState('')
  const [dirty, setDirty] = useState(false)
  const headingRef = useRef(null)
  const e = ev.data?.event

  useEffect(() => {
    const ctl = new AbortController()
    validationRequest(`${EVG_VALIDATION.event}${s2Query({ event_id: eventId })}`, { signal: ctl.signal })
      .then(r => setSaved(r.validation || null))
      .catch(err => { if (!isAbort(err)) { setLoadError(err.message || 'Could not load your earlier answers.'); setSaved(null) } })
    return () => ctl.abort()
  }, [eventId])
  useEffect(() => { if (e && saved !== undefined && !draft) setDraft(initialDraft(saved, e)) }, [e, saved, draft])
  useEffect(() => { headingRef.current?.focus() }, [])

  const set = (patch) => { setDraft(d => ({ ...d, ...patch })); setDirty(true); setNotice('') }
  const setLoc = (patch) => set({ loc: { ...draft.loc, ...patch } })
  const origEnt = useMemo(() => originalEntities(e), [e])
  const probs = useMemo(() => {
    if (!draft) return {}
    const same = draft.ent.initiators.trim() === origEnt.initiators && draft.ent.targets.trim() === origEnt.targets && entityCount(draft.ent.killed) === (origEnt.killed ?? null) && entityCount(draft.ent.injured) === (origEnt.injured ?? null)
    return problems({ ...draft, entUnchanged: same })
  }, [draft, origEnt])
  const visible = draft?.relevance === 'not_relevant' ? STEPS.filter(([id]) => id === 'relevance' || id === 'review') : STEPS
  const idx = Math.max(0, visible.findIndex(([id]) => id === step))
  const unlocked = (id) => visible.findIndex(([x]) => x === id) <= idx || visible.slice(0, visible.findIndex(([x]) => x === id)).every(([x]) => !probs[x])
  const requestClose = () => { if (dirty && !window.confirm('Close without saving your answers?')) return; onClose() }
  const next = () => { if (probs[step]) return; setStep(visible[Math.min(idx + 1, visible.length - 1)][0]) }
  const back = () => setStep(visible[Math.max(idx - 1, 0)][0])
  useEffect(() => {
    const onKey = (k) => { if (k.key === 'Escape') requestClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  const save = async () => {
    const bad = Object.keys(probs)
    if (bad.length) { setStep(bad[0] === 'relevance' ? 'relevance' : bad[0]); setSaveError(probs[bad[0]]); return }
    setSaving(true); setSaveError('')
    try {
      const rel = draft.relevance === 'relevant'
      const body = {
        event_id: eventId, relevance: draft.relevance, relevance_reason: rel ? '' : draft.reason,
        location_ok: rel ? draft.locationOk : null,
        location_corrected: rel && draft.locationOk === false ? { place: draft.loc.place.trim(), country: draft.loc.country.trim(), lat: num(draft.loc.lat), lon: num(draft.loc.lon), place_id: draft.loc.placeId || null, chosen: draft.loc.placeId ? 'search' : 'manual' } : null,
        taxonomy_is_correct: rel ? draft.classOk : null,
        taxonomy_suggested: rel && draft.classOk === false ? `${draft.classDomain} ${draft.classNote}`.trim() : '',
        expected_level: null,
        entities_original: rel ? origEnt : null,
        entities_edited: rel && draft.entitiesOk === false ? { initiators: draft.ent.initiators.trim(), targets: draft.ent.targets.trim(), killed: entityCount(draft.ent.killed), injured: entityCount(draft.ent.injured) } : null,
        notes: draft.notes.trim(),
        snapshot: {
          headline: e.headline, primary_domain: e.primary_domain, topic_id: e.topic_id, category_id: e.category_id, lane_mix: e.lane_mix,
          sev_s: e.sev_s, sev_level: e.sev_level, sev_a: e.sev_a, sev_p: e.sev_p, sev_factors: e.sev_factors,
          loc_name: e.loc_name, loc_level: e.loc_level, loc_source: e.loc_source, lat: e.lat, lon: e.lon, country: e.country,
          locations: (ev.data.locations || []).slice(0, 10), time_conf: e.time_conf, first_seen: e.first_seen, last_seen: e.last_seen,
          n_articles: e.n_articles, n_sources: e.n_sources,
          articles: (ev.data.items || []).slice(0, 40).map(i => ({ article_id: i.article_id, url: i.url, lane: i.lane, source: i.source, title: i.title })),
        },
      }
      const r = await validationRequest(EVG_VALIDATION.submit, { method: 'POST', body })
      setSaved(r.validation); setDirty(false); setNotice('Validation saved.')
      onSaved?.(eventId, { relevance: r.validation.relevance, expected_level: r.validation.expected_level })
    } catch (err) {
      setSaveError(err.message || 'Could not save.')
    } finally { setSaving(false) }
  }

  const items = ev.data?.items || []
  const shownArticle = readerArticle || items.find(i => i.article_id)?.article_id || null
  const locations = ev.data?.locations || []
  let body = null
  if (draft && e) {
    if (step === 'relevance') body = (
      <>
        <h3 className={styles.stepTitle}>Is this a real event?</h3>
        <p className={styles.hint}>The pipeline built this event from {items.length || e.n_articles} article{(items.length || e.n_articles) === 1 ? '' : 's'}. Read them (below) and say whether they describe one real event.</p>
        <Choice name="rel" label="Is this a real event" value={draft.relevance} onChange={v => set({ relevance: v })}
          options={[{ value: 'relevant', label: 'Yes, a real event' }, { value: 'not_relevant', label: 'No' }]} />
        {draft.relevance === 'not_relevant' && (
          <div className={styles.reasons}>
            <p className={styles.hint}>Why not?</p>
            <div className={styles.chipRow}>{REASONS.map(r => <button key={r} type="button" className={`${styles.pill} ${draft.reason === r ? styles.pillOn : ''}`} onClick={() => set({ reason: r })}>{r}</button>)}</div>
          </div>
        )}
        <h4 className={styles.subTitle}>Articles used ({items.length})</h4>
        <div data-testid="evgval-articles">
          {items.map(it => (
            <p key={it.item_uid} className={styles.hint} style={{ margin: '0 0 6px' }}>
              <button type="button" className={styles.link} style={{ textAlign: 'left' }} onClick={() => { setReaderArticle(it.article_id); setReaderOpen(true) }} title="Read this article beside the form">{it.title || it.headline || it.url}</button>
              {' '}<span>{laneLabel(it.lane)} · {it.source || hostOf(it.url)} · {fmt.dateTime(it.event_time)}</span>
              {it.url && <> · <a href={it.url} target="_blank" rel="noopener noreferrer" className={styles.link}>↗ original</a></>}
            </p>
          ))}
        </div>
      </>
    )
    if (step === 'location') {
      const near = e.lat != null ? `${Number(e.lat).toFixed(3)},${Number(e.lon).toFixed(3)}` : ''
      const searchPlace = (q, signal) => validationRequest(`${S2_VALIDATION.places}${s2Query({ q, limit: 8, near })}`, { signal }).then(r => r.places)
      const searchCountry = (q, signal) => validationRequest(`${S2_VALIDATION.places}${s2Query({ q, kind: 'country', limit: 6 })}`, { signal }).then(r => r.places)
      body = (
        <>
          <h3 className={styles.stepTitle}>Is the place right?</h3>
          <dl className={styles.facts}>
            <dt>Shown at</dt><dd>{e.loc_name || 'no place'}{e.country ? ` · ${e.country}` : ''}{e.lat != null ? ` · ${Number(e.lat).toFixed(3)}, ${Number(e.lon).toFixed(3)}` : ''}</dd>
            <dt>How it was found</dt><dd>{e.loc_source ? (LOC_SOURCE[e.loc_source] || e.loc_source) : '–'}{e.loc_level ? ` · level ${e.loc_level}` : ''}</dd>
          </dl>
          {locations.length > 0 && (
            <table className={styles.table} style={{ width: '100%', fontSize: 12 }} data-testid="evgval-places">
              <thead><tr><th align="left">#</th><th align="left">Place candidates</th><th align="left">Level</th><th align="left">Resolved by</th></tr></thead>
              <tbody>{locations.map((l, i) => <tr key={i}><td>{l.rank ?? i + 1}</td><td>{[l.name, l.admin1, l.country].filter(Boolean).join(', ')}</td><td>{l.level ?? ''}</td><td>{LOC_SOURCE[l.resolved_by] || l.resolved_by || ''}</td></tr>)}</tbody>
            </table>
          )}
          <Choice name="loc" label="Is the place right" value={draft.locationOk} onChange={v => set({ locationOk: v })}
            options={[{ value: true, label: 'Yes' }, { value: false, label: 'No, it is wrong' }]} />
          {draft.locationOk === false && (
            <div className={styles.grid2} data-testid="evgval-loc-fix">
              <PlaceSearch label="Correct place" value={draft.loc.place} search={searchPlace} placeholder="Start typing: city, town, port, site ..."
                onText={t => setLoc({ place: t, placeId: '' })}
                onPick={p => { const f = placeFill(p); setLoc({ place: f.place, country: f.country, iso2: f.iso2, lat: f.lat, lon: f.lon, placeId: f.placeId }) }} />
              <PlaceSearch label="Country" value={draft.loc.country} search={searchCountry} placeholder="Country" onText={t => setLoc({ country: t, iso2: '' })} onPick={p => setLoc({ country: p.name, iso2: p.iso2 || '' })} />
              <label className={styles.field}><span>Latitude <em>optional</em></span><input inputMode="decimal" value={draft.loc.lat} onChange={ev2 => setLoc({ lat: ev2.target.value })} /></label>
              <label className={styles.field}><span>Longitude <em>optional</em></span><input inputMode="decimal" value={draft.loc.lon} onChange={ev2 => setLoc({ lon: ev2.target.value })} /></label>
            </div>
          )}
        </>
      )
    }
    if (step === 'class') body = (
      <>
        <h3 className={styles.stepTitle}>Is the class right?</h3>
        <dl className={styles.facts}>
          <dt>Domain</dt><dd>{domainLabel(e.primary_domain) || '–'}</dd>
          <dt>Topic / category</dt><dd>{[e.topic_id, e.category_id].filter(Boolean).join(' / ') || '–'}</dd>
        </dl>
        <Choice name="cls" label="Is the class right" value={draft.classOk} onChange={v => set({ classOk: v })}
          options={[{ value: true, label: 'Yes' }, { value: false, label: 'No, change it' }]} />
        {draft.classOk === false && (
          <div className={styles.grid2}>
            <label className={styles.field}><span>Domain it belongs to</span>
              <select value={draft.classDomain} onChange={ev2 => set({ classDomain: ev2.target.value })}>
                <option value="">Choose…</option>
                {Object.entries(DOMAIN_NAMES).map(([c, n]) => <option key={c} value={c}>{c} · {n}</option>)}
              </select></label>
            <label className={styles.field}><span>Topic / category <em>optional</em></span><input value={draft.classNote} maxLength={120} onChange={ev2 => set({ classNote: ev2.target.value })} /></label>
          </div>
        )}
      </>
    )
    if (step === 'entities') body = (
      <>
        <h3 className={styles.stepTitle}>Are the actors and casualties right?</h3>
        <p className={styles.hint}>Who did it, to whom, and the toll, as the pipeline read them from the articles.</p>
        <dl className={styles.facts} data-testid="evgval-entities">
          <dt>Initiators</dt><dd>{origEnt.initiators || '–'}</dd>
          <dt>Targets</dt><dd>{origEnt.targets || '–'}</dd>
          <dt>Killed</dt><dd>{origEnt.killed ?? '–'}</dd>
          <dt>Injured</dt><dd>{origEnt.injured ?? '–'}</dd>
        </dl>
        <Choice name="ent" label="Are the actors and casualties right" value={draft.entitiesOk} onChange={v => set({ entitiesOk: v })}
          options={[{ value: true, label: 'Yes' }, { value: false, label: 'No, correct them' }]} />
        {draft.entitiesOk === false && (
          <div className={styles.grid2} data-testid="evgval-ent-fix">
            <label className={styles.field}><span>Initiators</span><input value={draft.ent.initiators} onChange={ev2 => set({ ent: { ...draft.ent, initiators: ev2.target.value } })} /></label>
            <label className={styles.field}><span>Targets</span><input value={draft.ent.targets} onChange={ev2 => set({ ent: { ...draft.ent, targets: ev2.target.value } })} /></label>
            <label className={styles.field}><span>Killed</span><input inputMode="numeric" value={draft.ent.killed ?? ''} onChange={ev2 => set({ ent: { ...draft.ent, killed: ev2.target.value } })} aria-invalid={!countOk(draft.ent.killed)} /></label>
            <label className={styles.field}><span>Injured</span><input inputMode="numeric" value={draft.ent.injured ?? ''} onChange={ev2 => set({ ent: { ...draft.ent, injured: ev2.target.value } })} aria-invalid={!countOk(draft.ent.injured)} /></label>
          </div>
        )}
      </>
    )
    if (step === 'review') {
      const rel = draft.relevance === 'relevant'
      body = (
        <>
          <h3 className={styles.stepTitle}>Review</h3>
          <dl className={styles.facts} data-testid="evgval-review">
            <dt>Real event</dt><dd>{rel ? 'Yes' : `No${draft.reason ? ` · ${draft.reason}` : ''}`}</dd>
            {rel && <>
              <dt>Place</dt><dd>{draft.locationOk ? 'Right' : `Wrong → ${[draft.loc.place, draft.loc.country].filter(Boolean).join(', ') || `${draft.loc.lat}, ${draft.loc.lon}`}`}</dd>
              <dt>Class</dt><dd>{draft.classOk ? 'Right' : `Change → ${draft.classDomain ? domainLabel(draft.classDomain) : ''} ${draft.classNote}`}</dd>
              <dt>Entities</dt><dd>{draft.entitiesOk ? 'Right' : `Changed → ${draft.ent.initiators || '–'} → ${draft.ent.targets || '–'} · killed ${draft.ent.killed === '' || draft.ent.killed == null ? '–' : draft.ent.killed} · injured ${draft.ent.injured === '' || draft.ent.injured == null ? '–' : draft.ent.injured}`}</dd>
            </>}
          </dl>
          <label className={styles.field}><span>Notes <em>optional</em></span><textarea rows={4} maxLength={2000} value={draft.notes} onChange={ev2 => set({ notes: ev2.target.value })} /></label>
        </>
      )
    }
  }

  const isReview = step === 'review'
  return createPortal(
    <>
    {readerOpen && shownArticle && e && (
      <EvgArticleReader eventId={eventId} domain={e.primary_domain} items={items} articleId={shownArticle} onPick={setReaderArticle} onClose={() => setReaderOpen(false)} narrow={narrow} />
    )}
    <aside className={styles.drawer} role="dialog" aria-label="Validate event" data-testid="evg-validation-drawer">
      <header className={styles.head}>
        <h2 ref={headingRef} tabIndex={-1}>Validate event</h2>
        <div className={styles.headActions}>
          <button type="button" className={styles.close} onClick={requestClose} aria-label="Close validation">✕</button>
        </div>
      </header>
      <section className={styles.article} aria-label="Event">
        {e ? (
          <>
            <div className={styles.articleTop}><i className={styles.dot} style={{ background: TIER_COLOR[e.tier || tierOfLevel(e.sev_level)] }} /><strong>{e.headline || '(no headline)'}</strong></div>
            <p className={styles.hint}>{[e.loc_name, fmt.dateTime(e.last_seen), `${e.n_articles} articles · ${e.n_sources} sources`].filter(Boolean).join(' · ')}</p>
            <div className={evg.meta} style={{ marginTop: 6 }} data-testid="evgval-pills">
              <button type="button" className={`${evg.pill} ${evg.linkPill}`} onClick={() => { if (dirty && !window.confirm('Close this form without saving your answers?')) return; onOpenTracker?.(eventId); onClose() }} data-testid="evgval-tracking"
                title="Open this event's tracker and metrics in the right panel (closes this form)">Tracking</button>
              <button type="button" className={`${evg.pill} ${evg.linkPill}`} onClick={() => { setReaderArticle(shownArticle); setReaderOpen(true) }} disabled={!shownArticle} data-testid="evgval-articles"
                title="Open the event's articles beside this form">Articles · {items.length || e.n_articles}</button>
              {shownArticle && (
                <button type="button" className={`${evg.pill} ${evg.linkPill}`} onClick={() => setReaderOpen(o => !o)} aria-pressed={readerOpen} data-testid="evgval-reader-toggle"
                  title={readerOpen ? 'Hide the article text' : 'Show the article text beside this form'}>{readerOpen ? 'Hide article' : 'Read article'}</button>
              )}
            </div>
          </>
        ) : ev.error ? <p className={styles.errorText}>{ev.error}</p> : <p className={styles.hint}>Loading the event…</p>}
      </section>
      <nav className={styles.steps} aria-label="Validation steps">
        {visible.map(([id, label], i) => (
          <button key={id} type="button" disabled={!unlocked(id)} aria-current={step === id ? 'step' : undefined}
            className={`${styles.stepBtn} ${step === id ? styles.stepOn : ''} ${!probs[id] && i < idx ? styles.stepDone : ''}`} onClick={() => setStep(id)}>
            <span>{!probs[id] && i < idx ? '✓' : i + 1}</span>{label}
          </button>
        ))}
      </nav>
      <form className={styles.body} onSubmit={ev2 => { ev2.preventDefault(); if (!isReview) next() }} noValidate>
        <div className={styles.scroll}>
          {(!draft || !e) && !ev.error && <p className={styles.hint}>loading…</p>}
          {loadError && <p className={styles.errorText} role="alert">{loadError}</p>}
          {body}
          {probs[step] && draft && <p className={styles.hint}>{probs[step]}</p>}
          {saveError && <p className={styles.errorText} role="alert" data-testid="evgval-error">{saveError}</p>}
          {notice && <p className={styles.notice} role="status" data-testid="evgval-notice">{notice}</p>}
        </div>
        <div className={styles.footer}>
          <button type="button" className={styles.secondary} onClick={back} disabled={idx === 0 || saving}>← Back</button>
          <span className={styles.stepCount}>Step {idx + 1} of {visible.length}</span>
          {isReview
            ? <button type="button" className={styles.primary} onClick={save} disabled={!draft || saving || (!dirty && !!saved)} data-testid="evgval-save">{saving ? 'Saving…' : (!dirty && saved) ? 'Saved ✓' : 'Save validation'}</button>
            : <button type="submit" className={styles.primary} disabled={!draft || !!probs[step]} data-testid="evgval-next">Next →</button>}
        </div>
      </form>
    </aside>
    </>,
    document.body,
  )
}

/** Which of these events the signed-in analyst has validated: {event_id: {relevance, expected_level}}; `markSaved` records a save without a re-read. */
export function useValidatedEvents(ids) {
  const [validated, setValidated] = useState({})
  const key = ids.join('|')
  useEffect(() => {
    if (!ids.length) return undefined
    const ctl = new AbortController()
    validationRequest(EVG_VALIDATION.mine, { method: 'POST', body: { event_ids: ids.slice(0, 500) }, signal: ctl.signal })
      .then(r => setValidated(v => ({ ...v, ...(r.validated || {}) })))
      .catch(() => {})
    return () => ctl.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return { validated, markSaved: (id, row) => setValidated(v => ({ ...v, [id]: row })) }
}
