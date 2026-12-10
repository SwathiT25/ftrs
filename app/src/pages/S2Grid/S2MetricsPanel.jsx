import { useEffect, useRef } from 'react'
import { S2_ENDPOINTS, s2Query } from './api'
import { eventClass } from './lib/eventClass'
import { actorsView } from './lib/actors'
import { useS2Resource } from './useS2Data'
import { areaChart, divergingBars, stackedColumns, baselineLine, rankBars, decayChart, VIZ, fmt } from './charts'
import { FALLBACK_TIERS, TIER_COLOR } from './tierColor'
import { formatDate, formatDateTime } from '../../lib/dateFormat'
import styles from './S2Grid.module.css'

// The duration buttons, matching the backend's SPANS keys exactly -- anything
// else falls back to its DEFAULT_SPAN and the label would lie. Friendly
// labels match the standalone UI's SPAN_CHOICES.
const SPANS = [
  { key: '1d', label: 'Event day' },
  { key: '7d', label: '1 wk' },
  { key: '14d', label: '2 wk' },
  { key: '21d', label: '3 wk' },
  { key: '1m', label: '1 mo' },
  { key: '2m', label: '2 mo' },
  { key: '3m', label: '3 mo' },
]

// One fixed colour per taxonomy domain (D01..D09); legend + stacked bar share it.
const DOMAIN_COLORS = {
  D01: '#4e79a7', D02: '#f28e2b', D03: '#e15759', D04: '#76b7b2', D05: '#59a14f',
  D06: '#edc948', D07: '#b07aa1', D08: '#ff9da7', D09: '#9c755f',
}

const QUAD_LABELS = { 1: 'verbal coop.', 2: 'material coop.', 3: 'verbal conflict', 4: 'material conflict' }

function Tile({ label, value, note, tone }) {
  return (
    <div className={styles.tile} style={tone ? { borderLeft: `3px solid ${tone}` } : undefined}>
      <div className={styles.tileValue}>{value}</div>
      <div className={styles.tileLabel}>{label}</div>
      {note && <div className={styles.hint}>{note}</div>}
    </div>
  )
}

function num(value, digits = 2) {
  if (value === null || value === undefined) return '–'
  const n = Number(value)
  if (Number.isNaN(n)) return '–'
  return fmt(n, digits)
}

function pct(value) {
  if (value === null || value === undefined) return '–'
  return `${(Number(value) * 100).toFixed(1)}%`
}

/** A DOM container for one of the ported charts.js drawings -- these are
 * vanilla DOM writers (see charts.js), not React components, so they're
 * called imperatively from an effect the same way S2Map drives Leaflet. */
function ChartBox({ draw, deps }) {
  const ref = useRef(null)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (ref.current) draw(ref.current) }, deps)
  return <div className={styles.chartCard} ref={ref} />
}

/** Share of events per taxonomy domain in the current scope (series.summary.domain_counts). */
function DomainMix({ counts, names }) {
  const entries = Object.entries(counts || {}).filter(([, n]) => n > 0).sort(([a], [b]) => a.localeCompare(b))
  const total = entries.reduce((sum, [, n]) => sum + n, 0)
  if (!total) return null
  return (
    <div className={styles.chartCard} data-testid="domain-mix">
      <div className={styles.chartTitle}>Domain mix</div>
      <div className={styles.hint}>share of events by taxonomy domain</div>
      <div className={styles.domainMix} role="img" aria-label="Domain mix">
        {entries.map(([code, n]) => (
          <span key={code} title={`${code} ${names?.[code] || ''} · ${n.toLocaleString()}`}
            style={{ width: `${(100 * n) / total}%`, background: DOMAIN_COLORS[code] }} />
        ))}
      </div>
      <ul className={styles.domainLegend}>
        {entries.map(([code, n]) => (
          <li key={code} title={names?.[code] || code}>
            <i style={{ background: DOMAIN_COLORS[code] }} />
            <span>{code} {names?.[code] || ''}</span>
            <em>{((100 * n) / total).toFixed(0)}%</em>
          </li>
        ))}
      </ul>
    </div>
  )
}

