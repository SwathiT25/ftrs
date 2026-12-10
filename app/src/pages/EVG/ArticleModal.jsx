import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ArticleContext } from './articleContext'
import styles from './EvgPage.module.css'
import Translated from './Translated'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { useDateFormat } from '../../lib/timezone'
import { actorName, laneLabel, domainLabel, passageInCodes, highlightSegments, translationHits } from './lib/evg'

/**
 * The article popup. Anything in the EVG page that names an article calls `useOpenArticle()(article_id)`; the provider shows the popup once, above the page:
 * the article's text read from the database (the source table), a link to the original on the web, its dates (published; the event date and where it came from),
 * and, for an article that is not in English, the machine translation of the whole text next to the original.
 */
export function ArticleProvider({ children, filter, rightInset = 0, onOpen }) {
  const [cur, setCur] = useState(null)
  const open = useCallback((id, ctx) => { setCur(id ? { id, eventId: ctx?.eventId || null } : null); if (id) onOpen?.(id, ctx) }, [onOpen])
  return (
    <ArticleContext.Provider value={open}>
      {children}
      {cur && <ArticleModal id={cur.id} eventId={cur.eventId} codes={filter?.codes || []} rightInset={rightInset} onClose={() => setCur(null)} />}
    </ArticleContext.Provider>
  )
}

// one tint per domain for the "all passages by topic" view
export const DOMAIN_TINT = { D01: '239,68,68', D02: '59,130,246', D03: '245,158,11', D04: '20,184,166', D05: '168,85,247', D06: '34,197,94', D07: '236,72,153', D08: '249,115,22', D09: '99,102,241' }
const tint = (d) => `rgba(${DOMAIN_TINT[d] || '148,163,184'}, 0.3)`
const codeLabel = (c) => (/^D\d\d$/.test(c) ? `${c} ${domainLabel(c).replace(/^D\d\d\s*·?\s*/, '')}` : c)

