import styles from './EvgPage.module.css'

/**
 * What else the event is part of, shown only when it is: "Tracking" (it has 2 or more articles, so it is on the Tracking board) and its storyline (a chain of related events).
 * Each is a button that takes the viewer there: the event's tracker, or the storyline's tracker.
 */
export default function EventLinks({ ev, onOpenTracker, onOpenStory }) {
  if (!ev || (!ev.tracked && !ev.story)) return null
  const st = ev.story
  return (
    <div className={styles.meta} style={{ marginTop: 2 }} data-testid="evg-event-links">
      {ev.tracked && (
        <button type="button" className={`${styles.pill} ${styles.linkPill}`} onClick={(e) => { e.stopPropagation(); onOpenTracker?.(ev.event_id) }} data-testid="evg-link-tracking"
          title={`${ev.n_articles} articles so far: this event is followed on the Tracking tab. Click to open its tracker.`}>Tracking</button>
      )}
      {st && (
        <button type="button" className={`${styles.pill} ${styles.linkPill}`} onClick={(e) => { e.stopPropagation(); onOpenStory?.({ story_id: st.story_id, title: st.title }) }} data-testid="evg-link-storyline"
          title={`Storyline: ${st.title || st.story_id}\n${st.n_events} events${st.phase ? ` · ${st.phase}` : ''}. Click to open the storyline.`}>
          Storyline · {(st.title || st.story_id).slice(0, 42)}{(st.title || '').length > 42 ? '…' : ''}
        </button>
      )}
    </div>
  )
}
