import styles from './EvgPage.module.css'

/**
 * The row of blue pills under an event, the same everywhere an event is listed (the map popup, the "No location" panel): **Tracking** opens the event's tracker and metrics in
 * the right panel, **Storyline** (when it belongs to one) opens the storyline there, **Articles · N** opens its articles, **Validate** opens the validation form (✓ Validated once done).
 * `active` says which of the three is showing in the right panel for this event ({ tracking, storyline, articles }, each true or false): that pill is drawn lit, and clicking it again
 * is what closes the panel (the page's handlers toggle).
 */
export default function EventPills({ ev, validated = false, active = null, onOpenTracker, onOpenStory, onOpenArticles, onValidate }) {
  const stop = (fn) => (e) => { e.stopPropagation(); fn?.() }
  const cls = `${styles.pill} ${styles.linkPill}`
  const on = (k) => (active?.[k] ? ` ${styles.linkPillOn}` : '')
  return (
    <div className={styles.meta} style={{ marginTop: 2 }} data-testid="evg-event-links">
      {onOpenTracker && (
        <button type="button" className={cls + on('tracking')} aria-pressed={!!active?.tracking} onClick={stop(() => onOpenTracker(ev.event_id))} data-testid="evg-link-tracking" title={active?.tracking ? "Close this event's tracker (back to the metrics)" : "Open this event's tracker and metrics in the right panel"}>Tracking</button>
      )}
      {ev.story && onOpenStory && (
        <button type="button" className={cls + on('storyline')} aria-pressed={!!active?.storyline} onClick={stop(() => onOpenStory({ story_id: ev.story.story_id, title: ev.story.title }))} data-testid="evg-link-storyline"
          title={`Storyline: ${ev.story.title || ev.story.story_id}\n${ev.story.n_events} events${ev.story.phase ? ` · ${ev.story.phase}` : ''}. ${active?.storyline ? 'Click again to close it.' : 'Opens the storyline in the right panel.'}`}>
          Storyline · {(ev.story.title || ev.story.story_id).slice(0, 42)}{(ev.story.title || '').length > 42 ? '…' : ''}
        </button>
      )}
      {onOpenArticles && (
        <button type="button" className={cls + on('articles')} aria-pressed={!!active?.articles} onClick={stop(() => onOpenArticles(ev.event_id))} data-testid="evg-link-articles" title={active?.articles ? 'Close the articles (back to the metrics)' : "Open this event's articles (and its actors)"}>Articles · {ev.n_articles ?? ev.n_items ?? 0}</button>
      )}
      {onValidate && (
        <button type="button" className={cls} onClick={stop(() => onValidate(ev.event_id))} data-testid="evg-validate"
          title={validated ? 'You validated this event: open your answers' : 'Validate this event: is it real, is the place, class and the actors right'}>{validated ? '✓ Validated' : 'Validate'}</button>
      )}
    </div>
  )
}
