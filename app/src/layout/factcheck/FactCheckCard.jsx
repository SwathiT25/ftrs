import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../../pages/FakeNewsPropaganda/api'
import { BASE } from '../../pages/FakeNewsPropaganda/base'
import VerifiedBadge from './VerifiedBadge'
import ClaimTimeline from './ClaimTimeline'
import { dateOf } from './dates'
import { saveFactCheck } from './factCheckStore'
import './factcheck.css'

// The fact-check shown under a chat answer while the switch is on. The answer is split into its separate claims and each is checked on
// its own: how many published fact-checks cover it and how they were rated, which trusted outlets reported it, and when each was
// published against the claim's own date. It reports what was FOUND; it never says a claim is true or false.
// A finished fact-check is saved by the service, so it comes back (as `saved`) when the conversation is reopened.

const RATING_CLASS = { False: 'fcx-r-false', Misleading: 'fcx-r-mislead', True: 'fcx-r-true' }
const RATING_ORDER = ['False', 'Misleading', 'True', 'Unrated']
const PARALLEL = 3

const n = (count, one, many) => `${count} ${count === 1 ? one : many}`

// only web links are followed; a saved card is data from a store, so its links are checked again here
const webUrl = href => (typeof href === 'string' && /^https?:\/\//i.test(href) ? href : null)

function Link({ href: raw, children }) {
  const href = webUrl(raw)
  return href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>
}

function RatingBar({ byRating }) {
  const parts = RATING_ORDER.filter(k => byRating?.[k])
  const total = parts.reduce((sum, k) => sum + byRating[k], 0)
  if (!total) return null
  return (
    <div className="fcx-ratingbar" role="img" aria-label={`Ratings: ${parts.map(k => `${byRating[k]} ${k.toLowerCase()}`).join(', ')}`}>
      <div className="fcx-bar">
        {parts.map(k => <span key={k} className={`fcx-seg ${RATING_CLASS[k] || 'fcx-r-none'}`} style={{ flexGrow: byRating[k] }} />)}
      </div>
      <div className="fcx-legend">
        {parts.map(k => <span key={k}><i className={`fcx-dot ${RATING_CLASS[k] || 'fcx-r-none'}`} aria-hidden="true" />{byRating[k]} {k.toLowerCase()}</span>)}
      </div>
    </div>
  )
}

function Stat({ value, label, tone }) {
  return (
    <div className={`fcx-stat${tone ? ` fcx-stat-${tone}` : ''}`}>
      <div className="fcx-stat-n">{tone === 'trust' && <VerifiedBadge size={18} />}{value}</div>
      <div className="fcx-stat-l">{label}</div>
    </div>
  )
}

function ClaimCard({ index, claim, result, onCheck, defaultOpen, expand }) {
  const done = !!result
  const fcs = result?.factchecks.items || []
  const srcs = result?.sources.items || []
  const matched = done && (fcs.length > 0 || srcs.length > 0)
  const [open, setOpen] = useState(defaultOpen)
  useEffect(() => { if (defaultOpen) setOpen(true) }, [defaultOpen])
  useEffect(() => { if (expand.n) setOpen(expand.open) }, [expand])
  const cited = claim.cites?.length ? ` · cited as ${claim.cites.slice(0, 4).join(', ')}` : ''
  const hidden = (result?.hidden?.factchecks || 0) + (result?.hidden?.sources || 0)
  return (
    <li className="fcx-claim">
      <div className="fcx-claim-head">
        <span className="fcx-claim-no" aria-hidden="true">{index + 1}</span>
        <div className="fcx-claim-main">
          <p className="fcx-claim-text">{claim.main && <span className="fcx-main-tag" title="The general claim this question and answer are about">Main claim</span>}{claim.text}</p>
          <div className="fcx-claim-meta">
            {!done && <span className="fcx-pill fcx-pill-wait"><span className="fcx-spin" aria-hidden="true" /> Checking…</span>}
            {done && fcs.length > 0 && (
              <button type="button" className="fcx-pill fcx-pill-btn" onClick={() => setOpen(o => !o)} aria-expanded={open} title="Show or hide the fact-checks">
                {n(fcs.length, 'fact-check', 'fact-checks')}
                {fcs.map(f => f.rating).filter((r, i, a) => a.indexOf(r) === i).map(r => <span key={r} className={`fcx-tag ${RATING_CLASS[r] || 'fcx-r-none'}`}>{r}</span>)}
              </button>
            )}
            {done && srcs.length > 0 && <button type="button" className="fcx-pill fcx-pill-trust fcx-pill-btn" onClick={() => setOpen(o => !o)} aria-expanded={open} title="Show or hide the trusted outlets"><VerifiedBadge size={14} />{n(srcs.length, 'trusted outlet', 'trusted outlets')}</button>}
            {done && !matched && <span className="fcx-pill fcx-pill-none">No close match found</span>}
            {done && <span className="fcx-faint">{result.postedAt ? `Cited source dated ${dateOf(result.postedAt)}${cited}` : 'No source date for this claim'}</span>}
          </div>
        </div>
        {matched && <button type="button" className="fcx-toggle" aria-expanded={open} onClick={() => setOpen(o => !o)}>{open ? 'Hide' : 'Show'} details</button>}
      </div>

      {matched && open && (
        <div className="fcx-claim-body">
          <ClaimTimeline fcs={fcs} sources={srcs} claimDate={result.postedAt} />
          {fcs.length > 0 && (
            <div className="fcx-block">
              <div className="fcx-label">Published fact-checks</div>
              <ul className="fcx-list">
                {fcs.map((f, i) => (
                  <li key={`${f.url || f.title}-${i}`}>
                    <span className={`fcx-rating ${RATING_CLASS[f.rating] || ''}`}>{f.rating}</span>
                    <span className="fcx-item">
                      <Link href={f.url}>{f.title}</Link>
                      <span className="fcx-sub"> · {f.org}{f.published ? ` · ${dateOf(f.published)}` : ''}{f.match ? ` · ${f.match}` : ''}</span>
                      {f.also.length > 0 && (
                        <span className="fcx-sub"> · also on {f.also.map((a, j) => <span key={a.url}>{j > 0 ? ', ' : ''}<Link href={a.url}>{a.channel || a.org || 'link'}</Link></span>)}</span>
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {srcs.length > 0 && (
            <div className="fcx-block fcx-trusted">
              <div className="fcx-label fcx-label-trust"><VerifiedBadge size={14} />Trusted outlets that reported it</div>
              <ul className="fcx-list">
                {srcs.map((s, i) => (
                  <li key={`${s.outlet}-${i}`}>
                    <span className="fcx-outlet"><VerifiedBadge size={12} white />{s.outlet}</span>
                    <span className="fcx-item">
                      <Link href={s.url}>{s.title || s.url}</Link>
                      <span className="fcx-sub">{s.date ? ` · ${dateOf(s.date)}` : ''}{s.timing === 'around' ? ' · around the same time' : s.timing ? ' · background' : ''}</span>
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {done && (
        <div className="fcx-claim-actions">
          {hidden > 0 && <span className="fcx-faint">{n(hidden, 'loosely related result', 'loosely related results')} left out</span>}
          <span className="fcx-actions">
            <button type="button" className="fcx-btn" onClick={() => onCheck(claim.text)}>Open in Check a claim</button>
          </span>
        </div>
      )}
    </li>
  )
}

const FRESH = { phase: 'claims', key: null, claims: [], results: {}, summary: null, stats: null, error: '' }
const fromSaved = saved => ({ phase: 'done', key: saved.key, claims: saved.claims, results: saved.results, summary: saved.summary, stats: saved.stats, error: '' })

export default function FactCheckCard({ text, question, citations, saved, sessionId }) {
  const navigate = useNavigate()
  const [state, setState] = useState(() => (saved ? fromSaved(saved) : FRESH))
  const [attempt, setAttempt] = useState(0)
  const [expand, setExpand] = useState({ open: false, n: 0 })
  const citationsRef = useRef(citations)
  citationsRef.current = citations

  useEffect(() => {
    if (saved) { setState(fromSaved(saved)); return undefined }
    const controller = new AbortController()
    const { signal } = controller
    const live = fn => { if (!signal.aborted) setState(fn) }
    live(() => FRESH)
    ;(async () => {
      try {
        const sourceDates = {}
        for (const c of citationsRef.current || []) if (c?.id && c.published_at) sourceDates[c.id] = c.published_at
        const first = await api.chatCheckClaims(question, text, signal)
        live(s => ({ ...s, key: first.key, claims: first.claims, results: first.results || {}, phase: first.summary != null ? 'done' : 'checking', summary: first.summary, stats: first.stats }))
        if (first.summary != null) return
        const todo = first.claims.map((_, i) => i).filter(i => !(first.results || {})[i])
        let next = 0
        const worker = async () => {
          while (next < todo.length && !signal.aborted) {
            const i = todo[next++]
            const r = await api.chatCheckClaim(first.key, i, sourceDates, signal)
            live(s => ({ ...s, results: { ...s.results, [i]: r } }))
          }
        }
        await Promise.all(Array.from({ length: Math.min(PARALLEL, todo.length) }, worker))
        if (signal.aborted) return
        const done = await api.chatCheckSummary(first.key, signal)
        live(s => ({ ...s, phase: 'done', results: done.results, summary: done.summary, stats: done.stats }))
        if (!signal.aborted) saveFactCheck({ sessionId, question, text, card: done })   // remembered with the conversation
      } catch (err) {
        if (!signal.aborted) live(s => ({ ...s, phase: 'error', error: err?.message || 'The fact-check could not be completed.' }))
      }
    })()
    return () => controller.abort()
  }, [text, question, attempt, saved, sessionId])

  const open = useCallback((claimText) => {
    navigate(BASE, { state: { text: claimText, from: 'chat' } })
  }, [navigate])

  if (state.phase === 'claims') {
    return <div className="fcx-card fcx-loading" role="status" aria-live="polite"><span className="fcx-spin" aria-hidden="true" /> Finding the claims in this answer…</div>
  }
  if (state.phase === 'error' && !state.claims.length) {
    return (
      <div className="fcx-card fcx-error" role="status">
        <span>Fact-check unavailable: {state.error}</span>
        <button type="button" className="fcx-btn" onClick={() => setAttempt(a => a + 1)}>Try again</button>
      </div>
    )
  }

  if (!state.claims.length && state.phase !== 'error') {
    // the answer holds nothing checkable (a greeting, a refusal, a summary of what was not found): a quiet line, not a card
    return <div className="fcx-noclaims" role="status">No separate factual claims were found in this answer to fact-check.</div>
  }

  const { claims, results, stats: st } = state
  const checkedCount = claims.filter((_, i) => results[i]).length
  const running = state.phase === 'checking'
  const firstMatched = claims.findIndex((_, i) => results[i] && (results[i].factchecks.count > 0 || results[i].sources.count > 0))
  return (
    <div className="fcx-card" role="region" aria-label="Fact-check of this answer">
      <div className="fcx-head">
        <strong>Fact-check</strong>
        <span className="fcx-faint">{claims.length ? `${n(claims.length, 'claim', 'claims')} checked separately` : 'No separate claims found'}{running ? ` · ${checkedCount} of ${claims.length} done` : ''}</span>
      </div>

      {st ? (
        <>
          {state.summary && <p className="fcx-summary">{state.summary}</p>}
          {claims.length > 0 && (
            <div className="fcx-stats">
              <Stat value={st.claims} label={st.claims === 1 ? 'claim checked' : 'claims checked'} />
              <Stat value={st.factchecks} label={`published fact-check${st.factchecks === 1 ? '' : 's'}${st.organisations ? ` · ${n(st.organisations, 'organisation', 'organisations')}` : ''}`} />
              <Stat value={st.outlets} label={`unique trusted outlet${st.outlets === 1 ? '' : 's'}, all claims`} tone="trust" />
              <Stat value={st.unmatched} label={st.unmatched === 1 ? 'claim with no close match' : 'claims with no close match'} tone={st.unmatched ? 'muted' : undefined} />
            </div>
          )}
          <RatingBar byRating={st.byRating} />
        </>
      ) : (
        claims.length > 0 && <p className="fcx-summary fcx-faint">Checking each claim against published fact-checks and trusted news…</p>
      )}

      {state.phase === 'error' && (
        <div className="fcx-inline-error" role="status">
          {state.error} <button type="button" className="fcx-btn" onClick={() => setAttempt(a => a + 1)}>Try again</button>
        </div>
      )}

      {claims.length > 0 && st && (st.withFactchecks > 0 || st.withSources > 0) && (
        <div className="fcx-expandbar">
          <button type="button" className="fcx-toggle" onClick={() => setExpand(e => ({ open: !e.open, n: e.n + 1 }))}>{expand.open ? 'Collapse all claims' : 'Expand all claims'}</button>
        </div>
      )}
      {claims.length > 0 && (
        <ol className="fcx-claims">
          {claims.map((c, i) => (
            <ClaimCard
              key={c.id ?? i} index={i} claim={c} result={results[i]} defaultOpen={i === firstMatched} expand={expand}
              onCheck={open}
            />
          ))}
        </ol>
      )}

      <div className="fcx-foot">
        <span className="fcx-note">Shows what has been published about each claim, not whether the answer is correct.</span>
      </div>
    </div>
  )
}
