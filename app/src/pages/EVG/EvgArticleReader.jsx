import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import styles from '../S2Grid/ArticleReader.module.css'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { DOMAIN_TINT } from './ArticleModal'
import { domainLabel, highlightPassages, highlightSegments, laneLabel } from './lib/evg'
import { useDateFormat } from '../../lib/timezone'

const SIZES = [13, 14, 15, 16, 18, 20]
const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, '') } catch { return '' } }

/**
 * The article behind the event being validated, shown to the LEFT of the validation drawer (the Classic GDELT validation does the same): it scrolls on its own while the
 * analyst answers the form. The text is what the pipeline read from the source table. The part of the article that is responsible for the event's DOMAIN is highlighted:
 * the passages tied to this event (or, if none is, the passages of the same domain), coloured by the domain. D00 (non-relevant / other) is never highlighted.
 *
 * `narrow` (small screens): there is no room beside the drawer, so the reader is a full-width layer over it.
 */
export default function EvgArticleReader({ eventId, domain, items, articleId, onPick, onClose, narrow = false }) {
  const fmt = useDateFormat()
  const { data, error, loading } = useEvgResource(articleId ? evgUrl('article', { id: articleId }) : null, { enabled: !!articleId })
  const [sizeIdx, setSizeIdx] = useState(2)
  const [mark, setMark] = useState(true)
  const [en, setEn] = useState(false)
  const bodyRef = useRef(null)
  const a = data?.article
  const text = data?.text || ''
  const canMark = domain && domain !== 'D00'
  const { passages, hits: hitSet } = useMemo(() => highlightPassages(data?.passages, eventId, domain), [data, eventId, domain])
  const segments = useMemo(() => (text ? highlightSegments(text, passages, (p) => canMark && mark && hitSet.includes(p)) : []), [text, passages, hitSet, canMark, mark])
  const nHit = segments.filter(s => s.hit).length
  useEffect(() => { const t = setTimeout(() => bodyRef.current?.querySelector('[data-hit]')?.scrollIntoView({ block: 'center' }), 0); return () => clearTimeout(t) }, [articleId, data, mark])

  const uniq = useMemo(() => { const seen = new Set(); return (items || []).filter(i => i.article_id && !seen.has(i.article_id) && seen.add(i.article_id)) }, [items])
  const rgb = DOMAIN_TINT[domain] || '250,204,21'
  const meta = [a?.source, a?.lane ? laneLabel(a.lane) : null, a?.published_at ? `Published ${fmt.dateTime(a.published_at)}` : null].filter(Boolean)
  return createPortal(
    <aside className={`${styles.reader} ${narrow ? styles.narrow : ''}`} role="complementary" aria-label="Article text" data-testid="evg-article-reader">
      <header className={styles.head}>
        <div className={styles.headText}>
          <p className={styles.kicker}>Article text</p>
          <h2 className={styles.title}>{a?.title || (loading ? 'Loading the article…' : 'Article')}</h2>
          {meta.length > 0 && <p className={styles.meta}>{meta.join(' · ')}</p>}
        </div>
        <button type="button" className={styles.close} onClick={onClose} aria-label="Hide article text" title="Hide article text">✕</button>
      </header>

      <div className={styles.tools}>
        {uniq.length > 1 && (
          <select value={articleId || ''} onChange={e => onPick(e.target.value)} aria-label="Which article of the event" data-testid="evg-reader-pick" style={{ maxWidth: 260 }}>
            {uniq.map(i => <option key={i.article_id} value={i.article_id}>{`${laneLabel(i.lane)} · ${i.source || hostOf(i.url) || ''} · ${(i.title || i.headline || '').slice(0, 60)}`}</option>)}
          </select>
        )}
        <div className={styles.sizeTools} role="group" aria-label="Text size">
          <button type="button" onClick={() => setSizeIdx(i => Math.max(0, i - 1))} disabled={sizeIdx === 0} aria-label="Smaller text">A−</button>
          <button type="button" onClick={() => setSizeIdx(i => Math.min(SIZES.length - 1, i + 1))} disabled={sizeIdx === SIZES.length - 1} aria-label="Larger text">A+</button>
        </div>
        {canMark && (
          <label className={styles.markToggle} title={`Highlight the part of the article behind the domain ${domainLabel(domain)}`}>
            <input type="checkbox" checked={mark} onChange={e => setMark(e.target.checked)} data-testid="evg-reader-mark" />
            Highlight {domainLabel(domain)}{mark ? <em> · {nHit} passage{nHit === 1 ? '' : 's'}</em> : null}
          </label>
        )}
        {a?.url && <a className={styles.open} href={a.url} target="_blank" rel="noopener noreferrer" title={a.url}>↗ Open original · {hostOf(a.url)}</a>}
      </div>

      <div className={styles.body} ref={bodyRef} tabIndex={0} aria-label="Article body, scrollable" data-testid="evg-reader-body">
        {error && <p className={styles.note} role="alert">{error}</p>}
        {loading && !data && <p className={styles.note} role="status">Loading the article…</p>}
        {data?.error && <p className={styles.note}>This article was not found.</p>}
        {!canMark && <p className={styles.note} data-testid="evg-reader-d00">{domain === 'D00' ? 'This event is in D00 (non-relevant / other): nothing is highlighted for it.' : 'The event has no domain, so nothing is highlighted.'}</p>}
        {canMark && data && !nHit && mark && text && <p className={styles.note} data-testid="evg-reader-nohit">No passage of this article is classified under {domainLabel(domain)}, so nothing is highlighted.</p>}
        {text ? (
          <article className={styles.article} style={{ fontSize: `${SIZES[sizeIdx]}px`, whiteSpace: 'pre-wrap' }} data-testid="evg-reader-text">
            {segments.map((sg, i) => (sg.hit
              ? <mark key={i} data-hit="1" className={styles.mark} style={{ background: `rgba(${rgb}, 0.38)` }} title={`${domainLabel(sg.passage.domain)}${sg.passage.category_id ? ` · ${sg.passage.category_id}` : ''}`}>{sg.text}</mark>
              : sg.text))}
            {data?.truncated && <span className={styles.note}>{'\n'}The text is cut here: open the original for the rest.</span>}
          </article>
        ) : (data && !data.error ? <p className={styles.note}><strong>This article's text is not stored.</strong> Use “Open original” above to read it on the site.</p> : null)}
        {data?.non_english && data.translation && (
          <details style={{ maxWidth: '70ch', margin: '18px auto 0' }} open={en} onToggle={e => setEn(e.currentTarget.open)}>
            <summary className={styles.note} style={{ cursor: 'pointer' }}>English translation (machine)</summary>
            <div style={{ whiteSpace: 'pre-wrap', fontSize: SIZES[sizeIdx], lineHeight: 1.7 }}>{data.translation}</div>
          </details>
        )}
      </div>
    </aside>,
    document.body,
  )
}
