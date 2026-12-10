import styles from './S2Grid.module.css'
import { TIER_COLOR } from './tierColor'

// Plausible corroboration range -- matches AGG_COUNT_MIN/AGG_COUNT_MAX in
// s2grid_backend/service.py's _agg_count_bound.
const MIN = 0
const MAX = 50
const STEP = 1

/**
 * User-adjustable corroboration counts for ?agg_mode=count (see s2grid_backend/service.py's
 * _agg_thresholds/cell_tier). Unlike GoldsteinThresholdBar's two handles on one shared -10..+10
 * track, critical_min and elevated_min gate disjoint counts (critical vs. elevated events), so
 * this renders two independent single-handle sliders instead of one double-handle bar.
 *
 * `criticalMin`/`elevatedMin` are the current thresholds (integers >= 1);
 * `onChange({criticalMin, elevatedMin})` fires on every drag tick. `defaults` (from api_meta's
 * agg_defaults, see S2Grid.jsx) drives the reset button so this file and the backend can't
 * quietly disagree on what "default" means.
 */
export default function AggregationThresholdBar({ criticalMin, elevatedMin, onChange, defaults }) {
  const setCriticalMin = v => onChange({ criticalMin: v, elevatedMin })
  const setElevatedMin = v => onChange({ criticalMin, elevatedMin: v })
  const isDefault = defaults
    && criticalMin === defaults.critical_min && elevatedMin === defaults.elevated_min

  return (
    <div className={styles.thresholdBar}>
      <div className={styles.thresholdRow}>
        <div className={styles.thresholdLabelRow}>
          <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.red }}>
            Red &ge; {criticalMin} critical event{criticalMin === 1 ? '' : 's'}
          </span>
        </div>
        <div className={styles.thresholdTrackWrap}>
          <div className={styles.thresholdTrack} style={{ background: TIER_COLOR.red }} />
          <input
            type="range" min={MIN} max={MAX} step={STEP} value={criticalMin}
            onChange={e => setCriticalMin(Number(e.target.value))}
            className={`${styles.thresholdRange} ${styles.thresholdRangeRed}`}
            aria-label="Critical events required before a group is marked red"
          />
        </div>
        <div className={styles.thresholdScaleRow}>
          <span>{MIN}</span>
          <span>{MAX}</span>
        </div>
      </div>

      <div className={styles.thresholdRow}>
        <div className={styles.thresholdLabelRow}>
          <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.yellow }}>
            Amber &ge; {elevatedMin} elevated event{elevatedMin === 1 ? '' : 's'}
          </span>
        </div>
        <div className={styles.thresholdTrackWrap}>
          <div className={styles.thresholdTrack} style={{ background: TIER_COLOR.yellow }} />
          <input
            type="range" min={MIN} max={MAX} step={STEP} value={elevatedMin}
            onChange={e => setElevatedMin(Number(e.target.value))}
            className={`${styles.thresholdRange} ${styles.thresholdRangeYellow}`}
            aria-label="Elevated events required before a group is marked amber"
          />
        </div>
        <div className={styles.thresholdScaleRow}>
          <span>{MIN}</span>
          <span>{MAX}</span>
        </div>
      </div>

      {defaults && !isDefault && (
        <button
          type="button"
          className={styles.thresholdReset}
          onClick={() => onChange({ criticalMin: defaults.critical_min, elevatedMin: defaults.elevated_min })}
        >
          Reset to default ({defaults.critical_min} / {defaults.elevated_min})
        </button>
      )}
    </div>
  )
}