function StatRows({ rows }) {
  return (
    <div className={styles.statRows}>
      {rows.map(([label, value, sub, desc], i) => (
        <div className={styles.statRow} key={i} title={desc || undefined}>
          <div className={styles.statLabel}>{label}</div>
          <div className={styles.statValue}>{value}</div>
          {sub ? <div className={styles.statSub}>{sub}</div> : null}
        </div>
      ))}
    </div>
  )
}

export default function S2MetricsPanel({
  meta,
  isV41 = false,
  domainNames,
  dateScopeLabel,
  // Taxonomy v4.1: the From-To range on the left drives this panel and the buttons below are presets that fill it.
  rangeMode = false,
  span, onSpanChange,
  series, seriesLoading, seriesError, onRetrySeries,
  selection, onClearSelection,
  points = [],
  selectedEventId, onSelectEvent,
  distinctUrlCount = null, rawEventsCount = null,
}) {
  const buckets = series?.buckets || []
  const summary = series?.summary || {}

  const isLoc = selection?.kind === 'location'
  const isCell = selection?.kind === 'cell'

  const spanLabel = SPANS.find(option => option.key === span)?.label || span
  // The range label already names its length, so a preset's own label is only added in the single-day/thematic mode.
  const scopeTail = rangeMode ? '' : ` · ${spanLabel}`
  const scopeLabel = selection
    ? `${isLoc ? selection.point.place : `cell ${selection.cell.token}`} · ${dateScopeLabel}${scopeTail}`
    : `${dateScopeLabel || 'selected date'}${scopeTail}`
  const scopeWhere = rangeMode ? 'in the selected date range' : 'on the selected day'

  // ---- event mode ----------------------------------------------------------
  // Entered by clicking one event row -- its own values and fitted decay
  // curve, a full third mode alongside general/location/cell.
  const eventUrl = selectedEventId
    ? `${S2_ENDPOINTS.event}${s2Query({ gid: selectedEventId })}`
    : null
  const { data: eventData, loading: eventLoading, error: eventError, reload: reloadEvent } = useS2Resource(eventUrl, { enabled: Boolean(eventUrl) })

  if (selectedEventId) {
    return (
      <EventMetrics
        isV41={isV41}
        gid={selectedEventId}
        data={eventData}
        loading={eventLoading}
        error={eventError}
        onRetry={reloadEvent}
        onBack={() => onSelectEvent(null)}
        backLabel={scopeLabel}
      />
    )
  }

  return (
    <aside className={styles.rightPanel}>
      <header className={styles.mxHead}>
        <div>
          <h2 className={styles.panelTitle}>Metrics</h2>
          <p className={styles.panelSub}>{scopeLabel}</p>
        </div>
        {selection && (
          <button type="button" className={styles.ghost} onClick={onClearSelection}>
            ← back to all
          </button>
        )}
      </header>

      <div className={styles.spans} role="group" aria-label={rangeMode ? 'Date range presets' : 'Timeline span'}>
        {SPANS.map(s => (
          <button
            key={s.key}
            type="button"
            className={span === s.key ? styles.spanOn : ''}
            title={rangeMode ? `Set the date range to ${s.key === '1d' ? 'the last picked day' : `${s.label} ending on the To date`}` : undefined}
            onClick={() => onSpanChange(s.key)}
          >
            {s.label}
          </button>
        ))}
      </div>

      {seriesError && <p className={styles.errorText} role="alert">Metrics: {seriesError}{series && ' Showing the last successful result for this scope.'} <button type="button" disabled={seriesLoading} onClick={onRetrySeries}>Retry</button></p>}
      {seriesLoading && !buckets.length && <p className={styles.hint}>loading metrics…</p>}
      {!seriesLoading && !seriesError && series && !buckets.length && <p className={styles.hint}>No timeline buckets for this scope.</p>}

      {series && (
        <>
          <div className={styles.tiles}>
            {selection && distinctUrlCount !== null
              // Scoped to one clicked dot/cell: api_events already resolved a URL per event
              // for the click-through list (bounded to that selection, unlike the unscoped
              // map/series queries -- see eventUrl.js), so this reuses that result rather
              // than re-running the 3-tier mention lookup here.
              ? <Tile label="Distinct URLs" value={num(distinctUrlCount, 0)}
                  note={`${num(rawEventsCount, 0)} events · ${num(summary.n_mentions, 0)} mentions`} />
              : <Tile label="Events" value={num(summary.n_events, 0)} note={`${num(summary.n_mentions, 0)} mentions`} />}
            <Tile
              label="Mean severity" value={num(summary.sev_mean, 2)}
              note={`${Math.round(100 * (summary.red || 0) / ((summary.green || 0) + (summary.yellow || 0) + (summary.red || 0) || 1))}% critical`}
              tone={summary.sev_mean >= (meta?.tiers?.red ?? FALLBACK_TIERS.red) ? TIER_COLOR.red
                : summary.sev_mean >= (meta?.tiers?.yellow ?? FALLBACK_TIERS.yellow) ? TIER_COLOR.yellow : TIER_COLOR.green}
            />
            <Tile label="Velocity" value={`${num(summary.vel_mean, 2)} /h`} note={`peak ${num(summary.vel_peak, 1)}/h`} />
            <Tile label="Acceleration" value={`${summary.acc_peak > 0 ? '+' : ''}${num(summary.acc_peak, 1)}`} note={`trough ${num(summary.acc_trough, 1)}`} />
            <Tile label="Conflict share" value={pct(summary.conflict_share)} note={`material ${pct(summary.material_conflict_share)}`} />
          </div>

          <ChartBox
            deps={[buckets, summary.n_events]}
            draw={host => areaChart(host, buckets, {
              key: 'n', title: 'Events per bucket', sub: `trend · ${series.bucket}`, bucketHours: series.bucket_hours,
              rowHtml: r => `<br>${fmt(r.n)} events · ${fmt(r.mentions)} mentions<br>velocity ${fmt(r.vel, 2)}/h`,
            })}
          />
          <ChartBox
            deps={[buckets, summary.acc_peak]}
            draw={host => divergingBars(host, buckets, {
              key: 'acc', title: 'Acceleration', sub: 'change in events/hour between buckets', bucketHours: series.bucket_hours, unit: '/h²',
            })}
          />
          {isV41 && <DomainMix counts={summary.domain_counts} names={domainNames} />}
          <ChartBox
            deps={[buckets, summary.green]}
            draw={host => stackedColumns(host, buckets, {
              title: 'Severity mix', sub: 'share of events per bucket', share: true, bucketHours: series.bucket_hours,
              series: [
                { key: 'green', label: 'Normal', color: VIZ.tierGreen },
                { key: 'yellow', label: 'Elevated', color: VIZ.tierYellow },
                { key: 'red', label: 'Critical', color: VIZ.tierRed },
              ],
            })}
          />
          <ChartBox
            deps={[buckets, isV41]}
            draw={host => stackedColumns(host, buckets, {
              title: 'Cooperation ↔ conflict', sub: isV41 ? 'GDELT quad class share' : 'CAMEO quad class share', share: true, bucketHours: series.bucket_hours,
              series: [
                { key: 'q1', label: 'Verbal coop.', color: VIZ.coopVerbal },
                { key: 'q2', label: 'Material coop.', color: VIZ.coopMaterial },
                { key: 'q3', label: 'Verbal conflict', color: VIZ.confVerbal },
                { key: 'q4', label: 'Material conflict', color: VIZ.confMaterial },
              ],
            })}
          />
          <ChartBox
            deps={[buckets]}
            draw={host => baselineLine(host, buckets, { key: 'tone', title: 'Tone', sub: 'mean article tone, 0 = neutral', bucketHours: series.bucket_hours })}
          />

          {/* Busiest locations comes from the map payload, scoped to what's on
              screen -- in cell mode narrowed to the cell's exact locations. */}
          {(!isLoc) && (
            <ChartBox
              deps={[points, isCell, series?.cell_locs]}
              draw={host => {
                const exact = isCell && series?.cell_locs
                  ? new Set(series.cell_locs.map(([la, lo]) => `${la},${lo}`)) : null
                const pts = exact ? points.filter(p => exact.has(`${p.lat},${p.lon}`)) : points
                rankBars(host, pts.slice(0, 8).map(p => ({
                  label: p.place, value: p.n,
                  color: VIZ[p.tier === 'red' ? 'tierRed' : p.tier === 'yellow' ? 'tierYellow' : 'tierGreen'],
                })), { title: 'Busiest locations', sub: isCell ? `in this cell, ${scopeWhere}` : `in view, ${scopeWhere}` })
              }}
            />
          )}

          {/* General/cell summary: window, bucket resolution, quiet/peak buckets. */}
          <div className={styles.chartCard}>
            <div className={styles.chartTitle}>Window</div>
            <StatRows rows={[
              ['Window', isV41 && series.window_clamped ? `${series.days_effective} of ${series.days} days` : `${series.days} days`, isV41 && series.window_clamped ? 'clamped to the loaded data' : '', rangeMode ? 'The From–To date range chosen on the left.' : 'The graph span selected above, always ending on the selected calendar day.'],
              ['Bucket', series.bucket, '', 'Time resolution of the charts -- hourly for short spans, daily for longer ones.'],
              ['Quiet buckets', `${summary.n_quiet_buckets ?? 0} of ${summary.n_buckets ?? 0}`, '', 'Buckets in this window with zero matching events.'],
              ['Peak bucket', summary.peak_bucket ? formatDateTime(summary.peak_bucket) : '–', '', 'The single busiest bucket in this window, by event count.'],
            ]}
            />
            {isCell && (
              <p className={styles.hint}>
                Scoped to this S2 cell's bounding box, {scopeWhere}: {fmt(selection.cell.n)} events across{' '}
                {selection.cell.n_loc?.toLocaleString?.() ?? selection.cell.n_loc} location{selection.cell.n_loc === 1 ? '' : 's'}
                {' '}({fmt(selection.cell.critical_count || 0)} critical / {fmt(selection.cell.elevated_count || 0)} elevated),
                mean severity {Number(selection.cell.sev).toFixed(2)} ({selection.cell.tier}).
              </p>
            )}
          </div>
        </>
      )}

    </aside>
  )
}

