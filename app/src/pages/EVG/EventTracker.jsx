import { useEffect, useState } from 'react'
import styles from './EvgPage.module.css'
import Translated from './Translated'
import WatchStar from './WatchStar'
import BucketPicker from './BucketPicker'
import { Activity } from './ActivityBlock'
import { Chart, Tile } from './metricParts'
import { GrowthRows, ActivityByDay } from './EventsPanel'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { useWatch } from './watchContext'
import { useOpenArticle } from './articleContext'
import { useDateFormat } from '../../lib/timezone'
import { BUCKET_HOURS, actorName, autoBucket, bucketRows, periodSeries, trendAdjustedSeries, delayText, dmy, domainLabel, trackState, trendNumber, unitWord, withEnglish, runDataTime, sevText, sevDelta, rollingSub } from './lib/evg'
import TrendExplain from './TrendExplain'
import { periodChart, dailyBars, dailyDiff, runSeverityChart } from './storyCharts'

const TONE = { new: 'hot', growing: 'hot', steady: 'flat', cooling: 'cool', quiet: 'cool', single: 'flat' }
const sgn = (v) => (v == null ? '–' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${trendNumber(Math.abs(v))}`)
const ageText = (from, to) => {
  const h = Math.round((new Date(to) - new Date(from)) / 3600e3)
  return h < 1 ? 'under an hour' : h < 48 ? `${h} h` : `${Math.round(h / 24)} days`
}

/**
 * The tracker of ONE event across its timeline: where it stands now (state, what it gained in the last 24 h), how it grew (articles and outlets over time, articles per
 * hour with bursts, velocity and acceleration), who reported it first and how late the others were, how its severity moved, and what joined at each pipeline run.
 */
/** One day of "What happened, day by day": its first three headlines, and the rest of the day's articles one click away. */
function DayRow({ g, eventId, openArticle, reload }) {
  const [all, setAll] = useState(false)
  const shown = all ? g.headlines : g.headlines.slice(0, 3)
  const hidden = g.articles - shown.length
  return (
    <div className={styles.dayRow} data-testid="evg-day-row">
      <div><b>{dmy(g.day)}</b> <span className={styles.muted}>{g.articles} article{g.articles === 1 ? '' : 's'} · {g.outlets} outlet{g.outlets === 1 ? '' : 's'}</span></div>
      {shown.map(h => (
        <div key={h.article_id} style={{ fontSize: 12 }}>
          <button className={styles.linkBtn} style={{ textAlign: 'left' }} onClick={() => openArticle(h.article_id, { eventId })} title="Open the article">{h.title || h.article_id}</button> <span className={styles.muted}>{h.host}</span>
        </div>
      ))}
      {hidden > 0 && <button className={styles.linkBtn} style={{ fontSize: 11 }} onClick={() => { setAll(true); if (g.headlines.length < Math.min(g.articles, 200)) reload?.() }} data-testid="evg-day-more">… and {hidden} more</button>}
      {all && hidden > 0 && g.headlines.length >= 200 && <span className={styles.muted} style={{ fontSize: 11 }}>showing the first {g.headlines.length} articles of the day</span>}
      {all && g.headlines.length > 3 && <button className={styles.linkBtn} style={{ fontSize: 11 }} onClick={() => setAll(false)}>show fewer</button>}
    </div>
  )
}

export default function EventTracker({ eventId, onBack, onFollowStory, backLabel = '← back to the board' }) {
  const fmt = useDateFormat()
  const openArticle = useOpenArticle()
  const { isWatched, watch, markSeen } = useWatch()
  const ev = useEvgResource(evgUrl(`event/${encodeURIComponent(eventId)}`))
  const tr = useEvgResource(evgUrl('tracking', { watch: [eventId] }))              // this event's state and 24 h counts (it comes back even when it is not tracked automatically)
  const t = (tr.data?.events || []).find(e => e.event_id === eventId)
  const [pick, setPick] = useState('auto')                                          // time granularity: Auto (from the life span), Hour, Day, Week, Month
  const spanDays = t?.span_days ?? 0
  const eff = pick === 'auto' ? autoBucket(spanDays) : pick
  const ser = useEvgResource(evgUrl('series', { event: eventId, bucket: eff }))
  const seenN = watch.seen[eventId]?.n_articles
  useEffect(() => { if (isWatched(eventId) && t && seenN !== t.n_articles) markSeen(eventId, t.n_articles) }, [eventId, t, seenN, isWatched, markSeen])
  if (ev.error) return <p className={styles.err}>{ev.error}</p>
  if (ev.loading && !ev.data) return <p className={styles.muted}>Loading the event…</p>
  const d = ev.data
  if (!d?.event) return <p className={styles.muted}>Event not found (it may have been merged).</p>
  const e = d.event
  const rows = (ser.data?.buckets || []).map(b => ({ ...b, vel: b.vel ?? 0, acc: b.acc ?? 0 }))
  const sm = ser.data?.summary
  const st = trackState(t?.state)
  const per = periodSeries(rows, d.items, BUCKET_HOURS[eff])
  const adjusted = trendAdjustedSeries(d.severity_daily, d.by_day, d.outlet_timeline)
  const brows = eff === 'hour' ? [] : bucketRows(ser.data?.buckets)
  const unit = unitWord(eff)
  const byDay = d.by_day || []
  const runs = (d.timeline || []).map(x => ({ ...x, t: runDataTime(x) }))
  const joined = (d.timeline || []).filter(x => x.n_added > 0)
  const topActors = (d.actors || []).slice(0, 6)
  return (
    <div data-testid="evg-event-tracker">
      {onBack && <button className={styles.btn} onClick={onBack} data-testid="evg-tracker-back">{backLabel}</button>}
      <div className={`${styles.status} ${styles['status_' + (TONE[t?.state] || 'flat')]}`} style={{ marginTop: 8 }} data-testid="evg-tracker-head">
        <div className={styles.trackHead}>
          <div className={styles.statusLabel} style={{ flex: 1 }}>{e.headline}</div>
          <WatchStar id={eventId} n={t?.n_articles ?? e.n_articles} />
        </div>
        <Translated text={e.headline} en={e.headline_en} />
        {t && <div className={styles.statusText}><span className={styles.pill} style={{ marginRight: 6 }}>{st.label}</span>{st.note}</div>}
        {t?.first_article_at && (
          <div className={styles.statusAsOf}>
            first article {fmt.dateTime(t.first_article_at)} · latest {fmt.dateTime(t.last_article_at)} · followed for {ageText(t.first_article_at, t.last_article_at)}
            {tr.data?.horizon && ` · the data ends ${fmt.dateTime(tr.data.horizon)}`}
          </div>
        )}
        {d.stories?.length > 0 && (
          <div className={styles.statusAsOf}>part of {d.stories.map(s => (
            <button key={s.story_id} className={styles.linkBtn} onClick={() => onFollowStory?.(s)} title={`Follow the storyline (${s.phase || 'no phase'})`} data-testid="evg-tracker-story">{(s.title || s.story_id).slice(0, 60)}</button>
          ))}</div>
        )}
      </div>

      <div className={styles.tiles}>
        <Tile label="Articles" value={t?.n_articles ?? e.n_articles} sub={`${t?.n_outlets ?? d.outlets?.length ?? 0} outlets`} />
        <Tile label="Last 24 h" value={t ? `+${t.added_24h}` : null} sub={t ? `before that: +${t.added_prev_24h}` : null} />
        <Tile label="Since last run" value={t ? `+${t.added_last_run}` : null} sub="articles in the latest run" />
        <Tile label="Severity" value={e.sev_s != null ? sevText(e.sev_s) : null} sub={t?.sev_delta ? `${sevDelta(t.sev_delta)} since its first run` : 'level ' + (e.sev_level ?? '–')} />
        <Tile label="Rolling severity (3-day)" value={d.sev_rolling != null ? sevText(d.sev_rolling) : null} sub={rollingSub(d)} />
        <Tile label="Burst hours" value={sm?.burst_hours} sub={`of ${sm?.n_buckets ?? 0} hours`} />
        <Tile label="Peak velocity" value={sgn(sm?.vel_peak)} sub="articles/h, best hour" />
      </div>

      <p className={styles.h3}>How it grew</p>
      <BucketPicker value={pick} onChange={setPick} effective={eff} spanDays={spanDays} />
      {per.length > 1 ? <Chart rows={per} deps={[eff]} draw={(h, r) => periodChart(h, r, { unit, bucketHours: BUCKET_HOURS[eff] })} /> : <p className={styles.muted}>Too few timed articles to draw a timeline yet.</p>}
      {eff === 'hour'
        ? (rows.length > 0 && <Activity rows={rows} sub={`event · ${e.event_id}`} dataEnd={null} />)
        : brows.length > 0 && (
          <>
            <Chart rows={brows} deps={[eff]} draw={(h, r) => dailyBars(h, r, { unit, bucketHours: BUCKET_HOURS[eff], sub: `bar colour = burst of the ${unit} (an unusually busy ${unit})` })} />
            <Chart rows={brows} deps={[eff]} draw={(h, r) => dailyDiff(h, r, { key: 'velocity', unit: `articles/${unit}`, bucketHours: BUCKET_HOURS[eff], title: 'Velocity', sub: `articles this ${unit} minus the ${unit} before`, up: `more than the ${unit} before`, down: `fewer than the ${unit} before`, nullTip: `no earlier ${unit} to compare with` })} />
            <Chart rows={brows} deps={[eff]} draw={(h, r) => dailyDiff(h, r, { key: 'acceleration', unit: `articles/${unit}²`, bucketHours: BUCKET_HOURS[eff], title: 'Acceleration', sub: `velocity this ${unit} minus velocity the ${unit} before`, up: `velocity higher than the ${unit} before`, down: `velocity lower than the ${unit} before`, nullTip: `needs two earlier ${unit}s` })} />
          </>
        )}
      {runs.filter(x => x.sev_s != null).length > 1 && <Chart rows={runs} draw={(h, r) => runSeverityChart(h, r, { daily: d.severity_daily, adjusted })} />}
      {runs.filter(x => x.sev_s != null).length > 1 && <TrendExplain rows={adjusted} runs={runs} />}

      <p className={styles.h3}>What happened, day by day</p>
      <div data-testid="evg-day-by-day">
        {byDay.map(g => <DayRow key={g.day} g={g} eventId={eventId} openArticle={openArticle} reload={ev.reload} />)}
        {!byDay.length && <p className={styles.muted}>No timed article.</p>}
      </div>

      <p className={styles.h3}>Who reported it, in order</p>
      <table className={styles.table} data-testid="evg-tracker-outlets">
        <thead><tr><th>#</th><th>Outlet</th><th>First report</th><th>After the first</th><th></th></tr></thead>
        <tbody>{(d.outlet_timeline || []).map((o, i) => (
          <tr key={o.host}><td>{i + 1}</td><td>{o.host}{o.n > 1 ? ` ×${o.n}` : ''}</td><td>{o.first_at ? fmt.dateTime(o.first_at) : '–'}</td><td>{i === 0 ? 'first' : delayText(o.delay_s)}</td>
            <td>{o.article_id && <button className={styles.linkBtn} onClick={() => openArticle(o.article_id, { eventId })}>open</button>}</td></tr>
        ))}</tbody>
      </table>

      <p className={styles.h3}>What joined at each run</p>
      {joined.length > 0
        ? <table className={styles.table}><thead><tr><th>Run</th><th title="When the news added in this run was reported (the article times). A run that processes old news today is still shown at the time of that news.">News time</th><th>Articles</th><th>New articles</th><th>Severity</th></tr></thead><tbody>{joined.map(x => <GrowthRows key={x.run_id} t={x} fmt={fmt} />)}</tbody></table>
        : <p className={styles.muted}>No article was added after the first run.</p>}
      <ActivityByDay daily={d.daily} firstSeen={e.first_seen} tz={fmt.tz} />

      <p className={styles.h3}>Where and who</p>
      <div className={styles.muted} style={{ lineHeight: 1.7 }}>
        {e.loc_name || 'no location'}{e.country ? ` · ${e.country}` : ''} · {domainLabel(e.primary_domain)}
      </div>
      {topActors.length > 0 && <div className={styles.muted}>{topActors.map(a => withEnglish(actorName(a.actor), a.name_en)).join(' · ')}</div>}
    </div>
  )
}
