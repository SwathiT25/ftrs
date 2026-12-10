import styles from './EvgPage.module.css'
import { BUCKET_CHOICES, bucketNote, unitWord } from './lib/evg'

/** The time-granularity choice of a tracker: Auto (from the life span), Hour, Day, Week, Month. `effective` is what Auto resolved to; `spanDays` is the life span. */
export default function BucketPicker({ value, onChange, effective, spanDays, choices }) {
  const note = bucketNote(effective, spanDays)
  return (
    <div data-testid="evg-bucket-picker">
      <div className={styles.chips}>
        {BUCKET_CHOICES.filter(([k]) => !choices || choices.includes(k)).map(([k, l]) => (
          <button key={k} className={`${styles.chipBtn} ${value === k ? styles.chipOn : ''}`} onClick={() => onChange(k)} data-testid={`evg-bucket-${k}`}
            title={k === 'auto' ? 'Chosen from how long the event has been running' : `Draw by ${unitWord(k)}`}>{l}{k === 'auto' && value === 'auto' ? ` (${unitWord(effective)})` : ''}</button>
        ))}
      </div>
      {note && <p className={styles.muted} data-testid="evg-bucket-note">{note}.</p>}
    </div>
  )
}
