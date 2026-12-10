import { useState } from 'react'
import styles from './TrendingNews.module.css'
import { formatDate, formatDateTime, formatTime } from '../../lib/dateFormat'

// The engine appends the place to every title -- "... reunite for Punjab elections (New Delhi, Delhi, India)" -- which the
// location tag already shows. Drop that trailing bracket when its last part names the story's country.
function cleanTitle(title, location) {
  const m = /^(.*\S)\s*\(([^()]+)\)\s*$/.exec(title || '')
  if (!m) return title
  const country = String(location || '').split('·')[0].trim().toLowerCase()
  const last = m[2].split(',').pop().trim().toLowerCase()
  return country && last === country ? m[1] : title
}
// "Domain › Topic › Category › Subtopic": the most specific level, the whole path on hover
const shortTopic = (topic) => String(topic || '').split('›').pop().trim()
const STALE_HOURS = 12

const PHASE = { rising: '↗ Rising', emerging: '✦ Emerging', peaking: '▲ Peaking', fading: '↘ Fading', ended: '■ Ended' }
const REASONS = [
  { key: 'not_important', label: 'Not important' },
  { key: 'not_trending', label: "Not actually trending" },
  { key: 'wrong_country', label: 'Wrong country' },
  { key: 'duplicate', label: 'Duplicate' },
  { key: 'bad_summary', label: 'Bad summary' },
  { key: 'other', label: 'Other' },
]

function VoteRow({ story, value, onVote }) {
  const [open, setOpen] = useState(false)
  const [reasons, setReasons] = useState([])
  const [comment, setComment] = useState('')

  const down = (v) => {
    if (v === -1 && value !== -1) { setOpen(true); return }
    setOpen(false)
    onVote(v === value ? 0 : v)
  }
  const submitDown = () => {
    onVote(-1, { reasons, comment: reasons.includes('other') ? comment.slice(0, 300) : null })
    setOpen(false)
    setReasons([])
    setComment('')
  }

  return (
    <div className={styles.voteArea}>
      <div className={styles.voteButtons}>
        <button type="button" className={`${styles.voteBtn} ${value === 1 ? styles.voteOnUp : ''}`} aria-label="Helpful" onClick={() => down(1)}>👍</button>
        <button type="button" className={`${styles.voteBtn} ${value === -1 ? styles.voteOnDown : ''}`} aria-label="Not helpful" onClick={() => down(-1)}>👎</button>
      </div>
      {open && (
        <div className={styles.reasonsPanel}>
          {REASONS.map(r => (
            <button
              key={r.key}
              type="button"
              className={`${styles.reasonChip} ${reasons.includes(r.key) ? styles.reasonChipOn : ''}`}
              onClick={() => setReasons(prev => prev.includes(r.key) ? prev.filter(x => x !== r.key) : [...prev, r.key])}
            >
              {r.label}
            </button>
          ))}
          {reasons.includes('other') && (
            <textarea
              className={styles.reasonComment}
              maxLength={300}
              placeholder="Say more (optional)"
              value={comment}
              onChange={e => setComment(e.target.value)}
            />
          )}
          <button type="button" className={styles.reasonSubmit} onClick={submitDown}>Send</button>
        </div>
      )}
    </div>
  )
}

function StoryCard({ story, vote, onVote }) {
  const [expanded, setExpanded] = useState(false)
  const latest = story.latest_activity ? new Date(story.latest_activity) : null
  const toggle = () => setExpanded(e => !e)
  return (
    <article className={`${styles.card} ${expanded ? styles.cardOpen : ''}`}>
      <div className={styles.cardHead}>
        <span className={styles.rank}>#{story.rank}</span>
        <button type="button" className={styles.cardTitle} onClick={toggle} aria-expanded={expanded}>
          {cleanTitle(story.title, story.location) || story.topic}
        </button>
        <button type="button" className={styles.expandBtn} onClick={toggle} aria-expanded={expanded}
          aria-label={expanded ? 'Hide sources' : 'Show sources'}>{expanded ? '▴' : '▾'}</button>
      </div>
      <div className={styles.tagsRow}>
        {story.phase && <span className={`${styles.tag} ${styles[`phase_${story.phase}`] || ''}`}>{PHASE[story.phase] || story.phase}</span>}
        <span className={styles.tag}>📍 {story.location}</span>
        {story.topic && story.topic !== 'Mixed topics' && <span className={styles.tag} title={story.topic}>{shortTopic(story.topic)}</span>}
        <span className={styles.metaText}>
          {story.articles} articles · {story.publishers} publishers
          {latest && <> · latest {formatDate(latest)} {formatTime(latest, undefined, { seconds: false })}</>}
        </span>
      </div>
      <p className={`${styles.summary} ${expanded ? '' : styles.summaryClamp}`} onClick={expanded ? undefined : toggle}>
        {story.summary || 'No summary available yet.'}
      </p>
      {expanded && (
        <>
          {story.sources?.length > 0 && (
            <>
            <h3 className={styles.sourcesHeading}>Sources</h3>
            <ul className={styles.sources}>
              {story.sources.map((s, i) => (
                <li key={i}>
                  <span className={styles.sourcePublisher}>{s.publisher}</span>
                  {s.url ? <a href={s.url} target="_blank" rel="noreferrer noopener">{s.title}</a> : <span>{s.title}</span>}
                </li>
              ))}
            </ul>
            </>
          )}
          <div className={styles.cardFoot}>
            <span className={styles.tagMuted}>Was this worth seeing?</span>
            <VoteRow story={story} value={vote ?? 0} onVote={(v, extra) => onVote(story, v, extra)} />
          </div>
        </>
      )}
    </article>
  )
}

