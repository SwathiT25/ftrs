import { useState } from 'react'
import styles from './EvgPage.module.css'
import Translated from './Translated'
import { Chart, Tile } from './metricParts'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { useDateFormat } from '../../lib/timezone'
import { TIER_COLOR } from '../S2Grid/tierColor'
import { BUCKET_HOURS, actorName, withEnglish, autoBucket, cohesion, dailySummary, domainLabel, dmy, ganttRows, growthSeries, phaseText, rollup, trendAdjustedStory, trendNumber, trimDaily, unitWord, sevText } from './lib/evg'
import { dailyBars, dailyDiff, storySeverityChart, growthChart, perPeriodChart } from './storyCharts'
import BucketPicker from './BucketPicker'
import TrendExplain from './TrendExplain'
import { useOpenArticle } from './articleContext'

const PHASE_TONE = { escalation: 'hot', peak: 'hot', onset: 'flat', 'de-escalation': 'cool', dormant: 'cool' }
const BURST_NAME = ['normal', 'burst', 'strong burst']
const sgn = (v) => (v == null ? '–' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${trendNumber(Math.abs(v))}`)
const daysBetween = (a, b) => Math.round((new Date(`${b}T00:00:00Z`) - new Date(`${a}T00:00:00Z`)) / 86400e3)

/** The events of a storyline as bars on one time axis: when each was first and last reported Click a row to open the event. */
function EventTimeline({ g, fmt, onPick }) {
  const openArticle = useOpenArticle()
  if (!g.rows.length) return <p className={styles.muted}>No timed events.</p>
  return (
    <div data-testid="evg-story-gantt">
      <div className={styles.ganttAxis}><span>{fmt.dateTime(g.start)}</span><span>{fmt.dateTime(g.end)}</span></div>
      <div className={styles.ganttBody}>
        {g.rows.map(r => (
          <div key={r.event_id} className={styles.ganttRow} onClick={() => onPick(r.event_id)} data-testid="evg-story-gantt-row"
            title={`${r.headline || ''}\n${r.loc_name || 'no location'} · ${r.n_articles} article${r.n_articles === 1 ? '' : 's'}${r.sev_s != null ? ` · severity ${sevText(r.sev_s)}` : ''}${r.past ? ' · past event' : ''}`}>
            <span className={styles.ganttLabel}>{r.headline || r.event_id}</span>
            <span className={styles.ganttTrack}>
              <i className={styles.ganttBar} style={{ left: `${r.x0 * 100}%`, width: `max(${(r.x1 - r.x0) * 100}%, 6px)`, background: TIER_COLOR[r.tier] || '#7d8590', opacity: r.past ? 0.5 : 1 }} />
            </span>
            <span className={styles.ganttLinks}>
              {r.article_id && <button type="button" className={styles.ganttLink} onClick={(e) => { e.stopPropagation(); openArticle(r.article_id, { eventId: r.event_id, stay: true }) }} title="Read the article's content here (the storyline stays open)" data-testid="evg-story-gantt-article">article</button>}
              {r.url && <a className={styles.ganttLink} href={r.url} target="_blank" rel="noreferrer noopener" onClick={(e) => e.stopPropagation()} title={`Open the source article: ${r.url}`} data-testid="evg-story-gantt-link">↗ source</a>}
            </span>
            <span className={styles.ganttN}>{r.n_articles}</span>
          </div>
        ))}
      </div>
      <p className={styles.muted} style={{ marginTop: 4 }}>Bar = first to last report, colour = severity level (faded = past event), number = articles.</p>
    </div>
  )
}

/**
 * The storyline tracker: everything about one storyline over its life, in the order an analyst asks: what is it and where is it now (phase, cohesion, tiles), how did it
 * move day by day (articles, severity, velocity, acceleration, burst), which events make it up and when, how fast it grew, where and who, and the hour-by-hour detail.
 * `hourly` is the scoped hourly metrics block (rendered when the details are opened).
 */
export default function StoryTracker({ storyId, hourly, onPickEvent }) {
  const fmt = useDateFormat()
  const { data, error, loading } = useEvgResource(evgUrl(`story/${encodeURIComponent(storyId)}`))
  const [hourOpen, setHourOpen] = useState(false)
  const [pick, setPick] = useState('auto')
  const actors = useEvgResource(evgUrl('actors', { story: storyId }))         // the stored top_actors of a storyline are empty: read the actors of its events instead
  if (error) return <p className={styles.err}>{error}</p>
  if (loading && !data) return <p className={styles.muted}>Loading the storyline…</p>
  if (!data?.story) return <p className={styles.err}>Storyline not found.</p>
  const s = data.story
  const events = data.events || []
  const rows = trimDaily(data.daily, s.first_date)
  const sum = dailySummary(rows)
  const gantt = ganttRows(events)
  const spanDays = s.first_date && s.last_date ? Math.max(1, daysBetween(String(s.first_date).slice(0, 10), String(s.last_date).slice(0, 10)) + 1) : rows.length
  const eff = (() => { const b = pick === 'auto' ? autoBucket(spanDays) : pick; return b === 'hour' ? 'day' : b })()           // daily metrics are the finest grain of a storyline
  const unit = unitWord(eff), bh = BUCKET_HOURS[eff]
  const shown = rollup(rows, eff)
  const growth = growthSeries(shown, events, fmt.tz, eff)
  const trend = trendAdjustedStory(rows, data.n_outlets)           // severity per completed day with the trend taken into account (display only)
  const ph = phaseText(s.phase), co = cohesion(s.mean_link)
  const lastDay = rows.length ? rows[rows.length - 1].day : s.last_date
  const idle = s.last_date ? daysBetween(String(s.last_date).slice(0, 10), lastDay) : null
  const top = events.reduce((b, e) => ((e.sev_s ?? -1) > (b?.sev_s ?? -1) ? e : b), null)
  const located = events.filter(e => e.lat != null).length
  return (
    <div data-testid="evg-story-tracker">
      <div className={`${styles.status} ${styles['status_' + (PHASE_TONE[s.phase] || 'flat')]}`} data-testid="evg-story-head">
        <div className={styles.statusLabel}>{s.title || s.story_id}</div>
        <Translated text={s.title} en={s.title_en} />
        <div className={styles.statusText}><span className={styles.pill} style={{ marginRight: 6 }}>{ph.label}</span>{ph.note}</div>
        <div className={styles.statusAsOf}>
          {dmy(String(s.first_date).slice(0, 10))} → {dmy(String(s.last_date).slice(0, 10))} · {rows.length} day{rows.length === 1 ? '' : 's'} in view
          {idle != null && ` · last activity ${idle <= 0 ? 'on the latest day' : `${idle} day${idle === 1 ? '' : 's'} before it`}`}
        </div>
        <div className={styles.statusAsOf} title={co.note}>link strength {s.mean_link != null ? Number(s.mean_link).toFixed(2) : '–'} ({co.label}): {co.note}</div>
      </div>

      <div className={styles.tiles}>
        <Tile label="Tracked events" value={events.length} sub={`${located} with a location`} />
        <Tile label="Articles" value={data.n_articles} sub={`${data.n_outlets} outlets`} />
        <Tile label="Busiest day" value={sum.peak?.items ?? null} sub={sum.peak ? `articles on ${dmy(sum.peak.day)}` : 'no articles'} />
        <Tile label="Velocity now" value={sgn(sum.latest?.velocity)} sub={sum.latest ? `articles/day, ${dmy(sum.latest.day)}` : null} />
        <Tile label="Acceleration now" value={sgn(sum.latest?.acceleration)} sub="change in velocity" />
        <Tile label="Burst days" value={sum.enough ? sum.burstDays : '–'} sub={sum.enough ? `now: ${BURST_NAME[sum.latest?.burst || 0]}` : 'needs 5 days of history'} />
        <Tile label="Highest severity" value={top?.sev_s != null ? sevText(top.sev_s) : null} sub={top ? (top.headline || '').slice(0, 32) : null} />
      </div>

      <p className={styles.h3}>Day by day</p>
      {rows.length ? (
        <>
          <BucketPicker value={pick} onChange={setPick} effective={eff} spanDays={spanDays} choices={['auto', 'day', 'week', 'month']} />
          <Chart rows={shown} deps={[eff]} draw={(h, r) => dailyBars(h, r, { unit, bucketHours: bh })} />
          <Chart rows={shown} deps={[eff]} draw={(h, r) => dailyDiff(h, r, { key: 'velocity', unit: `articles/${unit}`, bucketHours: bh, title: 'Velocity', sub: eff === 'day' ? 'articles per day, smoothed over 3 days, minus the day before' : `articles per ${unit} minus the ${unit} before`, up: `more articles than the ${unit} before`, down: `fewer articles than the ${unit} before` })} />
          <Chart rows={shown} deps={[eff]} draw={(h, r) => dailyDiff(h, r, { key: 'acceleration', unit: `articles/${unit}²`, bucketHours: bh, title: 'Acceleration', sub: `velocity this ${unit} minus velocity the ${unit} before`, up: `velocity higher than the ${unit} before`, down: `velocity lower than the ${unit} before` })} />
          {trend.length > 0 && <Chart rows={trend} draw={(h, r) => storySeverityChart(h, r, { adjusted: r })} />}
          {trend.length > 0 && <TrendExplain rows={trend} variant="story" />}
          {!sum.enough && <p className={styles.muted}>Burst colouring needs 5 earlier days of history, so this storyline is too young for it: the bars stay blue and the first velocity and acceleration values rest on little data.</p>}
          <p className={styles.muted}>Days are publication days (IST), {data.daily_basis === 'items'
            ? 'These daily counts come straight from the storyline\'s articles: velocity is the change from the day before and burst is not scored (the worker\'s smoothed dynamics are not built for this storyline yet).'
            : 'Daily velocity is smoothed over 3 days; the hourly ones below are raw hour-to-hour differences.'}</p>
        </>
      ) : <p className={styles.muted}>No daily metrics have been computed for this storyline yet.</p>}

      <p className={styles.h3}>Events over time ({events.length})</p>
      <EventTimeline g={gantt} fmt={fmt} onPick={onPickEvent} />

      {growth.length > 1 && (<><p className={styles.h3}>How fast it grew</p><Chart rows={growth} deps={[eff]} draw={(h, r) => growthChart(h, r, { bucketHours: bh })} /><Chart rows={growth} deps={[eff]} draw={(h, r) => perPeriodChart(h, r, { unit, bucketHours: bh })} /></>)}

      <p className={styles.h3}>Where</p>
      <table className={styles.table}><tbody>{(data.places || []).map(p => <tr key={p.name}><td>{p.name}</td><td>{p.n} event{p.n === 1 ? '' : 's'}</td></tr>)}</tbody></table>
      {actors.data?.top?.length > 0 && (
        <>
          <p className={styles.h3}>Who</p>
          {['initiator', 'target'].map(role => {
            const rowsA = actors.data.top.filter(t => t.role === role).slice(0, 6)
            return rowsA.length > 0 && (
              <div key={role} data-testid={`evg-story-${role}s`}>
                <p className={styles.muted} style={{ margin: '4px 0 2px' }}>Top {role}s</p>
                <table className={styles.table}><tbody>{rowsA.map(a => <tr key={a.actor}><td>{withEnglish(actorName(a.actor), a.name_en)}</td><td>{a.n}</td></tr>)}</tbody></table>
              </div>
            )
          })}
        </>
      )}
      {s.primary_domain && <p className={styles.muted} style={{ marginTop: 6 }}>Main domain: {domainLabel(s.primary_domain)}</p>}

      <details className={styles.help} onToggle={(e) => setHourOpen(e.currentTarget.open)} data-testid="evg-story-hourly">
        <summary>Hour by hour and mix (details)</summary>
        {hourOpen && hourly}
      </details>
    </div>
  )
}

