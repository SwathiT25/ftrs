import { Fragment, useMemo, useState } from 'react'
import styles from './EvgPage.module.css'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { TIER_COLOR } from '../S2Grid/tierColor'
import { LOC_LEVEL, LOC_SOURCE, TIME_BASIS, TIME_CONF, isNewSince, laneLabel, laneShares, locationCaption, actorsLine, actorName, withEnglish, domainLabel, pastLabel, PAST_NOTE, dmy, trimDaily, dayOf, runNewsTime, sevText } from './lib/evg'
import { useDateFormat } from '../../lib/timezone'
import { SEVERITY_METHOD, factorInfo } from './lib/severityFactors'
import EventPills from './EventPills'
import EvgValidationDrawer, { useValidatedEvents } from './EvgValidationDrawer'
import Translated from './Translated'
import { useOpenArticle } from './articleContext'
import { Chart } from './metricParts'
import WatchStar from './WatchStar'
import { dailyBars } from './storyCharts'

const LANE_COLOR = { gdelt: '#3987e5', trusted: '#2ea86a', satp: '#d95926' }

// The per-factor severity table (intensity, actor salience, novelty ...) and its glossary are not shown; the severity score and level of an event still are. Set to true to bring them back.
const SHOW_SEVERITY_FACTORS = false

export function LaneBar({ mix }) {
  const parts = laneShares(mix)
  return (
    <div className={styles.bar} title={parts.map(p => `${laneLabel(p.lane)} ${p.n}`).join(' · ')}>
      {parts.map(p => <div key={p.lane} style={{ width: `${p.share * 100}%`, background: LANE_COLOR[p.lane] || '#7d8590' }} />)}
    </div>
  )
}

export function TierDot({ tier }) {
  return <span className={styles.dot} style={{ background: TIER_COLOR[tier] || '#7d8590', marginTop: 4, flex: 'none' }} />
}

function EventCard({ ev, selected, isNew, onSelect, onOpenTracker, onOpenStory, onOpenArticles, onValidate, validated }) {
  const fmt = useDateFormat()
  const approx = LOC_LEVEL[ev.loc_level]?.approx
  return (
    <div className={`${styles.card} ${selected ? styles.cardSel : ''} ${isNew ? styles.cardNew : ''}`} onClick={() => onSelect(ev.event_id, ev.lat != null ? { lat: ev.lat, lon: ev.lon } : null)}>
      <div className={styles.cardHead}>
        <TierDot tier={ev.tier} />
        <p className={styles.headline}>{ev.headline || '(no headline)'}</p>
        <WatchStar id={ev.event_id} n={ev.n_articles} />
        <Translated text={ev.headline} en={ev.headline_en} />
      </div>
      <EventPills ev={ev} validated={validated} onOpenTracker={onOpenTracker} onOpenStory={onOpenStory} onOpenArticles={onOpenArticles} onValidate={onValidate} />
      <div className={styles.meta}>
        <span className={styles.pill} title={domainLabel(ev.primary_domain)}>{domainLabel(ev.primary_domain)}</span>
        <span>{ev.n_items} items · {ev.n_sources} sources</span>
        <span>{ev.loc_name ? `${ev.loc_name}${approx ? ' (approx.)' : ''}` : 'no location'}</span>
        <span>{fmt.dateTime(ev.last_seen)}</span>
        {ev.sev_s != null && <span>severity {sevText(ev.sev_s)}</span>}
        {actorsLine(ev) && <span>{actorsLine(ev)}</span>}
        {isNew && <span className={styles.pill}>updated</span>}
        {ev.past && <span className={`${styles.pill} ${styles.pillWeak}`} title={PAST_NOTE} data-testid="evg-past-pill">{pastLabel(ev)}</span>}
        {ev.time_conf !== 'good' && <span className={`${styles.pill} ${styles.pillWeak}`} title={TIME_CONF[ev.time_conf]}>time {ev.time_conf}</span>}
      </div>
      <LaneBar mix={ev.lane_mix} />
    </div>
  )
}