/** One clicked event row: its own fields and its fitted mention-decay curve. A distinct
 * third mode, not just a narrower location/cell view -- the timeline
 * selector is hidden here since a decay curve is the event's own lifetime,
 * not a window pick. */
function EventMetrics({ isV41 = false, gid, data, loading, error, onRetry, onBack, backLabel }) {
  const e = data?.event

  return (
    <aside className={styles.rightPanel}>
      <header className={styles.mxHead}>
        <div>
          <h2 className={styles.panelTitle}>{e ? (isV41 ? `${eventClass(e).code} · ${eventClass(e).name || 'event'}` : `${e.eventcode} · ${e.description || 'event'}`) : `Event ${gid}`}</h2>
          <p className={styles.panelSub}>
            {e ? `${e.fullname} · ${formatDateTime(e.dateadded_ts)}` : 'one GDELT event'}
          </p>
        </div>
        <button type="button" className={styles.ghost} onClick={onBack}>← back to {backLabel}</button>
      </header>

      {loading && !e && <p className={styles.hint}>loading event…</p>}
      {error && <p className={styles.errorText} role="alert">Event: {error}{data && ' Showing the last successful result for this event.'} <button type="button" disabled={loading} onClick={onRetry}>Retry</button></p>}
      {!loading && !error && data && !e && <p className={styles.hint}>event not found.</p>}

      {e && (
        <>
          <div className={styles.tiles}>
            <Tile label="Severity w(e)" value={num(e.sev, 2)} note={e.tier} tone={TIER_COLOR[e.tier]} />
            <Tile label="Quad class" value={`${e.quadclass} · ${QUAD_LABELS[e.quadclass] || '–'}`} note={e.classification_method || ''} />
            <Tile label="Mentions" value={fmt(e.n_mentions)} note={`tone ${num(e.tone_mean, 1)}`} />
            {!isV41 && (
              <Tile
                label="Half-life"
                value={e.half_life_hours === null ? 'not fitted' : `${num(e.half_life_hours, 1)} h`}
                note={e.decay_state || 'too few buckets'}
              />
            )}
          </div>

          <ChartBox
            deps={[data.curve, e.lambda]}
            draw={host => decayChart(host, data.curve || [], e, {
              title: 'Mentions per hour',
              // The taxonomy view shows the plain mention counts; the decay fit is a thematic-view detail.
              sub: isV41 ? '' : (e.lambda ? `fitted λ ${(+e.lambda).toFixed(3)}/h · r² ${num(e.fit_r2, 2)} (dashed)` : 'no decay fit for this event'),
            })}
          />

          <div className={styles.chartCard}>
            <StatRows rows={isV41 ? v41EventRows(e) : [
              ['Event id', e.globaleventid, '', "GDELT's GlobalEventID -- never repeats, but a re-coded happening can get more than one."],
              ['Root code', `${e.eventrootcode} · ${e.root_description || ''}`, '', 'The reclassified thematic root code -- not the original CAMEO code.'],
              ['Classified by', e.classification_method || '–', e.alt_candidate_root ? `runner-up root ${e.alt_candidate_root}` : '', 'Which rule fired: topic_match or entity_fallback.'],
              ['Matched signals', e.matched_signals ? e.matched_signals.replace(/,/g, ', ') : '–', '', 'The literal keyword/theme tag that drove this classification.'],
              ['Actors', [e.actor1code, e.actor2code].filter(Boolean).join(' → ') || '–', '', 'CAMEO/TABARI dictionary actor codes, not article text.'],
              ['Detected', formatDateTime(e.dateadded_ts), '', 'DATEADDED -- when GDELT coded this event.'],
              ['Event day', formatDate(String(e.event_day).slice(0, 10)), 'GDELT Day — not the detection date', "GDELT's own Day field -- when the article says the event happened."],
              ['Location', `${e.fullname} (${num(e.lat, 4)}, ${num(e.lon, 4)})`, '', 'Parsed place name and point coordinates this event was geolocated to.'],
              ['Decay fit', e.lambda === null ? 'not fitted' : `λ ${(+e.lambda).toFixed(4)}/h · r² ${num(e.fit_r2, 2)} · ${e.n_buckets} buckets`, '', "This event's own fitted exponential decay parameters."],
              ['Observation', `${num(e.observation_hours, 1)} h`, e.is_censored_24h ? 'censored <24 h' : '', 'Hours between detection and the data horizon.'],
            ]}
            />
          </div>

          {isV41 && (
            <div className={styles.chartCard} data-testid="event-articles">
              <div className={styles.chartTitle}>Labelled from {data.articles?.length || 0} article{data.articles?.length === 1 ? '' : 's'}</div>
              <div className={styles.hint}>the category is the vote of these articles' own A0r classifications (most events rest on one article)</div>
              <ul className={styles.articleList}>
                {(data.articles || []).map(a => (
                  <li key={a.url}>
                    <a href={a.url} target="_blank" rel="noopener noreferrer">{a.url}</a>
                    <div className={styles.hint}>
                      {a.category_id} · confidence {pct(a.category_confidence)}
                      {a.in_scope === false ? ' · below scope gate' : ''}
                      {a.published_at ? ` · ${formatDateTime(a.published_at)}` : ''}
                    </div>
                  </li>
                ))}
                {!data.articles?.length && <li className={styles.hint}>no linked articles found.</li>}
              </ul>
            </div>
          )}

        </>
      )}
    </aside>
  )
}

