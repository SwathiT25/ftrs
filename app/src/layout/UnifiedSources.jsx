import { citationHost, safeCitationUrl } from '../data/chatEndpoints'
import { formatAnswerTiming } from '../data/unifiedChat'

/** "26s" beside the answer's Copy button / time (timings_ms.ttft_ms); nothing while streaming or without timings.
 *  `className` lets each chat surface give it the same look as its own time stamp. */
export function UnifiedAnswerTiming({ message, className = '' }) {
  if (!message?.unified || message.streaming) return null
  const label = formatAnswerTiming(message.timings)
  return label ? <span className={`unified-answer-timing ${className}`.trim()}>{label}</span> : null
}

const BAND_LABEL = { high: 'High', medium: 'Medium', low: 'Low' }

const COLOUR_TITLE = {
  trusted: 'Trusted source',
  green: 'Relevant to the question',
  yellow: 'Less relevant to the question',
}

const SUPPORT_TITLE = {
  supported: 'Supports the answer',
  partial: 'Partly supports the answer',
  unsupported: 'Does not clearly support the answer',
}

/** Per-source indicator from the backend (unified_chat/source_score.py); nothing when absent. Its `display`
 *  (UNIFIED_CHAT_SOURCE_SCORE_DISPLAY) picks a green/yellow dot with no number -- by how well the source backs
 *  the answer ("support", the default) or by relevance ("colour") -- or the 0-1 score chip ("score"). */
function SourceScore({ score, source }) {
  if (score?.display === 'support' || score?.display === 'colour') {
    const colour = score.colour === 'green' ? 'green' : 'yellow'
    const support = score.display === 'support'
    // Trusted News (curated trusted feeds, SATP) is always green (set by the backend) and carries a "T"; in support
    // mode the hover text still says how well it backs the answer.
    const trusted = source === 'news' && score.trusted === true && colour === 'green'
    const meaning = support ? SUPPORT_TITLE[score.support] || SUPPORT_TITLE.partial : COLOUR_TITLE[colour]
    const title = trusted ? (support ? `${COLOUR_TITLE.trusted} · ${meaning}` : COLOUR_TITLE.trusted) : meaning
    return (
      <span className={`unified-source-dot unified-source-dot--${colour}`} title={title} aria-label={title} role="img">
        {trusted && <span className="unified-source-dot-mark" aria-hidden="true">T</span>}
      </span>
    )
  }
  const value = Number(score?.value)
  if (!score || !Number.isFinite(value)) return null
  const band = BAND_LABEL[score.band] ? score.band : 'low'
  // Every Social source counts as trusted, so trust only distinguishes News sources: label it there alone.
  const isNews = source === 'news'
  const parts = [`Relevance ${Number(score.relevance).toFixed(2)}`]
  if (isNews) parts.push(score.trusted ? 'trusted source' : 'not on the trusted list')
  if (isNews && Number(score.outlets) > 1) parts.push(`backed by ${score.outlets} outlets in the answer`)
  return (
    <span className={`unified-source-score unified-source-score--${band}`} title={`Source score ${value.toFixed(2)} · ${parts.join(' · ')}`}>
      {value.toFixed(2)}{isNews && score.trusted && <span className="unified-source-trusted"> · Trusted</span>}
    </span>
  )
}

/** Numbered source rows under a unified answer; shared by both chat surfaces. */
export default function UnifiedSources({ message }) {
  if (!message?.unified || !message.citations?.length) return null
  return (
    <div className="unified-sources">
      <div className="unified-sources-head">Sources · {message.citations.length}</div>
      <ol className="unified-sources-list">
        {message.citations.map((citation, index) => {
          const url = safeCitationUrl?.(citation?.url)
          const id = citation?.id || String(index + 1)
          // Social posts carry no title: name the platform instead of the bare word "social".
          const platform = typeof citation?.platform === 'string' && citation.platform.trim()
          const label = (typeof citation?.title === 'string' && citation.title.trim())
            || (citation?.source === 'social' ? `${platform ? platform.charAt(0).toUpperCase() + platform.slice(1) : 'Social media'} post` : '')
            || (citation?.source === 'news' ? 'News article' : '')
            || `Source ${index + 1}`
          const host = citationHost?.(citation) || ''
          return (
            <li className="unified-source" key={citation?.id || index}>
              <span className="unified-cite-chip">{id}</span>
              <span className="unified-source-text">
                {url
                  ? <a className="unified-source-title" href={url} target="_blank" rel="noopener noreferrer" title={label}>{label}</a>
                  : <span className="unified-source-title" title={label}>{label}</span>}
                {host && <span className="unified-source-host">{host}</span>}
              </span>
              <SourceScore score={citation?.score} source={citation?.source} />
            </li>
          )
        })}
      </ol>
    </div>
  )
}