/** The outlets of an event with a link to each one's article(s); a number alone cannot say which outlets they are. */
function Outlets({ outlets }) {
  return (
    <div data-testid="evg-outlets" style={{ margin: '6px 0 4px' }}>
      <p className={styles.h3} style={{ marginTop: 6 }}>Outlets ({outlets.length})</p>
      <div style={{ fontSize: 12, lineHeight: 1.7, display: 'flex', flexWrap: 'wrap', gap: '0 12px' }}>
        {outlets.map(o => (
          <span key={o.host} style={{ whiteSpace: 'nowrap', maxWidth: '100%', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {o.urls[0]?.url ? <a href={o.urls[0].url} target="_blank" rel="noreferrer noopener" title={o.urls[0].title || o.host}>{o.host}</a> : o.host}
            {o.n > 1 && <span className={styles.muted}> ×{o.n}</span>}
          </span>
        ))}
      </div>
    </div>
  )
}

/** One pipeline run of the Growth table: its number, time, the count of the articles it added and, one per line, their addresses (hover for the headline). */
export function RunTime({ t, fmt }) {
  const w = runNewsTime(t)
  const range = w.from && w.to && Math.abs(new Date(w.to) - new Date(w.from)) > 60e3
  return (
    <>
      {w.from ? fmt.dateTime(w.from) : '–'}
      {range && <div className={styles.muted} style={{ fontSize: 11 }}>→ {fmt.dateTime(w.to)}</div>}
      {w.processed && <div className={styles.muted} style={{ fontSize: 11 }} title="When the worker processed this run. The news itself is from the time above.">processed {fmt.dateTime(w.processed)}</div>}
    </>
  )
}

export function GrowthRows({ t, fmt }) {
  const openArticle = useOpenArticle()
  const shown = (u) => u.replace(/^[a-z]+:\/\/(www\.)?/i, '').replace(/\/$/, '')
  const more = t.n_added - t.added.length
  const span = t.added.length + (more > 0 ? 1 : 0)
  const top = { verticalAlign: 'top' }
  return (
    <Fragment>
      {t.added.map((a, i) => (
        <tr key={i}>
          {i === 0 && <><td rowSpan={span} style={top}>#{t.run_id}</td><td rowSpan={span} style={top}><RunTime t={t} fmt={fmt} /></td><td rowSpan={span} style={top}>{t.n_added}</td></>}
          <td style={{ width: '100%', maxWidth: 0, borderBottom: i < span - 1 ? 'none' : undefined, padding: '2px 6px', fontSize: 11 }}>
            <div style={{ display: 'flex', gap: 6 }}>
              <span className={styles.muted} style={{ flex: 'none', minWidth: 16, textAlign: 'right' }}>{i + 1}.</span>
              {a.url
                ? <a href={a.url} target="_blank" rel="noreferrer noopener" title={`${a.title || ''}\n${a.url}\n(click: open the article)`.trim()} style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                  onClick={(e) => { if (a.article_id && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0) { e.preventDefault(); openArticle(a.article_id) } }}>{shown(a.url)}</a>
                : <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{a.title || ''}</span>}
            </div>
          </td>
          {i === 0 && <td rowSpan={span} style={top}>{sevText(t.sev_s)}</td>}
        </tr>
      ))}
      {more > 0 && <tr><td className={styles.muted} style={{ padding: '2px 6px 2px 28px', fontSize: 11 }}>… and {more} more</td></tr>}
    </Fragment>
  )
}

/** The event's own daily metrics (the worker's dynamics): articles per day, velocity, acceleration and burst, so the event can be followed across its timeline. */
export function ActivityByDay({ daily, firstSeen, tz }) {
  const rows = trimDaily(daily, firstSeen ? dayOf(firstSeen, tz) : null)
  if (rows.length < 2) return null
  const sg = (v) => (v == null ? '–' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${(Math.round(Math.abs(v) * 10) / 10).toString()}`)
  return (
    <div data-testid="evg-event-daily">
      <p className={styles.h3}>Activity by day</p>
      <Chart rows={rows} draw={(h, r) => dailyBars(h, r, { title: 'Articles per day', sub: 'bar colour = burst state of the day', h: 100 })} />
      <table className={styles.table}>
        <thead><tr><th>Day</th><th>Articles</th><th>Outlets</th><th>Velocity</th><th>Accel.</th><th>Burst</th></tr></thead>
        <tbody>{rows.map(r => (
          <tr key={r.day}><td>{dmy(r.day)}{r.partial_day ? ' *' : ''}</td><td>{r.items ?? 0}</td><td>{r.unique_sources ?? 0}</td><td>{sg(r.velocity)}</td><td>{sg(r.acceleration)}</td>
            <td>{r.insufficient_history ? <span className={styles.muted} title="needs 5 earlier days">–</span> : ['normal', 'burst', 'strong'][r.burst] || '–'}</td></tr>
        ))}</tbody>
      </table>
      <p className={styles.muted}>* the day is not over. Days are publication days (IST). Velocity and acceleration are in articles per day, smoothed over 3 days; burst needs 5 earlier days of history.</p>
    </div>
  )
}

export function EventDrawer({ id, onBack, onTrack }) {
  const fmt = useDateFormat()
  const openArticle = useOpenArticle()
  const { data, error, loading } = useEvgResource(evgUrl(`event/${encodeURIComponent(id)}`))
  if (loading && !data) return <p className={styles.muted}>Loading…</p>
  if (error) return <p className={styles.err}>{error}</p>
  if (!data?.event) return <p className={styles.muted}>Event not found (it may have been merged).</p>
  const e = data.event
  const factors = e.sev_factors ? Object.entries(e.sev_factors).sort((a, b) => (b[1]?.contribution || 0) - (a[1]?.contribution || 0)) : []
  return (
    <div data-testid="evg-event-drawer">
      <div className={styles.row} style={{ marginBottom: 0 }}>
        <button className={styles.btn} onClick={onBack}>← all events</button>
        {onTrack && <button className={styles.btn} onClick={() => onTrack({ event_id: e.event_id, headline: e.headline, lat: e.lat, lon: e.lon })} data-testid="evg-track-this" title="Follow this event: the map, the lists and the Tracking tab show only it">Track this event</button>}
        <WatchStar id={e.event_id} n={e.n_articles} />
      </div>
      <h2 className={styles.headline} style={{ fontSize: 15, margin: '10px 0 4px' }}>{e.headline}</h2>
      <Translated text={e.headline} en={e.headline_en} />
      <div className={styles.meta}><span>{e.event_id}</span><span>{domainLabel(e.primary_domain)}{e.category_id ? ` · ${e.category_id}` : ''}</span><span>{e.status}</span></div>
      <p style={{ fontSize: 13 }}>{e.summary}</p>
      <Translated text={e.summary} en={e.summary_en} />
      <dl className={styles.kv}>
        <dt>First / last seen</dt><dd>{fmt.dateTime(e.first_seen)} → {fmt.dateTime(e.last_seen)}</dd>
        <dt>Articles / outlets</dt><dd>{e.n_articles} article{e.n_articles === 1 ? '' : 's'} from {data.outlets?.length ?? e.n_sources} outlet{(data.outlets?.length ?? e.n_sources) === 1 ? '' : 's'}</dd>
        <dt>Lanes</dt><dd><LaneBar mix={e.lane_mix} />{laneShares(e.lane_mix).map(p => `${laneLabel(p.lane)} ${p.n}`).join(' · ')}</dd>
        <dt>Location</dt><dd>{locationCaption(e)}{e.country ? ` · ${e.country}` : ''}{e.lat != null ? ` · ${e.lat.toFixed(2)}, ${e.lon.toFixed(2)}` : ''}
          {data.locations?.[0]?.resolved_by && <div className={styles.muted}>source: {LOC_SOURCE[data.locations[0].resolved_by] || data.locations[0].resolved_by}</div>}</dd>
        <dt>Time quality</dt><dd>{TIME_CONF[e.time_conf] || e.time_conf}</dd>
        <dt>Severity</dt><dd>{e.sev_s != null ? `${sevText(e.sev_s)} · level ${e.sev_level} · attention ${sevText(e.sev_a)} · priority ${sevText(e.sev_p)}` : 'not scored'}</dd>
        {e.past && <><dt>Past event</dt><dd data-testid="evg-past-note">{pastLabel(e)} <span className={styles.muted}>— {PAST_NOTE}</span></dd></>}
      </dl>

      <p className={styles.h3}>Initiator → target</p>
      {data.edges?.length ? (
        <table className={styles.table}><tbody>{data.edges.map((x, i) => <tr key={i}><td>{withEnglish(actorName(x.initiator), x.initiator_en)}</td><td>→</td><td>{withEnglish(actorName(x.target), x.target_en)}</td><td>{x.n}×</td></tr>)}</tbody></table>
      ) : (
        <p className={styles.muted}>No item states both an initiator and a target. {data.actors?.length ? 'Actors named: ' + data.actors.slice(0, 6).map(a => `${withEnglish(a.name, a.name_en)} (${a.role})`).join(', ') : ''}</p>
      )}

      <ActivityByDay daily={data.daily} firstSeen={e.first_seen} tz={fmt.tz} />

      <p className={styles.h3}>Growth per pipeline run (event tracking)</p>
      <p className={styles.muted}>Only runs that brought in a new article are listed.</p>
      <table className={styles.table} data-testid="evg-growth">
        <thead><tr><th>Run</th><th title="When the news added in this run was reported (the article times). A run that processes old news today is still shown at the time of that news.">News time</th><th title="How many new articles this run brought in.">Articles</th><th title="The address of each of those articles (hover for the headline).">New articles</th><th>Severity</th></tr></thead>
        <tbody>{(data.timeline || []).filter(t => t.n_added > 0).map(t => <GrowthRows key={t.run_id} t={t} fmt={fmt} />)}</tbody>
      </table>
      {data.outlets?.length > 0 && <Outlets outlets={data.outlets} />}
      {data.remaps?.length > 0 && (<><p className={styles.h3}>Merged / split</p>
        {data.remaps.map((r, i) => <div key={i} className={styles.muted}>{r.old_id} → {r.new_id} ({r.reason}, run #{r.run_id})</div>)}</>)}
      {data.stories?.length > 0 && (<><p className={styles.h3}>Storylines</p>{data.stories.map(s => <div key={s.story_id} className={styles.muted}>{s.title || s.story_id} · {s.phase || 'no phase yet'}<Translated text={s.title} en={s.title_en} /></div>)}</>)}

      {SHOW_SEVERITY_FACTORS && (
        <>
          <p className={styles.h3}>Severity factors</p>
          {factors.length ? (
            <>
              <table className={styles.table} data-testid="evg-sev-factors">
                <thead><tr><th>Factor</th><th>Value read</th><th>Weight</th><th>Adds</th></tr></thead>
                <tbody>{factors.map(([k, v]) => (
                  <tr key={k} title={`${factorInfo(k).why} ${factorInfo(k).scale}`}>
                    <td>{k.replace(/_/g, ' ')}</td><td>{String(v?.raw ?? '')} <span className={styles.muted}>({v?.scaled != null ? Number(v.scaled).toFixed(2) : '–'})</span></td>
                    <td>{v?.weight != null ? `${Math.round(v.weight * 100)}%` : ''}</td><td>{v?.contribution != null ? `+${v.contribution}` : ''}</td>
                  </tr>
                ))}</tbody>
              </table>
              <details className={styles.glossary} data-testid="evg-sev-glossary">
                <summary>What these factors mean and how severity is calculated</summary>
                <ul className={styles.method}>{SEVERITY_METHOD.map(m => <li key={m}>{m}</li>)}</ul>
                <dl className={styles.kv} style={{ gridTemplateColumns: '130px 1fr' }}>
                  {factors.map(([k]) => (
                    <div key={k} style={{ display: 'contents' }}>
                      <dt>{k.replace(/_/g, ' ')}</dt>
                      <dd>{factorInfo(k).why}<div className={styles.muted}>{factorInfo(k).scale}</div></dd>
                    </div>
                  ))}
                </dl>
              </details>
            </>
          ) : <p className={styles.muted}>none</p>}
        </>
      )}

      <p className={styles.h3}>Member articles ({data.items?.length || 0})</p>
      {(data.items || []).map(it => {
        const tb = TIME_BASIS[it.time_basis]
        return (
          <div key={it.item_uid} style={{ marginBottom: 8 }}>
            <button className={styles.linkBtn} style={{ fontSize: 12, fontWeight: 600, textAlign: 'left' }} onClick={() => openArticle(it.article_id, { eventId: it.event_id })} data-testid="evg-open-article" title="Open the article">{it.title || it.headline || it.url}</button>
            {it.url && <a href={it.url} target="_blank" rel="noreferrer noopener" style={{ fontSize: 11, marginLeft: 6 }} title={it.url}>original ↗</a>}
            <Translated text={it.title || it.headline} en={it.title_en || it.headline_en} />
            <div className={styles.meta}>
              <span>{laneLabel(it.lane)}</span><span>{it.source}</span><span>{fmt.dateTime(it.event_time)}</span>
              <span className={`${styles.pill} ${tb?.weak ? styles.pillWeak : ''}`}>{tb?.label || it.time_basis}</span>
              {it.zone === 'review_unresolved' && <span className={`${styles.pill} ${styles.pillWeak}`}>domain unconfirmed</span>}
            </div>
          </div>
        )
      })}
      {(data.xref_gdelt?.length > 0 || data.xref_satp?.length > 0) && (<><p className={styles.h3}>Cross-check (signal, not accuracy)</p>
        <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>{JSON.stringify({ gdelt: data.xref_gdelt, satp: data.xref_satp }, null, 1)}</pre></>)}
    </div>
  )
}

export default function EventsPanel({ params, selectedId, onSelect, newSince, onTrack, onOpenTracker, onOpenStory, onOpenArticles, onlyUnlocated = false }) {
  const [sort, setSort] = useState('recent')
  const [unlocatedPick, setUnlocated] = useState(false)
  const unlocated = onlyUnlocated || unlocatedPick      // onlyUnlocated: the list under the Metrics rail, which is only for events the map cannot show
  const list = useEvgResource(evgUrl('events', { ...params, sort, limit: 100, located: unlocated ? '0' : undefined }))
  const d = list.data
  const [validating, setValidating] = useState(null)
  const ids = useMemo(() => (d?.events || []).map(e => e.event_id), [d])
  const { validated, markSaved } = useValidatedEvents(ids)
  if (selectedId) return <EventDrawer id={selectedId} onBack={() => onSelect(null)} onTrack={onTrack} />
  return (
    <div>
      <div className={styles.row}>
        <select className={styles.select} style={{ width: 'auto' }} value={sort} onChange={e => setSort(e.target.value)}>
          <option value="recent">newest</option><option value="severity">most severe</option><option value="items">most items</option><option value="updated">recently updated</option>
        </select>
        {!onlyUnlocated && <label className={styles.check}><input type="checkbox" checked={unlocated} onChange={e => setUnlocated(e.target.checked)} />only events without a location</label>}
      </div>
      {list.error && <p className={styles.err}>{list.error}</p>}
      {d && <p className={styles.muted}>{d.total_events} events{d.total_events > d.events.length ? ` (showing ${d.events.length})` : ''}</p>}
      {(d?.events || []).map(ev => <EventCard key={ev.event_id} ev={ev} selected={ev.event_id === selectedId} isNew={isNewSince(ev.updated_at, newSince)} onSelect={onSelect} onOpenTracker={onOpenTracker} onOpenStory={onOpenStory} onOpenArticles={onOpenArticles} onValidate={setValidating} validated={!!validated[ev.event_id]} />)}
      {d && !d.events.length && <p className={styles.muted}>No events match these filters.</p>}
      {validating && <EvgValidationDrawer key={validating} eventId={validating} onClose={() => setValidating(null)} onSaved={markSaved} onOpenTracker={onOpenTracker} />}
    </div>
  )
}
