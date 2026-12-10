import styles from './EvgPage.module.css'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { domainLabel, actorName, withEnglish } from './lib/evg'
import Translated from './Translated'
import { TierDot } from './EventsPanel'
import { tierOfLevel } from './lib/evg'
import { useDateFormat } from '../../lib/timezone'


export function StoriesPanel({ onPickEvent, selectedStoryId, onSelectStory, params = {} }) {
  const fmt = useDateFormat()
  const list = useEvgResource(evgUrl('stories', params))
  const detail = useEvgResource(selectedStoryId ? evgUrl(`story/${encodeURIComponent(selectedStoryId)}`) : null, { enabled: !!selectedStoryId })
  if (list.error) return <p className={styles.err}>{list.error}</p>
  return (
    <div>
      <p className={styles.muted}>Click a storyline to follow it: the map, the Events and Actors tabs then show only its tracked events, and Metrics becomes its tracker.</p>
      {list.data && <p className={styles.muted} data-testid="evg-story-count">{list.data.listed} storyline{list.data.listed === 1 ? '' : 's'} with events in the selected dates and filters (of {list.data.total}).</p>}
      {!list.data?.stories?.length && !list.loading && <p className={styles.muted}>No storylines in the selected dates and filters. Widen the date range or clear a filter; storylines form once several events share actors and places across days.</p>}
      {(list.data?.stories || []).map(s => (
        <div key={s.story_id} className={`${styles.card} ${selectedStoryId === s.story_id ? styles.cardSel : ''}`} data-testid="evg-story-card"
          onClick={() => onSelectStory(selectedStoryId === s.story_id ? null : s)}>
          <p className={styles.headline}>{s.title || s.story_id}</p>
          <Translated text={s.title} en={s.title_en} />
          <div className={styles.meta}><span>{domainLabel(s.primary_domain)}</span><span>{s.n_in_range != null && s.n_in_range !== s.n_events ? `${s.n_in_range} of ${s.n_events}` : s.n_events} events · {s.n_items} items</span><span>{s.first_date} → {s.last_date}</span>
            <span className={styles.pill}>{s.phase || 'no phase yet'}</span></div>
          {selectedStoryId === s.story_id && detail.data?.events && (
            <div style={{ marginTop: 8 }} data-testid="evg-story-members">
              {detail.data.events.map(e => (
                <div key={e.event_id} className={styles.row} style={{ marginBottom: 4 }} onClick={ev => { ev.stopPropagation(); onPickEvent(e.event_id, e.lat != null ? { lat: e.lat, lon: e.lon } : null) }}>
                  <TierDot tier={e.tier || tierOfLevel(e.sev_level)} /><span style={{ fontSize: 12 }}>{fmt.dateTime(e.first_seen)} · {e.headline}{e.headline_en && e.headline_en.trim() !== (e.headline || '').trim() ? <i className={styles.muted}> · EN {e.headline_en}</i> : null}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

export function ActorsPanel({ params }) {
  const { data, error, loading } = useEvgResource(evgUrl('actors', params))
  if (error) return <p className={styles.err}>{error}</p>
  if (loading && !data) return <p className={styles.muted}>Loading…</p>
  const top = (role) => (data?.top || []).filter(t => t.role === role).slice(0, 12)
  return (
    <div>
      <p className={styles.h3} style={{ marginTop: 0 }}>Initiator → target (items stating both)</p>
      {data?.edges?.length ? (
        <table className={styles.table}>
          <thead><tr><th>Initiator</th><th></th><th>Target</th><th>Items</th><th>Events</th></tr></thead>
          <tbody>{data.edges.slice(0, 40).map((e, i) => <tr key={i}><td>{withEnglish(actorName(e.initiator), e.initiator_en)}</td><td>→</td><td>{withEnglish(actorName(e.target), e.target_en)}</td><td>{e.n}</td><td>{e.events}</td></tr>)}</tbody>
        </table>
      ) : <p className={styles.muted}>No item in this window names both an initiator and a target.</p>}
      {['initiator', 'target'].map(role => (
        <div key={role}>
          <p className={styles.h3}>Top {role}s</p>
          <table className={styles.table}><tbody>{top(role).map(a => <tr key={a.actor}><td>{withEnglish(actorName(a.actor), a.name_en)}</td><td>{a.n}</td></tr>)}</tbody></table>
        </div>
      ))}
    </div>
  )
}
