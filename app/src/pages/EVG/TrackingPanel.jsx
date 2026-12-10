import { useEffect, useState } from 'react'
import styles from './EvgPage.module.css'
import Translated from './Translated'
import Sparkline from './Sparkline'
import WatchStar from './WatchStar'
import { TierDot } from './EventsPanel'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { useWatch } from './watchContext'
import { TRACK_SORTS, TRACK_SPANS, TRACK_STATES, changedSince, lifeText, pastLabel, trackState, sevText, sevDelta, rollingMeta } from './lib/evg'

const stateClass = (s) => styles['state' + (s || '').charAt(0).toUpperCase() + (s || '').slice(1)] || ''

/** One row of the board: the event, its state, a trend line, what it gained in the last 24 h and since the viewer looked. Click = follow it. */
function TrackRow({ ev, seen, onFollow }) {
  const st = trackState(ev.state)
  const delta = ev.pinned ? changedSince(ev, seen) : null
  return (
    <div className={styles.trackRow} onClick={() => onFollow(ev)} data-testid="evg-track-row" data-state={ev.state}>
      <div className={styles.trackHead}>
        <TierDot tier={ev.tier} />
        <p className={styles.headline}>{ev.headline || '(no headline)'}</p>
        <WatchStar id={ev.event_id} n={ev.n_articles} />
      </div>
      <Translated text={ev.headline} en={ev.headline_en} />
      <div className={styles.trackMeta}>
        <span className={`${styles.pill} ${stateClass(ev.state)}`} title={st.note}>{st.label}</span>
        <Sparkline values={ev.spark} />
        <span>{ev.n_articles} article{ev.n_articles === 1 ? '' : 's'} · {ev.n_outlets} outlet{ev.n_outlets === 1 ? '' : 's'}</span>
        <span title="first to last article" data-testid="evg-life">running {lifeText(ev.span_days)}</span>
        <span title={`previous 24 h: ${ev.added_prev_24h}`}>+{ev.added_24h} in 24 h</span>
        {ev.sev_s != null && <span title="severity now (0 to 1), and its change since the event's first run">severity {sevText(ev.sev_s)}{ev.sev_delta ? ` (${sevDelta(ev.sev_delta)})` : ''}</span>}
        {rollingMeta(ev) && <span title="mean of the event's daily severity over its last 3 news days (quiet days skipped), and its change since the previous news day" data-testid="evg-track-rolling">{rollingMeta(ev)}</span>}
        {ev.burst >= 1 && <span className={`${styles.pill} ${styles.pillWeak}`} title="the latest day with articles was a burst (an unusually busy day)">{ev.burst >= 2 ? 'strong burst' : 'burst'}</span>}
        {ev.past && <span className={`${styles.pill} ${styles.pillWeak}`}>{pastLabel(ev)}</span>}
        {delta > 0 && <span className={styles.newBadge} data-testid="evg-new-since">+{delta} new since you looked</span>}
      </div>
    </div>
  )
}

/**
 * The Event Tracking board: events that are growing (2+ articles), plus the events the viewer pinned. Sorted by how fast they are growing by default; the state chips
 * and the sort change what is listed. Clicking an event follows it (the page switches to that event).
 */
