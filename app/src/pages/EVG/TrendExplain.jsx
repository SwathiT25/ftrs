import styles from './EvgPage.module.css'
import { TREND_MAX_POINTS } from './lib/evg'

const n2 = (v) => (v / 100).toFixed(2)                              // a 0-100 score as the 0-1 scale the page shows
const MAXP = (TREND_MAX_POINTS / 100).toFixed(2)
const band = (v) => (v < 30.5 ? 'Normal' : v < 41.2 ? 'Elevated' : 'Critical')
const BAND_COLOR = { Normal: '#2ea86a', Elevated: '#e6a817', Critical: '#cf3b3b' }
const PURPLE = '#a371f7', BLUE = '#3987e5', ORANGE = '#d95926'

/** One legend line: how it looks, what it is, and what it says for THIS event. */
function Item({ swatch, name, what, says }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '44px 1fr', gap: 10, padding: '8px 0', borderTop: '1px solid var(--border-dim)' }}>
      <svg width="44" height="22" viewBox="0 0 44 22" aria-hidden="true" style={{ marginTop: 2 }}>{swatch}</svg>
      <div>
        <div style={{ fontWeight: 600, color: 'var(--text-primary)', marginBottom: 2 }}>{name}</div>
        <div className={styles.muted} style={{ lineHeight: 1.45 }}>{what}</div>
        <div style={{ marginTop: 3, lineHeight: 1.45 }}><b>Here:</b> {says}</div>
      </div>
    </div>
  )
}

/**
 * What each line and mark of "Severity along the event timeline" means, and what it says for this event (its own numbers).
 * `rows` = trendAdjustedSeries(...) / trendAdjustedStory(...) (the last row is the latest news day); `runs` = the event's timeline rows (score after each run).
 * `variant` 'story' words the first two entries for a storyline (its highest severity per day instead of a score after each run).
 */
