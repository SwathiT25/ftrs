import { useMemo, useState } from 'react'
import styles from './EvgPage.module.css'
import Translated from './Translated'
import { useOpenArticle } from './articleContext'
import WatchStar from './WatchStar'
import EvgValidationDrawer, { useValidatedEvents } from './EvgValidationDrawer'
import EventPills from './EventPills'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { TIER_COLOR } from '../S2Grid/tierColor'
import { LOC_LEVEL, LOC_SOURCE, TIME_BASIS, actorsLine, laneLabel, selectionLabel, tierBreakdown, domainLabel, pastLabel, PAST_NOTE, rollingMeta } from './lib/evg'
import { useDateFormat } from '../../lib/timezone'

const host = (url) => { try { return new URL(url).hostname.replace(/^www\./, '') } catch { return '' } }

export function Articles({ id }) {
  const fmt = useDateFormat()
  const openArticle = useOpenArticle()
  const { data, error, loading } = useEvgResource(evgUrl(`event/${encodeURIComponent(id)}`))
  if (loading && !data) return <p className={styles.muted}>Loading articles…</p>
  if (error) return <p className={styles.err}>{error}</p>
  return (
    <div className={styles.popArticles}>
      {(data?.items || []).map(it => (
        <div key={it.item_uid} className={styles.popArticle}>
          <button className={styles.linkBtn} style={{ textAlign: 'left' }} onClick={() => openArticle(it.article_id, { eventId: it.event_id })} data-testid="evg-open-article" title="Open the article">{it.title || it.headline || it.url}</button>
          {it.url && <a href={it.url} target="_blank" rel="noreferrer noopener" style={{ fontSize: 11, marginLeft: 6 }} title={it.url}>original ↗</a>}
          <Translated text={it.title || it.headline} en={it.title_en || it.headline_en} />
          <div className={styles.meta}>
            <span>{laneLabel(it.lane)}</span><span>{it.source || host(it.url)}</span><span>{fmt.dateTime(it.event_time)}</span>
            <span className={`${styles.pill} ${TIME_BASIS[it.time_basis]?.weak ? styles.pillWeak : ''}`}>{TIME_BASIS[it.time_basis]?.label || it.time_basis}</span>
          </div>
        </div>
      ))}
    </div>
  )
}

/**
 * The popup next to the clicked cell / place (the S2 grid's event popup, for EVG events): the events in that cell, most severe first, each with its
 * place and where that place came from, the actors, a source link, and its articles on demand. Row click = open the event in the right panel.
 */
export default function EvgPopup({ selection, params, selected, articlesFor = null, storyId = null, onOpenEvent, onClose, onOpenTracker, onOpenStory, onOpenArticles }) {
  const fmt = useDateFormat()
  const [validating, setValidating] = useState(null)      // the event_id whose validation drawer is open
  const list = useEvgResource(evgUrl('events', { ...params, sort: 'severity', limit: 200 }))
  const d = list.data
  const events = useMemo(() => d?.events || [], [d])
  const ids = useMemo(() => events.map(e => e.event_id), [events])
  const { validated, markSaved } = useValidatedEvents(ids)
  const sub = selection.kind === 'cell'
    ? `${selection.cell.n_loc} place${selection.cell.n_loc === 1 ? '' : 's'} · ${tierBreakdown(selection.cell)}`
    : `${selection.point.lat.toFixed(2)}, ${selection.point.lon.toFixed(2)} · ${tierBreakdown(selection.point)}`
  return (
    <div className={styles.pop}>
      <div className={styles.popHead}>
        <div style={{ minWidth: 0 }}>
          <div className={styles.popTitle}>{selectionLabel(selection)}</div>
          <div className={styles.muted}>{sub}</div>
        </div>
        <button className={styles.popClose} onClick={onClose} aria-label="Close">✕</button>
      </div>
      <div className={styles.popBody}>
        {list.loading && !d && <p className={styles.muted}>Loading…</p>}
        {list.error && <p className={styles.err}>{list.error}</p>}
        {d && <p className={styles.muted}>{d.total_events} event{d.total_events === 1 ? '' : 's'}{d.total_events > events.length ? ` (top ${events.length} by severity)` : ''}</p>}
        {events.map(ev => {
          const approx = LOC_LEVEL[ev.loc_level]?.approx
          const actors = actorsLine(ev)
          return (
            <div key={ev.event_id} className={`${styles.popRow} ${ev.event_id === selected ? styles.cardSel : ''}`}>
              <div className={styles.cardHead} onClick={() => onOpenEvent(ev.event_id)} style={{ cursor: 'pointer' }}>
                <span className={styles.dot} style={{ background: TIER_COLOR[ev.tier] || '#7d8590', marginTop: 4, flex: 'none' }} />
                <p className={styles.headline}>{ev.headline || '(no headline)'}</p>
                <WatchStar id={ev.event_id} n={ev.n_articles} />
              </div>
              <Translated text={ev.headline} en={ev.headline_en} />
              <EventPills ev={ev} validated={!!validated[ev.event_id]} active={{ tracking: ev.event_id === selected, articles: ev.event_id === articlesFor, storyline: !!ev.story && ev.story.story_id === storyId }} onOpenTracker={onOpenTracker} onOpenStory={onOpenStory} onOpenArticles={onOpenArticles} onValidate={setValidating} />
              <div className={styles.meta}>
                {ev.primary_domain && <span className={styles.pill} title={domainLabel(ev.primary_domain)}>{domainLabel(ev.primary_domain)}</span>}
                {ev.past && <span className={`${styles.pill} ${styles.pillWeak}`} title={PAST_NOTE} data-testid="evg-past-pill">{pastLabel(ev)}</span>}
                <span>{ev.loc_name || 'no place'}{approx ? ' (approx.)' : ''}</span>
                <span>{fmt.dateTime(ev.last_seen)}</span>
                <span>{ev.n_articles} article{ev.n_articles === 1 ? '' : 's'} · {ev.n_sources} source{ev.n_sources === 1 ? '' : 's'}</span>
                {rollingMeta(ev) && <span title="mean of the event's daily severity over its last 3 news days (quiet days skipped)" data-testid="evg-popup-rolling">{rollingMeta(ev)}</span>}
                {actors && <span>{actors}</span>}
              </div>
              <div className={styles.meta}>
                {ev.loc_source && <span title={LOC_SOURCE[ev.loc_source] || ev.loc_source}>place: {ev.loc_source.replace(/_/g, ' ')}</span>}
                {ev.url && <a href={ev.url} target="_blank" rel="noreferrer noopener">↗ {host(ev.url)}</a>}
              </div>
            </div>
          )
        })}
        {d && !events.length && <p className={styles.muted}>No events in this selection with the current filters.</p>}
      </div>
      {validating && <EvgValidationDrawer key={validating} eventId={validating} onClose={() => setValidating(null)} onSaved={markSaved} onOpenTracker={onOpenTracker} />}
    </div>
  )
}