export default function TrackingPanel({ onFollow, onListed, params = {}, filtersOnly = false }) {
  const { watch, remove } = useWatch()
  const [state, setState] = useState('all')
  const [sort, setSort] = useState('growth')
  const [watchOnly, setWatchOnly] = useState(false)
  const [span, setSpan] = useState('all')
  const [top, setTop] = useState('all')        // Tracked filters: show only the first N events of the ranking (what the sort then decides)
  const { data, error, loading } = useEvgResource(evgUrl('tracking', { ...params, watch: watch.ids, state: state === 'all' ? undefined : state, sort, span: span === 'all' ? undefined : span }), { pollMs: 30000 })
  const events = data?.events || []
  const pinned = events.filter(e => e.pinned)
  const auto = events.filter(e => !e.pinned)
  // the map follows this board: report exactly the events it lists (the watchlist, plus the automatic ones unless "watchlist only")
  const listed = watchOnly ? pinned : events
  const shown = top === 'all' ? listed : listed.slice(0, Number(top))      // the server sends the events already ranked by `sort`: the top N are the first N
  const listedKey = data ? shown.map(e => e.event_id).sort().join(',') : null          // sorted ids: a re-order alone never re-requests the map
  useEffect(() => {
    onListed?.(listedKey === null ? null : listedKey.split(',').filter(Boolean))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [listedKey])
  // leaving the board: the map goes back to the rail's filters
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => () => onListed?.(null), [])
  if (error) return <p className={styles.err}>{error}</p>
  const total = Object.values(data?.counts || {}).reduce((a, b) => a + b, 0)
  return (
    <div data-testid="evg-tracking">
      {data?.filtered_pins > 0 && <p className={styles.muted} data-testid="evg-track-filtered-pins">{data.filtered_pins} pinned event{data.filtered_pins === 1 ? ' is' : 's are'} hidden by the date range and filters on the left (country, domain, source, severity…).</p>}
      {!filtersOnly && <p className={styles.muted}>Events that keep gaining articles are tracked automatically (2 or more articles). Pin ☆ any event to keep it on your watchlist; the watchlist is kept in this browser only. Click an event to follow it.</p>}
      {filtersOnly && (
        <div className={styles.row} data-testid="evg-track-top">
          <label className={styles.muted}>Show{' '}
            <select className={styles.select} style={{ width: 'auto' }} value={top} onChange={e => setTop(e.target.value)} data-testid="evg-track-top-n" title="How many of the tracked events the grid shows">
              <option value="all">all</option>{[10, 25, 50, 100, 200].map(n => <option key={n} value={n}>top {n}</option>)}
            </select>
          </label>
          <label className={styles.muted}>ranked by{' '}
            <select className={styles.select} style={{ width: 'auto' }} value={sort} disabled={top === 'all'} onChange={e => setSort(e.target.value)} data-testid="evg-track-sort" title={top === 'all' ? 'Choose "top N" to rank the events: the ranking decides which ones the grid shows' : 'The ranking that decides which events are the top ones'}>
              {TRACK_SORTS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </label>
        </div>
      )}
      <div className={styles.row}>
        {!filtersOnly && (
          <select className={styles.select} style={{ width: 'auto' }} value={sort} onChange={e => setSort(e.target.value)} data-testid="evg-track-sort">
            {TRACK_SORTS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
        )}
        <select className={styles.select} style={{ width: 'auto' }} value={span} onChange={e => setSpan(e.target.value)} data-testid="evg-track-span" title="Only events whose latest article is within this long of the end of the data">
          {TRACK_SPANS.map(([k, l]) => <option key={k} value={k}>active: {l}</option>)}
        </select>
        <label className={styles.check}><input type="checkbox" checked={watchOnly} onChange={e => setWatchOnly(e.target.checked)} />watchlist only</label>
      </div>
      <div className={styles.chips} data-testid="evg-track-chips">
        <button className={`${styles.chipBtn} ${state === 'all' ? styles.chipOn : ''}`} onClick={() => setState('all')}>all{data ? ` (${total})` : ''}</button>
        {TRACK_STATES.map(st => (
          <button key={st} className={`${styles.chipBtn} ${state === st ? styles.chipOn : ''}`} onClick={() => setState(st)} title={trackState(st).note} data-testid={`evg-track-chip-${st}`}>
            {st}{data?.counts?.[st] != null ? ` (${data.counts[st]})` : ''}
          </button>
        ))}
      </div>
      {loading && !data && <p className={styles.muted}>Loading…</p>}
      {filtersOnly && (
        <p className={styles.muted} data-testid="evg-track-summary">
          {data ? `The grid shows ${shown.length} tracked event${shown.length === 1 ? '' : 's'}${top === 'all' ? '' : ` (the top ${top} by ${TRACK_SORTS.find(x => x[0] === sort)?.[1]}, of ${listed.length} that match)`}. Click a cell or dot to open them, and Tracking on an event for its tracker.` : 'Loading…'}
          {data?.capped && !watchOnly ? ` (the ${data.total_auto} most recently updated of the tracked events; narrow the date range or a filter to see the rest)` : ''}
        </p>
      )}
      {filtersOnly ? null : <>
      <p className={styles.h3}>Watchlist ({watch.ids.length})</p>
      {!watch.ids.length && <p className={styles.muted}>Nothing pinned yet. Click ☆ on an event (here, in the Events list, on the map popup or in an event) to follow it here.</p>}
      {pinned.map(ev => <TrackRow key={ev.event_id} ev={ev} seen={watch.seen[ev.event_id]} onFollow={onFollow} />)}
      {(data?.unavailable || []).map(u => (
        <div key={u.event_id} className={styles.trackRow} style={{ cursor: 'default' }} data-testid="evg-track-unavailable">
          <div className={styles.trackHead}>
            <p className={styles.headline}>{u.headline || u.event_id}</p>
            <button className={styles.btn} onClick={() => remove(u.event_id)} title="Remove from the watchlist">remove</button>
          </div>
          <div className={styles.trackMeta}>
            {u.merged_into
              ? <span>merged into <a href="#" onClick={(e) => { e.preventDefault(); onFollow({ event_id: u.merged_into, headline: u.merged_headline }) }}>{u.merged_headline || u.merged_into}</a></span>
              : <span>{u.status === 'unknown' ? 'no longer in the data' : `status: ${u.status}`}</span>}
          </div>
        </div>
      ))}

      {!watchOnly && (
        <>
          <p className={styles.h3}>Tracked automatically ({auto.length}{state !== 'all' ? ` ${state}` : ''} of {data?.total_auto ?? 0})</p>
          {data?.capped && <p className={styles.muted} data-testid="evg-track-capped">Showing the {data.total_auto} most recently updated tracked events. Narrow the date range or a filter to see the rest.</p>}
          {data && !auto.length && <p className={styles.muted}>No event matches.</p>}
          {auto.map(ev => <TrackRow key={ev.event_id} ev={ev} onFollow={onFollow} />)}
        </>
      )}
      </>}
    </div>
  )
}
