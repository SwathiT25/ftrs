import styles from './S2Grid.module.css'
import { TIER_COLOR } from './tierColor'

// The weighted/"Algorithm Based" score lives in 0..1 (see s2grid_backend/service.py's
// SEV_EXPR_WEIGHTED / WEIGHTED_YELLOW_DEFAULT/WEIGHTED_RED_DEFAULT), unlike Goldstein's
// -10..+10 -- no unit conversion needed the way Goldstein's risk-space inversion requires.
const MIN = 0
const MAX = 1
const STEP = 0.01
// Handles must stay at least this far apart -- an amber band of zero width would make every
// event either red or green, silently deleting one whole tier from the UI. Same reasoning as
// GoldsteinThresholdBar's MIN_GAP.
const MIN_GAP = STEP

const pct = v => ((v - MIN) / (MAX - MIN)) * 100
const fmt = v => Number(v.toFixed(2))

/**
 * User-adjustable yellow/red thresholds on the 0..1 weighted-score scale, for
 * ?color_mode=weighted (see s2grid_backend/service.py's _weighted_bounds/_tier_cuts). Visual
 * and interaction twin of GoldsteinThresholdBar -- same double-handle track, same threshold
 * bar / threshold range CSS classes -- just MIN/MAX/STEP and the yellow/red naming (this
 * scale's low end is "normal"/green, not red, so the handles are yellow/red rather than
 * Goldstein's red/green).
 *
 * `yellow`/`red` are the current thresholds (0..1 risk-space, already what SEV_EXPR_WEIGHTED
 * produces); `onChange({yellow, red})` fires on every drag tick, already clamped so
 * yellow < red by at least MIN_GAP. `defaults` (from api_meta's weighted_defaults, see
 * S2Grid.jsx) drives the reset button so this file and the backend can't quietly disagree on
 * what "default" means.
 */
export default function WeightedThresholdBar({ yellow, red, onChange, defaults, label = 'weighted' }) {
  const setYellow = (v) => onChange({ yellow: Math.min(v, red - MIN_GAP), red })
  const setRed = (v) => onChange({ yellow, red: Math.max(v, yellow + MIN_GAP) })
  const isDefault = defaults && yellow === defaults.yellow && red === defaults.red

  return (
    <div className={styles.thresholdBar}>
      <div className={styles.thresholdLabelRow}>
        <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.green }}>
          Green &lt; {yellow}
        </span>
        <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.yellow }}>
          Amber
        </span>
        <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.red }}>
          Red &ge; {red}
        </span>
      </div>

      <div className={styles.thresholdTrackWrap}>
        <div
          className={styles.thresholdTrack}
          style={{
            background: `linear-gradient(to right,
              ${TIER_COLOR.green} 0%, ${TIER_COLOR.green} ${pct(yellow)}%,
              ${TIER_COLOR.yellow} ${pct(yellow)}%, ${TIER_COLOR.yellow} ${pct(red)}%,
              ${TIER_COLOR.red} ${pct(red)}%, ${TIER_COLOR.red} 100%)`,
          }}
        />
        <input
          type="range" min={MIN} max={MAX} step={STEP} value={yellow}
          onChange={e => setYellow(fmt(Number(e.target.value)))}
          className={`${styles.thresholdRange} ${styles.thresholdRangeGreen}`}
          aria-label={`Green/yellow threshold: ${label} scores below this are green`}
        />
        <input
          type="range" min={MIN} max={MAX} step={STEP} value={red}
          onChange={e => setRed(fmt(Number(e.target.value)))}
          className={`${styles.thresholdRange} ${styles.thresholdRangeRed}`}
          aria-label={`Yellow/red threshold: ${label} scores at or above this are red`}
        />
      </div>

      <div className={styles.thresholdScaleRow}>
        <span>{MIN}</span>
        <span>{(MIN + MAX) / 2}</span>
        <span>{MAX}</span>
      </div>

      {defaults && !isDefault && (
        <button
          type="button"
          className={styles.thresholdReset}
          onClick={() => onChange({ yellow: defaults.yellow, red: defaults.red })}
        >
          Reset to default ({defaults.yellow} / {defaults.red})
        </button>
      )}
    </div>
  )
}