function ArticleModal({ id, eventId, codes, rightInset = 0, onClose }) {
  const fmt = useDateFormat()
  const { data, error, loading } = useEvgResource(evgUrl('article', { id }))
  const [tab, setTab] = useState('both')
  const [pickMode, setPickMode] = useState(null)
  const [at, setAt] = useState(0)
  const box = useRef(null)
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const a = data?.article
  const two = data?.non_english
  // An article that speaks about many events is cut into passages, each classified (domain / topic / category) and tied to an event on its own. The popup can highlight the
  // passages of the ticked filter, or of the event the viewer came from, or colour them all by topic.
  // D00 (non-relevant / other) passages are never highlighted: they are what the pipeline set aside, not part of any topic
  const passages = useMemo(() => (data?.passages || []).filter(p => p.domain !== 'D00'), [data])
  const nSetAside = (data?.passages || []).length - passages.length
  const multi = passages.length > 1
  const nFilter = codes.length ? passages.filter(p => passageInCodes(p, codes)).length : 0
  const nEvent = eventId ? passages.filter(p => p.event_id === eventId).length : 0
  const mode = pickMode || (nFilter ? 'filter' : nEvent ? 'event' : 'topics')
  const hitFn = useCallback((p) => (mode === 'filter' ? passageInCodes(p, codes) : mode === 'event' ? p.event_id === eventId : false), [mode, codes, eventId])
  const segments = useMemo(() => (data?.text ? highlightSegments(data.text, multi ? passages : [], hitFn) : []), [data, passages, multi, hitFn])
  const nHit = segments.filter(x => x.hit).length
  const headlines = useMemo(() => Object.fromEntries((data?.events || []).map(e => [e.event_id, e.headline])), [data])
  const tip = (p) => `${domainLabel(p.domain)}${p.category_id ? ` · ${p.category_id}` : ''}${headlines[p.event_id] ? `\nEvent: ${headlines[p.event_id]}` : ''}`
  const goto = useCallback((k) => {
    const marks = box.current ? [...box.current.querySelectorAll('[data-hit]')] : []
    if (!marks.length) return
    const i = ((k % marks.length) + marks.length) % marks.length
    setAt(i)
    box.current.scrollTop = Math.max(0, marks[i].offsetTop - box.current.clientHeight / 3)
  }, [])
  useEffect(() => { if (nHit) { const t = setTimeout(() => goto(0), 0); return () => clearTimeout(t) } return undefined }, [data, mode, nHit, goto])     // open on the first highlighted passage
  const trans = two && (mode === 'filter' || mode === 'event') && data?.translation && multi ? translationHits(data.text, data.translation, passages, hitFn) : null
  return (
    <div className={styles.modalBack} onClick={onClose} style={rightInset ? { right: rightInset } : undefined} data-testid="evg-article-modal">
      <div className={styles.modal} role="dialog" aria-modal="true" aria-label="Article" onClick={(e) => e.stopPropagation()}>
        <div className={styles.modalHead}>
          <div style={{ minWidth: 0 }}>
            <h3 className={styles.modalTitle}>{a?.title || (loading ? 'Loading article…' : 'Article')}</h3>
            {a && <Translated text={a.title} en={a.title_en} />}
          </div>
          <button className={styles.btn} onClick={onClose} aria-label="Close" data-testid="evg-article-close">✕</button>
        </div>
        {error && <p className={styles.err}>{error}</p>}
        {data?.error && <p className={styles.err}>Article not found.</p>}
        {a && (
          <>
            <div className={styles.meta} style={{ marginBottom: 6 }}>
              <span>{a.source}</span><span>{laneLabel(a.lane)}</span>
              {a.published_at && <span>published {fmt.dateTime(a.published_at)}</span>}
              {a.lang && <span className={`${styles.pill} ${styles.pillWeak}`}>{a.lang}</span>}
            </div>
            {a.url
              ? <p style={{ margin: '0 0 8px', fontSize: 12, wordBreak: 'break-all' }} data-testid="evg-article-url">Original: <a href={a.url} target="_blank" rel="noreferrer noopener">{a.url} ↗</a></p>
              : <p className={styles.muted}>No web address stored for this article.</p>}
            {data.actors?.length > 0 && (
              <p className={styles.muted} style={{ margin: '0 0 8px' }} data-testid="evg-article-actors">
                {['initiator', 'target'].map(role => {
                  const list = data.actors.filter(x => x.role === role).map(x => actorName(x.actor)).filter(Boolean)
                  return list.length ? <span key={role} style={{ marginRight: 14 }}>{role === 'initiator' ? 'Initiators' : 'Targets'} in this article: {list.join(', ')}</span> : null
                })}
              </p>
            )}
            {data.events?.length > 0 && <p className={styles.muted} style={{ margin: '0 0 8px' }}>In event: {data.events.map(e => e.headline).join(' · ').slice(0, 200)}</p>}
            {multi && (
              <div className={styles.hlBar} data-testid="evg-highlight-bar">
                <span className={styles.muted}>This article has {passages.length} passages on different events{nSetAside > 0 ? ` (and ${nSetAside} not relevant, not highlighted)` : ''}.</span>
                <label>Highlight <select className={styles.select} style={{ width: 'auto' }} value={mode} onChange={e => setPickMode(e.target.value)} data-testid="evg-highlight-mode">
                  {codes.length > 0 && <option value="filter">the selected filter ({codes.map(codeLabel).join(', ').slice(0, 60)})</option>}
                  {eventId && <option value="event">the event I came from</option>}
                  <option value="topics">all passages, coloured by topic</option>
                  <option value="off">nothing</option>
                </select></label>
                {(mode === 'filter' || mode === 'event') && (
                  <>
                    <span data-testid="evg-highlight-count">{nHit} of {passages.length} passages{mode === 'filter' ? ' match the filter' : ' belong to the event'}</span>
                    {nHit > 1 && <><button className={styles.btn} onClick={() => goto(at - 1)} aria-label="Previous match">▲</button><button className={styles.btn} onClick={() => goto(at + 1)} aria-label="Next match">▼</button></>}
                  </>
                )}
                {mode === 'topics' && [...new Set(passages.map(p => p.domain).filter(Boolean))].sort().map(d => <span key={d} className={styles.hlChip} style={{ background: tint(d) }}>{domainLabel(d)}</span>)}
              </div>
            )}
            {two && (
              <div className={styles.row} style={{ marginBottom: 6 }}>
                {[['both', 'Original and English'], ['orig', 'Original'], ['en', 'English']].map(([k, l]) => (
                  <button key={k} className={styles.btn} style={tab === k ? { background: 'var(--bg-active)' } : undefined} onClick={() => setTab(k)}>{l}</button>
                ))}
              </div>
            )}
            <div className={styles.artCols} style={two && tab === 'both' ? undefined : { gridTemplateColumns: '1fr' }}>
              {(!two || tab !== 'en') && (
                <section>
                  <p className={styles.h3} style={{ marginTop: 0 }}>{two ? `Original${a.lang ? ` (${a.lang})` : ''}` : 'Article'} <span className={styles.muted}>· {data.text_source}</span></p>
                  <div className={styles.artText} data-testid="evg-article-text" ref={box}>
                    {data.text
                      ? segments.map((sg, i) => (sg.passage && mode !== 'off'
                        ? <span key={i} data-hit={sg.hit ? 1 : undefined} className={sg.hit ? styles.hl : undefined} style={mode === 'topics' ? { background: tint(sg.passage.domain), borderRadius: 3 } : undefined} title={tip(sg.passage)}>{sg.text}</span>
                        : sg.text))
                      : '(no text stored)'}
                  </div>
                  {data.truncated && <p className={styles.muted}>The text is shown up to {data.text.length.toLocaleString('en-US')} characters; open the original for the rest.</p>}
                </section>
              )}
              {two && tab !== 'orig' && (
                <section>
                  <p className={styles.h3} style={{ marginTop: 0 }}>English <span className={styles.muted}>· machine translation</span></p>
                  <div className={styles.artText} data-testid="evg-article-translation">
                    {trans
                      ? trans.paragraphs.map((t, i) => <p key={i} className={trans.hit.has(i) ? styles.hl : undefined} style={{ margin: '0 0 0.9em' }}>{t}</p>)
                      : data.translation || (data.translation_pending ? 'The translation is not ready yet. The pipeline makes it in the background; reopen this article in a few minutes.' : 'No translation available for this article.')}
                  </div>
                  {multi && data.translation && !trans && (mode === 'filter' || mode === 'event') && <p className={styles.muted}>The highlight is shown on the original text: the translation's paragraphs do not line up with it one to one.</p>}
                </section>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  )
}