export default function TrendExplain({ rows, runs = [], variant = 'event' }) {
  const story = variant === 'story'
  const thing = story ? 'storyline' : 'event', nd = story ? 'day' : 'news day'      // the words for what is tracked and for its days
  const last = rows?.[rows.length - 1]
  if (!last) return null
  const thin = last.w <= 0
  const scores = story ? rows.map(r => r.sev) : runs.map(r => (r.sev_s == null ? null : Number(r.sev_s))).filter(v => v != null)
  const lo = scores.length ? Math.min(...scores) : last.sev, hi = scores.length ? Math.max(...scores) : last.sev
  const roll = last.sev - last.ms                                   // the 3-day mean on the same day
  const up = rows.filter(r => r.adj > 0.5).length, down = rows.filter(r => r.adj < -0.5).length
  const dir = thin ? null : last.adj > 0.5 ? 'rising' : last.adj < -0.5 ? 'cooling' : 'steady'
  const bPlain = band(last.sev), bAdj = band(last.adjusted)
  const trust = Math.round(last.w * 100)
  const pace = last.mv > 0.25 ? 'coverage is speeding up' : last.mv < -0.25 ? 'coverage is slowing down' : 'coverage is about steady'
  return (
    <details className={styles.help} data-testid="evg-trend-explain" style={{ margin: '8px 0 10px', fontSize: 12 }}>
      <summary style={{ fontWeight: 600, color: 'var(--text-primary)' }}>What each line shows</summary>

      <Item
        swatch={<><line x1="2" y1="11" x2="42" y2="11" stroke="#8b98a5" strokeWidth="1.2" /><circle cx="10" cy="11" r="3.4" fill={BLUE} /><circle cx="32" cy="7" r="3.4" fill={BLUE} /></>}
        name={story ? 'Blue dots and grey line: the highest severity each day' : 'Blue dots and grey line: the plain severity after each run'}
        what={story ? "For each day, the highest severity score among the storyline's events that day. This is the plain score; nothing is adjusted." : 'The severity score the pipeline gave this event after each processing run, placed at the time of the news that run added. This is the raw score; nothing is adjusted.'}
        says={`${scores.length || 1} ${story ? 'day' : 'run'}${scores.length === 1 ? '' : 's'}, ${n2(lo) === n2(hi) ? `all at ${n2(lo)}` : `between ${n2(lo)} and ${n2(hi)}`}; the latest is ${n2(last.sev)}.`}
      />

      <Item
        swatch={<><line x1="2" y1="11" x2="42" y2="11" stroke={ORANGE} strokeWidth="1.8" strokeDasharray="5 4" /><rect x="19" y="8" width="6" height="6" fill={ORANGE} /></>}
        name="Dashed orange line: the 3-day rolling mean"
        what={`The average severity of the last three ${story ? 'days' : 'news days'}. It moves slowly, so it shows the ${thing}'s recent normal level and smooths out a one-day spike. It is a reference, not the final value.`}
        says={`the average is ${n2(roll)} and the latest score is ${n2(last.sev)}, ${Math.abs(last.ms) < 0.5 ? 'about level with it' : last.ms > 0 ? `${n2(last.ms)} above it: the score is climbing away from its recent average` : `${n2(-last.ms)} below it: the score is falling under its recent average`}.`}
      />

      <Item
        swatch={<><line x1="2" y1="11" x2="42" y2="11" stroke={PURPLE} strokeWidth="2.8" /><path d="M22,5 L28,11 L22,17 L16,11 Z" fill={PURPLE} /></>}
        name="Purple line and diamonds: the trend-adjusted severity"
        what={`The plain score of each ${nd}, moved up or down by how the ${thing} is developing: how far its score is above or below its recent average, and whether its articles and outlets are speeding up or drying up. It can move a score by at most ±${MAXP}, and only as far as the evidence allows.`}
        says={thin
          ? `${n2(last.adjusted)}, the same as the plain score, because there is too little history yet (needs 2 days, 3 articles and 2 outlets; this has ${last.days} day${last.days === 1 ? '' : 's'}, ${last.articles} article${last.articles === 1 ? '' : 's'}, ${last.outlets} outlet${last.outlets === 1 ? '' : 's'}).`
          : `${n2(last.adjusted)} = plain ${n2(last.sev)} ${last.adj < 0 ? '−' : '+'} ${n2(Math.abs(last.adj))}. The ${thing} is ${dir}: ${pace}. ${trust >= 100 ? `The evidence is at full trust (${last.days} ${nd}s, ${last.articles} articles, ${last.outlets} outlets).` : `The push is limited because the evidence is only ${trust}% of full trust (${last.days} ${nd}${last.days === 1 ? '' : 's'}, ${last.articles} article${last.articles === 1 ? '' : 's'}, ${last.outlets} outlet${last.outlets === 1 ? '' : 's'}; full trust needs 5 days, 6 articles and 3 outlets).`}`}
      />

      <Item
        swatch={<><line x1="22" y1="3" x2="22" y2="19" stroke={PURPLE} strokeWidth="1.6" /><path d="M22,3 L18,9 L26,9 Z" fill={PURPLE} /></>}
        name="Thin purple stems: how far the trend moved each day"
        what={`A stem joins a ${nd}'s plain score to its adjusted value. Pointing up means the ${thing} was rising that day, pointing down means it was cooling. No stem means no change.`}
        says={`${up} day${up === 1 ? '' : 's'} rising and ${down} cooling out of ${rows.length} ${nd}${rows.length === 1 ? '' : 's'}.`}
      />

      <Item
        swatch={<><rect x="2" y="2" width="40" height="6" fill={BAND_COLOR.Critical} opacity="0.35" /><rect x="2" y="8" width="40" height="6" fill={BAND_COLOR.Elevated} opacity="0.35" /><rect x="2" y="14" width="40" height="6" fill={BAND_COLOR.Normal} opacity="0.35" /></>}
        name="Coloured zones: the severity band"
        what="The background marks the severity levels the platform uses: Normal (below 0.31), Elevated (0.31 to 0.41) and Critical (above 0.41). The scale is zoomed to the values so small moves are visible."
        says={bPlain === bAdj ? `the latest value sits in ${bAdj}, with or without the trend.` : `the plain score is ${bPlain}, and with the trend it reaches ${bAdj}.`}
      />

      <Item
        swatch={<><text x="2" y="9" fontSize="9" fill={BLUE} fontWeight="500">{n2(last.sev)}</text><text x="2" y="20" fontSize="9" fill={PURPLE} fontWeight="700">{n2(last.adjusted)}</text></>}
        name="Numbers at the right edge: the latest values"
        what={`Blue is the latest plain score, purple the latest trend-adjusted one. The lines run flat to the right edge because later runs only re-score the ${thing}; they add no new ${nd}, so there is nothing new to plot.`}
        says={`plain ${n2(last.sev)}, trend-adjusted ${n2(last.adjusted)}.`}
      />

      <p className={styles.muted} style={{ marginTop: 6 }}>This is for reading only: the stored severity, the map colours and the alerts still use the plain score.</p>
    </details>
  )
}
