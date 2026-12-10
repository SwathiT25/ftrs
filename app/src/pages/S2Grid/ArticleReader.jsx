import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { S2_VALIDATION, isAbort, validationRequest } from './api'
import { countHits, markParts, placeTerms, sourceLabel, splitParagraphs } from './lib/articleText'
import { formatDateTime } from '../../lib/dateFormat'
import styles from './ArticleReader.module.css'

const SIZES = [13, 14, 15, 16, 18, 20]
const SIZE_KEY = 's2.articleReader.size'
const HIGHLIGHT_KEY = 's2.articleReader.highlight'

const hostOf = url => {
  try { return new URL(url).hostname.replace(/^www\./, '') } catch { return url }
}

function readSetting(key, fallback) {
  try { const v = window.localStorage.getItem(key); return v === null ? fallback : v } catch { return fallback }
}
function saveSetting(key, value) {
  try { window.localStorage.setItem(key, String(value)) } catch { /* private mode */ }
}

/**
 * The article behind the row being validated, shown to the LEFT of the validation drawer so the analyst can read it
 * (it scrolls on its own) while answering the form on the right. The text is what the scrapers stored for the URL
 * (GET /api/validation/article-text); nothing is edited or saved from here. The event's place name is marked in the
 * text (switchable), which is what the Location step needs.
 *
 * `narrow` (small screens): there is no room beside the drawer, so the reader is a full-width layer over it, opened
 * from the drawer's "Article" button and closed with ✕.
 */
export default function ArticleReader({ url, title, place, narrow = false, onClose }) {
  const [state, setState] = useState({ status: 'loading', data: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  const [sizeIdx, setSizeIdx] = useState(() => {
    const i = SIZES.indexOf(Number(readSetting(SIZE_KEY, 15)))
    return i >= 0 ? i : 2
  })
  const [highlight, setHighlight] = useState(() => readSetting(HIGHLIGHT_KEY, '1') !== '0')
  const bodyRef = useRef(null)

  useEffect(() => {
    if (!url) return undefined
    const controller = new AbortController()
    setState({ status: 'loading', data: null, error: '' })
    validationRequest(`${S2_VALIDATION.articleText}?url=${encodeURIComponent(url)}`, { signal: controller.signal })
      .then(data => setState({ status: 'ok', data, error: '' }))
      .catch(err => { if (!isAbort(err)) setState({ status: 'error', data: null, error: err?.message || 'Could not load the article.' }) })
    return () => controller.abort()
  }, [url, attempt])

  useEffect(() => { bodyRef.current?.scrollTo?.({ top: 0 }) }, [url, state.status])

  const data = state.data
  const text = data?.found ? data.text : ''
  const paragraphs = useMemo(() => splitParagraphs(text), [text])
  const terms = useMemo(() => (highlight ? placeTerms(place) : []), [highlight, place])
  const hits = useMemo(() => countHits(paragraphs, terms), [paragraphs, terms])
  const canMark = placeTerms(place).length > 0

  const bump = useCallback(delta => {
    setSizeIdx(i => {
      const next = Math.min(SIZES.length - 1, Math.max(0, i + delta))
      saveSetting(SIZE_KEY, SIZES[next])
      return next
    })
  }, [])
  const toggleHighlight = () => setHighlight(on => { saveSetting(HIGHLIGHT_KEY, on ? '0' : '1'); return !on })

  const shownTitle = data?.title || title || 'Article'
  const when = data?.published || data?.scraped_at
  const label = sourceLabel(data)
  const meta = [label, data?.author, when ? `${data?.published ? 'Published' : 'Scraped'} ${formatDateTime(when)}` : null].filter(Boolean)

  return createPortal(
    <aside
      className={`${styles.reader} ${narrow ? styles.narrow : ''}`}
      role="complementary"
      aria-label="Article text"
      data-testid="article-reader"
    >
      <header className={styles.head}>
        <div className={styles.headText}>
          <p className={styles.kicker}>Article text</p>
          <h2 className={styles.title}>{shownTitle}</h2>
          {meta.length > 0 && <p className={styles.meta}>{meta.join(' · ')}</p>}
        </div>
        <button type="button" className={styles.close} onClick={onClose} aria-label="Hide article text" title="Hide article text">✕</button>
      </header>

      <div className={styles.tools}>
        <div className={styles.sizeTools} role="group" aria-label="Text size">
          <button type="button" onClick={() => bump(-1)} disabled={sizeIdx === 0} aria-label="Smaller text" title="Smaller text">A−</button>
          <button type="button" onClick={() => bump(1)} disabled={sizeIdx === SIZES.length - 1} aria-label="Larger text" title="Larger text">A+</button>
        </div>
        {canMark && (
          <label className={styles.markToggle} title={`Mark “${placeTerms(place)[0]}” in the text`}>
            <input type="checkbox" checked={highlight} onChange={toggleHighlight} />
            Mark place “{placeTerms(place)[0]}”{highlight && paragraphs.length > 0 ? <em> · {hits} found</em> : null}
          </label>
        )}
        {url && <a className={styles.open} href={url} target="_blank" rel="noopener noreferrer" title={url}>↗ Open original · {hostOf(url)}</a>}
      </div>

      <div className={styles.body} ref={bodyRef} tabIndex={0} aria-label="Article body, scrollable" data-testid="article-reader-body">
        {state.status === 'loading' && <p className={styles.note} role="status">Loading the article…</p>}

        {state.status === 'error' && (
          <div className={styles.note} role="alert">
            <p>{state.error}</p>
            <button type="button" className={styles.retry} onClick={() => setAttempt(n => n + 1)}>Retry</button>
          </div>
        )}

        {state.status === 'ok' && !data?.found && (
          <div className={styles.note} data-testid="article-reader-missing">
            <p><strong>This article's text is not stored.</strong></p>
            <p>It was not captured by the scraper, so it cannot be shown here. Use “Open original” above to read it on the site.</p>
          </div>
        )}

        {state.status === 'ok' && data?.found && paragraphs.length === 0 && (
          <div className={styles.note} data-testid="article-reader-empty">
            <p><strong>The article is on file but its text is empty.</strong></p>
            <p>Use “Open original” above to read it on the site.</p>
          </div>
        )}

        {paragraphs.length > 0 && (
          <article className={styles.article} style={{ fontSize: `${SIZES[sizeIdx]}px` }}>
            {paragraphs.map((p, i) => (
              <p key={i}>
                {markParts(p, terms).map((part, j) => (part.hit ? <mark key={j} className={styles.mark}>{part.text}</mark> : part.text))}
              </p>
            ))}
            {data?.truncated && <p className={styles.note}>The text is very long and is cut here. Open the original for the rest.</p>}
            <p className={styles.foot}>
              Text as stored by the scraper{data?.chars ? ` (${data.chars.toLocaleString()} characters)` : ''}; it can include menu or
              footer lines from the page.
            </p>
          </article>
        )}
      </div>
    </aside>,
    document.body,
  )
}
