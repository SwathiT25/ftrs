import styles from './S2Grid.module.css'

/**
 * The stored per-location metrics from `filtered_ecv2_prod_metrics.geo_metrics`.
 *
 * Ported from the standalone UI's `#mxStatic` block. `/api/s2/location` was
 * declared in api.js and never called, so nine of the frozen spec's metrics --
 * harm score, half-life, tone z-scores, anomaly buckets -- were unreachable
 * from this dashboard.
 *
 * These are computed over *every* event code at the location, not the ticked
 * ones, because that is how the table is built. The heading says so on purpose:
 * presenting them as filtered would be the easiest way to mislead someone
 * reading this panel. The code-filtered view of the same place is the series
 * above it.
 */

function num(value, digits = 0) {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  if (Number.isNaN(n)) return '—'
  return n.toLocaleString(undefined, { maximumFractionDigits: digits })
}

function pct(value) {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  if (Number.isNaN(n)) return '—'
  return `${(n * 100).toFixed(1)}%`
}

function rows(m) {
  return [
    {
      label: 'Harm score',
      value: num(m.harm_score, 2),
      sub: m.severity_tier ? `tier ${m.severity_tier}` : '',
      help: '0-100 composite severity, averaged over every event at this place. Tier A = has '
        + 'casualty evidence, Tier B = does not — never compare scores across tiers.',
    },
    {
      label: 'Velocity',
      value: `${num(m.velocity_mean, 2)}/h`,
      sub: `peak ${num(m.velocity_peak, 1)}`,
      help: "Events per hour, averaged over this location's whole observed history.",
    },
    {
      label: 'Acceleration',
      value: `peak ${num(m.acceleration_peak, 2)}`,
      sub: `trough ${num(m.acceleration_trough, 2)}`,
      help: 'Peak and trough change in velocity between smoothed buckets — needs ≥ 21 events '
        + 'and ≥ 3 consecutive active buckets to compute at all, else blank.',
    },
    {
      label: 'Half-life',
      value: m.half_life_hours === null || m.half_life_hours === undefined
        ? '–'
        : `${num(m.half_life_hours, 1)} h`,
      sub: `fit r² ${num(m.fit_r2, 2)} over ${num(m.n_events_fitted)} events`,
      help: 'Median hours for mention volume to halve, fit from an exponential decay curve. '
        + 'r² shows the fit quality (corpus mean ~0.40) — treat as an indicator, not a precise number.',
    },
    {
      label: 'Growing events',
      value: num(m.n_events_growing),
      sub: `${pct(m.n_events_fitted ? m.n_events_growing / m.n_events_fitted : null)} of fitted`,
      help: 'Events whose fitted decay is still rising rather than fading — this is what draws '
        + 'the halo ring on the map dot.',
    },
    {
      label: 'Tone',
      value: num(m.tone_mean, 2),
      sub: `z latest ${num(m.tone_zscore_latest, 2)} · peak ${num(m.tone_zscore_peak, 2)}`,
      help: 'Mean article tone (negative = more negative coverage), plus the latest/peak '
        + "z-score against this location's own 24-bucket trailing baseline.",
    },
    {
      label: 'Anomaly buckets',
      value: num(m.n_anomaly_buckets),
      sub: '',
      help: 'Hours where |tone z-score| ≥ 3 — an unusually sharp shift in coverage tone versus '
        + "this location's own recent history, not versus other places.",
    },
    {
      label: 'Conflict share',
      value: pct(m.conflict_share),
      sub: `material ${pct(m.material_conflict_share)}`,
      help: "Share of this location's events in CAMEO quad classes 3-4 (verbal + material conflict).",
    },
    {
      label: 'Quad score',
      value: num(m.quad_score, 3),
      sub: '',
      help: 'Net cooperation-vs-conflict lean, from -1 (all verbal cooperation) to '
        + '+1 (all material conflict).',
    },
  ]
}

/** Taxonomy v4.1 headline: harm_k_score (0-100) with its phase, then the saturating harm_score and the
 * place's top categories. harm_score tops out quickly on short windows, hence the label. */
function V41Headline({ metrics, situation, topCategories }) {
  const hk = situation?.harm_k_score
  return (
    <div data-testid="v41-location-headline">
      <div className={styles.statRows}>
        <div className={styles.statRow} title="Percentile-ranked 0-100 situation score across all places at this grain; prefer it to harm_score.">
          <div className={styles.statLabel}>Harm-k score</div>
          <div className={styles.statValue}>{num(hk, 1)}</div>
          <div className={styles.statSub}>{situation?.phase ? `phase ${situation.phase}` : 'no situation row'}</div>
        </div>
        <div className={styles.statRow} title="0-100 composite severity averaged over the place's events. Saturates on short windows.">
          <div className={styles.statLabel}>Harm score</div>
          <div className={styles.statValue}>{num(metrics.harm_score, 2)}</div>
          <div className={styles.statSub}>(saturates on short windows)</div>
        </div>
      </div>
      {Boolean(topCategories?.length) && (
        <>
          <div className={styles.chartTitle}>Top categories here</div>
          <ul className={styles.articleList}>
            {topCategories.map(c => (
              <li key={c.code} title={c.code}>
                {c.name} <span className={styles.hint}>{c.code} · {pct(c.share)} of stories · {num(c.n_stories)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

export default function S2LocationStats({ location, metrics, situation, topCategories, isV41 = false, loading, error, onRetry }) {
  if (loading && !metrics) {
    return (
      <div className={styles.chartCard}>
        <div className={styles.chartTitle}>Stored metrics for this location</div>
        <p className={styles.hint}>loading stored metrics…</p>
      </div>
    )
  }

  // A place with no geo_metrics row is normal, not an error: the table is built
  // in batches and a location first seen today will not be in it yet.
  if (!metrics) return (
    <div className={styles.chartCard}>
      <div className={styles.chartTitle}>Stored metrics for this location</div>
      {error
        ? <p className={styles.errorText} role="alert">{error} <button type="button" disabled={loading} onClick={onRetry}>Retry</button></p>
        : <p className={styles.hint}>No stored metrics are available for this location yet.</p>}
    </div>
  )

  return (
    <div className={styles.chartCard}>
      <div className={styles.chartTitle}>Stored metrics for this location</div>
      {error && <p className={styles.errorText} role="alert">{error} Showing the last successful stored metrics for this location. <button type="button" disabled={loading} onClick={onRetry}>Retry</button></p>}
      {loading && <p className={styles.hint}>Refreshing stored metrics…</p>}
      <p className={styles.hint}>
        {location?.full_name || location?.fullname || 'this location'} ·
        {' '}{isV41 ? <>tmc.m_geo_metrics</> : <>filtered_ecv2_prod_metrics.geo_metrics</>} at <code>loc</code> grain, over every event
        {isV41 ? ' category' : ' code'} at this place — not narrowed by the ticks in the left rail.
      </p>
      {isV41 && <V41Headline metrics={metrics} situation={situation} topCategories={topCategories} />}
      <div className={styles.statRows}>
        {rows(metrics).filter(row => !(isV41 && row.label === 'Harm score')).map(row => (
          <div key={row.label} className={styles.statRow} title={row.help}>
            <div className={styles.statLabel}>{row.label}</div>
            <div className={styles.statValue}>{row.value}</div>
            <div className={styles.statSub}>{row.sub}</div>
          </div>
        ))}
      </div>
    </div>
  )
}