function ResultsHeader({ bell, count, loading }) {
  if (!bell) return null
  const asOf = bell.as_of ? new Date(bell.as_of) : null
  const stale = asOf && (Date.now() - asOf.getTime()) / 3_600_000 > STALE_HOURS
  const kw = bell.keyword
  const what = [bell.scope?.label && bell.scope.label !== 'all countries' ? bell.scope.label : null,
    Array.isArray(bell.scope?.tax) ? `${bell.scope.tax.length} topics` : bell.scope?.tax?.name,
    kw?.query ? `“${kw.query}”` : null].filter(Boolean).join(' · ')
  return (
    <header className={styles.resultsHead}>
      <div>
        <h2 className={styles.resultsTitle}>
          {count ? `Top ${count} trending` : 'Nothing trending'}{what ? <> · <span>{what}</span></> : null}
        </h2>
        <span className={styles.metaText}>
          {bell.window?.label}
          {count > 0 && kw?.stories_about_it != null && ` · ${kw.stories_about_it} ${kw.stories_about_it === 1 ? 'story mentions' : 'stories mention'} it`}
        </span>
      </div>
      <div className={styles.resultsMeta}>
        {loading && <span className={styles.updating}><span className="pulse-dot blue" />Updating…</span>}
        {asOf && (
          <span className={stale ? styles.staleText : styles.metaText}
            title={stale ? 'The news pipeline has not published newer data; "last 24 hours" counts back from this time.' : undefined}>
            Data up to {formatDateTime(asOf)}{stale ? ' (not updated since)' : ''}
          </span>
        )}
      </div>
    </header>
  )
}

export default function StoryList({ bell, votes, onVote, loading, slow, error, hasSelection, onRetry, onWiden }) {
  if (!hasSelection) {
    return <section className={styles.storyCard} aria-label="Top trending stories">
      <p className={styles.placeholder}>Choose a country, a topic or a keyword above to see the top trending stories.</p>
    </section>
  }
  if (error && !loading) {
    return <section className={styles.storyCard}>
      <p className={styles.errorText}>{error}</p>
      <button type="button" className={styles.clearBtn} onClick={() => onRetry()}>Try again</button>
    </section>
  }
  if (bell?.needs_selection) {
    return <section className={styles.storyCard}><p className={styles.placeholder}>{bell.message}</p></section>
  }
  const items = bell?.items || []
  return (
    <section className={styles.storyCard} aria-label="Top trending stories" aria-busy={loading}>
      <ResultsHeader bell={bell} count={items.length} loading={loading && items.length > 0} />
      {loading && !items.length && (
        <div className={styles.skeletons} aria-hidden="true">
          {[0, 1, 2, 3].map(i => <div key={i} className={styles.skeleton} />)}
        </div>
      )}
      {loading && slow && (
        <p className={styles.placeholder}>Ranking stories for a new selection takes up to a minute the first time; it is instant after that.</p>
      )}
      {!loading && items.length === 0 && (
        <div className={styles.emptyState}>
          <p className={styles.placeholder}>{bell?.notes?.[0] || 'No trending stories match this filter yet.'}</p>
          {bell?.window?.key !== '7d' && bell?.window?.key !== 'custom' && (
            <button type="button" className={styles.clearBtn} onClick={() => onWiden('7d')}>Try last 7 days</button>
          )}
        </div>
      )}
      <div className={loading && items.length ? styles.listUpdating : undefined}>
        {items.map(story => (
          <StoryCard key={story.story_id} story={story} vote={votes[story.story_id]} onVote={onVote} />
        ))}
      </div>
      {items.length > 0 && bell?.notes?.length > 0 && (
        <p className={styles.footNote}>{bell.notes.join(' ')}</p>
      )}
      {bell?.summary_pending && <p className={styles.pendingNote}>Some summaries are still being written and will appear shortly…</p>}
    </section>
  )
}