/** Event detail rows for taxonomy v4.1: the category path and its evidence. The tmc score is shown as information; it
 * does not decide the label or the colour here. (No raw CAMEO code and no decay fit: not part of this view.) */
function v41EventRows(e) {
  return [
    ['Event id', e.globaleventid, '', "GDELT's GlobalEventID -- never repeats, but a re-coded happening can get more than one."],
    ['Category', e.class_path || '–', e.class_code || '', 'Domain > topic > category from the taxonomy v4.1 classifier.'],
    ['Algorithm score (info)', num(e.hybrid_w, 2), `${e.hybrid_band || '–'} · evidence tier ${e.evidence_tier || '–'}`, 'tmc v1.3 harm score and its band. Informational: the map colour follows the severity option selected on the left. Evidence tier A = casualty evidence, B = none.'],
    ['Actors', actorsView(e).value, actorsView(e).note, 'Full names of the CAMEO/TABARI actor codes (shown underneath), not article text.'],
    ['Detected', formatDateTime(e.dateadded_ts), '', 'DATEADDED -- when GDELT coded this event.'],
    ['Event day', formatDate(String(e.event_day).slice(0, 10)), 'GDELT Day — not the detection date', "GDELT's own Day field -- when the article says the event happened."],
    ['Location', `${e.fullname} (${num(e.lat, 4)}, ${num(e.lon, 4)})`, '', 'Parsed place name and point coordinates this event was geolocated to.'],
  ]
}

