import styles from './S2Grid.module.css'
import { TIER_COLOR } from './tierColor'

// Goldstein's own theoretical range -- GDELT never emits outside it, so the bar's two ends are
// fixed, not derived from whatever's currently loaded.
const MIN = -10
const MAX = 10
const STEP = 0.5
// Handles must stay at least this far apart -- an amber band of zero width would make every
// event either red or green, silently deleting one whole tier from the UI.
const MIN_GAP = STEP

const pct = v => ((v - MIN) / (MAX - MIN)) * 100

/**
 * User-adjustable red/amber/green thresholds on the -10..+10 Goldstein scale, for
 * ?color_mode=goldstein (see s2grid_backend/service.py's _goldstein_bounds/_tier_cuts). Two
 * native <input type="range"> stacked on one track -- picked over a hand-rolled pointer-drag
 * widget for free keyboard/touch/screen-reader support; the CSS below makes only each input's
 * own thumb clickable (track and fill are transparent) so they don't fight over drag events.
 *
 * `red`/`green` are the current thresholds (raw Goldstein units); `onChange({red, green})` fires
 * on every drag tick, already clamped so red < green by at least MIN_GAP -- the caller never has
 * to re-validate. `defaults` (from api_meta's goldstein_defaults, see S2Grid.jsx) drives the
 * reset button so this file and the backend can't quietly disagree on what "default" means.
 */
export default function GoldsteinThresholdBar({ red, green, onChange, defaults }) {
  const setRed = (v) => onChange({ red: Math.min(v, green - MIN_GAP), green })
  const setGreen = (v) => onChange({ red, green: Math.max(v, red + MIN_GAP) })
  const isDefault = defaults && red === defaults.red && green === defaults.green

  return (
    <div className={styles.thresholdBar}>
      <div className={styles.thresholdLabelRow}>
        <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.red }}>
          Red &lt; {red}
        </span>
        <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.yellow }}>
          Amber
        </span>
        <span className={styles.thresholdTierLabel} style={{ color: TIER_COLOR.green }}>
          Green &gt; {green}
        </span>
      </div>

      <div className={styles.thresholdTrackWrap}>
        <div
          className={styles.thresholdTrack}
          style={{
            background: `linear-gradient(to right,
              ${TIER_COLOR.red} 0%, ${TIER_COLOR.red} ${pct(red)}%,
              ${TIER_COLOR.yellow} ${pct(red)}%, ${TIER_COLOR.yellow} ${pct(green)}%,
              ${TIER_COLOR.green} ${pct(green)}%, ${TIER_COLOR.green} 100%)`,
          }}
        />
        <input
          type="range" min={MIN} max={MAX} step={STEP} value={red}
          onChange={e => setRed(Number(e.target.value))}
          className={`${styles.thresholdRange} ${styles.thresholdRangeRed}`}
          aria-label="Red threshold: Goldstein scores below this are red"
        />
        <input
          type="range" min={MIN} max={MAX} step={STEP} value={green}
          onChange={e => setGreen(Number(e.target.value))}
          className={`${styles.thresholdRange} ${styles.thresholdRangeGreen}`}
          aria-label="Green threshold: Goldstein scores above this are green"
        />
      </div>

      <div className={styles.thresholdScaleRow}>
        <span>{MIN}</span>
        <span>0</span>
        <span>{MAX}</span>
      </div>

      {defaults && !isDefault && (
        <button
          type="button"
          className={styles.thresholdReset}
          onClick={() => onChange({ red: defaults.red, green: defaults.green })}
        >
          Reset to default ({defaults.red} / {defaults.green})
        </button>
      )}
    </div>
  )
}
